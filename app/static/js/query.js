(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const ENDPOINTS = {
    financial_report: "/financial_report/query",
    investor_materials: "/investor_materials/query",
    knowledge: "/knowledge/query",
  };

  const SCOPE_LABEL = {
    financial_report: "定期报告",
    investor_materials: "投资者材料",
    knowledge: "投资通识",
  };

  const DOC_TYPE_LABEL = {
    filing: "定期报告",
    ir_qa: "互动问答",
    ir_activities: "投资者关系活动记录",
    research: "研报",
    news: "新闻",
    investment_theory: "投资理论",
    beginner: "入门答疑",
  };

  const state = { scope: "financial_report", busy: false };

  // ---------------- 语料切换 ----------------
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
        const value = String(input.value || "").trim();
        if (!value) {
          delete body[key];
          return;
        }
        body[key] = key === "year" ? Number(value) : value;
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

  function renderAnswer(answer, info) {
    const card = el("answer-card");
    if (!answer) {
      card.classList.add("hidden");
      el("answer-body").textContent = "";
      return;
    }
    card.classList.remove("hidden");
    el("answer-body").textContent = answer;
    el("answer-hint").textContent = info ? `${SCOPE_LABEL[info.collection] || info.collection} · ${info.mode}` : "";
  }

  function hitSource(hit) {
    const bits = [hit.title || hit.source_name || ""];
    if (hit.stock_name) bits.push(hit.stock_name);
    if (hit.period) bits.push(hit.period);
    if (hit.year) bits.push(String(hit.year));
    if (hit.published_on) bits.push(hit.published_on);
    if (hit.figure) bits.push(hit.figure);
    if (hit.occasion) bits.push(hit.occasion);
    if (hit.section) bits.push(hit.section);
    if (hit.entity) bits.push(hit.entity);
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
      hint.textContent = info ? `${SCOPE_LABEL[info.collection] || info.collection} · ${info.mode}` : "";
      tbody.innerHTML = '<tr><td colspan="4" class="empty">没有命中，换个说法或放宽筛选条件</td></tr>';
      return;
    }
    hint.textContent = `${hits.length} 条${
      info ? ` · ${SCOPE_LABEL[info.collection] || info.collection} · ${info.mode}` : ""
    }`;
    tbody.innerHTML = hits
      .map((hit) => {
        const score =
          typeof hit.score === "number"
            ? `${hit.score_name || ""} ${hit.score.toFixed(4)}`.trim()
            : "-";
        const docType = DOC_TYPE_LABEL[hit.doc_type] || hit.doc_type || "";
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
    el("query-hint").textContent = `请求 ${ENDPOINTS[state.scope]}`;
    try {
      // 直接用 fetch：大模型失败时接口返回 502 且仍带 hits，需要同时展示。
      const result = await postJson(ENDPOINTS[state.scope], body);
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
          ? `${SCOPE_LABEL[data.collection] || data.collection} · ${data.mode} · ${data.output}`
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

  document.addEventListener("DOMContentLoaded", () => {
    el("scope").addEventListener("change", switchScope);
    el("query-form").addEventListener("submit", submit);
    el("query-form").addEventListener("input", refreshFiltersHint);
    el("query-form").addEventListener("change", refreshFiltersHint);
    switchScope();
  });
})();
