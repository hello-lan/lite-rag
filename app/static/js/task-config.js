/* 任务配置面板：新建/编辑 tasks.local.yaml 里的脚本任务，参数可扫描脚本预填。 */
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
  ];

  // 每种类型只需要其中一部分字段：无关的字段直接隐藏，免得填了却不生效。
  // values 只有枚举用；range（min/max）只有数字用；repeat 只有代码列表用。
  const PARAM_FIELD_RULES = {
    text: { values: false, range: false, default: true, required: true, repeat: false },
    int: { values: false, range: true, default: true, required: true, repeat: false },
    float: { values: false, range: true, default: true, required: true, repeat: false },
    bool: { values: false, range: false, default: false, required: false, repeat: false },
    codes: { values: false, range: false, default: true, required: true, repeat: true },
    enum: { values: true, range: false, default: true, required: true, repeat: false },
  };

  const PARAM_HINTS = {
    text: "",
    int: "min / max 留空表示不限。",
    float: "min / max 留空表示不限，可以填小数。",
    bool: "布尔开关不接取值，勾选后只把命令行参数原样加进去。",
    codes: "多个值用逗号分隔；勾选「重复传参」会为每个值各加一次命令行参数。",
    enum: "枚举值必填，运行时校验取值必须在列表里。",
  };

  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);
  const num = (value) => (value === null || value === undefined ? "" : value);

  let scripts = null;
  // drawer 指向面板本体（.config-panel），modal 是它外面的遮罩容器。
  let drawer = null;
  let modal = null;
  let lastFocus = null;
  let current = null;
  let options = {};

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
    // 只有点在面板外面才关闭，避免拖拽选文字时误关。
    modal.addEventListener("mousedown", (event) => {
      if (event.target === modal) close();
    });
    document.body.appendChild(modal);

    drawer = document.createElement("div");
    drawer.className = "config-panel";
    drawer.innerHTML = `
      <div class="config-head">
        <span class="config-title" data-role="title">新建任务</span>
        <span class="spacer"></span>
        <button type="button" data-role="close">关闭</button>
      </div>
      <div class="config-body">
        <section class="config-section">
          <h3>基本信息</h3>
          <div class="form-grid">
            <div class="field">
              <label for="cfg-id">任务 id <span class="req">*</span></label>
              <input id="cfg-id" type="text" placeholder="例如 split_research">
              <div class="muted small">命令行用它：<span class="mono">python main.py task run &lt;id&gt;</span></div>
            </div>
            <div class="field">
              <label for="cfg-label">名称</label>
              <input id="cfg-label" type="text" placeholder="显示在任务卡片上">
            </div>
            <div class="field">
              <label for="cfg-stage">阶段</label>
              <input id="cfg-stage" type="text" list="cfg-stage-list" placeholder="prepare">
              <datalist id="cfg-stage-list"></datalist>
            </div>
            <div class="field full">
              <label for="cfg-desc">说明</label>
              <textarea id="cfg-desc" rows="2" placeholder="这条任务做什么（可选）"></textarea>
            </div>
          </div>
        </section>

        <section class="config-section">
          <div class="config-section-head">
            <h3>脚本</h3>
            <button type="button" data-role="scan">扫描参数并预填</button>
          </div>
          <div class="field">
            <label for="cfg-script">脚本 <span class="req">*</span></label>
            <select id="cfg-script"></select>
            <div class="muted small" data-role="script-doc"></div>
          </div>
          <div class="field">
            <label for="cfg-args">固定参数</label>
            <input id="cfg-args" type="text" placeholder="空格分隔，例如 --type annual">
            <div class="muted small">写在脚本名之后、参数表单之前。</div>
          </div>
        </section>

        <section class="config-section">
          <div class="config-section-head">
            <h3>参数</h3>
            <button type="button" data-role="add-param">添加参数</button>
          </div>
          <div id="cfg-params" class="param-list"></div>
          <div class="muted small" id="cfg-param-hint"></div>
        </section>

        <section class="config-section">
          <h3>输入与产出</h3>
          <div class="form-grid">
            <div class="field">
              <label for="cfg-inputs">输入（glob，每行一个）</label>
              <textarea id="cfg-inputs" rows="3" placeholder="corpus/01_raw/annual_reports/**/*.pdf"></textarea>
            </div>
            <div class="field">
              <label for="cfg-outputs">产出（glob，每行一个）</label>
              <textarea id="cfg-outputs" rows="3" placeholder="corpus/03_splited/annual_reports/**/*.json"></textarea>
            </div>
          </div>
          <div class="field">
            <label>依赖任务</label>
            <div id="cfg-requires" class="check-list"></div>
          </div>
        </section>
      </div>
      <div class="config-foot">
        <span class="muted small" data-role="status"></span>
        <span class="spacer"></span>
        <button type="button" class="danger" data-role="delete" hidden>删除</button>
        <button type="button" class="primary" data-role="save">保存</button>
      </div>`;
    modal.appendChild(drawer);

    drawer.querySelector("[data-role=close]").addEventListener("click", close);
    drawer.querySelector("[data-role=save]").addEventListener("click", save);
    drawer.querySelector("[data-role=scan]").addEventListener("click", scan);
    drawer.querySelector("[data-role=delete]").addEventListener("click", remove);
    drawer.querySelector("[data-role=add-param]").addEventListener("click", () => {
      drawer.querySelector("#cfg-params").appendChild(paramRow({}));
    });
    drawer.querySelector("#cfg-script").addEventListener("change", updateScriptDoc);
    document.addEventListener("keydown", (event) => {
      if (!modal || modal.classList.contains("hidden")) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== "Tab") return;
      // 焦点圈在面板里，避免 Tab 跑到背后的页面上。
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

  function paramRow(param) {
    const p = param || {};
    const type = PARAM_FIELD_RULES[p.type] ? p.type : "text";
    const row = document.createElement("div");
    row.className = "param-row";
    const typeOptions = TYPE_OPTIONS.map(
      ([value, label]) =>
        `<option value="${value}"${type === value ? " selected" : ""}>${label}</option>`
    ).join("");
    // data-when 与 PARAM_FIELD_RULES 的键对应，syncParamRow 按类型显示/隐藏。
    row.innerHTML = `
      <div class="param-grid">
        <label class="field"><span>参数名</span><input data-p="name" value="${esc(p.name)}" placeholder="codes"></label>
        <label class="field"><span>类型</span><select data-p="type">${typeOptions}</select></label>
        <label class="field"><span>显示名</span><input data-p="label" value="${esc(p.label)}" placeholder="股票代码"></label>
        <label class="field"><span>命令行参数 <span class="muted">(flag)</span></span><input data-p="flag" value="${esc(p.flag)}" placeholder="--code"></label>
        <label class="field" data-when="default"><span>默认值</span><input data-p="default" value="${esc(p.default)}"></label>
        <label class="field" data-when="values"><span>枚举值 <span class="req">*</span></span><input data-p="values" value="${esc((p.values || []).join(","))}" placeholder="逗号分隔"></label>
        <label class="field" data-when="range"><span>min</span><input data-p="min" type="number" value="${esc(num(p.min))}"></label>
        <label class="field" data-when="range"><span>max</span><input data-p="max" type="number" value="${esc(num(p.max))}"></label>
      </div>
      <div class="param-foot">
        <label class="check" data-when="required"><input type="checkbox" data-p="required"${p.required ? " checked" : ""}> 必填</label>
        <label class="check" data-when="repeat"><input type="checkbox" data-p="repeat"${p.repeat ? " checked" : ""}> 重复传参</label>
        <input class="param-help" data-p="help" value="${esc(p.help)}" placeholder="说明（可选）">
        <button type="button" class="danger" data-remove>删除</button>
      </div>
      <div class="param-hint" data-role="param-hint"></div>
      <div class="param-preview" data-role="param-preview"></div>`;
    row.querySelector('[data-p="type"]').addEventListener("change", () => syncParamRow(row));
    row.querySelector('[data-p="values"]').addEventListener("input", () => setParamHint(row, ""));
    row.querySelector('[data-p="flag"]').addEventListener("input", () => updateParamPreview(row));
    row.querySelector('[data-p="repeat"]').addEventListener("change", () => updateParamPreview(row));
    row.querySelector("[data-remove]").addEventListener("click", () => row.remove());
    syncParamRow(row);
    return row;
  }

  /** 按当前类型收拢字段：无关的隐藏，并给一行说明。 */
  function syncParamRow(row) {
    const type = row.querySelector('[data-p="type"]').value;
    const rule = PARAM_FIELD_RULES[type] || PARAM_FIELD_RULES.text;
    Object.keys(rule).forEach((key) => {
      row.querySelectorAll(`[data-when="${key}"]`).forEach((node) => {
        node.classList.toggle("hidden", !rule[key]);
      });
    });
    // 整数不让填小数，数字类型才开放 min/max。
    row.querySelectorAll('[data-p="min"], [data-p="max"]').forEach((input) => {
      input.step = type === "float" ? "any" : "1";
    });
    row.querySelector('[data-p="flag"]').placeholder =
      type === "bool" ? "--overwrite" : "--code（留空＝位置参数）";
    setParamHint(row, "");
    updateParamPreview(row);
  }

  /**
   * 把「类型 + 命令行参数」翻译成实际拼出来的 argv 片段。
   * 类型决定值怎么带，命令行参数决定开关叫什么，两者是两件事，这里直接演示。
   */
  function updateParamPreview(row) {
    const target = row.querySelector("[data-role=param-preview]");
    const type = row.querySelector('[data-p="type"]').value;
    const flag = row.querySelector('[data-p="flag"]').value.trim();
    const repeat = row.querySelector('[data-p="repeat"]').checked;
    const rule = PARAM_FIELD_RULES[type] || PARAM_FIELD_RULES.text;
    let sample = "";
    if (type === "bool") {
      sample = flag || "（没填命令行参数）";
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
    target.textContent = `命令里拼接为：${sample}`;
    target.classList.toggle("is-bare", type === "bool" && !flag);
  }

  function setParamHint(row, message) {
    const target = row.querySelector("[data-role=param-hint]");
    const type = row.querySelector('[data-p="type"]').value;
    const text = message || PARAM_HINTS[type] || "";
    target.textContent = text;
    target.classList.toggle("error", Boolean(message));
  }

  /** 保存前的行内校验；返回第一处问题（含要聚焦的输入框），没问题返回 null。 */
  function checkParams() {
    let first = null;
    const seen = new Set();
    drawer.querySelectorAll(".param-row").forEach((row) => {
      const nameInput = row.querySelector('[data-p="name"]');
      const name = nameInput.value.trim();
      setParamHint(row, "");
      if (!name) return;
      const type = row.querySelector('[data-p="type"]').value;
      const valuesInput = row.querySelector('[data-p="values"]');
      if (type === "enum" && !valuesInput.value.trim()) {
        const message = `${name} 是枚举类型，需要填枚举值`;
        setParamHint(row, message);
        first = first || { row, field: valuesInput, message };
        return;
      }
      if (seen.has(name)) {
        const message = `参数名 ${name} 重复了，只会保留一个`;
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
    drawer.querySelectorAll(".param-row").forEach((row) => {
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

  function populateStages(stages) {
    const list = drawer.querySelector("#cfg-stage-list");
    list.innerHTML = (stages || [])
      .map((stage) => `<option value="${esc(stage)}"></option>`)
      .join("");
  }

  function populateScripts(items, selected) {
    const select = drawer.querySelector("#cfg-script");
    const known = new Set((items || []).map((item) => item.path));
    const extra =
      selected && !known.has(selected)
        ? `<option value="${esc(selected)}">${esc(selected)}（不在 scripts 目录）</option>`
        : "";
    select.innerHTML =
      `<option value="">选择脚本…</option>${extra}` +
      (items || [])
        .map(
          (item) =>
            `<option value="${esc(item.path)}"${item.path === selected ? " selected" : ""}>${
              esc(item.path) + (item.doc ? " · " + esc(item.doc) : "")
            }</option>`
        )
        .join("");
    if (selected) select.value = selected;
    updateScriptDoc();
  }

  function updateScriptDoc() {
    const select = drawer.querySelector("#cfg-script");
    const target = drawer.querySelector("[data-role=script-doc]");
    const found = (scripts || []).find((item) => item.path === select.value);
    target.textContent = found && found.doc ? found.doc : "";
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
    const title = drawer.querySelector("[data-role=title]");
    title.textContent = task ? `编辑任务 · ${task.label || task.id}` : "新建任务";

    const idInput = drawer.querySelector("#cfg-id");
    idInput.value = task ? task.id : "";
    idInput.disabled = Boolean(task);
    drawer.querySelector("#cfg-label").value = task ? task.label || "" : "";
    drawer.querySelector("#cfg-stage").value = task ? task.stage || "prepare" : options.stage || "prepare";
    drawer.querySelector("#cfg-desc").value = task ? task.description || "" : "";
    drawer.querySelector("#cfg-args").value = task ? (task.args || []).join(" ") : "";

    const selected = task && task.command && task.command.length ? task.command[0] : "";
    populateScripts(scripts || [], selected);

    const list = drawer.querySelector("#cfg-params");
    list.innerHTML = "";
    (task && task.params ? task.params : []).forEach((param) => list.appendChild(paramRow(param)));
    drawer.querySelector("#cfg-param-hint").textContent = "";
    drawer.querySelector("[data-role=status]").textContent = "";

    drawer.querySelector("#cfg-inputs").value = task ? (task.inputs || []).join("\n") : "";
    drawer.querySelector("#cfg-outputs").value = task ? (task.outputs || []).join("\n") : "";

    populateRequires(task ? task.id : null, options.tasks || []);
    if (task && task.requires) {
      const wanted = new Set(task.requires);
      drawer.querySelectorAll("#cfg-requires input[type=checkbox]").forEach((input) => {
        input.checked = wanted.has(input.value);
      });
    }

    const del = drawer.querySelector("[data-role=delete]");
    del.hidden = !(task && task.source === "local");
    const save = drawer.querySelector("[data-role=save]");
    save.disabled = false;
    save.textContent = "保存";
  }

  function close() {
    if (!modal) return;
    modal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    current = null;
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
    lastFocus = null;
  }

  async function scan() {
    const status = drawer.querySelector("[data-role=status]");
    const script = drawer.querySelector("#cfg-script").value;
    if (!script) {
      RAG.toast("先选择一个脚本", "error");
      return;
    }
    status.textContent = "扫描中…";
    try {
      const data = await RAG.post("/api/scripts/inspect", { script });
      const existing = new Set(readParams().map((item) => item.name));
      const added = [];
      (data.params || []).forEach((param) => {
        if (existing.has(param.name)) return;
        drawer.querySelector("#cfg-params").appendChild(paramRow(param));
        added.push(param.name);
      });
      status.textContent = added.length
        ? `已预填 ${added.length} 个参数`
        : "没有新的可预填参数";
      const hints = (data.warnings || []).slice();
      if (added.length) hints.push(`预填：${added.join("、")}`);
      drawer.querySelector("#cfg-param-hint").textContent = hints.join("；");
    } catch (err) {
      status.textContent = err.message;
      RAG.toast(err.message, "error");
    }
  }

  async function save() {
    const status = drawer.querySelector("[data-role=status]");
    const button = drawer.querySelector("[data-role=save]");
    const payload = {
      id: drawer.querySelector("#cfg-id").value.trim(),
      label: drawer.querySelector("#cfg-label").value.trim(),
      stage: drawer.querySelector("#cfg-stage").value.trim() || "prepare",
      description: drawer.querySelector("#cfg-desc").value.trim(),
      script: drawer.querySelector("#cfg-script").value,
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
      requires: Array.from(
        drawer.querySelectorAll("#cfg-requires input[type=checkbox]:checked")
      ).map((input) => input.value),
    };
    if (!payload.id) {
      RAG.toast("任务 id 不能为空", "error");
      return;
    }
    if (!payload.script) {
      RAG.toast("请选择脚本", "error");
      return;
    }

    const bad = checkParams();
    if (bad) {
      RAG.toast(bad.message, "error");
      bad.field.focus();
      return;
    }

    button.disabled = true;
    status.textContent = "保存中…";
    try {
      const task = current
        ? await RAG.put(`/api/tasks/${encodeURIComponent(current.id)}`, payload)
        : await RAG.post("/api/tasks", payload);
      status.textContent = "";
      RAG.toast(current ? "任务已保存" : "任务已创建", "info");
      RAG.invalidatePipeline();
      RAG.loadFlowBar(true);
      close();
      if (options.onSaved) options.onSaved(task);
    } catch (err) {
      status.textContent = err.message;
      RAG.toast(err.message, "error");
      button.disabled = false;
    }
  }

  async function remove() {
    if (!current) return;
    if (!window.confirm(`删除本地任务 ${current.label || current.id}？`)) return;
    const status = drawer.querySelector("[data-role=status]");
    try {
      await RAG.del(`/api/tasks/${encodeURIComponent(current.id)}`);
      RAG.toast("已删除", "info");
      RAG.invalidatePipeline();
      RAG.loadFlowBar(true);
      close();
      if (options.onSaved) options.onSaved(null);
    } catch (err) {
      status.textContent = err.message;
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
    populateStages(options.stages || ["prepare", "index"]);
    if (!options.tasks) {
      try {
        const data = await RAG.get("/api/tasks");
        options.tasks = data.tasks || [];
      } catch (_err) {
        options.tasks = [];
      }
    }
    fill(task);
    const first = drawer.querySelector("#cfg-id:not(:disabled)") || drawer.querySelector("#cfg-script");
    if (first) first.focus();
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
