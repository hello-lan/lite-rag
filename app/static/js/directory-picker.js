/* 导入目录选择器：以 Windows 资源管理器式列表选择预切分目录。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);
  const folderIcon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';

  let modal = null;
  let panel = null;
  let breadcrumb = null;
  let list = null;
  let entriesList = null;
  let status = null;
  let selectedLabel = null;
  let parentButton = null;
  let rootButton = null;
  let refreshButton = null;
  let chooseButton = null;
  let current = null;
  let selectedPath = "";
  let selectedName = "";
  let onSelect = null;
  let lastFocus = null;
  let loadSequence = 0;

  function isOpen() {
    return modal && !modal.classList.contains("hidden");
  }

  function setStatus(message, kind) {
    if (!status) return;
    status.textContent = message || "";
    status.className = `directory-status${kind ? ` is-${kind}` : ""}`;
  }

  function usesTouchInput() {
    return window.matchMedia("(hover: none), (pointer: coarse)").matches;
  }

  function setControlsDisabled(loading) {
    if (!parentButton) return;
    parentButton.disabled = loading || !current || !current.parent;
    rootButton.disabled = loading || !current || current.path === current.root;
    refreshButton.disabled = loading || !current;
    chooseButton.disabled = loading || !current;
    modal.dataset.loading = loading ? "1" : "0";
    entriesList.setAttribute("aria-busy", loading ? "true" : "false");
  }

  function setLoading(loading) {
    setControlsDisabled(loading);
  }

  function updateSelectedRow() {
    if (!entriesList) return;
    let activeId = "";
    entriesList.querySelectorAll(".directory-entry").forEach((row) => {
      const selected = row.dataset.directoryPath === selectedPath;
      row.classList.toggle("is-selected", selected);
      row.setAttribute("aria-selected", selected ? "true" : "false");
      row.tabIndex = -1;
      if (selected) activeId = row.id;
    });
    if (activeId) {
      entriesList.setAttribute("aria-activedescendant", activeId);
    } else {
      entriesList.removeAttribute("aria-activedescendant");
    }
    selectedLabel.textContent = selectedPath || "正在读取目录";
    selectedLabel.title = selectedPath;
    chooseButton.disabled = modal.dataset.loading === "1" || !current;
  }

  function selectPath(path, name) {
    if (!current) return;
    selectedPath = path || current.path;
    selectedName =
      name ||
      (selectedPath === current.path
        ? current.path === current.root
          ? "导入根目录"
          : current.path.split("/").pop()
        : "");
    updateSelectedRow();
  }

  function buildBreadcrumbs(data) {
    const crumbs = [
      { label: "导入根目录", path: data.root, title: data.root },
    ];
    const suffix =
      data.path === data.root
        ? ""
        : data.path.slice(data.root.length).replace(/^\/+/, "");
    if (suffix) {
      let path = data.root;
      suffix.split("/").filter(Boolean).forEach((segment) => {
        path += `/${segment}`;
        crumbs.push({ label: segment, path, title: path });
      });
    }
    breadcrumb.innerHTML = crumbs
      .map((crumb, index) => {
        const separator =
          index === 0 ? "" : '<span class="directory-crumb-sep" aria-hidden="true">/</span>';
        const active = index === crumbs.length - 1;
        return `${separator}<button type="button" class="directory-crumb${
          active ? " is-current" : ""
        }" data-crumb-path="${esc(crumb.path)}" title="${esc(crumb.title)}"${
          active ? ' aria-current="page"' : ""
        }>${esc(crumb.label)}</button>`;
      })
      .join("");
    breadcrumb.scrollLeft = breadcrumb.scrollWidth;
  }

  function entryMarkup(item, index) {
    const count = Number(item.json_count) || 0;
    const enterHint = usesTouchInput() ? "再次点击进入" : "双击进入";
    const label = `${item.name}，${count} 个 JSON 文件，${enterHint}`;
    return `<div class="directory-entry" id="directory-option-${index}"
        role="option" aria-selected="false" tabindex="-1"
        aria-label="${esc(label)}" title="${esc(label)}"
        data-directory-path="${esc(item.path)}"
        data-directory-name="${esc(item.name)}">
        <span class="directory-entry-icon" aria-hidden="true">${folderIcon}</span>
        <span class="directory-entry-name">${esc(item.name)}</span>
        <span class="directory-entry-count">${count} 个 JSON</span>
      </div>`;
  }

  function render(data) {
    current = data;
    buildBreadcrumbs(data);
    const entries = Array.isArray(data.entries) ? data.entries : [];
    const currentLabel =
      data.path === data.root ? "导入根目录" : data.path.split("/").pop();
    selectedName = currentLabel;
    selectedPath = data.path;

    entriesList.innerHTML = entries.length
      ? entries.map(entryMarkup).join("")
      : `<div class="directory-empty">
          <span class="directory-empty-icon" aria-hidden="true">${folderIcon}</span>
          <strong>没有子文件夹</strong>
          <span>可以直接选择当前文件夹。</span>
        </div>`;
    list.dataset.empty = entries.length ? "0" : "1";
    setLoading(false);
    updateSelectedRow();
    setStatus(
      usesTouchInput()
        ? "点击文件夹选中，再次点击已选中的文件夹即可进入。"
        : "单击文件夹选中，双击或按 Enter 进入。",
      "info"
    );
  }

  function renderLoading(message) {
    breadcrumb.innerHTML = '<span class="directory-crumb is-loading">正在定位...</span>';
    selectedPath = "";
    selectedName = "";
    selectedLabel.textContent = "正在读取目录";
    selectedLabel.removeAttribute("title");
    entriesList.innerHTML = Array.from(
      { length: 4 },
      () =>
        '<div class="directory-skeleton" aria-hidden="true"><span></span><i></i><b></b></div>'
    ).join("");
    list.dataset.empty = "0";
    setStatus(message || "正在读取目录...", "info");
  }

  function renderError(message, path) {
    current = null;
    breadcrumb.innerHTML = '<span class="directory-crumb is-loading">无法定位</span>';
    selectedPath = "";
    selectedName = "";
    selectedLabel.textContent = "尚未选择文件夹";
    selectedLabel.removeAttribute("title");
    entriesList.removeAttribute("aria-activedescendant");
    list.dataset.empty = "0";
    entriesList.innerHTML = `<div class="directory-empty directory-error" role="alert">
      <span class="directory-empty-icon is-error" aria-hidden="true">${folderIcon}</span>
      <strong>无法打开这个文件夹</strong>
      <span>${esc(message || "请检查路径后重试。")}</span>
      <span class="directory-error-actions">
        <button type="button" data-role="retry" data-retry-path="${esc(path || "")}">重试</button>
        <button type="button" data-role="error-root">返回导入根目录</button>
      </span>
    </div>`;
    setLoading(false);
    setStatus("目录读取失败。", "error");
  }

  async function load(path) {
    const sequence = ++loadSequence;
    setLoading(true);
    current = null;
    renderLoading(path ? "正在打开文件夹..." : "正在读取导入根目录...");
    try {
      const data = await RAG.get("/api/ingest/directories", { path: path || "" });
      if (sequence !== loadSequence || !isOpen()) return false;
      render(data);
      return true;
    } catch (err) {
      if (sequence !== loadSequence || !isOpen()) return false;
      renderError(err.message, path);
      return false;
    }
  }

  function focusList() {
    if (!isOpen() || !entriesList) return;
    entriesList.focus();
  }

  function navigate(path, focus = true) {
    load(path).then((ok) => {
      if (ok && focus) focusList();
    });
  }

  function ensureModal() {
    if (modal) return;
    modal = document.createElement("div");
    modal.className = "directory-modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "directory-title");
    modal.setAttribute("aria-describedby", "directory-description");
    modal.innerHTML = `
      <div class="directory-panel" role="document">
        <div class="directory-head">
          <div class="directory-head-copy">
            <span class="directory-eyebrow">导入范围</span>
            <h2 id="directory-title">选择导入目录</h2>
            <p id="directory-description">在当前预切分目录内浏览。选择后会导入该文件夹及所有子文件夹中的 JSON。</p>
          </div>
          <button class="directory-close" type="button" data-role="close" aria-label="关闭目录选择器">关闭</button>
        </div>
        <div class="directory-commandbar" role="toolbar" aria-label="目录操作">
          <button type="button" data-role="parent">上一级</button>
          <button type="button" data-role="root">返回根目录</button>
          <span class="directory-command-sep" aria-hidden="true"></span>
          <button type="button" data-role="refresh">刷新</button>
          <span class="directory-command-spacer"></span>
          <span class="directory-scope-note">仅限预切分目录</span>
        </div>
        <div class="directory-body">
          <div class="directory-address">
            <span class="directory-address-label">位置</span>
            <nav class="directory-breadcrumb" data-role="breadcrumb" aria-label="当前位置"></nav>
          </div>
          <div class="directory-list" data-role="list">
            <div class="directory-entries" data-role="entries" tabindex="0" role="listbox"
              aria-label="当前文件夹中的子文件夹"></div>
          </div>
          <div class="directory-status" data-role="status" aria-live="polite"></div>
        </div>
        <div class="directory-foot">
          <div class="directory-selection">
            <span>将选择</span>
            <code data-role="selected"></code>
            <small>包含该文件夹下的全部子目录</small>
          </div>
          <div class="directory-foot-actions">
            <button type="button" data-role="cancel">取消</button>
            <button class="primary" type="button" data-role="choose">选择此文件夹</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(modal);

    panel = modal.querySelector(".directory-panel");
    breadcrumb = modal.querySelector('[data-role="breadcrumb"]');
    list = modal.querySelector('[data-role="list"]');
    entriesList = modal.querySelector('[data-role="entries"]');
    status = modal.querySelector('[data-role="status"]');
    selectedLabel = modal.querySelector('[data-role="selected"]');
    parentButton = modal.querySelector('[data-role="parent"]');
    rootButton = modal.querySelector('[data-role="root"]');
    refreshButton = modal.querySelector('[data-role="refresh"]');
    chooseButton = modal.querySelector('[data-role="choose"]');

    modal.querySelector('[data-role="close"]').addEventListener("click", close);
    modal.querySelector('[data-role="cancel"]').addEventListener("click", close);
    modal.addEventListener("mousedown", (event) => {
      if (event.target === modal) close();
    });
    parentButton.addEventListener("click", () => {
      if (current && current.parent) navigate(current.parent);
    });
    rootButton.addEventListener("click", () => navigate(""));
    refreshButton.addEventListener("click", () => navigate(current ? current.path : ""));
    breadcrumb.addEventListener("click", (event) => {
      const button = event.target.closest("[data-crumb-path]");
      if (button) navigate(button.dataset.crumbPath);
    });
    chooseButton.addEventListener("click", () => {
      if (!current || !selectedPath) return;
      const selected = selectedPath;
      const callback = onSelect;
      close();
      if (callback) callback(selected);
    });

    entriesList.addEventListener("click", (event) => {
      const action = event.target.closest("[data-role]");
      if (action && action.dataset.role === "retry") {
        navigate(action.dataset.retryPath);
        return;
      }
      if (action && action.dataset.role === "error-root") {
        navigate("");
        return;
      }
      const row = event.target.closest("[data-directory-path]");
      if (!row || !current) return;
      const wasSelected = selectedPath === row.dataset.directoryPath;
      selectPath(row.dataset.directoryPath, row.dataset.directoryName);
      entriesList.focus();
      if (wasSelected && usesTouchInput()) {
        navigate(row.dataset.directoryPath);
      }
    });
    entriesList.addEventListener("dblclick", (event) => {
      const row = event.target.closest("[data-directory-path]");
      if (row) navigate(row.dataset.directoryPath);
    });
    list.addEventListener("click", (event) => {
      if (
        current &&
        list.contains(event.target) &&
        !event.target.closest("[data-directory-path], [data-role]")
      ) {
        selectPath(
          current.path,
          current.path === current.root
            ? "导入根目录"
            : current.path.split("/").pop()
        );
      }
    });
    entriesList.addEventListener("keydown", (event) => {
      if (!current) return;
      const rows = Array.from(entriesList.querySelectorAll("[data-directory-path]"));
      const selectedIndex = rows.findIndex(
        (row) => row.dataset.directoryPath === selectedPath
      );
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (!rows.length) return;
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 1 : -1;
        const nextIndex =
          selectedIndex < 0
            ? delta > 0
              ? 0
              : rows.length - 1
            : Math.max(0, Math.min(rows.length - 1, selectedIndex + delta));
        const row = rows[nextIndex];
        selectPath(row.dataset.directoryPath, row.dataset.directoryName);
        row.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Home" || event.key === "End") {
        if (!rows.length) return;
        event.preventDefault();
        const row = rows[event.key === "Home" ? 0 : rows.length - 1];
        selectPath(row.dataset.directoryPath, row.dataset.directoryName);
        row.scrollIntoView({ block: "nearest" });
      } else if (
        (event.key === "Enter" || event.key === "ArrowRight") &&
        selectedIndex >= 0
      ) {
        event.preventDefault();
        navigate(rows[selectedIndex].dataset.directoryPath);
      } else if (event.key === "Backspace" || event.key === "ArrowLeft") {
        if (!current.parent) return;
        event.preventDefault();
        navigate(current.parent);
      }
    });

    document.addEventListener("keydown", (event) => {
      if (!isOpen()) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = Array.from(
        panel.querySelectorAll(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      );
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
  }

  function close() {
    if (!isOpen()) return;
    loadSequence += 1;
    modal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    current = null;
    selectedPath = "";
    selectedName = "";
    onSelect = null;
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
    lastFocus = null;
  }

  async function open(initialPath, callback) {
    ensureModal();
    lastFocus = document.activeElement;
    onSelect = callback;
    current = null;
    selectedPath = "";
    selectedName = "";
    modal.classList.remove("hidden");
    document.body.classList.add("modal-open");
    renderLoading("正在读取导入根目录...");
    const start = String(initialPath || "").trim();
    const ok = await load(start);
    if (!isOpen()) return;
    if (!ok && start) {
      const fallbackOk = await load("");
      if (fallbackOk) {
        setStatus("原路径无法打开，已返回导入根目录。", "warning");
      }
    }
    focusList();
  }

  RAG.openDirectoryPicker = open;
})();
