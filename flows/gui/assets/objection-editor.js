"use strict";
let objectionEditor = null;
let objectionSaveQueue = Promise.resolve();
let objectionSaving = false;
const objectionDialog = $("#objection-dialog");

function updateObjectionSaveButton() {
  const count = objectionDrafts.size;
  $("#save-objections").disabled = objectionSaving || count === 0;
  $("#save-objections").textContent = objectionSaving
    ? "正在保存…"
    : `批量保存${count ? "（" + count + "）" : ""}`;
  $("#objections-save-status").textContent = count
    ? `${count} 项质证／说明待保存（包含其他页）`
    : "";
}

function saveObjections(ids = null) {
  // Serialize single and batch saves so they cannot race with each other.
  const operation = objectionSaveQueue.then(async () => {
    const entries = [...objectionDrafts].filter(([id]) => !ids || ids.includes(id));
    if (!entries.length) return 0;
    const records = entries.map(([key, draft]) => ({
      transaction_id: draft.transaction_id || key, field: draft.field || "objection", text: draft.text, revision: draft.revision,
    }));
    objectionSaving = true;
    updateObjectionSaveButton();
    for (const [key, draft] of entries) objectionStatus(draft.transaction_id || key, "保存中…", "", draft.field || "objection");
    try {
      const result = await api("/api/objections", {records});
      for (const saved of result.records) {
        const row = data.transactions.find((r) => r.transaction_id === saved.transaction_id);
        if (row) {
          row[saved.field || "objection"] = saved.text;
          row[(saved.field || "objection") + "_revision"] = saved.revision;
          row[(saved.field || "objection") + "_updated_at"] = saved.updated_at;
        }
        const snapshot = records.find((r) => r.transaction_id === saved.transaction_id && r.field === (saved.field || "objection"));
        if (objectionEditor?.id === saved.transaction_id && objectionEditor.field === (saved.field || "objection") &&
            objectionEditor.revision === snapshot.revision &&
            objectionEditor.baseline === saved.text)
          objectionEditor.revision = saved.revision;
        const key = noteKey(saved.transaction_id, saved.field || "objection");
        const draft = objectionDrafts.get(key);
        if (draft) {
          draft.revision = saved.revision;
          draft.error = "";
          if (draft.text === saved.text) objectionDrafts.delete(key);
        }
      }
      renderTransactions();
      return result.saved_count;
    } catch (e) {
      for (const [id, draft] of entries) {
        draft.error = e.message;
        objectionStatus(draft.transaction_id || id, "保存失败", e.message, draft.field || "objection");
      }
      throw e;
    } finally {
      objectionSaving = false;
      updateObjectionSaveButton();
    }
  });
  objectionSaveQueue = operation.catch(() => {});
  return operation;
}

function openObjectionEditor(id, field = "objection") {
  if (field === "explanation" && !data.note_fields?.includes(field)) {
    notice("请重启工作台并刷新页面，启用说明保存功能。", true);
    return;
  }
  const label = field === "explanation" ? "说明" : "质证";
  const row = data.transactions.find((r) => r.transaction_id === id);
  if (!row) return;
  const draft = objectionDrafts.get(noteKey(id, field));
  const text = draft ? draft.text : row[field] || "";
  objectionEditor = {
    id, field, revision: draft ? draft.revision : row[field + "_revision"] || 0,
    baseline: text, history: [], reply: "", asking: false, saving: false,
  };
  $("#objection-context").textContent =
    `${row.transaction_time || "日期待核对"} · ${row.bank_name} · ${row.account_full_name} · ${row.direction === "outflow" ? "支出" : row.direction === "inflow" ? "收入" : "方向待核对"} ${moneyInline(row.amount)} · 第 ${row.page_number} 页第 ${row.row_index} 条`;
  $("#objection-context").title = `本方账号：${row.account_number || "—"}；卡号：${row.card_number || "—"}；对方：${row.counterparty || "—"}；对方账号：${row.counterparty_account || "—"}`;
  $("#objection-title").textContent = `编辑${label}内容`;
  $("#objection-label").textContent = `${label}内容`;
  $("#objection-text").placeholder = `输入本条流水的${label}内容…`;
  $("#objection-text").value = text;
  $("#objection-text").readOnly = false;
  $("#objection-ai-message").value = "";
  $("#objection-chat").replaceChildren();
  $("#objection-message").textContent = "输入后暂存到条目，可跨页批量保存；AI 回复需手动采用。";
  $("#apply-objection-ai").disabled = true;
  for (const id of ["stage-objection", "ask-objection-ai", "save-objection", "close-objection"])
    $("#" + id).disabled = false;
  $("#ask-objection-ai").textContent = "本地 AI 交互";
  objectionDialog.showModal();
  $("#objection-text").focus();
}

