(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const state = { files: [] };

  function stockCode() {
    return el("stock_code").value.trim();
  }

  function fileWarnings(file) {
    const code = stockCode();
    const name = file.name;
    const warnings = [];
    if (code && !/^\d{6}$/.test(code)) warnings.push("代码不是 6 位");
    if (code && /^\d{6}$/.test(code) && !name.startsWith(code)) {
      warnings.push(`文件名没有以 ${code}_ 开头`);
    }
    if (!/20\d{2}/.test(name)) warnings.push("文件名里没有年份");
    return warnings;
  }

  function renderCodeHint() {
    const code = stockCode();
    const hint = el("code-hint");
    if (!code) {
      hint.textContent = "";
      hint.className = "field-hint";
      return;
    }
    if (!/^\d{6}$/.test(code)) {
      hint.textContent = "需要 6 位数字";
      hint.className = "field-hint error";
    } else {
      hint.textContent = "保存到 corpus/01_raw/annual_reports/" + code + "/";
      hint.className = "field-hint";
    }
  }

  function renderFileList() {
    const box = el("file-list");
    if (!state.files.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = state.files
      .map((file, index) => {
        const warnings = fileWarnings(file);
        return `<span class="chip${warnings.length ? " chip-warn" : ""}" title="${RAG.escape(
          warnings.join("；")
        )}">
            ${RAG.escape(file.name)} <span class="muted">${RAG.fmtSize(file.size)}</span>
            <button type="button" class="chip-remove" data-index="${index}" aria-label="移除">×</button>
          </span>`;
      })
      .join("");
    box.querySelectorAll("button[data-index]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.files.splice(Number(btn.getAttribute("data-index")), 1);
        renderFileList();
      });
    });
  }

  async function loadLimit() {
    try {
      const options = await RAG.get("/api/options");
      const limit = (options.limits || {}).max_upload_mb;
      if (limit) el("limit-hint").textContent = `单文件上限 ${limit} MB`;
    } catch (_err) {
      /* 忽略，提交时后端仍会校验 */
    }
  }

  async function loadFiles() {
    const tbody = el("file-rows");
    const code = el("filter-code").value.trim();
    try {
      const data = await RAG.get("/api/uploads", { stock_code: code || undefined });
      const files = data.files || [];
      el("upload-count").textContent = `共 ${data.count} 个 PDF`;
      if (!files.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty">这个目录里还没有 PDF</td></tr>';
        return;
      }
      tbody.innerHTML = files
        .map(
          (item) => `<tr>
            <td class="mono">${RAG.escape(item.stock_code)}</td>
            <td class="wrap">${RAG.escape(item.filename)}</td>
            <td class="num">${RAG.fmtSize(item.size)}</td>
            <td class="small">${RAG.fmtTime(item.mtime)}</td>
            <td><a href="/split?codes=${encodeURIComponent(item.stock_code)}">去切分</a></td>
          </tr>`
        )
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty">${RAG.escape(err.message)}</td></tr>`;
    }
  }

  function setNextStep(code) {
    el("next-step-box").innerHTML = `<a class="next-cta" href="/split?codes=${encodeURIComponent(
      code
    )}">
        <span class="next-cta-label">下一步</span>
        <b>去切分 ${RAG.escape(code)}</b>
        <span class="next-cta-reason">按书签大纲把 PDF 切成预切分 JSON</span>
      </a>`;
  }

  async function submit(event) {
    event.preventDefault();
    const button = el("submit");
    const code = stockCode();
    if (!/^\d{6}$/.test(code)) {
      RAG.toast("股票代码需要是 6 位数字", "error");
      return;
    }
    if (!state.files.length) {
      RAG.toast("请选择 PDF 文件", "error");
      return;
    }
    button.disabled = true;
    el("upload-bar").style.width = "0%";
    const total = state.files.length;
    const ok = [];
    const failed = [];
    try {
      for (let index = 0; index < total; index += 1) {
        const file = state.files[index];
        el("upload-status").textContent = `正在上传 ${index + 1} / ${total}：${file.name}`;
        const form = new FormData();
        form.append("file", file);
        form.append("stock_code", code);
        form.append("overwrite", el("overwrite").checked ? "true" : "false");
        try {
          const result = await RAG.postForm("/api/upload", form, (ratio) => {
            el("upload-bar").style.width = `${Math.round(((index + ratio) / total) * 100)}%`;
          });
          ok.push({ file, result });
        } catch (err) {
          failed.push({ file, error: err.message });
        }
      }
      el("upload-bar").style.width = "100%";
      if (failed.length) {
        el("upload-status").textContent = `成功 ${ok.length} 个，失败 ${failed.length} 个：${failed
          .map((item) => `${item.file.name}（${item.error}）`)
          .join("；")}`;
        RAG.toast(`有 ${failed.length} 个文件上传失败`, "error");
      } else {
        el("upload-status").textContent = `已上传 ${ok.length} 个文件`;
        RAG.toast(`已上传 ${ok.length} 个文件`, "info");
      }
      const warnings = ok
        .map((item) => item.result.warning)
        .filter((item) => item && item.length);
      if (warnings.length) RAG.toast(warnings[0], "info");
      state.files = failed.map((item) => item.file);
      renderFileList();
      el("file").value = "";
      if (ok.length) setNextStep(code);
      await loadFiles();
    } finally {
      button.disabled = false;
      setTimeout(() => {
        if (!state.files.length) el("upload-bar").style.width = "0%";
      }, 1500);
    }
  }

  function addFiles(fileList) {
    const incoming = Array.from(fileList || []).filter((file) => /\.pdf$/i.test(file.name) || file.type === "application/pdf");
    if (!incoming.length) {
      RAG.toast("请选择 PDF 文件", "error");
      return;
    }
    const seen = new Set(state.files.map((file) => `${file.name}:${file.size}`));
    incoming.forEach((file) => {
      const key = `${file.name}:${file.size}`;
      if (!seen.has(key)) {
        seen.add(key);
        state.files.push(file);
      }
    });
    renderFileList();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const input = el("file");
    const zone = el("dropzone");
    el("upload-form").addEventListener("submit", submit);
    el("refresh").addEventListener("click", loadFiles);
    el("stock_code").addEventListener("input", () => {
      renderCodeHint();
      renderFileList();
    });
    input.addEventListener("change", () => addFiles(input.files));
    zone.addEventListener("click", () => input.click());
    zone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        input.click();
      }
    });
    ["dragenter", "dragover"].forEach((name) => {
      zone.addEventListener(name, (event) => {
        event.preventDefault();
        zone.classList.add("dragging");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      zone.addEventListener(name, (event) => {
        event.preventDefault();
        zone.classList.remove("dragging");
      });
    });
    zone.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));
    loadLimit();
    loadFiles();
  });
})();
