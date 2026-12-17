// Sessions (Master-Detail + 4 adjacent tabs) and Analytics -> Plate Reads.
import { api, tzOffsetMinutes } from '../api.js';
import { els } from '../dom.js';
import {
  notify,
  fmtDate,
  fmtDuration,
  fmtMoney,
  escapeHtml,
  absoluteApiUrl,
  absoluteApiUrlNoCache,
  translateVehicleType,
  translateVehicleColor,
  translateDecisionReason,
  translateApiMessage,
  cleanPlateValue,
  renderColorBadge,
  withButtonBusy
} from '../ui.js';

let allSessions = [];
let allPlates = [];
let selectedSessionId = null;
let activeInspectorTab = 'overview';
let lastInspectorSignature = '';
let searchDebounceTimer = null;
let plateSearchTimer = null;
const hooks = { onSocAction: null };

function snapshotBasePath(url) {
  return url ? String(url).split('?')[0] : '';
}

function fmtEntryCompact(ts) {
  if (!ts) return '-';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '-';
  const dd = String(d.getDate()).padStart(2, '0');
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${dd}/${mm} ${hh}:${mi}`;
}

function buildSessionSignature(row) {
  if (!row) return '';
  return JSON.stringify([
    row.id,
    row.plate,
    row.ai_exit_plate,
    row.rfid_card,
    row.status,
    row.gate_decision,
    row.decision_reason,
    row.soc_note,
    row.soc_resolved_by,
    row.soc_resolved_at,
    row.entry_time,
    row.exit_time,
    row.fee,
    row.entry_vehicle_type,
    row.exit_vehicle_type,
    row.entry_vehicle_color,
    row.exit_vehicle_color,
    row.ai_plate_match,
    row.ai_color_match,
    row.entry_camera_name,
    row.exit_camera_name,
    snapshotBasePath(row.entry_snapshot_url),
    snapshotBasePath(row.exit_snapshot_url)
  ]);
}

function getStatusBadge(row) {
  const d = row.gate_decision;
  if (d === 'soc_pending') return '<span class="chip chip-warn">Pending Review</span>';
  if (d === 'soc_rejected') return '<span class="chip chip-danger">Held</span>';
  if (d === 'soc_approved') return '<span class="chip chip-in">Approved</span>';
  if (d === 'auto_open') return '<span class="chip chip-in">Auto Open</span>';
  if (d === 'checking') return '<span class="chip chip-blue">Checking</span>';
  if (row.status === 'in') return '<span class="chip chip-blue">Parked</span>';
  return '<span class="chip chip-out">Completed</span>';
}

function setActiveInspectorTab(tabName) {
  if (!['overview', 'photos', 'ai', 'gate'].includes(tabName)) return;
  activeInspectorTab = tabName;
  for (const btn of els.sessionTabBtns) {
    const active = btn.dataset.sessionTab === tabName;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  }
  for (const panel of els.sessionTabPanels) {
    panel.classList.toggle('is-active', panel.dataset.sessionTabpanel === tabName);
  }
}

export function populateLotFilter(lots) {
  if (!els.sessionsLotFilter) return;
  const prev = els.sessionsLotFilter.value;
  els.sessionsLotFilter.innerHTML = '<option value="">All Lots</option>';
  for (const lot of lots || []) {
    const opt = document.createElement('option');
    opt.value = String(lot.id);
    opt.textContent = lot.name;
    els.sessionsLotFilter.appendChild(opt);
  }
  if (prev && Array.from(els.sessionsLotFilter.options).some((o) => o.value === prev)) {
    els.sessionsLotFilter.value = prev;
  }
}

function renderInspectorOverview(row) {
  const lotLabel = row.lot_name || (row.lot_id ? `Lot #${row.lot_id}` : '-');
  const authLabel = row.auth_method === 'anpr' ? 'ANPR Gate' : 'RFID Card';
  const entryType = translateVehicleType(row.entry_vehicle_type || row.exit_vehicle_type);
  const entryColor = row.entry_vehicle_color
    ? renderColorBadge(row.entry_vehicle_color)
    : '<span class="muted">-</span>';

  els.sessionTabOverview.innerHTML = `
    <div class="meta-grid">
      <div class="meta-card">
        <span class="lbl">Parking Lot</span>
        <span class="val">${escapeHtml(lotLabel)}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Auth / Card</span>
        <span class="val mono">${escapeHtml(row.rfid_card || '-')} <small class="muted">(${authLabel})</small></span>
      </div>
      <div class="meta-card">
        <span class="lbl">Vehicle Type</span>
        <span class="val">${escapeHtml(entryType)}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Body Color</span>
        <span class="val">${entryColor}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Assigned Slot</span>
        <span class="val mono">${escapeHtml(row.assigned_slot || '-')}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Entry Camera</span>
        <span class="val">${escapeHtml(row.entry_camera_name || '-')}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Exit Camera</span>
        <span class="val">${escapeHtml(row.exit_camera_name || '-')}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Entry Time</span>
        <span class="val mono">${fmtDate(row.entry_time)}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Exit Time</span>
        <span class="val mono">${row.exit_time ? fmtDate(row.exit_time) : 'Active'}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Duration</span>
        <span class="val mono">${fmtDuration(row.duration_minutes)}</span>
      </div>
      <div class="meta-card">
        <span class="lbl">Fee</span>
        <span class="val mono">${fmtMoney(row.fee, row.currency)}</span>
      </div>
    </div>
  `;
}

