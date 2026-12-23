"use strict";
let pageImageUrl = null,
  pageImageGeneration = 0,
  pageImageZoom = 100,
  pageImageRotation = 0,
  pageScrollSyncing = false;
let pageReviewSnapshot = [];
const pageDialog = $("#page-review-dialog");

function pageReviewFiles() {
  const bank = $("#page-review-bank").value;
  return data.files.filter(
    (f) =>
      !bank ||
      f.bank_name === bank ||
      data.transactions.some(
        (r) => r.file_id === f.file_id && r.bank_name === bank,
      ),
  );
}
function pageReviewFileOptions() {
  const files = pageReviewFiles();
  $("#page-review-file").innerHTML = files
    .map((f) => `<option value="${f.file_id}">${escape(f.name)}</option>`)
    .join("");
  pageReviewPageOptions();
}
function pageReviewPageOptions() {
  const file = pageReviewFiles().find(
    (f) => f.file_id === $("#page-review-file").value,
  );
  const bank = $("#page-review-bank").value;
  let numbers = [
    ...new Set(
      data.transactions
        .filter(
          (r) => r.file_id === file?.file_id && (!bank || r.bank_name === bank),
        )
        .map((r) => r.page_number),
    ),
  ].sort((a, b) => a - b);
  if (!bank || !numbers.length)
    numbers = Array.from({ length: file?.page_count || 0 }, (_, i) => i + 1);
  $("#page-review-page").innerHTML = numbers
    .map((n) => `<option value="${n}">第 ${n} 页</option>`)
    .join("");
  changeReviewPage();
}
function currentReviewRows() {
  const rows = data.transactions.filter(
    (r) =>
      r.file_id === $("#page-review-file").value &&
      r.page_number === Number($("#page-review-page").value),
  );
  return rows.sort((a, b) =>
    $("#page-review-order").value === "time"
      ? (a.transaction_time || "9999").localeCompare(
          b.transaction_time || "9999",
        ) || a.row_index - b.row_index
      : a.row_index - b.row_index,
  );
}
function pageMoneyTotal(rows) {
  const totals = new Map();
  for (const row of rows.filter((r) => r.review_status !== "excluded")) {
    if (
      !/^\d+\.\d{2}$/.test(row.amount) ||
      !["inflow", "outflow"].includes(row.direction)
    )
      continue;
    const key = row.currency || "币种待核对";
    const total = totals.get(key) || { inflow: 0n, outflow: 0n };
    total[row.direction] += BigInt(row.amount.replace(".", ""));
    totals.set(key, total);
  }
  const money = (value) =>
    formatMoney(`${value / 100n}.${String(value % 100n).padStart(2, "0")}`);
  return [...totals]
    .map(
      ([currency, t]) =>
        `<span>${escape(currency)} · 本页收入 ${money(t.inflow)} · 本页支出 ${money(t.outflow)}</span>`,
    )
    .join("");
}
function renderPageReview() {
  if (!pageDialog.open) return;
  const rows = currentReviewRows();
  pageReviewSnapshot = rows
    .filter((r) => r.review_status !== "excluded")
    .map((r) => ({ transaction_id: r.transaction_id, revision: r.revision }));
  const pending = rows.filter((r) => r.review_status === "pending").length;
  $("#page-review-caption").textContent =
    `${$("#page-review-file").selectedOptions[0]?.textContent || "未选择 PDF"} · 第 ${$("#page-review-page").value || "—"} 页`;
  $("#page-review-count").textContent =
    `本页 ${rows.length} 条 · 待核对 ${pending} 条`;
  $("#page-review-rows").innerHTML = rows.length
    ? rows
        .map(
          (row) =>
            `<tr class="${row.review_status === "excluded" ? "page-row-excluded" : row.is_cancelled_refund ? "cancelled-refund" : ""}" title="${escape(row.counterparty || row.summary)}"><td>${row.row_index}</td><td>${escape(row.transaction_time || "日期待核对")}</td><td class="page-check-money">${row.direction === "outflow" ? escape(formatMoney(row.amount) || "待修正") + moneyMeta(row.amount, row.currency) : "—"}</td><td class="page-check-money">${row.direction === "inflow" ? escape(formatMoney(row.amount) || "待修正") + moneyMeta(row.amount, row.currency) : "—"}</td><td class="page-check-money">${balanceText(row)}${moneyMeta(row.balance, row.currency)}</td><td>${escape(row.transaction_location || "—")}</td><td>${badge(row.review_status)}</td><td><button class="text-button" data-page-edit="${row.transaction_id}">修正</button></td></tr>`,
        )
        .join("")
    : '<tr><td colspan="8">本页暂无识别条目，请先完成识别。</td></tr>';
  $("#page-review-totals").innerHTML = pageMoneyTotal(rows);
  $("#verify-page").disabled = pending === 0;
  $("#verify-page").textContent = pending
    ? `确认本页 ${pending} 条全部已核对`
    : "本页条目已核对／暂无待核对条目";
}
async function loadReviewPageImage() {
  const fileId = $("#page-review-file").value,
    page = $("#page-review-page").value;
  const generation = ++pageImageGeneration;
  $("#page-review-image").hidden = true;
  $("#page-review-image-status").hidden = false;
  $("#page-review-image-status").textContent = "正在载入 PDF 原页…";
  if (!fileId || !page) {
    $("#page-review-image-status").textContent = "暂无可查看页面";
    return;
  }
  const rotation = pageRotations.has(`${fileId}:${page}`)
    ? pageRotations.get(`${fileId}:${page}`)
    : "auto";
  try {
    const response = await fetch(
      `/api/page?file_id=${fileId}&page=${page}&rotation=${rotation}`,
      { headers: { "X-Workbench-Token": token } },
    );
    if (!response.ok) {
      const error = await response.json();
      throw Error(error.error || "原页加载失败");
    }
    const blob = await response.blob();
    if (generation !== pageImageGeneration) return;
    if (pageImageUrl) URL.revokeObjectURL(pageImageUrl);
    pageImageRotation = Number(response.headers.get("X-Preview-Rotation") || 0);
    pageImageUrl = URL.createObjectURL(blob);
    $("#page-review-image").src = pageImageUrl;
    $("#page-review-image").hidden = false;
    $("#page-review-image-status").hidden = true;
    setPageReviewZoom(pageImageZoom);
  } catch (e) {
    if (generation === pageImageGeneration)
      $("#page-review-image-status").textContent = e.message;
  }
}
function changeReviewPage() {
  $("#page-review-message").textContent =
    "联动按两侧滚动进度同步；可关闭联动，分别调整位置。";
  $("#page-review-source-scroll").scrollTop = $(
    "#page-review-list-scroll",
  ).scrollTop = 0;
  renderPageReview();
  loadReviewPageImage();
}
function setPageReviewZoom(value) {
  pageImageZoom = Math.min(400, Math.max(50, value));
  $("#page-review-image").style.width = pageImageZoom + "%";
  $("#page-review-zoom-label").textContent = pageImageZoom + "%";
}
function linkedPageScroll(source, target) {
  if (!$("#page-review-sync").checked || pageScrollSyncing) return;
  const sourceMax = source.scrollHeight - source.clientHeight,
    targetMax = target.scrollHeight - target.clientHeight;
  if (sourceMax <= 0 || targetMax <= 0) return;
  const position = (source.scrollTop / sourceMax) * targetMax;
  if (Math.abs(position - target.scrollTop) < 1) return;
  pageScrollSyncing = true;
  target.scrollTop = position;
  requestAnimationFrame(() => {
    pageScrollSyncing = false;
  });
}
$("#open-page-review").onclick = () => {
  const bank = $("#bank-filter").value;
  $("#page-review-bank").innerHTML =
    '<option value="">全部银行</option>' +
    [...new Set(data.transactions.map((r) => r.bank_name).filter(Boolean))]
      .sort()
      .map((n) => `<option value="${escape(n)}">${escape(n)}</option>`)
      .join("");
  $("#page-review-bank").value = bank;
  if (!pageDialog.open) pageDialog.showModal();
  pageImageZoom = 100;
  pageReviewFileOptions();
};
$("#page-review-bank").onchange = pageReviewFileOptions;
$("#page-review-file").onchange = pageReviewPageOptions;
$("#page-review-page").onchange = changeReviewPage;
$("#page-review-order").onchange = renderPageReview;
$("#close-page-review").onclick = () => {
  pageImageGeneration++;
  pageDialog.close();
};
pageDialog.addEventListener("cancel", () => {
  pageImageGeneration++;
});
$("#page-review-rows").onclick = (event) => {
  const button = event.target.closest("[data-page-edit]");
  if (button)
    openReview(
      data.transactions.find(
        (r) => r.transaction_id === button.dataset.pageEdit,
      ),
    );
};
$("#page-review-zoom-in").onclick = () => setPageReviewZoom(pageImageZoom + 25);
$("#page-review-zoom-out").onclick = () =>
  setPageReviewZoom(pageImageZoom - 25);
