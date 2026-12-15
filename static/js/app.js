/* Main UI Controller — ChatGPT Clone for Local Autonomous Computer-Using Agent */

import { api } from "./api.js";
import { ICONS, hydrateIcons } from "./icons.js";
import { escapeHtml, renderMarkdown } from "./markdown.js";

const state = {
  settings: {},
  modelsData: { models: [], providers: [], runnable_count: 0, vram_budget_gb: 8, recommended_pulls: [] },
  selectedModel: null, // { name, provider, endpoint, display_name, ... }
  connectors: [],
  chats: [],
  currentChatId: null,
  messages: [],
  pendingFiles: [],
  uploadedFiles: [],
  skills: [],
  temporaryMode: false,
  isStreaming: false,
  activeRunId: null,
  abortController: null,
  inspectorOpen: false,
  inspectorTab: "steps",
  currentSteps: [],
  currentCitations: [],
  pendingApproval: null,
  sidebarCollapsed: false,
  recognition: null,
  isListening: false,
  openPopover: null, // "models" | "plus" | "connectors" | null
  modelSearch: "",
  xalgvStatus: null,
};

const $ = (id) => document.getElementById(id);

function showToast(message, duration = 3000) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  $("toastContainer").appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 180ms ease";
    setTimeout(() => el.remove(), 200);
  }, duration);
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function getConnectorIcon(iconName) {
  return ICONS[iconName] || ICONS.plug;
}

/* ==========================================================================
   Theme & Sidebar Controls
   ========================================================================== */
function applyTheme(theme) {
  const resolved = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", resolved);
  $("themeIconSlot").innerHTML = resolved === "dark" ? ICONS.sun : ICONS.moon;
}

function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = collapsed;
  $("appShell").classList.toggle("sidebar-collapsed", collapsed);
  $("expandSidebarBtn").classList.toggle("hidden", !collapsed);
  $("headerNewChatBtn").classList.toggle("hidden", !collapsed);
  const mobile = window.innerWidth <= 900;
  $("sidebarBackdrop").classList.toggle("hidden", collapsed || !mobile);
}

/* ==========================================================================
   Popovers (Local Models & Connectors Dropdowns)
   ========================================================================== */
function closePopovers() {
  $("modelsPopover").classList.add("hidden");
  $("plusPopover").classList.add("hidden");
  $("connectorsPopover").classList.add("hidden");
  $("headerModelBtn").setAttribute("aria-expanded", "false");
  $("composerModelBtn").setAttribute("aria-expanded", "false");
  $("plusMenuBtn").setAttribute("aria-expanded", "false");
  $("connectorsDropdownBtn").setAttribute("aria-expanded", "false");
  state.openPopover = null;
}

function positionPopover(popoverEl, anchorEl) {
  popoverEl.classList.remove("hidden");
  const rect = anchorEl.getBoundingClientRect();
  const popRect = popoverEl.getBoundingClientRect();
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  let left = rect.left;
  if (left + popRect.width > vw - 12) {
    left = Math.max(12, vw - popRect.width - 12);
  }
  if (left < 12) left = 12;

  const spaceBelow = vh - rect.bottom - 12;
  const spaceAbove = rect.top - 12;
  let top;
  if (spaceBelow >= popRect.height || spaceBelow >= spaceAbove) {
    top = Math.min(vh - popRect.height - 12, rect.bottom + 8);
  } else {
    top = Math.max(12, rect.top - popRect.height - 8);
  }

  popoverEl.style.left = `${left}px`;
  popoverEl.style.top = `${top}px`;
}

function toggleModelsPopover(anchorEl) {
  const wasOpen = state.openPopover === "models";
  closePopovers();
  if (wasOpen) return;
  state.openPopover = "models";
  renderModelsPopover();
  positionPopover($("modelsPopover"), anchorEl);
  anchorEl.setAttribute("aria-expanded", "true");
  if (!$("modelSearchWrap").classList.contains("hidden")) {
    setTimeout(() => $("modelSearchInput").focus(), 20);
  }
}

function togglePlusPopover(anchorEl) {
  const wasOpen = state.openPopover === "plus";
  closePopovers();
  if (wasOpen) return;
  state.openPopover = "plus";
  positionPopover($("plusPopover"), anchorEl);
  anchorEl.setAttribute("aria-expanded", "true");
}

function toggleConnectorsPopover(anchorEl) {
  const wasOpen = state.openPopover === "connectors";
  closePopovers();
  if (wasOpen) return;
  state.openPopover = "connectors";
  renderConnectorsPopover();
  positionPopover($("connectorsPopover"), anchorEl);
  anchorEl.setAttribute("aria-expanded", "true");
}

/* ==========================================================================
   Model Discovery & Model Selector Rendering
   ========================================================================== */
async function refreshModels(showFeedback = false) {
  const btn = $("rescanModelsBtn");
  btn.classList.add("spinning");
  try {
    const data = await api.getModels();
    state.modelsData = data;
    state.settings.demo_mode = Boolean(data.demo_mode);
    $("demoModeCheckbox").checked = Boolean(data.demo_mode);

    // Sync selected model from settings or best available runnable model
    const savedName = data.selected_model || state.settings.selected_model;
    const savedProvider = data.selected_provider || state.settings.selected_provider;
    let found = (data.models || []).find(
      (m) => m.name === savedName && (!savedProvider || m.provider === savedProvider)
    );
    if (!found && data.demo_mode) {
      found = {
        id: "demo::local-ui-preview",
        name: "local-ui-preview",
        display_name: "Preview Mode (Offline Demo)",
        provider: "demo",
        provider_label: "Demo",
        endpoint: "",
        parameter_size: "Demo",
        quantization: "",
        loaded_in_vram: false,
        runnable: true,
      };
    }
    if (!found) {
      found = (data.models || []).find((m) => m.runnable) || null;
      if (found) {
        await api.selectModel(found.name, found.provider, false).catch(() => {});
      }
    }
    state.selectedModel = found;
    updateModelButtonsUI();
    if (state.openPopover === "models") renderModelsPopover();
    if (showFeedback) {
      showToast(`Found ${data.runnable_count || 0} runnable local model(s)`);
    }
  } catch (err) {
    showToast(`Model scan failed: ${err.message}`);
  } finally {
    btn.classList.remove("spinning");
  }
}

function updateModelButtonsUI() {
  const m = state.selectedModel;
  const headerDot = $("headerModelDot");
  const compDot = $("composerModelDot");
  const compPill = $("composerModelBtn");
  const compBadge = $("composerModelBadge");
  headerDot.className = "model-status-dot";
  compDot.className = "model-status-dot small";
  compPill.classList.toggle("has-model", Boolean(m));

  if (m) {
    const label = m.display_name || m.name;
    $("headerModelLabel").textContent = label;
    const tagParts = [];
    if (m.provider_label) tagParts.push(m.provider_label);
    if (m.quantization && m.quantization !== "—") tagParts.push(m.quantization);
    $("headerModelTag").textContent = tagParts.join(" · ");

    $("composerModelLabel").textContent = label;
    const shortBadge =
      m.provider === "demo"
        ? "Demo"
        : m.loaded_in_vram
        ? "Loaded"
        : m.parameter_size && m.parameter_size !== "—"
        ? m.parameter_size
        : m.provider_label || "";
    if (shortBadge) {
      compBadge.textContent = shortBadge;
      compBadge.classList.remove("hidden");
    } else {
      compBadge.classList.add("hidden");
    }

    const statusCls = m.provider === "demo" ? "demo" : m.loaded_in_vram ? "loaded" : "online";
    headerDot.classList.add(statusCls);
    compDot.classList.add(statusCls);
  } else {
    const runnableCount = state.modelsData?.runnable_count || 0;
    const totalCount = (state.modelsData?.models || []).length;
    $("headerModelLabel").textContent = "ChatGPT";
    $("headerModelTag").textContent = runnableCount > 0 ? `${runnableCount} local ready` : "Local LLM";
    $("composerModelLabel").textContent = runnableCount > 0 ? "Choose model" : "Select model";
    if (totalCount > 0 && runnableCount === 0) {
      compBadge.textContent = `${totalCount} on disk`;
      compBadge.classList.remove("hidden");
    } else {
      compBadge.classList.add("hidden");
    }
  }

  const vram = state.modelsData?.vram_budget_gb || state.settings.vram_budget_gb || 8;
  const activeVram = m?.loaded_in_vram && m?.vram_used_label ? ` · ${m.vram_used_label} hot` : "";
  $("sidebarHardwareStatus").textContent = `VRAM budget: ${vram} GB${activeVram}`;
}