function renderInspectorPhotos(row) {
  const entrySrc = row.entry_snapshot_url ? absoluteApiUrlNoCache(row.entry_snapshot_url) : '';
  const exitSrc = row.exit_snapshot_url ? absoluteApiUrlNoCache(row.exit_snapshot_url) : '';
  const entryFull = row.entry_snapshot_url ? absoluteApiUrl(row.entry_snapshot_url) : '';
  const exitFull = row.exit_snapshot_url ? absoluteApiUrl(row.exit_snapshot_url) : '';

  const entryCard = entrySrc
    ? `<img class="soc-photo-frame" src="${entrySrc}" alt="Entry snapshot" />
       <a class="muted" style="font-size:0.8rem;" href="${entryFull}" target="_blank" rel="noopener">Open full image</a>`
    : '<div class="soc-photo-frame" style="display:grid;place-items:center;color:#94a3b8;font-size:0.84rem;">No entry photo</div>';

  const exitCard = exitSrc
    ? `<img class="soc-photo-frame" src="${exitSrc}" alt="Exit snapshot" />
       <a class="muted" style="font-size:0.8rem;" href="${exitFull}" target="_blank" rel="noopener">Open full image</a>`
    : '<div class="soc-photo-frame" style="display:grid;place-items:center;color:#94a3b8;font-size:0.84rem;">No exit photo</div>';

  els.sessionTabPhotos.innerHTML = `
    <div class="soc-compare-grid" style="margin-bottom:0;">
      <div class="soc-photo-card">
        <span class="soc-photo-label">Entry Snapshot</span>
        ${entryCard}
      </div>
      <div class="soc-photo-card">
        <span class="soc-photo-label">Exit Snapshot</span>
        ${exitCard}
      </div>
    </div>
  `;
}

function renderInspectorAi(row) {
  const plateMatchCls = row.ai_plate_match === true
    ? 'is-ok'
    : row.ai_plate_match === false
      ? 'is-mismatch'
      : '';
  const plateStatusText = row.ai_plate_match === true
    ? 'Match'
    : row.ai_plate_match === false
      ? 'Mismatch'
      : 'Not checked';

  const inType = translateVehicleType(row.entry_vehicle_type);
  const outType = translateVehicleType(row.exit_vehicle_type);
  const typeMismatch = row.entry_vehicle_type && row.exit_vehicle_type && row.entry_vehicle_type !== row.exit_vehicle_type;
  const typeCls = row.entry_vehicle_type && row.exit_vehicle_type ? (typeMismatch ? 'is-mismatch' : 'is-ok') : '';

  const inColor = translateVehicleColor(row.entry_vehicle_color);
  const outColor = translateVehicleColor(row.exit_vehicle_color);
  const colorCls = row.ai_color_match === true
    ? 'is-ok'
    : row.ai_color_match === false
      ? 'is-mismatch'
      : '';

  const bannerCls = row.gate_decision === 'auto_open' || row.gate_decision === 'soc_approved'
    ? 'is-open'
    : row.gate_decision === 'soc_rejected'
      ? 'is-reject'
      : row.gate_decision === 'soc_pending'
        ? 'is-pending'
        : '';

  els.sessionTabAi.innerHTML = `
    <div class="soc-diff-strip">
      <div class="soc-diff-card ${plateClsSafe(plateMatchCls)}">
        <span class="lbl">Plate (${plateStatusText})</span>
        <span class="val mono">${escapeHtml(cleanPlateValue(row.plate) || '-')} &rarr; ${escapeHtml(cleanPlateValue(row.ai_exit_plate) || '-')}</span>
      </div>
      <div class="soc-diff-card ${plateClsSafe(typeCls)}">
        <span class="lbl">Vehicle Type</span>
        <span class="val">${escapeHtml(inType)} &rarr; ${escapeHtml(outType)}</span>
      </div>
      <div class="soc-diff-card ${plateClsSafe(colorCls)}">
        <span class="lbl">Body Color</span>
        <span class="val">${escapeHtml(inColor)} &rarr; ${escapeHtml(outColor)}</span>
      </div>
    </div>
    <div class="gate-decision-banner ${bannerCls}" style="margin-top:0;">
      ${escapeHtml(translateDecisionReason(row.decision_reason, row.gate_decision))}
    </div>
  `;
}

