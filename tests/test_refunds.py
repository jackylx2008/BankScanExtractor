import json
import threading
import os

import pytest

from flows.modules.refunds import find_refunds
from flows.modules.storage import Repository
from flows.gui.server import create_server
from flows.workflows.scan import ScanWorkflow
from test_core import context, record


def tx(key, direction, amount, date, **fields):
    row = record(direction=direction, amount=amount, transaction_time=date,
                 counterparty="示例商户", counterparty_account="12345678", balance="1000.00")
    row.update(transaction_id=key, summary="退款" if direction == "inflow" else "消费")
    row.update(fields)
    return row


def example(amount="98.00"):
    return [tx("payment", "outflow", "100.00", "2026-01-01"), tx("refund", "inflow", amount, "2026-01-02")]


def test_full_refund_requires_refund_word_and_same_parties():
    rows = example("100.00")
    assert len(find_refunds(rows)["links"]) == 1
    rows[1]["summary"] = "工资"
    assert not find_refunds(rows)["links"]
    rows[1]["summary"] = "退款"
    rows[1].update(counterparty="其他商户", counterparty_account="99999999")
    assert not find_refunds(rows)["links"]


@pytest.mark.parametrize("amount,eligible", [("95.00", True), ("94.99", False), ("99.99", True), ("100.01", False)])
def test_partial_five_percent_boundary_and_no_auto_accept(amount, eligible):
    result = find_refunds(example(amount))
    assert not result["links"]
    assert bool(result["candidates"]) is eligible
    if eligible:
        assert result["candidates"][0]["requires_human_review"]
        assert result["candidates"][0]["pair_type"] == "partial"


def test_only_inflow_after_outflow_same_account_and_currency():
    for changes in ({"transaction_time": "2025-12-31"}, {"currency": "USD"}, {"account_key": "other-account"},
                    {"review_status": "excluded"}, {"account_number": ""}):
        rows = example()
        rows[1].update(changes)
        assert not find_refunds(rows)["candidates"]


def test_same_day_source_order_prevents_pairing_later_purchase():
    rows = [tx("early", "outflow", "100.00", "2026-01-01", row_index=1),
            tx("refund", "inflow", "100.00", "2026-01-02", row_index=2),
            tx("later", "outflow", "100.00", "2026-01-02", row_index=3)]
    pair = find_refunds(rows)["links"][0]
    assert pair["outflow_id"] == "early"
    rows[1]["transaction_time"] = "2026-01-01"
    rows[1]["file_id"] = "different-source"
    result = find_refunds(rows)
    assert not result["links"] and result["candidates"][0]["chronology_certain"] is False


def test_platform_settlement_return_retains_mismatched_account_evidence():
    rows = example("100.00")
    rows[0]["merchant"] = "支付宝-示例店"
    rows[1].update(counterparty="支付宝-消费", counterparty_account="99999999")
    assert "结算户" in find_refunds(rows)["links"][0]["evidence"]


def test_refund_window_and_full_priority_over_partial():
    rows = example("100.00") + [tx("near", "outflow", "101.00", "2026-01-01")]
    result = find_refunds(rows)
    assert result["links"][0]["outflow_id"] == "payment"
    assert not result["candidates"]
    rows[1]["transaction_time"] = "2026-03-01"
    assert not find_refunds(rows)["links"]
    assert find_refunds(rows, window_days=90)["links"]


def test_duplicate_sources_preserve_aliases_but_only_one_refund():
    rows = example("100.00")
    rows.append({**rows[0], "transaction_id": "copy", "file_id": "different-file"})
    result = find_refunds(rows)
    assert len(result["links"]) == 1
    assert set(result["links"][0]["outflow_ids"]) == {"copy", "payment"}


def test_partial_candidate_staging_confirm_persist_and_invalidate(tmp_path):
    repo = Repository(tmp_path)
    rows = example()
    repo.save_page("a" * 64, 1, rows, status="done")
    assert not repo.of_type("refund_decision")
    assert not (tmp_path / "refund_links.jsonl").read_text(encoding="utf-8")
    assert len((tmp_path / "refund_candidates.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    exported = [json.loads(line) for line in (tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all("refund_id" not in row for row in exported)
    candidate = repo.refunds()["candidates"][0]
    with pytest.raises(ValueError, match="失效"):
        repo.decide_refund(candidate["refund_id"], "confirmed", {})
    repo.decide_refund(candidate["refund_id"], "confirmed", candidate["fingerprints"])
    persisted = Repository(tmp_path)
    assert persisted.refunds()["links"][0]["status"] == "confirmed"
    assert len(persisted.of_type("refund_decision")) == 1
    exported = [json.loads(line) for line in (tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(row["refund_pair_type"] == "partial" and row["refund_status"] == "confirmed" for row in exported)
    persisted.edit("refund", {"amount": "99.00"}, 0, False)
    assert not persisted.refunds()["links"]
    assert persisted.refunds()["candidates"][0]["received_amount"] == "99.00"


def test_partial_options_are_not_greedily_reduced(tmp_path):
    repo = Repository(tmp_path)
    rows = example() + [tx("payment-2", "outflow", "101.00", "2026-01-01")]
    repo.save_page("a" * 64, 1, rows, status="done")
    assert len(repo.refunds()["candidates"]) == 2
    candidate = repo.refunds()["candidates"][0]
    repo.decide_refund(candidate["refund_id"], "rejected", candidate["fingerprints"])
    assert len([p for p in repo.refunds()["candidates"] if p["status"] == "candidate"]) == 1


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="可选浏览器测试")
def test_refund_ui_diagonal_and_manual_partial_confirmation(tmp_path):
    from playwright.sync_api import sync_playwright
    ctx = context(tmp_path, 1)
    rows = example("100.00") + [tx("partial-out", "outflow", "200.00", "2026-01-01"), tx("partial-in", "inflow", "198.00", "2026-01-02")]
    ctx.repository.save_page("a" * 64, 1, rows, status="done")
    server = create_server(ScanWorkflow(ctx), 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}")
            page.wait_for_function("() => document.querySelector('#row-count').textContent==='4'")
            page.locator('[data-view="transactions"]').click()
            assert page.locator("#transactions tr.cancelled-refund").count() == 2
            assert "gradient" in page.locator("#transactions tr.cancelled-refund td").first.evaluate("e => getComputedStyle(e).backgroundImage")
            assert page.locator("#refund-filter option").all_text_contents() == ["显示全额退款", "不显示全额退款"]
            page.locator("#refund-filter").select_option("hide_full")
            assert page.locator("#transactions [data-record]").count() == 2
            assert page.locator("#transactions tr.cancelled-refund").count() == 0
            page.locator('[data-view="refunds"]').click()
            assert page.locator("#refund-candidates .link-card").count() == 1
            assert not ctx.repository.of_type("refund_decision")
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator('#refund-candidates [data-status="confirmed"]').click()
            page.wait_for_function("() => document.querySelector('#refund-links').textContent.includes('已确认')")
            assert len(ctx.repository.of_type("refund_decision")) == 1
            page.locator('[data-view="transactions"]').click()
            assert page.locator("#transactions tr.refund-difference").count() == 2
            page.locator("#refund-filter").select_option("")
            assert page.locator("#transactions [data-record]").count() == 4
            assert page.locator("#transactions tr.cancelled-refund").count() == 2
            assert len(ctx.repository.of_type("transaction")) == 4
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
