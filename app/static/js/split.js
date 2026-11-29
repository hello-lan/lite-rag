(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const state = {
    files: [],
    filter: "all",
  };

  function parseCodes() {
    return el("codes")
      .value.split(/[,\s，、;；]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function renderCodeChips() {
    const codes = parseCodes();
    el("code-chips").innerHTML = codes
      .map(
        (code) =>
          `<span class="chip${/^\d{6}$/.test(code) ? "" : " chip-error"}">${RAG.escape(code)}${
            /^\d{6}$/.test(code) ? "" : "（非 6 位）"
          }</span>`
      )
      .join("");
  }

  function fileStatus(item) {
    if (!item.split_exists) return { key: "missing", cls: "warn", text: "待切分" };
    if (item.stale) return { key: "stale", cls: "warn", text: "JSON 比 PDF 旧" };
    return { key: "done", cls: "ok", text: "已切分" };
  }

  function jsonName(filename) {
    return String(filename || "").replace(/\.pdf$/i, ".json");
  }

  function renderFiles() {
    const tbody = el("file-rows");
    const counts = { all: state.files.length, missing: 0, stale: 0, done: 0 };
    state.files.forEach((item) => {
      counts[fileStatus(item).key] += 1;
    });
    Object.entries(counts).forEach(([key, value]) => {
      const target = document.querySelector(`[data-count="${key}"]`);
      if (target) target.textContent = value;
    });

    const files = state.files.filter(
      (item) => state.filter === "all" || fileStatus(item).key === state.filter
    );
    if (!files.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty">${
        state.files.length ? "这个筛选下没有文件" : "目录里没有 PDF"
      }</td></tr>`;
      return;
    }
    tbody.innerHTML = files
      .map((item) => {
        const status = fileStatus(item);
        const jsonCell = item.split_exists
          ? `<div class="mono small">${RAG.escape(jsonName(item.filename))}</div>
             <div class="muted small">${RAG.fmtTime(item.split_mtime)}</div>`
          : '<span class="muted">尚未生成</span>';
        const action = item.split_exists
          ? `<a href="/ingest">去导入</a>`
          : '<span class="muted small">等待切分</span>';
        return `<tr>
            <td class="mono">${RAG.escape(item.stock_code)}</td>
            <td class="wrap">${RAG.escape(item.filename)}</td>
            <td class="num">${RAG.fmtSize(item.raw_size)}</td>
            <td><span class="badge ${status.cls}">${status.text}</span></td>
            <td>${jsonCell}</td>
            <td>${action}</td>
          </tr>`;
      })
      .join("");
  }

  async function loadPreview() {
    renderCodeChips();
    const tbody = el("file-rows");
    const code = parseCodes()[0] || "";
    tbody.innerHTML = '<tr><td colspan="6" class="empty">加载中…</td></tr>';
    try {
      const data = await RAG.get("/api/sources", { stock_code: code || undefined });
      state.files = data.files || [];
      const counts = { all: state.files.length, missing: 0, stale: 0, done: 0 };
      state.files.forEach((item) => {
        counts[fileStatus(item).key] += 1;
      });
      el("preview-hint").textContent = code
        ? `${code}：${counts.all} 个 PDF，待切分 ${counts.missing}，过期 ${counts.stale}${
            parseCodes().length > 1 ? "（预览只显示第一个代码，切分会处理全部）" : ""
          }`
        : `${data.pdf_count} 个 PDF，${data.json_count} 个 JSON`;
      el("dir-hint").textContent = `${data.raw_root} → ${data.split_root}`;
      renderFiles();
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty">${RAG.escape(err.message)}</td></tr>`;
    }
  }

  function statCard(label, value) {
    return `<div class="stat compact"><div class="label">${RAG.escape(label)}</div>
      <div class="value">${RAG.fmtNum(value)}</div></div>`;
  }

  function renderResult(job) {
    const result = (job && job.result) || {};
    const body = el("result-body");
    const next = el("next-step-box");
    if (job && job.error) {
      el("result-hint").textContent = "";
      body.innerHTML = `<div class="notice err">${RAG.escape(job.error)}</div>`;
      next.innerHTML = "";
      return;
    }
    const failed = result.failed || [];
    el("result-hint").textContent = `${RAG.fmtNum(result.total || 0)} 个 PDF`;
    body.innerHTML = `<div class="grid cols-4 result-stats">
        ${statCard("成功", result.ok || 0)}
        ${statCard("跳过", result.skipped || 0)}
        ${statCard("失败", failed.length)}
        ${statCard("输出 JSON", (result.outputs || []).length)}
      </div>
      ${failed.length
        ? `<div class="table-wrap" style="margin-top: 10px"><table>
          <thead><tr><th>PDF</th><th>错误</th></tr></thead>
          <tbody>${failed
            .map(
              (item) =>
                `<tr><td class="mono">${RAG.escape(item.pdf)}</td><td class="wrap">${RAG.escape(
                  item.error
                )}</td></tr>`
            )
            .join("")}</tbody></table></div>`
        : ""}`;
    if (result.ok || result.skipped) {
      next.innerHTML = `<a class="next-cta" href="/ingest">
          <span class="next-cta-label">下一步</span>
          <b>去导入索引</b>
          <span class="next-cta-reason">把新的 JSON 嵌入并写入 sqlite / Chroma / BM25</span>
        </a>`;
    } else {
      next.innerHTML = "";
    }
  }

  async function submit(event) {
    event.preventDefault();
    const button = el("submit");
    const codes = parseCodes();
    const invalid = codes.filter((code) => !/^\d{6}$/.test(code));
    if (invalid.length) {
      RAG.toast(`股票代码需要是 6 位数字：${invalid.join("、")}`, "error");
      return;
    }
    button.disabled = true;
    try {
      const response = await RAG.post("/api/split", {
        codes,
        dump_segments: el("dump_segments").checked,
        skip_existing: el("skip_existing").checked,
      });
      RAG.startJob(response, {
        title: "文档切分",
        onDone: (job) => {
          button.disabled = false;
          renderResult(job);
          loadPreview();
        },
      });
    } catch (err) {
      button.disabled = false;
      RAG.toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const params = new URLSearchParams(window.location.search);
    const codes = params.get("codes") || params.get("code");
    if (codes) el("codes").value = codes;
    el("split-form").addEventListener("submit", submit);
    el("refresh").addEventListener("click", loadPreview);
    el("codes").addEventListener("input", renderCodeChips);
    document.querySelectorAll("#file-filters .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.filter = chip.getAttribute("data-filter");
        document.querySelectorAll("#file-filters .chip").forEach((item) => {
          item.classList.toggle("active", item === chip);
        });
        renderFiles();
      });
    });
    loadPreview();
  });
})();
