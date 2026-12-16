/* Theme system: supports dark, light, and system preference persisted in localStorage */
(function () {
  const STORAGE_KEY = 'xalgv-theme';

  function resolveTheme(choice) {
    if (choice === 'light' || choice === 'dark') {
      return choice;
    }
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }

  function getSavedChoice() {
    try {
      const val = localStorage.getItem(STORAGE_KEY);
      if (val === 'light' || val === 'dark' || val === 'system') return val;
    } catch (_) {}
    return 'system';
  }

  function applyTheme(choice) {
    const resolved = resolveTheme(choice);
    document.documentElement.setAttribute('data-theme', resolved);

    const darkSheet = document.getElementById('hljs-theme-dark');
    const lightSheet = document.getElementById('hljs-theme-light');
    if (darkSheet && lightSheet) {
      darkSheet.disabled = resolved !== 'dark';
      lightSheet.disabled = resolved !== 'light';
    }

    document.querySelectorAll('#settings-theme-segmented button').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.themeChoice === choice);
    });
  }

  function setTheme(choice) {
    try {
      localStorage.setItem(STORAGE_KEY, choice);
    } catch (_) {}
    applyTheme(choice);
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || 'dark';
    setTheme(current === 'dark' ? 'light' : 'dark');
  }

  document.addEventListener('DOMContentLoaded', () => {
    applyTheme(getSavedChoice());

    const toggleBtn = document.getElementById('theme-toggle-btn');
    if (toggleBtn) {
      toggleBtn.addEventListener('click', toggleTheme);
    }

    document.querySelectorAll('#settings-theme-segmented button').forEach((btn) => {
      btn.addEventListener('click', () => setTheme(btn.dataset.themeChoice || 'system'));
    });

    if (window.matchMedia) {
      window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
        if (getSavedChoice() === 'system') {
          applyTheme('system');
        }
      });
    }
  });

  window.XALGVTheme = { applyTheme, setTheme, toggleTheme, getSavedChoice };
})();