async function handleStartOllamaClick(btn) {
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Starting…";
  try {
    const res = await api.startOllama();
    showToast(res.message || (res.ok ? "Ollama started" : "Could not start Ollama"));
    await refreshModels(false);
  } catch (err) {
    showToast(`Failed to start Ollama: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

function renderModelsPopover() {
  const data = state.modelsData || {};
  const providers = data.providers || [];
  const models = data.models || [];
  const vramBudget = data.vram_budget_gb || 8;
  const hasStoppedOllama = models.some((m) => m.stopped_ollama);

  $("modelsVramBadge").textContent = `${vramBudget} GB VRAM`;
  $("modelSearchWrap").classList.toggle("hidden", models.length <= 4);

  // Single-line provider status strip
  $("providerStatusStrip").innerHTML = providers
    .map((p) => {
      const shortName = p.name.replace(" / Local OpenAI", "");
      const countText = p.model_count > 0 ? ` (${p.model_count})` : "";
      return (
        `<span class="provider-pill ${escapeHtml(p.status)}" title="${escapeHtml(p.url || p.error || p.status)}">` +
          `<span class="p-dot"></span>` +
          `<span>${escapeHtml(shortName)}${countText}</span>` +
        `</span>`
      );
    })
    .join("");

  const q = state.modelSearch.trim().toLowerCase();
  const filtered = models.filter((m) => {
    if (!q) return true;
    return `${m.name} ${m.provider_label} ${m.project_role} ${(m.capabilities || []).join(" ")}`
      .toLowerCase()
      .includes(q);
  });

  const container = $("modelsListContainer");
  if (filtered.length === 0) {
    const startBtnHtml = data.ollama_installed
      ? `<button id="startOllamaInlineBtn" class="btn-primary" style="padding:6px 12px;font-size:12px;">Start Ollama</button>`
      : "";
    container.innerHTML = `
      <div class="no-models-card">
        <strong>${models.length === 0 ? "No local LLM server running" : "No matching models"}</strong>
        <div>Start Ollama, llama.cpp, or LM Studio on this machine and click <b>Rescan</b>.</div>
        <div class="no-models-cmd-row">
          <span>ollama pull qwen3:8b</span>
          <button id="copyPullCmdBtn" class="tiny-text-btn" style="font-weight:600;color:var(--text-primary);">Copy</button>
        </div>
        <div class="no-models-actions">
          ${startBtnHtml}
          <button id="emptyConfigEndpointsBtn" class="btn-secondary" style="padding:5px 10px;font-size:12px;">Endpoints…</button>
        </div>
      </div>
    `;
    const copyBtn = container.querySelector("#copyPullCmdBtn");
    if (copyBtn) {
      copyBtn.addEventListener("click", () => {
        navigator.clipboard.writeText("ollama pull qwen3:8b");
        copyBtn.textContent = "Copied!";
        setTimeout(() => (copyBtn.textContent = "Copy"), 1200);
      });
    }
    const startBtn = container.querySelector("#startOllamaInlineBtn");
    if (startBtn) {
      startBtn.addEventListener("click", () => handleStartOllamaClick(startBtn));
    }
    const cfgBtn = container.querySelector("#emptyConfigEndpointsBtn");
    if (cfgBtn) {
      cfgBtn.addEventListener("click", () => {
        closePopovers();
        openSettingsModal();
      });
    }
    return;
  }

  let bannerHtml = "";
  if (hasStoppedOllama && data.ollama_installed) {
    bannerHtml = `
      <div class="no-models-card" style="margin-bottom:6px;padding:9px 10px;flex-direction:row;align-items:center;justify-content:space-between;">
        <span style="font-size:12px;">Ollama server is stopped</span>
        <button id="startOllamaBannerBtn" class="btn-primary" style="padding:5px 10px;font-size:11.5px;">Start Ollama</button>
      </div>
    `;
  }

  container.innerHTML =
    bannerHtml +
    filtered
      .map((m) => {
        const isSelected =
          state.selectedModel &&
          state.selectedModel.name === m.name &&
          state.selectedModel.provider === m.provider;
        const caps = (m.capabilities || []).filter((c) => c !== "chat");
        const iconHtml = caps.includes("vision")
          ? ICONS.eye
          : caps.includes("thinking")
          ? ICONS.brain
          : ICONS.cpu;
        const vramBadge = m.loaded_in_vram
          ? `<span class="model-badge loaded">Loaded${m.vram_used_label ? ` · ${escapeHtml(m.vram_used_label)}` : ""}</span>`
          : m.fits_vram === false
          ? `<span class="model-badge warn">Exceeds ${vramBudget}GB</span>`
          : "";
        const quantBadge = m.quantization && m.quantization !== "—" ? `<span class="model-badge">${escapeHtml(m.quantization)}</span>` : "";
        const metaParts = [m.provider_label];
        if (m.parameter_size && m.parameter_size !== "—") metaParts.push(m.parameter_size);
        if (m.size_label && m.size_label !== "—") metaParts.push(m.size_label);
        metaParts.push(m.project_role);

        const preloadBtn =
          m.provider === "ollama" && m.runnable && !m.loaded_in_vram
            ? `<button class="model-preload-btn" data-preload-name="${escapeHtml(m.name)}" title="Warm up in VRAM">Load</button>`
            : "";

        return `
          <div class="model-row ${isSelected ? "selected" : ""} ${m.runnable ? "" : "disabled"}" data-model-id="${escapeHtml(m.id)}" role="button" tabindex="0">
            <span class="model-row-icon">${iconHtml}</span>
            <span class="model-row-main">
              <span class="model-row-top">
                <span class="model-row-name">${escapeHtml(m.display_name || m.name)}</span>
                ${vramBadge}
                ${quantBadge}
              </span>
              <span class="model-row-meta">
                <span>${escapeHtml(metaParts.join(" · "))}</span>
              </span>
            </span>
            ${preloadBtn}
            <span class="model-check">${isSelected ? ICONS.check : ""}</span>
          </div>
        `;
      })
      .join("");

  const bannerStartBtn = container.querySelector("#startOllamaBannerBtn");
  if (bannerStartBtn) {
    bannerStartBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      handleStartOllamaClick(bannerStartBtn);
    });
  }

  container.querySelectorAll("[data-preload-name]").forEach((pbtn) => {
    pbtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const mname = pbtn.getAttribute("data-preload-name");
      pbtn.textContent = "Loading…";
      try {
        const res = await api.selectModel(mname, "ollama", true);
        showToast(res.message || `${mname} loaded into VRAM`);
        await refreshModels(false);
      } catch (err) {
        showToast(`Load failed: ${err.message}`);
        pbtn.textContent = "Load";
      }
    });
  });

  container.querySelectorAll(".model-row").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-model-id");
      const m = models.find((x) => x.id === id);
      if (!m) return;
      if (!m.runnable) {
        showToast(
          m.stopped_ollama
            ? "Click 'Start Ollama' above to run this model."
            : m.provider === "local_gguf" || m.provider === "hf_cache"
            ? "Cached on disk: serve with Ollama, llama.cpp, or LM Studio to chat."
            : "This is an embedding model and cannot be used for chat."
        );
        return;
      }
      state.selectedModel = m;
      await api.updateSettings({ demo_mode: false }).catch(() => {});
      $("demoModeCheckbox").checked = false;
      await api.selectModel(m.name, m.provider, false).catch(() => {});
      updateModelButtonsUI();
      closePopovers();
      showToast(`Active model: ${m.display_name || m.name}`);
    });
  });
}

/* ==========================================================================
   Connectors Dropdown & Composer Active Chips
   ========================================================================== */
async function toggleConnector(connectorId, forceState = null) {
  const c = state.connectors.find((x) => x.id === connectorId);
  if (!c) return;
  const next = forceState !== null ? Boolean(forceState) : !c.enabled;
  c.enabled = next;
  renderComposerConnectorsAndFiles();
  if (state.openPopover === "connectors") renderConnectorsPopover();
  try {
    await api.updateConnector(connectorId, { enabled: next });
  } catch (err) {
    c.enabled = !next;
    renderComposerConnectorsAndFiles();
    showToast(`Failed to update connector: ${err.message}`);
  }
}

function renderConnectorsPopover() {
  const container = $("connectorsListContainer");
  container.innerHTML = state.connectors
    .map(
      (c) => `
      <div class="popover-menu-row ${c.enabled ? "active" : ""}" data-connector-row="${escapeHtml(c.id)}" role="button" tabindex="0">
        <span class="row-icon">${getConnectorIcon(c.icon)}</span>
        <span class="row-body">
          <span class="row-title">${escapeHtml(c.name)}</span>
          <span class="row-desc">${escapeHtml(c.description)}</span>
        </span>
        <input type="checkbox" class="chatgpt-switch" ${c.enabled ? "checked" : ""} aria-label="Toggle ${escapeHtml(c.name)}" />
      </div>
    `
    )
    .join("");

  container.querySelectorAll("[data-connector-row]").forEach((row) => {
    const cid = row.getAttribute("data-connector-row");
    const chk = row.querySelector("input");
    row.addEventListener("click", (e) => {
      if (e.target === chk) return;
      toggleConnector(cid);
    });
    chk.addEventListener("change", () => toggleConnector(cid, chk.checked));
  });
}

function renderComposerConnectorsAndFiles() {
  const active = state.connectors.filter((c) => c.enabled);

  // Sidebar & composer count badges
  $("sidebarConnectorCount").textContent = String(active.length);
  const countBadge = $("composerConnectorsCount");
  countBadge.textContent = String(active.length);
  countBadge.classList.toggle("hidden", active.length === 0);
  $("connectorsDropdownBtn").classList.toggle("active", active.length > 0);

  // Active connector chips inside composer
  const connRow = $("composerActiveConnectorsRow");
  if (active.length === 0) {
    connRow.classList.add("hidden");
    connRow.innerHTML = "";
  } else {
    connRow.classList.remove("hidden");
    connRow.innerHTML = active
      .map(
        (c) => `
        <span class="connector-chip">
          ${getConnectorIcon(c.icon)}
          <span>${escapeHtml(c.name)}</span>
          <button class="chip-remove-btn" data-remove-conn="${escapeHtml(c.id)}" title="Disable ${escapeHtml(c.name)}">
            ${ICONS.close}
          </button>
        </span>
      `
      )
      .join("");
    connRow.querySelectorAll("[data-remove-conn]").forEach((btn) => {
      btn.addEventListener("click", () => toggleConnector(btn.getAttribute("data-remove-conn"), false));
    });
  }

  // Attached file chips inside composer
  const filesRow = $("composerAttachmentsRow");
  if (state.pendingFiles.length === 0) {
    filesRow.classList.add("hidden");
    filesRow.innerHTML = "";
  } else {
    filesRow.classList.remove("hidden");
    filesRow.innerHTML = state.pendingFiles
      .map(
        (f) => `
        <span class="file-chip">
          ${
            f.is_image
              ? `<img class="file-thumb" src="/api/files/${encodeURIComponent(f.id)}/raw" alt="" />`
              : `<span>${ICONS.files}</span>`
          }
          <span class="file-chip-name" title="${escapeHtml(f.filename)}">${escapeHtml(f.filename)}</span>
          <span style="color:var(--text-muted);font-size:11px;">${formatBytes(f.size_bytes)}</span>
          <button class="chip-remove-btn" data-remove-file="${escapeHtml(f.id)}" title="Remove attachment">
            ${ICONS.close}
          </button>
        </span>
      `
      )
      .join("");
    filesRow.querySelectorAll("[data-remove-file]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const fid = btn.getAttribute("data-remove-file");
        state.pendingFiles = state.pendingFiles.filter((f) => f.id !== fid);
        renderComposerConnectorsAndFiles();
        updateSendButtonState();
      });
    });
  }
}

/* ==========================================================================
   Chat History Sidebar & Navigation
   ========================================================================== */
function groupChatsByDate(chats) {
  const now = Date.now() / 1000;
  const day = 86400;
  const groups = {
    Pinned: [],
    Today: [],
    Yesterday: [],
    "Previous 7 Days": [],
    Older: [],
  };
  for (const c of chats) {
    if (c.pinned) {
      groups.Pinned.push(c);
      continue;
    }
    const age = now - (c.updated_at || c.created_at || now);
    if (age < day) groups.Today.push(c);
    else if (age < 2 * day) groups.Yesterday.push(c);
    else if (age < 7 * day) groups["Previous 7 Days"].push(c);
    else groups.Older.push(c);
  }
  return groups;
}

async function refreshChats() {
  try {
    const res = await api.getChats();
    state.chats = res.chats || [];
    renderChatHistory();
  } catch (err) {
    showToast(`Could not load chats: ${err.message}`);
  }
}

function renderChatHistory() {
  const container = $("chatHistoryList");
  if (!state.chats.length) {
    container.innerHTML = `<div style="padding:18px 12px;font-size:12.5px;color:var(--text-muted);">No conversations yet. Start chatting below!</div>`;
    return;
  }
  const groups = groupChatsByDate(state.chats);
  let html = "";
  for (const [label, items] of Object.entries(groups)) {
    if (!items.length) continue;
    html += `<div class="history-group-label">${escapeHtml(label)}</div>`;
    for (const c of items) {
      const active = c.id === state.currentChatId && !state.temporaryMode;
      html += `
        <div class="history-item ${active ? "active" : ""}" data-chat-id="${escapeHtml(c.id)}">
          ${c.pinned ? `<span class="history-pin-icon">${ICONS.pin}</span>` : ""}
          <span class="history-item-title">${escapeHtml(c.title || "New chat")}</span>
          <button class="history-more-btn" data-chat-menu="${escapeHtml(c.id)}" title="Chat options">${ICONS.more}</button>
        </div>
      `;
    }
  }
  container.innerHTML = html;

  container.querySelectorAll(".history-item").forEach((el) => {
    const cid = el.getAttribute("data-chat-id");
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-chat-menu]")) return;
      loadChat(cid);
    });
  });

  container.querySelectorAll("[data-chat-menu]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openChatContextMenu(btn.getAttribute("data-chat-menu"), btn);
    });
  });
}

function openChatContextMenu(chatId, anchorEl) {
  document.querySelectorAll(".context-menu").forEach((n) => n.remove());
  const chat = state.chats.find((c) => c.id === chatId);
  if (!chat) return;

  const menu = document.createElement("div");
  menu.className = "context-menu";
  menu.innerHTML = `
    <button data-act="pin">${ICONS.pin}<span>${chat.pinned ? "Unpin chat" : "Pin chat"}</span></button>
    <button data-act="rename">${ICONS.edit}<span>Rename</span></button>
    <button data-act="export-md">${ICONS.download}<span>Export Markdown</span></button>
    <button data-act="export-json">${ICONS.download}<span>Export JSON</span></button>
    <button data-act="delete" class="danger">${ICONS.trash}<span>Delete</span></button>
  `;
  document.body.appendChild(menu);

  const rect = anchorEl.getBoundingClientRect();
  menu.style.left = `${Math.min(window.innerWidth - 185, rect.left)}px`;
  menu.style.top = `${Math.min(window.innerHeight - 210, rect.bottom + 4)}px`;

  const closeMenu = () => menu.remove();
  setTimeout(() => document.addEventListener("click", closeMenu, { once: true }), 10);

  menu.querySelector('[data-act="pin"]').addEventListener("click", async () => {
    await api.updateChat(chatId, { pinned: !chat.pinned });
    await refreshChats();
  });
  menu.querySelector('[data-act="rename"]').addEventListener("click", async () => {
    const title = prompt("Rename conversation:", chat.title);
    if (title && title.trim()) {
      await api.updateChat(chatId, { title: title.trim() });
      await refreshChats();
    }
  });
  menu.querySelector('[data-act="export-md"]').addEventListener("click", () => {
    window.open(`/api/chats/${encodeURIComponent(chatId)}/export?format=md`, "_blank");
  });
  menu.querySelector('[data-act="export-json"]').addEventListener("click", () => {
    window.open(`/api/chats/${encodeURIComponent(chatId)}/export?format=json`, "_blank");
  });
  menu.querySelector('[data-act="delete"]').addEventListener("click", async () => {
    await api.deleteChat(chatId);
    if (state.currentChatId === chatId) {
      startNewChat();
    }
    await refreshChats();
    showToast("Chat deleted");
  });
}

async function loadChat(chatId) {
  if (state.isStreaming) return;
  try {
    const chat = await api.getChat(chatId);
    state.temporaryMode = false;
    $("tempChatBtn").classList.remove("active");
    $("tempChatBanner").classList.add("hidden");
    state.currentChatId = chat.id;
    state.messages = chat.messages || [];
    state.currentSteps = [];
    state.currentCitations = [];
    const lastAssistant = [...state.messages].reverse().find((m) => m.role === "assistant");
    if (lastAssistant?.citations?.length) {
      state.currentCitations = lastAssistant.citations;
    }
    const runsRes = await api.getRuns(chat.id).catch(() => ({ runs: [] }));
    if (runsRes.runs?.length) {
      state.currentSteps = runsRes.runs[0].steps || [];
    }
    renderMessages();
    renderChatHistory();
    renderInspector();
    if (window.innerWidth <= 900) setSidebarCollapsed(true);
  } catch (err) {
    showToast(`Failed to open chat: ${err.message}`);
  }
}

function startNewChat() {
  if (state.isStreaming && state.abortController) {
    stopStreaming();
  }
  state.currentChatId = null;
  state.messages = [];
  state.pendingFiles = [];
  state.currentSteps = [];
  state.currentCitations = [];
  state.pendingApproval = null;
  renderComposerConnectorsAndFiles();
  renderMessages();
  renderChatHistory();
  renderInspector();
  $("promptInput").focus();
}

/* ==========================================================================
   Message Rendering & Streaming Updates
   ========================================================================== */
function renderMessages() {
  const stage = $("chatStage");
  const container = $("messagesContainer");

  if (state.messages.length === 0) {
    stage.classList.add("empty-mode");
    $("emptyHeroTitle").textContent = state.temporaryMode ? "Temporary Chat" : "What can I help with?";
    container.innerHTML = "";
    return;
  }

  stage.classList.remove("empty-mode");
  container.innerHTML = "";

  state.messages.forEach((msg, idx) => {
    const isLast = idx === state.messages.length - 1;
    if (msg.role === "user") {
      container.appendChild(createUserMessageElement(msg));
    } else {
      container.appendChild(createAssistantMessageElement(msg, isLast));
    }
  });
  scrollToBottom();
}

function createUserMessageElement(msg) {
  const row = document.createElement("div");
  row.className = "msg-row-user";
  row.dataset.msgId = msg.id || "";

  if (msg.attachments && msg.attachments.length) {
    const strip = document.createElement("div");
    strip.className = "user-attachments-strip";
    strip.innerHTML = msg.attachments
      .map(
        (a) => `
        <span class="file-chip">
          ${
            a.is_image
              ? `<img class="file-thumb" src="/api/files/${encodeURIComponent(a.id)}/raw" alt="" />`
              : `<span>${ICONS.files}</span>`
          }
          <span class="file-chip-name">${escapeHtml(a.filename)}</span>
        </span>
      `
      )
      .join("");
    row.appendChild(strip);
  }

  const bubble = document.createElement("div");
  bubble.className = "user-bubble";
  bubble.textContent = msg.content || "";
  row.appendChild(bubble);

  const actions = document.createElement("div");
  actions.className = "msg-actions-row";
  actions.innerHTML = `
    <button class="msg-action-btn" data-act="copy" title="Copy prompt">${ICONS.copy}</button>
    ${msg.id && !state.temporaryMode ? `<button class="msg-action-btn" data-act="edit" title="Edit & resend">${ICONS.edit}</button>` : ""}
  `;
  actions.querySelector('[data-act="copy"]').addEventListener("click", () => {
    navigator.clipboard.writeText(msg.content || "");
    showToast("Copied to clipboard");
  });
  const editBtn = actions.querySelector('[data-act="edit"]');
  if (editBtn) {
    editBtn.addEventListener("click", () => {
      $("promptInput").value = msg.content || "";
      autoResizeInput();
      updateSendButtonState();
      $("promptInput").dataset.editMessageId = msg.id;
      $("promptInput").focus();
      showToast("Edit prompt above and press Enter to re-branch");
    });
  }
  row.appendChild(actions);
  return row;
}

function createAssistantMessageElement(msg, isLast) {
  const row = document.createElement("div");
  row.className = `msg-row-assistant ${isLast ? "last-msg" : ""}`;
  row.dataset.msgId = msg.id || "";

  const avatar = document.createElement("div");
  avatar.className = "assistant-avatar";
  avatar.innerHTML = ICONS.brand;
  row.appendChild(avatar);

  const body = document.createElement("div");
  body.className = "assistant-body";

  if (msg.model || msg.metadata?.task_verification) {
    const meta = document.createElement("div");
    meta.className = "assistant-meta-line";
    const parts = [];
    if (msg.model) parts.push(`<span>${escapeHtml(msg.model)}</span>`);
    if (msg.provider) parts.push(`<span>· ${escapeHtml(msg.provider)}</span>`);
    const verif = msg.metadata?.task_verification;
    if (verif === "passed") {
      parts.push(`<span class="verif-badge passed">Checks passed</span>`);
    } else if (verif === "failed") {
      parts.push(`<span class="verif-badge failed">Checks failed</span>`);
    } else if (msg.metadata?.backend === "xalgv") {
      parts.push(`<span class="verif-badge">XALGV Run</span>`);
    }
    meta.innerHTML = parts.join("");
    body.appendChild(meta);
  }

  // Tool / Connector activity strip
  const toolStrip = document.createElement("div");
  toolStrip.className = "tool-events-strip";
  if (!msg.tool_events || !msg.tool_events.length) {
    toolStrip.classList.add("hidden");
  } else {
    renderToolEventsInto(toolStrip, msg.tool_events);
  }
  body.appendChild(toolStrip);

  // Thinking accordion
  const thinkBox = document.createElement("div");
  thinkBox.className = `thinking-box ${msg._streaming && msg.thinking ? "open" : ""}`;
  if (!msg.thinking) thinkBox.classList.add("hidden");
  thinkBox.innerHTML = `
    <button class="thinking-toggle">
      <span class="chev">${ICONS.chevronRight}</span>
      <span class="think-label">${msg._streaming ? "Thinking…" : "Thought process"}</span>
    </button>
    <div class="thinking-content">${escapeHtml(msg.thinking || "")}</div>
  `;
  thinkBox.querySelector(".thinking-toggle").addEventListener("click", () => {
    thinkBox.classList.toggle("open");
  });
  body.appendChild(thinkBox);

  // Approval slot (for sandbox commands requiring permission)
  const approvalSlot = document.createElement("div");
  approvalSlot.className = "approval-slot hidden";
  body.appendChild(approvalSlot);

  // Markdown content
  const contentDiv = document.createElement("div");
  contentDiv.className = "markdown-body";
  contentDiv.innerHTML = renderMarkdown(msg.content || "") + (msg._streaming ? `<span class="streaming-cursor"></span>` : "");
  bindCodeCopyButtons(contentDiv);
  body.appendChild(contentDiv);

  // Citations strip
  const citationsBar = document.createElement("div");
  citationsBar.className = "citations-bar";
  if (!msg.citations || !msg.citations.length) {
    citationsBar.classList.add("hidden");
  } else {
    renderCitationsInto(citationsBar, msg.citations);
  }
  body.appendChild(citationsBar);

  // Action row
  const actions = document.createElement("div");
  actions.className = `msg-actions-row ${msg._streaming ? "hidden" : ""}`;
  actions.innerHTML = `
    <button class="msg-action-btn" data-act="copy" title="Copy response">${ICONS.copy}</button>
    <button class="msg-action-btn" data-act="speak" title="Read aloud">${ICONS.volume}</button>
    ${msg.id && !state.temporaryMode ? `<button class="msg-action-btn" data-act="regen" title="Regenerate">${ICONS.rotate}</button>` : ""}
    <button class="msg-action-btn" data-act="up" title="Good response">${ICONS.thumbsUp}</button>
    <button class="msg-action-btn" data-act="down" title="Bad response">${ICONS.thumbsDown}</button>
    <button class="msg-action-btn" data-act="trace" title="Inspect agent steps">${ICONS.activity}</button>
  `;
  actions.querySelector('[data-act="copy"]').addEventListener("click", () => {
    navigator.clipboard.writeText(msg.content || "");
    showToast("Response copied");
  });
  actions.querySelector('[data-act="speak"]').addEventListener("click", () => {
    if (!("speechSynthesis" in window)) {
      showToast("Speech synthesis not supported in this browser");
      return;
    }
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(msg.content || "");
    window.speechSynthesis.speak(utter);
  });
  const regenBtn = actions.querySelector('[data-act="regen"]');
  if (regenBtn) {
    regenBtn.addEventListener("click", () => regenerateMessage(msg.id));
  }
  actions.querySelector('[data-act="up"]').addEventListener("click", () => showToast("Feedback recorded"));
  actions.querySelector('[data-act="down"]').addEventListener("click", () => showToast("Feedback recorded"));
  actions.querySelector('[data-act="trace"]').addEventListener("click", () => {
    if (msg.citations?.length) state.currentCitations = msg.citations;
    setInspectorOpen(true);
  });
  body.appendChild(actions);

  row.appendChild(body);
  row._refs = { toolStrip, thinkBox, approvalSlot, contentDiv, citationsBar, actions };
  return row;
}

function renderToolEventsInto(container, events) {
  container.classList.remove("hidden");
  container.innerHTML = events
    .map((ev) => {
      const icon = ev.connector === "web_search"
        ? ICONS.globe
        : ev.connector === "files_rag"
        ? ICONS.files
        : ev.connector === "sandbox_terminal"
        ? ICONS.terminal
        : ICONS.compass;
      return `<span class="tool-event-pill ${ev.status === "running" ? "running" : ""}">${icon}<span>${escapeHtml(ev.label)}</span></span>`;
    })
    .join("");
}

function renderCitationsInto(container, citations) {
  container.classList.remove("hidden");
  const links = citations
    .slice(0, 4)
    .map((c) => {
      if (c.url) {
        return `<a class="source-mini-link" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer">${ICONS.globe}<span>${escapeHtml(c.title || c.url)}</span></a>`;
      }
      return `<span class="source-mini-link">${ICONS.files}<span>${escapeHtml(c.title || c.source)}</span></span>`;
    })
    .join("");

  container.innerHTML = `
    <button class="sources-pill-btn">${ICONS.files}<span>Sources (${citations.length})</span></button>
    ${links}
  `;
  container.querySelector(".sources-pill-btn").addEventListener("click", () => {
    state.currentCitations = citations;
    state.inspectorTab = "sources";
    setInspectorOpen(true);
  });
}

