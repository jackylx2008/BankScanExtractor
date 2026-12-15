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
    ? `${count} 条质证待保存（包含其他页）`
    : "";
}

function saveObjections(ids = null) {
  // Serialize single and batch saves so they cannot race with each other.
  const operation = objectionSaveQueue.then(async () => {
    const entries = [...objectionDrafts].filter(([id]) => !ids || ids.includes(id));
    if (!entries.length) return 0;
    const records = entries.map(([transaction_id, draft]) => ({
      transaction_id, text: draft.text, revision: draft.revision,
    }));
    objectionSaving = true;
    updateObjectionSaveButton();
    for (const [id] of entries) objectionStatus(id, "保存中…");
    try {
      const result = await api("/api/objections", {records});
      for (const saved of result.records) {
        const row = data.transactions.find((r) => r.transaction_id === saved.transaction_id);
        if (row) {
          row.objection = saved.text;
          row.objection_revision = saved.revision;
          row.objection_updated_at = saved.updated_at;
        }
        const snapshot = records.find((r) => r.transaction_id === saved.transaction_id);
        if (objectionEditor?.id === saved.transaction_id &&
            objectionEditor.revision === snapshot.revision &&
            objectionEditor.baseline === saved.text)
          objectionEditor.revision = saved.revision;
        const draft = objectionDrafts.get(saved.transaction_id);
        if (draft) {
          draft.revision = saved.revision;
          draft.error = "";
          if (draft.text === saved.text) objectionDrafts.delete(saved.transaction_id);
        }
      }
      renderTransactions();
      return result.saved_count;
    } catch (e) {
      for (const [id, draft] of entries) {
        draft.error = e.message;
        objectionStatus(id, "保存失败", e.message);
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

function openObjectionEditor(id) {
  const row = data.transactions.find((r) => r.transaction_id === id);
  if (!row) return;
  const draft = objectionDrafts.get(id);
  const text = draft ? draft.text : row.objection || "";
  objectionEditor = {
    id, revision: draft ? draft.revision : row.objection_revision || 0,
    baseline: text, history: [], reply: "", asking: false, saving: false,
  };
  $("#objection-context").textContent =
    `${row.transaction_time || "日期待核对"} · ${row.bank_name} · ${row.account_full_name} · ${row.direction === "outflow" ? "支出" : row.direction === "inflow" ? "收入" : "方向待核对"} ${moneyInline(row.amount)} · 第 ${row.page_number} 页第 ${row.row_index} 条`;
  $("#objection-context").title = `本方账号：${row.account_number || "—"}；对方：${row.counterparty || "—"}；对方账号：${row.counterparty_account || "—"}`;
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
  const row = data.transactions.find((r) => r.transaction_id === editor.id);
  if (!row) throw Error("条目已不存在，请刷新");
  const text = $("#objection-text").value;
  if (text.length > 10000) throw Error("质证内容不能超过 10000 字");
  if (text === (row.objection || "") && editor.revision === (row.objection_revision || 0))
    objectionDrafts.delete(editor.id);
  else
    objectionDrafts.set(editor.id, {text, revision: editor.revision, error: ""});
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
    await saveObjections([editor.id]);
    objectionDialog.close();
    objectionEditor = null;
    notice("当前条目的质证内容已覆盖保存到本地 JSONL。");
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
    notice(`已批量覆盖保存 ${count} 条质证内容到本地 JSONL。`);
  } catch (e) {
    notice(e.message + "；未保存的草稿仍保留。", true);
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
  const message = $("#objection-ai-message").value.trim() || "请保留事实、姓名、账号和金额，将质证草稿整理得清楚、简洁，只回复建议的质证文字。";
  const text = $("#objection-text").value;
  editor.asking = true;
  $("#ask-objection-ai").disabled = true;
  $("#ask-objection-ai").textContent = "本地 AI 思考中…";
  $("#objection-message").textContent = "正在请求本地 AI…";
  appendObjectionChat("user", message);
  try {
    const result = await api("/api/objection-ai", {
      transaction_id: editor.id, text, message, history: editor.history.slice(-10),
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
