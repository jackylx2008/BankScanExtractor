"use strict";

const exportDialog = $("#export-dialog");
const exportForm = $("#export-form");
const exportMessage = $("#export-message");
const exportDescriptions = {
  ledger: "选择“全部有效流水”可跨页导出完整流水。保留核对表的列序、底纹和转账分组。",
  objections: "仅导出质证非空的记录，保留质证、说明和来源，沿用原质证表格式。",
  jsonl: "逐行保存完整流水字段和退款关联，适合后续数据处理。",
};
let exporting = false;
let previewIds = [];

function exportScopes(format) {
  const include = (row) => {
    if (row.review_status === "excluded") return false;
    if (format !== "objections") return true;
    const draft = objectionDrafts.get(noteKey(row.transaction_id));
    return !!(draft?.text ?? row.objection ?? "").trim();
  };
  const eligible = data.transactions.filter(include);
  const filtered = filteredRows.filter(include);
  const all = eligible.length === filtered.length ? filtered : eligible.sort(compareLedgerRows);
  return {
    all,
    filtered,
    selected: all.filter((r) => selectedRecords.has(r.transaction_id)),
  };
}

function refreshExportOptions() {
  const format = exportForm.elements.format.value;
  const scopes = exportScopes(format);
  $("#export-description").textContent = exportDescriptions[format];
  for (const option of exportForm.elements.scope) {
    const count = scopes[option.value].length;
    $("#count-" + option.value).textContent = count.toLocaleString() + " 笔";
    option.disabled = !count;
  }
  previewIds = scopes[exportForm.elements.scope.value].map((r) => r.transaction_id);
  const empty = !previewIds.length;
  $("#export-confirm").disabled = empty;
  exportMessage.classList.toggle("error", empty);
  exportMessage.textContent = empty
    ? "此范围没有可导出的有效流水，请更换范围或导出内容。"
    : "不含已排除记录。" + (objectionDrafts.size ? "确认后会先保存所有暂存的质证和说明。" : "");
}

$("#export-objections").onclick = () => {
  exportForm.elements.format.value = "ledger";
  exportForm.elements.scope.value = selectedRecords.size ? "selected" :
    filteredRows.length < data.transactions.filter(r => r.review_status !== "excluded").length
      ? "filtered" : "all";
  refreshExportOptions();
  exportDialog.showModal();
};
exportForm.onchange = refreshExportOptions;
$("#export-cancel").onclick = $("#export-close").onclick = () => exportDialog.close();
exportDialog.oncancel = (event) => {
  if (exporting) event.preventDefault();
};

async function scopedDownload(format, rows) {
  const response = await fetch("/api/export", {
    method: "POST",
    headers: {"X-Workbench-Token": token, "Content-Type": "application/json"},
    body: JSON.stringify({format, ids: rows.map((row) => row.transaction_id)}),
  });
  if (!response.ok) throw Error((await response.json()).error || "导出失败");
  return response.blob();
}

exportForm.onsubmit = async (event) => {
  event.preventDefault();
  if (exporting) return;
  const format = exportForm.elements.format.value;
  const scope = exportForm.elements.scope.value;
  if (!previewIds.length) return;
  const sameRows = (rows) => rows.length === previewIds.length &&
    rows.every((row, i) => row.transaction_id === previewIds[i]);
  exporting = true;
  for (const control of exportForm.querySelectorAll("button, fieldset")) control.disabled = true;
  exportMessage.className = "";
  try {
    if (!sameRows(exportScopes(format)[scope])) throw Error("流水已变化，请重新确认导出范围。");
    exportMessage.textContent = "正在保存暂存内容…";
    await saveObjections();
    const current = exportScopes(format)[scope];
    if (!sameRows(current))
      throw Error("流水已变化，请重新确认导出范围。");
    exportMessage.textContent = "正在准备下载…";
    const blob = format === "ledger" ? await ledgerWorkbook(current) : await scopedDownload(format, current);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    const suffix = {all: "", selected: "-已勾选", filtered: "-筛选结果"}[scope];
    link.download = {ledger: "流水明细" + suffix + ".xlsx", objections: "质证条目" + suffix + ".xlsx",
      jsonl: "transactions" + suffix + ".jsonl"}[format];
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    exportDialog.close();
    notice("已导出 " + current.length + " 笔流水，文件名为 " + link.download);
  } catch (error) {
    refreshExportOptions();
    exportMessage.className = "error";
    exportMessage.textContent = error.message;
  } finally {
    exporting = false;
    for (const control of exportForm.querySelectorAll("button, fieldset")) control.disabled = false;
    $("#export-confirm").disabled = !previewIds.length;
  }
};