function plateClsSafe(cls) {
  return cls || '';
}

function renderInspectorGate(row) {
  const cleanPlate = cleanPlateValue(row.plate) || '-';
  const cleanExitPlate = cleanPlateValue(row.ai_exit_plate) || '-';
  const events = [];
  if (row.entry_time) {
    events.push(`${fmtDate(row.entry_time)} · ENTRY · Plate: ${cleanPlate} · Card: ${row.rfid_card || '-'}`);
  }
  if (row.exit_time) {
    events.push(`${fmtDate(row.exit_time)} · EXIT · AI Plate: ${cleanExitPlate} · Fee: ${fmtMoney(row.fee, row.currency)}`);
  }
  if (row.gate_decision) {
    const cleanReason = translateDecisionReason(row.decision_reason, row.gate_decision);
    events.push(`DECISION · ${row.gate_decision.toUpperCase()}${cleanReason ? ` · ${cleanReason}` : ''}`);
  }
  if (row.soc_resolved_by || row.soc_resolved_at) {
    const by = row.soc_resolved_by || 'operator';
    const at = row.soc_resolved_at ? fmtDate(row.soc_resolved_at) : '-';
    events.push(`RESOLVED · ${by} at ${at}`);
  }
  if (row.soc_note) {
    events.push(`OPERATOR NOTE · ${row.soc_note}`);
  }

  const listHtml = events.length
    ? `<ul class="timeline-list">${events.map((line) => `<li>${escapeHtml(line)}</li>`).join('')}</ul>`
    : '<p class="empty">No gate log entries yet.</p>';

  const pendingActions = row.gate_decision === 'soc_pending'
    ? `
      <div class="soc-action-bar" style="margin-top:14px;">
        <input id="sessionInlineSocNote" type="text" placeholder="Operator note (optional)..." />
        <div class="soc-action-btns">
          <button type="button" class="btn-approve compact-btn" id="sessionInlineApproveBtn">Approve &amp; Open Gate</button>
          <button type="button" class="btn-hold compact-btn" id="sessionInlineHoldBtn">Hold Vehicle</button>
        </div>
      </div>
    `
    : '';

  els.sessionTabGate.innerHTML = `${listHtml}${pendingActions}`;

  const approveBtn = document.getElementById('sessionInlineApproveBtn');
  const holdBtn = document.getElementById('sessionInlineHoldBtn');
  const runAction = async (action, btn) => {
    const noteVal = document.getElementById('sessionInlineSocNote')?.value?.trim() || null;
    try {
      const res = await withButtonBusy(btn, 'Saving…', () =>
        api(`/api/v1/sessions/${row.id}/soc-action`, {
          method: 'POST',
          body: JSON.stringify({ action, note: noteVal })
        })
      );
      notify(
        translateApiMessage(res?.message, action === 'approve_open' ? 'Gate opened' : 'Vehicle held'),
        action === 'approve_open' ? 'success' : 'warn'
      );
      await refreshSessions();
      hooks.onSocAction?.();
    } catch (err) {
      notify(`Action failed: ${err.message}`, 'error');
    }
  };
  approveBtn?.addEventListener('click', () => runAction('approve_open', approveBtn));
  holdBtn?.addEventListener('click', () => runAction('reject_hold', holdBtn));
}

