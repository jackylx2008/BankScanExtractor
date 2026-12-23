"""可选浏览器集成测试，使用临时 PDF 和模拟数据。"""
import os
import threading

import pytest

from flows.gui.server import create_server
from flows.workflows.scan import ScanWorkflow
from test_core import context, pair


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="设置 RUN_BROWSER_TESTS=1 启用浏览器集成测试")
def test_workbench_review_edit_filter_link_export(tmp_path):
    from playwright.sync_api import sync_playwright

    ctx = context(tmp_path, 1)
    a, b = pair()
    a["balance"], b["balance"] = "0.00", ""
    file = ScanWorkflow(ctx).inventory()["files"][0]
    for row in (a, b):
        row["file_id"], row["source_file"] = file["file_id"], file["name"]
    a["summary"] = '<img src=x onerror="alert(1)">'
    ctx.repository.save_page(file["file_id"], 1, [a, b], status="done")
    workflow = ScanWorkflow(ctx)
    server = create_server(workflow, 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}")
            page.wait_for_function("() => document.querySelector('#row-count').textContent==='2'")
            page.locator('[data-view="transactions"]').click()
            assert page.locator("#transactions img").count() == 0
            assert page.locator("#transactions tr.bank-transfer").count() == 2
            assert page.locator("#transactions .balance").all_text_contents() == ["0.00", "—"]
            assert page.locator("#view-transactions th").all_text_contents()[3:5] == ["金额", "卡余额"]
            page.locator("#transactions [data-record]").first.click()
            page.locator("#source-image").wait_for(state="visible")
            page.wait_for_function("() => document.querySelector('#source-image').naturalWidth > document.querySelector('#source-image').naturalHeight")
            page.locator(".source-toolbar #rotate-image").click()
            page.wait_for_function("() => document.querySelector('#source-image').naturalWidth < document.querySelector('#source-image').naturalHeight && !document.querySelector('#source-image').hidden")
            page.locator('textarea[name="summary"]').fill("人工修订摘要")
            page.locator("#verify").click()
            page.wait_for_function("() => document.querySelector('#save-message').textContent.includes('已保存并标记')")
            page.locator("#add-record").click()
            page.wait_for_function("() => document.querySelector('#raw-record').textContent.includes('manual_entry')")
            for key, value in {"account_full_name": "补录示例", "account_number": "000011112222",
                               "transaction_time": "2026-01-01", "amount": "200.00", "currency": "CNY"}.items():
                page.locator(f'input[name="{key}"]').fill(value)
            page.locator('select[name="direction"]').select_option("outflow")
            page.locator("#verify").click()
            page.wait_for_function("() => document.querySelector('#save-message').textContent.includes('已保存并标记')")
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#exclude-record").click()
            page.wait_for_function("() => document.querySelector('#exclude-record').textContent.includes('恢复')")
            page.locator("#close-review").click()
            page.locator("#review-filter").select_option("verified")
            assert page.locator("#transactions [data-record]").count() == 1
            page.locator("#transactions [data-record]").click()
            page.locator("#source-image").wait_for(state="visible")
            page.wait_for_function("() => document.querySelector('#source-image').naturalWidth > 0")
            assert "已核对" in page.locator("#record-status").inner_text()
            page.locator("#close-review").click()
            page.locator('[data-view="links"]').click()
            page.locator('[data-status="confirmed"]').first.click()
            page.wait_for_function("() => document.querySelector('#links').textContent.includes('已确认')")
            with page.expect_download() as download:
                page.locator("#export").click()
            assert download.value.suggested_filename == "transactions.jsonl"
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator('[data-view="overview"]').click()
            assert page.locator("#start").is_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors
            browser.close()
        assert ctx.repository.of_type("transaction")[0]["review_status"] == "verified"
        assert len(ctx.repository.of_type("correction")) == 4
        assert ctx.repository.links()[0]["status"] == "confirmed"
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