// Load the local MIT-licensed ExcelJS 4.4.0 bundle only for the ledger layout.
async function loadExcel() {
  if (window.ExcelJS) return;
  await new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/exceljs.bare.min.js";
    script.onload = resolve;
    script.onerror = () => reject(Error("无法加载本地 Excel 组件，请刷新后重试。"));
    document.head.append(script);
  });
}

function excelColor(css) {
  // Computed colors are rgb(), while the ledger's pattern variables are hex.
  const hex = css.startsWith("#") ? css.slice(1) :
    css.match(/\d+/g).slice(0, 3).map(n => Number(n).toString(16).padStart(2, "0")).join("");
  return {argb: "FF" + hex.toUpperCase()};
}

function ledgerFont(element, cache) {
  const key = [element.parentElement.className, element.tagName, element.className].join("/");
  if (!cache.fonts.has(key)) {
    const css = getComputedStyle(element);
    cache.fonts.set(key, {
      name: "Microsoft YaHei", size: parseFloat(css.fontSize) * 0.75,
      bold: Number(css.fontWeight) >= 600, color: excelColor(css.color),
    });
  }
  return cache.fonts.get(key);
}

function ledgerStyle(td, cache) {
  const header = td.tagName === "TH";
  const css = getComputedStyle(td);
  const stripe = css.getPropertyValue("--ledger-stripe").trim();
  const edge = css.getPropertyValue("--ledger-edge").trim();
  const background = header ? getComputedStyle(td.closest("thead")).backgroundColor : css.backgroundColor;
  const base = excelColor(background === "rgba(0, 0, 0, 0)" ? "#ffffff" : background);
  const border = {style: "thin", color: excelColor(edge || css.borderBottomColor)};
  return {
    font: ledgerFont(td.querySelector(".objection-preview, .text-button") || td, cache),
    alignment: {vertical: "middle", horizontal: "left", wrapText: true, indent: parseInt(css.paddingLeft) >= 10 ? 1 : 0},
    border: edge || header ? {top: border, bottom: border} : {bottom: border},
    fill: stripe ? {type: "pattern", pattern: "lightUp", fgColor: excelColor(stripe), bgColor: base}
      : {type: "pattern", pattern: "solid", fgColor: base},
  };
}

function ledgerCellValue(td, cache) {
  // Omit empty editor prompts and save indicators.
  if (td.matches(".objection-cell")) {
    const preview = td.querySelector(".objection-preview");
    return preview.querySelector(".muted") ? "" : preview.textContent;
  }
  if (td.tagName === "TH") return td.textContent.trim();
  const runs = [];
  for (const child of td.childNodes) {
    const text = child.nodeName === "UL"
      ? Array.from(child.children, li => "· " + li.textContent).join("\n")
      : child.textContent.trim();
    if (!text) continue;
    const element = child.nodeType === Node.TEXT_NODE ? td : child.querySelector(".badge") || child;
    runs.push({text: (runs.length ? "\n" : "") + text, font: ledgerFont(element, cache)});
  }
  if (runs.length === 1 && runs[0].font === ledgerFont(td, cache)) return runs[0].text;
  return runs.length ? {richText: runs} : "";
}

