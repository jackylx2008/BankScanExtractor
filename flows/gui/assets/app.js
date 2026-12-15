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
  bank_name_from_filename: "本页未读出银行主体，暂采用文件名中的银行，请核对",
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
    ? data.files
        .map(
          (f) =>
            `<tr><td class="file-name"><span class="file-icon">PDF</span>${escape(f.name)}<small>${(f.size / 1024 / 1024).toFixed(2)} MB${f.error ? " · " + escape(f.error) : ""}</small></td><td>${escape(f.bank_name)}</td><td>${f.done_pages || 0} / ${f.page_count || "—"}</td><td>${badge(f.status)}${f.warning_pages ? `<small>${f.warning_pages} 页有识别提示</small>` : ""}</td><td><button class="text-button" data-file="${f.file_id}">查看原页 ↗</button></td></tr>`,
        )
        .join("")
    : `<tr><td colspan="5">${empty("没有符合命名规则的文件", "请检查 pdf.env 目标目录及文件名。")}</td></tr>`;
  $("#ignored").textContent = data.ignored.length
    ? `已忽略 ${data.ignored.length} 个不符合命名规则的 PDF：${data.ignored.join("、")}`
    : "文件名格式：202x-xx-xx_被告发来银行流水_xx银行.pdf";
  const selected = $("#bank-filter").value;
  $("#bank-filter").innerHTML =
    '<option value="">全部银行</option>' +
    [...new Set(data.transactions.map((r) => r.bank_name))]
      .sort()
      .map(
        (n) =>
          `<option value="${escape(n)}">${escape(n || "未知银行")}</option>`,
      )
      .join("");
  $("#bank-filter").value = selected;
  renderTransactions();
  renderLinks();
  renderHistory();
}
function renderTransactions() {
  const q = $("#search").value.toLowerCase(),
    bank = $("#bank-filter").value,
    dir = $("#direction-filter").value,
    review = $("#review-filter").value;
  const rows = data.transactions.filter(
    (r) =>
      (review || r.review_status !== "excluded") &&
      (!bank || r.bank_name === bank) &&
      (!dir || r.direction === dir) &&
      (!review || r.review_status === review) &&
      (!q ||
        Object.keys(fieldLabels).some((k) =>
          String(r[k] || "")
            .toLowerCase()
            .includes(q),
        )),
  );
  const max = Math.max(1, Math.ceil(rows.length / 30));
  listPage = Math.min(listPage, max);
  $("#transactions").innerHTML = rows.length
    ? rows
        .slice((listPage - 1) * 30, listPage * 30)
        .map(
          (r) =>
            `<tr><td>${escape(r.transaction_time || "日期待核对")}<small>${escape(r.bank_name)} · 第 ${r.page_number} 页 / 第 ${r.row_index} 行</small></td><td>${escape(r.account_full_name || "户名待核对")}<small>${escape(r.account_number || "账号待核对")}</small></td><td>${escape(r.counterparty || "—")}<small>${escape(r.counterparty_account)}</small></td><td class="amount ${r.direction}">${r.direction === "inflow" ? "+" : r.direction === "outflow" ? "−" : ""}${escape(r.amount || "待核对")}<small>${escape(r.currency)}</small></td><td class="summary-cell">${escape(r.summary || "—")}</td><td>${badge(r.review_status)}${r.warnings.length ? `<small>${r.warnings.length} 项提示</small>` : ""}</td><td><button class="text-button" data-record="${r.transaction_id}">核对 →</button></td></tr>`,
        )
        .join("")
    : `<tr><td colspan="7">${empty("暂无流水记录", data.transactions.length ? "试试调整筛选条件。" : "完成识别后，在这里逐条对照原页。")}</td></tr>`;
  $("#result-count").textContent = `共 ${rows.length} 条流水 · 每页 30 条`;
  $("#page-number").textContent = `${listPage} / ${max}`;
  $("#prev").disabled = listPage <= 1;
  $("#next").disabled = listPage >= max;
}
function linkTransaction(id) {
  const r = data.transactions.find((r) => r.transaction_id === id);
  if (!r) return "";
  return `<div class="link-transaction"><strong>${escape(r.account_full_name)} <span class="muted">${escape(r.bank_name)}</span></strong>${escape(r.account_number)}<small>${escape(r.transaction_time)} · ${r.direction === "outflow" ? "转出" : "转入"} ${escape(r.amount)} ${escape(r.currency)}</small><small>${escape(r.summary)}</small><button class="text-button" data-record="${r.transaction_id}">对照原页 ↗</button></div>`;
}
function renderLinks() {
  $("#links").innerHTML = data.links.length
    ? data.links
        .map(
          (l) =>
            `<article class="link-card"><div class="link-top"><h2>${escape(l.amount)} <span class="muted">${escape(l.currency)}</span></h2>${badge(l.status)}</div><div class="link-pair">${linkTransaction(l.outflow_id)}<div class="link-arrow">→</div>${linkTransaction(l.inflow_id)}</div><div class="link-bottom"><span>${escape(l.evidence)} · 日期相差 ${l.day_gap} 天</span><div class="actions"><button class="button subtle" data-link="${l.link_id}" data-status="rejected">排除关联</button><button class="button primary" data-link="${l.link_id}" data-status="confirmed">确认关联</button></div></div></article>`,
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
    duplicate_skipped: "内容重复，跳过文件",
    scan_finished: "扫描结束",
    scan_cancelled: "停止识别",
    scan_failed: "扫描失败",
  };
  const items = [
    ...data.events.map((e) => ({
      at: e.at,
      title: events[e.action] || e.action,
      detail:
        e.name ||
        e.error ||
        (e.action === "scan_finished"
          ? `完成 ${e.completed} 页 · 失败 ${e.errors} 页 · 跳过 ${e.skipped} 个文件`
          : `符合规则 ${e.selected ?? "—"} 个文件`),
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
  };
  $("#view-name").textContent = titles[view][0];
  $("#heading").textContent = titles[view][1];
  $("#subtitle").textContent = titles[view][2];
}
async function loadImage() {
  if (!currentFile) return;
  renderPageTools();
  const generation = ++imageGeneration;
  $("#image-status").hidden = false;
  $("#image-status").textContent = "正在载入原页…";
  $("#source-image").hidden = true;
  try {
    const r = await fetch(
      `/api/page?file_id=${currentFile.file_id}&page=${$("#source-page").value}&rotation=${imageRotation}`,
      { headers: { "X-Workbench-Token": token } },
    );
    if (!r.ok) {
      const err = await r.json();
      throw Error(err.error);
    }
    const blob = await r.blob();
    if (generation !== imageGeneration) return;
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
  $("#exclude-record").textContent =
    row.review_status === "excluded" ? "恢复此条" : "排除此条";
  $("#record-status").innerHTML = badge(row.review_status);
  $("#edit-fields").innerHTML = Object.entries(fieldLabels)
    .map(
      ([key, label]) =>
        `<label class="${["summary", "account_number", "card_number", "counterparty_account"].includes(key) ? "wide" : ""}">${label}${key === "direction" ? `<select name="${key}"><option value="unknown">方向待核对</option><option value="inflow">收入</option><option value="outflow">支出</option></select>` : key === "summary" ? `<textarea name="${key}">${escape(row[key])}</textarea>` : `<input name="${key}" value="${escape(row[key])}" autocomplete="off" ${["amount", "balance"].includes(key) ? 'inputmode="decimal"' : ""}>`}</label>`,
    )
    .join("");
  $("#edit-form").elements.direction.value = row.direction;
  $("#record-warnings").textContent = row.warnings
    .map((w) => warningLabels[w] || w)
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
async function openReview(row, file) {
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
    (row ? ` · 正在编辑第 ${row.page_number} 页，第 ${row.row_index} 条` : "");
  const count = currentFile.page_count || 1;
  $("#source-page").innerHTML = Array.from(
    { length: count },
    (_, i) => `<option value="${i + 1}">第 ${i + 1} / ${count} 页</option>`,
  ).join("");
  $("#source-page").value = row ? row.page_number : 1;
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
  const warnings = [
    ...new Set([
      ...(page?.warnings || []),
      ...rows.flatMap((r) => r.warnings || []),
    ]),
  ]
    .map((w) => warningLabels[w] || w)
    .join("；");
  $("#page-note").textContent = page
    ? `本页保存 ${rows.filter((r) => r.review_status !== "excluded").length} 条流水。${page.error || warnings || "请逐行对照扫描件。"}`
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
  $("#add-record").disabled = !page || page.status !== "done";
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
  if (b.dataset.view) switchView(b.dataset.view);
  if (b.dataset.record)
    await openReview(
      data.transactions.find((r) => r.transaction_id === b.dataset.record),
    );
  if (b.dataset.file)
    await openReview(
      null,
      data.files.find((f) => f.file_id === b.dataset.file),
    );
  if (b.dataset.download) await download(b.dataset.download);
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
$("#export").onclick = () => download("transactions");
$("#start").onclick = async () => {
  try {
    await api("/api/start", {});
    $("#notice").hidden = true;
    await poll();
  } catch (e) {
    notice(e.message, true);
  }
};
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
    await api("/api/shutdown", {});
    notice("工作台服务已关闭，可以关闭本页面。");
    clearInterval(poller);
  } catch (e) {
    notice(e.message, true);
  }
};
for (const id of ["search", "bank-filter", "direction-filter", "review-filter"])
  $("#" + id).addEventListener(id === "search" ? "input" : "change", () => {
    listPage = 1;
    renderTransactions();
  });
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
    $("#start").disabled = state.running;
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
  if (dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});
refresh();
poll();
checkAI();
const poller = setInterval(poll, 2500);
setInterval(checkAI, 20000);