$("#page-review-rotate").onclick = () => {
  pageImageRotation = (pageImageRotation + 90) % 360;
  pageRotations.set(
    `${$("#page-review-file").value}:${$("#page-review-page").value}`,
    pageImageRotation,
  );
  loadReviewPageImage();
};
$("#page-review-source-scroll").addEventListener("scroll", () =>
  linkedPageScroll(
    $("#page-review-source-scroll"),
    $("#page-review-list-scroll"),
  ),
);
$("#page-review-list-scroll").addEventListener("scroll", () =>
  linkedPageScroll(
    $("#page-review-list-scroll"),
    $("#page-review-source-scroll"),
  ),
);
$("#verify-page").onclick = async () => {
  const records = pageReviewSnapshot.map((r) => ({ ...r }));
  if (
    !records.length ||
    !confirm(
      `确认已对照 PDF 核对第 ${$("#page-review-page").value} 页的全部有效条目？`,
    )
  )
    return;
  $("#verify-page").disabled = true;
  try {
    await saveObjections();
    const result = await api("/api/verify-page", {
      file_id: $("#page-review-file").value,
      page_number: Number($("#page-review-page").value),
      records,
    });
    await refresh();
    $("#page-review-message").textContent =
      `本页核对完成，本次确认 ${result.verified_count} 条，已保存到本地 JSONL。`;
  } catch (e) {
    $("#page-review-message").textContent = e.message;
    renderPageReview();
  }
};
