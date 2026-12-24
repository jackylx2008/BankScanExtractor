"use strict";
const $ = (s) => document.querySelector(s);
const token = $('meta[name="api-token"]').content;
const escape = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
let data = {
  files: [],
  transactions: [],
  links: [],
  pages: [],
  events: [],
  corrections: [],
  ignored: [],
};
let activeView = "overview",
  listPage = 1,
  currentRecord = null,
  currentFile = null,
  imageUrl = null,
  zoom = 100,
  dirty = false,
  lastProgress = "",
  imageGeneration = 0,
  imageRotation = 0;
const pageRotations = new Map();
const expandedTransfers = new Set();
const objectionDrafts = new Map();
const selectedRecords = new Map();
const selectedBanks = new Set();
let bankOptionsKey = null;
const ledgerPageSize = 30;
let filteredRows = [];
let displayedRows = [];
const shortWarningLabels = {
  bank_file_mismatch: "页内银行与文件名不同",
  bank_name_from_filename: "银行主体采用文件名",
  bank_name_from_card: "按本方卡号归为工商银行",
  row_count_mismatch: "AI 声明行数与条目数不一致",
  low_confidence: "识别置信度较低",
};
const labels = {
  new: "未处理",
  processing: "识别中",
  partial: "部分完成",
  failed: "失败",
  done: "已完成",
  duplicate: "重复文件",
  pending: "待核对",
  verified: "已核对",
  excluded: "已排除",
  matched: "自动匹配",
  candidate: "待确认",
  confirmed: "已确认",
  rejected: "已排除",
  superseded: "已有其他关联",
};
const warningLabels = {
  bank_file_mismatch: "页内银行与文件名不同，已采用页内银行，请对照原页确认",
  bank_name_from_filename: "银行名称按全称／简称统一展示",
  bank_name_from_card: "本方卡号以 622203 开头，按卡号归为工商银行",
  row_count_mismatch:
    "本页 AI 声明行数与实际返回条目不一致，请逐页检查是否漏行或重复",
  low_confidence: "识别置信度较低",
  unknown_direction: "收支方向待核对",
  missing_bank_name: "缺少银行名称",
  missing_account_full_name: "缺少户名",
  missing_account_number: "缺少完整账号",
  missing_amount: "缺少金额",
  missing_currency: "缺少币种",
  missing_transaction_time: "缺少交易日期",
  invalid_amount: "原金额识别无效",
  invalid_balance: "原余额识别无效",
  invalid_transaction_time: "交易时间格式无效",
  invalid_posting_date: "记账日期格式无效",
  invalid_currency: "币种代码无效",
  masked_or_uncertain_account: "账号不完整或含不确定字符",
  negative_amount_in_source: "原始金额包含负号，请核对收支方向",
};
const fieldLabels = {
  bank_name: "银行名称",
  account_full_name: "本方完整户名",
  account_number: "本方完整账号",
  card_number: "本方完整卡号",
  transaction_time: "交易日期 / 时间",
  posting_date: "记账日期",
  direction: "收支方向",
  amount: "发生金额",
  currency: "币种代码",
  balance: "交易后余额",
  counterparty: "对方完整户名",
  counterparty_account: "对方完整账号",
  counterparty_bank: "对方银行",
  channel: "交易渠道",
  transaction_reference: "交易流水号",
  merchant: "商户",
  transaction_location: "交易场所",
  summary: "摘要 / 附言",
};
function badge(status) {
  const color = ["done", "verified", "confirmed"].includes(status)
    ? "green"
    : ["partial", "candidate", "pending"].includes(status)
      ? "amber"
      : ["failed", "rejected"].includes(status)
        ? "red"
        : "blue";
  return `<span class="badge ${color}">${escape(labels[status] || status)}</span>`;
}
function notice(text, error = false) {
  $("#notice").hidden = false;
  $("#notice").className = error ? "error" : "";
  $("#notice").textContent = text;
}
async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Workbench-Token": token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let result;
    try {
      result = await response.json();
    } catch {
      throw Error("服务请求失败");
    }
    throw Error(result.error || "服务请求失败");
  }
  return response.json();
}
async function download(name) {
  try {
    const r = await fetch("/api/download?name=" + encodeURIComponent(name), {
      headers: { "X-Workbench-Token": token },
    });
    if (!r.ok) throw Error("导出失败");
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = name + ".jsonl";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    notice(e.message, true);
  }
}
function empty(title, detail = "") {
  return `<div class="empty"><strong>${escape(title)}</strong>${escape(detail)}</div>`;
}
function render() {
  renderWorkspace();
  const pending = data.transactions.filter(
    (r) => r.review_status === "pending",
  ).length;
  $("#file-count").textContent = data.files.length;
  $("#row-count").textContent = data.transactions.filter(
    (r) => r.review_status !== "excluded",
  ).length;
  $("#review-count").textContent = pending;
  $("#pending-count").textContent = pending;
  $("#link-count").textContent = data.links.filter(
    (l) => !["rejected", "superseded"].includes(l.status),
  ).length;
  $("#files").innerHTML = data.files.length
    ? data.files.map((f) => {
        const scan = f.scanned || f.status === "duplicate" ? "" :
          `<button class="text-button" data-scan-file="${f.file_id}" ${$("#start").disabled ? "disabled" : ""}>${f.done_pages ? "继续识别" : "单独识别"}</button>`;
        const review = f.human_reviewed ? '<small class="inflow">已人工审核</small>' :
          f.scanned ? "<small>待人工审核</small>" : "";
        return `<tr>
          <td class="file-name"><span class="file-icon">PDF</span>${escape(f.name)}<small>${(f.size / 1024 / 1024).toFixed(2)} MB${f.error ? " · " + escape(f.error) : ""}</small></td>
          <td>${escape(f.bank_name || "—")}</td>
          <td>${f.done_pages || 0} / ${f.page_count || "—"}</td>
          <td>${badge(f.status)}${review}${f.warning_pages ? `<small>${f.warning_pages} 页有识别提示</small>` : ""}</td>
          <td><div class="actions">${scan}<button class="text-button" data-file="${f.file_id}">查看原页 ↗</button></div></td>
        </tr>`;
      }).join("")
    : `<tr><td colspan="5">${empty("未找到 PDF", "请检查输入目录或指定的 PDF 清单。")}</td></tr>`;
  $("#ignored").textContent = data.ignored.length
    ? `已跳过 ${data.ignored.length} 个指向目录外的文件：${data.ignored.join("、")}`
    : data.workspace?.source_files?.length
      ? `指定 PDF：${data.workspace.source_files.join("、")}；不扫描同目录其他文件。`
      : "在输入目录添加 PDF 后点击刷新。扫描与审核状态保存在该目录的 pdf_scan_index.json。";
  renderBankFilter();
  renderTransactions();
  renderLinks();
  renderRefunds();
  renderHistory();
  if (typeof renderPageReview === "function") renderPageReview();
}
function renderWorkspace() {
  const workspace = data.workspace;
  if (!workspace) return;
  const select = $("#workspace-switch");
  const optionsKey = JSON.stringify(workspace.choices);
  if (select.dataset.optionsKey !== optionsKey) {
    select.innerHTML = workspace.choices.map((item) =>
      `<option value="${escape(item.id)}">${escape(item.name)}</option>`
    ).join("");
    select.dataset.optionsKey = optionsKey;
  }
  select.value = workspace.id;
  $("#workspace-location").textContent = `数据保存于：${workspace.output_dir}`;
  $("#workspace-location").title = `PDF 目录：${workspace.input_dir}\n数据目录：${workspace.output_dir}`;
  $("#input-policy").textContent = workspace.source_files?.length
    ? "仅处理本资料库指定的 PDF"
    : "当前目录下的全部 PDF";
  $("#workspace-bar").hidden = false;
  document.title = `BankScanExtractor · ${workspace.name} · 银行流水扫描核对`;
}
function renderBankFilter() {
  const banks = [...new Set(data.transactions.map((r) => r.bank_name || ""))].sort();
  for (const bank of selectedBanks)
    if (!banks.includes(bank)) selectedBanks.delete(bank);
  const key = JSON.stringify(banks);
  if (key !== bankOptionsKey) {
    $("#bank-options").innerHTML = banks.map((bank) =>
      `<label><input type="checkbox" value="${escape(bank)}">${escape(bank || "未知银行")}</label>`
    ).join("");
    bankOptionsKey = key;
  }
  for (const input of $("#bank-options").querySelectorAll("input"))
    input.checked = selectedBanks.has(input.value);
  const names = [...selectedBanks].sort().map((n) => n || "未知银行");
  $("#bank-filter-label").textContent = names.length
    ? names.length <= 2 ? names.join("、") : `已选 ${names.length} 家银行`
    : "全部银行";
  $("#bank-filter-label").title = names.length ? names.join("、") : "全部银行（可多选）";
}
function ledgerTransfers() {
  const transferRows = new Map();
  for (const link of data.links) {
    if (["matched", "confirmed"].includes(link.status)) {
      transferRows.set(link.outflow_id, link);
      transferRows.set(link.inflow_id, link);
    }
  }
  return transferRows;
}
function filteredLedgerRows() {
  const q = $("#search").value.toLowerCase(),
    dir = $("#direction-filter").value,
    review = $("#review-filter").value,
    refundFilter = $("#refund-filter").value,
    mergeFilter = $("#merge-filter");
  mergeFilter.hidden = !data.transactions.some((r) => r.merged_sources?.length);
  const matchesAmount = amountPredicate();
  const rows = data.transactions.filter(
    (r) =>
      (review || r.review_status !== "excluded") &&
      (!selectedBanks.size || selectedBanks.has(r.bank_name || "")) &&
      (!dir || r.direction === dir) &&
      (!matchesAmount || matchesAmount(r.amount)) &&
      (!review || r.review_status === review) &&
      (mergeFilter.value !== "differences" || Object.keys(r.merge_differences || {}).length) &&
      (refundFilter !== "hide_full" || !r.is_cancelled_refund) &&
      (!q ||
        Object.keys(fieldLabels).some((k) =>
          String(r[k] || "")
            .toLowerCase()
            .includes(q),
        )),
  );
  rows.sort(compareLedgerRows);
  return rows;
}
function ledgerEntriesHTML(entries, transfers, includeDetails) {
  return entries.map((e) => e.kind === "transfer-group"
    ? transferGroupHTML(e, transfers, includeDetails)
    : ledgerRowHTML(e, transfers)).join("");
}
function renderTransactions() {
  for (const id of selectedRecords.keys()) {
    const row = data.transactions.find((r) => r.transaction_id === id);
    if (!row || row.review_status !== "pending") selectedRecords.delete(id);
  }
  const transferRows = ledgerTransfers();
  filteredRows = filteredLedgerRows();
  const entries = transferEntries(filteredRows, data.links);
  const max = Math.max(1, Math.ceil(entries.length / ledgerPageSize));
  listPage = Math.min(listPage, max);
  const pageEntries = entries.slice((listPage - 1) * ledgerPageSize, listPage * ledgerPageSize);
  displayedRows = pageEntries.flatMap((e) =>
    e.kind === "transfer-group"
      ? expandedTransfers.has(e.key)
        ? e.rows
        : []
      : [e],
  );
  $("#transactions").innerHTML = entries.length
    ? ledgerEntriesHTML(pageEntries, transferRows)
    : `<tr><td colspan="11">${empty("暂无流水记录")}</td></tr>`;
  $("#result-count").textContent =
    `共 ${filteredRows.length} 条流水，合并展示为 ${entries.length} 个条目 · 每页 ${ledgerPageSize} 个条目`;
  $("#page-number").textContent = `${listPage} / ${max}`;
  $("#prev").disabled = listPage <= 1;
  $("#next").disabled = listPage >= max;
  updateSelection();
  if (typeof updateObjectionSaveButton === "function") updateObjectionSaveButton();
}
function ledgerRowHTML(r, transferRows) {
  return `<tr class="${r.is_cancelled_refund ? "cancelled-refund" : r.refund_pair_type === "partial" ? "refund-difference" : transferRows.has(r.transaction_id) ? "bank-transfer" : ""}"><td>${escape(r.transaction_time || "日期待核对")}<small>${escape(r.bank_name)} · 第 ${r.page_number} 页 / 第 ${r.row_index} 行</small></td><td>${escape(r.account_full_name || "户名待核对")}<small>账号：${escape(r.account_number || "待核对")}</small><small>卡号：${escape(r.card_number || "未识别")}</small></td><td class="party-cell"><span class="party-name" title="${escape(r.counterparty || "")}">${escape(r.counterparty || "—")}</span><small title="${escape(r.counterparty_account)}">${escape(r.counterparty_account)}</small></td><td class="amount ${r.direction}">${r.direction === "inflow" ? "+" : r.direction === "outflow" ? "−" : ""}${escape(formatMoney(r.amount) || "待核对")}${moneyMeta(r.amount, r.currency)}</td><td class="balance" title="原始流水记载的交易后卡余额">${balanceText(r)}${moneyMeta(r.balance, r.currency)}</td><td class="summary-cell">${escape(r.summary || "—")}${refundNote(r)}${transferNote(r, transferRows.get(r.transaction_id))}</td><td class="location-cell">${escape(r.transaction_location || "—")}</td>${objectionCell(r)}${objectionCell(r, "explanation")}<td class="review-cell">${reviewCell(r)}</td><td class="review-action-cell"><button class="text-button" data-record="${r.transaction_id}" title="查看原始 PDF；已核对条目仍可打开">核对 →</button></td></tr>`;
}
function transferGroupHTML(group, transferRows, includeDetails = expandedTransfers.has(group.key)) {
  const open = expandedTransfers.has(group.key);
  const accounts = [...group.accounts.values()];
  const party = (items) => items.map(({row}) =>
    `${escape(row.bank_name)} · ${escape(row.account_full_name)}<small>账号：${escape(row.account_number)}</small><small>卡号：${escape(row.card_number || "未识别")}</small>`
  ).join("");
  const sources = accounts.filter((a) => a.net < 0n),
    destinations = accounts.filter((a) => a.net > 0n);
  const key = escape(group.key);
  const paths = group.paths.map((p) =>
    `<small title="${escape(p.out.account_number)} → ${escape(p.inc.account_number)}">${escape(p.out.bank_name)} → ${escape(p.inc.bank_name)}：${formatMoney(centsValue(p.cents))}</small>`
  ).join("");
  return (
    `<tr class="bank-transfer transfer-group"><td>${escape(group.day)}<small>同日关联转账 · ${group.pairs.length} 笔 · ${group.rows.length} 条原流水</small></td><td>${party(sources.length ? sources : accounts)}</td><td>${destinations.length ? party(destinations) : "同日转入转出相抵"}</td><td class="amount" title="同日各卡转入转出相抵后的净转移金额，中转不重复累计">${formatMoney(group.amount)}${moneyMeta(group.amount, group.currency)}<small>净转移金额</small></td><td>各卡余额<small>展开明细查看</small></td><td>同日同一人的银行卡转账${paths}<small>中转抵销；各笔原流水保留</small></td><td>交易场所见明细</td><td>质证按原流水记录<small>展开后分别填写</small></td><td>说明按原流水记录<small>展开后分别填写</small></td><td class="review-cell">转账关联已确认<small>原流水核对状态见明细</small></td><td class="review-action-cell"><button class="text-button" data-transfer-review="${group.rows[0].transaction_id}" title="查看首笔原页；展开后可逐笔核对">核对 →</button><button class="text-button" data-transfer-group="${key}">${open ? "收起" : "展开"}</button></td></tr>` +
    (includeDetails ? group.rows.map((r) => ledgerRowHTML(r, transferRows)).join("") : "")
  );
}
function visibleWarnings(row) {
  if (row.review_status === "verified") return [];
  return (row.warnings || []).filter(
    (w) =>
      w !== "bank_name_from_filename" &&
      !(w === "row_count_mismatch" && pageCountChecked(row)),
  );
}
function pageCountChecked(row) {
  return data.transactions
    .filter(
      (r) => r.file_id === row.file_id && r.page_number === row.page_number,
    )
    .every((r) => ["verified", "excluded"].includes(r.review_status));
}
function countWarningLabel(row) {
  const p = data.pages.find(
    (p) => p.file_id === row.file_id && p.page_number === row.page_number,
  );
  return p
    ? `AI自报 ${p.declared_row_count} 条／返回 ${p.extracted_row_count ?? "—"} 条`
    : "AI 自报行数不一致（待对照原页）";
}
function warningDescription(row, code) {
  if (code === "row_count_mismatch") {
    const page = data.pages.find(
      (p) => p.file_id === row.file_id && p.page_number === row.page_number,
    );
    return page
      ? `AI自报 ${page.declared_row_count} 条，实际返回 ${page.extracted_row_count ?? page.declared_row_count} 条；请对照原页确认，并不代表必然漏条。`
      : "AI自报行数与返回条数不一致，请对照原页确认，不代表必然漏条";
  }
  return warningLabels[code] || code;
}
function reviewCell(row) {
  const warnings = visibleWarnings(row);
  const sources = row.merged_sources?.length
    ? `<small>${Object.keys(row.merge_differences || {}).length ? "双源字段有差异" : "双源"}</small>`
    : "";
  return `<label class="review-check"><input type="checkbox" data-select-record="${row.transaction_id}" aria-label="勾选第 ${row.page_number} 页第 ${row.row_index} 条" ${selectedRecords.has(row.transaction_id) ? "checked" : ""} ${row.review_status !== "pending" ? "disabled" : ""}>${badge(row.review_status)}</label>${
    warnings.length
      ? `<ul class="row-warnings">${warnings
          .map(
            (w) =>
              `<li title="${escape(warningDescription(row, w))}">${escape(w === "row_count_mismatch" ? countWarningLabel(row) : shortWarningLabels[w] || warningLabels[w] || w)}</li>`,
          )
          .join("")}</ul>`
      : ""
  }${sources}`;
}
function noteKey(id, field = "objection") {
  return field === "objection" ? id : `${field}:${id}`;
}
function objectionCell(row, field = "objection") {
  const label = field === "explanation" ? "说明" : "质证";
  const draft = objectionDrafts.get(noteKey(row.transaction_id, field));
  const text = draft ? draft.text : row[field] || "";
  return `<td class="objection-cell"><button type="button" class="objection-preview" data-${field}="${row.transaction_id}" aria-label="编辑第 ${row.page_number} 页第 ${row.row_index} 条${label}" title="点击编辑${label}内容">${text ? escape(text) : `<span class="muted">输入${label}内容</span>`}</button><div class="objection-footer"><span class="objection-status" role="status">${draft ? (draft.error ? "保存失败" : "未保存") : row[field + "_updated_at"] ? "已保存" : ""}</span></div></td>`;
}
function objectionStatus(id, text, error = "", field = "objection") {
  const cell = document
    .querySelector(`[data-${field}="${id}"]`)
    ?.closest("td");
  if (cell) {
    const status = cell.querySelector(".objection-status");
    status.textContent = text;
    status.title = error;
  }
}
function updateSelection() {
  const count = selectedRecords.size;
  $("#verify-selected").disabled = count === 0;
  $("#verify-selected").textContent =
    `多选条目通过核对${count ? "（" + count + "）" : ""}`;
  $("#selection-count").textContent = count
    ? `已勾选 ${count} 条（包含其他页的选择）`
    : "勾选核对状态中的条目，可跨页选择";
  const eligible = displayedRows.filter((r) => r.review_status === "pending");
  const selected = eligible.filter((r) =>
    selectedRecords.has(r.transaction_id),
  ).length;
  $("#select-page").disabled = eligible.length === 0;
  $("#select-page").checked =
    eligible.length > 0 && selected === eligible.length;
  $("#select-page").indeterminate = selected > 0 && selected < eligible.length;
}
function linkTransaction(id) {
  const r = data.transactions.find((r) => r.transaction_id === id);
  if (!r) return "";
  return `<div class="link-transaction"><strong>${escape(r.account_full_name)} <span class="muted">${escape(r.bank_name)}</span></strong>账号：${escape(r.account_number)}<small>卡号：${escape(r.card_number || "未识别")}</small><small>${escape(r.transaction_time)} · ${r.direction === "outflow" ? "转出" : "转入"} ${escape(moneyInline(r.amount))} ${escape(r.currency)} · 卡余额 ${balanceText(r)}</small><small>对方：${escape(r.counterparty || "未识别")} · ${escape(r.counterparty_account || "账号未识别")}</small><small>${escape(r.merchant)} · ${escape(r.summary)}</small><small>${escape(r.source_file)} · 第 ${r.page_number} 页，第 ${r.row_index} 条</small><button class="text-button" data-record="${r.transaction_id}">对照原页 ↗</button></div>`;
}
function balanceText(row) {
  return row.balance === "" || row.balance == null
    ? "—"
    : escape(formatMoney(row.balance));
}
function transferNote(row, link) {
  if (!link) return "";
  return `<small class="transfer-note">银行卡转账 · ${row.transaction_id === link.outflow_id ? "转出" : "转入"} · ${link.status === "confirmed" ? "已人工确认" : "自动匹配"}</small>`;
}
function refundNote(row) {
  if (row.refund_id)
    return `<small class="refund-note">${row.refund_pair_type === "full" ? "全额退款 · 已抵消" : "部分退款 · 已人工确认"} · ${row.refund_role === "original" ? "原支出" : "退款收入"}${row.refund_pair_type === "partial" ? " · 未退差额 " + escape(row.refund_difference) : ""}</small>`;
  return row.refund_review_required
    ? '<small class="refund-note">可能退款 · 需要人工核对，尚未入库</small>'
    : "";
}
function renderRefunds() {
  const result = data.refunds || {
    links: [],
    candidates: [],
    checked_count: 0,
    window_days: 31,
  };
  const candidates = result.candidates.filter((p) => p.status === "candidate");
  $("#refund-summary").textContent =
    `已检查 ${result.checked_count} 条 · 关联 ${result.links.length} 组 · 待核对 ${candidates.length} 项 · ${result.window_days} 天窗口`;
  function card(p) {
    return `<article class="link-card"><div class="link-top"><h2>${p.pair_type === "partial" ? "可能部分退款" : "全额退款"} · ${escape(moneyInline(p.received_amount))} ${escape(p.currency)}</h2>${badge(p.status)}</div><p class="refund-formula">原支出 ${escape(moneyInline(p.original_amount))} − 退回 ${escape(moneyInline(p.received_amount))} = 未退差额 ${escape(moneyInline(p.difference))}（${escape(p.difference_percent)}%）</p><div class="link-pair">${linkTransaction(p.outflow_id)}<div class="link-arrow">↩</div>${linkTransaction(p.inflow_id)}</div><p class="section-note">${escape(p.evidence)} · 相隔 ${p.day_gap} 天。${p.chronology_certain ? "有先支后收的时间或原页行序依据。" : "同日缺少精确时间，必须人工核对先后。"}${!p.refund_explicit ? "收入摘要未明确写退款，仅为对手及金额相近的候选。" : ""}${p.pair_type === "partial" && p.status !== "confirmed" ? "需要人工核对，确认前不写入退款关联库。" : ""}</p><div class="actions"><button class="button subtle" data-refund="${p.refund_id}" data-status="${p.status === "rejected" ? "candidate" : "rejected"}">${p.status === "rejected" ? "重新列为候选" : "排除此退款关联"}</button>${p.status !== "confirmed" ? `<button class="button primary" data-refund="${p.refund_id}" data-status="confirmed">人工确认退款并入库</button>` : ""}</div></article>`;
  }
  $("#refund-candidates").innerHTML = result.candidates.length
    ? result.candidates.map(card).join("")
    : empty(
        "暂无需要核对的退款候选",
        "未找到同时符合双方身份、先支后收及差额不超过 5% 的未匹配部分退款。",
      );
  $("#refund-links").innerHTML = result.links.length
    ? result.links.map(card).join("")
    : empty("暂无已关联退款");
}
function renderLinks() {
  $("#links").innerHTML = data.links.length
    ? data.links
        .map(
          (l) =>
            `<article class="link-card"><div class="link-top"><h2>${escape(moneyInline(l.amount))} <span class="muted">${escape(l.currency)}</span></h2>${badge(l.status)}</div><div class="link-pair">${linkTransaction(l.outflow_id)}<div class="link-arrow">→</div>${linkTransaction(l.inflow_id)}</div><div class="link-bottom"><span>${escape(l.evidence)} · 日期相差 ${l.day_gap} 天</span><div class="actions"><button class="button subtle" data-link="${l.link_id}" data-status="rejected">排除关联</button><button class="button primary" data-link="${l.link_id}" data-status="confirmed">确认关联</button></div></div></article>`,
        )
        .join("")
    : empty("暂无转账关联", "完成识别后，根据完整账号、金额、币种和日期匹配。");
}
function dateLabel(value) {
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}
function renderHistory() {
  const events = {
    scan_started: "开始扫描",
    duplicate_skipped: "已处理或内容重复，跳过文件",
    scan_finished: "扫描结束",
    scan_cancelled: "停止识别",
    scan_failed: "扫描失败",
    refund_reviewed: "人工核对退款关联",
  };
  const items = [
    ...data.events.map((e) => ({
      at: e.at,
      title: events[e.action] || e.action,
      detail:
        e.name ||
        e.error ||
        (e.action === "refund_reviewed"
          ? `${e.pair_type === "partial" ? "部分退款" : "全额退款"} · ${labels[e.status] || e.status} · ${e.refund_id}`
          : e.action === "scan_finished"
            ? `完成 ${e.completed} 页 · 失败 ${e.errors} 页 · 跳过 ${e.skipped} 个文件`
            : `已选择 ${e.selected ?? "—"} 个文件`),
    })),
    ...data.corrections.map((c) => ({
      at: c.at,
      title: `人工修订 · 第 ${c.revision} 版`,
      detail: `${c.after.account_full_name} · ${c.after.account_number} · ${c.after.transaction_time}`,
    })),
  ].sort((a, b) => b.at.localeCompare(a.at));
  $("#history").innerHTML = items.length
    ? items
        .map(
          (e) =>
            `<div class="history-item">${escape(e.title)}<small>${escape(dateLabel(e.at))} · ${escape(e.detail)}</small></div>`,
        )
        .join("")
    : empty("暂无处理记录", "识别、跳过重复文件和人工修订都会在本地留存。");
}
async function refresh() {
  try {
    data = await api("/api/data");
    render();
    if (data.export_warning)
      notice("数据库已保存；部分导出文件暂时被占用，下载时将重新生成。", true);
  } catch (e) {
    notice(e.message, true);
  }
}
function switchView(view) {
  activeView = view;
  $("#export").hidden = view === "transactions";
  document
    .querySelectorAll(".view")
    .forEach((el) => (el.hidden = el.id !== "view-" + view));
  document
    .querySelectorAll(".nav")
    .forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  const titles = {
    overview: [
      "识别任务",
      "让每一笔流水，有据可查。",
      "从扫描件提取结构化流水，在原页旁完成核对。",
    ],
    transactions: [
      "流水核对",
      "对照原件，逐笔确认。",
      "完整保留姓名、账号、金额与原始出处。",
    ],
    links: [
      "转账关联",
      "让往来记录，相互印证。",
      "关联转出与转入，保留判断依据，由你确认。",
    ],
    history: [
      "处理记录",
      "每一次处理，都有记录。",
      "追溯识别任务、重复文件与人工修订。",
    ],
    refunds: [
      "退款核对",
      "核对往返，保留差额。",
      "全额退款标记斜线；部分退款由你逐项确认。",
    ],
  };
  $("#view-name").textContent = titles[view][0];
  $("#heading").textContent = titles[view][1];
  $("#subtitle").textContent = titles[view][2];
}
async function loadImage() {
  if (!currentFile) return;
  renderPageTools();
  const generation = ++imageGeneration;
  const pageKey = `${currentFile.file_id}:${$("#source-page").value}`;
  const rotation = pageRotations.has(pageKey)
    ? pageRotations.get(pageKey)
    : "auto";
  $("#image-status").hidden = false;
  $("#image-status").textContent = "正在载入原页…";
  $("#source-image").hidden = true;
  try {
    const r = await fetch(
      `/api/page?file_id=${currentFile.file_id}&page=${$("#source-page").value}&rotation=${rotation}`,
      { headers: { "X-Workbench-Token": token } },
    );
    if (!r.ok) {
      const err = await r.json();
      throw Error(err.error);
    }
    const blob = await r.blob();
    if (generation !== imageGeneration) return;
    imageRotation = Number(r.headers.get("X-Preview-Rotation") || 0);
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = URL.createObjectURL(blob);
    $("#source-image").src = imageUrl;
    $("#source-image").hidden = false;
    $("#image-status").hidden = true;
    setZoom(100);
  } catch (e) {
    if (generation === imageGeneration)
      $("#image-status").textContent = e.message;
  }
}
function setZoom(value) {
  zoom = Math.min(300, Math.max(50, value));
  $("#source-image").style.width = zoom + "%";
  $("#zoom-label").textContent = zoom + "%";
}
function fillForm(row) {
  currentRecord = row;
  dirty = false;
  $("#no-record").hidden = !!row;
  $("#edit-form").hidden = !row;
  $("#save-message").textContent = "";
  if (!row) return;
  const evidence = row.merged_sources || [];
  $("#merged-evidence").hidden = !evidence.length;
  $("#merged-source-details").innerHTML = evidence.map((source) =>
    `<p><button type="button" class="text-button" data-file="${escape(source.file_id)}" data-source-page="${source.page_number}" data-source-row="${source.row_index}">查看另一来源 ↗</button> ${escape(source.source_file)} · 第 ${source.page_number} 页 / 第 ${source.row_index} 行</p>`,
  ).join("") + Object.entries(row.merge_differences || {}).map(([key, values]) =>
    `<p>${escape(fieldLabels[key] || ({ objection: "质证", explanation: "说明" })[key] || key)}<br>主来源记录 ${escape(values.primary)}<br>另一来源记录 ${escape(values.secondary)}</p>`,
  ).join("");
  $("#exclude-record").textContent =
    row.review_status === "excluded" ? "恢复此条" : "排除此条";
  $("#record-status").innerHTML = badge(row.review_status);
  $("#edit-fields").innerHTML = Object.entries(fieldLabels)
    .map(
      ([key, label]) =>
        `<label class="${["summary", "account_number", "card_number", "counterparty_account"].includes(key) ? "wide" : ""}">${label}${key === "direction" ? `<select name="${key}"><option value="unknown">方向待核对</option><option value="inflow">收入</option><option value="outflow">支出</option></select>` : key === "summary" ? `<textarea name="${key}">${escape(row[key])}</textarea>` : `<input name="${key}" value="${escape(["amount", "balance"].includes(key) ? formatMoney(row[key]) : row[key])}" autocomplete="off" ${["amount", "balance"].includes(key) ? 'inputmode="decimal"' : ""}>`}</label>`,
    )
    .join("");
  $("#edit-form").elements.direction.value = row.direction;
  $("#record-warnings").textContent = visibleWarnings(row)
    .map((w) => warningDescription(row, w))
    .join("；");
  $("#raw-record").textContent = JSON.stringify(row.raw_record, null, 2);
  const history = data.corrections.filter(
    (c) => c.transaction_id === row.transaction_id,
  );
  $("#record-history").innerHTML = history.length
    ? history
        .map(
          (c) =>
            `<div class="history-item">${escape(dateLabel(c.at))} · 第 ${c.revision} 版<pre>${escape(JSON.stringify(c.after, null, 2))}</pre></div>`,
        )
        .join("")
    : "暂无人工修订。";
}
async function openReview(row, file, sourcePage = 1, sourceRow = 0) {
  if (dirty && !confirm("存在尚未保存的修改，确定切换吗？")) return;
  currentFile = file ||
    data.files.find((f) => f.file_id === row.file_id) || {
      file_id: row.file_id,
      name: row.source_file,
      page_count: Math.max(
        row.page_number,
        ...data.pages
          .filter((p) => p.file_id === row.file_id)
          .map((p) => p.page_number),
      ),
    };
  fillForm(row);
  $("#review-title").textContent = row
    ? "原页对照 · 第 " + row.row_index + " 行"
    : "查看扫描原件";
  $("#review-source").textContent =
    currentFile.name +
    (row ? ` · 正在编辑第 ${row.page_number} 页，第 ${row.row_index} 条`
      : sourceRow ? ` · 第 ${sourcePage} 页，第 ${sourceRow} 条` : "");
  const count = currentFile.page_count || 1;
  $("#source-page").innerHTML = Array.from(
    { length: count },
    (_, i) => `<option value="${i + 1}">第 ${i + 1} / ${count} 页</option>`,
  ).join("");
  $("#source-page").value = row ? row.page_number : sourcePage;
  imageRotation = 0;
  if (!$("#review-dialog").open) $("#review-dialog").showModal();
  await loadImage();
}
function renderPageTools() {
  if (!currentFile) return;
  const number = Number($("#source-page").value);
  const page = data.pages.find(
    (p) => p.file_id === currentFile.file_id && p.page_number === number,
  );
  const rows = data.transactions.filter(
    (r) => r.file_id === currentFile.file_id && r.page_number === number,
  );
  const mergedCount = data.transactions.reduce((count, row) => count + (row.merged_sources || [])
    .filter((source) => source.file_id === currentFile.file_id && source.page_number === number).length, 0);
  const needsReview = (!rows.length && !mergedCount) || rows.some((r) => r.review_status === "pending");
  const warnings = [
    ...new Set([
      ...(needsReview ? page?.warnings || [] : []),
      ...rows.flatMap(visibleWarnings),
    ]),
  ]
    .map((w) => warningLabels[w] || w)
    .join("；");
  $("#page-note").textContent = page
    ? `本页保存 ${rows.filter((r) => r.review_status !== "excluded").length} 条流水。${mergedCount ? `另有 ${mergedCount} 条已合并至双源条目。` : ""}${page.error || warnings || (needsReview ? "请逐行对照扫描件。" : "")}`
    : "本页尚未识别。";
  $("#page-raw").textContent =
    page?.raw_response || page?.error || "尚无 AI 输出。";
  $("#page-records").innerHTML =
    '<option value="">选择记录</option>' +
    rows
      .map(
        (r) =>
          `<option value="${r.transaction_id}">第 ${r.row_index} 条 · ${escape(r.transaction_time || "日期待核对")} · ${escape(r.amount || "金额待核对")} · ${escape(labels[r.review_status])}</option>`,
      )
      .join("");
  $("#page-records").value =
    currentRecord?.page_number === number ? currentRecord.transaction_id : "";
  $("#add-record").disabled = !page || page.status !== "done" || mergedCount > 0;
}
function closeReview() {
  if (dirty && !confirm("存在尚未保存的修改，确定关闭吗？")) return;
  dirty = false;
  imageGeneration++;
  $("#review-dialog").close();
}
async function saveRecord(verified) {
  if (!currentRecord) return;
  const changes = Object.fromEntries(new FormData($("#edit-form")));
  $("#save").disabled = $("#verify").disabled = true;
  try {
    const row = await api("/api/edit", {
      transaction_id: currentRecord.transaction_id,
      revision: currentRecord.revision,
      changes,
      verified,
    });
    await refresh();
    fillForm(row);
    renderPageTools();
    $("#save-message").className = "";
    $("#save-message").textContent = verified
      ? "已保存并标记为已核对。"
      : "修改已保存，保留为待核对。";
  } catch (e) {
    $("#save-message").className = "error";
    $("#save-message").textContent = e.message;
  } finally {
    $("#save").disabled = $("#verify").disabled = false;
  }
}
document.addEventListener("click", async (event) => {
  const b = event.target.closest("button");
  if (!b) return;
  if (b.dataset.transferGroup) {
    const key = b.dataset.transferGroup;
    if (expandedTransfers.has(key)) expandedTransfers.delete(key);
    else expandedTransfers.add(key);
    renderTransactions();
  }
  if (b.dataset.transferReview)
    await openReview(data.transactions.find((r) => r.transaction_id === b.dataset.transferReview));
  if (b.dataset.objection) openObjectionEditor(b.dataset.objection);
  if (b.dataset.explanation) openObjectionEditor(b.dataset.explanation, "explanation");
  if (b.dataset.view) switchView(b.dataset.view);
  if (b.dataset.scanFile) await startScan(b.dataset.scanFile);
  if (b.dataset.record)
    await openReview(
      data.transactions.find((r) => r.transaction_id === b.dataset.record),
    );
  if (b.dataset.file)
    await openReview(
      null,
      data.files.find((f) => f.file_id === b.dataset.file),
      Number(b.dataset.sourcePage || 1),
      Number(b.dataset.sourceRow || 0),
    );
  if (b.dataset.download) await download(b.dataset.download);
  if (b.dataset.refund) {
    const pair = [
      ...(data.refunds?.links || []),
      ...(data.refunds?.candidates || []),
    ].find((p) => p.refund_id === b.dataset.refund);
    if (!pair) return;
    if (
      b.dataset.status === "confirmed" &&
      !confirm(
        `请核对双方账号、原页及先后顺序。确认将 ${pair.original_amount} 支出与 ${pair.received_amount} 退款关联入库，未退差额 ${pair.difference}（${pair.difference_percent}%）？`,
      )
    )
      return;
    try {
      await api("/api/refund", {
        refund_id: pair.refund_id,
        status: b.dataset.status,
        fingerprints: pair.fingerprints,
      });
      await refresh();
    } catch (e) {
      notice(e.message, true);
    }
  }
  if (b.dataset.link) {
    try {
      await api("/api/link", {
        link_id: b.dataset.link,
        status: b.dataset.status,
      });
      await refresh();
    } catch (e) {
      notice(e.message, true);
    }
  }
});
$("#refresh").onclick = refresh;
$("#workspace-switch").onchange = async (event) => {
  const key = event.target.value;
  if (key === data.workspace?.id) return;
  event.target.disabled = true;
  try {
    await saveObjections();
    notice("正在打开独立资料库…");
    const result = await api("/api/open-workspace", {workspace_id: key});
    window.location.assign(result.url);
  } catch (e) {
    notice(e.message, true);
    event.target.value = data.workspace.id;
  } finally {
    event.target.disabled = false;
  }
};
document.addEventListener("change", (event) => {
  const id = event.target.dataset.selectRecord;
  if (!id) return;
  const row = data.transactions.find((r) => r.transaction_id === id);
  if (event.target.checked) selectedRecords.set(id, row.revision);
  else selectedRecords.delete(id);
  updateSelection();
});
$("#select-page").onchange = (event) => {
  for (const row of displayedRows.filter(
    (r) => r.review_status === "pending",
  )) {
    if (event.target.checked)
      selectedRecords.set(row.transaction_id, row.revision);
    else selectedRecords.delete(row.transaction_id);
  }
  renderTransactions();
};
$("#verify-selected").onclick = async () => {
  const records = [...selectedRecords].map(([transaction_id, revision]) => ({
    transaction_id,
    revision,
  }));
  if (
    !records.length ||
    !confirm(
      `确认已人工核对选中的 ${records.length} 条记录，并统一标记为已核对？`,
    )
  )
    return;
  $("#verify-selected").disabled = true;
  try {
    await saveObjections();
    const result = await api("/api/verify-selected", { records });
    selectedRecords.clear();
    await refresh();
    notice(`已将 ${result.verified_count} 条记录标记为已核对。`);
  } catch (e) {
    notice(e.message, true);
    updateSelection();
  }
};
function applySidebar(collapsed) {
  document.body.classList.toggle("workspace-collapsed", collapsed);
  $(".sidebar").inert = collapsed;
  $("#sidebar-toggle").setAttribute("aria-expanded", String(!collapsed));
  $("#sidebar-toggle").setAttribute(
    "aria-label",
    collapsed ? "展开工作空间导航" : "收起工作空间导航",
  );
}
try {
  applySidebar(localStorage.getItem("bankscan-sidebar-collapsed") === "true");
} catch {
  applySidebar(false);
}
$("#sidebar-toggle").onclick = () => {
  const collapsed = !document.body.classList.contains("workspace-collapsed");
  applySidebar(collapsed);
  try {
    localStorage.setItem("bankscan-sidebar-collapsed", String(collapsed));
  } catch {
    /* 浏览器禁用存储时仍可收起导航。 */
  }
};
$("#export").onclick = () => download("transactions");
$("#start").onclick = () => startScan();
async function startScan(fileId) {
  try {
    await api("/api/start", fileId ? {file_id: fileId} : {});
    $("#notice").hidden = true;
    await poll();
  } catch (e) {
    notice(e.message, true);
  }
}
$("#stop").onclick = async () => {
  try {
    await api("/api/stop", {});
    await poll();
  } catch (e) {
    notice(e.message, true);
  }
};
$("#shutdown").onclick = async () => {
  if (!confirm("关闭本地服务？正在进行的识别将停止，已保存结果会保留。"))
    return;
  try {
    await saveObjections();
    await api("/api/shutdown", {});
    notice("工作台服务已关闭，可以关闭本页面。");
    clearInterval(poller);
  } catch (e) {
    notice(e.message, true);
  }
};
for (const id of [
  "search",
  "direction-filter",
  "review-filter",
  "refund-filter",
  "merge-filter",
])
  $("#" + id).addEventListener(id === "search" ? "input" : "change", () => {
    listPage = 1;
    renderTransactions();
  });
