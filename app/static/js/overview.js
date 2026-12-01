/* 概览页（overview.html）：流水线驾驶舱、关键指标、知识库明细与最近任务。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const STAGE_BADGE = {
    done: { cls: "ok", text: "完成" },
    warn: { cls: "warn", text: "待处理" },
    todo: { cls: "", text: "待开始" },
  };

  const TODO_LEVEL = {
    err: "错误",
    block: "待处理",
    warn: "提醒",
  };

  function card(label, value, sub) {
    return `<div class="stat"><div class="label">${RAG.escape(label)}</div>
      <div class="value">${value}</div>
      <div class="sub">${RAG.escape(sub || "")}</div></div>`;
  }

  function renderStages(stages) {
    const track = el("stage-track");
    if (!stages || !stages.length) {
      track.innerHTML = '<div class="empty">没有流水线状态</div>';
      return;
    }
    track.innerHTML = stages
      .map((stage, index) => {
        const badge = STAGE_BADGE[stage.status] || STAGE_BADGE.todo;
        const arrow =
          index < stages.length - 1 ? '<span class="stage-arrow" aria-hidden="true">→</span>' : "";
        return `<a class="stage-card ${RAG.escape(stage.status)}" href="${RAG.escape(stage.href)}">
            <div class="stage-top">
              <span class="stage-name">${RAG.escape(stage.label)}</span>
              <span class="badge ${badge.cls}">${badge.text}</span>
            </div>
            <div class="stage-metric">${RAG.escape(stage.metric)}</div>
            <div class="stage-detail">${RAG.escape(stage.detail)}</div>
          </a>${arrow}`;
      })
      .join("");
  }

  function renderNext(next) {
    const box = el("next-step");
    if (!next) {
      box.innerHTML = "";
      return;
    }
    const done = next.key === "verify";
    box.innerHTML = `<a class="next-cta${done ? " done" : ""}" href="${RAG.escape(next.href)}">
        <span class="next-cta-label">${done ? "流程就绪" : "下一步"}</span>
        <b>${RAG.escape(next.label)}</b>
        <span class="next-cta-reason">${RAG.escape(next.reason)}</span>
      </a>`;
  }

  function renderTodo(todo) {
    const list = el("todo-list");
    el("todo-hint").textContent = todo && todo.length ? `${todo.length} 项` : "";
    if (!todo || !todo.length) {
      list.innerHTML = `<div class="todo-empty">
          <b>全部就绪</b>
          <p>没有待处理项，可以去库内检视看数据，或到 RAG 问答验证效果。</p>
          <a class="todo-action" href="/store-inspect">去验证</a>
        </div>`;
      return;
    }
    list.innerHTML = todo
      .map((item) => {
        const action = item.action
          ? `<a class="todo-action" href="${RAG.escape(item.action.href)}">${RAG.escape(
              item.action.label
            )}</a>`
          : "";
        return `<div class="todo-item level-${RAG.escape(item.level)}">
            <span class="todo-level">${RAG.escape(TODO_LEVEL[item.level] || item.level)}</span>
            <div class="todo-body">
              <b>${RAG.escape(item.title)}</b>
              <p>${RAG.escape(item.detail)}</p>
            </div>
            ${action}
          </div>`;
      })
      .join("");
  }

  function renderSummary(stats, health, pipeline) {
    const counts = (pipeline && pipeline.counts) || {};
    const db = stats.db || {};
    const chroma = stats.chroma || {};
    const model = health.model_loaded ? "常驻" : health.keep_in_memory ? "待加载" : "按需";
    el("summary").innerHTML = [
      card("chunk 总数", RAG.fmtNum(counts.chunks || db.total || 0), db.ready ? "sqlite 原文" : "未建库"),
      card("文档数", RAG.fmtNum(counts.docs || 0), "按 source_doc_id 去重"),
      card(
        "向量条数",
        RAG.fmtNum(counts.vector_chunks === null || counts.vector_chunks === undefined ? chroma.total || 0 : counts.vector_chunks),
        `${RAG.fmtNum(counts.collections || (chroma.collections || []).length)} 个 collection`
      ),
      card("embedding 模型", model, health.keep_in_memory ? "keep_in_memory=true" : "每次请求临时加载"),
    ].join("");
  }

  function renderScopes(db) {
    const tbody = el("scope-rows");
    const scopes = (db && db.scopes) || {};
    const keys = Object.keys(scopes);
    el("db-path").textContent = db && db.ready ? db.path : "未建库";
    if (!keys.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">还没有入库数据</td></tr>';
      return;
    }
    tbody.innerHTML = keys
      .map((scope) => {
        const item = scopes[scope];
        const types = Object.entries(item.doc_types || {})
          .map(([type, count]) => `${RAG.escape(type)} ${RAG.fmtNum(count)}`)
          .join("、");
        return `<tr>
          <td>${RAG.escape(scope)}</td>
          <td class="mono">${RAG.escape(item.table)}</td>
          <td class="num">${item.exists ? RAG.fmtNum(item.chunks) : '<span class="badge err">缺表</span>'}</td>
          <td class="num">${RAG.fmtNum(item.docs)}</td>
          <td class="wrap">${types || '<span class="muted">-</span>'}</td>
        </tr>`;
      })
      .join("");
  }

  function renderBm25(bm25) {
    const tbody = el("bm25-rows");
    const entries = Object.entries(bm25 || {});
    if (!entries.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty">没有配置 BM25</td></tr>';
      return;
    }
    tbody.innerHTML = entries
      .map(
        ([scope, item]) => `<tr>
          <td>${RAG.escape(scope)}</td>
          <td class="mono small">${RAG.escape(item.path)}</td>
          <td class="num">${item.exists ? RAG.fmtSize(item.size) : "-"}</td>
          <td>${item.exists ? '<span class="badge ok">存在</span>' : '<span class="badge warn">缺失</span>'}</td>
        </tr>`
      )
      .join("");
  }

  function renderChroma(chroma) {
    const tbody = el("chroma-rows");
    el("chroma-path").textContent = (chroma && chroma.path) || "";
    const list = (chroma && chroma.collections) || [];
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty">还没有 collection（或目录不可读）</td></tr>';
      return;
    }
    tbody.innerHTML = list
      .map(
        (item) => `<tr>
          <td class="mono">${RAG.escape(item.name)}</td>
          <td>${(item.doc_types || []).map((t) => `<span class="badge">${RAG.escape(t)}</span>`).join(" ") || "-"}</td>
          <td class="num">${item.count === null ? "-" : RAG.fmtNum(item.count)}</td>
          <td>${item.configured ? "已定义" : '<span class="muted">库里有、定义里没有</span>'}</td>
        </tr>`
      )
      .join("");
  }

  function renderCorpus(stats, pipeline) {
    const corpus = (stats && stats.corpus) || {};
    const paths = (pipeline && pipeline.paths) || {};
    el("corpus-info").innerHTML = `
      <div>PDF 目录：<span class="mono">${RAG.escape(paths.raw || corpus.raw_root || "-")}</span>（${RAG.fmtNum(
      corpus.pdf_count || 0
    )} 个）</div>
      <div>切分目录：<span class="mono">${RAG.escape(paths.split || corpus.split_root || "-")}</span>（${RAG.fmtNum(
      corpus.json_count || 0
    )} 个 JSON）</div>`;
  }

  function renderJobs(jobs) {
    const tbody = el("job-rows");
    if (!jobs.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty">还没有任务</td></tr>';
      return;
    }
    const order = { running: 0, pending: 1 };
    const sorted = jobs.slice().sort((a, b) => {
      const rank = (order[a.status] ?? 2) - (order[b.status] ?? 2);
      return rank !== 0 ? rank : (b.created_at || 0) - (a.created_at || 0);
    });
    tbody.innerHTML = sorted
      .map((job) => {
        const percent = Math.round((job.progress || 0) * 100);
        return `<tr>
          <td class="mono small">${RAG.escape(job.id)}</td>
          <td>${RAG.escape(RAG.kindLabel(job.kind))}</td>
          <td><span class="job-status ${RAG.escape(job.status)}">${RAG.escape(
            RAG.jobLabel(job.status)
          )}</span></td>
          <td>
            <div class="mini-progress" title="${percent}%"><div class="bar" style="width:${percent}%"></div></div>
            <span class="muted small">${percent}%</span>
          </td>
          <td class="small">${RAG.fmtDuration(job.started_at, job.finished_at)}</td>
          <td class="small">${RAG.fmtTime(job.started_at)}</td>
          <td><button type="button" data-job="${RAG.escape(job.id)}">查看</button></td>
        </tr>`;
      })
      .join("");
    tbody.querySelectorAll("button[data-job]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const job = sorted.find((item) => item.id === btn.getAttribute("data-job"));
        RAG.watchJob(btn.getAttribute("data-job"), {
          silent: false,
          title: job ? RAG.kindLabel(job.kind) : "任务",
        });
      });
    });
  }

  function renderCockpit(pipeline) {
    if (!pipeline) {
      el("cockpit-time").textContent = "无法读取流水线状态";
      return;
    }
    el("cockpit-time").textContent = `更新于 ${new Date(pipeline.generated_at * 1000).toLocaleTimeString(
      "zh-CN"
    )}`;
    renderStages(pipeline.stages || []);
    renderNext(pipeline.next_step);
    renderTodo(pipeline.todo || []);
  }

  async function load(force) {
    try {
      const [pipeline, stats, health, jobs] = await Promise.all([
        RAG.pipelineStatus(force),
        RAG.get("/api/stats"),
        RAG.get("/health"),
        RAG.get("/api/jobs", { limit: 20 }),
      ]);
      renderCockpit(pipeline);
      renderSummary(stats, health, pipeline);
      renderScopes(stats.db);
      renderBm25(stats.bm25);
      renderChroma(stats.chroma);
      renderCorpus(stats, pipeline);
      renderJobs(jobs.jobs || []);
    } catch (err) {
      el("cockpit-time").textContent = err.message;
      RAG.toast(err.message, "error");
    }
  }

  el("refresh").addEventListener("click", () => {
    RAG.invalidatePipeline();
    load(true);
  });
  document.addEventListener("DOMContentLoaded", () => load(false));
})();
