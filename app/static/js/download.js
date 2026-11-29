(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  function parseCodes() {
    return el("codes")
      .value.split(/[,\s，、;；]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function renderCodeChips() {
    const codes = parseCodes();
    const unique = Array.from(new Set(codes));
    const invalid = unique.filter((code) => !/^\d{6}$/.test(code));
    el("code-chips").innerHTML =
      unique
        .map(
          (code) =>
            `<span class="chip${/^\d{6}$/.test(code) ? "" : " chip-error"}">${RAG.escape(code)}${
              /^\d{6}$/.test(code) ? "" : "（非 6 位）"
            }</span>`
        )
        .join("") +
      (unique.length ? `<span class="muted small">共 ${unique.length} 只</span>` : "");
    return invalid;
  }

  async function loadOptions() {
    try {
      const options = await RAG.get("/api/options");
      const category = el("category");
      (options.categories || []).forEach((name) => {
        if (name === "年报") return;
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        category.appendChild(opt);
      });
      const source = el("preferred_source");
      (options.sources || []).forEach((name) => {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        source.appendChild(opt);
      });
    } catch (err) {
      RAG.toast(err.message, "error");
    }
  }

  function renderResult(job) {
    const rows = el("result-rows");
    const next = el("next-step-box");
    const result = (job && job.result) || {};
    const files = result.files || [];
    const failed = result.failed || [];
    if (!files.length && !failed.length) {
      el("result-hint").textContent = job && job.error ? job.error : "";
      rows.innerHTML = '<tr><td colspan="6" class="empty">没有下载到文件</td></tr>';
      next.innerHTML = "";
      return;
    }
    const parts = [];
    parts.push(`成功 ${files.length} 个文件`);
    if (failed.length) parts.push(`失败 ${failed.length} 只股票`);
    el("result-hint").textContent = parts.join("，");

    const fileRows = files
      .map(
        (item) => `<tr>
          <td class="mono">${RAG.escape(item.stock_code)}</td>
          <td class="wrap">${RAG.escape(item.title)}</td>
          <td>${RAG.escape(item.year || "")}</td>
          <td>${RAG.escape(item.announce_date || "")}</td>
          <td>${RAG.escape(item.source || "")}</td>
          <td class="mono small wrap">${RAG.escape(item.file_path || "")}</td>
        </tr>`
      )
      .join("");
    const failedRows = failed
      .map(
        (item) => `<tr>
          <td class="mono">${RAG.escape(item.stock_code)}</td>
          <td colspan="5"><span class="badge err">失败</span> ${RAG.escape(item.error)}</td>
        </tr>`
      )
      .join("");
    rows.innerHTML = fileRows + failedRows;

    if (files.length) {
      const doneCodes = Array.from(
        new Set(files.map((item) => item.stock_code).filter(Boolean))
      );
      next.innerHTML = `<a class="next-cta" href="/split?codes=${encodeURIComponent(
        doneCodes.join(",")
      )}">
          <span class="next-cta-label">下一步</span>
          <b>去切分 ${doneCodes.length} 只股票</b>
          <span class="next-cta-reason">按书签大纲把新下载的 PDF 切成预切分 JSON</span>
        </a>`;
    } else {
      next.innerHTML = "";
    }
  }

  function intOrNull(value) {
    if (value === "" || value === null || value === undefined) return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }

  async function submit(event) {
    event.preventDefault();
    const button = el("submit");
    const invalid = renderCodeChips();
    if (!el("codes").value.trim()) {
      RAG.toast("请至少填一个股票代码", "error");
      return;
    }
    if (invalid.length) {
      RAG.toast(`股票代码需要是 6 位数字：${invalid.join("、")}`, "error");
      return;
    }
    const body = {
      codes: el("codes").value,
      start_year: intOrNull(el("start_year").value),
      end_year: intOrNull(el("end_year").value),
      category: el("category").value || null,
      preferred_source: el("preferred_source").value || null,
      delay: el("delay").value === "" ? null : Number(el("delay").value),
      max_results: intOrNull(el("max_results").value),
      report_type: "annual",
    };
    button.disabled = true;
    try {
      const response = await RAG.post("/api/download", body);
      RAG.startJob(response, {
        title: "年报下载",
        onDone: (job) => {
          button.disabled = false;
          renderResult(job);
        },
      });
    } catch (err) {
      button.disabled = false;
      RAG.toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("download-form").addEventListener("submit", submit);
    el("codes").addEventListener("input", renderCodeChips);
    loadOptions();
  });
})();
