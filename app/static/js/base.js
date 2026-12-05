/* 共享工具（base.html 加载）：请求、任务轮询、日志抽屉、toast、格式化。 */
(function () {
  "use strict";

  const RAG = {};

  async function request(path, options) {
    const resp = await fetch(path, options);
    const text = await resp.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_err) {
        data = { detail: text };
      }
    }
    if (!resp.ok) {
      const detail = data && data.detail !== undefined ? data.detail : resp.statusText;
      const message = typeof detail === "string" ? detail : JSON.stringify(detail);
      throw new Error(message || `HTTP ${resp.status}`);
    }
    return data;
  }

  RAG.get = function (path, params) {
    let url = path;
    if (params) {
      const query = new URLSearchParams();
      Object.entries(params).forEach(([key, value]) => {
        if (value !== undefined && value !== null && value !== "") query.append(key, value);
      });
      const suffix = query.toString();
      if (suffix) url += (url.includes("?") ? "&" : "?") + suffix;
    }
    return request(url, { method: "GET" });
  };

  RAG.post = function (path, body) {
    return request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  };

  RAG.put = function (path, body) {
    return request(path, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  };

  RAG.del = function (path) {
    return request(path, { method: "DELETE" });
  };

  RAG.postForm = function (path, formData, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", path);
      xhr.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
      });
      xhr.addEventListener("load", () => {
        let data = null;
        try {
          data = JSON.parse(xhr.responseText || "{}");
        } catch (_err) {
          data = { detail: xhr.responseText };
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
        } else {
          const detail = data && data.detail !== undefined ? data.detail : xhr.statusText;
          reject(new Error(typeof detail === "string" ? detail : JSON.stringify(detail)));
        }
      });
      xhr.addEventListener("error", () => reject(new Error("网络错误")));
      xhr.send(formData);
    });
  };

  RAG.fmtSize = function (bytes) {
    if (bytes === null || bytes === undefined) return "-";
    const units = ["B", "KB", "MB", "GB"];
    let value = Number(bytes);
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit += 1;
    }
    return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
  };

  RAG.fmtTime = function (seconds) {
    if (!seconds) return "-";
    const date = new Date(seconds * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
      date.getHours()
    )}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  };

  RAG.fmtDuration = function (start, end) {
    if (!start) return "-";
    const seconds = Math.max(0, Math.round((end || Date.now() / 1000) - start));
    if (seconds < 60) return `${seconds} 秒`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} 分 ${seconds % 60} 秒`;
    return `${Math.floor(minutes / 60)} 时 ${minutes % 60} 分`;
  };

  RAG.fmtNum = function (value) {
    if (value === null || value === undefined) return "-";
    return Number(value).toLocaleString("zh-CN");
  };

  RAG.escape = function (value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  };

  RAG.toast = function (message, kind) {
    const box = document.getElementById("toast");
    if (!box) return;
    box.textContent = message;
    box.className = `toast show ${kind || "info"}`;
    clearTimeout(RAG._toastTimer);
    RAG._toastTimer = setTimeout(() => {
      box.className = "toast";
    }, kind === "error" ? 6000 : 3200);
  };

  const STATUS_LABEL = {
    pending: "排队中",
    running: "执行中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
  };
  RAG.jobLabel = (status) => STATUS_LABEL[status] || status;

  /**
   * Paint a job progress block. Containers opt into fields with data-progress-*.
   * Unknown progress uses an indeterminate animation instead of a fake percentage.
   */
  RAG.paintProgress = function (root, job) {
    if (!root || !job) return;
    const track = root.querySelector("[data-progress-track]");
    const bar = root.querySelector("[data-progress-bar]");
    const status = root.querySelector("[data-progress-status]");
    const percent = root.querySelector("[data-progress-percent]");
    const message = root.querySelector("[data-progress-message]");
    const jobStatus = job.status || "pending";
    const finished = ["succeeded", "failed", "cancelled"].includes(jobStatus);
    const determinate = job.progress_mode === "determinate";
    const value = Math.max(0, Math.min(1, Number(job.progress) || 0));
    const pct = Math.round(value * 100);

    root.classList.toggle("is-indeterminate", !finished && !determinate);
    ["pending", "running", "succeeded", "failed", "cancelled"].forEach((name) => {
      root.classList.toggle(`is-${name}`, jobStatus === name);
    });
    if (status) {
      status.textContent = RAG.jobLabel(jobStatus);
      status.className = `job-status ${jobStatus}`;
    }
    if (message) message.textContent = job.error || job.message || "";
    if (bar) {
      if (determinate) {
        bar.style.width = `${pct}%`;
      } else if (finished) {
        bar.style.width = "100%";
      } else {
        bar.style.removeProperty("width");
      }
    }
    if (track) {
      track.setAttribute("role", "progressbar");
      track.setAttribute("aria-valuemin", "0");
      track.setAttribute("aria-valuemax", "100");
      if (determinate) {
        track.setAttribute("aria-valuenow", String(pct));
        track.setAttribute("aria-valuetext", `${pct}% ${job.message || ""}`.trim());
      } else {
        track.removeAttribute("aria-valuenow");
        track.setAttribute(
          "aria-valuetext",
          finished ? RAG.jobLabel(jobStatus) : "正在处理，具体进度未知"
        );
      }
    }
    if (percent) {
      percent.textContent = determinate ? `${pct}%` : finished ? "—" : "处理中";
    }
  };

  RAG.progressMarkup = function () {
    return `<div class="job-progress hidden" data-job-progress>
      <div class="job-progress-head">
        <span class="job-status pending" data-progress-status>排队中</span>
        <span class="job-progress-percent" data-progress-percent>处理中</span>
      </div>
      <div class="job-progress-track" data-progress-track>
        <div class="job-progress-bar" data-progress-bar></div>
      </div>
      <div class="job-progress-message" data-progress-message aria-live="polite"></div>
    </div>`;
  };

  // 任务标题来自 tasks.yaml，不再在这里硬编码。
  const taskLabels = {};
  RAG.kindLabel = (kind) => taskLabels[kind] || kind || "任务";
  RAG.loadTaskLabels = async function () {
    try {
      const data = await RAG.get("/api/tasks");
      (data.tasks || []).forEach((task) => {
        taskLabels[task.id] = task.label;
      });
    } catch (_err) {
      // 任务配置读不到时退回显示任务 id
    }
  };

  /** 读取流水线状态。5 秒内的重复调用走缓存，force=true 时跳过。 */
  const pipeline = { at: 0, data: null, promise: null };
  RAG.pipelineStatus = function (force) {
    if (!force) {
      if (pipeline.data && Date.now() - pipeline.at < 5000) return Promise.resolve(pipeline.data);
      if (pipeline.promise) return pipeline.promise;
    }
    const options = force ? { refresh: 1 } : undefined;
    pipeline.promise = RAG.get("/api/pipeline/status", options)
      .then((data) => {
        pipeline.data = data;
        pipeline.at = Date.now();
        pipeline.promise = null;
        return data;
      })
      .catch((err) => {
        pipeline.promise = null;
        throw err;
      });
    return pipeline.promise;
  };
  RAG.invalidatePipeline = function () {
    pipeline.data = null;
    pipeline.at = 0;
  };

  /** 把 /api/pipeline/status 的结果填进页面顶部的流程条。 */
  RAG.loadFlowBar = async function (force) {
    const bar = document.getElementById("flow-bar");
    if (!bar) return null;
    try {
      const data = await RAG.pipelineStatus(force);
      const stages = data.stages || [];
      bar.querySelectorAll("[data-flow-key]").forEach((node) => {
        const key = node.getAttribute("data-flow-key");
        const stage = stages.find((item) => item.key === key);
        node.classList.remove("done", "warn", "todo");
        if (!stage) return;
        if (stage.status) node.classList.add(stage.status);
        const count = node.querySelector("[data-flow-count]");
        if (count) count.textContent = stage.metric || "";
        node.title = `${stage.label}：${stage.metric || ""}（${stage.detail || ""}）`;
      });
      return data;
    } catch (_err) {
      return null;
    }
  };

  const drawer = {
    root: null,
    title: null,
    status: null,
    bar: null,
    message: null,
    log: null,
    cancel: null,
    current: null,
  };

  function initDrawer() {
    if (drawer.root) return;
    drawer.root = document.getElementById("job-drawer");
    if (!drawer.root) return;
    drawer.title = drawer.root.querySelector("[data-role=title]");
    drawer.status = drawer.root.querySelector("[data-role=status]");
    drawer.bar = drawer.root.querySelector("[data-role=bar]");
    drawer.message = drawer.root.querySelector("[data-role=message]");
    drawer.log = drawer.root.querySelector("[data-role=log]");
    drawer.cancel = drawer.root.querySelector("[data-role=cancel]");
    drawer.root.querySelector("[data-role=close]").addEventListener("click", () => {
      drawer.root.classList.add("hidden");
    });
    drawer.cancel.addEventListener("click", async () => {
      if (!drawer.current) return;
      try {
        await RAG.post(`/api/jobs/${drawer.current}/cancel`);
        RAG.toast("已请求取消", "info");
      } catch (err) {
        RAG.toast(err.message, "error");
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !drawer.root.classList.contains("hidden")) {
        drawer.root.classList.add("hidden");
      }
    });
  }

  function openDrawer(title) {
    initDrawer();
    if (!drawer.root) return;
    drawer.root.classList.remove("hidden");
    drawer.title.textContent = title || "任务";
    RAG.paintProgress(drawer.root, {
      status: "pending",
      progress: 0,
      progress_mode: "indeterminate",
      message: "",
    });
    drawer.log.textContent = "";
    drawer.cancel.disabled = false;
  }

  function appendLog(job) {
    if (!drawer.log || !job.logs || !job.logs.length) return;
    const atBottom =
      drawer.log.scrollTop + drawer.log.clientHeight >= drawer.log.scrollHeight - 40;
    const lines = job.logs.map((item) => item.line).join("\n");
    drawer.log.textContent += (drawer.log.textContent ? "\n" : "") + lines;
    if (drawer.log.textContent.length > 400000) {
      drawer.log.textContent = drawer.log.textContent.slice(-300000);
    }
    if (atBottom) drawer.log.scrollTop = drawer.log.scrollHeight;
  }

  function paintJob(job) {
    if (!drawer.root) return;
    drawer.status.textContent = RAG.jobLabel(job.status);
    drawer.status.className = `job-status ${job.status}`;
    RAG.paintProgress(drawer.root, job);
    drawer.cancel.disabled = ["succeeded", "failed", "cancelled"].includes(job.status);
  }

  // ---------------- 当前任务横幅 ----------------
  const banner = {
    root: null,
    kind: null,
    status: null,
    bar: null,
    message: null,
    open: null,
    job: null,
    key: "",
  };

  function initBanner() {
    if (banner.root) return;
    banner.root = document.getElementById("run-banner");
    if (!banner.root) return;
    banner.kind = banner.root.querySelector("[data-role=kind]");
    banner.status = banner.root.querySelector("[data-role=status]");
    banner.bar = banner.root.querySelector("[data-role=bar]");
    banner.message = banner.root.querySelector("[data-role=message]");
    banner.open = banner.root.querySelector("[data-role=open]");
    banner.open.addEventListener("click", () => {
      if (banner.job && banner.job.id) {
        RAG.watchJob(banner.job.id, { title: RAG.kindLabel(banner.job.kind) });
      }
    });
  }

  function paintBanner(job) {
    initBanner();
    if (!banner.root) return;
    banner.job = job || null;
    if (!job) {
      banner.root.classList.add("hidden");
      banner.key = "";
      return;
    }
    banner.root.classList.remove("hidden");
    const nextKey = `${job.kind}|${job.status}|${job.error || job.message || ""}`;
    if (nextKey !== banner.key) {
      banner.key = nextKey;
      banner.kind.textContent = RAG.kindLabel(job.kind);
      banner.status.textContent = RAG.jobLabel(job.status);
      banner.status.className = `job-status ${job.status}`;
      banner.message.textContent = job.error || job.message || "";
    }
    RAG.paintProgress(banner.root, job);
    banner.open.hidden = ["succeeded", "failed", "cancelled"].includes(job.status);
  }
  RAG.paintBanner = paintBanner;

  /**
   * 轮询任务。handlers: { onUpdate(job), onDone(job), title, silent }
   * 返回 { stop() }。
   */
  RAG.watchJob = function (jobId, handlers) {
    initDrawer();
    drawer.current = jobId;
    const options = handlers || {};
    if (!options.silent) openDrawer(options.title || "任务");
    let since = 0;
    let stopped = false;

    const tick = async () => {
      if (stopped) return;
      let job;
      try {
        job = await RAG.get(`/api/jobs/${jobId}`, { since });
      } catch (err) {
        if (!options.silent) RAG.toast(err.message, "error");
        return;
      }
      since = job.next_seq || since;
      appendLog(job);
      if (!options.silent) paintJob(job);
      const finished = ["succeeded", "failed", "cancelled"].includes(job.status);
      if (finished) {
        paintBanner(null);
      } else {
        paintBanner(job);
      }
      if (options.onUpdate) options.onUpdate(job);
      if (finished) {
        if (!options.silent) {
          RAG.toast(
            `${RAG.jobLabel(job.status)}${job.error ? "：" + job.error : ""}`,
            job.status === "succeeded" ? "info" : "error"
          );
        }
        RAG.invalidatePipeline();
        RAG.loadFlowBar(true);
        if (options.onDone) options.onDone(job);
        return;
      }
      setTimeout(tick, 1000);
    };
    tick();
    return {
      stop() {
        stopped = true;
      },
    };
  };

  RAG.startJob = function (response, handlers) {
    RAG.invalidatePipeline();
    return RAG.watchJob(response.job_id, handlers || {});
  };

  async function refreshHealth() {
    const pill = document.getElementById("health-pill");
    if (!pill) return;
    try {
      const health = await RAG.get("/health");
      const parts = [];
      parts.push(health.index_ready ? "库已就绪" : "库未就绪");
      parts.push(
        health.model_loaded ? "模型常驻" : health.keep_in_memory ? "模型待加载" : "模型按需"
      );
      if (health.index_busy) parts.push("入库中");
      pill.textContent = parts.join(" · ");
      pill.className = `health-pill ${health.index_busy ? "busy" : ""}`;
      pill.title = health.active_job
        ? `${RAG.kindLabel(health.active_job.kind)}：${health.active_job.message || ""}`
        : "";
      // 用全局横幅提示服务端仍在跑的任务，不再自动弹出抽屉打断当前页面。
      paintBanner(health.active_job || null);
      scheduleHealth(health.active_job ? 1000 : 5000);
    } catch (_err) {
      pill.textContent = "服务不可用";
      pill.className = "health-pill error";
      paintBanner(null);
      scheduleHealth(5000);
    }
  }

  RAG.refreshHealth = refreshHealth;

  let healthTimer = null;
  function scheduleHealth(delay) {
    clearTimeout(healthTimer);
    healthTimer = setTimeout(refreshHealth, delay);
  }

  document.addEventListener("DOMContentLoaded", () => {
    initDrawer();
    initBanner();
    RAG.loadTaskLabels().then(() => {
      refreshHealth();
      RAG.loadFlowBar();
    });
  });

  window.RAG = RAG;
})();
