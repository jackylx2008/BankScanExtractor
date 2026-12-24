"""流水页统一导出和跨页金额筛选。"""
import json
import os
import threading
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from flows.gui.server import create_server
from flows.modules.objection_excel import NS
from flows.workflows.scan import ScanWorkflow
from test_core import context, pair, record
from test_refunds import example


def test_export_subset_keeps_refund_annotations_without_rewriting_full_data(tmp_path):
    repo = context(tmp_path, 1).repository
    rows = example("100.00")
    rows.append(dict(record(), transaction_id="excluded", review_status="excluded"))
    repo.save_page("a" * 64, 1, rows, status="done")
    full = (repo.directory / "transactions.jsonl").read_bytes()
    assert repo.export_rows(["refund"]) == [json.loads(full.splitlines()[1])]
    for key in ("excluded", "missing"):
        with pytest.raises(ValueError):
            repo.export_rows(["payment", key])
    assert (repo.directory / "transactions.jsonl").read_bytes() == full


@pytest.fixture
def ledger_page(tmp_path):
    if os.environ.get("RUN_BROWSER_TESTS") != "1":
        pytest.skip("设置 RUN_BROWSER_TESTS=1 启用导出窗口测试")
    from playwright.sync_api import sync_playwright

    ctx = context(tmp_path, 1)
    server = create_server(ScanWorkflow(ctx), 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(6000)

            def load(rows):
                ctx.repository.save_page("a" * 64, 1, rows, status="done")
                page.goto(f"http://127.0.0.1:{server.server_port}")
                page.click('[data-view="transactions"]')
                page.locator("#transactions [data-record], #transactions [data-transfer-review]").first.wait_for()
                return page

            yield load, ctx.repository
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def download(page, path):
    with page.expect_download() as result:
        page.click("#export-confirm")
    result.value.save_as(path)
    assert not page.is_visible("#export-dialog")
    return result.value.suggested_filename


def test_amount_limits_exact_cents_and_clear(ledger_page):
    load, _ = ledger_page
    amounts = ["", "0", "999.99", "1000.00", "1000.01", "9007199254740992.01", "9007199254740992.02"]
    page = load([dict(record(amount=value), transaction_id=f"sample-{i}", row_index=i)
                 for i, value in enumerate(amounts, 1)])
    page.set_viewport_size({"width": 1024, "height": 850})
    page.click("#amount-label")
    page.select_option("#amount-mode", "gt")
    page.fill("#amount-min", "1，000")
    menu = page.locator("#amount-filter .bank-filter-menu").bounding_box()
    assert 0 <= menu["x"] <= 1024 - menu["width"]
    for mode, count in (("gt", 3), ("ge", 4), ("lt", 2), ("le", 3)):
        page.select_option("#amount-mode", mode)
        assert page.locator("#transactions [data-record]").count() == count
    for invalid in ("-1", "1,00", "0.001"):
        page.fill("#amount-min", invalid)
        assert page.inner_text("#amount-error")
        assert not page.locator("#transactions [data-record]").count()
    page.select_option("#amount-mode", "range")
    page.fill("#amount-min", amounts[-1])
    page.press("#amount-min", "Enter")
    page.fill("#amount-max", amounts[-1])
    page.press("#amount-max", "Enter")
    assert page.is_hidden("#amount-max")
    assert page.locator("#transactions [data-record]").get_attribute("data-record") == "sample-7"
    page.click("#amount-label")
    page.click("#clear-amount")
    assert page.locator("#transactions [data-record]").count() == len(amounts)


def test_cross_page_export_amount_selection_and_jsonl(ledger_page, tmp_path):
    load, repo = ledger_page
    rows = [dict(record(amount=f"{i}.01", balance="100.00"), transaction_id=f"sample-{i}", row_index=i)
            for i in range(1, 36)]
    rows[-1]["review_status"] = "excluded"
    rows[1].update(objection="=1+1", explanation="示例说明")
    page = load(rows)
    assert page.inner_text("#export-objections") == "导出" and page.is_hidden("#export")
    page.click("#amount-label")
    page.select_option("#amount-mode", "gt")
    page.fill("#amount-min", "2.01")
    assert "共 32 条流水" in page.inner_text("#result-count")
    page.select_option("#amount-mode", "range")
    page.fill("#amount-max", "1.00")
    assert "不能高于" in page.inner_text("#amount-error")
    page.fill("#amount-max", "33.01")
    page.click("#amount-label")
    page.check('[data-select-record="sample-2"]')
    page.click("#next")
    page.check('[data-select-record="sample-33"]')
    page.click("#export-objections")
    assert page.inner_text("#count-all") == "34 笔"
    assert page.inner_text("#count-filtered") == "32 笔"
    assert page.inner_text("#count-selected") == "2 笔"
    assert page.is_checked('input[value="selected"]')
    page.click("#export-cancel")
    page.click("#export-objections")
    page.check('input[value="filtered"]')
    path = tmp_path / "demo.xlsx"
    assert download(page, path) == "流水明细-筛选结果.xlsx"
    with ZipFile(path) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        strings = ["".join(item.itertext()) for item in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
        lines = sheet.findall(f".//{{{NS}}}row")
        assert len(lines) == 33 and len(lines[0]) == 11
        assert sheet.find(f".//{{{NS}}}pane").get("state") == "frozen"
        assert "账号：001234567890" in strings[int(lines[1][1][0].text)]
        assert lines[1][3][0].text == "-2.01" and lines[-1][3][0].text == "-33.01"
        assert lines[1][7].get("t") == "s" and strings[int(lines[1][7][0].text)] == "=1+1"
        assert "示例说明" in strings
    page.click("#export-objections")
    page.locator(".export-formats label").filter(has_text="流水 JSONL").click()
    path = tmp_path / "demo.jsonl"
    assert download(page, path) == "transactions-已勾选.jsonl"
    assert [json.loads(line)["transaction_id"] for line in path.read_bytes().splitlines()] == ["sample-2", "sample-33"]
    assert len((repo.directory / "transactions.jsonl").read_bytes().splitlines()) == 34


def test_all_export_uses_ledger_layout_even_from_empty_search(ledger_page, tmp_path):
    load, repo = ledger_page
    rows = example()
    rows.extend(dict(record(amount="124680.21", currency="USD", card_number="0000012345678901234"),
                     transaction_id=f"other-{i}", row_index=i, transaction_time="2026-01-03")
                for i in range(1, 32))
    page = load(rows)
    candidate = repo.refunds()["candidates"][0]
    repo.decide_refund(candidate["refund_id"], "confirmed", candidate["fingerprints"])
    page.click("#refresh")
    page.locator("#transactions tr.refund-difference").first.wait_for()
    table = page.locator("#view-transactions table")
    headers = [text.strip() for text in table.locator("th").all_text_contents()]
    widths = table.locator("th").evaluate_all("cells => cells.map(cell => cell.getBoundingClientRect().width)")
    heights = table.locator("tr").evaluate_all("rows => rows.map(row => row.getBoundingClientRect().height)")
    page.fill("#search", "无匹配结果")
    page.click("#export-objections")
    assert page.is_disabled("#export-confirm")
    page.check('input[value="all"]')
    path = tmp_path / "all.xlsx"
    assert download(page, path) == "流水明细.xlsx"
    with ZipFile(path) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        lines = sheet.findall(f".//{{{NS}}}row")
        assert len(lines) == len(rows) + 1
        assert ["".join(strings[int(c[0].text)].itertext()) for c in lines[0]] == headers
        for col in sheet.findall(f".//{{{NS}}}col"):
            for index in range(int(col.get("min")) - 1, int(col.get("max"))):
                assert float(col.get("width")) * 7 == pytest.approx(widths[index], abs=0.1)
        for line, height in zip(lines, heights):
            assert float(line.get("ht")) == pytest.approx(height * 0.75, abs=0.1)
        fills = styles.find(f"{{{NS}}}fills")
        xfs = styles.find(f"{{{NS}}}cellXfs")
        for line, expected in zip(lines, ("FFF8FAFC", "FFFFF5DF", "FFFFF5DF", "FFFFFFFF")):
            assert len(line) == 11
            for cell in line:
                fill = fills[int(xfs[int(cell.get("s"))].get("fillId"))][0]
                assert fill.get("patternType") == "solid" and fill[0].get("rgb") == expected
        assert "卡号：0000012345678901234" in "".join(strings[int(lines[-1][1][0].text)].itertext())
        amount = strings[int(lines[-1][3][0].text)]
        assert "".join(amount.itertext()) == "−124,680.21\n约12.47万 · USD"
        assert amount[1].find(f".//{{{NS}}}color").get("rgb") == "FF90A0AC"


def test_export_preserves_collapsed_transfers_and_pattern_fills(ledger_page, tmp_path):
    load, repo = ledger_page
    page = load([*pair(), *example("100.00")])
    link = repo.links()[0]
    repo.decide_link(link["link_id"], "confirmed")
    page.click("#refresh")
    page.locator("#transactions tr.transfer-group").wait_for()
    page.click("#export-objections")
    path = tmp_path / "sample.xlsx"
    assert download(page, path) == "流水明细.xlsx"
    with ZipFile(path) as archive:
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        lines = sheet.findall(f".//{{{NS}}}row")
        assert len(lines) == 6
        assert sum(r.get("hidden") == "1" and r.get("outlineLevel") == "1" for r in lines) == 2
        fills = styles.find(f"{{{NS}}}fills")
        xfs = styles.find(f"{{{NS}}}cellXfs")
        colors = []
        for line in lines[1:]:
            patterns = [fills[int(xfs[int(c.get("s"))].get("fillId"))][0] for c in line]
            assert len(patterns) == 11
            assert all(f.get("patternType") == "lightUp" and f[0].get("rgb") == patterns[0][0].get("rgb") for f in patterns)
            colors.append(patterns[0][0].get("rgb"))
        assert colors.count("FFD0E7D9") == 3 and colors.count("FFF3E4E4") == 2
