// System health check, CoreIOT Gateway MQTT config & notifications history inside Settings.
import { api, API_BASE } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import {
  notify,
  escapeHtml,
  fmtDate,
  getNotifications,
  markAllNotificationsRead,
  clearNotificationHistory,
  withButtonBusy
} from '../ui.js';

function renderDiagnosticsCards(health, diag) {
  if (!els.healthDiagGrid) return;
  if (!diag) {
    els.healthDiagGrid.innerHTML = `
      <div class="diag-card">
        <div class="diag-head"><span class="diag-title">API &amp; Health</span><span class="chip ${health?.status === 'ok' ? 'chip-in' : 'chip-warn'}">${escapeHtml(health?.status || 'unknown')}</span></div>
        <div class="diag-detail mono">${escapeHtml(API_BASE)}</div>
      </div>
    `;
    return;
  }

  const dbOk = Boolean(diag.db?.ok);
  const dialect = String(diag.db?.dialect || 'unknown').toUpperCase();
  const journal = diag.db?.journal_mode ? ` (${String(diag.db.journal_mode).toUpperCase()})` : '';

  const aiModelsCount = Number(diag.ai?.models_count || 0);
  const reidLoaded = Boolean(diag.ai?.reid_loaded);
  const webrtcEnabled = Boolean(diag.webrtc?.enabled);
  const mtxReachable = Boolean(diag.webrtc?.mediamtx_reachable);

  const camEnabled = Number(diag.cameras?.enabled || 0);
  const camTotal = Number(diag.cameras?.total || 0);
  const camStreaming = Number(diag.cameras?.streaming || 0);
  const camReconn = Number(diag.cameras?.reconnecting || 0);

  const rfidEnabled = Boolean(diag.rfid_usb?.enabled);
  const rfidSerial = Boolean(diag.rfid_usb?.pyserial_available);
  const lotReaderVals = Object.values(diag.rfid_usb?.lot_readers || {});
  const allReaders = [
    ...(diag.rfid_usb?.default_reader ? [diag.rfid_usb.default_reader] : []),
    ...lotReaderVals
  ];
  const rfidLive = allReaders.filter((r) => Boolean(r?.connected)).length;
  const rfidTotal = allReaders.length;

  const tzMin = Number(diag.timezone_offset_minutes || 0);
  const tzSign = tzMin >= 0 ? '+' : '-';
  const tzAbsH = Math.floor(Math.abs(tzMin) / 60);
  const tzAbsM = Math.abs(tzMin) % 60;
  const tzLabel = tzAbsM ? `UTC${tzSign}${tzAbsH}:${String(tzAbsM).padStart(2, '0')}` : `UTC${tzSign}${tzAbsH}`;

  const cards = [
    {
      title: 'Database',
      chipCls: dbOk ? 'chip-in' : 'chip-danger',
      chipText: dbOk ? 'Connected' : 'Error',
      detail: `${dialect} engine${journal}`
    },
    {
      title: 'AI ANPR & Re-ID',
      chipCls: aiModelsCount > 0 ? 'chip-in' : 'chip-warn',
      chipText: aiModelsCount > 0 ? `${aiModelsCount} model(s)` : 'No models',
      detail: `${diag.ai?.recognizer_name || 'ANPR'} · Re-ID: ${reidLoaded ? 'OSNet loaded' : 'Color fallback'}`
    },
    {
      title: 'MediaMTX WebRTC',
      chipCls: mtxReachable ? 'chip-in' : 'chip-neutral',
      chipText: mtxReachable ? 'Reachable' : (webrtcEnabled ? 'Offline' : 'Disabled'),
      detail: webrtcEnabled ? 'RTSP restream configured' : 'WebRTC disabled in config'
    },
    {
      title: 'Cameras',
      chipCls: camEnabled > 0 ? 'chip-in' : 'chip-neutral',
      chipText: `${camEnabled}/${camTotal} enabled`,
      detail: `Streaming: ${camStreaming} · Reconnecting: ${camReconn}`
    },
    {
      title: 'USB RFID Readers',
      chipCls: rfidLive > 0 ? 'chip-in' : 'chip-neutral',
      chipText: rfidTotal > 0 ? `${rfidLive}/${rfidTotal} connected` : (rfidEnabled ? 'Idle' : 'Disabled'),
      detail: rfidSerial ? `pyserial ready · ${diag.rfid_usb?.default_port || 'no default port'}` : 'pyserial unavailable'
    },
    {
      title: 'System Clock',
      chipCls: 'chip-in',
      chipText: tzLabel,
      detail: `Day boundary offset: ${tzMin} min`
    }
  ];

  els.healthDiagGrid.innerHTML = cards.map((c) => `
    <div class="diag-card">
      <div class="diag-head">
        <span class="diag-title">${escapeHtml(c.title)}</span>
        <span class="chip ${c.chipCls}">${escapeHtml(c.chipText)}</span>
      </div>
      <div class="diag-detail">${escapeHtml(c.detail)}</div>
    </div>
  `).join('');
}

