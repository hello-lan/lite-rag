/* 库内检视：文档、chunk、向量的只读追踪工作台。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);
  const scopesEl = el("store-inspect-scopes");
  const scopes = scopesEl ? JSON.parse(scopesEl.textContent) : [];
  const scopeByName = new Map(scopes.map((scope) => [scope.name, scope]));
  const validViews = new Set(["docs", "chunks", "vectors"]);
  const defaultSizes = { docs: 20, chunks: 50, vectors: 50 };
  const pageLabels = { docs: "文档", chunks: "chunk", vectors: "向量" };
  const kindLabels = { doc: "文档", chunk: "chunk", vector: "向量" };

  const state = {
    scope: "",
    view: "docs",
    q: "",
    filters: {},
    doc: "",
    docTitle: "",
    chunk: "",
    collection: "",
    page: 1,
    pages: 1,
    total: 0,
    sizes: { ...defaultSizes },
    rows: { docs: [], chunks: [], vectors: [] },
    meta: {
      docs: { pages: 1, total: 0 },
      chunks: { pages: 1, total: 0 },
      vectors: { pages: 1, total: 0 },
    },
    stats: null,
    collections: [],
    vectorError: "",
    selected: null,
    inspectorTab: "text",
    loaded: { docs: "", chunks: "", vectors: "" },
    sequence: { docs: 0, chunks: 0, vectors: 0, summary: 0 },
  };

  let searchTimer = 0;

  function viewSignature(view) {
    const filters = Object.entries(state.filters).sort(([left], [right]) =>
      left.localeCompare(right)
    );
    const payload = {
      scope: state.scope,
      q: state.q,
      filters,
      page: state.page,
      size: state.sizes[view],
    };
    if (view === "chunks") {
      payload.source_doc_id = state.doc;
      payload.chunk_id = state.chunk;
    }
    if (view === "vectors") {
      payload.source_doc_id = state.doc;
      payload.chunk_id = state.chunk;
      payload.collection = state.collection;
    }
    return JSON.stringify(payload);
  }

  function invalidateViews() {
    state.loaded = { docs: "", chunks: "", vectors: "" };
  }

  function markViewLoading(view, loading) {
    const panel = el(`panel-${view}`);
    panel.classList.toggle("is-loading", loading);
    panel.setAttribute("aria-busy", String(loading));
  }

  function scopeDef() {
    return scopeByName.get(state.scope) || scopes[0] || { name: "", label: "", fields: [], types: [] };
  }

  function metaFields() {
    return (scopeDef().fields || []).filter((field) => field.role === "meta");
  }

  function fieldDef(name) {
    return (scopeDef().fields || []).find((field) => field.name === name) || null;
  }

  function fieldLabel(name) {
    const labels = {
      id: "chunk ID",
      chunk_idx: "chunk 序号",
      source_doc_id: "源文档 ID",
      source_name: "源文件",
      source_path: "源路径",
      doc_type: "文档类型",
      title: "标题",
      scope: "知识库",
      split_config: "切分配置",
      embed_model_name: "Embedding 模型",
    };
    return (fieldDef(name) && fieldDef(name).label) || labels[name] || name;
  }

  function docTypeLabel(value) {
    const found = (scopeDef().types || []).find((item) => item.value === value);
    return found ? found.label : value || "—";
  }

  function shortHash(value, length) {
    const text = String(value || "");
    return text.length > (length || 12) ? `${text.slice(0, length || 12)}…` : text;
  }

  function valueText(value) {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  function validScope(name) {
    return scopeByName.has(name) ? name : scopes[0] ? scopes[0].name : "";
  }

  function sanitizeFilters(scopeName, raw) {
    const def = scopeByName.get(scopeName);
    if (!def || !raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    const allowed = new Set(metaFieldsFor(def).map((field) => field.name));
    if ((def.types || []).length) allowed.add("doc_type");
    const clean = {};
    Object.entries(raw).forEach(([name, value]) => {
      if (!allowed.has(name) || value === null || typeof value === "object") return;
      const text = String(value).trim();
      if (text) clean[name] = text;
    });
    return clean;
  }

  function metaFieldsFor(def) {
    return ((def && def.fields) || []).filter((field) => field.role === "meta");
  }

  function readStoredScope() {
    try {
      return validScope(localStorage.getItem("liteRagStoreScope") || "");
    } catch (_err) {
      return scopes[0] ? scopes[0].name : "";
    }
  }

  function parseUrlState() {
    const params = new URLSearchParams(window.location.search);
    const remembered = readStoredScope();
    const scopeName = validScope(params.get("scope") || remembered);
    const view = validViews.has(params.get("view")) ? params.get("view") : "docs";
    let filters = {};
    try {
      filters = sanitizeFilters(scopeName, JSON.parse(params.get("filters") || "{}"));
    } catch (_err) {
      filters = {};
    }
    const size = Number(params.get("size"));
    const page = Math.max(1, Number(params.get("page")) || 1);
    return {
      scope: scopeName,
      view,
      q: params.get("q") || "",
      filters,
      page,
      size: [20, 50, 100].includes(size) ? size : defaultSizes[view],
      doc: params.get("doc") || "",
      chunk: params.get("chunk") || "",
      collection: params.get("collection") || "",
    };
  }

  function applyParsedState(parsed) {
    state.scope = parsed.scope;
    state.view = parsed.view;
    state.q = parsed.q;
    state.filters = parsed.filters;
    state.doc = parsed.doc;
    state.docTitle = "";
    state.chunk = parsed.chunk;
    state.collection =
      parsed.collection || (scopeDef().collection || "");
    state.page = parsed.page;
    state.sizes = { ...defaultSizes };
    state.sizes[state.view] = parsed.size;
    state.selected = null;
    state.inspectorTab = "text";
    invalidateViews();
  }

  function syncUrl(mode) {
    const params = new URLSearchParams();
    params.set("scope", state.scope);
    params.set("view", state.view);
    if (state.q) params.set("q", state.q);
    if (Object.keys(state.filters).length) {
      params.set("filters", JSON.stringify(state.filters));
    }
    if (state.page > 1) params.set("page", String(state.page));
    if (state.sizes[state.view] !== defaultSizes[state.view]) {
      params.set("size", String(state.sizes[state.view]));
    }
    if (state.doc) params.set("doc", state.doc);
    if (state.chunk) params.set("chunk", state.chunk);
    if (state.view === "vectors" && state.collection) params.set("collection", state.collection);
    const next = `${window.location.pathname}?${params.toString()}`;
    const method = mode === "push" ? "pushState" : "replaceState";
    try {
      window.history[method]({ storeInspect: true }, "", next);
    } catch (_err) {
      // 本地文件预览等环境不允许改写历史时，页面仍可正常使用。
    }
    try {
      localStorage.setItem("liteRagStoreScope", state.scope);
    } catch (_err) {
      // localStorage 可选，不影响查询。
    }
  }

  function setStatus(kind, text, title) {
    const box = el("inspect-status");
    box.className = `inspect-status ${kind || ""}`;
    box.querySelector("span:last-child").textContent = text;
    box.title = title || "";
  }

  function setMetric(id, value, title) {
    const node = el(id);
    node.textContent = value;
    node.title = title || "";
  }

  function renderScopeShell() {
    const def = scopeDef();
    el("scope-title").textContent = def.label || def.name || "未配置知识库";
    el("inspect-scope").value = state.scope;
    el("inspect-q").value = state.q;
    el("inspect-q").placeholder =
      state.view === "docs"
        ? "搜索文档标题、文件名、路径…"
        : state.view === "chunks"
          ? "搜索 chunk 原文、标题、文件名…"
          : "搜索向量关联文本…";
    el("inspect-filter-panel").open = Object.keys(state.filters).length > 0;
    renderFilters();
    renderActiveFilters();
    renderContext();
    updateViewUi();
  }

  function renderFilters() {
    const box = el("inspect-filters");
    const fields = metaFields();
    const pieces = [];
    if ((scopeDef().types || []).length) {
      const options = [`<option value="">全部类型</option>`].concat(
        scopeDef().types.map(
          (item) =>
            `<option value="${RAG.escape(item.value)}"${
              state.filters.doc_type === item.value ? " selected" : ""
            }>${RAG.escape(item.label)}</option>`
        )
      );
      pieces.push(`<label class="field" for="filter-doc-type"><span>文档类型</span>
        <select id="filter-doc-type" data-filter="doc_type">${options.join("")}</select>
      </label>`);
    }
    fields.forEach((field) => {
      const value = state.filters[field.name] || "";
      const label = `<span>${RAG.escape(field.label || field.name)}</span>`;
      if (field.type === "enum" && field.values && Object.keys(field.values).length) {
        const options = [`<option value="">全部</option>`].concat(
          Object.entries(field.values).map(
            ([key, text]) =>
              `<option value="${RAG.escape(key)}"${
                value === key ? " selected" : ""
              }>${RAG.escape(text)}</option>`
          )
        );
        pieces.push(`<label class="field" for="filter-${RAG.escape(field.name)}">${label}
          <select id="filter-${RAG.escape(field.name)}" data-filter="${RAG.escape(field.name)}">
            ${options.join("")}
          </select>
        </label>`);
      } else {
        const type = field.type === "int" ? "number" : "text";
        const min = field.min === null || field.min === undefined ? "" : ` min="${field.min}"`;
        const max = field.max === null || field.max === undefined ? "" : ` max="${field.max}"`;
        pieces.push(`<label class="field" for="filter-${RAG.escape(field.name)}">${label}
          <input id="filter-${RAG.escape(field.name)}" data-filter="${RAG.escape(
            field.name
          )}" type="${type}"${min}${max} value="${RAG.escape(value)}"
            placeholder="输入${RAG.escape(field.label || field.name)}">
        </label>`);
      }
    });
    box.innerHTML = pieces.length
      ? pieces.join("")
      : '<div class="empty">当前知识库没有可筛选的元数据字段。</div>';

    box.querySelectorAll("[data-filter]").forEach((control) => {
      const eventName = control.tagName === "SELECT" ? "change" : "input";
      control.addEventListener(eventName, () => {
        const name = control.getAttribute("data-filter");
        const value = control.value.trim();
        if (value) state.filters[name] = value;
        else delete state.filters[name];
        renderActiveFilters();
        scheduleFilterSearch(eventName === "change");
      });
    });
    updateFilterCount();
  }

  function renderActiveFilters() {
    const box = el("active-filters");
    const entries = Object.entries(state.filters);
    if (!entries.length) {
      box.innerHTML = "";
      updateFilterCount();
      return;
    }
    box.innerHTML = entries
      .map(([name, value]) => {
        const label =
          name === "doc_type"
            ? "文档类型"
            : fieldDef(name)
              ? fieldDef(name).label
              : name;
        const shown =
          name === "doc_type"
            ? docTypeLabel(value)
            : fieldDef(name) && fieldDef(name).type === "enum"
              ? (fieldDef(name).values || {})[value] || value
              : value;
        return `<span class="chip">${RAG.escape(label)}：${RAG.escape(shown)}
          <button type="button" class="chip-remove" data-remove-filter="${RAG.escape(
            name
          )}" aria-label="移除${RAG.escape(label)}筛选">×</button>
        </span>`;
      })
      .join("");
    box.querySelectorAll("[data-remove-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        const name = button.getAttribute("data-remove-filter");
        delete state.filters[name];
        const control = document.querySelector(`[data-filter="${CSS.escape(name)}"]`);
        if (control) control.value = "";
        renderActiveFilters();
        state.page = 1;
        invalidateViews();
        syncUrl("push");
        loadActiveView();
      });
    });
    updateFilterCount();
  }

  function updateFilterCount() {
    el("filter-count").textContent = String(Object.keys(state.filters).length);
  }

  function scheduleFilterSearch(immediate) {
    clearTimeout(searchTimer);
    searchTimer = window.setTimeout(
      () => {
        state.page = 1;
        invalidateViews();
        syncUrl(immediate ? "push" : "replace");
        loadActiveView();
      },
      immediate ? 0 : 300
    );
  }

  function updateViewUi() {
    document.querySelectorAll(".inspect-tabs [data-view]").forEach((button) => {
      const active = button.getAttribute("data-view") === state.view;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    });
    ["docs", "chunks", "vectors"].forEach((view) => {
      el(`panel-${view}`).classList.toggle("hidden", view !== state.view);
    });
    el("doc-size").value = String(state.sizes.docs);
    el("chunk-size").value = String(state.sizes.chunks);
    el("chroma-size").value = String(state.sizes.vectors);
    el("inspect-q").placeholder =
      state.view === "docs"
        ? "搜索文档标题、文件名、路径…"
        : state.view === "chunks"
          ? "搜索 chunk 原文、标题、文件名…"
          : "搜索向量关联文本…";
  }

  function setView(view, options) {
    if (!validViews.has(view)) return;
    const tabs = document.querySelector(".inspect-tabs");
    const anchorTop = tabs ? tabs.getBoundingClientRect().top : null;
    state.view = view;
    if (options && options.preservePage === true) {
      // URL 恢复时保留页码。
    } else {
      state.page = 1;
    }
    state.pages = state.meta[view].pages;
    state.total = state.meta[view].total;
    updateViewUi();
    syncUrl(options && options.replace ? "replace" : "push");
    if (anchorTop !== null && tabs) {
      const nextTop = tabs.getBoundingClientRect().top;
      if (Math.abs(nextTop - anchorTop) > 1) window.scrollBy(0, nextTop - anchorTop);
    }
    if (state.loaded[state.view] !== viewSignature(state.view)) {
      loadActiveView({ restoreSelection: Boolean(options && options.restoreSelection) });
    }
  }

  function loadActiveView(options) {
    if (state.view === "docs") return loadDocs(options);
    if (state.view === "chunks") return loadChunks(options);
    return loadVectors(options);
  }

  async function refreshSummary() {
    const seq = ++state.sequence.summary;
    const [dbResult, chromaResult] = await Promise.allSettled([
      RAG.get("/api/sqlite/stats"),
      RAG.get("/api/chroma/collections"),
    ]);
    if (seq !== state.sequence.summary) return;

    if (dbResult.status === "fulfilled") {
      state.stats = dbResult.value;
      const info = (state.stats.scopes || {})[state.scope] || {};
      setMetric("metric-docs", RAG.fmtNum(info.docs || 0));
      setMetric("metric-chunks", RAG.fmtNum(info.chunks || 0));
      const model = (info.models || [])[0] || "未记录";
      setMetric("metric-model", model.split(/[\\/]/).pop(), model);
      const status = state.stats.ready
        ? info.exists
          ? "数据可读 · 只读"
          : "表未建立 · 等待入库"
        : "数据库未建立";
      setStatus(info.exists ? "ok" : "warn", status, state.stats.path || "");
      el("inspect-global-error").classList.add("hidden");
    } else {
      state.stats = null;
      setMetric("metric-docs", "—");
      setMetric("metric-chunks", "—");
      setMetric("metric-model", "—");
      setStatus("error", "数据库读取失败");
      el("inspect-global-error").textContent =
        dbResult.reason && dbResult.reason.message
          ? dbResult.reason.message
          : "无法读取 SQLite 数据。";
      el("inspect-global-error").classList.remove("hidden");
    }

    if (chromaResult.status === "fulfilled") {
      state.vectorError = "";
      state.collections = chromaResult.value.collections || [];
      el("chroma-path").textContent = chromaResult.value.path || "";
      const collectionName = state.collection || scopeDef().collection;
      const collection = state.collections.find((item) => item.name === collectionName);
      if (collection && collection.count !== null) {
        setMetric("metric-vectors", RAG.fmtNum(collection.count));
        el("metric-vector-note").textContent = collection.configured
          ? "当前 collection 可读"
          : "其他 collection";
      } else {
        setMetric("metric-vectors", collection ? "未知" : "未建");
        el("metric-vector-note").textContent = collection
          ? "collection 计数不可读"
          : "当前知识库没有 collection";
      }
    } else {
      state.vectorError =
        chromaResult.reason && chromaResult.reason.message
          ? chromaResult.reason.message
          : "无法读取 Chroma collection。";
      state.collections = [];
      setMetric("metric-vectors", "不可读");
      el("metric-vector-note").textContent = "向量视图暂不可用";
    }
    renderCollectionOptions();
  }

  function renderCollectionOptions() {
    const select = el("collection-select");
    const configuredName = scopeDef().collection || "";
    if (!state.collections.length) {
      select.innerHTML = configuredName
        ? `<option value="${RAG.escape(configuredName)}">${RAG.escape(configuredName)}</option>`
        : '<option value="">没有 collection</option>';
      if (configuredName) state.collection = configuredName;
      select.disabled = !configuredName;
      return;
    }
    const names = new Set(state.collections.map((item) => item.name));
    if (!state.collection || (!names.has(state.collection) && configuredName)) {
      state.collection = names.has(configuredName)
        ? configuredName
        : state.collections[0].name;
    }
    const forScope = state.collections.filter((item) => item.name === configuredName);
    const others = state.collections.filter((item) => item.name !== configuredName);
    const option = (item) =>
      `<option value="${RAG.escape(item.name)}">${RAG.escape(item.name)} · ${
        item.count === null ? "计数未知" : RAG.fmtNum(item.count)
      }</option>`;
    select.innerHTML = [
      forScope.length ? `<optgroup label="当前知识库">${forScope.map(option).join("")}</optgroup>` : "",
      others.length ? `<optgroup label="其他 collection">${others.map(option).join("")}</optgroup>` : "",
    ].join("");
    select.value = state.collection;
    select.disabled = false;
  }

  function setTableMessage(tbody, columns, message, kind) {
    tbody.innerHTML = `<tr><td colspan="${columns}" class="empty ${
      kind === "error" ? "inspect-error-text" : ""
    }">${RAG.escape(message)}</td></tr>`;
  }

  async function loadDocs(options) {
    const seq = ++state.sequence.docs;
    const signature = viewSignature("docs");
    const tbody = el("doc-rows");
    const hasRows = Boolean(tbody.querySelector("[data-doc-index]"));
    markViewLoading("docs", true);
    if (!hasRows) {
      setTableMessage(tbody, 6, "正在读取文档…");
      el("doc-hint").textContent = "正在读取文档…";
    }
    const payload = splitFilters(state.filters);
    try {
      const data = await RAG.get("/api/sqlite/docs", {
        scope: state.scope,
        q: state.q,
        page: state.page,
        size: state.sizes.docs,
        doc_type: payload.doc_type,
        metadata: payload.metadata,
      });
      if (seq !== state.sequence.docs) return;
      state.pages = data.pages || 1;
      state.total = data.total || 0;
      state.meta.docs = { pages: state.pages, total: state.total };
      if (state.page > state.pages) {
        state.page = state.pages;
        syncUrl("replace");
        return loadDocs(options);
      }
      state.rows.docs = data.docs || [];
      renderDocuments(state.rows.docs);
      state.loaded.docs = signature;
      el("doc-hint").textContent = state.total
        ? `共 ${RAG.fmtNum(state.total)} 份文档 · 第 ${state.page} / ${state.pages} 页`
        : state.stats && state.stats.ready
          ? "当前条件下没有文档，可清除筛选后再试。"
          : "数据库中还没有可浏览的文档，请先完成向量化入库。";
      el("doc-page-info").textContent = `${state.page} / ${state.pages}`;
      el("doc-prev").disabled = state.page <= 1;
      el("doc-next").disabled = state.page >= state.pages;
      if (options && options.restoreSelection && state.doc) {
        const selected = state.rows.docs.find((item) => item.source_doc_id === state.doc);
        if (selected) openInspector("doc", selected);
      }
    } catch (err) {
      if (seq !== state.sequence.docs) return;
      if (!tbody.querySelector("[data-doc-index]")) {
        setTableMessage(tbody, 6, err.message, "error");
      }
      el("doc-hint").textContent = "文档读取失败";
      el("doc-page-info").textContent = "—";
    } finally {
      if (seq === state.sequence.docs) markViewLoading("docs", false);
    }
  }

  function renderDocuments(docs) {
    const tbody = el("doc-rows");
    if (!docs.length) {
      setTableMessage(tbody, 6, "没有匹配的文档。");
      return;
    }
    tbody.innerHTML = docs
      .map((doc, index) => {
        const selected = doc.source_doc_id === state.doc;
        const company = doc.stock_name || doc.stock_code || "—";
        return `<tr class="clickable${selected ? " is-selected" : ""}" data-doc-index="${index}">
          <td class="inspect-primary-cell">
            <strong>${RAG.escape(doc.title || doc.source_name || doc.source_doc_id)}</strong>
            <span class="mono">${RAG.escape(doc.source_name || doc.source_doc_id)}</span>
          </td>
          <td>${RAG.escape(company)}</td>
          <td><span class="badge">${RAG.escape(docTypeLabel(doc.doc_type))}</span></td>
          <td class="num">${RAG.fmtNum(doc.chunks)}</td>
          <td class="mono small">${RAG.escape(doc.first_chunk)}–${RAG.escape(doc.last_chunk)}</td>
          <td class="inspect-row-action"><button type="button" data-open-doc="${index}">查看 chunk</button></td>
        </tr>`;
      })
      .join("");
    tbody.querySelectorAll("[data-doc-index]").forEach((row) => {
      row.addEventListener("click", () => {
        const doc = docs[Number(row.getAttribute("data-doc-index"))];
        trackDocument(doc);
        openInspector("doc", doc);
      });
    });
    tbody.querySelectorAll("[data-open-doc]").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        openDocumentChunks(docs[Number(button.getAttribute("data-open-doc"))]);
      });
    });
  }

  function splitFilters(filters) {
    const metadata = {};
    Object.entries(filters || {}).forEach(([name, value]) => {
      if (name !== "doc_type") metadata[name] = value;
    });
    return {
      doc_type: filters && filters.doc_type ? filters.doc_type : "",
      metadata: Object.keys(metadata).length ? JSON.stringify(metadata) : "",
    };
  }

  async function loadChunks(options) {
    const seq = ++state.sequence.chunks;
    const signature = viewSignature("chunks");
    const tbody = el("sqlite-rows");
    const hasRows = Boolean(tbody.querySelector("[data-chunk-index]"));
    markViewLoading("chunks", true);
    if (!hasRows) {
      setTableMessage(tbody, 5, "正在读取 chunk…");
      el("sqlite-hint").textContent = "正在读取 chunk…";
    }
    const payload = splitFilters(state.filters);
    try {
      const data = await RAG.get("/api/sqlite/rows", {
        scope: state.scope,
        page: state.page,
        size: state.sizes.chunks,
        q: state.q,
        doc_type: payload.doc_type,
        source_doc_id: state.doc,
        chunk_id: state.chunk || "",
        metadata: payload.metadata,
        order: state.doc || state.chunk ? "chunk_idx" : "id",
        direction: "asc",
      });
      if (seq !== state.sequence.chunks) return;
      state.pages = data.pages || 1;
      state.total = data.total || 0;
      state.meta.chunks = { pages: state.pages, total: state.total };
      if (state.page > state.pages) {
        state.page = state.pages;
        syncUrl("replace");
        return loadChunks(options);
      }
      state.rows.chunks = data.rows || [];
      if (state.rows.chunks.length && state.doc) {
        state.docTitle = state.rows.chunks[0].title || state.rows.chunks[0].source_name || state.doc;
        renderContext();
      }
      renderChunks(state.rows.chunks);
      state.loaded.chunks = signature;
      const info = (state.stats && (state.stats.scopes || {})[state.scope]) || {};
      el("sqlite-hint").textContent = state.total
        ? `共 ${RAG.fmtNum(state.total)} 条 · 第 ${state.page} / ${state.pages} 页 · 全库 ${RAG.fmtNum(
            info.chunks || 0
          )} 条`
        : "当前条件下没有 chunk，可清除筛选或取消文档追踪后再试。";
      el("chunk-page-info").textContent = `${state.page} / ${state.pages}`;
      el("chunk-prev").disabled = state.page <= 1;
      el("chunk-next").disabled = state.page >= state.pages;
      if (options && options.restoreSelection && state.chunk) {
        const selected = state.rows.chunks.find((item) => String(item.id) === String(state.chunk));
        if (selected) openInspector("chunk", selected);
      }
    } catch (err) {
      if (seq !== state.sequence.chunks) return;
      if (!tbody.querySelector("[data-chunk-index]")) {
        setTableMessage(tbody, 5, err.message, "error");
      }
      el("sqlite-hint").textContent = "chunk 读取失败";
      el("chunk-page-info").textContent = "—";
    } finally {
      if (seq === state.sequence.chunks) markViewLoading("chunks", false);
    }
  }

  function renderChunks(rows) {
    const tbody = el("sqlite-rows");
    if (!rows.length) {
      setTableMessage(tbody, 5, "没有匹配的 chunk。");
      return;
    }
    tbody.innerHTML = rows
      .map((row, index) => {
        const selected = String(row.id) === String(state.chunk);
        const meta = chunkMetaSummary(row);
        return `<tr class="clickable${selected ? " is-selected" : ""}" data-chunk-index="${index}">
          <td class="mono">#${RAG.escape(row.id)}<small>idx ${RAG.escape(row.chunk_idx)}</small></td>
          <td class="inspect-primary-cell">
            <strong>${RAG.escape(row.title || row.source_name || "未命名文档")}</strong>
            <span class="mono">${RAG.escape(row.source_name || shortHash(row.source_doc_id, 16))}</span>
          </td>
          <td><div class="inspect-meta-inline">${meta}</div></td>
          <td class="inspect-preview-cell">${RAG.escape(shorten(row.chunk_text, 180))}</td>
          <td class="inspect-row-action"><button type="button" data-open-chunk="${index}">查看</button></td>
        </tr>`;
      })
      .join("");
    tbody.querySelectorAll("[data-chunk-index]").forEach((row) => {
      row.addEventListener("click", () => {
        const chunk = rows[Number(row.getAttribute("data-chunk-index"))];
        trackChunk(chunk);
        openInspector("chunk", chunk);
      });
    });
    tbody.querySelectorAll("[data-open-chunk]").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        const chunk = rows[Number(button.getAttribute("data-open-chunk"))];
        trackChunk(chunk);
        openInspector("chunk", chunk);
      });
    });
  }

  function shorten(value, limit) {
    const text = String(value || "");
    return text.length > limit ? `${text.slice(0, limit)}…` : text;
  }

  function chunkMetaSummary(row) {
    const names = metaFields().map((field) => field.name);
    const bits = names
      .filter((name) => row[name] !== null && row[name] !== undefined && row[name] !== "")
      .slice(0, 3)
      .map((name) => {
        const field = fieldDef(name) || {};
        const value =
          field.type === "enum" ? (field.values || {})[row[name]] || row[name] : row[name];
        return `<span>${RAG.escape(field.label || name)} <b>${RAG.escape(value)}</b></span>`;
      });
    return bits.join("") || '<span class="muted">无额外元数据</span>';
  }

  async function loadVectors(options) {
    const seq = ++state.sequence.vectors;
    const signature = viewSignature("vectors");
    const tbody = el("chroma-rows");
    if (!state.collection) {
      setTableMessage(tbody, 4, "当前知识库没有可读取的 collection。", "error");
      el("chroma-hint").textContent = "向量不可用";
      return;
    }
    const hasRows = Boolean(tbody.querySelector("[data-vector-index]"));
    markViewLoading("vectors", true);
    if (!hasRows) {
      setTableMessage(tbody, 4, "正在读取向量…");
      el("chroma-hint").textContent = "正在读取向量…";
    }
    const metadata = { ...state.filters };
    delete metadata.doc_type;
    if (state.doc) metadata.source_doc_id = state.doc;
    try {
      const data = await RAG.get(
        `/api/chroma/collections/${encodeURIComponent(state.collection)}/items`,
        {
          limit: state.sizes.vectors,
          offset: (state.page - 1) * state.sizes.vectors,
          q: state.q,
          id: state.chunk,
          metadata: Object.keys(metadata).length ? JSON.stringify(metadata) : "",
        }
      );
      if (seq !== state.sequence.vectors) return;
      const matched = Number(data.matched_count ?? data.count ?? 0);
      state.total = matched;
      state.pages = Math.max(1, Math.ceil(matched / state.sizes.vectors));
      state.meta.vectors = { pages: state.pages, total: state.total };
      state.rows.vectors = data.items || [];
      state.vectorError = "";
      if (state.page > state.pages) {
        state.page = state.pages;
        syncUrl("replace");
        return loadVectors(options);
      }
      renderVectors(state.rows.vectors);
      state.loaded.vectors = signature;
      const from = state.rows.vectors.length ? (state.page - 1) * state.sizes.vectors + 1 : 0;
      const to = from ? from + state.rows.vectors.length - 1 : 0;
      el("chroma-hint").textContent = matched
        ? `${from}–${to} / ${RAG.fmtNum(matched)} 条匹配 · collection 共 ${RAG.fmtNum(
            data.count || 0
          )} 条`
        : "当前条件下没有向量；可清除筛选或追踪后重试。";
      el("chroma-page-info").textContent = `${state.page} / ${state.pages}`;
      el("chroma-prev").disabled = state.page <= 1;
      el("chroma-next").disabled = state.page >= state.pages;
      if (options && options.restoreSelection && state.chunk) {
        const selected = state.rows.vectors.find((item) => String(item.id) === String(state.chunk));
        if (selected) openInspector("vector", selected);
      }
    } catch (err) {
      if (seq !== state.sequence.vectors) return;
      state.vectorError = err.message;
      if (!tbody.querySelector("[data-vector-index]")) {
        setTableMessage(tbody, 4, err.message, "error");
      }
      el("chroma-hint").textContent = "向量读取失败，文档和 chunk 仍可继续浏览。";
      el("chroma-page-info").textContent = "—";
    } finally {
      if (seq === state.sequence.vectors) markViewLoading("vectors", false);
    }
  }

  function renderVectors(items) {
    const tbody = el("chroma-rows");
    if (!items.length) {
      setTableMessage(tbody, 4, "没有匹配的向量。");
      return;
    }
    tbody.innerHTML = items
      .map((item, index) => {
        const selected = String(item.id) === String(state.chunk);
        return `<tr class="clickable${selected ? " is-selected" : ""}" data-vector-index="${index}">
          <td class="mono">#${RAG.escape(item.id)}</td>
          <td>
            <div class="inspect-vector-meta">${vectorMetaSummary(item.metadata)}</div>
            <span class="mono small">${RAG.escape(
              shortHash((item.metadata || {}).source_doc_id, 18)
            )}</span>
          </td>
          <td class="inspect-preview-cell">${RAG.escape(shorten(item.document, 200))}</td>
          <td class="inspect-row-action"><button type="button" data-open-vector="${index}">查看</button></td>
        </tr>`;
      })
      .join("");
    tbody.querySelectorAll("[data-vector-index]").forEach((row) => {
      row.addEventListener("click", () => {
        const item = items[Number(row.getAttribute("data-vector-index"))];
        trackVector(item);
        openInspector("vector", item);
      });
    });
    tbody.querySelectorAll("[data-open-vector]").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        const item = items[Number(button.getAttribute("data-open-vector"))];
        trackVector(item);
        openInspector("vector", item);
      });
    });
  }

  function vectorMetaSummary(metadata) {
    const meta = metadata || {};
    const preferred = ["doc_type", "stock_name", "stock_code", "period", "year", "section", "figure", "occasion"];
    const bits = preferred
      .filter((name) => meta[name] !== null && meta[name] !== undefined && meta[name] !== "")
      .slice(0, 5)
      .map((name) => {
        const value =
          name === "doc_type"
            ? docTypeLabel(meta[name])
            : (fieldDef(name) && fieldDef(name).values || {})[meta[name]] || meta[name];
        return `<span>${RAG.escape(fieldLabel(name))} <b>${RAG.escape(value)}</b></span>`;
      });
    return bits.join("") || '<span class="muted">无额外元数据</span>';
  }

  function trackDocument(doc) {
    state.doc = doc.source_doc_id || "";
    state.docTitle = doc.title || doc.source_name || state.doc;
    state.chunk = "";
    renderContext();
    syncUrl("replace");
  }

  function trackChunk(chunk) {
    state.doc = chunk.source_doc_id || state.doc;
    state.docTitle = chunk.title || chunk.source_name || state.docTitle || state.doc;
    state.chunk = String(chunk.id || "");
    renderContext();
    syncUrl("replace");
  }

  function trackVector(item) {
    const metadata = item.metadata || {};
    state.doc = metadata.source_doc_id || state.doc;
    state.docTitle = state.docTitle || `文档 ${shortHash(state.doc, 10)}`;
    state.chunk = String(item.id || "");
    renderContext();
    syncUrl("replace");
  }

  function renderContext() {
    const box = el("inspect-context");
    if (!state.doc && !state.chunk) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const parts = [`<span class="inspect-context-label">追踪上下文</span>`];
    parts.push(`<span class="inspect-context-scope">${RAG.escape(scopeDef().label || state.scope)}</span>`);
    if (state.doc) {
      parts.push(`<span class="inspect-context-sep">›</span>`);
      parts.push(`<span class="inspect-context-item">${RAG.escape(
        state.docTitle || shortHash(state.doc, 18)
      )}<button type="button" data-clear-context="doc" aria-label="清除文档追踪">×</button></span>`);
    }
    if (state.chunk) {
      parts.push(`<span class="inspect-context-sep">›</span>`);
      parts.push(`<span class="inspect-context-item mono">chunk #${RAG.escape(
        state.chunk
      )}<button type="button" data-clear-context="chunk" aria-label="清除 chunk 追踪">×</button></span>`);
    }
    parts.push(
      '<span class="spacer"></span><button type="button" class="inspect-context-clear" data-clear-context="all">清除追踪</button>'
    );
    box.innerHTML = parts.join("");
    box.classList.remove("hidden");
    box.querySelectorAll("[data-clear-context]").forEach((button) => {
      button.addEventListener("click", () =>
        clearContext(button.getAttribute("data-clear-context"))
      );
    });
  }

  function clearContext(kind) {
    if (kind === "chunk") {
      state.chunk = "";
    } else if (kind === "doc" || kind === "all") {
      state.doc = "";
      state.docTitle = "";
      state.chunk = "";
    }
    state.page = 1;
    closeInspector();
    renderContext();
    syncUrl("push");
    if (state.view === "chunks" || state.view === "vectors") loadActiveView();
  }

  function openDocumentChunks(doc) {
    state.doc = doc.source_doc_id || "";
    state.docTitle = doc.title || doc.source_name || state.doc;
    state.chunk = "";
    renderContext();
    setView("chunks");
  }

  function openChunkVector(chunk) {
    state.doc = chunk.source_doc_id || state.doc;
    state.docTitle = chunk.title || chunk.source_name || state.docTitle || state.doc;
    state.chunk = String(chunk.id || "");
    state.collection = scopeDef().collection || state.collection;
    renderContext();
    setView("vectors");
  }

  function openVectorChunk(item) {
    state.doc = (item.metadata || {}).source_doc_id || state.doc;
    state.chunk = String(item.id || "");
    renderContext();
    setView("chunks");
  }

  function inspectorObject() {
    return state.selected && state.selected.item ? state.selected.item : null;
  }

  function inspectorFields(item, kind) {
    if (kind === "vector") {
      return [["id", item.id]].concat(Object.entries(item.metadata || {}));
    }
    return Object.entries(item || {});
  }

  function openInspector(kind, item) {
    state.selected = { kind, item };
    state.inspectorTab = kind === "doc" ? "meta" : "text";
    renderInspector();
    el("inspector-empty").classList.add("hidden");
    el("inspector-content").classList.remove("hidden");
    el("inspector").classList.add("open");
    el("inspector-backdrop").classList.remove("hidden");
    el("inspector-title").focus({ preventScroll: true });
  }

  function closeInspector() {
    state.selected = null;
    el("inspector-content").classList.add("hidden");
    el("inspector-empty").classList.remove("hidden");
    el("inspector").classList.remove("open");
    el("inspector-backdrop").classList.add("hidden");
  }

  function renderInspector() {
    if (!state.selected) return;
    const { kind, item } = state.selected;
    const title = kind === "doc"
      ? item.title || item.source_name || "文档详情"
      : `${kindLabels[kind]} #${item.id}`;
    const subtitle =
      kind === "doc"
        ? item.source_name || shortHash(item.source_doc_id, 24)
        : kind === "chunk"
          ? item.title || item.source_name || shortHash(item.source_doc_id, 24)
          : (item.metadata || {}).source_doc_id
            ? `来源文档 ${shortHash((item.metadata || {}).source_doc_id, 24)}`
            : "向量条目";
    el("inspector-kind").textContent = kind === "doc" ? "文档详情" : `${kindLabels[kind]}详情`;
    el("inspector-title").textContent = title;
    el("inspector-subtitle").textContent = subtitle;
    el("inspector-actions").innerHTML = inspectorActions(kind, item);
    el("inspector-tabs").classList.toggle("hidden", kind === "doc");
    el("inspector-tabs").querySelectorAll("[data-inspector-tab]").forEach((button) => {
      const active = button.getAttribute("data-inspector-tab") === state.inspectorTab;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    renderInspectorBody();
  }

  function inspectorActions(kind, item) {
    const actions = [
      `<button type="button" data-inspector-action="share">复制深链接</button>`,
      `<button type="button" data-inspector-action="copy-id">复制 ID</button>`,
    ];
    if (kind === "doc") {
      actions.push(
        `<button type="button" class="primary" data-inspector-action="doc-chunks">查看 chunk</button>`,
        `<button type="button" data-inspector-action="doc-vectors">查看向量</button>`
      );
    } else if (kind === "chunk") {
      actions.push(
        `<button type="button" class="primary" data-inspector-action="chunk-vector">查看向量</button>`,
        `<button type="button" data-inspector-action="copy-text">复制原文</button>`
      );
    } else {
      actions.push(
        `<button type="button" class="primary" data-inspector-action="vector-chunk">查看 chunk 原文</button>`,
        `<button type="button" data-inspector-action="copy-text">复制文本</button>`
      );
    }
    return actions.join("");
  }

  function renderInspectorBody() {
    if (!state.selected) return;
    const { kind, item } = state.selected;
    if (kind === "doc" || state.inspectorTab === "meta") {
      el("inspector-body").innerHTML = renderMetadata(kind, item);
      return;
    }
    if (state.inspectorTab === "text") {
      const text = kind === "vector" ? item.document : item.chunk_text;
      el("inspector-body").innerHTML = text
        ? `<pre class="inspect-detail-text">${RAG.escape(text)}</pre>`
        : '<div class="empty">这条记录没有可展示的原文。</div>';
      return;
    }
    el("inspector-body").innerHTML = renderTrace(kind, item);
  }

  function renderMetadata(kind, item) {
    const fields = inspectorFields(item, kind);
    return `<dl class="inspect-metadata">${fields
      .map(
        ([key, value]) =>
          `<dt>${RAG.escape(fieldLabel(key))}</dt><dd${
            String(key).includes("id") || String(key).includes("path") ? ' class="mono"' : ""
          }>${RAG.escape(valueText(value))}</dd>`
      )
      .join("")}</dl>`;
  }

  function renderTrace(kind, item) {
    if (kind === "chunk") {
      return `<div class="inspect-trace-list">
        <section><span>所属文档</span><strong>${RAG.escape(
          item.title || item.source_name || shortHash(item.source_doc_id, 24)
        )}</strong><code>${RAG.escape(item.source_doc_id || "—")}</code></section>
        <section><span>向量定位</span><strong>${RAG.escape(scopeDef().collection || "未配置")}</strong>
          <code>id = ${RAG.escape(item.id)}</code></section>
        <button type="button" class="primary" data-inspector-action="chunk-vector">继续查看对应向量</button>
      </div>`;
    }
    if (kind === "vector") {
      return `<div class="inspect-trace-list">
        <section><span>来源文档</span><code>${RAG.escape(
          (item.metadata || {}).source_doc_id || "—"
        )}</code></section>
        <section><span>chunk 定位</span><code>id = ${RAG.escape(item.id)}</code></section>
        <button type="button" class="primary" data-inspector-action="vector-chunk">回到 chunk 原文</button>
      </div>`;
    }
    return `<div class="inspect-trace-list">
      <section><span>文档包含</span><strong>${RAG.fmtNum(item.chunks || 0)} 个 chunk</strong></section>
      <section><span>collection</span><code>${RAG.escape(scopeDef().collection || "—")}</code></section>
    </div>`;
  }

  async function copyText(text, label) {
    const value = String(text || "");
    if (!value) {
      RAG.toast("没有可复制的内容", "error");
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(value);
      } else {
        const area = document.createElement("textarea");
        area.value = value;
        area.className = "sr-only";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      RAG.toast(`${label || "内容"}已复制`, "info");
    } catch (_err) {
      RAG.toast("复制失败，请手动选择文本", "error");
    }
  }

  function handleInspectorAction(action) {
    if (!state.selected) return;
    const { kind, item } = state.selected;
    if (action === "share") {
      syncUrl("replace");
      copyText(window.location.href, "深链接");
    } else if (action === "copy-id") {
      copyText(item.id || item.source_doc_id, "ID");
    } else if (action === "copy-text") {
      copyText(kind === "vector" ? item.document : item.chunk_text, "原文");
    } else if (action === "doc-chunks") {
      openDocumentChunks(item);
    } else if (action === "doc-vectors") {
      state.doc = item.source_doc_id || "";
      state.docTitle = item.title || item.source_name || state.doc;
      state.chunk = "";
      state.collection = scopeDef().collection || state.collection;
      renderContext();
      setView("vectors");
    } else if (action === "chunk-vector" && kind === "chunk") {
      openChunkVector(item);
    } else if (action === "vector-chunk" && kind === "vector") {
      openVectorChunk(item);
    }
  }

  function commitSearch(mode) {
    clearTimeout(searchTimer);
    state.q = el("inspect-q").value.trim();
    state.page = 1;
    invalidateViews();
    syncUrl(mode || "push");
    loadActiveView();
  }

  function clearSearch() {
    clearTimeout(searchTimer);
    state.q = "";
    state.filters = {};
    state.page = 1;
    invalidateViews();
    el("inspect-q").value = "";
    renderFilters();
    renderActiveFilters();
    syncUrl("push");
    loadActiveView();
  }

  function bindEvents() {
    document.querySelectorAll(".inspect-tabs [data-view]").forEach((button) => {
      button.addEventListener("click", () => setView(button.getAttribute("data-view")));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        const views = ["docs", "chunks", "vectors"];
        const current = views.indexOf(state.view);
        const next = event.key === "ArrowRight"
          ? (current + 1) % views.length
          : (current - 1 + views.length) % views.length;
        const target = document.querySelector(`.inspect-tabs [data-view="${views[next]}"]`);
        target.focus();
        target.click();
      });
    });

    el("inspect-scope").addEventListener("change", () => {
      state.scope = validScope(el("inspect-scope").value);
      state.q = "";
      state.filters = {};
      state.doc = "";
      state.docTitle = "";
      state.chunk = "";
      state.collection = scopeDef().collection || "";
      state.page = 1;
      state.sizes = { ...defaultSizes };
      invalidateViews();
      el("inspect-q").value = "";
      closeInspector();
      renderScopeShell();
      syncUrl("push");
      refreshSummary();
      loadActiveView();
    });

    el("inspect-search").addEventListener("click", () => commitSearch("push"));
    el("inspect-clear").addEventListener("click", clearSearch);
    el("inspect-q").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        commitSearch("push");
      }
    });
    el("inspect-q").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        const next = el("inspect-q").value.trim();
        if (next === state.q) return;
        state.q = next;
        state.page = 1;
        invalidateViews();
        syncUrl("replace");
        loadActiveView();
      }, 300);
    });

    el("inspect-refresh").addEventListener("click", async () => {
      await refreshSummary();
      loadActiveView({ restoreSelection: true });
    });
    el("chroma-refresh").addEventListener("click", async () => {
      await refreshSummary();
      if (state.view === "vectors") loadVectors({ restoreSelection: true });
    });

    el("doc-size").addEventListener("change", () => {
      state.sizes.docs = Number(el("doc-size").value);
      state.page = 1;
      syncUrl("push");
      loadDocs();
    });
    el("chunk-size").addEventListener("change", () => {
      state.sizes.chunks = Number(el("chunk-size").value);
      state.page = 1;
      syncUrl("push");
      loadChunks();
    });
    el("chroma-size").addEventListener("change", () => {
      state.sizes.vectors = Number(el("chroma-size").value);
      state.page = 1;
      syncUrl("push");
      loadVectors();
    });

    el("doc-prev").addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        syncUrl("push");
        loadDocs({ restoreSelection: true });
      }
    });
    el("doc-next").addEventListener("click", () => {
      if (state.page < state.pages) {
        state.page += 1;
        syncUrl("push");
        loadDocs({ restoreSelection: true });
      }
    });
    el("chunk-prev").addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        syncUrl("push");
        loadChunks({ restoreSelection: true });
      }
    });
    el("chunk-next").addEventListener("click", () => {
      if (state.page < state.pages) {
        state.page += 1;
        syncUrl("push");
        loadChunks({ restoreSelection: true });
      }
    });
    el("chroma-prev").addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        syncUrl("push");
        loadVectors({ restoreSelection: true });
      }
    });
    el("chroma-next").addEventListener("click", () => {
      if (state.page < state.pages) {
        state.page += 1;
        syncUrl("push");
        loadVectors({ restoreSelection: true });
      }
    });
    el("collection-select").addEventListener("change", () => {
      state.collection = el("collection-select").value;
      state.page = 1;
      syncUrl("push");
      if (state.view === "vectors") loadVectors();
    });

    el("inspector-close").addEventListener("click", closeInspector);
    el("inspector-backdrop").addEventListener("click", closeInspector);
    el("inspector-actions").addEventListener("click", (event) => {
      const button = event.target.closest("[data-inspector-action]");
      if (button) handleInspectorAction(button.getAttribute("data-inspector-action"));
    });
    el("inspector-body").addEventListener("click", (event) => {
      const button = event.target.closest("[data-inspector-action]");
      if (button) handleInspectorAction(button.getAttribute("data-inspector-action"));
    });
    el("inspector-tabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-inspector-tab]");
      if (!button) return;
      state.inspectorTab = button.getAttribute("data-inspector-tab");
      el("inspector-tabs").querySelectorAll("[data-inspector-tab]").forEach((item) => {
        item.classList.toggle("active", item === button);
        item.setAttribute("aria-selected", String(item === button));
      });
      renderInspectorBody();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.selected) closeInspector();
    });
    window.addEventListener("popstate", () => {
      applyParsedState(parseUrlState());
      renderScopeShell();
      refreshSummary().then(() =>
        loadActiveView({ restoreSelection: Boolean(state.doc || state.chunk) })
      );
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    if (!scopes.length) {
      setStatus("error", "没有知识库定义");
      el("inspect-global-error").textContent = "schema.yaml 中没有可浏览的知识库。";
      el("inspect-global-error").classList.remove("hidden");
      return;
    }
    applyParsedState(parseUrlState());
    bindEvents();
    renderScopeShell();
    await refreshSummary();
    await loadActiveView({ restoreSelection: Boolean(state.doc || state.chunk) });
  });
})();
