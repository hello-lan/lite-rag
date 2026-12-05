/* 知识库定义页（knowledge-base.html）：结构同步状态与每套知识库的字段 / 存储明细。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  // 每套语料回答什么问题：只用于页面说明。新增语料没配文案时走兜底。
  const PURPOSE = {
    financial_report: "按公司、报告期和章节检索财报正文与附注，适合查具体经营与财务数字。",
    investor_materials: "按公司、年份和材料类型检索互动问答、调研纪要与研报，适合查管理层表态。",
    knowledge: "按年份、人物和场合检索投资理论与入门问答，适合查观点和概念。",
  };

  // 先看能不能筛，再看正文，最后是仅存档的字段。
  const ROLE_ORDER = { meta: 0, embed: 1, sqlite: 2 };
  const ROLE_LABEL = {
    meta: { text: "可筛选", cls: "role-meta" },
    embed: { text: "正文", cls: "role-embed" },
    sqlite: { text: "仅存档", cls: "role-sqlite" },
  };

  // 常见校验规则翻成人话，没收录的直接展示原始规则。
  const PATTERN_HINTS = {
    "^\\d{6}$": "6 位数字代码，如 600519",
    "^20\\d{2}(Q[1-4]|H[12])?$": "如 2024、2024H1、2024Q3",
  };

  function purposeOf(scope) {
    return PURPOSE[scope.name] || "本套语料的字段定义与可筛选能力如下。";
  }

  function typeChips(scope) {
    const types = scope.types || [];
    if (!types.length) return '<span class="muted small">未定义材料类型</span>';
    return types
      .map(
        (item) =>
          `<span class="chip" title="doc_type=${RAG.escape(item.value)}">${RAG.escape(item.label)}</span>`
      )
      .join("");
  }

  function constraintHtml(field) {
    const values = Object.keys(field.values || {});
    if (values.length) {
      return `<div class="value-chips">${values
        .map(
          (key) =>
            `<span class="value-chip" title="${RAG.escape(key)}">${RAG.escape(
              field.values[key]
            )}</span>`
        )
        .join("")}</div>`;
    }
    if (field.role === "embed") return '<span class="muted">整段正文，生成向量</span>';
    if (field.type === "int") {
      const hasMin = field.min !== null && field.min !== undefined;
      const hasMax = field.max !== null && field.max !== undefined;
      if (hasMin || hasMax) {
        return `<span class="mono">${hasMin ? RAG.escape(field.min) : "…"}–${
          hasMax ? RAG.escape(field.max) : "…"
        }</span>`;
      }
      return '<span class="muted">整数</span>';
    }
    if (field.pattern) {
      const hint = PATTERN_HINTS[field.pattern];
      return hint ? RAG.escape(hint) : `格式 <span class="mono small">${RAG.escape(field.pattern)}</span>`;
    }
    return '<span class="muted">自由文本</span>';
  }

  function roleHtml(field) {
    const role = ROLE_LABEL[field.role] || { text: field.role, cls: "role-sqlite" };
    let html = `<span class="role-pill ${role.cls}">${RAG.escape(role.text)}</span>`;
    // 接口模型是启动时生成的，新字段要重启才认。
    if (field.role === "meta" && field.active === false) {
      html +=
        '<span class="badge warn" title="查询接口还是启动时的旧结构，重启服务后才会生效">重启后生效</span>';
    }
    return html;
  }

  function storageRows(scope) {
    const rows = [
      ["查询接口", `POST /${scope.name}/query`],
      ["sqlite 表", scope.table],
      ["向量 collection", scope.collection],
      ["BM25 索引", scope.bm25],
      ["向量化字段", scope.embed_field],
      ["Chroma 元数据", (scope.chroma_fields || []).join("、")],
      ["sqlite 索引", (scope.index_columns || []).join("、")],
    ];
    return rows
      .map(
        ([label, value]) =>
          `<dt>${RAG.escape(label)}</dt><dd class="mono">${RAG.escape(value || "—")}</dd>`
      )
      .join("");
  }

  function renderScope(scope) {
    const fields = (scope.fields || []).slice().sort((a, b) => {
      const left = ROLE_ORDER[a.role] === undefined ? 9 : ROLE_ORDER[a.role];
      const right = ROLE_ORDER[b.role] === undefined ? 9 : ROLE_ORDER[b.role];
      return left - right;
    });
    const filterable = fields.filter((field) => field.role === "meta").length;
    const typeCount = (scope.types || []).length;

    const rows = fields
      .map(
        (field) => `<tr>
          <td>
            <div class="field-name">
              <b>${RAG.escape(field.label)}</b>
              <code>${RAG.escape(field.name)}</code>
            </div>
          </td>
          <td><div class="field-role">${roleHtml(field)}</div></td>
          <td class="field-constraint">${constraintHtml(field)}</td>
        </tr>`
      )
      .join("");

    const card = document.createElement("section");
    card.className = "card kb-card";
    card.innerHTML = `
      <header class="kb-head">
        <div class="kb-head-main">
          <div class="kb-title-row">
            <h2 class="kb-title">${RAG.escape(scope.label)}</h2>
            <span class="kb-scope mono">${RAG.escape(scope.name)}</span>
          </div>
          <p class="kb-purpose">${RAG.escape(purposeOf(scope))}</p>
        </div>
        <div class="kb-metrics">
          <div class="kb-metric"><b>${fields.length}</b><span>字段</span></div>
          <div class="kb-metric"><b>${filterable}</b><span>可筛选</span></div>
          <div class="kb-metric"><b>${typeCount}</b><span>材料类型</span></div>
        </div>
      </header>

      <div class="kb-section">
        <h3>收录材料 <span class="muted small">检索时可用 doc_type 精确指定</span></h3>
        <div class="chip-row">${typeChips(scope)}</div>
      </div>

      <div class="kb-section">
        <h3>字段与检索能力 <span class="muted small">「可筛选」的字段可以直接写进检索条件</span></h3>
        <div class="table-wrap">
          <table class="field-table">
            <thead><tr><th>字段</th><th>用途</th><th>取值与约束</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>

      <details class="kb-storage">
        <summary>技术细节 <span class="muted small">表、向量库与接口</span></summary>
        <dl class="kv">${storageRows(scope)}</dl>
      </details>`;
    return card;
  }

  function paintSync(data) {
    const plan = data.plan || {};
    const changes = plan.changes || 0;
    const badge = el("plan-badge");
    const desc = el("sync-desc");
    const apply = el("apply");
    const reset = el("reset");

    el("schema-path").textContent = data.path || "schema.yaml";
    el("sync-time").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    el("plan-lines").textContent = (plan.lines || []).join("\n") || "没有差异";
    el("plan-count").textContent = changes ? `${changes} 项` : "";
    el("sync-detail").hidden = changes === 0;
    el("stale-note").hidden = !data.models_stale;

    apply.title = "";
    if (plan.destructive) {
      badge.className = "badge err";
      badge.textContent = "需要重建";
      desc.textContent =
        "配置结构与现有数据不兼容，需要重建知识库后才能继续使用。重建会清空已有 chunk、BM25 和向量，需要重新入库。";
      apply.hidden = true;
      reset.hidden = false;
      reset.disabled = false;
      return;
    }

    reset.hidden = true;
    apply.hidden = false;
    apply.disabled = changes === 0;
    if (changes) {
      badge.className = "badge warn";
      badge.textContent = `${changes} 项待同步`;
      desc.textContent = "配置改过了，改动还没写入数据库。同步只会新增字段和索引，不动已有数据。";
    } else {
      badge.className = "badge ok";
      badge.textContent = "已同步";
      desc.textContent = "数据库结构与配置一致，不需要操作。";
      apply.title = "结构已经同步，没有待应用的变更";
    }
  }

  function paintError(err) {
    el("plan-badge").className = "badge err";
    el("plan-badge").textContent = "检查失败";
    el("sync-desc").textContent = "读取配置失败，请检查 schema.yaml 的格式后重试。";
    el("apply").hidden = false;
    el("apply").disabled = true;
    el("reset").hidden = true;
    el("sync-detail").hidden = true;
    el("stale-note").hidden = true;
    el("scope-count").textContent = "";

    const list = el("scope-list");
    list.innerHTML = "";
    const message = document.createElement("div");
    message.className = "card empty";
    message.textContent = err.message || "无法读取知识库定义";
    list.appendChild(message);
  }

  function renderScopes(scopes) {
    const list = el("scope-list");
    el("scope-count").textContent = scopes.length ? `（${scopes.length}）` : "";
    list.innerHTML = "";
    if (!scopes.length) {
      const empty = document.createElement("div");
      empty.className = "card empty";
      empty.textContent = "还没有定义任何知识库。";
      list.appendChild(empty);
      return;
    }
    scopes.forEach((scope) => list.appendChild(renderScope(scope)));
  }

  async function load() {
    const refresh = el("refresh");
    refresh.disabled = true;
    try {
      const data = await RAG.get("/api/schema");
      const scopes = data.scopes || [];
      paintSync(data);
      renderScopes(scopes);
      el("scope-list").setAttribute("aria-busy", "false");
    } catch (err) {
      paintError(err);
      el("scope-list").setAttribute("aria-busy", "false");
    } finally {
      refresh.disabled = false;
    }
  }

  function setBusy(busy) {
    el("refresh").disabled = busy;
    el("apply").disabled = busy;
    el("reset").disabled = busy;
  }

  async function apply(reset) {
    if (
      reset &&
      !window.confirm("重建会清空现有 chunk、BM25 索引和向量，需要重新入库。确定继续？")
    ) {
      return;
    }
    setBusy(true);
    const progress = el("schema-job-progress");
    if (progress) {
      progress.classList.remove("hidden");
      RAG.paintProgress(progress, {
        status: "pending",
        progress: 0,
        progress_mode: "indeterminate",
        message: "正在提交结构同步任务",
      });
    }
    try {
      const response = await RAG.post("/api/tasks/schema_apply", {
        values: reset ? { reset: true } : {},
      });
      if (progress && response.job) RAG.paintProgress(progress, response.job);
      RAG.startJob(response, {
        title: reset ? "重建知识库" : "同步结构",
        onUpdate: (job) => {
          if (progress) RAG.paintProgress(progress, job);
        },
        onDone: (job) => {
          if (progress) RAG.paintProgress(progress, job);
          setBusy(false);
          load();
        },
      });
    } catch (err) {
      setBusy(false);
      if (progress) {
        RAG.paintProgress(progress, {
          status: "failed",
          progress: 0,
          progress_mode: "indeterminate",
          error: err.message,
        });
      }
      RAG.toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("refresh").addEventListener("click", load);
    el("apply").addEventListener("click", () => apply(false));
    el("reset").addEventListener("click", () => apply(true));
    load();
  });
})();
