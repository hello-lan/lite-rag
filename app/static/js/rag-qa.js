/* RAG 问答页（rag-qa.html）：调用 /<scope>/query，展示回答与命中的 chunk。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const state = {
    scope: "",
    busy: false,
    scopes: [],
    byName: {},
    docTypeLabel: {},
    hits: [],
  };

  function scopeMeta(name) {
    return state.byName[name] || null;
  }

  // ---------------- 按 schema 生成筛选控件 ----------------
  function fieldControl(scope, field) {
    const id = `f-${scope}-${field.name}`;
    const attrs = `id="${id}" data-field="${RAG.escape(field.name)}" data-type="${RAG.escape(
      field.type || "text"
    )}"`;
    const values = field.values || {};
    const keys = Object.keys(values);
    if (field.type === "enum" && keys.length) {
      const options = keys
        .map((key) => `<option value="${RAG.escape(key)}">${RAG.escape(values[key])}</option>`)
        .join("");
      return `<select ${attrs}><option value="">不限</option>${options}</select>`;
    }
    if (field.type === "int" || field.type === "float") {
      const min = field.min === null || field.min === undefined ? "" : ` min="${field.min}"`;
      const max = field.max === null || field.max === undefined ? "" : ` max="${field.max}"`;
      const step = field.type === "float" ? ' step="0.1"' : ' step="1"';
      return `<input type="number"${min}${max}${step} ${attrs}>`;
    }
    const placeholder = field.pattern ? `格式 ${field.pattern}` : "";
    return `<input type="text" placeholder="${RAG.escape(placeholder)}" ${attrs}>`;
  }

  function renderFilters() {
    const box = el("filter-groups");
    box.innerHTML = "";
    state.scopes.forEach((scope) => {
      const group = document.createElement("div");
      group.className = "form-grid filter-group";
      group.id = `filters-${scope.name}`;
      // 只渲染运行中的接口认识的字段：schema.yaml 改了但没重启时，
      // 新字段在请求模型里还不存在，传上去会被 422 拒绝。
      const fields = (scope.fields || []).filter(
        (field) => field.role === "meta" && field.active !== false
      );
      let inner = "";
      if ((scope.types || []).length) {
        const options = scope.types
          .map((item) => `<option value="${RAG.escape(item.value)}">${RAG.escape(item.label)}</option>`)
          .join("");
        inner += `<div class="field">
            <label for="dt-${RAG.escape(scope.name)}">材料类型</label>
            <select id="dt-${RAG.escape(scope.name)}" data-field="doc_type" data-type="text">
              <option value="">不限类型</option>${options}
            </select>
          </div>`;
      }
      inner += fields
        .map(
          (field) => `<div class="field">
            <label for="f-${RAG.escape(scope.name)}-${RAG.escape(field.name)}">${RAG.escape(field.label)}</label>
            ${fieldControl(scope.name, field)}
          </div>`
        )
        .join("");
      group.innerHTML = inner || '<div class="muted small">这套语料没有可筛选字段</div>';
      box.appendChild(group);
    });
    switchScope();
  }

  function renderScopes() {
    const select = el("scope");
    select.innerHTML = state.scopes
      .map((scope) => `<option value="${RAG.escape(scope.name)}">${RAG.escape(scope.label)}</option>`)
      .join("");
    state.scope = state.scopes.length ? state.scopes[0].name : "";
  }

  function switchScope() {
    state.scope = el("scope").value;
    document.querySelectorAll(".filter-group").forEach((group) => {
      group.classList.toggle("hidden", group.id !== `filters-${state.scope}`);
    });
    refreshFiltersHint();
  }

  /** 筛选条件默认收起：只在有人手动填写时提示已设置几项。 */
  function refreshFiltersHint() {
    const hint = document.querySelector("#filters-detail > summary .hint");
    if (!hint) return;
    const group = document.getElementById(`filters-${state.scope}`);
    let filled = 0;
    if (group) {
      group.querySelectorAll("[data-field]").forEach((input) => {
        if (String(input.value || "").trim()) filled += 1;
      });
    }
    hint.textContent = filled
      ? `已填写 ${filled} 项筛选，检索时以这些为准`
      : "默认留空，由 Agent 按问题推断和填充";
  }

  /** 收集当前语料的筛选字段。后端 extra=forbid，不能带上别的语料的键。 */
  function collectBody() {
    const body = {
      question: el("question").value.trim(),
      mode: el("mode").value || null,
      output: el("output").value || null,
    };
    const topK = el("top_k").value.trim();
    body.top_k = topK ? Number(topK) : null;

    const group = document.getElementById(`filters-${state.scope}`);
    if (group) {
      group.querySelectorAll("[data-field]").forEach((input) => {
        const key = input.getAttribute("data-field");
        const type = input.getAttribute("data-type");
        const value = String(input.value || "").trim();
        if (!value) return;
        body[key] = type === "int" || type === "float" ? Number(value) : value;
      });
    }
    Object.keys(body).forEach((key) => {
      if (body[key] === null) delete body[key];
    });
    return body;
  }

  // ---------------- 结果渲染 ----------------
  function showError(message) {
    el("result-error").innerHTML = message
      ? `<div class="notice err">${RAG.escape(message)}</div>`
      : "";
  }

  function scopeHint(name) {
    const meta = scopeMeta(name);
    return meta ? meta.label : name;
  }

  function renderAnswer(answer, info) {
    const card = el("answer-card");
    if (!answer) {
      card.classList.add("hidden");
      el("answer-body").textContent = "";
      return;
    }
    card.classList.remove("hidden");
    el("answer-body").textContent = answer;
    el("answer-hint").textContent = info ? `${scopeHint(info.collection)} · ${info.mode}` : "";
  }

  /** 来源摘要：标题 + 本语料所有 meta / sqlite 字段。 */
  function hitSource(hit) {
    const meta = scopeMeta(hit.scope || state.scope);
    const bits = [hit.title || hit.source_name || ""];
    (meta ? meta.fields : []).forEach((field) => {
      if (field.role === "embed") return;
      const value = hit[field.name];
      if (value === null || value === undefined || value === "") return;
      bits.push(String(value));
    });
    return bits.filter(Boolean).join(" · ");
  }

  function clearHits(text) {
    el("hits-hint").textContent = "";
    el("hit-rows").innerHTML = `<tr><td colspan="4" class="empty">${RAG.escape(text)}</td></tr>`;
  }

  function renderHits(hits, info) {
    const tbody = el("hit-rows");
    const hint = el("hits-hint");
    if (!hits || !hits.length) {
      hint.textContent = info ? `${scopeHint(info.collection)} · ${info.mode}` : "";
      tbody.innerHTML = '<tr><td colspan="4" class="empty">没有命中，换个说法或放宽筛选条件</td></tr>';
      return;
    }
    hint.textContent = `${hits.length} 条${
      info ? ` · ${scopeHint(info.collection)} · ${info.mode}` : ""
    }`;
    tbody.innerHTML = hits
      .map((hit) => {
        const score =
          typeof hit.score === "number"
            ? `${hit.score_name || ""} ${hit.score.toFixed(4)}`.trim()
            : "-";
        const docType = state.docTypeLabel[hit.doc_type] || hit.doc_type || "";
        return `<tr>
            <td class="num">${RAG.escape(hit.rank)}</td>
            <td class="mono small">${RAG.escape(score)}</td>
            <td class="wrap">
              <div>${RAG.escape(hitSource(hit))}</div>
              <div class="muted small">${RAG.escape(docType)}${
                hit.chunk_idx === undefined || hit.chunk_idx === null ? "" : ` · chunk #${hit.chunk_idx}`
              }</div>
            </td>
            <td class="wrap"><pre class="text">${RAG.escape(hit.chunk_text)}</pre></td>
          </tr>`;
      })
      .join("");
  }

  // ---------------- 请求 ----------------
  async function postJson(path, body) {
    const resp = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const text = await resp.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_err) {
        data = { detail: text };
      }
    }
    return { ok: resp.ok, status: resp.status, data: data || {} };
  }

  function detailText(data) {
    const detail = data && data.detail !== undefined ? data.detail : "";
    if (!detail) return "";
    return typeof detail === "string" ? detail : JSON.stringify(detail);
  }

  async function submit(event) {
    event.preventDefault();
    if (state.busy) return;
    const body = collectBody();
    if (!body.question) {
      RAG.toast("问题不能为空", "error");
      el("question").focus();
      return;
    }

    const button = el("submit");
    state.busy = true;
    button.disabled = true;
    button.textContent = "查询中…";
    showError("");
    el("query-hint").textContent = `请求 /${state.scope}/query`;
    try {
      // 直接用 fetch：大模型失败时接口返回 502 且仍带 hits，需要同时展示。
      const result = await postJson(`/${encodeURIComponent(state.scope)}/query`, body);
      const data = result.data || {};
      if (!result.ok) {
        showError(detailText(data) || `HTTP ${result.status}`);
      }
      if (data.hits) {
        renderHits(data.hits, data);
      } else if (!result.ok) {
        renderHits([], data);
      } else if (data.output === "answer") {
        clearHits("本次只返回回答，没有检索命中");
      }
      renderAnswer(data.answer || "", data);
      if (result.ok) {
        showError("");
        el("query-hint").textContent = data.collection
          ? `${scopeHint(data.collection)} · ${data.mode} · ${data.output}`
          : "";
      }
    } catch (err) {
      showError(err.message || "请求失败");
    } finally {
      state.busy = false;
      button.disabled = false;
      button.textContent = "提问";
    }
  }

  async function loadSchema() {
    const data = await RAG.get("/api/schema");
    state.scopes = data.scopes || [];
    state.byName = {};
    state.docTypeLabel = {};
    state.scopes.forEach((scope) => {
      state.byName[scope.name] = scope;
      (scope.types || []).forEach((item) => {
        state.docTypeLabel[item.value] = item.label;
      });
    });
    const stale = el("stale-note");
    if (stale) stale.hidden = !data.models_stale;
    renderScopes();
    renderFilters();
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("scope").addEventListener("change", switchScope);
    el("query-form").addEventListener("submit", submit);
    el("query-form").addEventListener("input", refreshFiltersHint);
    el("query-form").addEventListener("change", refreshFiltersHint);
    loadSchema().catch((err) => {
      el("filter-groups").innerHTML = `<div class="notice err">${RAG.escape(err.message)}</div>`;
    });
  });
})();
