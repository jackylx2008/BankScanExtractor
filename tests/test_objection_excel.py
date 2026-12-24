from copy import deepcopy
from io import BytesIO
import os
import threading
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from flows.gui.server import create_server
from flows.modules.objection_excel import NS, objection_excel
from flows.workflows.scan import ScanWorkflow
from test_core import context, record

N = {"s": NS}


def test_excel_preserves_notes_sources_and_accounts_with_landscape_print_layout():
    row = record(account_number="0001234567890123456789", card_number="0012345678901234567",
                 counterparty="对方姓名", counterparty_account="0009876543210987654", balance="0")
    row.update(objection="=质证<&>" * 1500, explanation="独立说明", review_status="verified")
    row["merged_sources"] = [{**row, "source_file": "另一来源.pdf", "page_number": 3, "row_index": 5}]
    blank = {**row, "objection": " \n "}
    excluded = {**row, "review_status": "excluded"}
    before = deepcopy(row)
    content = objection_excel([blank, excluded, row])
    assert row == before
    with ZipFile(BytesIO(content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        assert sheet.find("s:pageSetup", N).attrib == {
            "paperSize": "9", "orientation": "landscape", "scale": "100"}
        assert workbook.find("s:definedNames/s:definedName[@name='_xlnm.Print_Titles']", N).text == "'质证条目'!$1:$1"
        rows = sheet.findall("s:sheetData/s:row", N)
        assert len(rows) == 2  # 一条流水始终占一行，长内容不拆为续行。
        assert float(rows[1].get("ht")) == 24
        assert [c.find("s:is/s:t", N).text for c in rows[0]] == [
            "序号", "交易日期／银行", "本人户名", "本人账号", "本人卡号", "对方户名", "对方账号", "收/支", "金额", "卡余额",
            "摘要／附言", "交易场所", "质证", "说明", "来源"]
        assert all(c.get("t") == "inlineStr" and c.find("s:f", N) is None for r in rows for c in r)
        assert all("\n" not in (c.find("s:is/s:t", N).text or "") for r in rows for c in r)
        assert all(x.find("s:alignment", N).get("wrapText") == "0"
                   and x.find("s:alignment", N).get("shrinkToFit") is None
                   for x in styles.findall("s:cellXfs/s:xf", N)[1:])
        notes = "".join(r[12].find("s:is/s:t", N).text or "" for r in rows[1:]).replace("\n", "")
        assert notes == row["objection"]
        for col, field in ((2, "account_full_name"), (3, "account_number"), (4, "card_number"),
                           (5, "counterparty"), (6, "counterparty_account")):
            assert rows[1][col].find("s:is/s:t", N).text.replace("\n", "") == row[field]
        assert rows[1][7].find("s:is/s:t", N).text == "支"
        assert rows[1][8].find("s:is/s:t", N).text == "100.00"
        assert "CNY" not in archive.read("xl/worksheets/sheet1.xml").decode()
        assert sheet.find("s:autoFilter", N).get("ref").startswith("A1:O")
        assert ":$O$" in workbook.find("s:definedNames/s:definedName[@name='_xlnm.Print_Area']", N).text
        sources = rows[1][14].find("s:is/s:t", N).text.replace("\n", "")
        assert "另一来源.pdf" in sources and "第 3 页第 5 行" in sources
        border = styles.findall("s:borders/s:border", N)[1]
        assert all(border.find("s:" + side, N).get("style") == "thin" for side in ("left", "right", "top", "bottom"))
    with pytest.raises(ValueError, match="暂无"):
        objection_excel([blank, excluded])


def test_excel_two_digit_serials_stay_horizontal_and_directions_are_separate():
    rows = [{**record(), "transaction_id": f"row-{i:02d}", "row_index": i,
             "objection": "质证", "direction": "inflow" if i % 2 else "outflow"} for i in range(1, 25)]
    with ZipFile(BytesIO(objection_excel(rows))) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        saved = sheet.findall("s:sheetData/s:row", N)[1:]
        assert saved[22][0].find("s:is/s:t", N).text == "23"
        assert float(sheet.find("s:cols/s:col", N).get("width")) >= 5
        for r in saved:
            alignment = styles.findall("s:cellXfs/s:xf", N)[int(r[0].get("s"))].find("s:alignment", N)
            assert alignment.get("wrapText") == "0" and alignment.get("textRotation") == "0"
        assert saved[0][7].find("s:is/s:t", N).text == "收"
        assert saved[1][7].find("s:is/s:t", N).text == "支"


def test_excel_expands_columns_for_complete_text_and_flattens_existing_line_breaks():
    row = record(account_number="0001234567890123456789", card_number="0009876543210987654",
                 balance="12345678.90", amount="1234567.89")
    row.update(objection="第一段\r\n第二段\n第三段\r第四段", explanation="人工查看的详细说明" * 12,
               source_file="2026-12-07_庭前会议被告答辩状_附件_工商银行流水.pdf")
    before = deepcopy(row)
    with ZipFile(BytesIO(objection_excel([row]))) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        saved = sheet.findall("s:sheetData/s:row", N)
        values = [c.find("s:is/s:t", N).text or "" for c in saved[1]]
        assert values[3:5] == [row["account_number"], row["card_number"]]
        assert values[8:10] == ["1,234,567.89", "12,345,678.90"]
        assert values[12] == "第一段 第二段 第三段 第四段"
        assert values[13] == row["explanation"]
        assert row["source_file"] in values[14]
        assert all("\n" not in value and "\r" not in value for value in values)
        widths = [float(c.get("width")) for c in sheet.findall("s:cols/s:col", N)]
        assert widths[3] > 25 and widths[13] > 150 and widths[14] > 50
        assert sheet.find("s:sheetPr/s:pageSetUpPr", N).get("fitToPage") == "0"
        assert sheet.find("s:pageSetup", N).get("fitToWidth") is None
    assert row == before


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="可选浏览器测试")
def test_export_button_saves_staged_notes_and_downloads_all_not_filtered_rows(tmp_path):
    from playwright.sync_api import sync_playwright

    ctx = context(tmp_path, 1)
    rows = [record(), record(), record()]
    for index, row in enumerate(rows):
        row.update(transaction_id=f"row-{index}", row_index=index + 1)
    rows[1]["objection"] = "已保存质证"
    rows[2]["objection"] = "已排除质证"
    rows[2]["review_status"] = "excluded"
    ctx.repository.save_page("a" * 64, 1, rows, status="done")
    server = create_server(ScanWorkflow(ctx), 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}")
            page.locator('[data-view="transactions"]').click()
            page.locator('[data-objection="row-0"]').click()
            page.locator("#objection-text").fill("刚暂存的质证")
            page.locator("#stage-objection").click()
            page.locator("#search").fill("当前筛选无记录")
            page.locator("#export-objections").click()
            assert page.locator("#export-dialog").is_visible()
            assert page.locator("#export").is_hidden()
            page.locator(".export-formats label").filter(has_text="质证 Excel").click()
            page.check('input[name="scope"][value="all"]')
            assert page.inner_text("#count-all") == "2 笔"
            assert page.inner_text("#count-filtered") == "0 笔"
            with page.expect_download() as download:
                page.click("#export-confirm")
            assert download.value.suggested_filename == "质证条目.xlsx"
            path = tmp_path / "download.xlsx"
            download.value.save_as(path)
            with ZipFile(path) as archive:
                xml = archive.read("xl/worksheets/sheet1.xml").decode()
                assert "刚暂存的质证" in xml and "已保存质证" in xml and "已排除质证" not in xml
            assert ctx.repository.of_type("transaction")[0]["objection"] == "刚暂存的质证"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
