/* 概览页：建设成果、内容覆盖、源语料进度和处理入口。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);
  const num = (value) => RAG.fmtNum(value);
  const statusClass = {
    ready: "ok",
    building: "warn",
    check: "warn",
    attention: "err",
    unavailable: "",
  };

  function hideNotice(box) {
    box.className = `${box.className.split(" ")[0]} hidden`;
    box.textContent = "";
  }

  function showNotice(box, message, kind) {
    box.className = `notice ${kind}`;
    box.textContent = message;
  }

  function metric(label, value, sub) {
    return `<article class="ov-metric">
      <span>${RAG.escape(label)}</span>
      <b>${RAG.escape(value)}</b>
      <small>${RAG.escape(sub || "")}</small>
    </article>`;
  }

  function renderSummary(data) {
    const summary = data.summary || {};
    const workflow = data.workflow || {};
    const docs = Number(summary.docs || 0);
    const chunks = Number(summary.chunks || 0);
    const scopes = Number(summary.scope_count || 0);
    const filled = Number(summary.content_types_filled || 0);
    const total = Number(summary.content_types_total || 0);
    const stocks = summary.stock_codes;

    el("outcome-title").textContent = docs
      ? `已汇聚 ${num(docs)} 份文档，覆盖 ${num(filled)} 类内容`
      : "知识库建设待开始";

    const subtitle = [];
    subtitle.push(`${num(scopes)} 个知识库`);
    subtitle.push(`${num(chunks)} 个可检索片段`);
    if (stocks !== null && stocks !== undefined) {
      subtitle.push(`${num(stocks)} 个股票代码`);
    }
    el("outcome-subtitle").textContent = docs
      ? `${subtitle.join(" · ")}。首层先看建设成果，继续处理入口集中在右侧。`
      : "当前还没有已入库文档。完成知识库定义和语料准备后，成果会在这里持续累积。";

    el("hero-metrics").innerHTML = [
      metric("文档资产", num(docs), "按 source_doc_id 去重"),
      metric("可检索片段", num(chunks), "SQLite 中的 chunk"),
      metric("内容类型", `${num(filled)} / ${num(total)}`, "已覆盖 / 已定义"),
      metric(
        "股票覆盖",
        stocks === null || stocks === undefined ? "—" : num(stocks),
        "已入库文档中的股票代码"
      ),
    ].join("");

    const state = workflow.state || "unavailable";
    const status = el("outcome-status");
    status.className = `badge ${statusClass[state] || ""}`.trim();
    status.textContent = workflow.state_label || "状态未知";

    if (state === "building") {
      el("outcome-status-detail").textContent = `还有 ${num(summary.pending_docs)} 份源 JSON 待入库`;
    } else if (state === "check") {
      el("outcome-status-detail").textContent = "向量索引条数暂时无法确认";
    } else if (state === "attention") {
      el("outcome-status-detail").textContent = "存在需要处理的建设问题";
    } else if (state === "ready") {
      el("outcome-status-detail").textContent = "当前资产与检索索引状态正常";
    } else {
      el("outcome-status-detail").textContent = "建设进度暂时不可读";
    }
  }

  function renderProgress(data) {
    const summary = data.summary || {};
    const jsonTotal = summary.json_total;
    const built = summary.built_docs;
    const pending = summary.pending_docs;
    const percent = summary.build_percent;
    const hasPercent = percent !== null && percent !== undefined;
    const safePercent = hasPercent ? Math.max(0, Math.min(100, Number(percent))) : 0;

    el("source-progress-bar").style.width = `${safePercent}%`;
    el("source-progress-percent").textContent = hasPercent ? `${safePercent}%` : "—";
    const track = el("source-progress-track");
    track.setAttribute("aria-valuenow", String(safePercent));
    track.setAttribute(
      "aria-valuetext",
      hasPercent ? `${safePercent}% 的源 JSON 已入库` : "源语料进度不可用"
    );

    if (jsonTotal === null || jsonTotal === undefined) {
      el("source-progress-label").textContent = "暂不可读";
      el("source-progress-detail").textContent = "源语料与任务状态暂时无法汇总。";
      return;
    }
    if (!jsonTotal) {
      el("source-progress-label").textContent = "尚未发现可入库 JSON";
      el("source-progress-detail").textContent = "完成语料准备后，这里会显示建设进度。";
      return;
    }

    el("source-progress-label").textContent = `${num(built)} / ${num(jsonTotal)} 份 JSON 已入库`;
    const sourceStocks = Number(data.summary.source_stock_codes || 0);
    const sourceHint = sourceStocks ? `源语料来自 ${num(sourceStocks)} 个股票目录。` : "";
    el("source-progress-detail").textContent = `${
      pending
        ? `当前库内资产已经成形，还有 ${num(pending)} 份源 JSON 等待继续建设。`
        : "当前源 JSON 已全部进入知识库。"
    }${sourceHint}`;
  }

  function renderNext(data) {
    const workflow = data.workflow;
    const title = el("next-action-title");
    const reason = el("next-action-reason");
    const link = el("next-action-link");
    const todos = el("overview-todos");

    if (!workflow) {
      title.textContent = "暂无法判断下一步";
      reason.textContent = "请刷新状态，或进入向量化入库页检查配置。";
      link.href = "/index-build";
      link.textContent = "打开入库工作台";
      link.className = "ov-next-link";
      todos.innerHTML = "";
      return;
    }

    const next = workflow.next_step || {};
    title.textContent = next.label || "检查知识库状态";
    reason.textContent = next.reason || "查看当前资产和建设链路。";
    link.href = next.href || "/index-build";
    link.textContent = next.key === "verify" ? "去验证检索" : "继续建设";
    link.className = "ov-next-link";

    const items = (workflow.todo || []).slice(0, 2);
    todos.innerHTML = items.length
      ? items
          .map((item) => {
            const action = item.action
              ? `<a href="${RAG.escape(item.action.href)}">${RAG.escape(item.action.label)}</a>`
              : "";
            return `<div class="ov-todo level-${RAG.escape(item.level)}">
              <span>${RAG.escape(item.level === "err" ? "错误" : item.level === "block" ? "待处理" : "提醒")}</span>
              <div><b>${RAG.escape(item.title)}</b><small>${RAG.escape(item.detail)}</small></div>
              ${action}
            </div>`;
          })
          .join("")
      : `<p class="ov-next-empty">没有阻碍建设的问题，可以从一次检索验证开始。</p>`;
  }

  function renderScopes(scopes) {
    const grid = el("scope-overview-grid");
    if (!scopes || !scopes.length) {
      grid.innerHTML = '<div class="empty">还没有可展示的知识库资产。</div>';
      return;
    }
    grid.innerHTML = scopes
      .map((scope) => {
        const types = scope.content_types || [];
        const filled = types.filter((item) => item.docs || item.chunks).length;
        const typeRows = types.length
          ? types
              .map((item) => {
                const isEmpty = !item.docs && !item.chunks;
                return `<li class="ov-type-row${isEmpty ? " is-empty" : ""}">
                  <span class="ov-type-name">${RAG.escape(item.label)}</span>
                  <span class="ov-type-count">${isEmpty ? "待补充" : `${num(item.docs)} 份`}</span>
                  <span class="ov-type-chunks">${isEmpty ? "—" : `${num(item.chunks)} chunks`}</span>
                </li>`;
              })
              .join("")
          : '<li class="ov-type-row is-empty"><span class="ov-type-name">尚未配置内容类型</span></li>';
        const coverage = (scope.coverage || [])
          .map(
            (item) =>
              `<span><b>${RAG.escape(item.label)}</b>${num(item.value)}</span>`
          )
          .join("");
        return `<article class="ov-scope-card">
          <header>
            <div>
              <h3>${RAG.escape(scope.label)}</h3>
              <code>${RAG.escape(scope.scope)}</code>
            </div>
            <span class="badge ${scope.ready ? (filled ? "ok" : "warn") : "err"}">
              ${scope.ready ? `${filled} / ${types.length} 类` : "未建表"}
            </span>
          </header>
          <div class="ov-scope-metrics">
            <div><span>文档</span><b>${num(scope.docs)}</b></div>
            <div><span>可检索片段</span><b>${num(scope.chunks)}</b></div>
          </div>
          <ul class="ov-type-list">${typeRows}</ul>
          ${
            coverage
              ? `<div class="ov-coverage" aria-label="其他覆盖维度">${coverage}</div>`
              : ""
          }
        </article>`;
      })
      .join("");
  }

  function renderWorkflow(workflow) {
    const box = el("workflow-stages");
    const state = el("workflow-state");
    if (!workflow) {
      state.className = "badge";
      state.textContent = "状态未知";
      box.innerHTML = '<div class="empty">建设链路暂时不可读。</div>';
      return;
    }
    state.className = `badge ${statusClass[workflow.state] || ""}`.trim();
    state.textContent = workflow.state_label || "状态未知";
    const stages = workflow.stages || [];
    box.innerHTML = stages.length
      ? stages
          .map(
            (stage, index) => `<div class="ov-stage is-${RAG.escape(stage.status)}">
              <span class="ov-stage-index">${index + 1}</span>
              <div>
                <b>${RAG.escape(stage.label)}</b>
                <strong>${RAG.escape(stage.metric)}</strong>
                <small>${RAG.escape(stage.detail)}</small>
              </div>
            </div>`
          )
          .join("")
      : '<div class="empty">暂无阶段状态。</div>';
  }

  function renderRuns(runs) {
    const box = el("recent-runs");
    if (!runs || !runs.length) {
      box.innerHTML = '<div class="empty">暂无建设记录。</div>';
      return;
    }
    box.innerHTML = runs
      .map((run) => {
        const status = run.status || "";
        const statusCls =
          status === "succeeded" ? "ok" : status === "failed" ? "err" : "warn";
        return `<div class="ov-run" title="${RAG.escape(run.error || run.message || "")}">
          <span class="badge ${statusCls}">${RAG.escape(RAG.jobLabel(status))}</span>
          <div>
            <b>${RAG.escape(run.label || RAG.kindLabel(run.kind))}</b>
            <small>${RAG.escape(RAG.fmtTime(run.created_at))} · ${RAG.escape(
              RAG.fmtDuration(run.started_at, run.finished_at)
            )}</small>
          </div>
        </div>`;
      })
      .join("");
  }

  function renderWarnings(warnings) {
    const box = el("overview-warning");
    if (!warnings || !warnings.length) {
      hideNotice(box);
      return;
    }
    const unique = [...new Set(warnings.map((item) => item.message).filter(Boolean))];
    showNotice(box, unique.join(" "), "warn");
  }

  function renderFatal(error) {
    el("outcome-title").textContent = "暂时无法读取建设成果";
    el("outcome-subtitle").textContent =
      "数据服务没有返回完整结果。你可以刷新重试，或直接进入入库工作台查看现状。";
    el("outcome-status").className = "badge err";
    el("outcome-status").textContent = "读取失败";
    el("outcome-status-detail").textContent = "";
    el("source-progress-label").textContent = "暂不可读";
    el("source-progress-detail").textContent = error.message;
    const link = el("next-action-link");
    link.href = "/index-build";
    link.textContent = "打开入库工作台";
    link.className = "ov-next-link";
    renderScopes([]);
    renderWorkflow(null);
    renderRuns([]);
  }

  async function load(force) {
    const button = el("refresh");
    button.disabled = true;
    button.textContent = "刷新中…";
    hideNotice(el("overview-error"));
    try {
      const data = await RAG.get("/api/overview", force ? { refresh: 1 } : undefined);
      renderSummary(data);
      renderProgress(data);
      renderNext(data);
      renderScopes(data.scopes || []);
      renderWorkflow(data.workflow);
      renderRuns(data.recent_runs || []);
      renderWarnings(data.warnings || []);
      const generated = data.generated_at
        ? new Date(data.generated_at * 1000).toLocaleString("zh-CN")
        : "刚刚";
      el("overview-updated").textContent = `建设成果更新于 ${generated}`;
    } catch (error) {
      showNotice(el("overview-error"), `概览读取失败：${error.message}`, "err");
      renderFatal(error);
    } finally {
      button.disabled = false;
      button.textContent = "刷新数据";
    }
  }

  el("refresh").addEventListener("click", () => {
    RAG.invalidatePipeline();
    load(true);
  });
  document.addEventListener("DOMContentLoaded", () => load(false));
})();
