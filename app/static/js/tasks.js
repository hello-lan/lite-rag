/* 任务卡片（corpus-prepare / index-build 共用）：把 /api/tasks 的参数定义渲染成表单，并提交给 /api/tasks/{id}。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const TYPE_LABEL = {
    text: "文本",
    int: "整数",
    float: "小数",
    bool: "开关",
    codes: "代码列表",
    enum: "枚举",
  };

  function fieldId(task, param) {
    return `p-${task.id}-${param.name}`;
  }

  function renderField(task, param) {
    const id = fieldId(task, param);
    const required = param.required ? ' <span class="req">*</span>' : "";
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
        .map((value) => `<option value="${RAG.escape(value)}">${RAG.escape(value)}</option>`)
        .join("");
      control = `<select id="${id}" data-param="${RAG.escape(param.name)}" data-type="enum">
          <option value="">不指定</option>${options}
        </select>`;
    } else if (param.type === "int" || param.type === "float") {
      const min = param.min === null || param.min === undefined ? "" : ` min="${param.min}"`;
      const max = param.max === null || param.max === undefined ? "" : ` max="${param.max}"`;
      const step = param.type === "float" ? ' step="0.1"' : ' step="1"';
      control = `<input id="${id}" type="number"${min}${max}${step} data-param="${RAG.escape(
        param.name
      )}" data-type="${param.type}" value="${RAG.escape(param.default ?? "")}">`;
    } else {
      const placeholder = param.type === "codes" ? "逗号分隔，例如 600519,000001" : "";
      control = `<input id="${id}" type="text" placeholder="${RAG.escape(placeholder)}" data-param="${RAG.escape(
        param.name
      )}" data-type="${RAG.escape(param.type)}" value="${RAG.escape(param.default ?? "")}">`;
    }
    return `<div class="field">
        <label for="${id}">${RAG.escape(param.label)}${required}</label>
        ${control}${help}
      </div>`;
  }

  RAG.taskCard = function (task, options) {
    const opts = options || {};
    const card = document.createElement("article");
    card.className = "task-card";
    card.setAttribute("data-task-id", task.id);
    const params = (task.params || []).map((param) => renderField(task, param)).join("");
    const counts = `输入 ${RAG.fmtNum(task.inputs_count || 0)} · 产出 ${RAG.fmtNum(
      task.outputs_count || 0
    )}`;
    const command =
      task.kind === "script" && task.command && task.command.length
        ? `<code>${RAG.escape(task.command.join(" "))}</code>`
        : `<code>${RAG.escape(task.builtin || task.kind)}</code>`;
    card.innerHTML = `
      <div class="task-head">
        <div>
          <h3>${RAG.escape(task.label)}</h3>
          <div class="muted small">${command}</div>
        </div>
        <span class="badge">${RAG.escape(TYPE_LABEL[task.kind] || task.kind)}</span>
      </div>
      ${task.description ? `<p class="muted small">${RAG.escape(task.description)}</p>` : ""}
      <div class="form-grid">${params || '<div class="muted small">没有参数</div>'}</div>
      <div class="actions" style="margin: 0">
        <button class="primary" type="button" data-run>运行</button>
        <span class="muted small" data-hint>${counts}</span>
      </div>`;
    const hint = card.querySelector("[data-hint]");
    const button = card.querySelector("[data-run]");
    button.addEventListener("click", async () => {
      const values = RAG.taskValues(card);
      button.disabled = true;
      button.textContent = "提交中…";
      try {
        const response = await RAG.post(`/api/tasks/${encodeURIComponent(task.id)}`, { values });
        button.textContent = "运行";
        button.disabled = false;
        RAG.startJob(response, {
          title: task.label,
          onDone: () => {
            RAG.loadFlowBar(true);
            if (opts.onDone) opts.onDone();
          },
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
        (run) => `<tr>
          <td>${RAG.escape(run.label || run.task_id || run.kind)}</td>
          <td><span class="job-status ${RAG.escape(run.status)}">${RAG.escape(
            RAG.jobLabel(run.status)
          )}</span></td>
          <td class="small">${RAG.fmtDuration(run.started_at, run.finished_at)}</td>
          <td class="small">${RAG.fmtTime(run.created_at)}</td>
          <td class="small wrap">${RAG.escape(run.error || run.message || "")}</td>
        </tr>`
      )
      .join("");
  };
})();
