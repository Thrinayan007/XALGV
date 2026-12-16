/* ChatGPT-inspired conversation view, Markdown + Highlight.js rendering, and composer */
(function () {
  let currentConvId = '';
  let activeRunId = '';
  let activeStopWatch = null;
  let attachedImageBase64 = null;
  let userScrolledUp = false;

  const LOGO_SVG =
    '<svg viewBox="0 0 32 32" fill="none" aria-hidden="true">' +
    '<path d="M8.8 13.5L11.1 5.6C11.4 4.6 12.3 4 13.3 4H18.7C19.7 4 20.6 4.6 20.9 5.6L23.2 13.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>' +
    '<path d="M12.2 8.2L16 9.3L19.8 8.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>' +
    '<path d="M3.5 14.5H28.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"/>' +
    '<circle cx="10.5" cy="21.5" r="4.1" stroke="currentColor" stroke-width="2"/>' +
    '<circle cx="21.5" cy="21.5" r="4.1" stroke="currentColor" stroke-width="2"/>' +
    '<path d="M14.6 21.2C15.5 20.4 16.5 20.4 17.4 21.2" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>' +
    '</svg>';

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function formatTime(iso) {
    if (!iso) return '';
    try {
      return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return '';
    }
  }

  function renderMarkdownInto(targetEl, rawMarkdown) {
    const text = rawMarkdown || '';
    if (window.marked) {
      const renderer = new window.marked.Renderer();
      renderer.html = (token) => escapeHtml(typeof token === 'string' ? token : token.raw || '');
      targetEl.innerHTML = window.marked.parse(text, { renderer, breaks: true, gfm: true });
    } else {
      targetEl.textContent = text;
    }

    targetEl.querySelectorAll('a').forEach((a) => {
      const href = a.getAttribute('href') || '';
      if (!/^(https?:\/\/|\/)/i.test(href)) {
        a.removeAttribute('href');
      } else {
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
      }
    });

    targetEl.querySelectorAll('pre').forEach((pre) => {
      const code = pre.querySelector('code');
      const rawCode = code ? code.textContent : pre.textContent;
      if (code && window.hljs) {
        window.hljs.highlightElement(code);
      }
      const langClass = code ? Array.from(code.classList).find((c) => c.startsWith('language-')) : '';
      const lang = langClass ? langClass.replace('language-', '') : 'code';

      const wrap = document.createElement('div');
      wrap.className = 'code-block-wrap';

      const header = document.createElement('div');
      header.className = 'code-block-header';
      const langSpan = document.createElement('span');
      langSpan.textContent = lang;
      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'code-copy-btn';
      copyBtn.textContent = 'Copy code';
      copyBtn.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(rawCode || '');
          copyBtn.textContent = 'Copied';
          setTimeout(() => (copyBtn.textContent = 'Copy code'), 1500);
        } catch (_) {}
      });

      header.appendChild(langSpan);
      header.appendChild(copyBtn);
      pre.parentNode.insertBefore(wrap, pre);
      wrap.appendChild(header);
      wrap.appendChild(pre);
    });
  }

  function scrollToBottom(force) {
    const scroller = document.getElementById('chat-scroll');
    if (!scroller) return;
    if (force || !userScrolledUp) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function setBusyState(busy) {
    const sendBtn = document.getElementById('composer-send-btn');
    const stopBtn = document.getElementById('composer-stop-btn');
    const input = document.getElementById('composer-input');
    if (sendBtn) sendBtn.hidden = busy;
    if (stopBtn) stopBtn.hidden = !busy;
    if (input) input.disabled = busy;
  }

  function buildAssistantRow(msg, isLastAssistant) {
    const row = document.createElement('div');
    row.className = 'message-row assistant';
    row.dataset.messageId = msg.id || '';

    const block = document.createElement('div');
    block.className = 'assistant-block';

    const avatar = document.createElement('div');
    avatar.className = 'assistant-avatar';
    avatar.innerHTML = LOGO_SVG;

    const body = document.createElement('div');
    body.className = 'assistant-body';

    const activitySlot = document.createElement('div');
    const contentEl = document.createElement('div');
    contentEl.className = 'markdown-body';
    const footer = document.createElement('div');
    footer.className = 'message-footer';

    body.appendChild(activitySlot);
    body.appendChild(contentEl);
    body.appendChild(footer);
    block.appendChild(avatar);
    block.appendChild(body);
    row.appendChild(block);

    function applyState(contentText, runSnapshot, createdAt) {
      const running = runSnapshot && !['completed', 'failed', 'killed', 'awaiting_human'].includes(runSnapshot.status);
      avatar.classList.toggle('is-running', Boolean(running));

      if (runSnapshot) {
        window.XALGVAgentStatus.renderActivityPanel(activitySlot, runSnapshot, Boolean(running));
      }

      const displayText = contentText || (running ? 'Working on your request...' : '');
      renderMarkdownInto(contentEl, displayText);

      footer.replaceChildren();
      if (createdAt) {
        const timeSpan = document.createElement('span');
        timeSpan.textContent = formatTime(createdAt);
        footer.appendChild(timeSpan);
      }
      if (contentText) {
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'msg-action-btn';
        copyBtn.innerHTML = '<i data-lucide="copy"></i><span>Copy</span>';
        copyBtn.addEventListener('click', async () => {
          try {
            await navigator.clipboard.writeText(contentText);
            copyBtn.querySelector('span').textContent = 'Copied';
            setTimeout(() => (copyBtn.querySelector('span').textContent = 'Copy'), 1500);
          } catch (_) {}
        });
        footer.appendChild(copyBtn);
      }
      if (isLastAssistant && !running && msg.promptForRegenerate) {
        const regenBtn = document.createElement('button');
        regenBtn.type = 'button';
        regenBtn.className = 'msg-action-btn';
        regenBtn.innerHTML = '<i data-lucide="rotate-cw"></i><span>Regenerate</span>';
        regenBtn.addEventListener('click', () => {
          submitPrompt(msg.promptForRegenerate, { specialist: msg.specialist || 'general' });
        });
        footer.appendChild(regenBtn);
      }

      if (window.lucide) {
        window.lucide.createIcons({ root: footer });
      }
    }

    applyState(msg.content, msg.run, msg.created_at);
    return { row, applyState };
  }

  function buildUserRow(msg) {
    const row = document.createElement('div');
    row.className = 'message-row user';

    const bubble = document.createElement('div');
    bubble.className = 'user-bubble';
    bubble.textContent = msg.content;

    if (msg.attachment_path) {
      const img = document.createElement('img');
      img.className = 'message-attachment-img';
      img.src = `/api/artifacts/file?path=${encodeURIComponent(msg.attachment_path)}`;
      img.alt = 'Attached image';
      bubble.appendChild(img);
    }

    row.appendChild(bubble);

    const footer = document.createElement('div');
    footer.className = 'message-footer';
    footer.textContent = formatTime(msg.created_at);
    row.appendChild(footer);
    return row;
  }

  function renderConversation(conv) {
    const welcome = document.getElementById('welcome-screen');
    const list = document.getElementById('message-list');
    const topTitle = document.getElementById('topbar-title');
    if (!list || !welcome) return;

    currentConvId = conv ? conv.id : '';
    if (window.XALGVSidebar) window.XALGVSidebar.setActive(currentConvId);
    if (topTitle) topTitle.textContent = conv ? conv.title : 'New chat';

    const messages = (conv && conv.messages) || [];
    if (messages.length === 0) {
      welcome.hidden = false;
      list.hidden = true;
      list.replaceChildren();
      return;
    }

    welcome.hidden = true;
    list.hidden = false;
    list.replaceChildren();

    let lastUserPrompt = '';
    messages.forEach((msg, idx) => {
      if (msg.role === 'user') {
        lastUserPrompt = msg.content;
        list.appendChild(buildUserRow(msg));
      } else {
        const isLastAssistant = idx === messages.length - 1;
        msg.promptForRegenerate = lastUserPrompt;
        msg.specialist = (msg.metadata && msg.metadata.specialist) || conv.specialist || 'general';
        const { row, applyState } = buildAssistantRow(msg, isLastAssistant);
        list.appendChild(row);

        const isRunning = msg.run && !['completed', 'failed', 'killed', 'awaiting_human'].includes(msg.run.status);
        if (isRunning && msg.run_id) {
          attachRunWatcher(msg.run_id, applyState, msg.created_at);
        }
      }
    });

    scrollToBottom(true);
  }

  function attachRunWatcher(runId, applyState, createdAt) {
    if (activeStopWatch) activeStopWatch();
    activeRunId = runId;
    setBusyState(true);

    activeStopWatch = window.XALGVAgentStatus.watchRun(runId, {
      onUpdate: (snapshot) => {
        applyState(snapshot.summary || '', snapshot, createdAt);
        scrollToBottom(false);
      },
      onDone: (snapshot) => {
        activeRunId = '';
        activeStopWatch = null;
        setBusyState(false);
        applyState(snapshot.summary || `Finished with status: ${snapshot.status}.`, snapshot, createdAt);
        scrollToBottom(false);
        if (window.XALGVSidebar) window.XALGVSidebar.refresh();
      },
      onError: () => {},
    });
  }

  async function openConversation(convId) {
    if (activeStopWatch) {
      activeStopWatch();
      activeStopWatch = null;
    }
    activeRunId = '';
    setBusyState(false);

    const resp = await fetch(`/api/conversations/${encodeURIComponent(convId)}`);
    if (!resp.ok) return;
    const data = await resp.json();
    renderConversation(data.conversation);
    if (window.history && window.history.replaceState) {
      window.history.replaceState({}, '', `/?c=${encodeURIComponent(convId)}`);
    }
  }

  function startNewChat() {
    if (activeStopWatch) {
      activeStopWatch();
      activeStopWatch = null;
    }
    activeRunId = '';
    setBusyState(false);
    renderConversation(null);
    if (window.history && window.history.replaceState) {
      window.history.replaceState({}, '', '/');
    }
    const input = document.getElementById('composer-input');
    if (input) input.focus();
  }

  function updateSendAvailability() {
    const input = document.getElementById('composer-input');
    const sendBtn = document.getElementById('composer-send-btn');
    if (input && sendBtn) {
      sendBtn.disabled = input.value.trim().length === 0;
    }
  }

  function autoResizeTextarea(el) {
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }

  function clearAttachment() {
    attachedImageBase64 = null;
    const bar = document.getElementById('composer-attachment-bar');
    const fileInput = document.getElementById('composer-file-input');
    if (bar) bar.hidden = true;
    if (fileInput) fileInput.value = '';
  }

  async function submitPrompt(promptText, opts) {
    const text = (promptText || '').trim();
    if (!text) return;

    const modelState = window.XALGVModels ? window.XALGVModels.getState() : {};
    const specialistEl = document.getElementById('composer-specialist');
    const specialist = (opts && opts.specialist) || (specialistEl ? specialistEl.value : 'general');
    const model = modelState.active_model || null;

    const input = document.getElementById('composer-input');
    if (input) {
      input.value = '';
      autoResizeTextarea(input);
      updateSendAvailability();
    }

    const imagePayload = attachedImageBase64;
    clearAttachment();

    const welcome = document.getElementById('welcome-screen');
    const list = document.getElementById('message-list');
    if (welcome && list) {
      welcome.hidden = true;
      list.hidden = false;
    }

    setBusyState(true);
    try {
      const resp = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prompt: text,
          conversation_id: currentConvId || null,
          model,
          specialist,
          image_base64: imagePayload,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || 'Failed to submit task.');
      }

      currentConvId = data.conversation_id;
      if (window.history && window.history.replaceState) {
        window.history.replaceState({}, '', `/?c=${encodeURIComponent(currentConvId)}`);
      }
      if (window.XALGVSidebar) {
        window.XALGVSidebar.setActive(currentConvId);
        window.XALGVSidebar.refresh();
      }
      const topTitle = document.getElementById('topbar-title');
      if (topTitle && topTitle.textContent === 'New chat') {
        topTitle.textContent = text.split('\n')[0].slice(0, 64);
      }

      if (list) {
        list.appendChild(buildUserRow(data.user_message));
        const assistantMsg = Object.assign({}, data.assistant_message, {
          promptForRegenerate: text,
          specialist,
          run: {
            run_id: data.run_id,
            status: 'planning',
            active_specialist: specialist,
            current_task: 'Planning task...',
            model: data.model,
            plan: [],
            steps: [],
            task_verification: 'not_evaluated',
            artifacts: [],
            summary: '',
          },
        });
        const { row, applyState } = buildAssistantRow(assistantMsg, true);
        list.appendChild(row);
        scrollToBottom(true);
        attachRunWatcher(data.run_id, applyState, assistantMsg.created_at);
      }
    } catch (err) {
      setBusyState(false);
      if (list) {
        const errBanner = document.createElement('div');
        errBanner.className = 'banner-error';
        errBanner.textContent = err.message;
        list.appendChild(errBanner);
        scrollToBottom(true);
      }
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    if (document.body.dataset.page !== 'chats') return;

    const chatView = document.getElementById('chat-view');
    const initialConv = chatView ? chatView.dataset.initialConv : '';
    const initialSpecialist = chatView ? chatView.dataset.initialSpecialist : 'general';
    const specialistEl = document.getElementById('composer-specialist');
    if (specialistEl && initialSpecialist) {
      specialistEl.value = initialSpecialist;
    }

    if (initialConv) {
      openConversation(initialConv);
    }

    const scroller = document.getElementById('chat-scroll');
    if (scroller) {
      scroller.addEventListener('scroll', () => {
        const distFromBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
        userScrolledUp = distFromBottom > 60;
      });
    }

    const input = document.getElementById('composer-input');
    const form = document.getElementById('composer-form');
    if (input) {
      input.addEventListener('input', () => {
        autoResizeTextarea(input);
        updateSendAvailability();
      });
      input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          if (input.value.trim() && !input.disabled) {
            submitPrompt(input.value);
          }
        }
      });
    }
    if (form) {
      form.addEventListener('submit', (e) => {
        e.preventDefault();
        if (input && input.value.trim()) {
          submitPrompt(input.value);
        }
      });
    }

    const stopBtn = document.getElementById('composer-stop-btn');
    if (stopBtn) {
      stopBtn.addEventListener('click', async () => {
        if (!activeRunId) return;
        await fetch(`/api/runs/${encodeURIComponent(activeRunId)}/stop`, { method: 'POST' });
      });
    }

    const attachBtn = document.getElementById('composer-attach-btn');
    const fileInput = document.getElementById('composer-file-input');
    const clearBtn = document.getElementById('composer-attachment-clear');
    if (attachBtn && fileInput) {
      attachBtn.addEventListener('click', () => fileInput.click());
      fileInput.addEventListener('change', () => {
        const file = fileInput.files[0];
        if (!file) return;
        if (file.size > 8 * 1024 * 1024) {
          window.alert('Image exceeds the 8 MiB limit.');
          clearAttachment();
          return;
        }
        const reader = new FileReader();
        reader.onload = () => {
          const result = String(reader.result || '');
          attachedImageBase64 = result.split(',')[1] || null;
          const bar = document.getElementById('composer-attachment-bar');
          const thumb = document.getElementById('composer-attachment-thumb');
          const name = document.getElementById('composer-attachment-name');
          if (thumb) thumb.src = result;
          if (name) name.textContent = file.name;
          if (bar) bar.hidden = false;
        };
        reader.readAsDataURL(file);
      });
    }
    if (clearBtn) clearBtn.addEventListener('click', clearAttachment);

    document.querySelectorAll('.suggestion-card').forEach((card) => {
      card.addEventListener('click', () => {
        const spec = card.dataset.specialist || 'general';
        const prompt = card.dataset.prompt || '';
        if (specialistEl) specialistEl.value = spec;
        if (input) {
          input.value = prompt;
          autoResizeTextarea(input);
          updateSendAvailability();
          input.focus();
        }
      });
    });
  });

  window.XALGVChat = {
    openConversation,
    startNewChat,
    submitPrompt,
  };
})();