function bindCodeCopyButtons(root) {
  root.querySelectorAll("[data-copy-code]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pre = btn.closest(".code-block-wrap")?.querySelector("pre");
      if (!pre) return;
      navigator.clipboard.writeText(pre.textContent || "");
      const label = btn.querySelector("span");
      if (label) {
        label.textContent = "Copied!";
        setTimeout(() => (label.textContent = "Copy code"), 1400);
      }
    });
  });
}

function scrollToBottom(force = false) {
  const scroller = $("messagesScroll");
  if (!scroller) return;
  const nearBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
  if (force || nearBottom) {
    scroller.scrollTop = scroller.scrollHeight;
  }
}

/* ==========================================================================
   Sending & Streaming Chat
   ========================================================================== */
function updateSendButtonState() {
  const btn = $("sendOrStopBtn");
  const iconSlot = $("sendBtnIcon");
  if (state.isStreaming) {
    btn.disabled = false;
    btn.title = "Stop generating";
    iconSlot.innerHTML = ICONS.stop;
    $("killSwitchBtn").classList.remove("hidden");
  } else {
    const hasText = $("promptInput").value.trim().length > 0;
    const hasFiles = state.pendingFiles.length > 0;
    btn.disabled = !(hasText || hasFiles);
    btn.title = "Send message";
    iconSlot.innerHTML = ICONS.arrowUp;
    $("killSwitchBtn").classList.add("hidden");
  }
}

