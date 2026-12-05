/* 向量化入库页：引导式导入、索引健康与向量重算。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const el = (id) => document.getElementById(id);
  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);
  const num = (value) => RAG.fmtNum(value === null || value === undefined ? 0 : value);

  const state = {
    options: null,
    tasks: null,
    stats: null,
    pipeline: null,
    precheck: null,
    precheckKey: "",
    busy: false,
    checking: false,
    jobRunning: false,
    refreshTimer: null,
    initialized: false,
  };

  function currentValues() {
    return {
      directory: el("ingest-directory").value.trim(),
      knowledge_base: el("ingest-knowledge-base").value,
    };
  }

  function valueKey(values) {
    return JSON.stringify({
      directory: values.directory,
      knowledge_base: values.knowledge_base,
    });
  }

  function scopeLabel(name) {
    const found = ((state.options && state.options.scopes) || []).find(
      (item) => item.name === name
    );
    return found ? found.label : name;
  }

  function setMessage(target, message, tone) {
    if (!target) return;
    target.textContent = message || "";
    target.className = `field-message${tone ? ` ${tone}` : ""}`;
  }

  function setJobState(label, tone) {
    const badge = el("import-job-state");
    if (!badge) return;
    badge.textContent = label;
    badge.className = `badge${tone ? ` ${tone}` : ""}`;
  }

  function setBusy(busy, label) {
    state.busy = busy;
    const hasOptions = Boolean(state.options && state.options.scopes && state.options.scopes.length);
    const controls = [
      el("ingest-directory"),
      el("ingest-browse"),
      el("ingest-precheck"),
      el("ingest-run"),
      el("ingest-bm25"),
      el("ingest-force"),
      el("reembed-run"),
      el("reembed-force"),
    ];
    controls.forEach((control) => {
      if (control) control.disabled = busy;
    });
    const knowledgeBase = el("ingest-knowledge-base");
    if (knowledgeBase) knowledgeBase.disabled = busy || !hasOptions;
    if (busy) {
      setJobState(label || "任务进行中", "warn");
    } else if (state.pipeline) {
      const overall = overallHealth(state.pipeline);
      setJobState(overall.short, overall.tone);
    }
  }

  function renderOptions(options) {
    state.options = options;
    const select = el("ingest-knowledge-base");
    const previous = select.value;
    const scopes = options.scopes || [];
    select.innerHTML = scopes.length
      ? '<option value="">请选择知识库…</option>' +
        scopes
          .map(
            (item) =>
              `<option value="${esc(item.name)}">${esc(item.label)}（${esc(item.name)}）</option>`
          )
          .join("")
      : '<option value="">知识库定义中没有可用范围</option>';
    if (scopes.some((item) => item.name === previous)) select.value = previous;
    select.disabled = state.busy || !scopes.length;
  }

  function findIngestTask() {
    return (((state.tasks || {}).tasks || []).find((task) => task.id === "ingest") || null);
  }

  function applyDefaults() {
    if (state.initialized) return;
    state.initialized = true;
    const task = findIngestTask();
    const directoryParam = ((task && task.params) || []).find((item) => item.name === "directory");
    if (directoryParam && directoryParam.default) {
      el("ingest-directory").value = directoryParam.default;
    }
  }

  function overallHealth(pipeline) {
    const index = (pipeline && pipeline.index) || {};
    const counts = (pipeline && pipeline.counts) || {};
    if (!index.db_ready || (index.missing_tables || []).length) {
      return {
        tone: "err",
        label: "库未就绪",
        short: "需要修复",
        detail: index.db_error || "先应用知识库定义，再开始导入。",
      };
    }
    if (index.model_mismatch) {
      return {
        tone: "warn",
        label: "模型待重算",
        short: "模型不一致",
        detail: "当前配置的 embedding 模型与库内记录不一致。",
      };
    }
    if (index.chroma_mismatch) {
      return {
        tone: "warn",
        label: "向量待修复",
        short: "向量不一致",
        detail: "向量条数与 sqlite chunk 数不一致。",
      };
    }
    if ((index.bm25_missing || []).length) {
      return {
        tone: "warn",
        label: "BM25 待修复",
        short: "索引不完整",
        detail: `缺少 ${index.bm25_missing.join("、")} 的关键词索引。`,
      };
    }
    if (counts.pending_docs) {
      return {
        tone: "warn",
        label: "有待入库",
        short: `${num(counts.pending_docs)} 份待入库`,
        detail: "预切分 JSON 比当前库内文档多，可以继续导入。",
      };
    }
    if (counts.orphan_docs) {
      return {
        tone: "warn",
        label: "有待清理",
        short: `${num(counts.orphan_docs)} 份待清理`,
        detail: "库内部分文档已不在当前 JSON 目录中，下次导入会清理其 chunk。",
      };
    }
    if (!counts.chunks) {
      return {
        tone: "",
        label: "等待入库",
        short: "尚无数据",
        detail: "知识库结构已就绪，还没有可检索的 chunk。",
      };
    }
    return {
      tone: "ok",
      label: "索引健康",
      short: "运行正常",
      detail: "sqlite、BM25 和向量索引当前一致。",
    };
  }

  function renderHealth(stats, pipeline) {
    const counts = (pipeline && pipeline.counts) || {};
    const index = (pipeline && pipeline.index) || {};
    const bm25 = index.bm25 || {};
    const bm25Ready = Object.values(bm25).filter((item) => item && item.exists).length;
    const bm25Total = Object.keys(bm25).length;
    const vectorText =
      counts.vector_chunks === null || counts.vector_chunks === undefined
        ? "未知"
        : num(counts.vector_chunks);
    const chunks = num(counts.chunks);
    const health = overallHealth(pipeline);

    const badge = el("index-health-badge");
    badge.textContent = health.label;
    badge.className = `badge${health.tone ? ` ${health.tone}` : ""}`;

    el("index-health").innerHTML = `
      <div class="health-primary ${health.tone ? "is-" + health.tone : ""}">
        <span>${esc(health.short)}</span>
        <b>${esc(health.detail)}</b>
      </div>
      <div class="health-metric-grid">
        <div><span>待入库</span><b>${num(counts.pending_docs)}</b><small>份 JSON</small></div>
        <div><span>chunk</span><b>${chunks}</b><small>sqlite 原文</small></div>
        <div><span>向量</span><b>${vectorText}</b><small>${num(counts.collections)} 个 collection</small></div>
        <div><span>BM25</span><b>${num(bm25Ready)} / ${num(bm25Total)}</b><small>知识库</small></div>
      </div>
      <div class="health-model">
        <span>当前模型</span>
        <code title="${esc(index.model_name || "")}">${esc(index.model_name || "未配置")}</code>
      </div>`;

    const healthTimeout = el("refresh");
    if (healthTimeout) healthTimeout.title = `统计：JSON ${num(counts.json)} 份，已入库 ${num(counts.ingested_docs)} 份`;
    el("reembed-warning").classList.toggle("hidden", !index.model_mismatch);
    if (index.model_mismatch) {
      el("reembed-warning").innerHTML = `
        <b>当前模型与库内记录不一致</b>
        <div class="small">当前：<code>${esc(index.model_name || "未配置")}</code></div>
        <div class="small">库内：<code>${esc((index.db_models || []).join("、") || "未记录")}</code></div>`;
    } else {
      el("reembed-warning").innerHTML = "";
    }
    el("reembed-advanced").open = Boolean(index.model_mismatch);
    el("reembed-run").classList.toggle("attention", Boolean(index.model_mismatch));
    return stats;
  }

  function scopeState(scope, item, bm25, currentModel) {
    if (!item.exists) {
      return {
        tone: "err",
        label: "未建表",
        issue: "当前知识库还没有 sqlite 表，需要先应用知识库定义。",
      };
    }
    if (!item.chunks) {
      return {
        tone: "",
        label: "空库",
        issue: "结构已就绪，还没有文档写入。",
      };
    }
    if (item.vector_unknown) {
      return {
        tone: "warn",
        label: "向量未知",
        issue: "collection 存在，但暂时读不到向量条数。",
      };
    }
    if (item.vectors !== item.chunks) {
      return {
        tone: "warn",
        label: "向量待修复",
        issue: `sqlite 有 ${num(item.chunks)} 个 chunk，向量库有 ${num(item.vectors)} 条。`,
      };
    }
    if (!bm25 || !bm25.exists) {
      return {
        tone: "warn",
        label: "BM25 缺失",
        issue: "关键词索引不存在，可重建 BM25 或重新导入。",
      };
    }
    if ((item.models || []).length && currentModel && !item.models.includes(currentModel)) {
      return {
        tone: "warn",
        label: "模型待重算",
        issue: `库内记录为 ${item.models.join("、")}，当前模型为 ${currentModel}。`,
      };
    }
    return {
      tone: "ok",
      label: "健康",
      issue: "向量与关键词索引均可用于当前知识库。",
    };
  }

  function renderScopes(stats, pipeline) {
    const grid = el("scope-health-grid");
    const scopes =
      ((state.options && state.options.scopes) || []).length
        ? state.options.scopes
        : Object.keys(((stats && stats.db) || {}).scopes || {}).map((name) => ({
            name,
            label: name,
          }));
    if (!scopes.length) {
      grid.innerHTML = '<div class="notice warn">没有读取到知识库定义，请先检查 schema.yaml。</div>';
      return;
    }
    const dbScopes = ((stats && stats.db) || {}).scopes || {};
    const bm25 = ((stats && stats.bm25) || {});
    const currentModel = (((pipeline || {}).index || {}).model_name) || "";
    grid.innerHTML = scopes
      .map((scope) => {
        const item = dbScopes[scope.name] || {
          table: "",
          exists: false,
          chunks: 0,
          docs: 0,
          models: [],
          vectors: 0,
          vector_unknown: false,
        };
        const stateInfo = scopeState(scope.name, item, bm25[scope.name], currentModel);
        const vectors = item.vector_unknown ? null : item.vectors;
        const coverage =
          vectors === null || !item.chunks
            ? 0
            : Math.max(0, Math.min(100, Math.round((vectors / item.chunks) * 100)));
        const modelText = (item.models || []).join("、") || "未记录";
        const action = item.exists
          ? `<button type="button" class="scope-action" data-import-scope="${esc(scope.name)}">导入到此库</button>`
          : '<a class="button-link" href="/knowledge-base">去应用定义</a>';
        return `<article class="scope-health-card">
          <div class="scope-card-head">
            <div>
              <h3>${esc(scope.label)}</h3>
              <code>${esc(scope.name)}</code>
            </div>
            <span class="badge${stateInfo.tone ? ` ${stateInfo.tone}` : ""}">${esc(stateInfo.label)}</span>
          </div>
          <div class="scope-metrics">
            <div><span>文档</span><b>${num(item.docs)}</b></div>
            <div><span>chunk</span><b>${num(item.chunks)}</b></div>
            <div><span>向量</span><b>${vectors === null ? "未知" : num(vectors)}</b></div>
            <div><span>BM25</span><b>${bm25[scope.name] && bm25[scope.name].exists ? "可用" : "缺失"}</b></div>
          </div>
          <div class="coverage-block">
            <div class="coverage-label">
              <span>向量覆盖</span>
              <b>${vectors === null ? "未知" : `${coverage}%`}</b>
            </div>
            <div class="coverage-track" aria-hidden="true"><span style="width: ${coverage}%"></span></div>
          </div>
          <div class="scope-model"><span>库内模型</span><code title="${esc(modelText)}">${esc(modelText)}</code></div>
          <p class="scope-issue">${esc(stateInfo.issue)}</p>
          <div class="scope-card-foot">${action}</div>
        </article>`;
      })
      .join("");
  }

  function clearPrecheck() {
    state.precheck = null;
    state.precheckKey = "";
    const result = el("precheck-result");
    result.innerHTML = "";
    result.classList.add("hidden");
    el("ingest-outcome").classList.add("hidden");
  }

  function contractHtml(contract, open) {
    const rules = (contract.required_by_doc_type || [])
      .map((item) => {
        const required = (item.required || []).map((name) => `<code>${esc(name)}</code>`).join("、");
        const conditional = (item.conditional || [])
          .map(
            (rule) =>
              `<li><code>${esc(rule.field)}</code>：${esc(rule.when)}${
                rule.required ? "，必填" : ""
              }</li>`
          )
          .join("");
        return `<li><b>${esc(item.label || item.doc_type)}</b>（<code>${esc(
          item.doc_type
        )}</code>）：${required || "无额外字段"}${conditional ? `<ul>${conditional}</ul>` : ""}</li>`;
      })
      .join("");
    return `<details class="precheck-contract"${open ? " open" : ""}>
      <summary>目标知识库格式与必填字段</summary>
      <div class="muted small">${esc(contract.locations || "")}</div>
      <ul>${rules}</ul>
      <pre class="plan">${esc(JSON.stringify(contract.example || {}, null, 2))}</pre>
    </details>`;
  }

  function renderPrecheck(report) {
    const target = el("precheck-result");
    target.classList.remove("hidden");
    if (report.ok) {
      const warnings = (report.warnings || [])
        .slice(0, 5)
        .map((item) => `<li><code>${esc(item.file)}</code>：${esc(item.message)}</li>`)
        .join("");
      target.innerHTML = `
        <div class="notice ok">
          <b>格式检查通过</b>：读取 ${num(report.file_count)} 个文件，
          ${num(report.chunk_count)} 个 chunk，与
          ${esc(report.knowledge_base_label || report.knowledge_base)} 匹配。
        </div>
        ${warnings ? `<div class="precheck-warnings"><b>提示</b><ul>${warnings}</ul></div>` : ""}
        ${contractHtml(report.contract || {}, false)}`;
      return;
    }
    const errors = report.errors || [];
    const first = errors
      .slice(0, 5)
      .map(
        (item) =>
          `<li><code>${esc(item.file)}</code>${
            item.loc && item.loc !== "file" ? ` [${esc(item.loc)}]` : ""
          }：${esc(item.message)}</li>`
      )
      .join("");
    const remaining = errors
      .slice(5, 50)
      .map(
        (item) =>
          `<li><code>${esc(item.file)}</code>${
            item.loc && item.loc !== "file" ? ` [${esc(item.loc)}]` : ""
          }：${esc(item.message)}</li>`
      )
      .join("");
    const extra = errors.length > 50 ? `<p class="muted small">还有 ${num(errors.length - 50)} 条错误未展开。</p>` : "";
    target.innerHTML = `
      <div class="notice err">
        <b>格式检查未通过</b>：${num(report.valid_files)} 个文件有效，
        ${num(report.invalid_files)} 个文件需要修正。
        <ul class="precheck-error-list">${first}</ul>
      </div>
      ${
        remaining
          ? `<details class="precheck-more-errors"><summary>查看更多错误</summary><ul class="precheck-error-list">${remaining}</ul>${extra}</details>`
          : ""
      }
      ${contractHtml(report.contract || {}, true)}`;
  }

  function requireInputs() {
    const values = currentValues();
    if (!values.directory || !values.knowledge_base) {
      setMessage(
        el("ingest-input-hint"),
        !values.directory ? "请选择或填写 JSON 文件目录。" : "请选择目标知识库。",
        "error"
      );
      (!values.directory ? el("ingest-directory") : el("ingest-knowledge-base")).focus();
      return null;
    }
    setMessage(el("ingest-input-hint"), "");
    return values;
  }

  function confirmRun(values) {
    const prechecked =
      state.precheck &&
      state.precheckKey === valueKey(values) &&
      state.precheck.ok;
    if (prechecked) return true;
    if (state.precheck && state.precheckKey === valueKey(values)) {
      return window.confirm(
        "格式检查发现错误。正式写入仍会再次校验，继续运行可能导致任务失败。确定继续吗？"
      );
    }
    return window.confirm(
      "当前目录还没有通过格式检查。正式写入前后端会再次校验，是否继续？"
    );
  }

  function showIngestOutcome(job, values) {
    const target = el("ingest-outcome");
    target.classList.remove("hidden");
    if (job.status === "succeeded") {
      const report =
        state.precheck && state.precheckKey === valueKey(values) ? state.precheck : null;
      target.innerHTML = `
        <div class="notice ok">
          <b>向量化入库完成</b>
          <p>${esc(scopeLabel(values.knowledge_base))} 已从
            <code>${esc(values.directory)}</code> 完成写入${
              report ? `，本次检查包含 ${num(report.file_count)} 个文件和 ${num(report.chunk_count)} 个 chunk` : ""
            }。</p>
          <div class="outcome-actions">
            <a class="button-link" href="/store-inspect">查看库数据</a>
            <button type="button" data-continue-import>继续导入</button>
          </div>
        </div>`;
      const cont = target.querySelector("[data-continue-import]");
      if (cont) {
        cont.addEventListener("click", () => {
          target.classList.add("hidden");
          el("ingest-directory").focus();
          el("ingest-directory").select();
        });
      }
      return;
    }
    const message = job.error || job.message || "任务未完成。";
    target.innerHTML = `
      <div class="notice err">
        <b>${job.status === "cancelled" ? "任务已取消" : "入库失败"}</b>
        <p>${esc(message)}</p>
        <button type="button" data-open-job>查看任务详情</button>
      </div>`;
    const open = target.querySelector("[data-open-job]");
    if (open) {
      open.addEventListener("click", () =>
        RAG.watchJob(job.id, { title: "导入并向量化" })
      );
    }
  }

  async function submitTask(taskId, values, title, runningLabel, onSuccess) {
    state.jobRunning = true;
    setBusy(true, runningLabel);
    el("ingest-outcome").classList.add("hidden");
    const progress =
      taskId === "reembed" ? el("reembed-job-progress") : el("ingest-job-progress");
    if (progress) {
      progress.classList.remove("hidden");
      RAG.paintProgress(progress, {
        status: "pending",
        progress: 0,
        progress_mode: "indeterminate",
        message: "正在提交任务",
      });
    }
    try {
      const response = await RAG.post(`/api/tasks/${encodeURIComponent(taskId)}`, { values });
      if (progress && response.job) RAG.paintProgress(progress, response.job);
      RAG.startJob(response, {
        title,
        onUpdate: (job) => {
          setJobState(job.status === "pending" ? "排队中" : runningLabel, "warn");
          if (progress) RAG.paintProgress(progress, job);
        },
        onDone: async (job) => {
          if (progress) RAG.paintProgress(progress, job);
          state.jobRunning = false;
          setBusy(false);
          if (job.status === "succeeded") {
            setJobState("运行完成", "ok");
            el("runs-card").open = true;
            if (onSuccess) onSuccess(job);
          } else {
            setJobState(job.status === "cancelled" ? "已取消" : "运行失败", "err");
          }
          await refresh(false);
        },
      });
    } catch (err) {
      state.jobRunning = false;
      setBusy(false);
      setJobState("提交失败", "err");
      if (progress) {
        RAG.paintProgress(progress, {
          status: "failed",
          progress: 0,
          progress_mode: "indeterminate",
          error: err.message,
        });
      }
      setMessage(
        taskId === "reembed" ? el("reembed-result") : el("ingest-run-hint"),
        err.message,
        "error"
      );
      RAG.toast(err.message, "error");
    }
  }

  async function runIngest(mode) {
    const values = requireInputs();
    if (!values) return;
    if (mode === "normal" && !confirmRun(values)) return;
    const payload = { ...values, mode };
    if (mode === "normal" && el("ingest-force").checked) payload.force = true;
    await submitTask(
      "ingest",
      payload,
      mode === "bm25_only" ? "重建 BM25" : "导入并向量化",
      mode === "bm25_only" ? "正在重建 BM25" : "正在向量化",
      (job) => {
        if (mode === "normal") {
          showIngestOutcome(job, values);
        } else {
          const target = el("ingest-outcome");
          target.classList.remove("hidden");
          target.innerHTML = `<div class="notice ok"><b>BM25 已重建</b>：${esc(
            scopeLabel(values.knowledge_base)
          )} 的关键词索引已更新。</div>`;
        }
      }
    );
  }

  async function runPrecheck() {
    const values = requireInputs();
    if (!values || state.checking) return;
    state.checking = true;
    const button = el("ingest-precheck");
    button.disabled = true;
    button.textContent = "正在检查…";
    el("precheck-result").classList.remove("hidden");
    el("precheck-result").innerHTML = '<div class="muted small">正在读取 JSON 并校验字段…</div>';
    try {
      const report = await RAG.post("/api/ingest/precheck", values);
      state.precheck = report;
      state.precheckKey = valueKey(values);
      renderPrecheck(report);
    } catch (err) {
      clearPrecheck();
      el("precheck-result").classList.remove("hidden");
      el("precheck-result").innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
    } finally {
      state.checking = false;
      button.disabled = state.busy;
      button.textContent = "检查文件格式";
    }
  }

  async function runReembed() {
    if (state.busy) return;
    const values = {};
    if (el("reembed-force").checked) values.force = true;
    setMessage(el("reembed-result"), "正在提交向量重算任务…");
    await submitTask("reembed", values, "重算向量", "正在重算向量", (job) => {
      const target = el("reembed-result");
      target.classList.remove("hidden");
      target.innerHTML = `<div class="notice ok">向量已按当前模型重算完成。</div>`;
      if (job && job.result && job.result.force) {
        target.querySelector(".notice").insertAdjacentHTML(
          "beforeend",
          '<div class="muted small">本次使用了强制重写。</div>'
        );
      }
    });
  }

  function renderActiveJob(jobs) {
    if (state.jobRunning) return;
    const active = (jobs || []).find(
      (job) =>
        (job.status === "pending" || job.status === "running") &&
        ["ingest", "reembed", "schema_apply"].includes(job.task_id || job.kind)
    );
    if (active) {
      setBusy(true, active.status === "pending" ? "排队中" : `${RAG.kindLabel(active.kind)}中`);
      clearTimeout(state.refreshTimer);
      state.refreshTimer = setTimeout(() => refresh(false), 4000);
    } else if (state.busy) {
      setBusy(false);
    }
  }

  async function refresh(force) {
    clearTimeout(state.refreshTimer);
    const errorBox = el("index-load-error");
    errorBox.classList.add("hidden");
    try {
      const [stats, pipeline, runs, jobs, options, tasks] = await Promise.all([
        RAG.get("/api/stats"),
        RAG.pipelineStatus(Boolean(force)),
        RAG.get("/api/runs", { limit: 20 }),
        RAG.get("/api/jobs", { limit: 20 }),
        RAG.get("/api/options"),
        RAG.get("/api/tasks"),
      ]);
      state.stats = stats;
      state.pipeline = pipeline;
      state.tasks = tasks;
      renderOptions(options);
      applyDefaults();
      renderHealth(stats, pipeline);
      renderScopes(stats, pipeline);
      RAG.renderRuns(el("run-rows"), runs.runs || []);
      el("run-count").textContent = `${num((runs.runs || []).length)} 条`;
      renderActiveJob(jobs.jobs || []);
      RAG.loadFlowBar(true);
      if (!state.busy) setJobState(overallHealth(pipeline).short, overallHealth(pipeline).tone);
    } catch (err) {
      errorBox.textContent = err.message;
      errorBox.classList.remove("hidden");
    }
  }

  function invalidateForInput() {
    clearPrecheck();
    setMessage(el("ingest-input-hint"), "");
    setMessage(el("ingest-run-hint"), "");
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("refresh").addEventListener("click", () => refresh(true));
    el("ingest-directory").addEventListener("input", invalidateForInput);
    el("ingest-knowledge-base").addEventListener("change", invalidateForInput);
    el("ingest-precheck").addEventListener("click", runPrecheck);
    el("ingest-run").addEventListener("click", () => runIngest("normal"));
    el("ingest-bm25").addEventListener("click", () => runIngest("bm25_only"));
    el("reembed-run").addEventListener("click", runReembed);
    el("ingest-browse").addEventListener("click", () => {
      if (typeof RAG.openDirectoryPicker !== "function") {
        setMessage(el("ingest-input-hint"), "目录选择器没有加载，请刷新页面。", "error");
        return;
      }
      RAG.openDirectoryPicker(el("ingest-directory").value.trim(), (selected) => {
        el("ingest-directory").value = selected;
        invalidateForInput();
      });
    });
    el("scope-health-grid").addEventListener("click", (event) => {
      const button = event.target.closest("[data-import-scope]");
      if (!button) return;
      const scope = button.getAttribute("data-import-scope");
      el("ingest-knowledge-base").value = scope;
      invalidateForInput();
      el("import-workbench").scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
        block: "start",
      });
      el("ingest-directory").focus();
    });
    refresh(true);
  });
})();
