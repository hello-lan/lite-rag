/* 任务配置面板：普通用户只填写脚本、名称和参数摘要，技术配置收进高级设置。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const TYPE_OPTIONS = [
    ["text", "文本"],
    ["int", "整数"],
    ["float", "小数"],
    ["bool", "开关"],
    ["codes", "代码列表"],
    ["enum", "枚举"],
    ["file_path", "文件路径"],
    ["directory_path", "文件夹路径"],
    ["path", "文件或文件夹"],
  ];

  const TYPE_LABEL = Object.fromEntries(TYPE_OPTIONS);

  // values 只有枚举用；range（min/max）只有数字用；repeat 只有代码列表用。
  const PARAM_FIELD_RULES = {
    text: { values: false, range: false, default: true, required: true, repeat: false },
    int: { values: false, range: true, default: true, required: true, repeat: false },
    float: { values: false, range: true, default: true, required: true, repeat: false },
    bool: { values: false, range: false, default: false, required: false, repeat: false },
    codes: { values: false, range: false, default: true, required: true, repeat: true },
    enum: { values: true, range: false, default: true, required: true, repeat: false },
    file_path: { values: false, range: false, default: true, required: true, repeat: false },
    directory_path: { values: false, range: false, default: true, required: true, repeat: false },
    path: { values: false, range: false, default: true, required: true, repeat: false },
  };

  const PARAM_HINTS = {
    text: "",
    int: "min / max 留空表示不限。",
    float: "min / max 留空表示不限，可以填小数。",
    bool: "布尔开关不接取值，勾选后只把命令行参数原样加进去。",
    codes: "多个值用逗号分隔；勾选「重复传参」会为每个值各加一次命令行参数。",
    enum: "枚举值必填，运行时校验取值必须在列表里。",
    file_path: "可以从项目根目录内选择文件，也可以手动输入路径。",
    directory_path: "可以从项目根目录内选择文件夹，也可以手动输入目录路径。",
    path: "可以选择一个文件或文件夹；目录输入会由工作流自动展开。",
  };

  const PARAM_SUMMARY_HINTS = {
    text: "执行时填写",
    int: "执行时填写，仅接受整数",
    float: "执行时填写，可填小数",
    bool: "执行时勾选启用",
    codes: "可填写多个，逗号分隔",
    enum: "执行时从选项中选择",
    file_path: "从项目内选择文件",
    directory_path: "从项目内选择文件夹",
    path: "选择文件或文件夹",
  };

  const STAGE_LABELS = {
    prepare: "语料准备",
    index: "向量化入库",
  };

  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);
  const num = (value) => (value === null || value === undefined ? "" : value);
  const humanizeName = (value) => String(value || "").replace(/[_-]+/g, " ").trim();
  const conciseTaskName = (value, fallback) => {
    const first = String(value || "")
      .trim()
      .split(/[，,。；;\n]/)[0]
      .trim();
    return first || fallback;
  };
  const scriptStem = (value) => {
    const parts = String(value || "").replace(/\\/g, "/").split("/");
    return (parts.pop() || "").replace(/\.py$/i, "");
  };

  let scripts = null;
  let drawer = null;
  let modal = null;
  let lastFocus = null;
  let current = null;
  let options = {};
  let originalScript = "";
  let workingStage = "prepare";
  let nameAuto = true;
  let idAuto = true;
  let descAuto = true;
  let saving = false;
  let scanToken = 0;
  let scanState = { script: "", status: "idle", warnings: [] };

  async function loadScripts() {
    if (scripts) return scripts;
    const data = await RAG.get("/api/scripts");
    scripts = data.scripts || [];
    return scripts;
  }
  RAG.loadScripts = loadScripts;

  function ensurePanel() {
    if (drawer) return drawer;
    modal = document.createElement("div");
    modal.className = "config-modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-label", "任务配置");
    modal.addEventListener("mousedown", (event) => {
      if (event.target === modal) close();
    });
    document.body.appendChild(modal);

    drawer = document.createElement("div");
    drawer.className = "config-panel";
    drawer.innerHTML = `
      <div class="config-head">
        <div class="config-heading">
          <span class="config-title" data-role="title">新建任务</span>
          <span class="config-subtitle">这里只定义任务和参数规则；保存后仍需在任务卡片中填写执行值再运行。</span>
        </div>
        <span class="config-stage" data-role="stage">语料准备</span>
        <button type="button" data-role="close" aria-label="关闭任务配置">关闭</button>
      </div>
      <div class="config-body">
        <section class="config-primary" aria-labelledby="cfg-basic-title">
          <h3 id="cfg-basic-title">任务信息</h3>
          <div class="config-field-row">
            <label for="cfg-script">运行脚本 <span class="req">*</span></label>
            <div class="config-field-control">
              <select id="cfg-script" aria-describedby="cfg-script-meta"></select>
              <div class="config-script-meta" id="cfg-script-meta">
                <span data-role="script-doc"></span>
                <span data-role="script-status"></span>
              </div>
            </div>
          </div>
          <div class="config-field-row">
            <label for="cfg-label">任务名称</label>
            <div class="config-field-control">
              <input id="cfg-label" type="text" placeholder="选择脚本后自动填写，也可以手动修改">
              <div class="muted small">留空时会使用脚本简介或脚本名。</div>
            </div>
          </div>
        </section>

        <div class="config-rescan-note hidden" data-role="rescan-note" role="status">
          <div>
            <b>脚本已变更</b>
            <span>需要重新读取参数，确认后会替换当前参数设置。</span>
          </div>
          <div class="config-inline-actions">
            <button type="button" data-role="rescan-confirm">重新读取并替换</button>
            <button type="button" data-role="rescan-cancel">撤销脚本变更</button>
          </div>
        </div>

        <section class="config-primary config-param-section" aria-labelledby="cfg-param-title">
          <div class="config-section-title">
            <h3 id="cfg-param-title">执行参数定义</h3>
            <span class="config-count" data-role="param-count">自动读取</span>
          </div>
          <div class="param-summary-head" aria-hidden="true">
            <span>参数</span><span>类型</span><span>执行默认值</span><span>说明</span>
          </div>
          <div class="param-summary-list" data-role="param-summary">
            <div class="config-empty">选择脚本后，这里会列出执行时需要填写的参数。</div>
          </div>
          <div class="config-scan-warning hidden" data-role="scan-warning"></div>
        </section>

        <details class="config-advanced" id="cfg-advanced">
          <summary>
            <span>
              <b>高级设置</b>
              <span class="muted small">任务 ID、命令参数、数据范围、依赖与参数定义明细</span>
            </span>
            <span class="config-warning-count hidden" data-role="warning-count"></span>
          </summary>
          <div class="config-advanced-body">
            <div class="config-advanced-grid">
              <div class="field">
                <label for="cfg-id">任务 ID <span class="req">*</span></label>
                <input id="cfg-id" type="text" placeholder="根据脚本名自动生成">
                <div class="muted small">保存后可通过 <span class="mono">python main.py task run &lt;id&gt;</span> 运行。</div>
              </div>
              <div class="field">
                <label for="cfg-desc">任务说明</label>
                <input id="cfg-desc" type="text" placeholder="默认使用脚本简介">
              </div>
              <div class="field full">
                <label for="cfg-args">固定命令参数</label>
                <input id="cfg-args" type="text" placeholder="空格分隔，例如 --type annual">
                <div class="muted small">写在脚本名之后、运行时参数之前。</div>
              </div>
            </div>

            <section class="config-advanced-section">
              <h4>数据范围</h4>
              <div class="config-advanced-grid">
                <div class="field">
                  <label for="cfg-inputs">输入匹配规则</label>
                  <textarea id="cfg-inputs" rows="3" placeholder="每行一个，例如 corpus/01_raw/**/*.pdf"></textarea>
                </div>
                <div class="field">
                  <label for="cfg-outputs">产出匹配规则</label>
                  <textarea id="cfg-outputs" rows="3" placeholder="每行一个，例如 corpus/03_splited/**/*.json"></textarea>
                </div>
              </div>
              <div class="config-advanced-grid file-worker-settings">
                <div class="field">
                  <label for="cfg-input-extensions">目录任务仅处理这些扩展名</label>
                  <input id="cfg-input-extensions" type="text" placeholder="例如 pdf,.JSON；留空处理全部文件">
                  <div class="muted small">输入是单个文件时不筛选；输入是目录时递归匹配这些扩展名。</div>
                </div>
                <div class="field">
                  <label class="check"><input id="cfg-dedupe-inputs" type="checkbox"> 相同内容只处理第一份</label>
                  <div class="muted small">目录任务按文件 SHA-256 去重，重复文件计入“跳过”。</div>
                </div>
              </div>
              <div class="field config-requires-field">
                <label>依赖任务</label>
                <div id="cfg-requires" class="check-list"></div>
              </div>
            </section>

            <section class="config-advanced-section">
              <div class="config-section-title config-parameter-editor-head">
                <div>
                  <h4>参数定义明细</h4>
                  <p class="muted small">定义任务执行时出现的参数；实际执行值在保存后的任务卡片中填写。</p>
                </div>
                <div class="config-inline-actions">
                  <button type="button" data-role="rescan">重新读取参数</button>
                  <button type="button" data-role="add-param">添加参数</button>
                </div>
              </div>
              <div class="param-editor-head" aria-hidden="true">
                <span>命令行参数</span>
                <span>显示名</span>
                <span>类型</span>
                <span>默认值 / 约束</span>
                <span>必填</span>
                <span></span>
                <span></span>
              </div>
              <div id="cfg-params-editor" class="param-list"></div>
            </section>

            <div class="config-danger-row">
              <button type="button" class="danger" data-role="delete" hidden>删除这个本地任务</button>
            </div>
          </div>
        </details>
      </div>
      <div class="config-foot">
        <span class="muted small config-footer-status" data-role="status" aria-live="polite"></span>
        <span class="spacer"></span>
        <button type="button" data-role="cancel">取消</button>
        <button type="button" class="primary" data-role="save">创建任务</button>
      </div>`;
    modal.appendChild(drawer);

    drawer.querySelector("[data-role=close]").addEventListener("click", close);
    drawer.querySelector("[data-role=cancel]").addEventListener("click", close);
    drawer.querySelector("[data-role=save]").addEventListener("click", save);
    drawer.querySelector("[data-role=delete]").addEventListener("click", remove);
    drawer.querySelector("[data-role=rescan-confirm]").addEventListener("click", scanSelectedScript);
    drawer.querySelector("[data-role=rescan-cancel]").addEventListener("click", cancelPendingScript);
    drawer.querySelector("[data-role=rescan]").addEventListener("click", () => {
      const script = getSelectedScript();
      if (!script) {
        RAG.toast("请先选择脚本", "error");
        return;
      }
      if (
        drawer.querySelector("#cfg-params-editor").children.length &&
        !window.confirm("重新读取会替换当前参数定义，确定继续吗？")
      ) {
        return;
      }
      scanSelectedScript();
    });
    drawer.querySelector("[data-role=add-param]").addEventListener("click", () => {
      const row = paramRow({ type: "text" });
      drawer.querySelector("#cfg-params-editor").appendChild(row);
      openParamMore(row);
      renderParamSummary();
    });
    drawer.querySelector("#cfg-script").addEventListener("change", handleScriptChange);
    drawer.querySelector("#cfg-label").addEventListener("input", () => {
      nameAuto = false;
    });
    drawer.querySelector("#cfg-id").addEventListener("input", () => {
      idAuto = false;
    });
    drawer.querySelector("#cfg-desc").addEventListener("input", () => {
      descAuto = false;
    });

    document.addEventListener("keydown", (event) => {
      if (!modal || modal.classList.contains("hidden")) return;
      if (RAG.isFilePickerOpen && RAG.isFilePickerOpen()) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== "Tab") return;
      const fields = Array.from(
        drawer.querySelectorAll(
          'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'
        )
      ).filter((node) => node.offsetParent !== null);
      if (!fields.length) return;
      const first = fields[0];
      const last = fields[fields.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
    return drawer;
  }

  function getSelectedScript() {
    return drawer.querySelector("#cfg-script").value;
  }

  function findScript(path) {
    return (scripts || []).find((item) => item.path === path) || null;
  }

  function stageLabel(stage) {
    return STAGE_LABELS[stage] || stage || "语料准备";
  }

  function setStatus(message, kind) {
    const target = drawer.querySelector("[data-role=status]");
    target.textContent = message || "";
    target.className =
      "muted small config-footer-status" + (kind ? ` is-${kind}` : "");
  }

  function setScriptStatus(message, kind) {
    const target = drawer.querySelector("[data-role=script-status]");
    target.classList.remove("hidden");
    target.textContent = message || "";
    target.className = "config-script-status" + (kind ? ` is-${kind}` : "");
  }

  function updateScriptDoc() {
    const target = drawer.querySelector("[data-role=script-doc]");
    const selected = getSelectedScript();
    const found = findScript(selected);
    if (!selected) {
      target.innerHTML = '<span class="muted">选择后自动读取参数</span>';
      return;
    }
    target.innerHTML = `<code>${esc(selected)}</code>${
      found && found.doc ? `<span>${esc(found.doc)}</span>` : ""
    }`;
  }

  function updateSaveState() {
    const saveButton = drawer.querySelector("[data-role=save]");
    const script = getSelectedScript();
    const ready =
      Boolean(script) &&
      scanState.status === "ready" &&
      scanState.script === script &&
      drawer.querySelector("[data-role=rescan-note]").classList.contains("hidden");
    saveButton.disabled = saving || !ready;
    saveButton.textContent = saving
      ? current
        ? "保存中…"
        : "创建中…"
      : current
        ? "保存修改"
        : "创建任务";
  }

  function paramRow(param) {
    const p = param || {};
    const type = PARAM_FIELD_RULES[p.type] ? p.type : "text";
    const row = document.createElement("div");
    row.className = "param-row";
    row.dataset.type = type;
    const typeOptions = TYPE_OPTIONS.map(
      ([value, label]) =>
        `<option value="${value}"${type === value ? " selected" : ""}>${label}</option>`
    ).join("");
    row.innerHTML = `
      <div class="param-grid">
        <label class="field param-flag-field">
          <input data-p="flag" value="${esc(p.flag)}" placeholder="位置参数" aria-label="命令行参数"
            title="由脚本自动识别，不可在页面修改" readonly aria-readonly="true">
        </label>
        <label class="field param-label-field">
          <input data-p="label" value="${esc(p.label || p.name || "")}" placeholder="例如 股票代码" aria-label="参数显示名">
        </label>
        <label class="field param-type-field">
          <select data-p="type" aria-label="参数类型">${typeOptions}</select>
        </label>
        <div class="field param-dynamic-field" data-when="default">
          <div class="path-input-row">
            <input data-p="default" value="${esc(p.default)}" placeholder="默认值" aria-label="默认值">
            <button type="button" data-role="default-browse" class="hidden">选择…</button>
          </div>
        </div>
        <label class="field param-dynamic-field" data-when="values">
          <input data-p="values" value="${esc((p.values || []).join(","))}" placeholder="可选值，逗号分隔" aria-label="可选值">
        </label>
        <label class="field param-dynamic-field" data-when="range">
          <span class="param-range">
            <input data-p="min" type="number" value="${esc(num(p.min))}" placeholder="最小" aria-label="最小值">
            <span class="muted">至</span>
            <input data-p="max" type="number" value="${esc(num(p.max))}" placeholder="最大" aria-label="最大值">
          </span>
        </label>
        <label class="check param-required" data-when="required">
          <input type="checkbox" data-p="required"${p.required ? " checked" : ""}> 必填
        </label>
        <button type="button" class="param-more-toggle" data-role="more">更多</button>
        <button type="button" class="danger param-remove" data-remove>删除</button>
      </div>
      <div class="param-more hidden">
        <label class="field">
          <span>内部参数名 <span class="req">*</span></span>
          <input data-p="name" value="${esc(p.name)}" placeholder="codes">
        </label>
        <label class="check" data-when="repeat">
          <input type="checkbox" data-p="repeat"${p.repeat ? " checked" : ""}> 重复传参
        </label>
        <label class="field param-help-field">
          <span>参数说明</span>
          <input data-p="help" value="${esc(p.help)}" placeholder="运行时显示的提示（可选）">
        </label>
        <div class="param-hint" data-role="param-hint"></div>
        <div class="param-preview" data-role="param-preview"></div>
      </div>`;
    row.querySelector('[data-p="type"]').addEventListener("change", () => {
      syncParamRow(row);
      renderParamSummary();
    });
    row.querySelector('[data-role="default-browse"]').addEventListener("click", () => {
      chooseParamPath(
        row.querySelector('[data-p="default"]'),
        row.querySelector('[data-p="type"]').value
      );
    });
    row.querySelector("[data-role=more]").addEventListener("click", () => {
      const more = row.querySelector(".param-more");
      more.classList.toggle("hidden");
      row.querySelector("[data-role=more]").textContent = more.classList.contains("hidden")
        ? "更多"
        : "收起";
    });
    row.querySelector("[data-remove]").addEventListener("click", () => {
      row.remove();
      renderParamSummary();
    });
    row.addEventListener("input", (event) => {
      if (event.target.matches('[data-p="name"], [data-p="values"]')) {
        setParamHint(row, "");
      }
      updateParamPreview(row);
      renderParamSummary();
    });
    row.addEventListener("change", () => {
      updateParamPreview(row);
      renderParamSummary();
    });
    syncParamRow(row);
    return row;
  }

  function syncParamRow(row) {
    const type = row.querySelector('[data-p="type"]').value;
    const rule = PARAM_FIELD_RULES[type] || PARAM_FIELD_RULES.text;
    row.dataset.type = type;
    Object.keys(rule).forEach((key) => {
      row.querySelectorAll(`[data-when="${key}"]`).forEach((node) => {
        node.classList.toggle("hidden", !rule[key]);
      });
    });
    row.querySelectorAll('[data-p="min"], [data-p="max"]').forEach((input) => {
      input.step = type === "float" ? "any" : "1";
    });
    row.querySelector('[data-p="flag"]').placeholder =
      type === "bool" ? "--overwrite" : "位置参数（没有 --flag）";
    row.querySelector('[data-role="default-browse"]').classList.toggle(
      "hidden",
      type !== "file_path" && type !== "directory_path" && type !== "path"
    );
    row.querySelector('[data-p="default"]').placeholder =
      type === "file_path"
        ? "例如 corpus/report.pdf"
        : type === "directory_path"
          ? "例如 corpus/annual_reports"
          : type === "path"
            ? "例如 corpus/01_raw/annual_reports"
            : "";
    setParamHint(row, "");
    updateParamPreview(row);
  }

  function openParamMore(row) {
    row.querySelector(".param-more").classList.remove("hidden");
    row.querySelector("[data-role=more]").textContent = "收起";
  }

  function chooseParamPath(input, type) {
    const directory = type === "directory_path";
    const anyPath = type === "path";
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
  }

  function updateParamPreview(row) {
    const target = row.querySelector("[data-role=param-preview]");
    const type = row.querySelector('[data-p="type"]').value;
    const flag = row.querySelector('[data-p="flag"]').value.trim();
    const repeat = row.querySelector('[data-p="repeat"]').checked;
    const rule = PARAM_FIELD_RULES[type] || PARAM_FIELD_RULES.text;
    let sample = "";
    if (type === "bool") {
      sample = flag || "（缺少命令行参数）";
    } else if (type === "codes") {
      if (!flag) {
        sample = "600519 000001（位置参数）";
      } else if (rule.repeat && repeat) {
        sample = `${flag} 600519 ${flag} 000001`;
      } else {
        sample = `${flag} 600519,000001`;
      }
    } else if (flag) {
      sample = `${flag} 值`;
    } else {
      sample = "值（位置参数）";
    }
    target.textContent = `命令行拼接为：${sample}`;
    target.classList.toggle("is-bare", type === "bool" && !flag);
  }

  function setParamHint(row, message) {
    const target = row.querySelector("[data-role=param-hint]");
    const type = row.querySelector('[data-p="type"]').value;
    const text = message || PARAM_HINTS[type] || "";
    target.textContent = text;
    target.classList.toggle("error", Boolean(message));
    if (message) openParamMore(row);
  }

  function checkParams() {
    let first = null;
    const seen = new Set();
    drawer.querySelectorAll("#cfg-params-editor .param-row").forEach((row) => {
      const nameInput = row.querySelector('[data-p="name"]');
      const name = nameInput.value.trim();
      setParamHint(row, "");
      if (!name) {
        const message = "参数需要一个内部名称";
        setParamHint(row, message);
        first = first || { row, field: nameInput, message };
        return;
      }
      const type = row.querySelector('[data-p="type"]').value;
      const valuesInput = row.querySelector('[data-p="values"]');
      if (type === "enum" && !valuesInput.value.trim()) {
        const message = `${name} 是枚举类型，需要填写可选值`;
        setParamHint(row, message);
        first = first || { row, field: valuesInput, message };
        return;
      }
      const flag = row.querySelector('[data-p="flag"]').value.trim();
      if (type === "bool" && !flag) {
        const message = `${name} 是开关参数，需要填写命令行参数`;
        setParamHint(row, message);
        first = first || {
          row,
          field: row.querySelector('[data-p="flag"]'),
          message,
        };
        return;
      }
      const min = row.querySelector('[data-p="min"]').value.trim();
      const max = row.querySelector('[data-p="max"]').value.trim();
      if (min !== "" && max !== "" && Number(min) > Number(max)) {
        const message = `${name} 的最小值不能大于最大值`;
        setParamHint(row, message);
        first = first || {
          row,
          field: row.querySelector('[data-p="min"]'),
          message,
        };
        return;
      }
      if (seen.has(name)) {
        const message = `参数名 ${name} 重复了，只会保留最后一个`;
        setParamHint(row, message);
        first = first || { row, field: nameInput, message };
        return;
      }
      seen.add(name);
    });
    return first;
  }

  function readParams() {
    const out = [];
    drawer.querySelectorAll("#cfg-params-editor .param-row").forEach((row) => {
      const field = (key) => row.querySelector(`[data-p="${key}"]`);
      const name = field("name").value.trim();
      if (!name) return;
      const type = field("type").value;
      const rule = PARAM_FIELD_RULES[type] || PARAM_FIELD_RULES.text;
      const param = {
        name,
        label: field("label").value.trim(),
        type,
        flag: field("flag").value.trim(),
        required: rule.required && field("required").checked,
        repeat: rule.repeat && field("repeat").checked,
      };
      if (rule.values) {
        param.values = field("values")
          .value.split(/[,，]/)
          .map((item) => item.trim())
          .filter(Boolean);
      }
      if (rule.range) {
        const min = field("min").value.trim();
        const max = field("max").value.trim();
        param.min = min === "" ? null : Number(min);
        param.max = max === "" ? null : Number(max);
      }
      const fallback = rule.default ? field("default").value.trim() : "";
      if (fallback) param.default = fallback;
      param.help = field("help").value.trim();
      out.push(param);
    });
    return out;
  }

  function paramDefaultText(param) {
    if (param.type === "bool") return "默认关闭";
    if (param.default !== undefined && param.default !== null && param.default !== "") {
      return `默认：${param.default}`;
    }
    return "执行时填写";
  }

  function paramSummaryHelp(param) {
    if (param.help) return param.help;
    if (param.type === "enum" && (param.values || []).length) {
      return `可选：${param.values.join(" / ")}`;
    }
    if ((param.type === "int" || param.type === "float") && param.min !== null && param.max !== null) {
      return `范围：${param.min} 至 ${param.max}`;
    }
    return PARAM_SUMMARY_HINTS[param.type] || "";
  }

  function renderParamSummary() {
    if (!drawer) return;
    const target = drawer.querySelector("[data-role=param-summary]");
    const params = readParams();
    const count = drawer.querySelector("[data-role=param-count]");
    count.textContent = params.length ? `${params.length} 项` : "无参数";
    if (!params.length) {
      const message =
        scanState.status === "loading"
          ? "正在读取脚本参数…"
          : getSelectedScript()
            ? "这个脚本没有可配置参数。"
            : "选择脚本后，这里会列出执行时需要填写的参数。";
      target.innerHTML = `<div class="config-empty">${esc(message)}</div>`;
      return;
    }
    target.innerHTML = params
      .map((param) => {
        const label = param.label || humanizeName(param.name);
        const help = paramSummaryHelp(param);
        return `<div class="param-summary-row" title="${esc(help)}">
          <div class="param-summary-name">
            <span>${esc(label)}</span>
            ${param.required ? '<span class="param-required-badge">必填</span>' : ""}
          </div>
          <span class="param-type-badge">${esc(TYPE_LABEL[param.type] || param.type)}</span>
          <span class="param-summary-default">${esc(paramDefaultText(param))}</span>
          <span class="param-summary-help">${esc(help)}</span>
        </div>`;
      })
      .join("");
  }

  function normalizeScannedParams(params, script) {
    const related = [...(options.tasks || []), current].filter(
      (task) => task && task.kind === "script" && (task.command || [])[0] === script
    );
    const known = new Map();
    related.forEach((task) => {
      (task.params || []).forEach((param) => {
        known.set(param.name, param);
        if (param.flag) known.set(param.flag, param);
      });
    });
    return (params || []).map((raw) => {
      const param = { ...raw, values: [...(raw.values || [])] };
      const borrowed = known.get(param.name) || (param.flag ? known.get(param.flag) : null);
      let label = borrowed && borrowed.label ? borrowed.label : "";
      if (!label && param.label && param.label !== param.name) label = param.label;
      if (!label) {
        const help = String(param.help || "").trim();
        label = help ? help.split(/[，,。；;]/)[0].trim() : humanizeName(param.name);
      }
      param.label = label || param.name;
      return param;
    });
  }

  function replaceParams(params) {
    const list = drawer.querySelector("#cfg-params-editor");
    list.innerHTML = "";
    (params || []).forEach((param) => list.appendChild(paramRow(param)));
    renderParamSummary();
  }

  function uniqueTaskId(script) {
    const used = new Set((options.tasks || []).map((task) => task.id));
    const stem = scriptStem(script)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
    const base = stem || "task";
    if (!used.has(base)) return base;
    let index = 2;
    while (used.has(`${base}_${index}`)) index += 1;
    return `${base}_${index}`;
  }

  function autoFillFromScan(data, script) {
    if (current) return;
    const fallbackName = conciseTaskName(
      data && data.doc,
      humanizeName(scriptStem(script)) || scriptStem(script) || "新建任务"
    );
    if (nameAuto) drawer.querySelector("#cfg-label").value = fallbackName;
    if (descAuto) drawer.querySelector("#cfg-desc").value = (data && data.doc) || "";
    if (idAuto) drawer.querySelector("#cfg-id").value = uniqueTaskId(script);
  }

  function renderScanWarning(warnings) {
    const items = warnings || [];
    const target = drawer.querySelector("[data-role=scan-warning]");
    const badge = drawer.querySelector("[data-role=warning-count]");
    if (!items.length) {
      target.innerHTML = "";
      target.classList.add("hidden");
      badge.textContent = "";
      badge.classList.add("hidden");
      return;
    }
    target.className = "config-scan-warning";
    target.innerHTML = `<span>有 ${items.length} 项参数需要确认。</span>
      <button type="button" data-role="open-advanced">查看高级设置</button>`;
    target.querySelector("[data-role=open-advanced]").addEventListener("click", () => {
      const advanced = drawer.querySelector("#cfg-advanced");
      advanced.open = true;
      drawer.querySelector("#cfg-params-editor").scrollIntoView({
        behavior: "smooth",
        block: "nearest",
      });
    });
    badge.textContent = `${items.length} 项待确认`;
    badge.classList.remove("hidden");
  }

  async function scanSelectedScript() {
    const script = getSelectedScript();
    if (!script) return;
    const token = ++scanToken;
    scanState = { script, status: "loading", warnings: [] };
    drawer.querySelector("[data-role=rescan-note]").classList.add("hidden");
    drawer.querySelector("[data-role=script-status]").classList.add("hidden");
    setScriptStatus("正在读取参数…", "loading");
    setStatus("正在读取脚本参数");
    renderScanWarning([]);
    renderParamSummary();
    updateSaveState();
    try {
      const data = await RAG.post("/api/scripts/inspect", { script });
      if (token !== scanToken || getSelectedScript() !== script) return;
      const params = normalizeScannedParams(data.params, script);
      replaceParams(params);
      scanState = {
        script,
        status: "ready",
        warnings: data.warnings || [],
      };
      autoFillFromScan(data, script);
      renderScanWarning(scanState.warnings);
      renderParamSummary();
      setScriptStatus(
        params.length
          ? `已读取 ${params.length} 个参数`
          : "脚本没有可配置参数",
        scanState.warnings.length ? "warning" : "ok"
      );
      setStatus("");
      updateSaveState();
    } catch (err) {
      if (token !== scanToken) return;
      scanState = { script, status: "error", warnings: [] };
      setScriptStatus(err.message, "error");
      setStatus("脚本参数读取失败", "error");
      renderParamSummary();
      updateSaveState();
    }
  }

  function handleScriptChange() {
    const script = getSelectedScript();
    updateScriptDoc();
    drawer.querySelector("[data-role=rescan-note]").classList.add("hidden");
    renderScanWarning([]);
    if (!script) {
      scanToken += 1;
      scanState = { script: "", status: "idle", warnings: [] };
      setScriptStatus("");
      if (!current) replaceParams([]);
      renderParamSummary();
      updateSaveState();
      return;
    }
    if (current && script === originalScript) {
      scanToken += 1;
      scanState = { script, status: "ready", warnings: [] };
      setScriptStatus("使用已保存的参数设置", "ok");
      renderParamSummary();
      updateSaveState();
      return;
    }
    if (current) {
      scanToken += 1;
      scanState = { script, status: "pending", warnings: [] };
      setScriptStatus("脚本已变更，需要重新读取参数", "warning");
      drawer.querySelector("[data-role=rescan-note]").classList.remove("hidden");
      renderParamSummary();
      updateSaveState();
      return;
    }
    scanSelectedScript();
  }

  function cancelPendingScript() {
    if (!current) return;
    drawer.querySelector("#cfg-script").value = originalScript;
    updateScriptDoc();
    drawer.querySelector("[data-role=rescan-note]").classList.add("hidden");
    scanToken += 1;
    scanState = originalScript
      ? { script: originalScript, status: "ready", warnings: [] }
      : { script: "", status: "idle", warnings: [] };
    setScriptStatus(originalScript ? "已恢复原脚本和参数设置" : "", originalScript ? "ok" : "");
    renderParamSummary();
    updateSaveState();
  }

  function populateScripts(items, selected) {
    const select = drawer.querySelector("#cfg-script");
    const known = new Set((items || []).map((item) => item.path));
    const extra =
      selected && !known.has(selected)
        ? `<option value="${esc(selected)}">${esc(scriptStem(selected) || selected)}（配置中的脚本）</option>`
        : "";
    select.innerHTML =
      `<option value="">选择脚本…</option>${extra}` +
      (items || [])
        .map((item) => {
          const name = item.name || scriptStem(item.path) || item.path;
          const detail = item.doc || item.path;
          return `<option value="${esc(item.path)}"${
            item.path === selected ? " selected" : ""
          }>${esc(name)} · ${esc(detail)}</option>`;
        })
        .join("");
    if (selected) select.value = selected;
    updateScriptDoc();
  }

  function populateRequires(taskId, tasks) {
    const box = drawer.querySelector("#cfg-requires");
    const items = (tasks || []).filter(
      (task) => task.builtin !== "upload" && task.id !== taskId
    );
    if (!items.length) {
      box.innerHTML = '<span class="muted small">没有其他任务</span>';
      return;
    }
    box.innerHTML = items
      .map(
        (task) =>
          `<label class="check"><input type="checkbox" value="${esc(task.id)}"> ${esc(
            task.label || task.id
          )}</label>`
      )
      .join("");
  }

  function fill(task) {
    current = task || null;
    saving = false;
    scanToken += 1;
    nameAuto = !task;
    idAuto = !task;
    descAuto = !task;
    originalScript =
      task && task.command && task.command.length ? task.command[0] || "" : "";
    workingStage = task ? task.stage || "prepare" : options.stage || "prepare";

    drawer.querySelector("[data-role=title]").textContent = task
      ? `编辑任务 · ${task.label || task.id}`
      : "新建任务";
    drawer.querySelector("[data-role=stage]").textContent = stageLabel(workingStage);
    drawer.querySelector("[data-role=rescan-note]").classList.add("hidden");
    drawer.querySelector("#cfg-advanced").open = false;
    setStatus("");
    renderScanWarning([]);

    const idInput = drawer.querySelector("#cfg-id");
    idInput.value = task ? task.id : "";
    idInput.disabled = Boolean(task);
    drawer.querySelector("#cfg-label").value = task ? task.label || "" : "";
    drawer.querySelector("#cfg-desc").value = task ? task.description || "" : "";
    drawer.querySelector("#cfg-args").value = task ? (task.args || []).join(" ") : "";
    drawer.querySelector("#cfg-inputs").value = task ? (task.inputs || []).join("\n") : "";
    drawer.querySelector("#cfg-outputs").value = task ? (task.outputs || []).join("\n") : "";
    drawer.querySelector("#cfg-input-extensions").value = task
      ? (task.input_extensions || []).join(",")
      : "";
    drawer.querySelector("#cfg-dedupe-inputs").checked = Boolean(
      task && task.dedupe_inputs
    );

    populateScripts(scripts || [], originalScript);
    drawer.querySelector("#cfg-params-editor").innerHTML = "";
    (task && task.params ? task.params : []).forEach((param) => {
      drawer.querySelector("#cfg-params-editor").appendChild(paramRow(param));
    });
    populateRequires(task ? task.id : null, options.tasks || []);
    if (task && task.requires) {
      const wanted = new Set(task.requires);
      drawer.querySelectorAll("#cfg-requires input[type=checkbox]").forEach((input) => {
        input.checked = wanted.has(input.value);
      });
    }

    scanState = originalScript
      ? { script: originalScript, status: "ready", warnings: [] }
      : { script: "", status: "idle", warnings: [] };
    setScriptStatus(originalScript ? "使用已保存的参数设置" : "", "");
    renderParamSummary();

    const deleteButton = drawer.querySelector("[data-role=delete]");
    deleteButton.hidden = !(task && task.source === "local");
    updateSaveState();
  }

  function close() {
    if (!modal) return;
    scanToken += 1;
    modal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    current = null;
    saving = false;
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
    lastFocus = null;
  }

  async function save() {
    const script = getSelectedScript();
    if (!script) {
      RAG.toast("请选择脚本", "error");
      drawer.querySelector("#cfg-script").focus();
      return;
    }
    if (scanState.status !== "ready" || scanState.script !== script) {
      RAG.toast("请等待脚本参数读取完成，或先重新读取参数", "error");
      return;
    }
    const labelInput = drawer.querySelector("#cfg-label");
    const idInput = drawer.querySelector("#cfg-id");
    let taskId = idInput.value.trim();
    if (!taskId) {
      taskId = uniqueTaskId(script);
      idInput.value = taskId;
    }
    const label = labelInput.value.trim() || humanizeName(scriptStem(script)) || scriptStem(script);
    const duplicate = (options.tasks || []).find(
      (task) => task.id === taskId && (!current || task.id !== current.id)
    );
    if (duplicate) {
      drawer.querySelector("#cfg-advanced").open = true;
      idInput.focus();
      RAG.toast(`任务 ID ${taskId} 已存在，请在高级设置中换一个`, "error");
      return;
    }

    const bad = checkParams();
    if (bad) {
      RAG.toast(bad.message, "error");
      bad.field.focus();
      return;
    }

    const payload = {
      id: taskId,
      label,
      stage: workingStage,
      description: drawer.querySelector("#cfg-desc").value.trim(),
      script,
      args: drawer
        .querySelector("#cfg-args")
        .value.split(/\s+/)
        .map((item) => item.trim())
        .filter(Boolean),
      params: readParams(),
      inputs: drawer
        .querySelector("#cfg-inputs")
        .value.split(/\r?\n/)
        .map((item) => item.trim())
        .filter(Boolean),
      outputs: drawer
        .querySelector("#cfg-outputs")
        .value.split(/\r?\n/)
        .map((item) => item.trim())
        .filter(Boolean),
      input_extensions: drawer
        .querySelector("#cfg-input-extensions")
        .value.split(/[,，\s]+/)
        .map((item) => item.trim())
        .filter(Boolean),
      dedupe_inputs: drawer.querySelector("#cfg-dedupe-inputs").checked,
      requires: Array.from(
        drawer.querySelectorAll("#cfg-requires input[type=checkbox]:checked")
      ).map((input) => input.value),
    };

    saving = true;
    setStatus(current ? "正在保存修改" : "正在创建任务");
    updateSaveState();
    try {
      const task = current
        ? await RAG.put(`/api/tasks/${encodeURIComponent(current.id)}`, payload)
        : await RAG.post("/api/tasks", payload);
      saving = false;
      setStatus("");
      RAG.toast(current ? "任务已保存" : "任务已创建", "info");
      RAG.invalidatePipeline();
      RAG.loadFlowBar(true);
      close();
      if (options.onSaved) options.onSaved(task);
    } catch (err) {
      saving = false;
      setStatus(err.message, "error");
      RAG.toast(err.message, "error");
      updateSaveState();
    }
  }

  async function remove() {
    if (!current) return;
    if (!window.confirm(`删除本地任务 ${current.label || current.id}？`)) return;
    setStatus("正在删除任务");
    try {
      await RAG.del(`/api/tasks/${encodeURIComponent(current.id)}`);
      setStatus("");
      RAG.toast("已删除", "info");
      RAG.invalidatePipeline();
      RAG.loadFlowBar(true);
      close();
      if (options.onSaved) options.onSaved(null);
    } catch (err) {
      setStatus(err.message, "error");
      RAG.toast(err.message, "error");
    }
  }

  /** 打开配置面板（居中弹窗）。opts: { stage, tasks, onSaved } */
  RAG.openTaskConfig = async function (task, opts) {
    options = opts || {};
    ensurePanel();
    lastFocus = document.activeElement;
    modal.classList.remove("hidden");
    document.body.classList.add("modal-open");
    try {
      scripts = await loadScripts();
    } catch (_err) {
      scripts = scripts || [];
    }
    if (!options.tasks) {
      try {
        const data = await RAG.get("/api/tasks");
        options.tasks = data.tasks || [];
      } catch (_err) {
        options.tasks = [];
      }
    }
    fill(task);
    drawer.querySelector("#cfg-script").focus();
  };

  // 页面脚本没能接上按钮时（旧缓存、脚本报错），至少让入口可用并给出提示。
  window.addEventListener("load", () => {
    document.querySelectorAll("#new-task:not([data-bound])").forEach((button) => {
      button.dataset.bound = "1";
      button.addEventListener("click", () => {
        if (typeof RAG.openTaskConfig !== "function") {
          RAG.toast("页面脚本没加载完整，请按 Ctrl+F5 强制刷新", "error");
          return;
        }
        RAG.openTaskConfig(null, { stage: button.dataset.stage || "prepare" });
      });
    });
  });
})();
