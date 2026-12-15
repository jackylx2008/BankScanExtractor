import os
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from flows.gui.server import create_server
from flows.workflows.scan import ScanWorkflow
from test_core import context, pair


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 检查展示分组")
def test_same_day_transfer_paths_and_net_movement():
    script = Path("flows/gui/assets/money-display.js").read_text(encoding="utf-8") + r'''
const rows = [], links = [];
function add(id, from, to, amount, day="2026-10-25", name="甲", inDay=day, status="confirmed") {
  const row = (account, direction, date) => ({transaction_id:id+direction,
    account_key: JSON.stringify([account, name, account]), bank_name:account,
    account_number:account, account_full_name:name, currency:"CNY", amount,
    transaction_time:date, direction, review_status:"verified"});
  const out = row(from,"outflow",day), inc = row(to,"inflow",inDay);
  rows.push(out,inc);
  links.push({outflow_id:out.transaction_id,inflow_id:inc.transaction_id,status,amount});
}
add("1","交通","工商","5000.00");
add("2","交通","工商","20000.00");
add("3","工商","招商","20000.00");
add("4","交通","工商","20000.00","2026-11-24");
add("5","交通","工商","5000.00","2026-10-25","乙");
add("6","交通","工商","100.00","2026-10-25","甲","2026-10-26");
add("7","交通","工商","101.00","2026-10-25","甲","2026-10-25","matched");
function result() { return transferEntries(rows.slice().sort(compareLedgerRows),links)
  .map(g => g.kind ? {day:g.day,amount:g.amount,count:g.pairs.length,
    routes:g.paths.map(p=>[p.out.bank_name,p.inc.bank_name,centsValue(p.cents)])}
    : {id:g.transaction_id}); }
const initial = result();
// Return via an intermediate card and a closed loop must not inflate totals.
add("8","招商","交通","10000.00");
const reverse = result().find(g=>g.count===4);
add("9","招商","交通","10000.00");
add("10","工商","交通","5000.00");
const cycle = result().find(g=>g.count===6);
console.log(JSON.stringify({initial,reverse,cycle}));
'''
    result = subprocess.run(["node", "-e", script], text=True, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    groups = [g for g in data["initial"] if "count" in g]
    assert [(g["day"], g["amount"], g["count"]) for g in groups] == [
        ("2026-10-25", "25000.00", 3), ("2026-10-25", "5000.00", 1),
        ("2026-11-24", "20000.00", 1)]
    assert groups[0]["routes"] == [["交通", "工商", "25000.00"], ["工商", "招商", "20000.00"]]
    assert len([g for g in data["initial"] if "id" in g]) == 4
    assert data["reverse"]["amount"] == "15000.00"
    assert data["cycle"]["amount"] == "0.00"


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="可选浏览器测试")
def test_money_units_and_confirmed_transfer_groups_preserve_originals(tmp_path):
    from playwright.sync_api import sync_playwright
    ctx = context(tmp_path, 1)
    a, b = pair()
    a["balance"], b["balance"] = "12345.67", "0.00"
    c, d = pair()
    c.update(transaction_id="c", amount="20000.00")
    d.update(transaction_id="d", amount="20000.00")
    e, f = pair()
    e.update(transaction_id="e", amount="20000.00", transaction_time="2026-01-02")
    f.update(transaction_id="f", amount="20000.00", transaction_time="2026-01-02")
    ctx.repository.save_page("a" * 64, 1, [f, e, d, c, b, a], status="done")
    intended = {(a["transaction_id"], b["transaction_id"]), ("c", "d"), ("e", "f")}
    for link in ctx.repository.links():
        if (link["outflow_id"], link["inflow_id"]) in intended:
            ctx.repository.decide_link(link["link_id"], "confirmed")
    server = create_server(ScanWorkflow(ctx), 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_address[1]}")
            page.wait_for_function("() => document.querySelector('#row-count').textContent==='6'")
            assert page.evaluate("formatMoney('12345678901234567.89')") == "12,345,678,901,234,567.89"
            assert page.evaluate("wanText('9999.99')") == ""
            assert page.evaluate("wanText('10000.00')") == "1万"
            assert page.evaluate("wanText('20000.00')") == "2万"
            page.locator('[data-view="transactions"]').click()
            assert page.locator('#transactions tr.transfer-group').count() == 2
            assert '20,100.00' in page.locator('#transactions tr.transfer-group .amount').first.inner_text()
            assert '20,000.00' in page.locator('#transactions tr.transfer-group .amount').nth(1).inner_text()
            assert page.locator('#transactions [data-record]').count() == 0
            page.locator('[data-transfer-group]').first.click()
            assert page.locator('#transactions [data-record]').count() == 4
            assert page.locator('#transactions tr:not(.transfer-group) td:first-child').all_text_contents() == sorted(page.locator('#transactions tr:not(.transfer-group) td:first-child').all_text_contents())
            assert '12,345.67' in page.locator('#transactions td.balance').first.inner_text()
            assert page.evaluate("ledgerTimeKey({transaction_time:''}) > ledgerTimeKey({transaction_time:'2026-12-01'})")
            page.locator('#direction-filter').select_option('outflow')
            assert page.locator('#transactions tr.transfer-group').count() == 0
            assert page.locator('#transactions [data-record]').count() == 3
            assert len(ctx.repository.of_type('transaction')) == 6
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
