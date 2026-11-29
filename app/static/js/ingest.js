(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const SCOPE_LABEL = {
    financial_report: "定期报告",
    investor_materials: "投资者材料",
    knowledge: "投资通识",
  };

  function statCard(label, value, sub, tone) {
    return `<div class="stat${tone ? " " + tone : ""}"><div class="label">${RAG.escape(label)}</div>
      <div class="value">${value}</div>
      <div class="sub">${RAG.escape(sub || "")}</div></div>`;
  }

  async function loadPrecheck(force) {
    const box = el("precheck");
    try {
      const data = await RAG.pipelineStatus(force);
      const counts = data.counts || {};
      const index = data.index || {};
      const bm25Missing = index.bm25_missing || [];
      el("precheck-time").textContent = `更新于 ${new Date(
        data.generated_at * 1000
      ).toLocaleTimeString("zh-CN")}`;
      box.innerHTML = [
        statCard(
          "待扫描 JSON",
          RAG.fmtNum(counts.json || 0),
          data.paths && data.paths.split ? data.paths.split : "预切分目录"
        ),
        statCard(
          "已入库 / 待入库",
          `${RAG.fmtNum(counts.ingested_docs || 0)} / ${RAG.fmtNum(counts.pending_docs || 0)}`,
          `当前 ${RAG.fmtNum(counts.chunks || 0)} 个 chunk`
        ),
        statCard(
          "BM25",
          bm25Missing.length ? "缺失" : "正常",
          bm25Missing.length ? `缺少 ${bm25Missing.join("、")}` : "三套 scope 均可检索",
          bm25Missing.length ? "warn" : ""
        ),
        statCard(
          "embedding 模型",
          index.model_mismatch ? "不一致" : "一致",
          index.model_mismatch
            ? `配置 ${index.model_name}，索引 ${(index.db_models || []).join("、")}`
            : index.model_name || "-",
          index.model_mismatch ? "warn" : ""
        ),
      ].join("");

      if (!counts.json) {
        box.insertAdjacentHTML(
          "beforeend",
          `<div class="notice warn" style="grid-column: 1 / -1">还没有可导入的 JSON，先去<a href="/split">文档切分</a>生成。</div>`
        );
      } else if (counts.pending_docs) {
        box.insertAdjacentHTML(
          "beforeend",
          `<div class="notice" style="grid-column: 1 / -1">有 ${RAG.fmtNum(
            counts.pending_docs
          )} 份 JSON 还没入库，正常导入会把它们写入索引。</div>`
        );
      }
      return data;
    } catch (err) {
      box.innerHTML = `<div class="notice err">${RAG.escape(err.message)}</div>`;
      return null;
    }
  }

  function renderResult(job, mode) {
    const body = el("result-body");
    const next = el("next-step-box");
    if (job && job.error) {
      el("result-hint").textContent = "";
      body.innerHTML = `<div class="notice err">${RAG.escape(job.error)}</div>`;
      next.innerHTML = "";
      return;
    }
    if (mode === "check") {
      el("result-hint").textContent = "校验完成";
      body.innerHTML =
        '<div class="notice">JSON 校验通过，本次没有写入索引。确认无误后用「正常导入」写入 sqlite / Chroma / BM25。</div>';
      next.innerHTML = `<a class="next-cta" href="/ingest" data-mode="normal">
          <span class="next-cta-label">下一步</span>
          <b>按正常模式导入</b>
          <span class="next-cta-reason">嵌入并写入索引，之后去数据浏览验证</span>
        </a>`;
      return;
    }
    const result = (job && job.result) || {};
    if (!result || result.total === undefined) {
      el("result-hint").textContent = "完成";
      body.innerHTML = '<div class="notice">导入完成，没有返回统计。</div>';
      return;
    }
    el("result-hint").textContent =
      mode === "bm25_only" ? "BM25 已重建" : `共 ${RAG.fmtNum(result.total)} 个 chunk`;
    const chunks = result.chunks || {};
    const rows = Object.keys(chunks)
      .map(
        (scope) => `<tr>
          <td>${RAG.escape(SCOPE_LABEL[scope] || scope)}</td>
          <td class="mono small">${RAG.escape(scope)}</td>
          <td class="num">${RAG.fmtNum(chunks[scope])}</td>
        </tr>`
      )
      .join("");
    body.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>语料</th><th>scope</th><th class="num">chunk 数</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
    next.innerHTML = `<a class="next-cta" href="/data">
        <span class="next-cta-label">下一步</span>
        <b>去数据浏览验证</b>
        <span class="next-cta-reason">随机抽查 chunk 原文和元信息，确认切分与入库一致</span>
      </a>`;
    loadPrecheck(true);
  }

  async function submit(event) {
    event.preventDefault();
    const button = el("submit");
    const mode = document.querySelector('input[name="mode"]:checked').value;
    const splitScope = document.querySelector('input[name="split_scope"]:checked').value;
    button.disabled = true;
    try {
      const response = await RAG.post("/api/ingest", {
        mode,
        split_scope: splitScope,
        force: el("force").checked,
      });
      RAG.startJob(response, {
        title: mode === "check" ? "校验 JSON" : mode === "bm25_only" ? "重建 BM25" : "导入索引",
        onDone: (job) => {
          button.disabled = false;
          renderResult(job, mode);
        },
      });
    } catch (err) {
      button.disabled = false;
      RAG.toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("ingest-form").addEventListener("submit", submit);
    loadPrecheck(false);
  });
})();
