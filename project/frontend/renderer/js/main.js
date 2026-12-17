// Orchestrator: wires modules, 5-module routing, sub-tabs, polling, notifications, and lifecycle.
import { api, API_BASE, getStoredUser, onConnectionStatus } from './api.js';
import {
  appState,
  VIEW_META,
  LEGACY_VIEW_REDIRECTS,
  loadStorage,
  saveSettings,
  loadNav,
  saveNav
} from './state.js';
import { els } from './dom.js';
import {
  notify,
  withButtonBusy,
  getNotifications,
  getUnreadNotificationCount,
  markAllNotificationsRead,
  escapeHtml,
  fmtTimeShort
} from './ui.js';
import { initLayout, applySettingsToForm, applySidebarUiState, closeSidebarMobile } from './layout.js';
import { initAccount, renderUserState, isAuthenticated, goToLogin } from './account.js';
import { initConfirmDialog } from './confirm-dialog.js';
import { createCameraModule } from './camera.js';
import { createLogModule } from './logs.js';

import * as overview from './views/overview.js';
import * as history from './views/history.js';
import * as reports from './views/reports.js';
import * as parking from './views/parking.js';
import * as soc from './views/soc.js';
import * as slots from './views/slots.js';
import * as rfid from './views/rfid.js';
import * as ai from './views/ai.js';
import * as system from './views/system.js';
import * as simulator from './views/simulator.js';

let mainPoll = null;
let cameraPoll = null;
let pollBusy = false;
let appStarted = false;

// ---- Header Notification Popover & Connection Pill ----
function renderNotifBell() {
  const unread = getUnreadNotificationCount();
  if (els.notifUnreadBadge) {
    els.notifUnreadBadge.textContent = unread > 99 ? '99+' : String(unread);
    els.notifUnreadBadge.classList.toggle('is-hidden', unread <= 0);
  }
  if (!els.notifPopoverList) return;
  const items = getNotifications().slice(0, 12);
  if (items.length === 0) {
    els.notifPopoverList.innerHTML = '<p class="empty" style="padding:14px;">No notifications yet.</p>';
    return;
  }
  els.notifPopoverList.innerHTML = items.map((n) => `
    <div class="notif-pop-item ${n.read ? '' : 'is-unread'}">
      <span class="notif-dot is-${escapeHtml(n.type || 'info')}"></span>
      <div>
        <div class="notif-pop-msg">${escapeHtml(n.message)}</div>
        <div class="notif-pop-time">${escapeHtml(fmtTimeShort(n.timestamp))}</div>
      </div>
    </div>
  `).join('');
}