function appendLedgerRow(sheet, tr, cache) {
  const row = sheet.addRow([]);
  row.height = Math.min(409, tr.getBoundingClientRect().height * 0.75);
  Array.from(tr.cells).forEach((td, index) => {
    const cell = row.getCell(index + 1);
    const key = [td.tagName, tr.className, td.className].join("/");
    if (!cache.styles.has(key)) cache.styles.set(key, ledgerStyle(td, cache));
    cell.style = cache.styles.get(key);
    const value = ledgerCellValue(td, cache);
    // Excel rounds past 15 digits. Preserve those and multi-line annotations verbatim.
    if (td.matches(".amount,.balance") && typeof value === "string" &&
        /^[+−-]?[\d,]+\.\d{2}$/.test(value) && value.replace(/\D/g, "").length <= 15) {
      cell.value = Number(value.replaceAll(",", "").replace("−", "-"));
      const sign = value.startsWith("+") ? '"+"' : value.startsWith("−") ? '"−"' : "";
      const negative = value.startsWith("-") ? '"-"' : '"−"';
      cell.style = {...cell.style,
        numFmt: (sign === '"+"' ? sign : "") + '#,##0.00;' + negative + '#,##0.00;' + sign + '#,##0.00',
        alignment: {...cell.style.alignment, wrapText: false, shrinkToFit: true},
      };
    } else {
      cell.value = value;
    }
  });
  return row;
}

async function ledgerWorkbook(rows) {
  const transfers = ledgerTransfers();
  const entries = transferEntries(rows, data.links);
  const groups = entries.filter(e => e.kind === "transfer-group").length;
  if (rows.length + groups > 1048575)
    throw Error("超出 Excel 单表行数限制，请缩小筛选范围。");
  const sameView = rows.length === filteredRows.length && rows.every((r, i) => r === filteredRows[i]);
  await loadExcel();
  const book = new ExcelJS.Workbook();
  const sheet = book.addWorksheet("流水核对", {
    views: [{state: "frozen", ySplit: 1, showGridLines: false}],
    properties: {outlineLevelRow: groups ? 1 : 0, outlineProperties: {summaryBelow: false}},
    pageSetup: {orientation: "landscape", printTitlesRow: "1:1"},
  });
  const cache = {styles: new Map(), fonts: new Map()};
  const table = $("#transactions").closest("table");
  const measure = document.createElement("table");
  measure.className = "export-measure";
  measure.setAttribute("aria-hidden", "true");
  measure.style.width = table.parentElement.clientWidth + "px";
  const columns = measure.appendChild(table.querySelector("colgroup").cloneNode(true));
  const head = measure.appendChild(table.tHead.cloneNode(true));
  head.querySelectorAll("[id]").forEach(el => el.removeAttribute("id"));
  const body = measure.createTBody();
  $("#view-transactions").append(measure);
  try {
    // A different scope needs its own page layout, especially when the search has no results.
    if (!sameView) body.innerHTML = ledgerEntriesHTML(entries.slice(0, ledgerPageSize), transfers);
    const header = (sameView ? table.tHead : head).rows[0];
    appendLedgerRow(sheet, header, cache);
    const widths = Array.from(header.cells, th => th.getBoundingClientRect().width);
    measure.style.width = widths.reduce((sum, width) => sum + width, 0) + "px";
    measure.style.tableLayout = "fixed";
    columns.replaceChildren();
    widths.forEach((width, i) => {
      columns.appendChild(document.createElement("col")).style.width = width + "px";
      sheet.getColumn(i + 1).width = Math.min(255, width / 7);
    });

    // Measure the same rows as the UI in bounded batches, including collapsed detail rows.
    for (let start = 0; start < entries.length; start += ledgerPageSize) {
      const batch = entries.slice(start, start + ledgerPageSize);
      body.innerHTML = ledgerEntriesHTML(batch, transfers, true);
      let index = 0;
      for (const entry of batch) {
        appendLedgerRow(sheet, body.rows[index++], cache);
        if (entry.kind !== "transfer-group") continue;
        for (let i = 0; i < entry.rows.length; i++) {
          const row = appendLedgerRow(sheet, body.rows[index++], cache);
          row.outlineLevel = 1;
          row.hidden = !expandedTransfers.has(entry.key);
        }
      }
      exportMessage.textContent = "已处理 " + (start + batch.length) + " / " + entries.length + " 个条目";
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
  } finally {
    measure.remove();
  }
  exportMessage.textContent = "正在生成 Excel…";
  return new Blob([await book.xlsx.writeBuffer()], {
    type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
}
