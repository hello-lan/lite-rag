/* 语料准备页（corpus-prepare.html）：PDF 上传与 stage: prepare 的任务卡片。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  async function loadTasks() {
    const data = await RAG.get("/api/tasks");
    const upload = data.tasks.find((task) => task.id === "upload_pdf");
    if (upload && upload.target) el("upload-target").textContent = upload.target;
    RAG.renderTasks(
      el("task-grid"),
      data.tasks.filter((task) => task.builtin !== "upload"),
      "prepare",
      { onDone: refresh }
    );
    return data;
  }

  async function loadRuns() {
    const data = await RAG.get("/api/runs", { limit: 20 });
    RAG.renderRuns(el("run-rows"), data.runs || []);
  }

  async function refresh() {
    RAG.invalidatePipeline();
    try {
      await Promise.all([loadTasks(), loadRuns()]);
      RAG.loadFlowBar(true);
    } catch (err) {
      el("task-grid").innerHTML = `<div class="notice err">${RAG.escape(err.message)}</div>`;
    }
  }

  async function upload(event) {
    event.preventDefault();
    const code = el("stock_code").value.trim();
    const file = el("file").files[0];
    if (!code || !file) {
      RAG.toast("股票代码和 PDF 都要填", "error");
      return;
    }
    const button = el("upload-submit");
    const hint = el("upload-hint");
    button.disabled = true;
    button.textContent = "上传中…";
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("stock_code", code);
      form.append("overwrite", el("overwrite").checked ? "true" : "false");
      const result = await RAG.postForm("/api/upload", form, (ratio) => {
        hint.textContent = `上传 ${Math.round(ratio * 100)}%`;
      });
      hint.textContent = `${result.filename} · ${RAG.fmtSize(result.size)} → ${result.path}`;
      RAG.toast(result.overwritten ? "已覆盖同名文件" : "上传完成", "info");
      el("file").value = "";
      refresh();
    } catch (err) {
      hint.textContent = err.message;
      hint.className = "muted small err-text";
      RAG.toast(err.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "上传";
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("refresh").addEventListener("click", refresh);
    el("upload-form").addEventListener("submit", upload);
    refresh();
  });
})();