function renderSessionInspector(row) {
  if (!row) {
    lastInspectorSignature = '';
    if (els.sessionInspectorPlate) els.sessionInspectorPlate.textContent = 'Select a session';
    if (els.sessionInspectorId) els.sessionInspectorId.textContent = '';
    if (els.sessionInspectorStatus) els.sessionInspectorStatus.innerHTML = '';
    if (els.sessionInspectorEmpty) els.sessionInspectorEmpty.style.display = '';
    if (els.sessionInspectorContent) els.sessionInspectorContent.style.display = 'none';
    return;
  }

  const sig = buildSessionSignature(row);
  if (sig === lastInspectorSignature) return;
  lastInspectorSignature = sig;

  if (els.sessionInspectorPlate) els.sessionInspectorPlate.textContent = cleanPlateValue(row.plate) || 'Unrecognized';
  if (els.sessionInspectorId) els.sessionInspectorId.textContent = `#${row.id}`;
  if (els.sessionInspectorStatus) els.sessionInspectorStatus.innerHTML = getStatusBadge(row);
  if (els.sessionInspectorEmpty) els.sessionInspectorEmpty.style.display = 'none';
  if (els.sessionInspectorContent) els.sessionInspectorContent.style.display = '';

  renderInspectorOverview(row);
  renderInspectorPhotos(row);
  renderInspectorAi(row);
  renderInspectorGate(row);
}

function selectSessionById(sessionId) {
  selectedSessionId = sessionId;
  for (const tr of els.historySessionBody.querySelectorAll('tr[data-session-id]')) {
    tr.classList.toggle('is-selected', Number(tr.dataset.sessionId) === sessionId);
  }
  const target = allSessions.find((s) => s.id === sessionId) || null;
  renderSessionInspector(target);
}

export function renderSessionsTable() {
  const rows = allSessions;
  if (els.sessionsCountBadge) els.sessionsCountBadge.textContent = String(rows.length);

  els.historySessionBody.innerHTML = '';
  if (!rows.length) {
    els.historySessionBody.innerHTML = '<tr><td colspan="5" class="empty">No parking sessions found.</td></tr>';
    selectedSessionId = null;
    renderSessionInspector(null);
    return;
  }

  if (!selectedSessionId || !rows.some((r) => r.id === selectedSessionId)) {
    selectedSessionId = rows[0].id;
  }

  for (const row of rows) {
    const tr = document.createElement('tr');
    tr.className = `row-selectable${row.id === selectedSessionId ? ' is-selected' : ''}`;
    tr.dataset.sessionId = String(row.id);

    const vType = translateVehicleType(row.entry_vehicle_type || row.exit_vehicle_type);
    const colorRaw = row.entry_vehicle_color || row.exit_vehicle_color;
    const vehicleCell = colorRaw
      ? `${escapeHtml(vType)} · ${renderColorBadge(colorRaw)}`
      : escapeHtml(vType);

    const cleanPlate = cleanPlateValue(row.plate) || '-';
    const subMetaText = `#${row.id} · ${row.rfid_card || '-'}`;
    tr.innerHTML = `
      <td>
        <div class="mono" style="font-weight:700;">${escapeHtml(cleanPlate)}</div>
        <div class="muted mono session-sub-meta" style="font-size:0.76rem;" title="${escapeHtml(subMetaText)}">${escapeHtml(subMetaText)}</div>
      </td>
      <td>${vehicleCell}</td>
      <td class="mono cell-nowrap" title="${escapeHtml(fmtDate(row.entry_time))}">${fmtEntryCompact(row.entry_time)}</td>
      <td class="fee-val mono cell-nowrap">${fmtMoney(row.fee, row.currency)}</td>
      <td class="cell-nowrap">${getStatusBadge(row)}</td>
    `;
    tr.addEventListener('click', () => selectSessionById(row.id));
    els.historySessionBody.appendChild(tr);
  }

  const active = rows.find((r) => r.id === selectedSessionId) || null;
  renderSessionInspector(active);
}