export async function runHealthCheck(showNotice = true) {
  const started = new Date().toISOString();
  const [data, diag] = await Promise.all([
    api('/health'),
    api('/api/v1/dashboard/diagnostics').catch(() => null)
  ]);
  appState.health = data;
  renderDiagnosticsCards(data, diag);
  els.healthResult.textContent = JSON.stringify(
    { checked_at: started, api_base: API_BASE, result: data, diagnostics: diag },
    null,
    2
  );
  if (showNotice) notify('Backend health OK', 'success');
  return data;
}

export function renderNotificationsHistory() {
  if (!els.notifHistoryList) return;
  const search = (els.notifHistorySearch?.value || '').trim().toLowerCase();
  const level = els.notifHistoryLevel?.value || '';

  const all = getNotifications();
  const filtered = all.filter((n) => {
    if (level && n.type !== level) return false;
    if (search && !String(n.message || '').toLowerCase().includes(search)) return false;
    return true;
  });

  if (filtered.length === 0) {
    els.notifHistoryList.innerHTML = '<p class="empty" style="padding:18px;">No matching notifications recorded.</p>';
    return;
  }

  els.notifHistoryList.innerHTML = filtered.map((n) => {
    const lvl = n.type || 'info';
    const badgeCls = lvl === 'success' ? 'chip-in' : lvl === 'error' ? 'chip-danger' : lvl === 'warn' ? 'chip-warn' : 'chip-neutral';
    return `
      <div class="notif-history-item ${n.read ? '' : 'is-unread'}">
        <div style="display:flex; align-items:flex-start; gap:10px; min-width:0;">
          <span class="notif-dot is-${escapeHtml(lvl)}" style="margin-top:6px;"></span>
          <div style="min-width:0;">
            <div style="font-weight:${n.read ? '500' : '700'}; word-break:break-word;">${escapeHtml(n.message)}</div>
            <div class="muted mono" style="font-size:0.75rem; margin-top:2px;">${escapeHtml(fmtDate(n.timestamp))}</div>
          </div>
        </div>
        <span class="chip ${badgeCls}" style="text-transform:uppercase;">${escapeHtml(lvl)}</span>
      </div>
    `;
  }).join('');
}