async function stopStreaming() {
  if (state.activeRunId) {
    await api.stopRun(state.activeRunId).catch(() => {});
  }
  if (state.abortController) {
    state.abortController.abort();
  }
}

async function sendMessage(overrideOptions = {}) {
  if (state.isStreaming) return;
  const input = $("promptInput");
  const prompt = overrideOptions.prompt !== undefined ? overrideOptions.prompt : input.value.trim();
  const editMessageId = overrideOptions.editMessageId || input.dataset.editMessageId || "";
  const regenerateFromId = overrideOptions.regenerateFromId || "";

  if (!prompt && !regenerateFromId && state.pendingFiles.length === 0) return;

  const execMode = state.settings.execution_mode || "auto";
  const xalgvOnline = Boolean(state.xalgvStatus?.ui?.online);
  if (!state.selectedModel && !state.settings.demo_mode && !(execMode !== "direct" && xalgvOnline)) {
    showToast("Select a local LLM model (or start XALGV / Preview Mode) first.");
    toggleModelsPopover($("headerModelBtn"));
    return;
  }

  const enabledConnectorIds = state.connectors.filter((c) => c.enabled).map((c) => c.id);
  const fileIds = state.pendingFiles.map((f) => f.id);
  const attachmentsSnapshot = [...state.pendingFiles];

  if (!regenerateFromId) {
    if (editMessageId) {
      const idx = state.messages.findIndex((m) => m.id === editMessageId);
      if (idx !== -1) state.messages = state.messages.slice(0, idx);
      delete input.dataset.editMessageId;
    }
    state.messages.push({
      id: "",
      role: "user",
      content: prompt,
      attachments: attachmentsSnapshot,
    });
    input.value = "";
    autoResizeInput();
    state.pendingFiles = [];
    renderComposerConnectorsAndFiles();
  }

  const assistantMsg = {
    id: "",
    role: "assistant",
    content: "",
    thinking: "",
    model: state.selectedModel?.name || "local-ui-preview",
    provider: state.selectedModel?.provider || "demo",
    tool_events: [],
    citations: [],
    _streaming: true,
  };
  state.messages.push(assistantMsg);
  state.currentSteps = [];
  state.isStreaming = true;
  state.abortController = new AbortController();
  updateSendButtonState();
  renderMessages();
  scrollToBottom(true);

  const liveRow = $("messagesContainer").lastElementChild;
  const refs = liveRow?._refs;

  const payload = {
    chat_id: state.temporaryMode ? "" : state.currentChatId || "",
    prompt,
    model: state.selectedModel?.name || "",
    provider: state.selectedModel?.provider || (state.settings.demo_mode ? "demo" : ""),
    endpoint: state.selectedModel?.endpoint || "",
    execution_mode: state.settings.execution_mode || "auto",
    connectors: enabledConnectorIds,
    file_ids: fileIds,
    temporary: state.temporaryMode,
    history: state.temporaryMode ? state.messages.slice(0, -1) : undefined,
    regenerate_from_id: regenerateFromId,
    edit_message_id: editMessageId,
  };

  try {
    let liveConnectorMap = {};
    await api.streamChat(
      payload,
      (evName, data) => {
        if (evName === "meta") {
          state.activeRunId = data.run_id;
          if (!state.temporaryMode && data.chat_id) {
            state.currentChatId = data.chat_id;
          }
        } else if (evName === "step") {
          state.currentSteps.push(data);
          renderInspector();
        } else if (evName === "connector_status") {
          liveConnectorMap[data.connector] = data;
          assistantMsg.tool_events = Object.values(liveConnectorMap);
          if (refs) renderToolEventsInto(refs.toolStrip, assistantMsg.tool_events);
        } else if (evName === "approval_request") {
          showApprovalCardInRow(refs, data);
          setInspectorOpen(true);
        } else if (evName === "thinking_delta") {
          assistantMsg.thinking += data.delta || "";
          if (refs) {
            refs.thinkBox.classList.remove("hidden");
            refs.thinkBox.classList.add("open");
            refs.thinkBox.querySelector(".thinking-content").textContent = assistantMsg.thinking;
            scrollToBottom();
          }
        } else if (evName === "content_delta") {
          assistantMsg.content += data.delta || "";
          if (refs) {
            refs.contentDiv.innerHTML = renderMarkdown(assistantMsg.content) + `<span class="streaming-cursor"></span>`;
            scrollToBottom();
          }
        } else if (evName === "done") {
          assistantMsg._streaming = false;
          assistantMsg.citations = data.citations || [];
          assistantMsg.tool_events = data.tool_events || assistantMsg.tool_events;
          assistantMsg.metadata = data.metadata || assistantMsg.metadata || {};
          if (data.message?.id) assistantMsg.id = data.message.id;
          if (data.message?.model) assistantMsg.model = data.message.model;
          if (data.message?.provider) assistantMsg.provider = data.message.provider;
          state.currentCitations = assistantMsg.citations;
          if (refs) {
            refs.thinkBox.querySelector(".think-label").textContent = "Thought process";
            refs.thinkBox.classList.remove("open");
            refs.contentDiv.innerHTML = renderMarkdown(assistantMsg.content);
            bindCodeCopyButtons(refs.contentDiv);
            refs.actions.classList.remove("hidden");
            if (assistantMsg.citations.length) {
              renderCitationsInto(refs.citationsBar, assistantMsg.citations);
            }
          }
          if (assistantMsg.metadata?.backend === "xalgv") {
            renderMessages();
          }
        } else if (evName === "error") {
          assistantMsg._streaming = false;
          assistantMsg.content += `\n\n> **Error:** ${data.message || "Unknown streaming error"}`;
          if (refs) {
            refs.contentDiv.innerHTML = renderMarkdown(assistantMsg.content);
          }
          showToast(data.message || "Error during generation", 4500);
        }
      },
      state.abortController.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") {
      assistantMsg.content += `\n\n> **Connection error:** ${err.message}`;
      if (refs) refs.contentDiv.innerHTML = renderMarkdown(assistantMsg.content);
      showToast(err.message, 4500);
    }
  } finally {
    assistantMsg._streaming = false;
    state.isStreaming = false;
    state.activeRunId = null;
    state.abortController = null;
    updateSendButtonState();
    if (!state.temporaryMode) {
      await refreshChats();
      await refreshModels(false);
    }
    renderInspector();
  }
}

