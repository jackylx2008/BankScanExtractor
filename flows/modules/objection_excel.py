"""将有质证内容的流水导出为按完整内容展开列宽的 XLSX。"""
from __future__ import annotations

from decimal import Decimal
from io import BytesIO
import re
import unicodedata
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZIP_DEFLATED, ZipFile

from flows.modules.transactions import valid_time

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
COLUMNS = (
    "序号", "交易日期／银行", "本人户名", "本人账号", "本人卡号",
    "对方户名", "对方账号", "收/支", "金额", "卡余额",
    "摘要／附言", "交易场所", "质证", "说明", "来源",
)
FONT_SIZE = 9


def _xml(element: Element) -> bytes:
    return tostring(element, encoding="utf-8", xml_declaration=True)


def _text(value: str) -> str:
    # Excel 的转义语法既保留 XML 禁用字符，也保护原文中的字面转义串。
    value = re.sub(r"_x[0-9a-fA-F]{4}_", lambda match: "_x005F_" + match[0][1:], value)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]",
                  lambda match: f"_x{ord(match[0]):04X}_", value)


def _single_line(text: str) -> str:
    return " ".join(text.replace("\t", " ").splitlines())


def _column_width(values: list[str]) -> float:
    # 依据 9 磅字体估算中英文实际宽度，另留筛选箭头及单元格边距。
    def pixels(value: str) -> float:
        units = sum(1 if unicodedata.east_asian_width(char) in "WF" else 0.7 for char in value)
        return units * FONT_SIZE * 96 / 72

    longest = max(pixels(values[0]) * 1.1, *(pixels(value) for value in values[1:]))
    # 255 是 Excel 自身允许的最大列宽，不再按纸张总宽限制各列。
    return min(255, max(6, (longest + 24) / 7))


def _money(value: str) -> str:
    return format(Decimal(value), ",.2f") if value else ""


def _values(row: dict, index: int) -> list[str]:
    direction = {"inflow": "收", "outflow": "支"}.get(row.get("direction"), "待核对")
    sources = [row, *row.get("merged_sources", [])]
    source_text = "；".join(f"{source.get('source_file', '')}（第 {source['page_number']} 页第 {source['row_index']} 行）"
                           for source in sources)
    return [str(index), " / ".join(value for value in (row.get("transaction_time", ""), row.get("bank_name", "")) if value),
            row.get("account_full_name", ""), row.get("account_number", ""), row.get("card_number", ""),
            row.get("counterparty", ""), row.get("counterparty_account", ""), direction, _money(row.get("amount", "")),
            _money(row.get("balance", "")), row.get("summary", ""), row.get("transaction_location", ""),
            row["objection"], row.get("explanation", ""), source_text]


def _styles() -> Element:
    root = Element("styleSheet", xmlns=NS)
    fonts = SubElement(root, "fonts", count="3")
    normal = SubElement(fonts, "font")
    SubElement(normal, "sz", val="11")
    SubElement(normal, "name", val="Calibri")
    for color, bold in (("FF172B3A", False), ("FFFFFFFF", True)):
        font = SubElement(fonts, "font")
        SubElement(font, "sz", val=str(FONT_SIZE))
        SubElement(font, "color", rgb=color)
        SubElement(font, "name", val="Microsoft YaHei")
        if bold:
            SubElement(font, "b")
    fills = SubElement(root, "fills", count="5")
    for pattern, color in (("none", ""), ("gray125", ""), ("solid", "FF156082"),
                           ("solid", "FFC0E6F5"), ("solid", "FFFFFFFF")):
        node = SubElement(SubElement(fills, "fill"), "patternFill", patternType=pattern)
        if color:
            SubElement(node, "fgColor", rgb=color)
            SubElement(node, "bgColor", indexed="64")
    borders = SubElement(root, "borders", count="2")
    for color in ("", "FF7FB5CC"):
        border = SubElement(borders, "border")
        for name in ("left", "right", "top", "bottom", "diagonal"):
            side = SubElement(border, name, **({"style": "thin"} if color and name != "diagonal" else {}))
            if color and name != "diagonal":
                SubElement(side, "color", rgb=color)
    base = SubElement(root, "cellStyleXfs", count="1")
    SubElement(base, "xf", numFmtId="0", fontId="0", fillId="0", borderId="0")
    xfs = SubElement(root, "cellXfs", count="8")
    SubElement(xfs, "xf", numFmtId="0", fontId="0", fillId="0", borderId="0", xfId="0")
    for fill, font, horizontal, wrap in ((2, 2, "center", "0"), (3, 1, "left", "0"), (4, 1, "left", "0"),
                                         (3, 1, "center", "0"), (4, 1, "center", "0"),
                                         (3, 1, "right", "0"), (4, 1, "right", "0")):
        xf = SubElement(xfs, "xf", numFmtId="49", fontId=str(font), fillId=str(fill),
                        borderId="1", xfId="0", applyAlignment="1", applyNumberFormat="1")
        SubElement(xf, "alignment", horizontal=horizontal, vertical="center", wrapText=wrap, textRotation="0")
    styles = SubElement(root, "cellStyles", count="1")
    SubElement(styles, "cellStyle", name="Normal", xfId="0", builtinId="0")
    return root