function setNotifPopoverOpen(open) {
  if (!els.notifPopover || !els.notifBellBtn) return;
  els.notifPopover.classList.toggle('is-hidden', !open);
  els.notifBellBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function updateConnPill(status) {
  if (!els.connStatusPill || !els.connStatusText) return;
  const online = typeof status === 'boolean' ? status : status !== 'offline';
  els.connStatusPill.classList.toggle('is-online', online);
  els.connStatusPill.classList.toggle('is-offline', !online);
  els.connStatusText.textContent = online ? 'Online' : 'Offline';
}

// ---- Cross-view orchestration ----
async function refreshLiveOperations(targetLotId = null) {
  const lotId = targetLotId || parking.getSelectedLotId() || appState.parkingLots[0]?.id || null;
  await Promise.allSettled([
    overview.refreshDashboard(),
    parking.loadParkingLots(),
    soc.refreshSoc(),
    rfid.refreshRfidEventLogs(),
    ...(lotId && appState.currentView === 'live' ? [parking.openParkingLotDetail(lotId), slots.refreshSlotsMap(lotId)] : []),
    ...(appState.currentView === 'sessions' ? [history.refreshSessions()] : [])
  ]);
  simulator.syncSimulatorDrawerHeader();
}

async function onCameraMutated() {
  await overview.refreshOverviewMetrics();
  if (appState.currentView === 'live') {
    await Promise.allSettled([
      parking.loadParkingLots(),
      soc.refreshSoc(),
      ...(parking.getSelectedLotId() ? [parking.openParkingLotDetail(parking.getSelectedLotId())] : [])
    ]);
  }
  if (appState.currentView === 'sessions') await history.refreshSessions();
  if (appState.currentView === 'analytics' && appState.analyticsTab === 'plates') {
    await history.refreshPlates();
  }
}

function onCamerasUpdated() {
  ai.renderAiCameraOptions();
  parking.renderLotCameraOptions();
}

const cameraModule = createCameraModule({
  els,
  state: appState,
  api,
  notify,
  onCameraMutated,
  onCamerasUpdated
});
const logModule = createLogModule({ els, state: appState, notify });

// ---- Internal sub-tabs (Analytics & Setup) ----
function switchAnalyticsTab(tabName) {
  if (!['reports', 'plates', 'logs'].includes(tabName)) return;
  appState.analyticsTab = tabName;
  saveNav({ analyticsTab: tabName });

  for (const btn of els.analyticsTabBtns) {
    btn.classList.toggle('is-active', btn.dataset.analyticsTab === tabName);
  }
  for (const panel of els.analyticsTabPanels) {
    panel.classList.toggle('is-active', panel.dataset.analyticsPanel === tabName);
  }

  if (appState.currentView === 'analytics') {
    if (tabName === 'reports') {
      reports.refreshReports().catch((err) => notify(`Reports error: ${err.message}`, 'warn'));
    } else if (tabName === 'plates') {
      history.refreshPlates().catch((err) => notify(`Plate reads error: ${err.message}`, 'warn'));
    }
    logModule.onViewChange('analytics', tabName);
  }
}

function switchSetupTab(tabName, { scrollToId = null } = {}) {
  if (!['lots', 'cameras', 'ai', 'system', 'account'].includes(tabName)) return;
  appState.setupTab = tabName;
  saveNav({ setupTab: tabName });

  for (const btn of els.setupTabBtns) {
    btn.classList.toggle('is-active', btn.dataset.setupTab === tabName);
  }
  for (const panel of els.setupTabPanels) {
    panel.classList.toggle('is-active', panel.dataset.setupPanel === tabName);
  }

  const inSetup = appState.currentView === 'setup';
  if (inSetup && tabName === 'cameras') {
    cameraModule.activateDashboardStreams();
  } else {
    cameraModule.deactivateDashboardStreams();
  }

  if (inSetup && tabName === 'ai') {
    ai.refreshAiStatus().catch((err) => notify(`AI status error: ${err.message}`, 'warn'));
  } else {
    ai.stopAiLiveTest();
  }

  if (inSetup && tabName === 'lots') {
    parking.loadParkingLots().catch((err) => notify(`Lots error: ${err.message}`, 'warn'));
  }

  if (inSetup && tabName === 'system') {
    system.runHealthCheck(false).catch((err) => notify(`Health check error: ${err.message}`, 'warn'));
    system.refreshCoreIotStatus(true).catch(() => { });
    system.renderNotificationsHistory();
    if (scrollToId) {
      requestAnimationFrame(() => {
        document.getElementById(scrollToId)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    }
  }
}

// ---- Primary 5-Module Navigation ----
function resolveRoute(rawName) {
  if (VIEW_META[rawName]) return { view: rawName, subtab: null };
  if (LEGACY_VIEW_REDIRECTS[rawName]) return LEGACY_VIEW_REDIRECTS[rawName];
  return null;
}

function switchView(rawViewName, { updateHash = true } = {}) {
  const resolved = resolveRoute(rawViewName);
  if (!resolved) return;
  const viewName = resolved.view;
  appState.currentView = viewName;

  if (resolved.subtab) {
    if (viewName === 'analytics') switchAnalyticsTab(resolved.subtab);
    if (viewName === 'setup') switchSetupTab(resolved.subtab);
  }

  saveNav({ view: viewName });
  if (updateHash && location.hash.replace(/^#/, '') !== viewName) {
    location.hash = viewName;
  }

  for (const item of els.navItems) {
    item.classList.toggle('is-active', item.dataset.view === viewName);
  }
  for (const panel of els.viewPanels) {
    panel.classList.toggle('is-active', panel.dataset.viewPanel === viewName);
  }

  els.pageTitle.textContent = VIEW_META[viewName].title;
  els.pageDesc.textContent = VIEW_META[viewName].desc;

  if (viewName === 'live') {
    overview.refreshDashboard().catch((err) => notify(`Dashboard error: ${err.message}`, 'warn'));
    soc.refreshSoc().catch((err) => notify(`Review queue error: ${err.message}`, 'warn'));
    const initialSelected = parking.getSelectedLotId();
    parking.loadParkingLots()
      .then(async () => {
        const currentSelected = parking.getSelectedLotId();
        const isValidLot = (id) => Boolean(id) && appState.parkingLots.some((l) => l.id === Number(id));
        const targetId = isValidLot(currentSelected)
          ? currentSelected
          : isValidLot(initialSelected)
            ? initialSelected
            : (appState.parkingLots[0]?.id || null);
        await Promise.all([
          parking.refreshSnapshotList(),
          targetId ? parking.openParkingLotDetail(targetId) : Promise.resolve(),
          targetId ? slots.refreshSlotsMap(targetId) : Promise.resolve()
        ]);
        simulator.syncSimulatorDrawerHeader();
      })
      .catch((err) => notify(`Live operations error: ${err.message}`, 'warn'));
  } else {
    parking.closeLotDetailStreams();
    parking.stopCaptureStatusPolling();
    soc.stopSocLiveStream();
  }

  if (viewName === 'sessions') {
    history.refreshSessions().catch((err) => notify(`Sessions error: ${err.message}`, 'warn'));
  }

  if (viewName === 'passes') {
    rfid.loadRfidCards().catch((err) => notify(`RFID cards error: ${err.message}`, 'warn'));
    rfid.refreshRfidEventLogs().catch((err) => notify(`RFID logs error: ${err.message}`, 'warn'));
  }

  if (viewName === 'analytics') {
    if (appState.analyticsTab === 'reports') {
      reports.refreshReports().catch((err) => notify(`Reports error: ${err.message}`, 'warn'));
    } else if (appState.analyticsTab === 'plates') {
      history.refreshPlates().catch((err) => notify(`Plate reads error: ${err.message}`, 'warn'));
    }
  }

  if (viewName === 'setup') {
    switchSetupTab(appState.setupTab);
  } else {
    cameraModule.deactivateDashboardStreams();
    ai.stopAiLiveTest();
  }

  logModule.onViewChange(viewName, appState.analyticsTab);
}

function getInitialView() {
  const fromHash = location.hash.replace(/^#/, '');
  if (resolveRoute(fromHash)) return fromHash;
  const saved = loadNav().view;
  if (resolveRoute(saved)) return saved;
  return 'live';
}

async function pollActiveView() {
  if (document.hidden || pollBusy) return;
  pollBusy = true;
  try {
    const view = appState.currentView;
    if (view === 'live') {
      await Promise.allSettled([
        overview.refreshDashboard(),
        parking.loadParkingLots(),
        soc.refreshSoc(),
        ...(parking.isSnapshotsTabActive?.() ? [parking.refreshSnapshotList()] : []),
        ...(parking.getSelectedLotId() ? [parking.openParkingLotDetail(parking.getSelectedLotId()), slots.refreshSlotsMap(parking.getSelectedLotId())] : [])
      ]);
    } else if (view === 'sessions') {
      await history.refreshSessions();
    } else if (view === 'passes') {
      await rfid.refreshRfidEventLogs();
    } else if (view === 'analytics' && appState.analyticsTab === 'plates') {
      await history.refreshPlates();
    } else if (view === 'setup' && appState.setupTab === 'ai') {
      await ai.refreshAiStatus();
    } else if (view === 'setup' && appState.setupTab === 'lots') {
      await parking.loadParkingLots();
    }
    if (view !== 'live') {
      await soc.refreshSocBadge().catch(() => { });
    }
  } catch (err) {
    console.error(err);
  } finally {
    pollBusy = false;
  }
}

// ---- Polling (scoped to active view) ----
function resetPolling() {
  if (mainPoll) { clearInterval(mainPoll); mainPoll = null; }
  if (cameraPoll) { clearInterval(cameraPoll); cameraPoll = null; }
  if (!appState.settings.autoRefresh) return;

  const ms = Math.max(2000, appState.settings.refreshSeconds * 1000);

  mainPoll = setInterval(() => {
    pollActiveView();
  }, ms);

  cameraPoll = setInterval(() => {
    if (document.hidden) return;
    if (
      appState.currentView === 'live'
      || (appState.currentView === 'setup' && ['cameras', 'lots', 'ai', 'system'].includes(appState.setupTab))
    ) {
      cameraModule.loadCameras().catch(console.error);
    }
  }, Math.max(5000, ms + 2000));
}

// ---- Global Event Listeners ----
function bindGlobalEvents() {
  for (const item of els.navItems) {
    item.addEventListener('click', () => {
      switchView(item.dataset.view);
      closeSidebarMobile();
    });
  }

  for (const btn of els.analyticsTabBtns) {
    btn.addEventListener('click', () => switchAnalyticsTab(btn.dataset.analyticsTab));
  }
  for (const btn of els.setupTabBtns) {
    btn.addEventListener('click', () => switchSetupTab(btn.dataset.setupTab));
  }

  window.addEventListener('scp:open-setup-tab', (ev) => {
    const subtab = ev.detail?.subtab || 'lots';
    switchView('setup');
    switchSetupTab(subtab, { scrollToId: ev.detail?.scrollToId || null });
  });

  if (els.liveLotSelect) {
    els.liveLotSelect.addEventListener('change', () => {
      const lid = Number(els.liveLotSelect.value || 0);
      if (lid) slots.refreshSlotsMap(lid);
    });
  }
  window.addEventListener('scp:open-lot', (ev) => {
    const lid = Number(ev.detail?.lotId || 0);
    if (ev.detail?.switchToLive) {
      switchView('live');
    }
    if (lid && appState.currentView === 'live') {
      slots.refreshSlotsMap(lid);
    }
  });

  window.addEventListener('hashchange', () => {
    const raw = location.hash.replace(/^#/, '');
    const resolved = resolveRoute(raw);
    if (resolved && (resolved.view !== appState.currentView || resolved.subtab)) {
      switchView(raw, { updateHash: false });
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && appStarted && appState.settings.autoRefresh) {
      pollActiveView();
    }
  });

  onConnectionStatus(updateConnPill);
  window.addEventListener('notificationschange', () => {
    renderNotifBell();
    if (appState.currentView === 'setup' && appState.setupTab === 'system') {
      system.renderNotificationsHistory();
    }
  });

  els.notifBellBtn?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    const isHidden = els.notifPopover?.classList.contains('is-hidden');
    setNotifPopoverOpen(Boolean(isHidden));
  });
  els.notifMarkAllBtn?.addEventListener('click', () => markAllNotificationsRead());
  els.notifViewAllBtn?.addEventListener('click', () => {
    setNotifPopoverOpen(false);
    switchView('setup');
    switchSetupTab('system', { scrollToId: 'notifHistorySection' });
  });
  document.addEventListener('click', (ev) => {
    if (!els.notifPopover || els.notifPopover.classList.contains('is-hidden')) return;
    if (els.notifPopover.contains(ev.target) || els.notifBellBtn?.contains(ev.target)) return;
    setNotifPopoverOpen(false);
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.notifPopover && !els.notifPopover.classList.contains('is-hidden')) {
      setNotifPopoverOpen(false);
    }
  });

  els.cameraForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const name = els.cameraName.value.trim();
    const sourceUrl = els.cameraUrl.value.trim();
    if (!name || !sourceUrl) return;
    const submitBtn = ev.submitter || els.cameraForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(submitBtn, 'Adding…', () => api('/api/v1/cameras', {
        method: 'POST',
        body: JSON.stringify({ name, source_url: sourceUrl, enabled: true })
      }));
      els.cameraForm.reset();
      await cameraModule.loadCameras();
      await onCameraMutated();
      notify('Camera added', 'success');
    } catch (err) {
      notify(`Failed to add camera: ${err.message}`, 'error');
    }
  });

  els.settingsForm.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const refreshSeconds = Number(els.refreshSeconds.value || 3);
    appState.settings.refreshSeconds = Math.min(60, Math.max(2, refreshSeconds));
    appState.settings.autoRefresh = Boolean(els.autoRefresh.checked);
    applySettingsToForm();
    saveSettings(appState);
    applySidebarUiState();
    resetPolling();
    notify('Preferences saved', 'success');
  });
}