function renderCoreIotStatus(st, fillForm = false) {
  if (!st) return;
  if (els.coreiotStatusBadge) {
    if (!st.enabled) {
      els.coreiotStatusBadge.textContent = 'Disabled';
      els.coreiotStatusBadge.className = 'chip chip-neutral';
    } else if (st.connected) {
      els.coreiotStatusBadge.textContent = 'Connected';
      els.coreiotStatusBadge.className = 'chip chip-in';
    } else if (st.connecting) {
      els.coreiotStatusBadge.textContent = 'Connecting...';
      els.coreiotStatusBadge.className = 'chip chip-warn';
    } else {
      els.coreiotStatusBadge.textContent = 'Disconnected';
      els.coreiotStatusBadge.className = 'chip chip-danger';
    }
  }
  if (els.coreiotTokenHint) {
    els.coreiotTokenHint.textContent = st.has_token ? `(saved: ${st.token_masked})` : '(not set)';
  }
  if (fillForm) {
    if (els.coreiotEnabled) els.coreiotEnabled.checked = Boolean(st.enabled);
    if (els.coreiotHost) els.coreiotHost.value = st.host || 'app.coreiot.io';
    if (els.coreiotPort) els.coreiotPort.value = String(st.port || 1883);
    if (els.coreiotUseTls) els.coreiotUseTls.checked = Boolean(st.use_tls);
    if (els.coreiotInterval) els.coreiotInterval.value = String(st.telemetry_interval_seconds || 3);
    if (els.coreiotToken) els.coreiotToken.value = '';
  }
  if (els.coreiotStatusDetail) {
    els.coreiotStatusDetail.textContent =
      `Broker: ${st.host}:${st.port}${st.use_tls ? ' (TLS)' : ''} | Enabled: ${st.enabled}\n` +
      `Sub-devices: ${(st.sub_devices || []).join(', ')}\n` +
      `TX Telemetry: ${st.tx_count} (last: ${st.last_tx_at || '-'})\n` +
      `RX RPC: ${st.rx_rpc_count} (last: ${st.last_rpc_summary || '-'})\n` +
      `SOC Alert: ${st.soc_alert_active ? `ACTIVE (${st.soc_alert_message || ''})` : 'Normal'}` +
      (st.last_error ? `\nError: ${st.last_error}` : '');
  }
}

export async function refreshCoreIotStatus(fillForm = false) {
  try {
    const st = await api('/api/v1/coreiot/status');
    renderCoreIotStatus(st, fillForm);
    return st;
  } catch {
    return null;
  }
}

export function initSystem() {
  els.healthCheckBtn.addEventListener('click', () => {
    runHealthCheck(true).catch((err) => notify(`Health check failed: ${err.message}`, 'error'));
  });
  els.coreiotForm?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      const payload = {
        enabled: Boolean(els.coreiotEnabled?.checked),
        host: (els.coreiotHost?.value || 'app.coreiot.io').trim(),
        port: Number(els.coreiotPort?.value || 1883),
        token: els.coreiotToken?.value?.trim() ? els.coreiotToken.value.trim() : null,
        use_tls: Boolean(els.coreiotUseTls?.checked),
        telemetry_interval_seconds: Number(els.coreiotInterval?.value || 3)
      };
      const st = await withButtonBusy(els.coreiotSaveBtn, 'Saving…', () =>
        api('/api/v1/coreiot/config', { method: 'PUT', body: JSON.stringify(payload) })
      );
      renderCoreIotStatus(st, true);
      notify('CoreIOT configuration updated', 'success');
      setTimeout(() => refreshCoreIotStatus(false), 1500);
    } catch (err) {
      notify(`CoreIOT save failed: ${err.message}`, 'error');
    }
  });
  els.coreiotReconnectBtn?.addEventListener('click', async () => {
    try {
      const st = await withButtonBusy(els.coreiotReconnectBtn, 'Connecting…', () =>
        api('/api/v1/coreiot/reconnect', { method: 'POST' })
      );
      renderCoreIotStatus(st, false);
      setTimeout(() => refreshCoreIotStatus(false), 1500);
    } catch (err) {
      notify(`Reconnect failed: ${err.message}`, 'error');
    }
  });
  els.coreiotPushNowBtn?.addEventListener('click', async () => {
    try {
      const res = await withButtonBusy(els.coreiotPushNowBtn, 'Pushing…', () =>
        api('/api/v1/coreiot/push-now', { method: 'POST' })
      );
      renderCoreIotStatus(res?.status, false);
      notify(res?.ok ? 'Pushed telemetry to CoreIOT' : 'CoreIOT is not connected yet', res?.ok ? 'success' : 'warn');
    } catch (err) {
      notify(`Push failed: ${err.message}`, 'error');
    }
  });
  els.notifHistorySearch?.addEventListener('input', renderNotificationsHistory);
  els.notifHistoryLevel?.addEventListener('change', renderNotificationsHistory);
  els.notifHistMarkAllBtn?.addEventListener('click', () => {
    markAllNotificationsRead();
    renderNotificationsHistory();
  });
  els.notifHistClearBtn?.addEventListener('click', () => {
    clearNotificationHistory();
    renderNotificationsHistory();
  });
}