async function regenerateMessage(msgId) {
  const idx = state.messages.findIndex((m) => m.id === msgId);
  if (idx === -1) return;
  state.messages = state.messages.slice(0, idx);
  await sendMessage({ regenerateFromId: msgId, prompt: "" });
}

function showApprovalCardInRow(refs, approval) {
  if (!refs || !refs.approvalSlot) return;
  const slot = refs.approvalSlot;
  slot.classList.remove("hidden");
  slot.innerHTML = `
    <div class="approval-card">
      <div class="approval-card-header">
        <span>Permission Approval Required</span>
        <span class="tier-badge">${escapeHtml(approval.tier || "sandbox")}</span>
      </div>
      <div style="font-size:12.5px;color:var(--text-secondary);">Target: <code>${escapeHtml(approval.target || "sandbox")}</code></div>
      <div class="approval-cmd">${escapeHtml(approval.command)}</div>
      <div class="approval-actions">
        <button class="btn-approve">Approve &amp; Run</button>
        <button class="btn-deny">Deny</button>
      </div>
    </div>
  `;
  const approveBtn = slot.querySelector(".btn-approve");
  const denyBtn = slot.querySelector(".btn-deny");
  approveBtn.addEventListener("click", async () => {
    approveBtn.disabled = true;
    denyBtn.disabled = true;
    await api.approveRun(approval.run_id, true);
    slot.innerHTML = `<div class="tool-event-pill">${ICONS.check}<span>Approved execution of command</span></div>`;
  });
  denyBtn.addEventListener("click", async () => {
    approveBtn.disabled = true;
    denyBtn.disabled = true;
    await api.approveRun(approval.run_id, false);
    slot.innerHTML = `<div class="tool-event-pill">${ICONS.close}<span>Execution denied by user</span></div>`;
  });
}

/* ==========================================================================
   Right Inspector Drawer (Control Loop, Sources, Artifacts)
   ========================================================================== */
function setInspectorOpen(open) {
  state.inspectorOpen = open;
  $("inspectorDrawer").classList.toggle("hidden", !open);
  $("toggleInspectorBtn").classList.toggle("active", open);
  if (open) renderInspector();
}