// ---- Lifecycle ----
async function startApp() {
  if (appStarted) return;
  appStarted = true;
  try {
    const [, , , , healthData] = await Promise.all([
      cameraModule.loadCameras(),
      parking.loadParkingLots(),
      rfid.loadRfidCards(),
      soc.refreshSocBadge(),
      api('/health').catch(() => null)
    ]);
    if (healthData) {
      parking.applyHealthConfig?.(healthData);
      soc.applyHealthConfig?.(healthData);
      simulator.syncSimulatorDrawerHeader();
    }
    notify('Connected', 'success');
  } catch (err) {
    notify(`Backend unreachable (${API_BASE}): ${err.message}`, 'error');
  }
  switchView(getInitialView());
  resetPolling();
}

function stopApp() {
  appStarted = false;
  if (mainPoll) { clearInterval(mainPoll); mainPoll = null; }
  if (cameraPoll) { clearInterval(cameraPoll); cameraPoll = null; }
  cameraModule.deactivateDashboardStreams();
  parking.closeLotDetailStreams();
  parking.stopCaptureStatusPolling();
  soc.closeReviewModal();
  simulator.closeSimulatorDrawer();
  ai.stopAiLiveTest();
}

async function bootstrap() {
  if (!isAuthenticated()) {
    goToLogin();
    return;
  }

  loadStorage(appState);
  renderNotifBell();
  appState.user.username = getStoredUser();
  applySettingsToForm();
  applySidebarUiState();
  renderUserState();
  switchAnalyticsTab(appState.analyticsTab);
  switchSetupTab(appState.setupTab);

  bindGlobalEvents();
  initLayout();
  initConfirmDialog();
  initAccount({ onLogout: stopApp });
  overview.initOverview();
  history.initHistory({
    onSocAction: () => soc.refreshSocBadge().catch(() => { })
  });
  reports.initReports();
  parking.initParking({
    onLotsLoaded: (lots) => {
      overview.renderOverviewLots(lots);
      history.populateLotFilter?.(lots);
      reports.populateLotFilter?.(lots);
      simulator.syncSimulatorDrawerHeader();
    },
    onGateEvent: (lotId) => refreshLiveOperations(lotId),
    onLotReset: (lotId) => refreshLiveOperations(lotId)
  });
  soc.initSoc({
    onResolved: (lotId) => refreshLiveOperations(lotId)
  });
  simulator.initSimulator({
    onAfterSimulation: (lotId) => refreshLiveOperations(lotId)
  });
  rfid.initRfid({
    onEvent: () => refreshLiveOperations(),
    onCardsChanged: () => {
      parking.renderSimCardOptions();
    }
  });
  ai.initAi();
  slots.initSlots();
  system.initSystem();
  cameraModule.init();
  logModule.init();
  parking.resetLotForm();
  rfid.renderRfidLogs();

  try {
    const me = await api('/api/v1/auth/me');
    appState.user.username = me.username;
    renderUserState();
  } catch {
    return;
  }

  await startApp();
}

bootstrap();
