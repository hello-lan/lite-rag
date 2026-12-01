(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const ROLE_LABEL = {
    embed: "正文 / 向量",
    meta: "元数据 / 可筛选",
    sqlite: "仅 sqlite",
  };

  function constraint(field) {
    const bits = [field.type || "text"];
    if (field.pattern) bits.push(`pattern ${field.pattern}`);
    if (field.min !== null && field.min !== undefined) bits.push(`≥ ${field.min}`);
    if (field.max !== null && field.max !== undefined) bits.push(`≤ ${field.max}`);
    const values = Object.keys(field.values || {});
    if (values.length) bits.push(values.join(" / "));
    return bits.join(" · ");
  }

  function renderScope(scope) {
    const types = (scope.types || [])
      .map((item) => `<span class="badge">${RAG.escape(item.value)} ${RAG.escape(item.label)}</span>`)
      .join(" ");
    const rows = (scope.fields || [])
      .map(
        (field) => `<tr>
          <td class="mono">${RAG.escape(field.name)}</td>
          <td>${RAG.escape(field.label)}</td>
          <td><span class="role-${RAG.escape(field.role)}">${RAG.escape(
            ROLE_LABEL[field.role] || field.role
          )}</span></td>
          <td class="small wrap">${RAG.escape(constraint(field))}</td>
        </tr>`
      )
      .join("");
    const card = document.createElement("section");
    card.className = "card";
    card.innerHTML = `
      <h2>${RAG.escape(scope.label)} <span class="hint">${RAG.escape(scope.name)}</span></h2>
      <div class="muted small" style="margin-bottom: 8px">
        表 <span class="mono">${RAG.escape(scope.table)}</span> ·
        collection <span class="mono">${RAG.escape(scope.collection)}</span> ·
        BM25 <span class="mono">${RAG.escape(scope.bm25 || "")}</span>
      </div>
      <div class="chip-row" style="margin-bottom: 8px">${types || '<span class="muted small">没有材料类型</span>'}</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>字段</th><th>名称</th><th>去向</th><th>约束</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div class="muted small" style="margin-top: 8px">
        向量输入 <span class="mono">${RAG.escape(scope.embed_field)}</span> ·
        Chroma 元数据 <span class="mono">${RAG.escape((scope.chroma_fields || []).join(", "))}</span> ·
        索引 <span class="mono">${RAG.escape((scope.index_columns || []).join(", "))}</span>
      </div>`;
    return card;
  }

  function paintPlan(data) {
    el("schema-path").textContent = data.path;
    const plan = data.plan || {};
    const badge = el("plan-badge");
    if (plan.destructive) {
      badge.className = "notice err";
      badge.textContent = `有 ${plan.changes} 项变更，其中包含重建（会清空现有 chunk），需要「重置并应用」`;
    } else if (plan.changes) {
      badge.className = "notice warn";
      badge.textContent = `有 ${plan.changes} 项变更待应用`;
    } else {
      badge.className = "muted small";
      badge.textContent = "结构已与 schema.yaml 一致";
    }
    const stale = el("stale-note");
    if (stale) stale.hidden = !data.models_stale;
    el("plan-lines").textContent = (plan.lines || []).join("\n") || "没有差异";
    el("apply").hidden = plan.destructive;
    el("reset").hidden = !plan.destructive;
  }

  async function load() {
    try {
      const data = await RAG.get("/api/schema");
      paintPlan(data);
      const list = el("scope-list");
      list.innerHTML = "";
      (data.scopes || []).forEach((scope) => list.appendChild(renderScope(scope)));
    } catch (err) {
      el("plan-badge").className = "notice err";
      el("plan-badge").textContent = err.message;
      el("scope-list").innerHTML = "";
    }
  }

  async function apply(reset) {
    if (reset && !window.confirm("结构变更会清空现有 chunk、BM25 和向量，确定执行？")) return;
    try {
      const response = await RAG.post("/api/tasks/schema_apply", { values: reset ? { reset: true } : {} });
      RAG.startJob(response, {
        title: reset ? "重置并应用结构" : "应用结构",
        onDone: () => {
          RAG.loadFlowBar(true);
          load();
        },
      });
    } catch (err) {
      RAG.toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("refresh").addEventListener("click", load);
    el("apply").addEventListener("click", () => apply(false));
    el("reset").addEventListener("click", () => apply(true));
    load();
  });
})();
