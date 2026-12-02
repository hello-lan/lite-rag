/* 语料准备页（corpus-prepare.html）：本阶段概览、语料资产、任务卡片与上传。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  let taskData = null;

  function stat(label, value, sub, warn) {
    return `<div class="stat${warn ? " warn" : ""}">
      <div class="label">${RAG.escape(label)}</div>
      <div class="value">${value}</div>
      <div class="sub">${RAG.escape(sub || "")}</div>
    </div>`;
  }

  function summarize(sources) {
    const files = (sources && sources.files) || [];
    const result = {
      files,
      total: files.length,
      split: 0,
      missing: 0,
      stale: 0,
      json: (sources && sources.json_count) || 0,
    };
    files.forEach((file) => {
      if (file.split_exists) result.split += 1;
      else result.missing += 1;
      if (file.stale) result.stale += 1;
    });
    return result;
  }

  function renderOverview(sources) {
    const s = summarize(sources);
    el("overview-hint").textContent = `共 ${s.total} 份 PDF`;
    el("overview-grid").innerHTML = [
      stat("原始 PDF", RAG.fmtNum(s.total), "corpus/01_raw"),
      stat("已切分 JSON", RAG.fmtNum(s.json), "corpus/03_splited"),
      stat("待切分", RAG.fmtNum(s.missing), s.missing ? "先跑切分任务" : "没有积压", s.missing > 0),
      stat("已过期", RAG.fmtNum(s.stale), s.stale ? "PDF 比 JSON 新" : "没有过期", s.stale > 0),
    ].join("");
    el("overview-paths").innerHTML = `
      <div>原始目录：<span class="mono">${RAG.escape((sources && sources.raw_root) || "-")}</span></div>
      <div>切分目录：<span class="mono">${RAG.escape((sources && sources.split_root) || "-")}</span></div>`;
  }

  function groupByCode(files) {
    const map = new Map();
    files.forEach((file) => {
      const code = file.stock_code || "未分目录";
      if (!map.has(code)) {
        map.set(code, { code, total: 0, split: 0, missing: 0, stale: 0 });
      }
      const item = map.get(code);
      item.total += 1;
      if (file.split_exists) item.split += 1;
      else item.missing += 1;
      if (file.stale) item.stale += 1;
    });
    return Array.from(map.values()).sort((a, b) => a.code.localeCompare(b.code));
  }

  function renderAssets(sources) {
    const tbody = el("asset-rows");
    const s = summarize(sources);
    if (!s.total) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty">还没有原始 PDF，用下面的上传表单或下载任务补上</td></tr>';
      el("asset-hint").textContent = "";
      return;
    }
    const groups = groupByCode(s.files);
    tbody.innerHTML = groups
      .map((item) => {
        const flag =
          item.missing > 0
            ? '<span class="badge warn">有积压</span>'
            : item.stale > 0
            ? '<span class="badge">已过期</span>'
            : '<span class="badge ok">就绪</span>';
        return `<tr>
          <td class="mono">${RAG.escape(item.code)}</td>
          <td class="num">${RAG.fmtNum(item.total)}</td>
          <td class="num">${RAG.fmtNum(item.split)}</td>
          <td class="num">${item.missing ? `<span class="badge warn">${RAG.fmtNum(item.missing)}</span>` : "0"}</td>
          <td class="num">${item.stale ? `<span class="badge">${RAG.fmtNum(item.stale)}</span>` : "0"}</td>
          <td class="row-actions">
            ${flag}
            <button type="button" data-code="${RAG.escape(item.code)}">去切分</button>
          </td>
        </tr>`;
      })
      .join("");
    el("asset-hint").textContent = `${groups.length} 个代码目录 · ${s.split} 份已切分 · ${s.missing} 份待切分 · ${s.stale} 份过期`;
    tbody.querySelectorAll("button[data-code]").forEach((button) => {
      button.addEventListener("click", () => focusSplit(button.getAttribute("data-code")));
    });
  }

  function findSplitTask() {
    const tasks = (taskData && taskData.tasks) || [];
    return tasks.find(
      (task) =>
        task.kind === "script" &&
        task.stage === "prepare" &&
        (task.inputs || []).some(
          (pattern) => pattern.includes("annual_reports") && pattern.endsWith(".pdf")
        )
    );
  }

  function focusSplit(code) {
    const grid = el("task-grid");
    const task = findSplitTask();
    const card =
      task && grid.querySelector(`.task-card[data-task-id="${CSS.escape(task.id)}"]`);
    if (!card) {
      grid.scrollIntoView({ behavior: "smooth", block: "start" });
      RAG.toast("没有找到处理年报 PDF 的切分任务", "error");
      return;
    }
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    const details = card.querySelector("details.task-details");
    if (details) details.open = true;
    const input = card.querySelector('[data-param="codes"]') || card.querySelector("[data-param]");
    if (input && code && code !== "未分目录") {
      input.value = code;
      input.focus();
    }
    card.classList.add("flash");
    setTimeout(() => card.classList.remove("flash"), 1200);
  }

  function configOptions(stage) {
    return {
      stage: stage || "prepare",
      stages: (taskData && taskData.stages) || ["prepare", "index"],
      tasks: (taskData && taskData.tasks) || [],
      onSaved: () => refresh(),
    };
  }

  function openConfig(task) {
    if (typeof RAG.openTaskConfig !== "function") {
      RAG.toast("页面脚本没加载完整，请按 Ctrl+F5 强制刷新", "error");
      return;
    }
    RAG.openTaskConfig(task, configOptions());
  }

  function renderTaskCards(data) {
    RAG.renderTasks(el("task-grid"), data.tasks, "prepare", {
      onDone: refresh,
      onEdit: (task) => openConfig(task),
    });
  }

  async function refresh() {
    RAG.invalidatePipeline();
    try {
      const [tasks, sources, runs] = await Promise.all([
        RAG.get("/api/tasks"),
        RAG.get("/api/sources").catch(() => null),
        RAG.get("/api/runs", { limit: 20 }),
      ]);
      taskData = tasks;
      renderTaskCards(tasks);
      if (sources) {
        renderOverview(sources);
        renderAssets(sources);
      } else {
        el("overview-grid").innerHTML = '<div class="empty">无法读取语料目录</div>';
        el("asset-rows").innerHTML = '<tr><td colspan="6" class="empty">无法读取语料目录</td></tr>';
      }
      RAG.renderRuns(el("run-rows"), runs.runs || []);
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
