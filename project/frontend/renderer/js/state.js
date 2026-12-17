export const VIEW_META = {
  live: {
    title: 'Live Operations',
    desc: 'Active lot monitoring, gate feeds, and exception resolution.'
  },
  sessions: {
    title: 'Sessions & Vehicles',
    desc: 'Search parking history, inspect photos, AI match, and gate logs.'
  },
  passes: {
    title: 'Passes & Cards',
    desc: 'Register RFID cards, manage card status, and audit tap events.'
  },
  analytics: {
    title: 'Analytics & Logs',
    desc: 'Traffic reports, ANPR plate reads, and unified audit logs.'
  },
  setup: {
    title: 'Setup & System',
    desc: 'Parking lots, cameras, AI lab, system diagnostics, and account security.'
  }
};

// Backward-compatible redirect map for bookmarked and legacy views.
export const LEGACY_VIEW_REDIRECTS = {
  overview: { view: 'live' },
  parking: { view: 'live' },
  soc: { view: 'live' },
  rfid: { view: 'passes' },
  cameras: { view: 'setup', subtab: 'cameras' },
  ai: { view: 'setup', subtab: 'ai' },
  settings: { view: 'setup', subtab: 'system' },
  reports: { view: 'analytics', subtab: 'reports' },
  plates: { view: 'analytics', subtab: 'plates' },
  logs: { view: 'analytics', subtab: 'logs' },
  system: { view: 'setup', subtab: 'system' },
  user: { view: 'setup', subtab: 'account' }
};

const STORAGE_KEYS = {
  settings: 'scp_settings_v1',
  nav: 'scp_nav_v1',
  theme: 'scp_theme_v1'
};

export function loadNav() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.nav)) || {};
  } catch {
    return {};
  }
}

export function saveNav(patch) {
  try {
    const next = { ...loadNav(), ...patch };
    localStorage.setItem(STORAGE_KEYS.nav, JSON.stringify(next));
  } catch {
    // ignore storage failures
  }
}

export function loadTheme() {
  try {
    const saved = localStorage.getItem(STORAGE_KEYS.theme);
    return saved === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function saveTheme(theme) {
  try {
    localStorage.setItem(STORAGE_KEYS.theme, theme === 'dark' ? 'dark' : 'light');
  } catch {
    // ignore
  }
}

export const appState = {
  currentView: 'live',
  analyticsTab: 'reports',
  setupTab: 'lots',
  theme: 'light',
  cameras: [],
  focusedCameraId: null,
  rfidLogs: [],
  rfidCards: [],
  parkingLots: [],
  health: null,
  user: {
    username: ''
  },
  settings: {
    refreshSeconds: 3,
    autoRefresh: true,
    sidebarCollapsed: false
  }
};

export function loadStorage(state) {
  state.theme = loadTheme();
  const nav = loadNav();
  if (['reports', 'plates', 'logs'].includes(nav.analyticsTab)) {
    state.analyticsTab = nav.analyticsTab;
  }
  if (['lots', 'cameras', 'ai', 'system', 'account'].includes(nav.setupTab)) {
    state.setupTab = nav.setupTab;
  }
  try {
    const rawSettings = localStorage.getItem(STORAGE_KEYS.settings);
    if (rawSettings) {
      const parsed = JSON.parse(rawSettings);
      if (typeof parsed.refreshSeconds === 'number') {
        state.settings.refreshSeconds = Math.min(60, Math.max(2, parsed.refreshSeconds));
      }
      if (typeof parsed.autoRefresh === 'boolean') {
        state.settings.autoRefresh = parsed.autoRefresh;
      }
      if (typeof parsed.sidebarCollapsed === 'boolean') {
        state.settings.sidebarCollapsed = parsed.sidebarCollapsed;
      }
    }
  } catch {
    // ignore invalid local storage
  }
}

export function saveSettings(state) {
  localStorage.setItem(STORAGE_KEYS.settings, JSON.stringify(state.settings));
}
