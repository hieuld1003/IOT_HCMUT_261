// Sidebar drawer/collapse, theme switcher, and settings form synchronization.
import { API_BASE } from './api.js';
import { appState, saveSettings, saveTheme } from './state.js';
import { els } from './dom.js';

export function isMobileViewport() {
  return window.matchMedia('(max-width: 1180px)').matches;
}

export function applySettingsToForm() {
  els.refreshSeconds.value = String(appState.settings.refreshSeconds);
  els.autoRefresh.checked = appState.settings.autoRefresh;
  els.apiBaseReadonly.value = API_BASE;
}

export function applyTheme(theme) {
  const next = theme === 'dark' ? 'dark' : 'light';
  appState.theme = next;
  document.documentElement.dataset.theme = next;
  saveTheme(next);
  if (els.themeToggleBtn) {
    els.themeToggleBtn.textContent = next === 'dark' ? 'Light' : 'Dark';
    els.themeToggleBtn.setAttribute('aria-label', next === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
    els.themeToggleBtn.setAttribute('title', next === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
  }
  window.dispatchEvent(new CustomEvent('themechange', { detail: { theme: next } }));
}

let headerInView = true;

function syncFloatingExpandBtn() {
  if (!els.sidebarExpandBtn) return;
  const mobile = isMobileViewport();
  const sidebarHidden = mobile
    ? !els.appShell.classList.contains('sidebar-mobile-open')
    : appState.settings.sidebarCollapsed;
  els.sidebarExpandBtn.classList.toggle('is-floating', sidebarHidden && !headerInView);
}

export function applySidebarUiState() {
  const mobile = isMobileViewport();
  if (mobile) {
    els.appShell.classList.remove('sidebar-hidden');
    const isOpen = els.appShell.classList.contains('sidebar-mobile-open');
    if (els.sidebar) els.sidebar.inert = !isOpen;
    if (els.sidebarOverlay) {
      els.sidebarOverlay.setAttribute('aria-hidden', String(!isOpen));
      els.sidebarOverlay.tabIndex = isOpen ? 0 : -1;
    }
    const toggleLabel = isOpen ? 'Close menu' : 'Open menu';
    els.sidebarToggleBtn.setAttribute('aria-label', toggleLabel);
    els.sidebarToggleBtn.setAttribute('title', toggleLabel);
    els.sidebarToggleBtn.setAttribute('aria-expanded', String(isOpen));
    els.sidebarExpandBtn.setAttribute('title', 'Open menu');
    syncFloatingExpandBtn();
    return;
  }

  els.appShell.classList.remove('sidebar-mobile-open');
  els.appShell.classList.toggle('sidebar-hidden', appState.settings.sidebarCollapsed);
  const collapsed = appState.settings.sidebarCollapsed;
  if (els.sidebar) els.sidebar.inert = collapsed;
  if (els.sidebarOverlay) {
    els.sidebarOverlay.setAttribute('aria-hidden', 'true');
    els.sidebarOverlay.tabIndex = -1;
  }
  const toggleLabel = collapsed ? 'Show menu' : 'Hide menu';
  els.sidebarToggleBtn.setAttribute('aria-label', toggleLabel);
  els.sidebarToggleBtn.setAttribute('title', toggleLabel);
  els.sidebarToggleBtn.setAttribute('aria-expanded', String(!collapsed));
  els.sidebarExpandBtn.setAttribute('title', 'Open menu');
  syncFloatingExpandBtn();
}

export function toggleSidebar() {
  if (isMobileViewport()) {
    els.appShell.classList.toggle('sidebar-mobile-open');
    applySidebarUiState();
    return;
  }
  appState.settings.sidebarCollapsed = !appState.settings.sidebarCollapsed;
  saveSettings(appState);
  applySidebarUiState();
}

export function closeSidebarMobile() {
  if (!isMobileViewport()) return;
  els.appShell.classList.remove('sidebar-mobile-open');
  applySidebarUiState();
}

export function initLayout() {
  applyTheme(appState.theme);
  els.themeToggleBtn?.addEventListener('click', () => {
    applyTheme(appState.theme === 'dark' ? 'light' : 'dark');
  });

  els.sidebarToggleBtn.addEventListener('click', toggleSidebar);
  els.sidebarExpandBtn.addEventListener('click', () => {
    if (isMobileViewport()) {
      els.appShell.classList.add('sidebar-mobile-open');
      applySidebarUiState();
      return;
    }
    appState.settings.sidebarCollapsed = false;
    saveSettings(appState);
    applySidebarUiState();
  });
  els.sidebarOverlay.addEventListener('click', closeSidebarMobile);
  window.addEventListener('resize', applySidebarUiState);
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeSidebarMobile();
  });

  if (els.globalHead && 'IntersectionObserver' in window) {
    const headerObserver = new IntersectionObserver(
      (entries) => {
        headerInView = Boolean(entries[0]?.isIntersecting);
        syncFloatingExpandBtn();
      },
      { threshold: 0 }
    );
    headerObserver.observe(els.globalHead);
  }
}