$("#bank-options").addEventListener("change", (event) => {
  const input = event.target;
  if (!input.matches('input[type="checkbox"]')) return;
  if (input.checked) selectedBanks.add(input.value);
  else selectedBanks.delete(input.value);
  renderBankFilter();
  listPage = 1;
  renderTransactions();
});
$("#clear-bank-filter").onclick = () => {
  selectedBanks.clear();
  renderBankFilter();
  listPage = 1;
  renderTransactions();
};
for (const filter of document.querySelectorAll(".filters details")) {
  document.addEventListener("click", (event) => {
    if (!filter.contains(event.target)) filter.open = false;
  });
  filter.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      filter.open = false;
      filter.querySelector("summary").focus();
    }
  });
}
function amountPredicate() {
  const mode = $("#amount-mode").value;
  const range = mode === "range";
  const min = $("#amount-min"), max = $("#amount-max");
  min.parentElement.hidden = !mode;
  max.parentElement.hidden = !range;
  $("#amount-caption").textContent = range ? "最低金额（含）" : "比较金额";
  $("#amount-error").textContent = "";
  $("#amount-label").textContent = "全部金额";
  if (!mode) return null;
  const parse = (value) => {
    const text = value.trim().replaceAll("，", ",");
    return /^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$/.test(text) ? moneyCents(text) : null;
  };
  const a = parse(min.value), b = range ? parse(max.value) : a;
  if (a === null || b === null || a > b) {
    $("#amount-label").textContent = "请检查金额";
    $("#amount-error").textContent = a !== null && b !== null
      ? "最低金额不能高于最高金额" : "请输入非负金额，最多两位小数";
    return () => false;
  }
  const op = {gt: ">", ge: "≥", lt: "<", le: "≤"};
  $("#amount-label").textContent = range
    ? formatMoney(centsValue(a)) + " 至 " + formatMoney(centsValue(b))
    : op[mode] + " " + formatMoney(centsValue(a));
  const compare = {
    gt: cents => cents > a,
    ge: cents => cents >= a,
    lt: cents => cents < a,
    le: cents => cents <= a,
    range: cents => cents >= a && cents <= b,
  }[mode];
  return (value) => {
    const raw = moneyCents(value);
    return raw !== null && compare(raw < 0n ? -raw : raw);
  };
}
function updateAmountFilter() {
  listPage = 1;
  renderTransactions();
}
$("#amount-mode").onchange = updateAmountFilter;
$("#amount-min").oninput = $("#amount-max").oninput = updateAmountFilter;
$("#amount-filter").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !event.target.matches("input")) return;
  event.preventDefault();
  if (event.target === $("#amount-min") && $("#amount-mode").value === "range") {
    $("#amount-max").focus();
  } else if (!$("#amount-error").textContent) {
    $("#amount-filter").open = false;
    $("#amount-label").focus();
  }
});
$("#clear-amount").onclick = () => {
  $("#amount-mode").value = $("#amount-min").value = $("#amount-max").value = "";
  updateAmountFilter();
  $("#amount-filter").open = false;
};
$("#prev").onclick = () => {
  listPage--;
  renderTransactions();
};
$("#next").onclick = () => {
  listPage++;
  renderTransactions();
};
$("#source-page").onchange = () => {
  imageRotation = 0;
  loadImage();
};
$("#rotate-image").onclick = () => {
  imageRotation = (imageRotation + 90) % 360;
  pageRotations.set(
    `${currentFile.file_id}:${$("#source-page").value}`,
    imageRotation,
  );
  loadImage();
};
$("#page-records").onchange = async () => {
  const row = data.transactions.find(
    (r) => r.transaction_id === $("#page-records").value,
  );
  if (row) await openReview(row);
};
$("#add-record").onclick = async () => {
  if (dirty && !confirm("存在尚未保存的修改，确定补录新记录吗？")) return;
  try {
    const row = await api("/api/add", {
      file_id: currentFile.file_id,
      page_number: Number($("#source-page").value),
    });
    await refresh();
    dirty = false;
    await openReview(row);
  } catch (e) {
    $("#page-note").textContent = e.message;
  }
};
$("#exclude-record").onclick = async () => {
  if (!currentRecord) return;
  const excluded = currentRecord.review_status !== "excluded";
  if (
    !confirm(
      excluded
        ? "将此条从有效流水与转账关联中排除？原始记录和修订历史会保留，可恢复。"
        : "恢复此条为待核对记录？",
    )
  )
    return;
  try {
    const row = await api("/api/exclude", {
      transaction_id: currentRecord.transaction_id,
      revision: currentRecord.revision,
      excluded,
    });
    await refresh();
    fillForm(row);
    renderPageTools();
  } catch (e) {
    $("#save-message").textContent = e.message;
  }
};
$("#close-review").onclick = closeReview;
$("#review-dialog").addEventListener("cancel", (e) => {
  e.preventDefault();
  closeReview();
});
$("#zoom-in").onclick = () => setZoom(zoom + 25);
$("#zoom-out").onclick = () => setZoom(zoom - 25);
$("#edit-form").addEventListener("input", () => (dirty = true));
$("#edit-form").onsubmit = (e) => {
  e.preventDefault();
  saveRecord(false);
};
$("#verify").onclick = () => saveRecord(true);
let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    const state = await api("/api/status");
    // The desktop launcher can change the registry while this workbench remains open.
    if (state.workspace && !$("#workspace-switch").disabled &&
        JSON.stringify(data.workspace) !== JSON.stringify(state.workspace)) {
      data.workspace = state.workspace;
      renderWorkspace();
    }
    $("#start").disabled = state.running;
    for (const button of document.querySelectorAll("[data-scan-file]")) button.disabled = state.running;
    $("#stop").disabled = !state.running;
    $("#task-title").textContent = state.running
      ? "本地模型正在工作"
      : state.phase === "done"
        ? "本次识别已完成"
        : state.phase === "failed"
          ? "识别未能完成"
          : state.phase === "cancelled"
            ? "识别已停止"
            : "准备开始 / 继续识别";
    $("#task-message").textContent = state.message;
    $("#task-badge").textContent = state.running
      ? "处理中"
      : state.phase === "failed"
        ? "需要检查"
        : "就绪";
    $("#task-detail").textContent =
      `已完成 ${state.completed} / ${state.total} 页 · 跳过 ${state.skipped} 个重复文件${state.errors ? " · " + state.errors + " 页失败" : ""}${state.current_file ? " · " + state.current_file : ""}`;
    $("#progress").style.width =
      (state.total ? (state.completed / state.total) * 100 : 0) + "%";
    const key = [
      state.running,
      state.completed,
      state.errors,
      state.phase,
    ].join(":");
    if (key !== lastProgress) {
      lastProgress = key;
      await refresh();
    }
    if (state.phase === "failed") notice(state.message, true);
  } catch (e) {
    notice("无法连接工作台，请确认本地服务仍在运行。", true);
  } finally {
    polling = false;
  }
}
async function checkAI() {
  try {
    const s = await api("/api/ai");
    $("#ai-status").textContent = s.ready
      ? "● 本地 AI 已连接"
      : "○ 本地 AI 待启动";
    $("#ai-status").className = "badge " + (s.ready ? "green" : "");
  } catch {
    $("#ai-status").textContent = "本地 AI 状态未知";
  }
}
window.addEventListener("beforeunload", (e) => {
  if (dirty || objectionDrafts.size || (typeof objectionEditorDirty === "function" && objectionEditorDirty())) {
    e.preventDefault();
    e.returnValue = "";
  }
});
refresh();
poll();
checkAI();
const poller = setInterval(poll, 2500);
setInterval(checkAI, 20000);
