/* 库内检视页（store-inspect.html）：文档、sqlite chunk、Chroma 向量的只读浏览。 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const state = {
    tab: "docs",
    scope: "financial_report",
    page: 1,
    size: 50,
    total: 0,
    pages: 1,
    columns: [],
    rows: [],
    stats: null,
    collections: [],
    collection: null,
    chromaOffset: 0,
    chromaLimit: 20,
    chromaCount: 0,
    docScope: "financial_report",
    docsLoaded: false,
    sourceDocId: "",
    sourceDocTitle: "",
  };

  // scope 的展示名来自页面上的 <option>，避免这里再维护一份。
  function scopeLabel(name) {
    const option = document.querySelector(`#scope option[value="${name}"]`);
    return (option && option.textContent) || name;
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab").forEach((btn) => {
      const active = btn.getAttribute("data-tab") === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    el("panel-sqlite").classList.toggle("hidden", tab !== "sqlite");
    el("panel-docs").classList.toggle("hidden", tab !== "docs");
    el("panel-chroma").classList.toggle("hidden", tab !== "chroma");
    if (tab === "chroma" && !state.collections.length) loadCollections();
    if (tab === "docs" && !state.docsLoaded) loadDocs();
  }

  // ---------------- 详情弹层 ----------------
  function openDetail(title, fields, text) {
    el("detail-title").textContent = title;
    const kv = fields
      .map(
        ([key, value]) =>
          `<dt>${RAG.escape(key)}</dt><dd>${RAG.escape(
            value === null || value === undefined || value === "" ? "-" : value
          )}</dd>`
      )
      .join("");
    el("detail-body").innerHTML = `<dl class="kv">${kv}</dl>${
      text ? `<pre class="text">${RAG.escape(text)}</pre>` : ""
    }`;
    el("detail").classList.remove("hidden");
  }

  function closeDetail() {
    el("detail").classList.add("hidden");
  }

  // ---------------- 文档 ----------------
  async function loadDocs() {
    const tbody = el("doc-rows");
    tbody.innerHTML = '<tr><td colspan="6" class="empty">加载中…</td></tr>';
    try {
      const data = await RAG.get("/api/sqlite/docs", {
        scope: state.docScope,
        q: el("doc-q").value.trim(),
      });
      const docs = data.docs || [];
      state.docsLoaded = true;
      el("doc-hint").textContent =
        `${scopeLabel(state.docScope)}：${docs.length} 份文档` +
        (docs.length >= 500 ? "（最多显示 500 份，可用关键词缩小范围）" : "");
      if (!docs.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty">没有匹配的文档</td></tr>';
        return;
      }
      tbody.innerHTML = docs
        .map((doc, index) => {
          const company = doc.stock_name || doc.stock_code || "-";
          return `<tr class="clickable" data-index="${index}">
            <td class="wrap"><div>${RAG.escape(doc.title || doc.source_name)}</div>
              <div class="muted small mono">${RAG.escape(doc.source_name)}</div></td>
            <td>${RAG.escape(doc.doc_type)}</td>
            <td>${RAG.escape(company)}</td>
            <td class="num">${RAG.fmtNum(doc.chunks)}</td>
            <td class="small">${RAG.escape(doc.first_chunk)} - ${RAG.escape(doc.last_chunk)}</td>
            <td><button type="button" data-doc="${index}">查看 chunk</button></td>
          </tr>`;
        })
        .join("");
      const open = (index) => setDocFilter(docs[index]);
      tbody.querySelectorAll("tr[data-index]").forEach((row) => {
        row.addEventListener("click", () => open(Number(row.getAttribute("data-index"))));
      });
      tbody.querySelectorAll("button[data-doc]").forEach((btn) => {
        btn.addEventListener("click", (event) => {
          event.stopPropagation();
          open(Number(btn.getAttribute("data-doc")));
        });
      });
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty">${RAG.escape(err.message)}</td></tr>`;
    }
  }

  function setDocFilter(doc) {
    state.sourceDocId = doc.source_doc_id || "";
    state.sourceDocTitle = doc.title || doc.source_name || doc.source_doc_id;
    state.scope = state.docScope;
    el("scope").value = state.scope;
    el("q").value = "";
    el("doc_type").value = "";
    el("stock_code").value = "";
    state.page = 1;
    switchTab("sqlite");
    loadStats();
    renderActiveFilters();
    search(1);
  }

  function renderActiveFilters() {
    const box = el("active-filters");
    if (!state.sourceDocId) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = `<span class="chip">文档：${RAG.escape(state.sourceDocTitle)}
        <button type="button" class="chip-remove" aria-label="清除文档筛选">×</button>
      </span>`;
    box.querySelector("button").addEventListener("click", () => {
      state.sourceDocId = "";
      state.sourceDocTitle = "";
      renderActiveFilters();
      search(1);
    });
  }

  // ---------------- SQLite ----------------
  async function loadStats() {
    try {
      state.stats = await RAG.get("/api/sqlite/stats");
      fillDocTypes();
      const info = (state.stats.scopes || {})[state.scope] || {};
      const filter = state.sourceDocId ? ` · 已按文档筛选` : "";
      el("sqlite-hint").textContent = state.stats.ready
        ? `${state.stats.path} · 本 scope ${RAG.fmtNum(info.chunks || 0)} 个 chunk / ${RAG.fmtNum(
            info.docs || 0
          )} 份文档${filter}`
        : "还没有 meta.db，请先导入";
    } catch (err) {
      el("sqlite-hint").textContent = err.message;
    }
  }

  function fillDocTypes() {
    const select = el("doc_type");
    const current = select.value;
    select.innerHTML = '<option value="">全部</option>';
    const info = (state.stats && state.stats.scopes && state.stats.scopes[state.scope]) || {};
    Object.keys(info.doc_types || {}).forEach((type) => {
      const opt = document.createElement("option");
      opt.value = type;
      opt.textContent = `${type}（${RAG.fmtNum(info.doc_types[type])}）`;
      select.appendChild(opt);
    });
    if (current && Array.from(select.options).some((opt) => opt.value === current)) {
      select.value = current;
    }
  }

  const HIDDEN_COLUMNS = new Set(["chunk_text"]);

  function renderSqlite(data) {
    state.columns = data.columns || [];
    state.rows = data.rows || [];
    state.total = data.total || 0;
    state.pages = data.pages || 1;
    state.page = data.page || 1;

    const head = el("sqlite-head");
    const columns = state.columns.filter((name) => !HIDDEN_COLUMNS.has(name));
    head.innerHTML = `<tr>${columns
      .map((name) => `<th>${RAG.escape(name)}</th>`)
      .join("")}<th>文本</th></tr>`;

    const tbody = el("sqlite-rows");
    if (!state.rows.length) {
      tbody.innerHTML = `<tr><td colspan="${columns.length + 1}" class="empty">没有匹配的 chunk</td></tr>`;
      el("page-info").textContent = "0 / 0";
      return;
    }
    tbody.innerHTML = state.rows
      .map((row, index) => {
        const cells = columns
          .map((name) => {
            const value = row[name];
            const text = value === null || value === undefined ? "" : String(value);
            if (name === "source_name" || name === "title") {
              return `<td class="wrap">${RAG.escape(text)}</td>`;
            }
            if (name === "source_doc_id") {
              return `<td class="mono small">${RAG.escape(text.slice(0, 18))}…</td>`;
            }
            return `<td>${RAG.escape(text.length > 60 ? text.slice(0, 60) + "…" : text)}</td>`;
          })
          .join("");
        const preview = RAG.escape((row.chunk_text || "").slice(0, 120));
        return `<tr class="clickable" data-index="${index}">${cells}<td class="wrap">${preview}…</td></tr>`;
      })
      .join("");

    tbody.querySelectorAll("tr[data-index]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const row = state.rows[Number(tr.getAttribute("data-index"))];
        const fields = Object.entries(row);
        openDetail(`chunk #${row.id} · ${row.doc_type}`, fields, row.chunk_text);
      });
    });

    el("page-info").textContent = `${state.page} / ${state.pages}（共 ${RAG.fmtNum(state.total)} 条）`;
  }

  async function search(page) {
    const tbody = el("sqlite-rows");
    tbody.innerHTML = '<tr><td class="empty">查询中…</td></tr>';
    try {
      const data = await RAG.get("/api/sqlite/rows", {
        scope: state.scope,
        page: page || state.page,
        size: state.size,
        q: el("q").value.trim(),
        doc_type: el("doc_type").value,
        stock_code: el("stock_code").value.trim(),
        source_doc_id: state.sourceDocId,
      });
      renderSqlite(data);
    } catch (err) {
      tbody.innerHTML = `<tr><td class="empty">${RAG.escape(err.message)}</td></tr>`;
      el("page-info").textContent = "-";
    }
  }

  // ---------------- Chroma ----------------
  async function loadCollections() {
    const box = el("collection-list");
    try {
      const data = await RAG.get("/api/chroma/collections");
      state.collections = data.collections || [];
      el("chroma-path").textContent = data.path || "";
      if (!state.collections.length) {
        box.innerHTML = "还没有 collection";
        return;
      }
      box.innerHTML = state.collections
        .map(
          (item) => `<div class="collection-item">
            <button type="button" class="nav-item" data-name="${RAG.escape(item.name)}">
              <span class="mono small">${RAG.escape(item.name)}</span>
              <span class="badge">${item.count === null ? "-" : RAG.fmtNum(item.count)}</span>
            </button>
            <div class="muted small">${(item.doc_types || []).map((t) => RAG.escape(t)).join("、") || "未映射 doc_type"}</div>
          </div>`
        )
        .join("");
      box.querySelectorAll("button[data-name]").forEach((btn) => {
        btn.addEventListener("click", () => selectCollection(btn.getAttribute("data-name")));
      });
    } catch (err) {
      box.innerHTML = `<span class="badge err">${RAG.escape(err.message)}</span>`;
    }
  }

  async function selectCollection(name) {
    state.collection = name;
    state.chromaOffset = 0;
    el("collection-title").textContent = name;
    await loadChroma();
  }

  function metadataSummary(meta) {
    const keys = ["doc_type", "stock_code", "stock_name", "year", "period", "section", "title"];
    const parts = [];
    keys.forEach((key) => {
      if (meta && meta[key] !== undefined && meta[key] !== "" && meta[key] !== null) {
        parts.push(`${key}=${meta[key]}`);
      }
    });
    return parts.join(" · ") || JSON.stringify(meta || {});
  }

  async function loadChroma() {
    const tbody = el("chroma-rows");
    if (!state.collection) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty">先在左侧选择一个 collection</td></tr>';
      return;
    }
    tbody.innerHTML = '<tr><td colspan="3" class="empty">加载中…</td></tr>';
    try {
      const data = await RAG.get(`/api/chroma/collections/${encodeURIComponent(state.collection)}/items`, {
        limit: state.chromaLimit,
        offset: state.chromaOffset,
      });
      state.chromaCount = data.count || 0;
      const items = data.items || [];
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="3" class="empty">这个 collection 是空的</td></tr>';
      } else {
        tbody.innerHTML = items
          .map((item, index) => {
            const preview = RAG.escape((item.document || "").slice(0, 160));
            return `<tr class="clickable" data-index="${index}">
              <td class="mono small">${RAG.escape(item.id)}</td>
              <td class="wrap small">${RAG.escape(metadataSummary(item.metadata))}</td>
              <td class="wrap">${preview}…</td>
            </tr>`;
          })
          .join("");
        tbody.querySelectorAll("tr[data-index]").forEach((tr) => {
          tr.addEventListener("click", () => {
            const item = items[Number(tr.getAttribute("data-index"))];
            const fields = [["id", item.id]].concat(Object.entries(item.metadata || {}));
            openDetail(item.id, fields, item.document);
          });
        });
      }
      const from = state.chromaOffset + 1;
      const to = state.chromaOffset + items.length;
      el("chroma-page-info").textContent = items.length
        ? `${from}-${to} / ${RAG.fmtNum(state.chromaCount)}`
        : `0 / ${RAG.fmtNum(state.chromaCount)}`;
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="3" class="empty">${RAG.escape(err.message)}</td></tr>`;
    }
  }

  // ---------------- 事件 ----------------
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
    });
    el("detail-close").addEventListener("click", closeDetail);
    el("detail").addEventListener("click", (event) => {
      if (event.target === el("detail")) closeDetail();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeDetail();
    });

    el("doc-scope").addEventListener("change", () => {
      state.docScope = el("doc-scope").value;
      loadDocs();
    });
    el("doc-search").addEventListener("click", loadDocs);
    el("doc-q").addEventListener("keydown", (event) => {
      if (event.key === "Enter") loadDocs();
    });

    el("scope").addEventListener("change", () => {
      state.scope = el("scope").value;
      state.page = 1;
      state.sourceDocId = "";
      state.sourceDocTitle = "";
      renderActiveFilters();
      loadStats();
      search(1);
    });
    el("search").addEventListener("click", () => search(1));
    el("q").addEventListener("keydown", (event) => {
      if (event.key === "Enter") search(1);
    });
    el("size").addEventListener("change", () => {
      state.size = Math.max(1, Math.min(200, Number(el("size").value) || 50));
      search(1);
    });
    el("prev").addEventListener("click", () => {
      if (state.page > 1) search(state.page - 1);
    });
    el("next").addEventListener("click", () => {
      if (state.page < state.pages) search(state.page + 1);
    });

    el("chroma-refresh").addEventListener("click", () => {
      loadCollections();
      loadChroma();
    });
    el("chroma-prev").addEventListener("click", () => {
      if (state.chromaOffset - state.chromaLimit >= 0) {
        state.chromaOffset -= state.chromaLimit;
        loadChroma();
      }
    });
    el("chroma-next").addEventListener("click", () => {
      if (state.chromaOffset + state.chromaLimit < state.chromaCount) {
        state.chromaOffset += state.chromaLimit;
        loadChroma();
      }
    });

    loadStats();
    loadDocs();
    search(1);
  });
})();
