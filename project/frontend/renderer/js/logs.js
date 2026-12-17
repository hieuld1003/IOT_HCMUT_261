import { api } from './api.js';
import { escapeHtml, fmtDate, translateLogMessage } from './ui.js';

const TYPE_LABELS = {
  rfid_in: 'RFID IN',
  rfid_out: 'RFID OUT',
  plate_read: 'PLATE',
  session_in: 'ENTRY',
  session_out: 'EXIT',
  remote_gate: 'GATE',
  soc_action: 'REVIEW',
  coreiot_rpc: 'COREIOT',
  camera_added: 'CAM +',
  camera_removed: 'CAM -'
};

const TYPE_CLASSES = {
  rfid_in: 'log-rfid-in',
  rfid_out: 'log-rfid-out',
  plate_read: 'log-plate',
  session_in: 'log-session-in',
  session_out: 'log-session-out',
  remote_gate: 'log-session-in',
  soc_action: 'log-rfid-out',
  coreiot_rpc: 'log-session-in',
  camera_added: 'log-camera',
  camera_removed: 'log-camera'
};

let refreshTimer = null;
let searchTimer = null;

export function createLogModule({ els, state, notify }) {
  function isLogsActive() {
    return state.currentView === 'analytics' && state.analyticsTab === 'logs';
  }

  async function loadLogs() {
    const hours = parseInt((els.logHours && els.logHours.value) || '24', 10);
    const limit = parseInt((els.logLimit && els.logLimit.value) || '100', 10);
    const logType = els.logTypeFilter?.value || '';
    const q = (els.logSearch?.value || '').trim();

    const params = new URLSearchParams({ hours: String(hours), limit: String(limit) });
    if (logType) params.set('log_type', logType);
    if (q) params.set('q', q);

    try {
      const logs = await api(`/api/v1/logs?${params.toString()}`);
      renderLogs(logs);
    } catch (err) {
      notify(`Failed to load logs: ${err.message}`, 'error');
    }
  }

  function renderLogs(logs) {
    if (!els.logBody) return;
    els.logBody.innerHTML = '';

    if (!logs || logs.length === 0) {
      els.logBody.innerHTML = '<tr><td colspan="3" class="empty">No events in this time window.</td></tr>';
      return;
    }

    for (const log of logs) {
      const tr = document.createElement('tr');
      const cls = TYPE_CLASSES[log.type] || '';
      if (cls) tr.className = cls;

      const time = fmtDate(log.timestamp);
      const typeLabel = TYPE_LABELS[log.type] || log.type;

      tr.innerHTML = `<td class="log-time">${escapeHtml(time)}</td>`
        + `<td class="log-type"><span class="badge ${cls}">${escapeHtml(typeLabel)}</span></td>`
        + `<td class="log-msg">${escapeHtml(translateLogMessage(log.message))}</td>`;
      els.logBody.appendChild(tr);
    }
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    if (els.logAutoRefresh && els.logAutoRefresh.checked && isLogsActive()) {
      const ms = Math.max(2000, Number(state.settings?.refreshSeconds || 3) * 1000);
      refreshTimer = setInterval(() => {
        if (!document.hidden && isLogsActive()) loadLogs();
      }, ms);
    }
  }

  function stopAutoRefresh() {
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
  }

  function init() {
    els.logRefreshBtn?.addEventListener('click', () => {
      loadLogs();
      notify('Logs refreshed', 'success');
    });
    els.logHours?.addEventListener('change', loadLogs);
    els.logLimit?.addEventListener('change', loadLogs);
    els.logTypeFilter?.addEventListener('change', loadLogs);
    els.logSearch?.addEventListener('input', () => {
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(loadLogs, 220);
    });
    els.logAutoRefresh?.addEventListener('change', () => {
      if (els.logAutoRefresh.checked) startAutoRefresh();
      else stopAutoRefresh();
    });
  }

  function onViewChange(view, subtab) {
    if (view === 'analytics' && subtab === 'logs') {
      loadLogs();
      startAutoRefresh();
    } else {
      stopAutoRefresh();
    }
  }

  return {
    init,
    onViewChange,
    loadLogs
  };
}