export function renderPlatesTable() {
  const rows = allPlates;

  els.historyPlateBody.innerHTML = '';
  if (!rows.length) {
    els.historyPlateBody.innerHTML = '<tr><td colspan="7" class="empty">No plate reads found.</td></tr>';
    return;
  }
  for (const row of rows) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="mono">${fmtDate(row.seen_at)}</td>
      <td>${escapeHtml(row.camera_name)}</td>
      <td class="mono" style="font-weight:700;">${escapeHtml(cleanPlateValue(row.plate) || '-')}</td>
      <td>${escapeHtml(translateVehicleType(row.vehicle_type))}</td>
      <td>${renderColorBadge(row.vehicle_color)}</td>
      <td class="mono">${row.confidence == null ? '-' : Number(row.confidence).toFixed(3)}</td>
      <td>${row.linked ? '<span class="chip chip-in">Yes</span>' : '<span class="chip chip-neutral">No</span>'}</td>
    `;
    els.historyPlateBody.appendChild(tr);
  }
}

export async function refreshSessions() {
  const params = new URLSearchParams({
    active_only: String(Boolean(els.historyActiveOnly?.checked)),
    limit: String(Number(els.historyLimit?.value || 50)),
    tz_offset: String(tzOffsetMinutes())
  });
  const q = (els.sessionsSearch?.value || '').trim();
  const lotId = (els.sessionsLotFilter?.value || '').trim();
  const vtype = (els.sessionsVehicleTypeFilter?.value || '').trim();
  const color = (els.sessionsColorFilter?.value || '').trim();
  const gate = (els.sessionsGateFilter?.value || '').trim();
  const fromDate = (els.sessionsDateFrom?.value || '').trim();
  const toDate = (els.sessionsDateTo?.value || '').trim();
  if (q) params.set('q', q);
  if (lotId) params.set('lot_id', lotId);
  if (vtype) params.set('vehicle_type', vtype);
  if (color) params.set('vehicle_color', color);
  if (gate) params.set('gate_decision', gate);
  if (fromDate) params.set('from_date', fromDate);
  if (toDate) params.set('to_date', toDate);

  allSessions = await api(`/api/v1/sessions?${params.toString()}`);
  renderSessionsTable();
}

export async function refreshPlates() {
  const limit = Number(els.platesLimit?.value || 50);
  const q = (els.platesSearch?.value || '').trim();
  const linked = (els.platesLinkedFilter?.value || '').trim();
  const params = new URLSearchParams({ limit: String(limit) });
  if (q) params.set('q', q);
  if (linked !== '') params.set('linked', linked);
  allPlates = await api(`/api/v1/plates?${params.toString()}`);
  renderPlatesTable();
}

export function initHistory(opts = {}) {
  hooks.onSocAction = opts.onSocAction || null;

  for (const btn of els.sessionTabBtns) {
    btn.addEventListener('click', () => setActiveInspectorTab(btn.dataset.sessionTab));
  }

  const triggerSessionRefresh = () => {
    refreshSessions().catch((err) => notify(`Sessions error: ${err.message}`, 'error'));
  };

  els.historyRefreshBtn?.addEventListener('click', () => {
    refreshSessions()
      .then(() => notify('Sessions refreshed', 'success'))
      .catch((err) => notify(`Sessions error: ${err.message}`, 'error'));
  });
  els.historyActiveOnly?.addEventListener('change', triggerSessionRefresh);
  els.historyLimit?.addEventListener('change', triggerSessionRefresh);
  els.sessionsLotFilter?.addEventListener('change', triggerSessionRefresh);
  els.sessionsVehicleTypeFilter?.addEventListener('change', triggerSessionRefresh);
  els.sessionsColorFilter?.addEventListener('change', triggerSessionRefresh);
  els.sessionsGateFilter?.addEventListener('change', triggerSessionRefresh);
  els.sessionsDateFrom?.addEventListener('change', triggerSessionRefresh);
  els.sessionsDateTo?.addEventListener('change', triggerSessionRefresh);
  els.sessionsSearch?.addEventListener('input', () => {
    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = setTimeout(triggerSessionRefresh, 260);
  });

  const triggerPlatesRefresh = () => {
    refreshPlates().catch((err) => notify(`Plate reads error: ${err.message}`, 'error'));
  };
  els.platesSearch?.addEventListener('input', () => {
    clearTimeout(plateSearchTimer);
    plateSearchTimer = setTimeout(triggerPlatesRefresh, 240);
  });
  els.platesLinkedFilter?.addEventListener('change', triggerPlatesRefresh);
  els.platesLimit?.addEventListener('change', triggerPlatesRefresh);
  els.platesRefreshBtn?.addEventListener('click', () => {
    refreshPlates()
      .then(() => notify('Plate reads refreshed', 'success'))
      .catch((err) => notify(`Plate reads error: ${err.message}`, 'error'));
  });

  window.addEventListener('scp:open-session', (ev) => {
    const sid = Number(ev.detail?.sessionId || 0);
    if (!sid) return;
    selectedSessionId = sid;
    lastInspectorSignature = '';
    if (allSessions.some((s) => s.id === sid)) {
      selectSessionById(sid);
    }
  });
}
