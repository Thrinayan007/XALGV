/* Sidebar collapse/drawer, conversation search, rename, and delete */
(function () {
  const SIDEBAR_KEY = 'xalgv-sidebar-collapsed';
  let conversations = [];
  let activeConversationId = '';
  let searchQuery = '';

  function isMobile() {
    return window.innerWidth <= 900;
  }

  function applySidebarState() {
    const shell = document.getElementById('app-shell');
    if (!shell) return;
    if (isMobile()) {
      shell.classList.remove('sidebar-collapsed');
      return;
    }
    let collapsed = false;
    try {
      collapsed = localStorage.getItem(SIDEBAR_KEY) === '1';
    } catch (_) {}
    shell.classList.toggle('sidebar-collapsed', collapsed);
  }

  function toggleSidebar() {
    const shell = document.getElementById('app-shell');
    if (!shell) return;
    if (isMobile()) {
      shell.classList.toggle('mobile-sidebar-open');
      return;
    }
    const next = !shell.classList.contains('sidebar-collapsed');
    shell.classList.toggle('sidebar-collapsed', next);
    try {
      localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0');
    } catch (_) {}
  }

  function closeMobileDrawer() {
    const shell = document.getElementById('app-shell');
    if (shell) shell.classList.remove('mobile-sidebar-open');
  }

  function renderConversations() {
    const list = document.getElementById('conversation-list');
    if (!list) return;
    list.replaceChildren();

    if (!conversations || conversations.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'history-empty';
      empty.textContent = searchQuery ? 'No matching chats' : 'No conversations yet';
      list.appendChild(empty);
      return;
    }

    conversations.forEach((conv) => {
      const row = document.createElement('div');
      row.className = 'history-item' + (conv.id === activeConversationId ? ' active' : '');
      row.dataset.convId = conv.id;

      const title = document.createElement('span');
      title.className = 'history-title';
      title.textContent = conv.title || 'New chat';
      title.title = conv.title || 'New chat';
      row.appendChild(title);

      const actions = document.createElement('div');
      actions.className = 'history-actions';

      const renameBtn = document.createElement('button');
      renameBtn.type = 'button';
      renameBtn.className = 'history-action-btn';
      renameBtn.title = 'Rename conversation';
      renameBtn.setAttribute('aria-label', 'Rename conversation');
      renameBtn.innerHTML = '<i data-lucide="pencil"></i>';
      renameBtn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const nextTitle = window.prompt('Rename conversation', conv.title || 'New chat');
        if (!nextTitle || !nextTitle.trim()) return;
        const resp = await fetch(`/api/conversations/${encodeURIComponent(conv.id)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: nextTitle.trim() }),
        });
        if (resp.ok) {
          await loadConversations();
          if (conv.id === activeConversationId) {
            const topTitle = document.getElementById('topbar-title');
            if (topTitle) topTitle.textContent = nextTitle.trim();
          }
        }
      });

      const deleteBtn = document.createElement('button');
      deleteBtn.type = 'button';
      deleteBtn.className = 'history-action-btn';
      deleteBtn.title = 'Delete conversation';
      deleteBtn.setAttribute('aria-label', 'Delete conversation');
      deleteBtn.innerHTML = '<i data-lucide="trash-2"></i>';
      deleteBtn.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (!window.confirm(`Delete "${conv.title || 'this conversation'}"?`)) return;
        const resp = await fetch(`/api/conversations/${encodeURIComponent(conv.id)}`, { method: 'DELETE' });
        if (resp.ok) {
          if (conv.id === activeConversationId && window.XALGVChat) {
            window.XALGVChat.startNewChat();
          }
          await loadConversations();
        }
      });

      actions.appendChild(renameBtn);
      actions.appendChild(deleteBtn);
      row.appendChild(actions);

      row.addEventListener('click', () => {
        closeMobileDrawer();
        if (document.body.dataset.page === 'chats' && window.XALGVChat) {
          window.XALGVChat.openConversation(conv.id);
        } else {
          window.location.href = `/?c=${encodeURIComponent(conv.id)}`;
        }
      });

      list.appendChild(row);
    });

    if (window.lucide) {
      window.lucide.createIcons({ root: list });
    }
  }

  async function loadConversations() {
    try {
      const qs = searchQuery ? `?q=${encodeURIComponent(searchQuery)}` : '';
      const resp = await fetch(`/api/conversations${qs}`);
      if (!resp.ok) return;
      const data = await resp.json();
      conversations = data.conversations || [];
      renderConversations();
    } catch (_) {}
  }

  function setActiveConversation(convId) {
    activeConversationId = convId || '';
    renderConversations();
  }

  function startNewChatNav() {
    closeMobileDrawer();
    if (document.body.dataset.page === 'chats' && window.XALGVChat) {
      window.XALGVChat.startNewChat();
    } else {
      window.location.href = '/';
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    applySidebarState();
    loadConversations();

    const collapseBtn = document.getElementById('sidebar-collapse-btn');
    const expandBtn = document.getElementById('sidebar-expand-btn');
    const backdrop = document.getElementById('sidebar-backdrop');
    if (collapseBtn) collapseBtn.addEventListener('click', toggleSidebar);
    if (expandBtn) expandBtn.addEventListener('click', toggleSidebar);
    if (backdrop) backdrop.addEventListener('click', closeMobileDrawer);

    ['new-chat-btn', 'topbar-new-chat-btn'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('click', startNewChatNav);
    });

    const searchInput = document.getElementById('conversation-search');
    if (searchInput) {
      let timer = null;
      searchInput.addEventListener('input', (e) => {
        searchQuery = e.target.value.trim();
        clearTimeout(timer);
        timer = setTimeout(loadConversations, 180);
      });
    }

    window.addEventListener('resize', applySidebarState);
  });

  window.XALGVSidebar = {
    refresh: loadConversations,
    setActive: setActiveConversation,
  };
})();