function objectionEditorDirty() {
  return objectionDialog.open && objectionEditor &&
    $("#objection-text").value !== objectionEditor.baseline;
}
function closeObjectionEditor() {
  if (objectionEditor?.saving) return;
  if (objectionEditorDirty() && !confirm("当前编辑尚未输入到条目，关闭将放弃这些修改。确认关闭？")) return;
  objectionDialog.close();
  objectionEditor = null;
}
function stageObjection() {
  const editor = objectionEditor;
  const field = editor.field;
  const key = noteKey(editor.id, field);
  const row = data.transactions.find((r) => r.transaction_id === editor.id);
  if (!row) throw Error("条目已不存在，请刷新");
  const text = $("#objection-text").value;
  if (text.length > 10000) throw Error("质证内容不能超过 10000 字");
  if (text === (row[field] || "") && editor.revision === (row[field + "_revision"] || 0))
    objectionDrafts.delete(key);
  else
    objectionDrafts.set(key, {text, transaction_id: editor.id, field, revision: editor.revision, error: ""});
  editor.baseline = text;
  renderTransactions();
}

$("#stage-objection").onclick = () => {
  try {
    stageObjection();
    objectionDialog.close();
    objectionEditor = null;
  } catch (e) {
    $("#objection-message").textContent = e.message;
  }
};
$("#save-objection").onclick = async () => {
  const editor = objectionEditor;
  try {
    stageObjection();
    editor.saving = true;
    $("#objection-text").readOnly = true;
    for (const id of ["stage-objection", "ask-objection-ai", "save-objection", "close-objection", "apply-objection-ai"])
      $("#" + id).disabled = true;
    $("#objection-message").textContent = "正在保存当前条目…";
    await saveObjections([noteKey(editor.id, editor.field)]);
    objectionDialog.close();
    objectionEditor = null;
    notice("当前条目的文字内容已覆盖保存到本地 JSONL。");
  } catch (e) {
    $("#objection-message").textContent = e.message;
  } finally {
    if (objectionEditor === editor) {
      editor.saving = false;
      $("#objection-text").readOnly = false;
      for (const id of ["stage-objection", "save-objection", "close-objection"])
        $("#" + id).disabled = false;
      $("#ask-objection-ai").disabled = editor.asking;
      $("#apply-objection-ai").disabled = !editor.reply;
    }
  }
};
$("#save-objections").onclick = async () => {
  try {
    const count = await saveObjections();
    notice(`已批量覆盖保存 ${count} 项质证／说明内容到本地 JSONL。`);
  } catch (e) {
    notice(e.message + "；未保存的草稿仍保留。", true);
  }
};

$("#export-objections").onclick = async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await saveObjections();
    const response = await fetch("/api/objections.xlsx", {headers: {"X-Workbench-Token": token}});
    if (!response.ok) {
      const result = await response.json();
      throw Error(result.error || "Excel 导出失败");
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "质证条目.xlsx";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    notice("已导出当前资料库全部已填写质证的有效条目。");
  } catch (e) {
    notice(e.message, true);
  } finally {
    button.disabled = false;
  }
};

function appendObjectionChat(role, content) {
  const item = document.createElement("div");
  item.className = "objection-chat-message";
  const heading = document.createElement("strong");
  heading.textContent = role === "user" ? "你" : "本地 AI";
  const body = document.createElement("p");
  body.textContent = content;
  item.append(heading, body);
  $("#objection-chat").append(item);
  $("#objection-chat").scrollTop = $("#objection-chat").scrollHeight;
}
$("#ask-objection-ai").onclick = async () => {
  const editor = objectionEditor;
  if (!editor || editor.asking) return;
  const label = editor.field === "explanation" ? "说明" : "质证";
  const message = $("#objection-ai-message").value.trim() ||
    `请以专业律师的口吻，结合当前流水信息和草稿，撰写用于法庭质证的${label}正文，100字以内（含标点）。不添加未经证实的事实，不写“待人工核对后续关联流水或凭证确认。”及要求后续人工核对的同义套话。`;
  const text = $("#objection-text").value;
  editor.asking = true;
  $("#ask-objection-ai").disabled = true;
  $("#ask-objection-ai").textContent = "本地 AI 思考中…";
  $("#objection-message").textContent = "正在请求本地 AI…";
  appendObjectionChat("user", message);
  try {
    const result = await api("/api/objection-ai", {
      transaction_id: editor.id, field: editor.field, text, message, history: editor.history.slice(-10),
    });
    if (objectionEditor !== editor || !objectionDialog.open) return;
    editor.history.push({role: "user", content: message}, {role: "assistant", content: result.reply});
    editor.reply = result.reply;
    appendObjectionChat("assistant", result.reply);
    $("#apply-objection-ai").disabled = editor.saving;
    $("#objection-ai-message").value = "";
    $("#objection-message").textContent = "AI 回复已返回，可继续交互或采用到编辑框。";
  } catch (e) {
    if (objectionEditor === editor) $("#objection-message").textContent = e.message;
  } finally {
    editor.asking = false;
    if (objectionEditor === editor) {
      $("#ask-objection-ai").disabled = editor.saving;
      $("#ask-objection-ai").textContent = "本地 AI 交互";
    }
  }
};
$("#apply-objection-ai").onclick = () => {
  if (!objectionEditor?.reply || objectionEditor.saving) return;
  $("#objection-text").value = objectionEditor.reply;
  $("#objection-text").focus();
  $("#objection-message").textContent = "已采用到编辑框；点击“输入”暂存或“保存”写入本地。";
};
$("#close-objection").onclick = closeObjectionEditor;
objectionDialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  closeObjectionEditor();
});
updateObjectionSaveButton();
