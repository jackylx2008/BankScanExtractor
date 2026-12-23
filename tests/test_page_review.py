import os
import threading

import pytest

from flows.modules.storage import Repository
from flows.modules.pdf_source import preview_rotation, render_page
from flows.gui.server import create_server
from flows.workflows.scan import ScanWorkflow
from test_core import context, record
from test_refunds import example


def test_objection_is_independent_of_financial_revision_and_survives_reload(tmp_path):
    repo = Repository(tmp_path)
    rows = example()
    repo.save_page("a" * 64, 1, rows, status="done", recognition_version=1)
    pair = repo.refunds()["candidates"][0]
    repo.decide_refund(pair["refund_id"], "confirmed", pair["fingerprints"])
    text = "金额存疑\n请补充原件 </textarea>"
    repo.edit_objection("payment", text, 0)
    assert repo.of_type("transaction")[0]["revision"] == 0
    assert repo.refunds()["links"][0]["status"] == "confirmed"
    with pytest.raises(ValueError, match="其他窗口"):
        repo.edit_objection("payment", "不应覆盖", 0)
    restored = Repository(tmp_path)
    assert restored.of_type("transaction")[0]["objection"] == text
    assert text in (tmp_path / "transactions.jsonl").read_text(encoding="utf-8").replace('\\n', '\n')
    restored.edit_objection("payment", "", 1)
    with pytest.raises(ValueError, match="不可覆盖"):
        restored.save_page("a" * 64, 1, [], status="done", recognition_version=2)


def test_page_verification_atomic_scope_and_preserves_refund_confirmation(tmp_path):
    repo = Repository(tmp_path)
    rows = example()
    repo.save_page("a" * 64, 1, rows, status="done")
    other = record()
    other.update(transaction_id="other-page", page_number=2)
    repo.save_page("a" * 64, 2, [other], status="done")
    pair = repo.refunds()["candidates"][0]
    repo.decide_refund(pair["refund_id"], "confirmed", pair["fingerprints"])
    snapshot = [{"transaction_id": r["transaction_id"], "revision": r["revision"]} for r in rows]
    with pytest.raises(ValueError, match="增删或修改"):
        repo.verify_page("a" * 64, 1, snapshot[:1])
    assert all(r["review_status"] == "pending" for r in repo.of_type("transaction"))
    assert repo.verify_page("a" * 64, 1, snapshot) == 2
    assert repo.refunds()["links"][0]["status"] == "confirmed"
    assert next(r for r in repo.of_type("transaction") if r["transaction_id"] == "other-page")["review_status"] == "pending"


def test_batch_invalid_or_stale_selection_never_partially_commits(tmp_path):
    repo = Repository(tmp_path)
    a, b = record(), record(amount="")
    b["transaction_id"] = "invalid"
    repo.save_page("a" * 64, 1, [a, b], status="done")
    before = (tmp_path / "state.jsonl").read_bytes()
    with pytest.raises(ValueError):
        repo.verify_selected([{"transaction_id": r["transaction_id"], "revision": 0} for r in (a, b)])
    assert (tmp_path / "state.jsonl").read_bytes() == before
    with pytest.raises(ValueError, match="其他窗口"):
        repo.verify_selected([{"transaction_id": a["transaction_id"], "revision": 7}])


def test_preview_defaults_to_landscape_without_modifying_source(tmp_path):
    ctx = context(tmp_path, 1)
    path = next(ctx.settings.input_dir.glob("*.pdf"))
    before = path.read_bytes()
    assert preview_rotation(path, 1) == 90
    render_page(path, 1, rotation=preview_rotation(path, 1))
    assert path.read_bytes() == before


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="可选浏览器测试")
def test_page_review_sidebar_objection_batch_and_scroll_link(tmp_path):
    from playwright.sync_api import sync_playwright
    ctx = context(tmp_path, 2)
    workflow = ScanWorkflow(ctx)
    file = workflow.inventory()["files"][0]
    rows = []
    for i in range(42):
        row = record(transaction_time=f"2026-01-{i % 20 + 1:02d}")
        row.update(transaction_id=f"row-{i}", file_id=file["file_id"], source_file=file["name"], row_index=i + 1)
        rows.append(row)
    rows[0]["recognition_warnings"].append("印章遮挡")
    rows[0]["warnings"].append("印章遮挡")
    other = record()
    other.update(transaction_id="page-two", file_id=file["file_id"], page_number=2, source_file=file["name"])
    ctx.repository.save_page(file["file_id"], 1, rows, status="done")
    ctx.repository.save_page(file["file_id"], 2, [other], status="done")
    server = create_server(workflow, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 950})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}")
            page.wait_for_function("() => document.querySelector('#row-count').textContent==='43'")
            page.locator('[data-view="transactions"]').click()
            assert page.locator('.row-warnings li').first.is_visible()
            page.locator('#sidebar-toggle').click()
            assert page.locator('body').evaluate("e=>e.classList.contains('workspace-collapsed')")
            note = page.locator('[data-objection="row-0"]')
            note.click()
            page.locator('#objection-text').fill('本条需要补证 <svg onload="alert(1)">')
            page.locator('#stage-objection').click()
            assert not ctx.repository.of_type("transaction")[0].get("objection")
            assert page.locator('[data-save-objection]').count() == 0
            page.locator('#save-objections').click()
            page.wait_for_function("() => document.querySelector('[data-objection=\"row-0\"]').closest('td').textContent.includes('已保存')")
            assert ctx.repository.of_type("transaction")[0]["objection"].startswith("本条需要补证")
            assert page.locator('#transactions svg').count() == 0
            page.locator('[data-select-record="row-0"]').check()
            page.locator('[data-select-record="row-1"]').check()
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('#verify-selected').click()
            page.wait_for_function("() => document.querySelector('#notice').textContent.includes('2 条记录')")
            verified = page.locator('#transactions tr').filter(has=page.locator('[data-record="row-0"]'))
            assert verified.locator('.row-warnings').count() == 0
            assert page.locator('.row-warnings li').first.is_visible()
            verified.locator('[data-record]').click()
            assert page.locator('#record-warnings').inner_text() == ""
            assert "印章遮挡" not in page.locator('#page-note').inner_text()
            assert "印章遮挡" in ctx.repository.of_type("transaction")[0]["warnings"]
            page.locator('#close-review').click()
            page.locator('#open-page-review').click()
            page.locator('#page-review-image').wait_for(state='visible')
            assert page.locator('#page-review-rows tr').count() == 42
            page.locator('#page-review-order').select_option('time')
            assert page.locator('#page-review-rows tr').nth(1).locator('td').first.inner_text() == '21'
            page.locator('#page-review-order').select_option('source')
            for _ in range(12):
                page.locator('#page-review-zoom-in').click()
            page.evaluate("const s=document.querySelector('#page-review-source-scroll');s.scrollTop=(s.scrollHeight-s.clientHeight)/2")
            page.wait_for_function("() => {const s=document.querySelector('#page-review-list-scroll');return Math.abs(s.scrollTop/(s.scrollHeight-s.clientHeight)-.5)<.06}")
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('#verify-page').click()
            page.wait_for_function("() => document.querySelector('#page-review-message').textContent.includes('本页核对完成')")
            assert all(r["review_status"] == "verified" for r in ctx.repository.of_type("transaction") if r["page_number"] == 1)
            assert next(r for r in ctx.repository.of_type("transaction") if r["transaction_id"] == 'page-two')["review_status"] == "pending"
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
