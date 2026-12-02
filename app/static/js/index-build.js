/* 向量化入库页（index-build.html）：当前库状态与 stage: index 的任务卡片。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);
  let indexTasks = null;

  function renderIndex(stats, pipeline) {
    const tbody = el("index-rows");
    const db = (stats && stats.db) || {};
    const scopes = db.scopes || {};
    const keys = Object.keys(scopes);
    if (!keys.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">还没有入库数据，先跑「导入并向量化」</td></tr>';
    } else {
      const bm25 = (stats && stats.bm25) || {};
      tbody.innerHTML = keys
        .map((scope) => {
          const item = scopes[scope] || {};
          const keyword = bm25[scope];
          const bm25Cell = !keyword
            ? '<span class="muted">-</span>'
            : keyword.exists
            ? `<span class="badge ok">${RAG.fmtSize(keyword.size)}</span>`
            : '<span class="badge warn">缺失</span>';
          return `<tr>
            <td>${RAG.escape(scope)}</td>
            <td class="mono small">${RAG.escape(item.table || "")}</td>
            <td class="num">${item.exists ? RAG.fmtNum(item.chunks) : '<span class="badge err">缺表</span>'}</td>
            <td class="num">${RAG.fmtNum(item.docs)}</td>
            <td>${bm25Cell}</td>
          </tr>`;
        })
        .join("");
    }
    const counts = (pipeline && pipeline.counts) || {};
    const model = (pipeline && pipeline.index && pipeline.index.model_name) || "-";
    el("index-hint").textContent = `JSON ${RAG.fmtNum(counts.json || 0)} 份 · 已入库 ${
      counts.ingested_docs || 0
    } 份 · 待入库 ${counts.pending_docs || 0} 份 · 模型 ${model}`;
  }

  function openConfig(task) {
    if (typeof RAG.openTaskConfig !== "function") {
      RAG.toast("页面脚本没加载完整，请按 Ctrl+F5 强制刷新", "error");
      return;
    }
    const data = indexTasks || { tasks: [], stages: ["prepare", "index"] };
    RAG.openTaskConfig(task, {
      stage: "index",
      stages: data.stages || ["prepare", "index"],
      tasks: data.tasks || [],
      onSaved: () => refresh(),
    });
  }

  async function loadTasks() {
    const data = await RAG.get("/api/tasks");
    const items = data.tasks.filter(
      (task) =>
        task.stage === "index" && task.builtin !== "schema_apply" && task.builtin !== "upload"
    );
    indexTasks = data;
    RAG.renderTasks(el("task-grid"), items, "", {
      onDone: refresh,
      onEdit: (task) => openConfig(task),
    });
  }

  async function refresh() {
    RAG.invalidatePipeline();
    try {
      const [stats, pipeline, runs] = await Promise.all([
        RAG.get("/api/stats"),
        RAG.pipelineStatus(true),
        RAG.get("/api/runs", { limit: 20 }),
      ]);
      renderIndex(stats, pipeline);
      RAG.renderRuns(el("run-rows"), runs.runs || []);
      await loadTasks();
      RAG.loadFlowBar(true);
    } catch (err) {
      el("task-grid").innerHTML = `<div class="notice err">${RAG.escape(err.message)}</div>`;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("refresh").addEventListener("click", refresh);
    const newTask = el("new-task");
    newTask.dataset.bound = "1";
    newTask.addEventListener("click", () => openConfig(null));
    refresh();
  });
})();