async function renderInspector() {
  $("inspectorStepBadge").textContent = String(state.currentSteps.length);
  $("inspectorStepBadge").classList.toggle("hidden", state.currentSteps.length === 0);

  // Highlight active loop phase
  const lastPhase = state.currentSteps.length ? state.currentSteps[state.currentSteps.length - 1].phase : "";
  document.querySelectorAll(".loop-node").forEach((n) => {
    const ph = n.getAttribute("data-phase") || "";
    n.classList.toggle("active", lastPhase.toLowerCase().includes(ph.toLowerCase()));
  });

  if (!state.inspectorOpen) return;
  const body = $("inspectorBody");

  if (state.inspectorTab === "steps") {
    if (!state.currentSteps.length) {
      body.innerHTML = `<div class="inspector-empty">No steps recorded in the active session yet.</div>`;
      return;
    }
    body.innerHTML = state.currentSteps
      .map(
        (s) => `
        <div class="step-card">
          <div class="step-card-top">
            <span>${escapeHtml(s.phase)}</span>
            <span class="step-status ${escapeHtml(s.status)}">${escapeHtml(s.status)}</span>
          </div>
          <div class="step-detail">${escapeHtml(s.detail)}</div>
        </div>
      `
      )
      .join("");
  } else if (state.inspectorTab === "sources") {
    if (!state.currentCitations.length) {
      body.innerHTML = `<div class="inspector-empty">Enable <b>Web search</b> or <b>Files &amp; Knowledge</b> to view retrieved source citations here.</div>`;
      return;
    }
    body.innerHTML = state.currentCitations
      .map(
        (c) => `
        <div class="step-card">
          <div class="step-card-top">
            <span>${escapeHtml(c.title || "Source")}</span>
            <span class="step-status">${escapeHtml(c.source || "")}</span>
          </div>
          ${c.url ? `<div style="margin-bottom:4px;"><a href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer" style="color:#60a5fa;font-size:12px;">${escapeHtml(c.url)}</a></div>` : ""}
          <div class="step-detail">${escapeHtml(c.snippet || "")}</div>
        </div>
      `
      )
      .join("");
  } else if (state.inspectorTab === "artifacts") {
    const [res, xws] = await Promise.all([
      api.getArtifacts().catch(() => ({ artifacts: [] })),
      api.getXalgvWorkspace().catch(() => ({ files: [] })),
    ]);
    const localList = res.artifacts || [];
    const xList = xws.files || [];
    const list = [...localList, ...xList];
    if (!list.length) {
      body.innerHTML = `<div class="inspector-empty">No artifacts saved in <code>./artifacts/</code> or <code>XALGV/workspace/</code> yet.</div>`;
      return;
    }
    body.innerHTML = list
      .map(
        (a) => `
        <div class="step-card">
          <div class="step-card-top">
            <span style="overflow:hidden;text-overflow:ellipsis;">${escapeHtml(a.path || a.name)}</span>
            <a href="${escapeHtml(a.url)}" target="_blank" class="btn-secondary" style="padding:2px 8px;font-size:11.5px;flex-shrink:0;">Open</a>
          </div>
          <div class="step-detail">${formatBytes(a.size_bytes)}${a.source ? ` · ${escapeHtml(a.source)}` : ""}</div>
          ${a.is_image ? `<a href="${escapeHtml(a.url)}" target="_blank"><img class="artifact-thumb" src="${escapeHtml(a.url)}" alt="" loading="lazy" /></a>` : ""}
        </div>
      `
      )
      .join("");
  } else if (state.inspectorTab === "xalgv") {
    const st = await api.getXalgvStatus().catch(() => state.xalgvStatus);
    if (st) {
      state.xalgvStatus = st;
      updateXalgvPillUI();
    }
    const runsRes = await api.getXalgvRuns().catch(() => ({ runs: [] }));
    const xRuns = runsRes.runs || [];
    const execMode = state.settings.execution_mode || "auto";

    const svcRow = (label, svc) => {
      const online = Boolean(svc?.online);
      return `
        <div class="step-card" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <div>
            <div style="font-weight:600;">${escapeHtml(label)}</div>
            <div class="step-detail" style="font-size:11.5px;">${escapeHtml(svc?.url || "")}</div>
          </div>
          <span class="step-status ${online ? "done" : ""}">${online ? "Online" : "Offline"}</span>
        </div>
      `;
    };

    const startHtml =
      st && !st.ui?.online
        ? `
        <div class="no-models-card" style="margin:0;">
          <strong>Start XALGV Backend</strong>
          <div style="font-size:12px;">Run inside <code>XALGV/</code> to enable full agent tool loops:</div>
          <div class="no-models-cmd-row">
            <span>python -m local_agent.ui</span>
            <button id="copyXalgvCmdBtn" class="tiny-text-btn" style="font-weight:600;">Copy</button>
          </div>
          ${
            st.can_auto_start
              ? `<button id="startXalgvDrawerBtn" class="btn-primary" style="padding:6px 12px;font-size:12px;">Start XALGV (:7860)</button>`
              : `<div style="font-size:11.5px;color:var(--text-muted);">Install XALGV dependencies in <code>XALGV/.venv</code> to enable 1-click start.</div>`
          }
        </div>
      `
        : "";

    const vncBtn = st?.novnc?.online
      ? `<a href="${escapeHtml(st.novnc.url)}" target="_blank" rel="noopener noreferrer" class="btn-primary" style="text-align:center;text-decoration:none;display:block;">Open Live Browser Desktop (noVNC)</a>`
      : "";

    body.innerHTML = `
      <div class="step-card">
        <div class="step-card-top">
          <span>Execution Mode</span>
        </div>
        <select id="drawerExecModeSelect" style="width:100%;margin-top:6px;padding:7px 9px;border-radius:8px;border:1px solid var(--border-strong);background:var(--bg-main);font-size:12.5px;">
          <option value="auto" ${execMode === "auto" ? "selected" : ""}>Auto (XALGV Agent when online, else Direct LLM)</option>
          <option value="xalgv" ${execMode === "xalgv" ? "selected" : ""}>XALGV Agent Backend (:7860)</option>
          <option value="direct" ${execMode === "direct" ? "selected" : ""}>Direct Local LLM Chat</option>
        </select>
      </div>
      ${startHtml}
      ${vncBtn}
      ${svcRow("XALGV UI Backend", st?.ui)}
      ${svcRow("Docker Sandbox API", st?.sandbox)}
      ${svcRow("SearXNG Search", st?.searxng)}
      ${svcRow("noVNC Desktop", st?.novnc)}
      ${svcRow("Ollama Server", st?.ollama)}
      <div style="font-size:12px;font-weight:600;color:var(--text-muted);margin-top:6px;">Recent XALGV DB Runs (${xRuns.length})</div>
      ${
        xRuns.length
          ? xRuns
              .slice(0, 8)
              .map(
                (r) => `
              <div class="step-card">
                <div class="step-card-top">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:210px;">${escapeHtml(r.goal)}</span>
                  <span class="step-status ${r.status === "completed" ? "done" : r.status === "failed" ? "failed" : ""}">${escapeHtml(r.status)}</span>
                </div>
                <div class="step-detail">${escapeHtml((r.steps || []).length)} step(s) · ${escapeHtml(r.run_id.slice(0, 8))}</div>
              </div>
            `
              )
              .join("")
          : `<div class="inspector-empty" style="padding:12px;">No runs recorded in XALGV database yet.</div>`
      }
    `;

    body.querySelector("#drawerExecModeSelect")?.addEventListener("change", async (e) => {
      state.settings = await api.updateSettings({ execution_mode: e.target.value }).catch(() => ({
        ...state.settings,
        execution_mode: e.target.value,
      }));
      showToast(`Execution mode: ${e.target.value}`);
    });
    body.querySelector("#copyXalgvCmdBtn")?.addEventListener("click", () => {
      navigator.clipboard.writeText("python -m local_agent.ui");
      showToast("Command copied");
    });
    body.querySelector("#startXalgvDrawerBtn")?.addEventListener("click", async (e) => {
      const b = e.target;
      b.disabled = true;
      b.textContent = "Starting…";
      try {
        const res = await api.startXalgv();
        state.xalgvStatus = res;
        updateXalgvPillUI();
        showToast(res.message || "Started XALGV");
        await refreshModels(false);
        renderInspector();
      } catch (err) {
        showToast(err.message);
      }
    });
  }
}

async function refreshXalgvStatus() {
  try {
    state.xalgvStatus = await api.getXalgvStatus();
    updateXalgvPillUI();
  } catch {
    state.xalgvStatus = null;
  }
}

function updateXalgvPillUI() {
  const dot = $("xalgvStatusDot");
  const lbl = $("xalgvStatusLabel");
  const pill = $("xalgvStatusPill");
  if (!dot || !lbl || !pill) return;
  dot.className = "model-status-dot small";
  const online = Boolean(state.xalgvStatus?.ui?.online);
  if (online) {
    dot.classList.add("loaded");
    lbl.textContent = "XALGV Ready";
    pill.classList.add("active");
  } else {
    dot.classList.add("demo");
    lbl.textContent = "XALGV";
    pill.classList.remove("active");
  }
}

/* ==========================================================================
   Modals (Search, Connectors Manager, Files & Artifacts, Skills, Settings)
   ========================================================================== */
function openModal(title, htmlContent, onMount) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = htmlContent;
  $("modalBackdrop").classList.remove("hidden");
  hydrateIcons($("modalBody"));
  if (onMount) onMount($("modalBody"));
}

function closeModal() {
  $("modalBackdrop").classList.add("hidden");
  $("modalBody").innerHTML = "";
}

async function openSearchModal() {
  openModal(
    "Search chats",
    `
      <div class="popover-search-wrap" style="margin:0;">
        <span>${ICONS.search}</span>
        <input id="modalChatSearchInput" type="text" placeholder="Search conversation titles and messages…" />
      </div>
      <div id="modalSearchResults" style="display:flex;flex-direction:column;gap:6px;max-height:52vh;overflow-y:auto;"></div>
    `,
    async (root) => {
      const inp = root.querySelector("#modalChatSearchInput");
      const out = root.querySelector("#modalSearchResults");
      const runSearch = async (q) => {
        const res = await api.getChats(q);
        const list = res.chats || [];
        if (!list.length) {
          out.innerHTML = `<div style="color:var(--text-muted);font-size:13px;padding:12px;">No matching conversations found.</div>`;
          return;
        }
        out.innerHTML = list
          .map(
            (c) => `
            <button class="modal-card" data-open-cid="${escapeHtml(c.id)}" style="width:100%;text-align:left;">
              <div>
                <div style="font-weight:600;font-size:13.5px;">${escapeHtml(c.title)}</div>
                <div style="font-size:12px;color:var(--text-muted);">${escapeHtml(c.model || "No model")}</div>
              </div>
              <span style="font-size:12px;color:var(--text-secondary);">Open</span>
            </button>
          `
          )
          .join("");
        out.querySelectorAll("[data-open-cid]").forEach((btn) => {
          btn.addEventListener("click", () => {
            closeModal();
            loadChat(btn.getAttribute("data-open-cid"));
          });
        });
      };
      inp.addEventListener("input", () => runSearch(inp.value));
      await runSearch("");
      inp.focus();
    }
  );
}

function openConnectorsManagerModal() {
  openModal(
    "Connectors & MCP Tools",
    `<div style="font-size:13px;color:var(--text-secondary);">Enable or disable capabilities for the autonomous agent. Active connectors appear inside your composer bar.</div>
     <div id="modalConnectorsList" style="display:flex;flex-direction:column;gap:10px;"></div>`,
    (root) => {
      const listEl = root.querySelector("#modalConnectorsList");
      listEl.innerHTML = state.connectors
        .map(
          (c) => `
          <div class="modal-card">
            <div style="display:flex;align-items:flex-start;gap:10px;">
              <span class="row-icon" style="margin-top:2px;">${getConnectorIcon(c.icon)}</span>
              <div>
                <div style="font-weight:600;font-size:13.5px;">${escapeHtml(c.name)} <span class="model-badge">${escapeHtml(c.permission_tier)}</span></div>
                <div style="font-size:12.5px;color:var(--text-secondary);margin-top:2px;">${escapeHtml(c.description)}</div>
              </div>
            </div>
            <input type="checkbox" class="chatgpt-switch" data-mconn="${escapeHtml(c.id)}" ${c.enabled ? "checked" : ""} />
          </div>
        `
        )
        .join("");
      listEl.querySelectorAll("[data-mconn]").forEach((chk) => {
        chk.addEventListener("change", () => toggleConnector(chk.getAttribute("data-mconn"), chk.checked));
      });
    }
  );
}

async function openFilesModal() {
  const [filesRes, artRes, xwsRes] = await Promise.all([
    api.getFiles(),
    api.getArtifacts(),
    api.getXalgvWorkspace().catch(() => ({ files: [] })),
  ]);
  state.uploadedFiles = filesRes.files || [];
  const artifacts = artRes.artifacts || [];
  const xalgvFiles = xwsRes.files || [];
  $("sidebarFilesCount").textContent = String(state.uploadedFiles.length);
  $("sidebarFilesCount").classList.toggle("hidden", state.uploadedFiles.length === 0);

  openModal(
    "Files & Artifacts Library",
    `
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:13px;color:var(--text-secondary);">Uploaded documents are indexed for the <b>Files &amp; Knowledge</b> connector and staged in <code>XALGV/workspace/uploads/</code>.</span>
        <button id="modalUploadTrigger" class="btn-primary">Upload file</button>
      </div>
      <div id="modalFilesList" style="display:flex;flex-direction:column;gap:8px;">
        ${
          state.uploadedFiles.length
            ? state.uploadedFiles
                .map(
                  (f) => `
              <div class="modal-card">
                <div>
                  <div style="font-weight:600;font-size:13.5px;">${escapeHtml(f.filename)}</div>
                  <div style="font-size:12px;color:var(--text-muted);">${formatBytes(f.size_bytes)} · ${escapeHtml(f.mime_type)}</div>
                </div>
                <div style="display:flex;gap:6px;">
                  <button class="btn-secondary" data-attach-fid="${escapeHtml(f.id)}">Attach</button>
                  <button class="btn-secondary" data-del-fid="${escapeHtml(f.id)}">Delete</button>
                </div>
              </div>
            `
                )
                .join("")
            : `<div style="color:var(--text-muted);font-size:13px;">No uploaded files yet.</div>`
        }
      </div>
      <h3 style="margin:8px 0 0;font-size:14px;">XALGV Workspace Files (${xalgvFiles.length})</h3>
      <div style="display:flex;flex-direction:column;gap:8px;">
        ${
          xalgvFiles.length
            ? xalgvFiles
                .slice(0, 20)
                .map(
                  (f) => `
              <div class="modal-card">
                <div>
                  <div style="font-weight:600;font-size:13px;">${escapeHtml(f.path)}</div>
                  <div style="font-size:12px;color:var(--text-muted);">${formatBytes(f.size_bytes)}</div>
                </div>
                <a class="btn-secondary" href="${escapeHtml(f.url)}" target="_blank">Open</a>
              </div>
            `
                )
                .join("")
            : `<div style="color:var(--text-muted);font-size:13px;">No files in XALGV workspace yet.</div>`
        }
      </div>
      <h3 style="margin:8px 0 0;font-size:14px;">Generated Artifacts</h3>
      <div style="display:flex;flex-direction:column;gap:8px;">
        ${
          artifacts.length
            ? artifacts
                .map(
                  (a) => `
              <div class="modal-card">
                <span>${escapeHtml(a.name)} (${formatBytes(a.size_bytes)})</span>
                <a class="btn-secondary" href="${escapeHtml(a.url)}" target="_blank">Download</a>
              </div>
            `
                )
                .join("")
            : `<div style="color:var(--text-muted);font-size:13px;">No artifacts saved yet.</div>`
        }
      </div>
    `,
    (root) => {
      root.querySelector("#modalUploadTrigger").addEventListener("click", () => {
        closeModal();
        $("hiddenFileInput").click();
      });
      root.querySelectorAll("[data-attach-fid]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const f = state.uploadedFiles.find((x) => x.id === btn.getAttribute("data-attach-fid"));
          if (f && !state.pendingFiles.some((p) => p.id === f.id)) {
            state.pendingFiles.push(f);
            renderComposerConnectorsAndFiles();
            updateSendButtonState();
            showToast(`Attached ${f.filename}`);
            closeModal();
          }
        });
      });
      root.querySelectorAll("[data-del-fid]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api.deleteFile(btn.getAttribute("data-del-fid"));
          closeModal();
          openFilesModal();
        });
      });
    }
  );
}

async function openSkillsModal() {
  const res = await api.getSkills();
  state.skills = res.skills || [];
  openModal(
    "Skills Library (Procedural Memory)",
    `
      <div style="font-size:13px;color:var(--text-secondary);">Reusable parameterized workflows that configure connectors and prompt structure in one click.</div>
      <div style="display:flex;flex-direction:column;gap:8px;">
        ${state.skills
          .map(
            (s) => `
          <div class="modal-card" style="align-items:flex-start;">
            <div>
              <div style="font-weight:600;font-size:13.5px;">${escapeHtml(s.name)}</div>
              <div style="font-size:12.5px;color:var(--text-secondary);margin-top:2px;">${escapeHtml(s.description)}</div>
              <div style="font-size:11.5px;color:var(--text-muted);margin-top:4px;">Connectors: ${escapeHtml((s.connectors || []).join(", ") || "none")}</div>
            </div>
            <button class="btn-primary" data-use-skill="${escapeHtml(s.id)}">Use</button>
          </div>
        `
          )
          .join("")}
      </div>
    `,
    (root) => {
      root.querySelectorAll("[data-use-skill]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const sk = state.skills.find((x) => x.id === btn.getAttribute("data-use-skill"));
          if (!sk) return;
          for (const cid of sk.connectors || []) {
            await toggleConnector(cid, true);
          }
          $("promptInput").value = sk.prompt;
          autoResizeInput();
          updateSendButtonState();
          closeModal();
          $("promptInput").focus();
        });
      });
    }
  );
}

async function openSettingsModal() {
  const s = await api.getSettings();
  state.settings = s;
  openModal(
    "Workstation & Local LLM Settings",
    `
      <form id="settingsForm" class="form-grid">
        <div class="form-field">
          <label>Appearance Theme</label>
          <select name="theme">
            <option value="dark" ${s.theme === "dark" ? "selected" : ""}>Dark (ChatGPT Default)</option>
            <option value="light" ${s.theme === "light" ? "selected" : ""}>Light</option>
          </select>
        </div>
        <div class="form-field">
          <label>GPU VRAM Budget (GB)</label>
          <input name="vram_budget_gb" type="number" step="0.5" value="${escapeHtml(s.vram_budget_gb ?? 8)}" />
        </div>
        <div class="form-field">
          <label>Execution Backend Mode</label>
          <select name="execution_mode">
            <option value="auto" ${(s.execution_mode || "auto") === "auto" ? "selected" : ""}>Auto (XALGV Agent when online, else Direct LLM)</option>
            <option value="xalgv" ${s.execution_mode === "xalgv" ? "selected" : ""}>XALGV Agent Backend (:7860)</option>
            <option value="direct" ${s.execution_mode === "direct" ? "selected" : ""}>Direct Local LLM Chat</option>
          </select>
        </div>
        <div class="form-field">
          <label>XALGV UI Backend URL</label>
          <input name="xalgv_url" type="text" value="${escapeHtml(s.xalgv_url || "http://127.0.0.1:7860")}" />
        </div>
        <div class="form-field">
          <label>XALGV Sandbox URL</label>
          <input name="xalgv_sandbox_url" type="text" value="${escapeHtml(s.xalgv_sandbox_url || "http://127.0.0.1:9000")}" />
        </div>
        <div class="form-field">
          <label>XALGV SearXNG URL</label>
          <input name="xalgv_searxng_url" type="text" value="${escapeHtml(s.xalgv_searxng_url || "http://127.0.0.1:8080")}" />
        </div>
        <div class="form-field">
          <label>XALGV noVNC URL</label>
          <input name="xalgv_novnc_url" type="text" value="${escapeHtml(s.xalgv_novnc_url || "http://127.0.0.1:6080")}" />
        </div>
        <div class="form-field">
          <label>XALGV Sandbox Admin Token (optional)</label>
          <input name="xalgv_sandbox_token" type="password" value="${escapeHtml(s.xalgv_sandbox_token || "")}" />
        </div>
        <div class="form-field">
          <label>Ollama URL</label>
          <input name="ollama_url" type="text" value="${escapeHtml(s.ollama_url || "")}" />
        </div>
        <div class="form-field">
          <label>llama.cpp Server URL</label>
          <input name="llamacpp_url" type="text" value="${escapeHtml(s.llamacpp_url || "")}" />
        </div>
        <div class="form-field">
          <label>LM Studio URL</label>
          <input name="lmstudio_url" type="text" value="${escapeHtml(s.lmstudio_url || "")}" />
        </div>
        <div class="form-field">
          <label>vLLM / Local OpenAI URL</label>
          <input name="vllm_url" type="text" value="${escapeHtml(s.vllm_url || "")}" />
        </div>
        <div class="form-field">
          <label>SearXNG URL (optional local search)</label>
          <input name="searxng_url" type="text" placeholder="http://127.0.0.1:8888" value="${escapeHtml(s.searxng_url || "")}" />
        </div>
        <div class="form-field">
          <label>Linux Sandbox FastAPI URL (optional)</label>
          <input name="sandbox_url" type="text" placeholder="http://127.0.0.1:8090" value="${escapeHtml(s.sandbox_url || "")}" />
        </div>
        <div class="form-field">
          <label>Context Window (num_ctx)</label>
          <select name="num_ctx">
            <option value="4096" ${Number(s.num_ctx) === 4096 ? "selected" : ""}>4,096 tokens</option>
            <option value="8192" ${Number(s.num_ctx) === 8192 ? "selected" : ""}>8,192 tokens (8 GB VRAM balanced)</option>
            <option value="16384" ${Number(s.num_ctx) === 16384 ? "selected" : ""}>16,384 tokens (q8 KV cache)</option>
            <option value="32768" ${Number(s.num_ctx) === 32768 ? "selected" : ""}>32,768 tokens</option>
          </select>
        </div>
        <div class="form-field">
          <label>Sandbox Permission Tier Mode</label>
          <select name="permission_mode">
            <option value="ask_sensitive" ${s.permission_mode === "ask_sensitive" ? "selected" : ""}>Ask for writes / network / destructive</option>
            <option value="ask_all" ${s.permission_mode === "ask_all" ? "selected" : ""}>Ask before every command</option>
            <option value="auto_workspace" ${s.permission_mode === "auto_workspace" ? "selected" : ""}>Auto-run inside sandbox workspace</option>
          </select>
        </div>
        <div class="form-field full">
          <label>Custom GGUF Models Directory (optional)</label>
          <input name="models_dir" type="text" placeholder="C:\\models" value="${escapeHtml(s.models_dir || "")}" />
        </div>
        <div class="form-field full">
          <label>System Instructions</label>
          <textarea name="system_prompt" rows="4">${escapeHtml(s.system_prompt || "")}</textarea>
        </div>
        <div class="form-field full" style="display:flex;flex-direction:row;justify-content:flex-end;gap:10px;margin-top:6px;">
          <button type="button" id="cancelSettingsBtn" class="btn-secondary">Cancel</button>
          <button type="submit" class="btn-primary">Save &amp; Rescan Models</button>
        </div>
      </form>
    `,
    (root) => {
      root.querySelector("#cancelSettingsBtn").addEventListener("click", closeModal);
      root.querySelector("#settingsForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const patch = Object.fromEntries(fd.entries());
        patch.vram_budget_gb = parseFloat(patch.vram_budget_gb) || 8.0;
        patch.num_ctx = parseInt(patch.num_ctx, 10) || 8192;
        state.settings = await api.updateSettings(patch);
        applyTheme(state.settings.theme);
        closeModal();
        await Promise.all([refreshModels(true), refreshXalgvStatus()]);
      });
    }
  );
}

/* ==========================================================================
   File Uploads, Auto-Resize, Voice Input & Events
   ========================================================================== */
async function handleFileUploads(fileList) {
  for (const file of Array.from(fileList)) {
    try {
      const rec = await api.uploadFile(file);
      state.pendingFiles.push(rec);
      if (rec.is_image) {
        const visionConn = state.connectors.find((c) => c.id === "vision");
        if (visionConn && !visionConn.enabled) await toggleConnector("vision", true);
      }
      showToast(`Attached ${rec.filename}`);
    } catch (err) {
      showToast(`Upload failed (${file.name}): ${err.message}`);
    }
  }
  renderComposerConnectorsAndFiles();
  updateSendButtonState();
}

function autoResizeInput() {
  const el = $("promptInput");
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 190)}px`;
}

function initVoiceInput() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $("voiceInputBtn");
  if (!SR) {
    btn.addEventListener("click", () => {
      showToast("Browser speech recognition is unavailable here. Use text input or local Whisper.");
    });
    return;
  }
  const rec = new SR();
  rec.lang = "en-US";
  rec.interimResults = true;
  rec.onresult = (event) => {
    let text = "";
    for (let i = 0; i < event.results.length; i++) {
      text += event.results[i][0].transcript;
    }
    $("promptInput").value = text;
    autoResizeInput();
    updateSendButtonState();
  };
  rec.onend = () => {
    state.isListening = false;
    btn.classList.remove("listening");
  };
  btn.addEventListener("click", () => {
    if (state.isListening) {
      rec.stop();
    } else {
      state.isListening = true;
      btn.classList.add("listening");
      rec.start();
    }
  });
}

function bindEvents() {
  // Sidebar toggles
  $("collapseSidebarBtn").addEventListener("click", () => setSidebarCollapsed(true));
  $("expandSidebarBtn").addEventListener("click", () => setSidebarCollapsed(false));
  $("sidebarBackdrop").addEventListener("click", () => setSidebarCollapsed(true));
  $("newChatSidebarBtn").addEventListener("click", startNewChat);
  $("headerNewChatBtn").addEventListener("click", startNewChat);
  $("brandNewChatBtn").addEventListener("click", startNewChat);

  // Navigation modals
  $("sidebarSearchBtn").addEventListener("click", openSearchModal);
  $("openConnectorsNavBtn").addEventListener("click", openConnectorsManagerModal);
  $("openFilesNavBtn").addEventListener("click", openFilesModal);
  $("openSkillsNavBtn").addEventListener("click", openSkillsModal);
  $("openSettingsBtn").addEventListener("click", openSettingsModal);

  // Header controls
  $("headerModelBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleModelsPopover($("headerModelBtn"));
  });
  $("composerModelBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleModelsPopover($("composerModelBtn"));
  });
  $("plusMenuBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    togglePlusPopover($("plusMenuBtn"));
  });
  $("connectorsDropdownBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleConnectorsPopover($("connectorsDropdownBtn"));
  });

  $("tempChatBtn").addEventListener("click", () => {
    state.temporaryMode = !state.temporaryMode;
    $("tempChatBtn").classList.toggle("active", state.temporaryMode);
    $("tempChatBanner").classList.toggle("hidden", !state.temporaryMode);
    if (state.temporaryMode) {
      state.currentChatId = null;
      state.messages = [];
    }
    renderMessages();
    renderChatHistory();
  });

  $("xalgvStatusPill").addEventListener("click", () => {
    document.querySelectorAll(".inspector-tab").forEach((t) => {
      t.classList.toggle("active", t.getAttribute("data-tab") === "xalgv");
    });
    state.inspectorTab = "xalgv";
    setInspectorOpen(true);
  });

  $("toggleInspectorBtn").addEventListener("click", () => setInspectorOpen(!state.inspectorOpen));
  $("closeInspectorBtn").addEventListener("click", () => setInspectorOpen(false));
  $("killSwitchBtn").addEventListener("click", stopStreaming);

  $("themeToggleBtn").addEventListener("click", async () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    const next = cur === "dark" ? "light" : "dark";
    applyTheme(next);
    state.settings = await api.updateSettings({ theme: next }).catch(() => ({ ...state.settings, theme: next }));
  });

  // Inspector tabs
  document.querySelectorAll(".inspector-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".inspector-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.inspectorTab = tab.getAttribute("data-tab");
      renderInspector();
    });
  });

  // Model popover actions
  $("rescanModelsBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    refreshModels(true);
  });
  $("modelSearchInput").addEventListener("input", (e) => {
    state.modelSearch = e.target.value;
    renderModelsPopover();
  });
  $("demoModeCheckbox").addEventListener("change", async (e) => {
    const enabled = e.target.checked;
    state.settings.demo_mode = enabled;
    await api.updateSettings({ demo_mode: enabled });
    if (enabled) {
      state.selectedModel = {
        id: "demo::local-ui-preview",
        name: "local-ui-preview",
        display_name: "Preview Mode (Offline Demo)",
        provider: "demo",
        provider_label: "Demo",
        endpoint: "",
        loaded_in_vram: false,
        runnable: true,
      };
      updateModelButtonsUI();
      showToast("Preview Mode enabled (simulated UI test mode)");
    } else {
      await refreshModels(false);
    }
    renderModelsPopover();
  });
  $("openModelSettingsBtn").addEventListener("click", () => {
    closePopovers();
    openSettingsModal();
  });

  // + Quick Attach & Actions popover items
  $("plusUploadFilesBtn").addEventListener("click", () => {
    closePopovers();
    $("hiddenFileInput").click();
  });
  $("plusLibraryFilesBtn").addEventListener("click", () => {
    closePopovers();
    openFilesModal();
  });
  $("plusUseSkillBtn").addEventListener("click", () => {
    closePopovers();
    openSkillsModal();
  });
  $("plusSandboxCmdBtn").addEventListener("click", async () => {
    closePopovers();
    await toggleConnector("sandbox_terminal", true);
    const inp = $("promptInput");
    if (!inp.value.startsWith("/run ")) {
      inp.value = `/run ${inp.value}`;
    }
    autoResizeInput();
    updateSendButtonState();
    inp.focus();
  });

  // Connectors popover actions
  $("clearConnectorsBtn").addEventListener("click", async (e) => {
    e.stopPropagation();
    for (const c of state.connectors) {
      if (c.enabled) await toggleConnector(c.id, false);
    }
    renderConnectorsPopover();
  });
  $("manageConnectorsPopoverBtn").addEventListener("click", () => {
    closePopovers();
    openConnectorsManagerModal();
  });
  $("hiddenFileInput").addEventListener("change", (e) => {
    if (e.target.files?.length) {
      handleFileUploads(e.target.files);
      e.target.value = "";
    }
  });

  // Thinking toggle in composer
  $("thinkingToggleBtn").addEventListener("click", async () => {
    const next = !state.settings.thinking_mode;
    state.settings.thinking_mode = next;
    $("thinkingToggleBtn").classList.toggle("active", next);
    await api.updateSettings({ thinking_mode: next }).catch(() => {});
    showToast(`Thinking mode ${next ? "enabled" : "disabled"}`);
  });

  // Prompt input & send/stop button
  const promptEl = $("promptInput");
  promptEl.addEventListener("input", () => {
    autoResizeInput();
    updateSendButtonState();
  });
  promptEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!state.isStreaming) sendMessage();
    }
  });
  $("sendOrStopBtn").addEventListener("click", () => {
    if (state.isStreaming) stopStreaming();
    else sendMessage();
  });

  // Drag & drop files on composer
  const card = $("composerCard");
  card.addEventListener("dragover", (e) => {
    e.preventDefault();
    $("dropOverlay").classList.remove("hidden");
  });
  card.addEventListener("dragleave", () => $("dropOverlay").classList.add("hidden"));
  card.addEventListener("drop", (e) => {
    e.preventDefault();
    $("dropOverlay").classList.add("hidden");
    if (e.dataTransfer?.files?.length) handleFileUploads(e.dataTransfer.files);
  });

  // Starter suggestion chips
  $("starterSuggestions").querySelectorAll(".suggestion-chip").forEach((chip) => {
    chip.addEventListener("click", async () => {
      const prompt = chip.getAttribute("data-prompt") || "";
      const connStr = chip.getAttribute("data-connectors") || "";
      const connIds = connStr ? connStr.split(",").filter(Boolean) : [];
      for (const cid of connIds) {
        await toggleConnector(cid, true);
      }
      $("promptInput").value = prompt;
      autoResizeInput();
      updateSendButtonState();
      $("promptInput").focus();
    });
  });

  // Scroll to bottom button
  $("messagesScroll").addEventListener("scroll", () => {
    const sc = $("messagesScroll");
    const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    $("scrollBottomBtn").classList.toggle("hidden", dist < 200);
  });
  $("scrollBottomBtn").addEventListener("click", () => scrollToBottom(true));

  // Modal close & global click-outside / shortcuts
  $("modalCloseBtn").addEventListener("click", closeModal);
  $("modalBackdrop").addEventListener("click", (e) => {
    if (e.target === $("modalBackdrop")) closeModal();
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".floating-popover") && !e.target.closest(".dropdown-anchor")) {
      closePopovers();
    }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openSearchModal();
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "o") {
      e.preventDefault();
      startNewChat();
    } else if (e.key === "Escape") {
      if (state.openPopover) closePopovers();
      else if (!$("modalBackdrop").classList.contains("hidden")) closeModal();
      else if (state.isStreaming) stopStreaming();
    }
  });
}

/* ==========================================================================
   Bootstrap Application
   ========================================================================== */
async function init() {
  $("brandLogoSlot").innerHTML = ICONS.brand;
  hydrateIcons(document);
  bindEvents();
  initVoiceInput();

  if (window.innerWidth <= 900) {
    setSidebarCollapsed(true);
  }

  try {
    const [settings, connRes, filesRes] = await Promise.all([
      api.getSettings(),
      api.getConnectors(),
      api.getFiles(),
    ]);
    state.settings = settings;
    state.connectors = connRes.connectors || [];
    state.uploadedFiles = filesRes.files || [];

    applyTheme(settings.theme || "dark");
    $("thinkingToggleBtn").classList.toggle("active", Boolean(settings.thinking_mode));
    $("sidebarFilesCount").textContent = String(state.uploadedFiles.length);
    $("sidebarFilesCount").classList.toggle("hidden", state.uploadedFiles.length === 0);

    renderComposerConnectorsAndFiles();
    await Promise.all([refreshModels(false), refreshChats(), refreshXalgvStatus()]);
    updateSendButtonState();
  } catch (err) {
    showToast(`Startup error: ${err.message}`, 5000);
  }
}

init();
