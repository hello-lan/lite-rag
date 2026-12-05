/* 任务卡片（corpus-prepare / index-build 共用）：把 /api/tasks 的参数定义渲染成表单，并提交给 /api/tasks/{id}。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);

  function renderTaskResult(target, job) {
    if (!target) return;
    const result = job && job.result;
    if (!result || typeof result.total !== "number") {
      target.innerHTML = "";
      target.classList.add("hidden");
      return;
    }
    const failed = Number(result.failed) || 0;
    const failures = Array.isArray(result.failures) ? result.failures : [];
    const failureList = failures.length
      ? `<details class="task-result-failures">
          <summary>失败 ${failures.length} 个</summary>
          <ul>${failures
            .map(
              (item) =>
                `<li><code>${esc(item.input)}</code>：${esc(item.message || "处理失败")}</li>`
            )
            .join("")}</ul>
        </details>`
      : "";
    target.classList.remove("hidden");
    target.innerHTML = `<div class="notice ${failed ? "err" : "ok"}">
        <b>共 ${RAG.fmtNum(result.total)} 个</b>：
        成功 ${RAG.fmtNum(result.succeeded)}，
        失败 ${RAG.fmtNum(result.failed)}，
        跳过 ${RAG.fmtNum(result.skipped)}
      </div>${failureList}`;
  }

  function startCardJob(card, response, title, onDone) {
    const progress = card.querySelector("[data-job-progress]");
    const resultBox = card.querySelector("[data-task-result]");
    if (progress) {
      progress.classList.remove("hidden");
      if (response.job) RAG.paintProgress(progress, response.job);
    }
    return RAG.startJob(response, {
      title,
      onUpdate: (job) => {
        if (progress) RAG.paintProgress(progress, job);
        renderTaskResult(resultBox, job);
      },
      onDone: (job) => {
        if (progress) RAG.paintProgress(progress, job);
        renderTaskResult(resultBox, job);
        RAG.loadFlowBar(true);
        if (onDone) onDone(job);
      },
    });
  }

  const TYPE_LABEL = {
    text: "文本",
    int: "整数",
    float: "小数",
    bool: "开关",
    codes: "代码列表",
    enum: "枚举",
    file_path: "文件路径",
    directory_path: "文件夹路径",
    path: "文件或文件夹",
  };

  function fieldId(task, param) {
    return `p-${task.id}-${param.name}`;
  }

  function renderField(task, param) {
    const id = fieldId(task, param);
    const required = param.required ? ' <span class="req">*</span>' : "";
    const ariaRequired = param.required ? ' aria-required="true"' : "";
    const help = param.help ? `<div class="muted small">${RAG.escape(param.help)}</div>` : "";
    let control = "";
    if (param.type === "bool") {
      control = `<label class="check"><input id="${id}" type="checkbox" data-param="${RAG.escape(
        param.name
      )}" data-type="bool"> ${RAG.escape(param.label)}</label>`;
      return `<div class="field full">${control}${help}</div>`;
    }
    if (param.type === "enum") {
      const options = (param.values || [])
        .map(
          (value) =>
            `<option value="${RAG.escape(value)}"${
              String(value) === String(param.default ?? "") ? " selected" : ""
            }>${RAG.escape(value)}</option>`
        )
        .join("");
      control = `<select id="${id}" data-param="${RAG.escape(param.name)}" data-type="enum"${ariaRequired}>
          <option value="">不指定</option>${options}
        </select>`;
    } else if (
      param.type === "file_path" ||
      param.type === "directory_path" ||
      param.type === "path"
    ) {
      const directory = param.type === "directory_path";
      const anyPath = param.type === "path";
      const placeholder = directory
        ? "项目内文件夹路径"
        : anyPath
          ? "项目内文件或文件夹路径"
          : "项目内文件路径";
      const buttonLabel = directory
        ? "选择文件夹…"
        : anyPath
          ? "选择文件或文件夹…"
          : "选择文件…";
      control = `<div class="path-input-row">
          <input id="${id}" type="text" placeholder="${placeholder}"
            data-param="${RAG.escape(param.name)}" data-type="${param.type}"
            value="${RAG.escape(param.default ?? "")}"${ariaRequired}>
          <button type="button" data-browse-path="${param.type}">${buttonLabel}</button>
        </div>`;
    } else if (param.type === "int" || param.type === "float") {
      const min = param.min === null || param.min === undefined ? "" : ` min="${param.min}"`;
      const max = param.max === null || param.max === undefined ? "" : ` max="${param.max}"`;
      const step = param.type === "float" ? ' step="0.1"' : ' step="1"';
      control = `<input id="${id}" type="number"${min}${max}${step} data-param="${RAG.escape(
        param.name
      )}" data-type="${param.type}" value="${RAG.escape(param.default ?? "")}"${ariaRequired}>`;
    } else {
      const placeholder = param.type === "codes" ? "逗号分隔，例如 600519,000001" : "";
      control = `<input id="${id}" type="text" placeholder="${RAG.escape(placeholder)}" data-param="${RAG.escape(
        param.name
      )}" data-type="${RAG.escape(param.type)}" value="${RAG.escape(param.default ?? "")}"${ariaRequired}>`;
    }
    return `<div class="field${
      param.type === "file_path" ||
      param.type === "directory_path" ||
      param.type === "path"
        ? " full"
        : ""
    }">
        <label for="${id}">${RAG.escape(param.label)}${required}</label>
        ${control}${help}
      </div>`;
  }

  function ingestContractHtml(contract, open) {
    const rules = (contract.required_by_doc_type || [])
      .map((item) => {
        const required = (item.required || []).map((name) => `<code>${esc(name)}</code>`).join("、");
        const conditions = (item.conditional || [])
          .map(
            (rule) =>
              `<li><code>${esc(rule.field)}</code>：${esc(rule.when)}${
                rule.required ? "，必填" : ""
              }</li>`
          )
          .join("");
        return `<li><b>${esc(item.label || item.doc_type)}</b>（<code>${esc(
          item.doc_type
        )}</code>）：${required || "无额外字段"}${
          conditions ? `<ul>${conditions}</ul>` : ""
        }</li>`;
      })
      .join("");
    return `<details class="ingest-contract"${open ? " open" : ""}>
      <summary>目标知识库格式与必填字段</summary>
      <div class="muted small">${esc(contract.locations || "")}</div>
      <ul class="ingest-rules">${rules}</ul>
      <pre class="plan">${esc(JSON.stringify(contract.example || {}, null, 2))}</pre>
    </details>`;
  }

  function renderIngestResult(target, result) {
    if (!target) return;
    if (!result) {
      target.innerHTML = "";
      target.classList.add("hidden");
      return;
    }
    target.classList.remove("hidden");
    if (result.ok) {
      const warnings = (result.warnings || []).length
        ? `<div class="muted small">${result.warnings
            .slice(0, 5)
            .map((item) => `${esc(item.file)}：${esc(item.message)}`)
            .join("<br>")}</div>`
        : "";
      target.innerHTML = `<div class="notice ok">
          <b>格式预检通过</b>：${RAG.fmtNum(result.valid_files)} 个文件，
          ${RAG.fmtNum(result.chunk_count)} 个 chunk 与
          ${esc(result.knowledge_base_label || result.knowledge_base)} 匹配。
        </div>${warnings}${ingestContractHtml(result.contract, false)}`;
      return;
    }
    const errors = (result.errors || [])
      .slice(0, 50)
      .map(
        (item) =>
          `<li><code>${esc(item.file)}</code>${
            item.loc && item.loc !== "file" ? ` [${esc(item.loc)}]` : ""
          }：${esc(item.message)}</li>`
      )
      .join("");
    const remaining = Math.max(0, (result.errors || []).length - 50);
    target.innerHTML = `<div class="notice err">
        <b>格式不匹配</b>：${RAG.fmtNum(result.valid_files)} 个有效，
        ${RAG.fmtNum(result.invalid_files)} 个无效。
        <ul class="ingest-errors">${errors}</ul>
        ${remaining ? `<div class="muted small">还有 ${remaining} 条错误未展开。</div>` : ""}
      </div>${ingestContractHtml(result.contract, true)}`;
  }

  /** 内置「导入并向量化」卡片：目录 + 目标知识库 + 同步格式预检。 */
  function ingestCard(task, opts) {
    const params = Object.fromEntries((task.params || []).map((item) => [item.name, item]));
    const directoryParam = params.directory || {};
    const modeParam = params.mode || {};
    const modeValues = modeParam.values || ["normal", "check", "bm25_only"];
    const card = document.createElement("article");
    card.className = "task-card";
    card.setAttribute("data-task-id", task.id);
    const uid = task.id;
    card.innerHTML = `
      <div class="task-head">
        <div>
          <h3>${esc(task.label)}</h3>
          <div class="muted small"><code>内置导入</code></div>
        </div>
        <div class="task-tags"><span class="badge">内置</span></div>
      </div>
      ${task.description ? `<p class="muted small task-desc">${esc(task.description)}</p>` : ""}
      <details class="task-details" open>
        <summary>导入参数</summary>
        <div class="form-grid">
          <div class="field full">
            <label for="${uid}-directory">需要导入的文件目录 <span class="req">*</span></label>
            <div class="path-input-row">
              <input id="${uid}-directory" type="text" data-ingest="directory"
                value="${esc(directoryParam.default || "corpus/03_splited")}"
                placeholder="corpus/03_splited/annual_reports"
                aria-describedby="${uid}-directory-help">
              <button type="button" data-ingest-browse>浏览…</button>
            </div>
            <div class="muted small" id="${uid}-directory-help">目录选择器只能在预切分目录内浏览；输入框仍支持手动填写项目内的导入目录。</div>
          </div>
          <div class="field">
            <label for="${uid}-knowledge-base">目标知识库 <span class="req">*</span></label>
            <select id="${uid}-knowledge-base" data-ingest="knowledge-base" disabled>
              <option value="">加载知识库…</option>
            </select>
          </div>
          <div class="field">
            <label for="${uid}-mode">模式</label>
            <select id="${uid}-mode" data-ingest="mode">
              ${modeValues
                .map(
                  (value) =>
                    `<option value="${esc(value)}"${
                      (modeParam.default || "normal") === value ? " selected" : ""
                    }>${esc(value)}</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="field full">
            <label class="check"><input type="checkbox" data-ingest="force"> 强制重写</label>
          </div>
        </div>
      </details>
      <div class="ingest-result hidden" data-ingest-result></div>
      ${RAG.progressMarkup()}
      <div class="task-actions">
        <button type="button" data-ingest-check>测试文件格式</button>
        <button class="primary" type="button" data-ingest-run>运行</button>
        <span class="muted small" data-ingest-hint></span>
      </div>`;

    const directory = card.querySelector('[data-ingest="directory"]');
    const browseButton = card.querySelector("[data-ingest-browse]");
    const knowledgeBase = card.querySelector('[data-ingest="knowledge-base"]');
    const mode = card.querySelector('[data-ingest="mode"]');
    const force = card.querySelector('[data-ingest="force"]');
    const resultBox = card.querySelector("[data-ingest-result]");
    const checkButton = card.querySelector("[data-ingest-check]");
    const runButton = card.querySelector("[data-ingest-run]");
    const hint = card.querySelector("[data-ingest-hint]");

    function values() {
      const result = {
        directory: directory.value.trim(),
        knowledge_base: knowledgeBase.value,
      };
      if (mode.value) result.mode = mode.value;
      if (force.checked) result.force = true;
      return result;
    }

    function requireInputs() {
      const current = values();
      if (!current.directory || !current.knowledge_base) {
        if (!current.directory) directory.focus();
        else knowledgeBase.focus();
        hint.textContent = "文件目录和目标知识库都要填写";
        hint.className = "muted small err-text";
        return null;
      }
      hint.className = "muted small";
      hint.textContent = "";
      return current;
    }

    RAG.get("/api/options")
      .then((data) => {
        const scopes = data.scopes || [];
        knowledgeBase.innerHTML =
          '<option value="">请选择知识库…</option>' +
          scopes
            .map(
              (item) =>
                `<option value="${esc(item.name)}">${esc(item.label)}（${esc(item.name)}）</option>`
            )
            .join("");
        knowledgeBase.disabled = false;
      })
      .catch((err) => {
        knowledgeBase.innerHTML = '<option value="">加载失败</option>';
        hint.textContent = err.message;
        hint.className = "muted small err-text";
      });

    knowledgeBase.addEventListener("change", () => renderIngestResult(resultBox, null));
    directory.addEventListener("input", () => renderIngestResult(resultBox, null));
    browseButton.addEventListener("click", () => {
      if (typeof RAG.openDirectoryPicker !== "function") {
        hint.textContent = "目录选择器脚本没有加载，请刷新页面";
        hint.className = "muted small err-text";
        return;
      }
      RAG.openDirectoryPicker(directory.value.trim(), (selected) => {
        directory.value = selected;
        directory.dispatchEvent(new Event("input", { bubbles: true }));
        hint.className = "muted small";
        hint.textContent = "";
      });
    });

    checkButton.addEventListener("click", async () => {
      const current = requireInputs();
      if (!current) return;
      checkButton.disabled = true;
      checkButton.textContent = "检查中…";
      resultBox.classList.remove("hidden");
      resultBox.innerHTML = '<div class="muted small">正在读取 JSON 并校验字段…</div>';
      try {
        const report = await RAG.post("/api/ingest/precheck", current);
        renderIngestResult(resultBox, report);
      } catch (err) {
        resultBox.innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      } finally {
        checkButton.disabled = false;
        checkButton.textContent = "测试文件格式";
      }
    });

    runButton.addEventListener("click", async () => {
      const current = requireInputs();
      if (!current) return;
      runButton.disabled = true;
      runButton.textContent = "提交中…";
      try {
        const response = await RAG.post(`/api/tasks/${encodeURIComponent(task.id)}`, {
          values: current,
        });
        runButton.disabled = false;
        runButton.textContent = "运行";
        startCardJob(card, response, task.label, () => {
          if (opts.onDone) opts.onDone();
        });
      } catch (err) {
        runButton.disabled = false;
        runButton.textContent = "运行";
        hint.textContent = err.message;
        hint.className = "muted small err-text";
        RAG.toast(err.message, "error");
      }
    });

    return card;
  }

  /** 内置「上传」任务的卡片：表单字段与参数卡片不同，但外观、位置都和其他任务一致。 */
  function uploadCard(task, opts) {
    const card = document.createElement("article");
    card.className = "task-card";
    card.setAttribute("data-task-id", task.id);
    const uid = task.id;
    card.innerHTML = `
      <div class="task-head">
        <div>
          <h3>${RAG.escape(task.label)}</h3>
          <div class="muted small"><code>内置上传</code></div>
        </div>
        <div class="task-tags">
          <span class="badge">内置</span>
        </div>
      </div>
      ${task.description ? `<p class="muted small task-desc">${RAG.escape(task.description)}</p>` : ""}
      <details class="task-details" data-upload-form>
        <summary>上传表单</summary>
        <div class="form-grid">
          <div class="field">
            <label for="${uid}-stock">股票代码 <span class="req">*</span></label>
            <input id="${uid}-stock" type="text" maxlength="6" placeholder="6 位代码" data-upload="stock">
          </div>
          <div class="field">
            <label for="${uid}-file">PDF 文件 <span class="req">*</span></label>
            <input id="${uid}-file" type="file" accept="application/pdf,.pdf" data-upload="file">
          </div>
          <div class="field">
            <label class="check"><input type="checkbox" data-upload="overwrite"> 覆盖同名文件</label>
          </div>
        </div>
      </details>
      ${RAG.progressMarkup()}
      <div class="task-actions">
        <button class="primary" type="button" data-upload-run>上传</button>
        <span class="muted small" data-hint>已上传 ${RAG.fmtNum(task.outputs_count || 0)} 份 PDF</span>
      </div>`;

    const details = card.querySelector("[data-upload-form]");
    const stock = card.querySelector('[data-upload="stock"]');
    const fileInput = card.querySelector('[data-upload="file"]');
    const overwrite = card.querySelector('[data-upload="overwrite"]');
    const hint = card.querySelector("[data-hint]");
    const button = card.querySelector("[data-upload-run]");
    const progress = card.querySelector("[data-job-progress]");

    button.addEventListener("click", async () => {
      const code = stock.value.trim();
      const file = fileInput.files[0];
      if (!code || !file) {
        details.open = true;
        (code ? fileInput : stock).focus();
        hint.textContent = "股票代码和 PDF 都要填";
        hint.className = "muted small err-text";
        return;
      }
      button.disabled = true;
      button.textContent = "上传中…";
      hint.className = "muted small";
      hint.textContent = "上传 0%";
      progress.classList.remove("hidden");
      RAG.paintProgress(progress, {
        status: "running",
        progress: 0,
        progress_mode: "determinate",
        message: "正在上传文件",
      });
      try {
        const form = new FormData();
        form.append("file", file);
        form.append("stock_code", code);
        form.append("overwrite", overwrite.checked ? "true" : "false");
        const result = await RAG.postForm("/api/upload", form, (ratio) => {
          hint.textContent = `上传 ${Math.round(ratio * 100)}%`;
          RAG.paintProgress(progress, {
            status: "running",
            progress: ratio,
            progress_mode: "determinate",
            message: `正在上传 ${Math.round(ratio * 100)}%`,
          });
        });
        RAG.paintProgress(progress, {
          status: "succeeded",
          progress: 1,
          progress_mode: "determinate",
          message: result.path,
        });
        hint.textContent = `${result.filename} · ${RAG.fmtSize(result.size)} → ${result.path}`;
        RAG.toast(
          result.overwritten
            ? `已覆盖 ${result.filename}`
            : `${result.filename} → ${result.path}`,
          "info"
        );
        fileInput.value = "";
        if (opts.onDone) opts.onDone();
      } catch (err) {
        RAG.paintProgress(progress, {
          status: "failed",
          progress: 0,
          progress_mode: "indeterminate",
          error: err.message,
        });
        hint.textContent = err.message;
        hint.className = "muted small err-text";
        RAG.toast(err.message, "error");
      } finally {
        button.disabled = false;
        button.textContent = "上传";
      }
    });

    return card;
  }

  RAG.taskCard = function (task, options) {
    const opts = options || {};
    if (task.builtin === "upload") return uploadCard(task, opts);
    if (task.builtin === "ingest") return ingestCard(task, opts);
    const card = document.createElement("article");
    card.className = "task-card";
    card.setAttribute("data-task-id", task.id);
    const params = task.params || [];
    const formItems = params.map((param) => renderField(task, param)).join("");
    const counts = `输入 ${RAG.fmtNum(task.inputs_count || 0)} · 产出 ${RAG.fmtNum(
      task.outputs_count || 0
    )}`;
    const command =
      task.kind === "script" && task.command && task.command.length
        ? `<code>${RAG.escape(task.command.join(" "))}</code>`
        : `<code>${RAG.escape(task.builtin || task.kind)}</code>`;
    const source =
      task.source === "local"
        ? `<span class="badge source-badge">${task.overridden ? "本地覆盖" : "本地"}</span>`
        : "";
    const edit =
      task.editable && opts.onEdit
        ? '<button type="button" data-edit>编辑</button>'
        : "";
    const body = params.length
      ? `<details class="task-details"${params.some((param) => param.required) ? " open" : ""}>
          <summary>填写执行参数 <span class="muted small">${params.length} 项</span></summary>
          <div class="form-grid">${formItems}</div>
        </details>`
      : '<div class="muted small">没有参数</div>';
    card.innerHTML = `
      <div class="task-head">
        <div>
          <h3>${RAG.escape(task.label)}</h3>
          <div class="muted small">${command}</div>
        </div>
        <div class="task-tags">
          <span class="badge">${RAG.escape(
            task.file_worker ? "逐文件任务" : TYPE_LABEL[task.kind] || task.kind
          )}</span>
          ${source}
        </div>
      </div>
      ${task.description ? `<p class="muted small task-desc">${RAG.escape(task.description)}</p>` : ""}
      ${body}
      ${RAG.progressMarkup()}
      <div class="task-result hidden" data-task-result></div>
      <div class="task-actions">
        <button class="primary" type="button" data-run>运行</button>
        ${edit}
        <span class="muted small" data-hint>${counts}</span>
      </div>`;
    card.querySelectorAll("[data-browse-path]").forEach((browseButton) => {
      browseButton.addEventListener("click", () => {
        const input = browseButton
          .closest(".path-input-row")
          .querySelector("input[data-param]");
        const directory = browseButton.dataset.browsePath === "directory_path";
        const anyPath = browseButton.dataset.browsePath === "path";
        const picker = directory
          ? RAG.openFolderPicker
          : anyPath
            ? RAG.openPathPicker
            : RAG.openFilePicker;
        if (typeof picker !== "function") {
          RAG.toast(
            `${directory ? "文件夹" : anyPath ? "路径" : "文件"}选择器没有加载，请刷新页面`,
            "error"
          );
          return;
        }
        picker(input.value.trim(), (selected) => {
          input.value = selected;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        });
      });
    });
    const hint = card.querySelector("[data-hint]");
    const button = card.querySelector("[data-run]");
    const editButton = card.querySelector("[data-edit]");
    if (editButton) {
      editButton.addEventListener("click", () => opts.onEdit(task));
    }
    function firstMissingRequired() {
      for (const param of params) {
        if (!param.required || param.type === "bool") continue;
        const input = card.querySelector(
          `[data-param="${CSS.escape(param.name)}"]`
        );
        if (input && String(input.value || "").trim()) continue;
        return { input, param };
      }
      return null;
    }
    button.addEventListener("click", async () => {
      const missing = firstMissingRequired();
      if (missing) {
        const details = card.querySelector("details.task-details");
        if (details) details.open = true;
        if (missing.input) missing.input.focus();
        hint.textContent = `请先填写 ${missing.param.label}`;
        hint.className = "muted small err-text";
        RAG.toast(`请先填写 ${missing.param.label}`, "error");
        return;
      }
      const values = RAG.taskValues(card);
      button.disabled = true;
      button.textContent = "提交中…";
      try {
        const response = await RAG.post(`/api/tasks/${encodeURIComponent(task.id)}`, { values });
        button.textContent = "运行";
        button.disabled = false;
        startCardJob(card, response, task.label, () => {
          if (opts.onDone) opts.onDone();
        });
      } catch (err) {
        button.textContent = "运行";
        button.disabled = false;
        if (hint) {
          hint.textContent = err.message;
          hint.className = "muted small err-text";
        }
        RAG.toast(err.message, "error");
      }
    });
    return card;
  };

  /** 读取卡片里的参数，空值不上送，让后端用默认值。 */
  RAG.taskValues = function (root) {
    const values = {};
    root.querySelectorAll("[data-param]").forEach((input) => {
      const name = input.getAttribute("data-param");
      const type = input.getAttribute("data-type");
      if (type === "bool") {
        if (input.checked) values[name] = true;
        return;
      }
      const raw = String(input.value || "").trim();
      if (!raw) return;
      values[name] = raw;
    });
    return values;
  };

  /** 按 stage 渲染一组任务卡片。 */
  RAG.renderTasks = function (container, tasks, stage, options) {
    const items = tasks.filter((task) => !stage || task.stage === stage);
    container.innerHTML = "";
    if (!items.length) {
      container.innerHTML = '<div class="empty">这个阶段还没有任务</div>';
      return;
    }
    items.forEach((task) => container.appendChild(RAG.taskCard(task, options)));
  };

  /** 最近运行记录（来自 data/runs/index.jsonl，重启不丢）。 */
  RAG.renderRuns = function (tbody, runs) {
    if (!runs || !runs.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">还没有运行记录</td></tr>';
      return;
    }
    tbody.innerHTML = runs
      .map(
        (run) => {
          const rawNote = String(run.error || run.message || "");
          const note = /退出码/.test(rawNote) ? "执行未完成" : rawNote;
          return `<tr>
          <td>${RAG.escape(run.label || run.task_id || run.kind)}</td>
          <td><span class="job-status ${RAG.escape(run.status)}">${RAG.escape(
            RAG.jobLabel(run.status)
          )}</span></td>
          <td class="small">${RAG.fmtDuration(run.started_at, run.finished_at)}</td>
          <td class="small">${RAG.fmtTime(run.created_at)}</td>
          <td class="small wrap">${RAG.escape(note)}</td>
        </tr>`;
        }
      )
      .join("");
  };
})();
