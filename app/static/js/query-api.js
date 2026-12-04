/* 查询接口页：协议浏览、代码生成与在线调试。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);
  const dataNode = el("query-api-data");
  if (!dataNode) return;

  const data = JSON.parse(dataNode.textContent || "{}");
  const scopes = Array.isArray(data.scopes) ? data.scopes : [];
  const state = {
    scope: scopes.length ? scopes[0].name : "",
    operation: "query",
    language: "curl",
    busy: false,
    responseText: "",
  };

  function currentScope() {
    return scopes.find((item) => item.name === state.scope) || scopes[0] || null;
  }

  function endpointPath(scope, operation) {
    if (!scope) return "/financial_report/query";
    return operation === "retrieve" ? scope.retrieve_path : scope.query_path;
  }

  function normalizeBaseUrl(value) {
    const text = String(value || "").trim().replace(/\/+$/, "");
    if (!text) throw new Error("Base URL 不能为空");
    let parsed;
    try {
      parsed = new URL(text);
    } catch (_err) {
      throw new Error("Base URL 不是合法地址");
    }
    if (!["http:", "https:"].includes(parsed.protocol)) {
      throw new Error("Base URL 只支持 http 或 https");
    }
    return parsed.href.replace(/\/+$/, "");
  }

  function endpointUrl(scope, operation) {
    return `${normalizeBaseUrl(el("api-base-url").value)}${endpointPath(scope, operation)}`;
  }

  function helpText(field) {
    const pieces = [];
    if (field.description) pieces.push(field.description);
    if (field.choices && field.choices.length) {
      pieces.push(
        "取值：" +
          field.choices
            .map((item) => `${item.value}=${item.label}`)
            .join("、")
      );
    }
    if (field.pattern) pieces.push(`格式：${field.pattern}`);
    if (field.min !== null && field.min !== undefined) pieces.push(`最小值：${field.min}`);
    if (field.max !== null && field.max !== undefined) pieces.push(`最大值：${field.max}`);
    return pieces.join(" ");
  }

  function fieldRow(field) {
    return `<tr>
      <td><code>${RAG.escape(field.name)}</code></td>
      <td>${RAG.escape(field.type_label || field.type || "-")}</td>
      <td>${field.required ? '<span class="req">必填</span>' : '<span class="muted">可选</span>'}</td>
      <td class="wrap">${RAG.escape(helpText(field))}</td>
    </tr>`;
  }

  function renderRequestFields() {
    const scope = currentScope();
    if (!scope) {
      el("api-request-field-rows").innerHTML =
        '<tr><td colspan="4" class="empty">没有可用的查询接口</td></tr>';
      return;
    }
    const rows = (data.common_fields || []).map((field) => {
      const next = { ...field };
      if (field.name === "mode" && data.modes) {
        next.choices = data.modes;
      }
      return fieldRow(next);
    });
    if (state.operation === "query") {
      rows.splice(
        3,
        0,
        fieldRow({
          name: "output",
          label: "返回内容",
          type: "枚举",
          type_label: "枚举",
          required: false,
          description: "不传时按 llm.enabled 选择。",
          choices: data.outputs || [],
        })
      );
    }
    (scope.filters || []).forEach((field) => rows.push(fieldRow(field)));
    el("api-request-field-rows").innerHTML = rows.join("");
  }

  function renderHitFieldDocs() {
    const scope = currentScope();
    const box = el("api-hit-fields-doc");
    if (!scope || !(scope.hit_fields || []).length) {
      box.innerHTML = '<span class="muted small">没有可裁剪的命中字段</span>';
      return;
    }
    box.innerHTML = scope.hit_fields
      .map(
        (field) =>
          `<span class="chip"><code>${RAG.escape(field.name)}</code> ${RAG.escape(field.label)}</span>`
      )
      .join("");
  }

  function filterControl(field, index) {
    const id = `api-filter-${state.scope}-${index}`;
    const attrs = `id="${id}" data-filter="${RAG.escape(field.name)}" data-type="${RAG.escape(
      field.type || "text"
    )}"`;
    let control;
    if ((field.choices || []).length) {
      const options = field.choices
        .map(
          (item) =>
            `<option value="${RAG.escape(item.value)}">${RAG.escape(item.label)}</option>`
        )
        .join("");
      control = `<select ${attrs}><option value="">不限</option>${options}</select>`;
    } else if (field.type === "int") {
      const min = field.min === null || field.min === undefined ? "" : ` min="${field.min}"`;
      const max = field.max === null || field.max === undefined ? "" : ` max="${field.max}"`;
      control = `<input type="number" step="1"${min}${max} ${attrs}>`;
    } else {
      const placeholder = field.pattern ? `格式 ${field.pattern}` : "可留空";
      control = `<input type="text" placeholder="${RAG.escape(placeholder)}" ${attrs}>`;
    }
    return `<div class="field">
      <label for="${id}">${RAG.escape(field.label)}</label>
      ${control}
      <span class="muted small mono">${RAG.escape(field.name)}</span>
    </div>`;
  }

  function renderFilters() {
    const scope = currentScope();
    const box = el("api-filter-fields");
    if (!scope || !(scope.filters || []).length) {
      box.innerHTML = '<div class="muted small">这套语料没有可筛选字段</div>';
      refreshFilterCount();
      return;
    }
    box.innerHTML = scope.filters.map(filterControl).join("");
    refreshFilterCount();
  }

  function renderHitFieldControls() {
    const scope = currentScope();
    const box = el("api-hit-fields");
    if (!scope || !(scope.hit_fields || []).length) {
      box.innerHTML = '<span class="muted small">没有可裁剪的命中字段</span>';
      return;
    }
    box.innerHTML = scope.hit_fields
      .map((field, index) => {
        const id = `api-hit-field-${index}`;
        return `<label class="api-check" for="${id}">
          <input id="${id}" type="checkbox" data-hit-field="${RAG.escape(field.name)}">
          <span><code>${RAG.escape(field.name)}</code><small>${RAG.escape(field.label)}</small></span>
        </label>`;
      })
      .join("");
  }

  function refreshFilterCount() {
    let count = 0;
    el("api-filter-fields")
      .querySelectorAll("[data-filter]")
      .forEach((input) => {
        if (String(input.value || "").trim()) count += 1;
      });
    el("api-filter-count").textContent = count ? `已设置 ${count} 项` : "未设置";
  }

  function setActiveTab(container, attribute, value) {
    container.querySelectorAll(`[${attribute}]`).forEach((button) => {
      const active = button.getAttribute(attribute) === value;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
  }

  function updateEndpointPresentation() {
    const scope = currentScope();
    const isQuery = state.operation === "query";
    el("api-endpoint-path").textContent = endpointPath(scope, state.operation);
    el("api-endpoint-note").textContent = isQuery
      ? "按 output 返回命中、回答或两者"
      : "只做检索，不调用大模型";
    el("api-output-control").classList.toggle("hidden", !isQuery);
    el("api-output-field-row").classList.toggle("hidden", !isQuery);
    el("api-answer-field-row").classList.toggle("hidden", !isQuery);
    el("api-output-default-copy").textContent = data.llm_enabled
      ? "当前配置相当于 both"
      : "当前配置相当于 hits";
    setActiveTab(el("api-scope-tabs"), "data-scope", state.scope);
    setActiveTab(el("api-operation-tabs"), "data-operation", state.operation);
    el("api-debug-scope").value = state.scope;
    el("api-debug-operation").value = state.operation;
  }

  function exampleFilterValue(field) {
    if (field.name === "stock_code") return "600519";
    if (field.name === "stock_name") return "贵州茅台";
    if (field.name === "period") return "2025";
    if (field.name === "year") return 2024;
    if ((field.choices || []).length) return field.choices[0].value;
    if (field.type === "int") return field.min === null || field.min === undefined ? 1 : field.min;
    return "示例值";
  }

  function sampleBody() {
    const scope = currentScope();
    const body = { question: "2025 年毛利率是多少？" };
    body.mode = "hybrid";
    body.top_k = 5;
    if (state.operation === "query") body.output = "both";
    (scope ? scope.filters || [] : []).slice(0, 2).forEach((field) => {
      body[field.name] = exampleFilterValue(field);
    });
    if (scope && (scope.hit_fields || []).length) {
      const preferred = ["rank", "title", "chunk_text"];
      const names = scope.hit_fields.map((field) => field.name);
      body.hit_fields = preferred.filter((name) => names.includes(name));
      if (!body.hit_fields.length) body.hit_fields = [names[0]];
    }
    return body;
  }

  function codeSample() {
    const scope = currentScope();
    const url = endpointUrl(scope, state.operation);
    const body = sampleBody();
    const json = JSON.stringify(body, null, 2);
    if (state.language === "python") {
      return `import requests

url = "${url}"
payload = ${json}

response = requests.post(url, json=payload, timeout=120)
response.raise_for_status()
print(response.json())`;
    }
    if (state.language === "javascript") {
      return `const url = "${url}";
const body = ${json};

const response = await fetch(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const data = await response.json();
if (!response.ok) throw new Error(JSON.stringify(data));
console.log(data);`;
    }
    const escaped = json.replace(/'/g, "'\\''");
    return `curl --request POST \\
  --url "${url}" \\
  --header "Content-Type: application/json" \\
  --data '${escaped}'`;
  }

  function renderCode() {
    try {
      el("api-code-sample").textContent = codeSample();
      el("api-code-hint").textContent =
        "示例包含可选检索参数和筛选值，复制后可按实际业务删减。";
    } catch (err) {
      el("api-code-sample").textContent = err.message;
      el("api-code-hint").textContent = "修正 Base URL 后重新生成示例。";
    }
    setActiveTab(el("api-code-tabs"), "data-language", state.language);
  }

  function collectFormBody() {
    const body = { question: el("api-question").value.trim() };
    const mode = el("api-debug-mode").value;
    const topK = el("api-debug-top-k").value.trim();
    if (mode) body.mode = mode;
    if (topK) body.top_k = Number(topK);
    if (state.operation === "query") {
      const output = el("api-debug-output").value;
      if (output) body.output = output;
    }
    el("api-filter-fields")
      .querySelectorAll("[data-filter]")
      .forEach((input) => {
        const value = String(input.value || "").trim();
        if (!value) return;
        body[input.getAttribute("data-filter")] =
          input.getAttribute("data-type") === "int" ? Number(value) : value;
      });
    const hitFields = Array.from(
      el("api-hit-fields").querySelectorAll("[data-hit-field]:checked")
    ).map((input) => input.getAttribute("data-hit-field"));
    if (hitFields.length) body.hit_fields = hitFields;
    return body;
  }

  function refreshPreview() {
    try {
      const scope = currentScope();
      const url = endpointUrl(scope, state.operation);
      el("api-request-preview").textContent = `POST ${url}
Content-Type: application/json

${JSON.stringify(collectFormBody(), null, 2)}`;
    } catch (err) {
      el("api-request-preview").textContent = err.message;
    }
  }

  function renderAll() {
    updateEndpointPresentation();
    renderRequestFields();
    renderHitFieldDocs();
    renderFilters();
    renderHitFieldControls();
    renderCode();
    refreshPreview();
  }

  function selectScope(name) {
    if (!scopes.some((scope) => scope.name === name)) return;
    state.scope = name;
    renderAll();
  }

  function selectOperation(operation) {
    if (!["query", "retrieve"].includes(operation)) return;
    state.operation = operation;
    renderAll();
  }

  function showError(message) {
    const box = el("api-error");
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

  function detailText(value) {
    if (value === null || value === undefined || value === "") return "";
    return typeof value === "string" ? value : JSON.stringify(value);
  }

  function statusClass(ok) {
    if (ok) return "badge ok";
    return "badge err";
  }

  function sourceText(hit) {
    const bits = [hit.title || hit.source_name || ""];
    if (hit.doc_type) bits.push(hit.doc_type);
    if (hit.stock_code) bits.push(hit.stock_code);
    if (hit.period) bits.push(hit.period);
    if (hit.year) bits.push(String(hit.year));
    return bits.filter(Boolean).join(" · ");
  }

  function renderHits(hits) {
    const wrap = el("api-response-hits-wrap");
    if (!Array.isArray(hits)) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    el("api-response-hits-title").textContent = hits.length ? `命中 ${hits.length} 条` : "没有命中";
    const tbody = el("api-response-hits");
    if (!hits.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty">没有检索到匹配片段</td></tr>';
      return;
    }
    tbody.innerHTML = hits
      .map((hit) => {
        const score =
          typeof hit.score === "number"
            ? `${hit.score_name || ""} ${hit.score.toFixed(4)}`.trim()
            : "-";
        return `<tr>
          <td class="num">${RAG.escape(hit.rank)}</td>
          <td class="mono small">${RAG.escape(score)}</td>
          <td class="wrap">${RAG.escape(sourceText(hit))}</td>
          <td class="wrap"><pre class="text">${RAG.escape(hit.chunk_text)}</pre></td>
        </tr>`;
      })
      .join("");
  }

  function renderResponse(status, ok, payload, elapsed, rawText) {
    el("api-response").classList.remove("hidden");
    const statusNode = el("api-response-status");
    statusNode.textContent = `HTTP ${status}`;
    statusNode.className = statusClass(ok);
    el("api-response-time").textContent = `${elapsed.toFixed(0)} ms`;

    const answer = payload && typeof payload.answer === "string" ? payload.answer : "";
    el("api-response-answer-wrap").classList.toggle("hidden", !answer);
    el("api-response-answer").textContent = answer;
    renderHits(payload && payload.hits);

    const pretty = payload
      ? JSON.stringify(payload, null, 2)
      : rawText || "（空响应）";
    state.responseText = pretty;
    el("api-response-raw").textContent = pretty;
  }

  async function sendRequest(event) {
    event.preventDefault();
    if (state.busy) return;
    const question = el("api-question").value.trim();
    if (!question) {
      showError("请先填写问题。");
      el("api-question").focus();
      return;
    }
    let url;
    try {
      url = endpointUrl(currentScope(), state.operation);
      if (Number(el("api-debug-top-k").value) < 1) throw new Error("返回条数必须大于 0");
    } catch (err) {
      showError(err.message);
      return;
    }

    showError("");
    state.busy = true;
    const button = el("api-send");
    button.disabled = true;
    button.textContent = "请求中…";
    const started = performance.now();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 120000);
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectFormBody()),
        signal: controller.signal,
      });
      const rawText = await response.text();
      let payload = null;
      try {
        payload = rawText ? JSON.parse(rawText) : {};
      } catch (_err) {
        payload = { detail: rawText };
      }
      const elapsed = performance.now() - started;
      renderResponse(response.status, response.ok, payload, elapsed, rawText);
      if (!response.ok) {
        const detail = detailText(payload && payload.detail) || response.statusText;
        showError(`HTTP ${response.status}${detail ? ` · ${detail}` : ""}`);
      }
    } catch (err) {
      const message =
        err && err.name === "AbortError"
          ? "请求超过 120 秒仍未完成，请稍后重试。"
          : `请求没有到达服务。请检查 Base URL、网络和跨域（CORS）配置。${
              err && err.message ? ` ${err.message}` : ""
            }`;
      showError(message);
    } finally {
      clearTimeout(timer);
      state.busy = false;
      button.disabled = false;
      button.textContent = "发送请求";
    }
  }

  function resetForm() {
    el("api-question").value = "";
    el("api-debug-mode").value = "";
    el("api-debug-top-k").value = "";
    el("api-debug-output").value = "";
    el("api-hit-fields")
      .querySelectorAll("[data-hit-field]")
      .forEach((input) => {
        input.checked = false;
      });
    el("api-filter-fields")
      .querySelectorAll("[data-filter]")
      .forEach((input) => {
        input.value = "";
      });
    showError("");
    el("api-response").classList.add("hidden");
    refreshFilterCount();
    refreshPreview();
    el("api-question").focus();
  }

  async function copyText(text, label) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      RAG.toast(`${label}已复制`, "info");
    } catch (_err) {
      RAG.toast("复制失败，请手动选择内容", "error");
    }
  }

  async function refreshHealth() {
    const badge = el("api-health");
    try {
      const health = await RAG.get("/health");
      const parts = [health.index_ready ? "知识库已就绪" : "知识库未就绪"];
      if (health.index_busy) parts.push("正在入库");
      else if (health.model_loaded) parts.push("模型已加载");
      else parts.push(health.keep_in_memory ? "模型待加载" : "模型按需加载");
      badge.textContent = parts.join(" · ");
      badge.className = `badge ${health.index_busy || !health.index_ready ? "warn" : "ok"}`;
    } catch (_err) {
      badge.textContent = "服务不可用";
      badge.className = "badge err";
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("api-base-url").value = window.location.origin;
    el("api-default-output").textContent = data.llm_enabled
      ? "默认返回 hits + answer"
      : "默认只返回 hits";

    el("api-scope-tabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-scope]");
      if (button) selectScope(button.dataset.scope);
    });
    el("api-operation-tabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-operation]");
      if (button) selectOperation(button.dataset.operation);
    });
    el("api-code-tabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-language]");
      if (!button) return;
      state.language = button.dataset.language;
      renderCode();
    });

    el("api-debug-scope").addEventListener("change", (event) => {
      selectScope(event.target.value);
    });
    el("api-debug-operation").addEventListener("change", (event) => {
      selectOperation(event.target.value);
    });
    el("api-debug-form").addEventListener("input", () => {
      refreshFilterCount();
      refreshPreview();
    });
    el("api-debug-form").addEventListener("change", () => {
      refreshFilterCount();
      refreshPreview();
    });
    el("api-base-url").addEventListener("input", () => {
      renderCode();
      refreshPreview();
    });
    el("api-debug-form").addEventListener("submit", sendRequest);
    el("api-reset").addEventListener("click", resetForm);
    el("api-copy-base").addEventListener("click", () => {
      copyText(el("api-base-url").value, "Base URL ");
    });
    el("api-copy-code").addEventListener("click", () => {
      copyText(el("api-code-sample").textContent, "代码");
    });
    el("api-copy-response").addEventListener("click", () => {
      copyText(state.responseText || "{}", "响应 JSON ");
    });

    renderAll();
    refreshHealth();
  });
})();