def objection_excel(transactions: list[dict]) -> bytes:
    rows = [row for row in transactions if row.get("review_status") != "excluded" and str(row.get("objection") or "").strip()]
    if not rows:
        raise ValueError("当前资料库暂无已填写质证的有效条目")
    rows.sort(key=lambda row: (row.get("transaction_time", "") if valid_time(row.get("transaction_time", "")) else "9999",
                               row.get("source_file", ""), row["page_number"], row["row_index"], row["transaction_id"]))
    values = [[_single_line(value) for value in _values(row, index)] for index, row in enumerate(rows, 1)]
    sheet = Element("worksheet", xmlns=NS)
    props = SubElement(sheet, "sheetPr")
    SubElement(props, "pageSetUpPr", fitToPage="0")
    views = SubElement(sheet, "sheetViews")
    view = SubElement(views, "sheetView", workbookViewId="0", showGridLines="0", zoomScale="100")
    SubElement(view, "pane", ySplit="1", topLeftCell="A2", activePane="bottomLeft", state="frozen")
    SubElement(view, "selection", pane="bottomLeft", activeCell="A2", sqref="A2")
    SubElement(sheet, "sheetFormatPr", defaultRowHeight="24")
    cols = SubElement(sheet, "cols")
    for index, label in enumerate(COLUMNS, 1):
        # Excel 列宽以 Calibri 11 的数字宽度为基准，约 7 px。
        SubElement(cols, "col", min=str(index), max=str(index),
                   width=f"{_column_width([label, *(row[index - 1] for row in values)]):.3f}", customWidth="1")
    data = SubElement(sheet, "sheetData")

    def append(values: list[str], height: float, style: int) -> None:
        number = len(data) + 1
        node = SubElement(data, "row", r=str(number), ht=str(height), customHeight="1")
        for index, text in enumerate(values):
            cell_style = style + 2 if index == 0 and style in (2, 3) else style
            if index in (8, 9) and style in (2, 3):
                cell_style = style + 4
            cell = SubElement(node, "c", r=f"{chr(65 + index)}{number}", s=str(cell_style), t="inlineStr")
            SubElement(SubElement(cell, "is"), "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}).text = _text(text)

    append(list(COLUMNS), 30, 1)
    for index, row_values in enumerate(values, 1):
        append(row_values, 24, 2 if index % 2 else 3)
    last = len(data)
    last_column = chr(64 + len(COLUMNS))
    SubElement(sheet, "autoFilter", ref=f"A1:{last_column}{last}")
    SubElement(sheet, "printOptions", horizontalCentered="1")
    SubElement(sheet, "pageMargins", left="0.3937", right="0.3937", top="0.3543", bottom="0.3543", header="0.1575", footer="0.1575")
    SubElement(sheet, "pageSetup", paperSize="9", orientation="landscape", scale="100")
    footer = SubElement(sheet, "headerFooter")
    SubElement(footer, "oddFooter").text = "&C第 &P 页 / 共 &N 页"
    workbook = Element("workbook", xmlns=NS, attrib={"xmlns:r": REL})
    sheets = SubElement(workbook, "sheets")
    SubElement(sheets, "sheet", name="质证条目", sheetId="1", attrib={"r:id": "rId1"})
    names = SubElement(workbook, "definedNames")
    SubElement(names, "definedName", name="_xlnm.Print_Area", localSheetId="0").text = f"'质证条目'!$A$1:${last_column}${last}"
    SubElement(names, "definedName", name="_xlnm.Print_Titles", localSheetId="0").text = "'质证条目'!$1:$1"
    relationships = Element("Relationships", xmlns=PACKAGE_REL)
    SubElement(relationships, "Relationship", Id="rId1", Type=REL + "/worksheet", Target="worksheets/sheet1.xml")
    SubElement(relationships, "Relationship", Id="rId2", Type=REL + "/styles", Target="styles.xml")
    package = Element("Relationships", xmlns=PACKAGE_REL)
    SubElement(package, "Relationship", Id="rId1", Type=REL + "/officeDocument", Target="xl/workbook.xml")
    content = Element("Types", xmlns="http://schemas.openxmlformats.org/package/2006/content-types")
    SubElement(content, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    SubElement(content, "Default", Extension="xml", ContentType="application/xml")
    for part, kind in (("workbook", "sheet.main"), ("styles", "styles"), ("worksheets/sheet1", "worksheet")):
        SubElement(content, "Override", PartName=f"/xl/{part}.xml",
                   ContentType=f"application/vnd.openxmlformats-officedocument.spreadsheetml.{kind}+xml")
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path, element in (("[Content_Types].xml", content), ("_rels/.rels", package),
                              ("xl/workbook.xml", workbook), ("xl/_rels/workbook.xml.rels", relationships),
                              ("xl/styles.xml", _styles()), ("xl/worksheets/sheet1.xml", sheet)):
            archive.writestr(path, _xml(element))
    return output.getvalue()
