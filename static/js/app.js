/* Global initialization and Specialist / Settings view controllers */
(function () {
  function fmtBytes(bytes) {
    if (!bytes && bytes !== 0) return '-';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function kvRow(label, value) {
    const row = document.createElement('div');
    row.className = 'kv-row';
    const l = document.createElement('span');
    l.className = 'kv-label';
    l.textContent = label;
    const v = document.createElement('span');
    v.className = 'kv-value';
    v.textContent = value;
    row.appendChild(l);
    row.appendChild(v);
    return row;
  }

  /* ── Browser Specialist View ──────────────────────────────────────── */
  async function initBrowserPage() {
    const kv = document.getElementById('browser-session-kv');
    const tabsBox = document.getElementById('browser-tabs-box');
    const gallery = document.getElementById('browser-gallery');
    const runsList = document.getElementById('browser-runs-list');
    const novncLink = document.getElementById('browser-novnc-link');
    const novncContainer = document.getElementById('browser-novnc-container');
    const novncFrame = document.getElementById('browser-novnc-frame');
    const novncHint = document.getElementById('browser-novnc-hint');
    const toggleBtn = document.getElementById('browser-toggle-embed');

    let novncUrl = 'http://127.0.0.1:6080/vnc.html?autoconnect=true&path=websockify';

    async function load() {
      const resp = await fetch('/api/browser/overview');
      const data = await resp.json();
      novncUrl = data.novnc_url || novncUrl;
      if (novncLink) novncLink.href = novncUrl;

      if (kv) {
        kv.replaceChildren(
          kvRow('Session Health', data.session.ok ? 'Running' : 'Unavailable'),
          kvRow('Details', data.session.output || data.session.error || '-'),
          kvRow('noVNC URL', novncUrl)
        );
      }
      if (tabsBox) {
        tabsBox.textContent = data.tabs.ok ? (data.tabs.output || 'No open tabs.') : (data.tabs.error || 'Tabs unavailable.');
      }
      if (gallery) {
        gallery.replaceChildren();
        if (!data.screenshots || data.screenshots.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = 'No screenshots captured in workspace yet.';
          gallery.appendChild(empty);
        } else {
          data.screenshots.forEach((shot) => {
            const card = document.createElement('a');
            card.className = 'gallery-card';
            card.href = `/api/artifacts/file?path=${encodeURIComponent(shot.path)}`;
            card.target = '_blank';
            card.rel = 'noopener';
            const img = document.createElement('img');
            img.src = card.href;
            img.alt = shot.name;
            const body = document.createElement('div');
            body.className = 'gallery-card-body';
            body.innerHTML = `<div class="list-item-title"></div><div class="list-item-sub">${fmtBytes(shot.size_bytes)}</div>`;
            body.querySelector('.list-item-title').textContent = shot.relative_path;
            card.appendChild(img);
            card.appendChild(body);
            gallery.appendChild(card);
          });
        }
      }
      if (runsList) {
        runsList.replaceChildren();
        if (!data.runs || data.runs.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = 'No recorded runs yet.';
          runsList.appendChild(empty);
        } else {
          data.runs.forEach((run) => {
            const item = document.createElement('div');
            item.className = 'list-item';
            const main = document.createElement('div');
            main.className = 'list-item-main';
            const t = document.createElement('div');
            t.className = 'list-item-title';
            t.textContent = run.goal;
            const s = document.createElement('div');
            s.className = 'list-item-sub';
            s.textContent = `${run.status} · ${run.summary || run.created_at}`;
            main.appendChild(t);
            main.appendChild(s);
            item.appendChild(main);
            runsList.appendChild(item);
          });
        }
      }
    }

    async function sessionAction(action) {
      await fetch('/api/browser/session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      });
      await load();
    }

    const startBtn = document.getElementById('browser-start-btn');
    const restartBtn = document.getElementById('browser-restart-btn');
    if (startBtn) startBtn.addEventListener('click', () => sessionAction('start'));
    if (restartBtn) restartBtn.addEventListener('click', () => sessionAction('restart'));
    if (toggleBtn && novncContainer && novncFrame) {
      toggleBtn.addEventListener('click', () => {
        const show = novncContainer.hidden;
        novncContainer.hidden = !show;
        if (show && !novncFrame.src) novncFrame.src = novncUrl;
        toggleBtn.textContent = show ? 'Hide Embedded Viewer' : 'Load Embedded Viewer';
        if (novncHint) novncHint.hidden = show;
      });
    }

    load();
  }

  /* ── Research Specialist View ─────────────────────────────────────── */
  async function initResearchPage() {
    const form = document.getElementById('research-search-form');
    const queryInput = document.getElementById('research-query-input');
    const maxSelect = document.getElementById('research-max-results');
    const errBox = document.getElementById('research-error');
    const resultsList = document.getElementById('research-results-list');
    const historyList = document.getElementById('research-history-list');

    function renderResults(results) {
      if (!resultsList) return;
      resultsList.replaceChildren();
      if (!results || results.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'list-item-sub';
        empty.textContent = 'No search results returned.';
        resultsList.appendChild(empty);
        return;
      }
      results.forEach((r) => {
        const item = document.createElement('div');
        item.className = 'list-item';
        const main = document.createElement('div');
        main.className = 'list-item-main';
        const link = document.createElement('a');
        link.className = 'list-item-title';
        link.href = r.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = `${r.title} (${r.source_id})`;
        const urlDiv = document.createElement('div');
        urlDiv.className = 'list-item-sub';
        urlDiv.textContent = r.url;
        const snip = document.createElement('div');
        snip.className = 'list-item-sub';
        snip.style.marginTop = '4px';
        snip.textContent = r.snippet || '';
        main.appendChild(link);
        main.appendChild(urlDiv);
        main.appendChild(snip);
        item.appendChild(main);
        resultsList.appendChild(item);
      });
    }

    async function loadHistory() {
      if (!historyList) return;
      const resp = await fetch('/api/research/history');
      const data = await resp.json();
      historyList.replaceChildren();
      if (!data.history || data.history.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'list-item-sub';
        empty.textContent = 'No recorded SearXNG traces yet.';
        historyList.appendChild(empty);
        return;
      }
      data.history.forEach((entry) => {
        const item = document.createElement('div');
        item.className = 'list-item';
        const main = document.createElement('div');
        main.className = 'list-item-main';
        const t = document.createElement('div');
        t.className = 'list-item-title';
        t.textContent = entry.query || '(empty query)';
        const s = document.createElement('div');
        s.className = 'list-item-sub';
        s.textContent = `${(entry.results || []).length} sources · ${entry.trace_file} · ${entry.recorded_at || ''}`;
        main.appendChild(t);
        main.appendChild(s);
        item.appendChild(main);
        historyList.appendChild(item);
      });
    }

    if (form) {
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (errBox) errBox.hidden = true;
        const btn = document.getElementById('research-search-btn');
        if (btn) btn.disabled = true;
        try {
          const resp = await fetch('/api/research/search', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query: queryInput.value, max_results: Number(maxSelect.value || 6) }),
          });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.error || 'Search failed.');
          renderResults(data.results);
          await loadHistory();
        } catch (err) {
          if (errBox) {
            errBox.textContent = err.message;
            errBox.hidden = false;
          }
        } finally {
          if (btn) btn.disabled = false;
        }
      });
    }

    loadHistory();
  }

  /* ── Coding Specialist View ───────────────────────────────────────── */
  async function initCodingPage() {
    const filesList = document.getElementById('coding-files-list');
    const previewTitle = document.getElementById('coding-preview-title');
    const previewBody = document.getElementById('coding-preview-body');
    const copyBtn = document.getElementById('coding-copy-btn');
    const stepsList = document.getElementById('coding-steps-list');
    let lastPreviewContent = '';

    async function previewFile(path) {
      const resp = await fetch(`/api/coding/file?path=${encodeURIComponent(path)}`);
      const data = await resp.json();
      if (!resp.ok) {
        if (previewBody) previewBody.textContent = data.error || 'Cannot read file.';
        return;
      }
      lastPreviewContent = data.content || '';
      if (previewTitle) previewTitle.textContent = data.path;
      if (copyBtn) copyBtn.hidden = false;
      if (previewBody) {
        const pre = document.createElement('pre');
        pre.className = 'mono-box';
        const code = document.createElement('code');
        code.textContent = lastPreviewContent;
        pre.appendChild(code);
        previewBody.replaceChildren(pre);
        if (window.hljs) window.hljs.highlightElement(code);
      }
    }

    async function load() {
      const resp = await fetch('/api/coding/overview');
      const data = await resp.json();

      if (filesList) {
        filesList.replaceChildren();
        if (!data.files || data.files.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = 'No code or text files found in workspace.';
          filesList.appendChild(empty);
        } else {
          data.files.forEach((f) => {
            const item = document.createElement('div');
            item.className = 'list-item';
            const main = document.createElement('div');
            main.className = 'list-item-main';
            const t = document.createElement('div');
            t.className = 'list-item-title';
            t.textContent = f.relative_path;
            const s = document.createElement('div');
            s.className = 'list-item-sub';
            s.textContent = `${fmtBytes(f.size_bytes)} · ${f.modified_at}`;
            main.appendChild(t);
            main.appendChild(s);
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn';
            btn.textContent = 'View';
            btn.addEventListener('click', () => previewFile(f.relative_path));
            item.appendChild(main);
            item.appendChild(btn);
            filesList.appendChild(item);
          });
        }
      }

      if (stepsList) {
        stepsList.replaceChildren();
        if (!data.steps || data.steps.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = 'No file or code execution steps recorded yet.';
          stepsList.appendChild(empty);
        } else {
          data.steps.forEach((st) => {
            const item = document.createElement('div');
            item.className = 'list-item';
            const main = document.createElement('div');
            main.className = 'list-item-main';
            const t = document.createElement('div');
            t.className = 'list-item-title';
            t.textContent = `${st.tool} · ${st.success ? 'success' : 'failed'}`;
            const s = document.createElement('div');
            s.className = 'list-item-sub';
            s.textContent = st.output || st.error || st.goal;
            main.appendChild(t);
            main.appendChild(s);
            item.appendChild(main);
            stepsList.appendChild(item);
          });
        }
      }
    }

    if (copyBtn) {
      copyBtn.addEventListener('click', async () => {
        await navigator.clipboard.writeText(lastPreviewContent);
        copyBtn.querySelector('span').textContent = 'Copied';
        setTimeout(() => (copyBtn.querySelector('span').textContent = 'Copy'), 1500);
      });
    }
    const refreshBtn = document.getElementById('coding-refresh-btn');
    if (refreshBtn) refreshBtn.addEventListener('click', load);
    load();
  }

  /* ── Documents Specialist View ────────────────────────────────────── */
  async function initDocumentsPage() {
    const officeStatus = document.getElementById('documents-office-status');
    const sourceSelect = document.getElementById('documents-source-select');
    const formatSelect = document.getElementById('documents-format-select');
    const convertForm = document.getElementById('documents-convert-form');
    const convertStatus = document.getElementById('documents-convert-status');
    const filesList = document.getElementById('documents-files-list');
    const previewCard = document.getElementById('documents-preview-card');
    const previewTitle = document.getElementById('documents-preview-title');
    const previewGallery = document.getElementById('documents-preview-gallery');

    async function previewDoc(relPath) {
      if (previewCard) previewCard.hidden = false;
      if (previewTitle) previewTitle.textContent = `Preview: ${relPath}`;
      if (previewGallery) previewGallery.innerHTML = '<div class="list-item-sub">Rendering preview pages...</div>';

      const resp = await fetch('/api/documents/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: relPath, pages: 3 }),
      });
      const data = await resp.json();
      if (!previewGallery) return;
      previewGallery.replaceChildren();
      if (!resp.ok || !data.success) {
        const msg = document.createElement('div');
        msg.className = 'list-item-sub';
        msg.textContent = data.error || data.output || 'Preview failed.';
        previewGallery.appendChild(msg);
        return;
      }
      (data.artifacts || []).forEach((art) => {
        const card = document.createElement('a');
        card.className = 'gallery-card';
        card.href = `/api/artifacts/file?path=${encodeURIComponent(art)}`;
        card.target = '_blank';
        card.rel = 'noopener';
        const img = document.createElement('img');
        img.src = card.href;
        img.alt = art;
        card.appendChild(img);
        previewGallery.appendChild(card);
      });
    }

    async function load() {
      const resp = await fetch('/api/documents/overview');
      const data = await resp.json();
      if (officeStatus) {
        officeStatus.textContent = data.office_status.ok
          ? data.office_status.output
          : `LibreOffice unavailable: ${data.office_status.error || 'sandbox unreachable'}`;
      }

      if (sourceSelect) {
        sourceSelect.replaceChildren();
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = 'Select workspace document...';
        sourceSelect.appendChild(placeholder);
        (data.files || [])
          .filter((f) => ['.docx', '.xlsx', '.pptx', '.odt', '.md', '.txt', '.csv'].includes(f.ext))
          .forEach((f) => {
            const opt = document.createElement('option');
            opt.value = f.relative_path;
            opt.textContent = f.relative_path;
            sourceSelect.appendChild(opt);
          });
      }

      if (filesList) {
        filesList.replaceChildren();
        if (!data.files || data.files.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = 'No documents or artifacts in workspace yet.';
          filesList.appendChild(empty);
        } else {
          data.files.forEach((f) => {
            const item = document.createElement('div');
            item.className = 'list-item';
            const main = document.createElement('div');
            main.className = 'list-item-main';
            const t = document.createElement('div');
            t.className = 'list-item-title';
            t.textContent = f.relative_path;
            const s = document.createElement('div');
            s.className = 'list-item-sub';
            s.textContent = `${fmtBytes(f.size_bytes)} · ${f.modified_at}`;
            main.appendChild(t);
            main.appendChild(s);

            const actions = document.createElement('div');
            actions.className = 'field-row';
            if (['.docx', '.xlsx', '.pptx', '.pdf', '.odt'].includes(f.ext)) {
              const prevBtn = document.createElement('button');
              prevBtn.type = 'button';
              prevBtn.className = 'btn';
              prevBtn.textContent = 'Preview';
              prevBtn.addEventListener('click', () => previewDoc(f.relative_path));
              actions.appendChild(prevBtn);
            }
            const dl = document.createElement('a');
            dl.className = 'btn';
            dl.href = `/api/artifacts/file?path=${encodeURIComponent(f.path)}&download=1`;
            dl.textContent = 'Download';
            actions.appendChild(dl);

            item.appendChild(main);
            item.appendChild(actions);
            filesList.appendChild(item);
          });
        }
      }
    }

    if (convertForm) {
      convertForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (convertStatus) convertStatus.textContent = 'Converting via sandbox LibreOffice...';
        const resp = await fetch('/api/documents/convert', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: sourceSelect.value, target_format: formatSelect.value }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) {
          if (convertStatus) convertStatus.textContent = data.error || data.output || 'Conversion failed.';
          return;
        }
        if (convertStatus) convertStatus.textContent = data.output || 'Converted successfully.';
        await load();
      });
    }

    const refreshBtn = document.getElementById('documents-refresh-btn');
    if (refreshBtn) refreshBtn.addEventListener('click', load);
    load();
  }

  /* ── Settings Page ────────────────────────────────────────────────── */
  async function initSettingsPage() {
    const modelsKv = document.getElementById('settings-models-kv');
    const modelsList = document.getElementById('settings-models-list');
    const agentKv = document.getElementById('settings-agent-kv');
    const specGrid = document.getElementById('settings-specialists-grid');
    const aboutKv = document.getElementById('settings-about-kv');

    async function load() {
      const resp = await fetch('/api/settings');
      const data = await resp.json();
      const o = data.ollama || {};
      const h = data.health || {};
      const a = data.agent || {};

      if (modelsKv) {
        modelsKv.replaceChildren(
          kvRow('Ollama Status', o.status === 'connected' ? `Connected (${o.ollama_url})` : `${o.status}: ${o.error || ''}`),
          kvRow('Selected Generation Model', o.active_model || 'None'),
          kvRow('Planner Model', o.configured_planner || '-'),
          kvRow('Executor Model', o.configured_executor || '-'),
          kvRow('Embedding Model', o.embed_model || 'bge-m3')
        );
      }

      if (modelsList) {
        modelsList.replaceChildren();
        if (!o.models || o.models.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'list-item-sub';
          empty.textContent = o.error || 'No Ollama models detected.';
          modelsList.appendChild(empty);
        } else {
          o.models.forEach((m) => {
            const item = document.createElement('div');
            item.className = 'list-item';
            const main = document.createElement('div');
            main.className = 'list-item-main';
            const t = document.createElement('div');
            t.className = 'list-item-title';
            t.textContent = m.name + (m.name === o.active_model ? ' (Active)' : '');
            const s = document.createElement('div');
            s.className = 'list-item-sub';
            const kind = m.is_embedding ? 'embedding' : m.is_vision ? 'chat + vision' : 'chat';
            s.textContent = `${kind} · ${m.size_gb} GB · ${m.parameter_size || '-'} · ${m.quantization || '-'}`;
            main.appendChild(t);
            main.appendChild(s);
            item.appendChild(main);

            if (!m.is_embedding) {
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'btn';
              btn.disabled = m.name === o.active_model;
              btn.textContent = m.name === o.active_model ? 'Selected' : 'Use Model';
              btn.addEventListener('click', async () => {
                if (window.XALGVModels) {
                  await window.XALGVModels.select(m.name);
                  await load();
                }
              });
              item.appendChild(btn);
            }
            modelsList.appendChild(item);
          });
        }
      }

      if (agentKv) {
        agentKv.replaceChildren(
          kvRow('Docker Sandbox', h.sandbox && h.sandbox.ok ? `Connected (${a.sandbox_url})` : `Unreachable (${a.sandbox_url})`),
          kvRow('SearXNG Search', h.searxng && h.searxng.ok ? `Connected (${a.searxng_url})` : `Unreachable (${a.searxng_url})`),
          kvRow('Execution Permissions', a.permission_tier || '-'),
          kvRow('Max Steps / Wall Time', `${a.max_steps} steps / ${a.max_wall_time_seconds}s`),
          kvRow('Workspace Directory', a.workspace_dir || '-'),
          kvRow('Multi-Agent Journal', a.workflow_journal_present ? 'Present' : 'No multi-agent runs yet')
        );
      }

      if (specGrid) {
        specGrid.replaceChildren();
        (data.specialists || []).forEach((sp) => {
          const card = document.createElement('div');
          card.className = 'panel-card';
          const title = document.createElement('h2');
          title.textContent = `${sp.name.charAt(0).toUpperCase() + sp.name.slice(1)} Specialist`;
          const meta = document.createElement('div');
          meta.className = 'list-item-sub';
          meta.textContent = `Max steps: ${sp.max_steps} · Context: ${sp.max_context_tokens} tokens`;
          const tools = document.createElement('div');
          tools.className = 'list-item-sub';
          tools.textContent = `Tools: ${sp.tools.join(', ')}`;
          card.appendChild(title);
          card.appendChild(meta);
          card.appendChild(tools);
          specGrid.appendChild(card);
        });
      }

      if (aboutKv) {
        aboutKv.replaceChildren(
          kvRow('XALGV Version', data.version || '0.1.0'),
          kvRow('Frontend Stack', 'Python Flask + Vanilla JS + Marked.js + Highlight.js + Lucide'),
          kvRow('Architecture', 'Host-side Flask + Local Ollama + Docker Sandbox + SearXNG')
        );
      }
    }

    const refreshBtn = document.getElementById('settings-refresh-btn');
    const refreshModelsBtn = document.getElementById('settings-refresh-models-btn');
    if (refreshBtn) refreshBtn.addEventListener('click', load);
    if (refreshModelsBtn) {
      refreshModelsBtn.addEventListener('click', async () => {
        if (window.XALGVModels) await window.XALGVModels.refresh();
        await load();
      });
    }
    window.addEventListener('xalgv:models-updated', load);
    load();
  }

  document.addEventListener('DOMContentLoaded', () => {
    if (window.lucide) {
      window.lucide.createIcons();
    }

    const page = document.body.dataset.page;
    if (page === 'browser') initBrowserPage();
    if (page === 'research') initResearchPage();
    if (page === 'coding') initCodingPage();
    if (page === 'documents') initDocumentsPage();
    if (page === 'settings') initSettingsPage();
  });
})();
