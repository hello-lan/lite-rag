/* 任务参数文件选择器：只浏览项目根目录内的文件和子目录。 */
(function () {
  "use strict";

  const RAG = window.RAG;
  if (!RAG) return;

  const esc = (value) => RAG.escape(value === null || value === undefined ? "" : value);
  const folderIcon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';
  const fileIcon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>';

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
  let selectedKind = "";
  let onSelect = null;
  let lastFocus = null;
  let loadSequence = 0;
  let pickerKind = "file";

  function isOpen() {
    return modal && !modal.classList.contains("hidden");
  }

  function selectsDirectory() {
    return pickerKind === "directory";
  }

  function selectsPath() {
    return pickerKind === "path";
  }

  function canChoose(kind) {
    return selectsDirectory()
      ? kind === "directory"
      : selectsPath()
        ? kind === "file" || kind === "directory"
        : kind === "file";
  }

  function hasOpenConfigModal() {
    return Array.from(
      document.querySelectorAll(".config-modal, .directory-modal")
    ).some((node) => node !== modal && !node.classList.contains("hidden"));
  }

  function setStatus(message, kind) {
    if (!status) return;
    status.textContent = message || "";
    status.className = `directory-status${kind ? ` is-${kind}` : ""}`;
  }

  function usesTouchInput() {
    return window.matchMedia("(hover: none), (pointer: coarse)").matches;
  }

  function setLoading(loading) {
    if (!parentButton) return;
    parentButton.disabled = loading || !current || !current.parent;
    rootButton.disabled = loading || !current || current.path === current.root;
    refreshButton.disabled = loading || !current;
    chooseButton.disabled = loading || !canChoose(selectedKind);
    modal.dataset.loading = loading ? "1" : "0";
    entriesList.setAttribute("aria-busy", loading ? "true" : "false");
  }

  function updateSelectedRow() {
    let activeId = "";
    entriesList.querySelectorAll(".directory-entry").forEach((row) => {
      const selected = row.dataset.filePath === selectedPath;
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
    selectedLabel.textContent =
      selectedPath || (selectsDirectory() ? "尚未选择文件夹" : "尚未选择文件");
    selectedLabel.title = selectedPath;
    chooseButton.disabled =
      modal.dataset.loading === "1" || !canChoose(selectedKind);
  }

  function selectEntry(path, kind, name) {
    selectedPath = path || "";
    selectedName = name || "";
    selectedKind = kind || "";
    updateSelectedRow();
    if (selectsDirectory()) {
      setStatus(
        selectedKind === "directory"
          ? selectedPath
            ? `已选择文件夹 ${selectedName || selectedPath}`
            : "请选择文件夹"
          : "这是文件，请选择文件夹。",
        "info"
      );
      return;
    }
    if (selectsPath()) {
      setStatus(
        selectedPath
          ? `已选择${selectedKind === "directory" ? "文件夹" : "文件"} ${
              selectedName || selectedPath
            }`
          : "请选择文件或文件夹",
        "info"
      );
      return;
    }
    setStatus(
      selectedKind === "directory"
        ? "这是文件夹，请双击或按 Enter 进入。"
        : selectedPath
          ? `已选择 ${selectedName || selectedPath}`
          : usesTouchInput()
            ? "点击文件选中，再次点击已选中的文件夹即可进入。"
            : "单击文件选中，双击或按 Enter 进入文件夹。",
      "info"
    );
  }

  function buildBreadcrumbs(data) {
    const crumbs = [{ label: "项目根目录", path: data.root, title: data.root }];
    const suffix =
      data.path === data.root ? "" : data.path.slice(data.root.length).replace(/^\/+/, "");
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
    const isDirectory = item.kind === "directory";
    const action = isDirectory
      ? selectsDirectory()
        ? usesTouchInput()
          ? "单击选择，再次点击进入"
          : "单击选择，双击进入"
        : usesTouchInput()
          ? "再次点击进入"
          : "双击进入"
      : selectsDirectory()
        ? "文件，不能选择"
        : selectsPath()
          ? isDirectory
            ? usesTouchInput()
              ? "单击选择，再次点击进入"
              : "单击选择，双击进入"
            : "选择文件"
          : "选择文件";
    const label = `${item.name}，${isDirectory ? "文件夹" : "文件"}，${action}`;
    return `<div class="directory-entry" id="file-option-${index}"
        role="option" aria-selected="false" tabindex="-1"
        aria-label="${esc(label)}" title="${esc(label)}"
        data-file-path="${esc(item.path)}"
        data-file-name="${esc(item.name)}"
        data-file-kind="${esc(item.kind)}">
        <span class="directory-entry-icon" aria-hidden="true">${
          isDirectory ? folderIcon : fileIcon
        }</span>
        <span class="directory-entry-name">${esc(item.name)}</span>
        <span class="directory-entry-count">${isDirectory ? "文件夹" : "文件"}</span>
      </div>`;
  }

  function render(data) {
    current = data;
    buildBreadcrumbs(data);
    const entries = Array.isArray(data.entries) ? data.entries : [];
    entriesList.innerHTML = entries.length
      ? entries.map(entryMarkup).join("")
      : `<div class="directory-empty">
          <span class="directory-empty-icon" aria-hidden="true">${fileIcon}</span>
          <strong>这个文件夹是空的</strong>
          <span>${selectsDirectory() ? "可以直接选择当前文件夹。" : "请返回上一级选择其他文件。"}</span>
        </div>`;
    if (selectsDirectory() || selectsPath()) {
      selectedPath = data.path || "";
      selectedKind = selectedPath ? "directory" : "";
      selectedName =
        selectedPath === data.root
          ? "项目根目录"
          : selectedPath.split("/").pop() || selectedPath;
    } else {
      selectedPath = data.selected || "";
      selectedKind = selectedPath ? "file" : "";
      selectedName = selectedPath ? selectedPath.split("/").pop() : "";
    }
    setLoading(false);
    updateSelectedRow();
    setStatus(
      selectsDirectory()
        ? "当前文件夹已选中；也可以单击子文件夹后选择。"
        : selectsPath()
          ? "可选择当前文件夹、其他文件夹或文件。"
        : selectedPath
          ? `已选择 ${selectedName}`
          : usesTouchInput()
            ? "点击文件选中，再次点击已选中的文件夹即可进入。"
            : "单击文件选中，双击或按 Enter 进入文件夹。",
      "info"
    );
  }

  function renderLoading(message) {
    breadcrumb.innerHTML = '<span class="directory-crumb is-loading">正在定位...</span>';
    selectedPath = "";
    selectedName = "";
    selectedKind = "";
    selectedLabel.textContent = selectsDirectory() ? "正在读取项目文件夹" : "正在读取项目文件";
    selectedLabel.removeAttribute("title");
    entriesList.innerHTML = Array.from(
      { length: 4 },
      () =>
        '<div class="directory-skeleton" aria-hidden="true"><span></span><i></i><b></b></div>'
    ).join("");
    setStatus(message || "正在读取项目文件...", "info");
  }

  function renderError(message, path) {
    current = null;
    breadcrumb.innerHTML = '<span class="directory-crumb is-loading">无法定位</span>';
    selectedPath = "";
    selectedName = "";
    selectedKind = "";
    selectedLabel.textContent =
      selectsDirectory() ? "尚未选择文件夹" : "尚未选择文件";
    selectedLabel.removeAttribute("title");
    entriesList.removeAttribute("aria-activedescendant");
    entriesList.innerHTML = `<div class="directory-empty directory-error" role="alert">
      <span class="directory-empty-icon is-error" aria-hidden="true">${fileIcon}</span>
      <strong>无法打开这个位置</strong>
      <span>${esc(message || "请检查路径后重试。")}</span>
      <span class="directory-error-actions">
        <button type="button" data-role="retry" data-retry-path="${esc(path || "")}">重试</button>
        <button type="button" data-role="error-root">返回项目根目录</button>
      </span>
    </div>`;
    setLoading(false);
    setStatus("文件读取失败。", "error");
  }

  async function load(path) {
    const sequence = ++loadSequence;
    setLoading(true);
    current = null;
    renderLoading(path ? "正在打开文件夹..." : "正在读取项目根目录...");
    try {
      const data = await RAG.get("/api/files", { path: path || "" });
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
    if (isOpen() && entriesList) entriesList.focus();
  }

  function navigate(path, focus = true) {
    load(path).then((ok) => {
      if (ok && focus) focusList();
    });
  }

  function chooseSelected() {
    if (!current || !canChoose(selectedKind) || !selectedPath) return;
    const selected = selectedPath;
    const callback = onSelect;
    close();
    if (callback) callback(selected);
  }

  function configurePickerMode() {
    if (!modal) return;
    const directory = selectsDirectory();
    const anyPath = selectsPath();
    const pickerLabel = directory ? "选择文件夹" : anyPath ? "选择文件或文件夹" : "选择文件";
    modal.querySelector("#file-picker-title").textContent = pickerLabel;
    modal.querySelector("#file-picker-description").textContent = directory
      ? "浏览项目根目录内的文件夹。选中后会填写相对于项目根目录的路径。"
      : anyPath
        ? "浏览项目根目录内的文件和文件夹。选中后会填写相对于项目根目录的路径。"
        : "浏览项目根目录内的文件。选中后会填写相对于项目根目录的路径。";
    modal.querySelector('[data-role="close"]').setAttribute(
      "aria-label",
      directory
        ? "关闭文件夹选择器"
        : anyPath
          ? "关闭路径选择器"
          : "关闭文件选择器"
    );
    chooseButton.textContent = directory
      ? "选择此文件夹"
      : anyPath
        ? "选择此路径"
        : "选择此文件";
    entriesList.setAttribute(
      "aria-label",
      directory ? "当前文件夹中的子文件夹和文件" : "当前文件夹中的文件和子文件夹"
    );
    modal.querySelector(".directory-selection small").textContent = directory
      ? "填写为项目内的相对文件夹路径"
      : anyPath
        ? "填写为项目内的相对文件或文件夹路径"
        : "填写为项目内的相对路径";
  }

  function ensureModal() {
    if (modal) return;
    modal = document.createElement("div");
    modal.className = "directory-modal file-picker-modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "file-picker-title");
    modal.setAttribute("aria-describedby", "file-picker-description");
    modal.innerHTML = `
      <div class="directory-panel file-picker-panel" role="document">
        <div class="directory-head">
          <div class="directory-head-copy">
            <span class="directory-eyebrow">任务参数</span>
            <h2 id="file-picker-title">选择文件</h2>
            <p id="file-picker-description">浏览项目根目录内的文件。选中后会填写相对于项目根目录的路径。</p>
          </div>
          <button class="directory-close" type="button" data-role="close" aria-label="关闭文件选择器">关闭</button>
        </div>
        <div class="directory-commandbar" role="toolbar" aria-label="文件操作">
          <button type="button" data-role="parent">上一级</button>
          <button type="button" data-role="root">返回根目录</button>
          <span class="directory-command-sep" aria-hidden="true"></span>
          <button type="button" data-role="refresh">刷新</button>
          <span class="directory-command-spacer"></span>
          <span class="directory-scope-note">仅限项目根目录</span>
        </div>
        <div class="directory-body">
          <div class="directory-address">
            <span class="directory-address-label">位置</span>
            <nav class="directory-breadcrumb" data-role="breadcrumb" aria-label="当前位置"></nav>
          </div>
          <div class="directory-list" data-role="list">
            <div class="directory-entries" data-role="entries" tabindex="0" role="listbox"
              aria-label="当前文件夹中的文件和子文件夹"></div>
          </div>
          <div class="directory-status" data-role="status" aria-live="polite"></div>
        </div>
        <div class="directory-foot">
          <div class="directory-selection">
            <span>将选择</span>
            <code data-role="selected"></code>
            <small>填写为项目内的相对路径</small>
          </div>
          <div class="directory-foot-actions">
            <button type="button" data-role="cancel">取消</button>
            <button class="primary" type="button" data-role="choose">选择此文件</button>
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
    configurePickerMode();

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
    chooseButton.addEventListener("click", chooseSelected);
    breadcrumb.addEventListener("click", (event) => {
      const button = event.target.closest("[data-crumb-path]");
      if (button) navigate(button.dataset.crumbPath);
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
      const row = event.target.closest("[data-file-path]");
      if (!row) return;
      const wasSelected = selectedPath === row.dataset.filePath;
      selectEntry(row.dataset.filePath, row.dataset.fileKind, row.dataset.fileName);
      entriesList.focus();
      if (wasSelected && usesTouchInput() && row.dataset.fileKind === "directory") {
        navigate(row.dataset.filePath);
      }
    });
    entriesList.addEventListener("dblclick", (event) => {
      const row = event.target.closest("[data-file-path]");
      if (!row) return;
      if (row.dataset.fileKind === "directory") {
        navigate(row.dataset.filePath);
      } else {
        selectEntry(row.dataset.filePath, row.dataset.fileKind, row.dataset.fileName);
        chooseSelected();
      }
    });
    list.addEventListener("click", (event) => {
      if (
        pickerKind === "file" ||
        !current ||
        !list.contains(event.target) ||
        event.target.closest("[data-file-path], [data-role]")
      ) {
        return;
      }
      selectEntry(
        current.path,
        "directory",
        current.path === current.root ? "项目根目录" : current.path.split("/").pop()
      );
    });
    entriesList.addEventListener("keydown", (event) => {
      if (!current) return;
      const rows = Array.from(entriesList.querySelectorAll("[data-file-path]"));
      const selectedIndex = rows.findIndex(
        (row) => row.dataset.filePath === selectedPath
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
        selectEntry(row.dataset.filePath, row.dataset.fileKind, row.dataset.fileName);
        row.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Home" || event.key === "End") {
        if (!rows.length) return;
        event.preventDefault();
        const row = rows[event.key === "Home" ? 0 : rows.length - 1];
        selectEntry(row.dataset.filePath, row.dataset.fileKind, row.dataset.fileName);
        row.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter" || event.key === "ArrowRight") {
        if (selectedIndex < 0) return;
        event.preventDefault();
        const row = rows[selectedIndex];
        if (row.dataset.fileKind === "directory") {
          navigate(row.dataset.filePath);
        } else {
          chooseSelected();
        }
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
      ).filter((node) => node.offsetParent !== null);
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
    current = null;
    selectedPath = "";
    selectedName = "";
    selectedKind = "";
    onSelect = null;
    if (!hasOpenConfigModal()) document.body.classList.remove("modal-open");
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
    lastFocus = null;
  }

  async function open(initialPath, callback, options) {
    pickerKind =
      options && options.kind === "directory"
        ? "directory"
        : options && options.kind === "path"
          ? "path"
          : "file";
    ensureModal();
    configurePickerMode();
    lastFocus = document.activeElement;
    onSelect = callback;
    current = null;
    selectedPath = "";
    selectedName = "";
    selectedKind = "";
    modal.classList.remove("hidden");
    document.body.classList.add("modal-open");
    renderLoading("正在读取项目根目录...");
    const start = String(initialPath || "").trim();
    const ok = await load(start);
    if (!isOpen()) return;
    if (!ok && start) {
      const fallbackOk = await load("");
      if (fallbackOk) {
        setStatus("原路径无法打开，已返回项目根目录。", "warning");
      }
    }
    focusList();
  }

  RAG.openFilePicker = (initialPath, callback) =>
    open(initialPath, callback, { kind: "file" });
  RAG.openFolderPicker = (initialPath, callback) =>
    open(initialPath, callback, { kind: "directory" });
  RAG.openPathPicker = (initialPath, callback) =>
    open(initialPath, callback, { kind: "path" });
  RAG.isFilePickerOpen = isOpen;
})();
