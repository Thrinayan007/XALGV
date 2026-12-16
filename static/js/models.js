/* Dynamic Ollama model discovery, selection, and connection status */
(function () {
  let state = {
    status: 'connecting',
    error: null,
    models: [],
    active_model: null,
    configured_planner: null,
    configured_executor: null,
    embed_model: 'bge-m3',
    running_models: [],
  };

  try {
    const seed = document.getElementById('initial-models-json');
    if (seed && seed.textContent) {
      state = Object.assign(state, JSON.parse(seed.textContent));
    }
  } catch (_) {}

  function setConnectingUI() {
    const pill = document.getElementById('topbar-ollama-pill');
    const pillLabel = document.getElementById('topbar-ollama-label');
    const dot = document.getElementById('sidebar-ollama-dot');
    const text = document.getElementById('sidebar-ollama-text');
    if (pill) {
      pill.className = 'status-pill connecting hide-mobile';
    }
    if (pillLabel) pillLabel.textContent = 'Connecting...';
    if (dot) dot.className = 'status-dot connecting';
    if (text) text.textContent = 'Checking Ollama...';
  }

  function renderModelsUI() {
    const select = document.getElementById('topbar-model-select');
    const sidebarModel = document.getElementById('sidebar-active-model');
    const sidebarDot = document.getElementById('sidebar-ollama-dot');
    const sidebarText = document.getElementById('sidebar-ollama-text');
    const pill = document.getElementById('topbar-ollama-pill');
    const pillLabel = document.getElementById('topbar-ollama-label');
    const banner = document.getElementById('global-ollama-banner');
    const bannerText = document.getElementById('global-ollama-banner-text');

    if (select) {
      select.replaceChildren();
      if (!state.models || state.models.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = state.status === 'connected' ? 'No models installed' : 'Ollama unavailable';
        select.appendChild(opt);
        select.disabled = true;
      } else {
        select.disabled = false;
        state.models.forEach((m) => {
          const opt = document.createElement('option');
          opt.value = m.name;
          opt.textContent = m.is_embedding ? `${m.name} (embedding)` : m.name;
          if (m.is_embedding) opt.disabled = true;
          if (m.name === state.active_model) opt.selected = true;
          select.appendChild(opt);
        });
      }
    }

    if (sidebarModel) {
      sidebarModel.textContent = state.active_model || (state.status === 'connected' ? 'No chat model' : 'Ollama offline');
    }

    const statusClass = state.status === 'connected' ? 'connected' : state.status === 'error' ? 'error' : 'disconnected';
    if (sidebarDot) sidebarDot.className = `status-dot ${statusClass}`;
    if (sidebarText) {
      sidebarText.textContent =
        state.status === 'connected'
          ? `Connected · ${state.models.length} model${state.models.length === 1 ? '' : 's'}`
          : state.status === 'error'
          ? 'Ollama error'
          : 'Ollama disconnected';
    }
    if (pill) pill.className = `status-pill ${statusClass} hide-mobile`;
    if (pillLabel) {
      pillLabel.textContent = state.status === 'connected' ? 'Connected' : state.status === 'error' ? 'Error' : 'Disconnected';
    }

    if (banner && bannerText) {
      const showError = state.status !== 'connected' || !state.models || state.models.length === 0;
      banner.hidden = !showError;
      if (showError) {
        bannerText.textContent = state.error || 'No Ollama models installed. Pull one with `ollama pull <model>`.';
      }
    }

    window.dispatchEvent(new CustomEvent('xalgv:models-updated', { detail: state }));
  }

  async function refreshModels() {
    setConnectingUI();
    try {
      const resp = await fetch('/api/models/refresh', { method: 'POST' });
      const data = await resp.json();
      state = data;
    } catch (err) {
      state = Object.assign({}, state, {
        status: 'disconnected',
        error: `Could not query Flask /api/models/refresh: ${err.message}`,
        models: [],
      });
    }
    renderModelsUI();
    return state;
  }

  async function selectModel(modelName) {
    if (!modelName) return;
    try {
      const resp = await fetch('/api/models/select', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: modelName }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || 'Failed to switch model.');
      }
      state = data;
      renderModelsUI();
    } catch (err) {
      const banner = document.getElementById('global-ollama-banner');
      const bannerText = document.getElementById('global-ollama-banner-text');
      if (banner && bannerText) {
        bannerText.textContent = err.message;
        banner.hidden = false;
      }
      renderModelsUI();
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    renderModelsUI();
    refreshModels();

    const select = document.getElementById('topbar-model-select');
    if (select) {
      select.addEventListener('change', (e) => selectModel(e.target.value));
    }

    ['topbar-refresh-models', 'sidebar-refresh-models', 'banner-retry-models'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('click', refreshModels);
    });
  });

  window.XALGVModels = {
    getState: () => state,
    refresh: refreshModels,
    select: selectModel,
  };
})();
