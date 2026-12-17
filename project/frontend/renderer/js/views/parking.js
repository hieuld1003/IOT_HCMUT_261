// Lots & Gates: Lot CRUD modal, lot switcher, Quick Test Hub, live lanes, capture status, activity & snapshots.
import { api } from '../api.js';
import { appState, loadNav, saveNav } from '../state.js';
import { els } from '../dom.js';
import { createStreamSession } from '../stream.js';
import { createJpegCanvasPlayer } from '../jpeg-stream.js';
import {
  notify,
  fmtDate,
  fmtTimeShort,
  fmtMoney,
  absoluteApiUrl,
  absoluteApiUrlNoCache,
  cameraNameById,
  occClass,
  occRate,
  escapeHtml,
  setStreamStatusChip,
  withButtonBusy,
  translateVehicleType,
  translateVehicleColor,
  translateDecisionReason,
  translateApiMessage,
  cleanPlateValue,
  EMPTY_SNAPSHOT_SRC
} from '../ui.js';
import { confirmDialog } from '../confirm-dialog.js';

const lotDetailState = {
  selectedLotId: null,
  currentLot: null,
  lastSessions: [],
  entrySession: null,
  exitSession: null,
  streamEntryCamId: null,
  streamExitCamId: null,
  testCardActive: false
};

const TEST_RFID_CARD_ID = 'WEBTEST0001';
let rfidTestModeEnabled = false;
let defaultLotCapacity = 50;
let defaultLotFee = 3000;
let defaultCurrency = 'VND';

// Self-healing capture pulse state (does not depend on throttled setTimeout).
const capturePulseState = { entry: null, exit: null };
const lastCapturePulseKeys = { entry: null, exit: null };
const lastRejectedPulseKeys = { entry: null, exit: null };
const lastCaptureImgKeys = { entry: '', exitRef: '', exit: '' };
let captureBaselineLotId = null;
let lastLotsRenderSig = '';
let lastDetailLogSig = '';

function snapshotBasePath(url) {
  return url ? String(url).split('?')[0] : '';
}

function setCaptureImgIfChanged(slot, imgEl, key, url) {
  if (!imgEl) return;
  const nextKey = url ? key : '__EMPTY__';
  if (lastCaptureImgKeys[slot] === nextKey) return;
  lastCaptureImgKeys[slot] = nextKey;
  imgEl.src = url ? absoluteApiUrlNoCache(url) : EMPTY_SNAPSHOT_SRC;
}

const hooks = { onLotsLoaded: null, onGateEvent: null };
let detailRequestSeq = 0;

export function applyHealthConfig(res) {
  if (!res) return;
  appState.health = res;
  rfidTestModeEnabled = Boolean(res?.rfid_test_mode_enabled);
  appState.rfidTestModeEnabled = rfidTestModeEnabled;
  renderSimulateRfidButton();
  if (els.openSimulatorBtn) {
    els.openSimulatorBtn.style.display = rfidTestModeEnabled ? '' : 'none';
  }
  if (res?.parking_default_capacity != null) defaultLotCapacity = Number(res.parking_default_capacity);
  if (res?.parking_default_lot_fee != null) defaultLotFee = Number(res.parking_default_lot_fee);
  if (res?.parking_currency) defaultCurrency = res.parking_currency;
  if (!els.lotEditId?.value) {
    if (els.lotCapacity) els.lotCapacity.value = String(defaultLotCapacity);
    if (els.lotFee) els.lotFee.value = String(defaultLotFee);
  }
}

export function isRfidTestModeEnabled() {
  return rfidTestModeEnabled;
}

export function getCurrentLot() {
  return lotDetailState.currentLot;
}

export function isSnapshotsTabActive() {
  return Boolean(document.querySelector('[data-lot-tab="snapshots"].is-active'));
}

export function getSelectedLotId() {
  return lotDetailState.selectedLotId;
}

function activeSimCardId() {
  return (els.lotSimCardSelect?.value || TEST_RFID_CARD_ID).trim() || TEST_RFID_CARD_ID;
}

export function renderSimCardOptions() {
  if (!els.lotSimCardSelect) return;
  const prev = els.lotSimCardSelect.value || TEST_RFID_CARD_ID;
  els.lotSimCardSelect.innerHTML = '';

  const defaultOpt = document.createElement('option');
  defaultOpt.value = TEST_RFID_CARD_ID;
  defaultOpt.textContent = `${TEST_RFID_CARD_ID} (Default)`;
  els.lotSimCardSelect.appendChild(defaultOpt);

  for (const card of appState.rfidCards || []) {
    if (!card.card_id || card.card_id === TEST_RFID_CARD_ID) continue;
    const opt = document.createElement('option');
    opt.value = card.card_id;
    opt.textContent = `${card.card_id} · ${card.plate || '-'}`;
    els.lotSimCardSelect.appendChild(opt);
  }
  if (Array.from(els.lotSimCardSelect.options).some((o) => o.value === prev)) {
    els.lotSimCardSelect.value = prev;
  }
  syncTestCardActive();
}

function syncTestCardActive() {
  const cardId = activeSimCardId();
  lotDetailState.testCardActive = (lotDetailState.lastSessions || []).some(
    (s) => s.rfid_card === cardId && s.status === 'in'
  );
  renderSimulateRfidButton();
}

// ---- Lot Modal & Form ----
export function resetLotForm() {
  els.lotEditId.value = '';
  els.lotFormTitle.textContent = 'New Lot';
  els.lotSubmitBtn.textContent = 'Save Lot';
  els.lotForm.reset();
  els.lotAiEnabled.checked = false;
  if (els.lotAutoGateEnabled) els.lotAutoGateEnabled.checked = false;
  if (els.lotCapacity) els.lotCapacity.value = String(defaultLotCapacity);
  if (els.lotMotoCapacity) els.lotMotoCapacity.value = '30';
  if (els.lotFee) els.lotFee.value = String(defaultLotFee);
  if (els.lotRfidPort) els.lotRfidPort.value = '';
  if (els.lotSlotCamera) els.lotSlotCamera.value = '';
}

function fillLotFormForEdit(lot) {
  els.lotEditId.value = String(lot.id);
  els.lotFormTitle.textContent = `Edit Lot #${lot.id}`;
  els.lotSubmitBtn.textContent = 'Update Lot';
  els.lotName.value = lot.name;
  if (els.lotCapacity) els.lotCapacity.value = String(lot.capacity ?? 8);
  if (els.lotMotoCapacity) els.lotMotoCapacity.value = String(lot.moto_capacity ?? 30);
  if (els.lotFee) els.lotFee.value = String(lot.fee ?? 3000);
  if (els.lotEntryCamera) els.lotEntryCamera.value = lot.entry_camera_id ? String(lot.entry_camera_id) : '';
  if (els.lotExitCamera) els.lotExitCamera.value = lot.exit_camera_id ? String(lot.exit_camera_id) : '';
  if (els.lotSlotCamera) els.lotSlotCamera.value = lot.slot_camera_id ? String(lot.slot_camera_id) : '';
  els.lotAiEnabled.checked = Boolean(lot.ai_enabled);
  if (els.lotAutoGateEnabled) els.lotAutoGateEnabled.checked = Boolean(lot.auto_gate_enabled);
  if (els.lotRfidPort) els.lotRfidPort.value = lot.rfid_usb_port || '';
}

function openLotModal(lot = null) {
  if (lot) fillLotFormForEdit(lot);
  else resetLotForm();
  els.lotModal?.classList.remove('is-hidden');
  els.lotName?.focus();
}

function closeLotModal() {
  els.lotModal?.classList.add('is-hidden');
  resetLotForm();
}

export function renderLotCameraOptions() {
  const makeOptions = (selectEl, selectedValue = '') => {
    selectEl.innerHTML = '';
    const none = document.createElement('option');
    none.value = '';
    none.textContent = 'Unassigned';
    selectEl.appendChild(none);
    for (const cam of appState.cameras) {
      const opt = document.createElement('option');
      opt.value = String(cam.id);
      opt.textContent = `${cam.name} (#${cam.id})`;
      selectEl.appendChild(opt);
    }
    if (selectedValue) selectEl.value = selectedValue;
  };
  if (els.lotEntryCamera) makeOptions(els.lotEntryCamera, els.lotEntryCamera.value);
  if (els.lotExitCamera) makeOptions(els.lotExitCamera, els.lotExitCamera.value);
  if (els.lotSlotCamera) makeOptions(els.lotSlotCamera, els.lotSlotCamera.value);
}

function renderLotFilterOptions(lots) {
  const prevSnap = els.snapshotLotFilter?.value || '';
  const prevRfid = els.rfidLot?.value || '';
  els.snapshotLotFilter.innerHTML = '';
  els.rfidLot.innerHTML = '';

  const allOpt = document.createElement('option');
  allOpt.value = '';
  allOpt.textContent = 'All Lots';
  els.snapshotLotFilter.appendChild(allOpt);

  const defaultLotOpt = document.createElement('option');
  defaultLotOpt.value = '';
  defaultLotOpt.textContent = 'Default lot (first)';
  els.rfidLot.appendChild(defaultLotOpt);

  for (const lot of lots) {
    const opt = document.createElement('option');
    opt.value = String(lot.id);
    opt.textContent = `${lot.name} (#${lot.id})`;
    els.snapshotLotFilter.appendChild(opt);

    const lotOpt = document.createElement('option');
    lotOpt.value = String(lot.id);
    lotOpt.textContent = `${lot.name} (#${lot.id})`;
    els.rfidLot.appendChild(lotOpt);
  }
  if (prevSnap) els.snapshotLotFilter.value = prevSnap;
  if (prevRfid) els.rfidLot.value = prevRfid;
}

function renderLiveLotSelect(lots) {
  if (!els.liveLotSelect) return;
  els.liveLotSelect.innerHTML = '';
  if (!lots.length) {
    const emptyOpt = document.createElement('option');
    emptyOpt.value = '';
    emptyOpt.textContent = 'No parking lots configured';
    els.liveLotSelect.appendChild(emptyOpt);
    els.liveLotSelect.disabled = true;
    return;
  }
  els.liveLotSelect.disabled = false;
  for (const lot of lots) {
    const opt = document.createElement('option');
    opt.value = String(lot.id);
    const occ = Number(lot.occupied || 0);
    const cap = Number(lot.capacity || 0);
    opt.textContent = `${lot.name} (${occ}/${cap})`;
    els.liveLotSelect.appendChild(opt);
  }
  const activeId = lotDetailState.selectedLotId || lots[0]?.id;
  if (activeId && lots.some((l) => l.id === Number(activeId))) {
    els.liveLotSelect.value = String(activeId);
  }
}

async function deleteLotWithConfirm(lotId) {
  const lot = appState.parkingLots.find((l) => l.id === Number(lotId));
  const occupied = Number(lot?.occupied || 0);
  const agreed = await confirmDialog({
    title: occupied ? 'Lot Has Active Vehicles' : 'Delete Parking Lot',
    message: occupied
      ? `Lot #${lotId} currently has ${occupied} parked vehicle(s). Session history is preserved, but this lot will be removed. Continue?`
      : `Delete parking lot #${lotId}?`,
    confirmText: 'Delete',
    tone: 'danger'
  });
  if (!agreed) return;

  try {
    await api(`/api/v1/parking-lots/${lotId}`, { method: 'DELETE' });
    if (lotDetailState.selectedLotId === Number(lotId)) resetLotDetailPanel();
    notify('Parking lot deleted', 'success');
    await loadParkingLots();
    await refreshSnapshotList();
    return;
  } catch (err) {
    if (err.status !== 409) {
      notify(`Delete failed: ${err.message}`, 'error');
      return;
    }
    const stillAgreed = await confirmDialog({
      title: 'Lot Contains Session History',
      message: `${err.message}\n\nSession history and logs will be preserved (unlinked from this lot).`,
      confirmText: 'Force Delete',
      tone: 'danger'
    });
    if (!stillAgreed) return;
  }

  try {
    await api(`/api/v1/parking-lots/${lotId}?force=true`, { method: 'DELETE' });
    if (lotDetailState.selectedLotId === Number(lotId)) resetLotDetailPanel();
    notify('Parking lot deleted (history kept)', 'success');
    await loadParkingLots();
    await refreshSnapshotList();
  } catch (err2) {
    notify(`Delete failed: ${err2.message}`, 'error');
  }
}

export async function resetLotWithConfirm(lotId, mode = 'active') {
  const numericId = Number(lotId);
  const lot = appState.parkingLots.find((l) => l.id === numericId);
  if (!lot) {
    notify('Select or create a parking lot first.', 'warn');
    return;
  }
  const isWipe = mode === 'wipe_all';
  const agreed = await confirmDialog({
    title: isWipe ? `Wipe Demo Data — ${lot.name}` : `Reset Active Cards & Alerts — ${lot.name}`,
    message: isWipe
      ? `Delete all sessions, RFID events, and capture logs for "${lot.name}" (plus any deleted-lot leftover sessions)? Camera assignments and B1–B4 baselines are kept.`
      : `Close all stuck active RFID cards/sessions, clear Pending Review/CoreIOT alerts, reset moto counter, and reset A1–B4 slot states on "${lot.name}"?`,
    confirmText: isWipe ? 'Wipe Demo Data' : 'Reset Cards',
    tone: isWipe ? 'danger' : 'warn'
  });
  if (!agreed) return;

  try {
    const res = await api(`/api/v1/parking-lots/${numericId}/reset`, {
      method: 'POST',
      body: JSON.stringify({ mode })
    });
    lotDetailState.testCardActive = false;
    setCaptureStatusIdle();
    renderSimulateRfidButton();
    notify(res?.message || 'Parking lot state reset', 'success');
    await Promise.all([
      loadParkingLots(),
      refreshSnapshotList(),
      lotDetailState.selectedLotId === numericId ? openParkingLotDetail(numericId) : Promise.resolve()
    ]);
    hooks.onLotReset?.(numericId);
  } catch (err) {
    notify(`Reset failed: ${err.message}`, 'error');
  }
}

function highlightSelectedLotRow() {
  const selectedId = lotDetailState.selectedLotId;
  for (const tr of els.lotBody.querySelectorAll('tr[data-lot-row-id]')) {
    tr.classList.toggle('lot-row-selected', Number(tr.dataset.lotRowId) === selectedId);
  }
  if (els.liveLotSelect && selectedId) {
    const hasOpt = Array.from(els.liveLotSelect.options).some((o) => Number(o.value) === Number(selectedId));
    if (hasOpt) els.liveLotSelect.value = String(selectedId);
  }
}

function renderParkingLots(lots) {
  renderLiveLotSelect(lots);
  const sig = JSON.stringify((lots || []).map((l) => [
    l.id, l.name, l.capacity, l.moto_capacity, l.occupied, l.fee, l.currency,
    l.entry_camera_id, l.exit_camera_id, l.slot_camera_id, l.ai_enabled, l.auto_gate_enabled,
    l.rfid_usb_port, cameraNameById(l.entry_camera_id), cameraNameById(l.exit_camera_id), cameraNameById(l.slot_camera_id)
  ]));
  if (sig === lastLotsRenderSig) {
    highlightSelectedLotRow();
    return;
  }
  lastLotsRenderSig = sig;
  els.lotBody.innerHTML = '';
  if (!lots.length) {
    els.lotBody.innerHTML = '<tr><td colspan="11" class="empty">No parking lots configured.</td></tr>';
    return;
  }

  for (const lot of lots) {
    const occ = Number(lot.occupied || 0);
    const cap = Number(lot.capacity || 0);
    const rate = occRate(occ, cap);
    const tr = document.createElement('tr');
    tr.dataset.lotRowId = String(lot.id);
    if (lot.id === lotDetailState.selectedLotId) tr.classList.add('lot-row-selected');
    tr.innerHTML = `
      <td class="mono">#${lot.id}</td>
      <td style="font-weight:700;">${escapeHtml(lot.name)}</td>
      <td class="mono">${cap}</td>
      <td style="min-width:130px;">
        <div class="occ-track"><div class="occ-fill ${occClass(rate)}" style="width:${rate}%"></div></div>
        <span class="occ-meta mono">${occ}/${cap} · ${rate}%</span>
      </td>
      <td class="mono">${fmtMoney(lot.fee, lot.currency || defaultCurrency)}</td>
      <td>${escapeHtml(cameraNameById(lot.entry_camera_id))}</td>
      <td>${escapeHtml(cameraNameById(lot.exit_camera_id))}</td>
      <td>${escapeHtml(cameraNameById(lot.slot_camera_id))}</td>
      <td>
        ${lot.ai_enabled ? '<span class="chip chip-in">AI On</span>' : '<span class="chip chip-neutral">AI Off</span>'}
        ${lot.auto_gate_enabled ? ' <span class="chip chip-blue">Auto</span>' : ''}
      </td>
      <td class="mono">${lot.rfid_usb_port ? escapeHtml(lot.rfid_usb_port) : '<span class="muted">default</span>'}</td>
      <td>
        <div class="compact-actions">
          <button class="ghost compact-btn lot-manage-btn" type="button" data-lot-id="${lot.id}">Open</button>
          <button class="ghost compact-btn lot-reset-btn" type="button" data-lot-id="${lot.id}" title="Unstick active cards & clear alerts">Reset</button>
          <button class="ghost compact-btn lot-edit-btn" type="button" data-lot-id="${lot.id}">Edit</button>
          <button class="danger-soft compact-btn lot-delete-btn" type="button" data-lot-id="${lot.id}">Delete</button>
        </div>
      </td>
    `;
    els.lotBody.appendChild(tr);
  }

  for (const btn of els.lotBody.querySelectorAll('.lot-manage-btn')) {
    btn.addEventListener('click', () => {
      window.dispatchEvent(new CustomEvent('scp:open-lot', {
        detail: { lotId: Number(btn.dataset.lotId), switchToLive: true }
      }));
    });
  }
  for (const btn of els.lotBody.querySelectorAll('.lot-edit-btn')) {
    btn.addEventListener('click', () => {
      const lot = appState.parkingLots.find((x) => x.id === Number(btn.dataset.lotId));
      if (lot) openLotModal(lot);
    });
  }
  for (const btn of els.lotBody.querySelectorAll('.lot-reset-btn')) {
    btn.addEventListener('click', () => resetLotWithConfirm(btn.dataset.lotId, 'active'));
  }
  for (const btn of els.lotBody.querySelectorAll('.lot-delete-btn')) {
    btn.addEventListener('click', () => deleteLotWithConfirm(btn.dataset.lotId));
  }
}

export async function loadParkingLots() {
  const lots = await api('/api/v1/parking-lots');
  appState.parkingLots = lots;
  if (lotDetailState.selectedLotId && !lots.some((l) => l.id === Number(lotDetailState.selectedLotId))) {
    resetLotDetailPanel();
  }
  renderParkingLots(lots);
  renderLotFilterOptions(lots);
  hooks.onLotsLoaded?.(lots);
}

// ---- Live Streams ----
function setLotPlaceholder(kind, text) {
  if (kind === 'entry') {
    els.lotEntryPlaceholder.textContent = text;
    els.lotEntryPlaceholder.style.display = 'block';
  } else {
    els.lotExitPlaceholder.textContent = text;
    els.lotExitPlaceholder.style.display = 'block';
  }
}

function lotEls(kind) {
  return kind === 'entry'
    ? { video: els.lotEntryVideo, canvas: els.lotEntryCanvas, placeholder: els.lotEntryPlaceholder, status: els.lotEntryStreamStatus }
    : { video: els.lotExitVideo, canvas: els.lotExitCanvas, placeholder: els.lotExitPlaceholder, status: els.lotExitStreamStatus };
}

function openLotKind(kind, cameraId) {
  const { video, canvas, placeholder, status } = lotEls(kind);
  canvas.width = 1280;
  canvas.height = 720;

  if (!cameraId) {
    setLotPlaceholder(kind, kind === 'entry' ? 'No entry camera assigned' : 'No exit camera assigned');
    setStreamStatusChip(status, null);
    return null;
  }

  const session = createStreamSession({
    cameraId,
    video,
    canvas,
    showVideo: () => {
      video.classList.add('is-live');
      canvas.style.display = 'none';
      placeholder.style.display = 'none';
    },
    showCanvas: () => {
      video.classList.remove('is-live');
      canvas.style.display = '';
    },
    startJpeg: () => createJpegCanvasPlayer({
      cameraId,
      canvas,
      onFirstFrame: () => { placeholder.style.display = 'none'; }
    }),
    onMode: (mode) => setStreamStatusChip(status, mode)
  });
  session.start();
  return session;
}

function resetLotVideo(kind) {
  const { video, canvas, status } = lotEls(kind);
  if (video) {
    video.classList.remove('is-live');
    video.srcObject = null;
    video.removeAttribute('src');
  }
  if (canvas) {
    canvas.style.display = '';
    const ctx = canvas.getContext?.('2d');
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
  setStreamStatusChip(status, null);
}

export function closeLotDetailStreams() {
  if (lotDetailState.entrySession) { lotDetailState.entrySession.stop(); lotDetailState.entrySession = null; }
  if (lotDetailState.exitSession) { lotDetailState.exitSession.stop(); lotDetailState.exitSession = null; }
  resetLotVideo('entry');
  resetLotVideo('exit');
  lotDetailState.streamEntryCamId = null;
  lotDetailState.streamExitCamId = null;
}

function ensureLotStreams(lot) {
  const entryCam = lot.entry_camera_id || null;
  const exitCam = lot.exit_camera_id || null;

  const entryOk = entryCam ? (lotDetailState.streamEntryCamId === entryCam && lotDetailState.entrySession) : !lotDetailState.entrySession;
  const exitOk = exitCam ? (lotDetailState.streamExitCamId === exitCam && lotDetailState.exitSession) : !lotDetailState.exitSession;
  if (entryOk && exitOk) return;

  closeLotDetailStreams();
  lotDetailState.entrySession = openLotKind('entry', entryCam);
  lotDetailState.exitSession = openLotKind('exit', exitCam);
  lotDetailState.streamEntryCamId = entryCam;
  lotDetailState.streamExitCamId = exitCam;
}

function formatGateChip(decision, reason) {
  if (!decision) return '-';
  const cleanReason = reason ? translateDecisionReason(reason, decision) : '';
  const titleAttr = cleanReason ? ` title="${escapeHtml(cleanReason)}"` : '';
  if (decision === 'auto_open') return `<span class="lot-log-chip lot-log-chip-in"${titleAttr}>Auto Open</span>`;
  if (decision === 'soc_approved') return `<span class="lot-log-chip lot-log-chip-in"${titleAttr}>Approved</span>`;
  if (decision === 'soc_pending') return `<span class="lot-log-chip lot-log-chip-warn"${titleAttr}>Pending Review</span>`;
  if (decision === 'soc_rejected') return `<span class="lot-log-chip lot-log-chip-out"${titleAttr}>Held</span>`;
  if (decision === 'checking') return `<span class="lot-log-chip"${titleAttr}>Checking</span>`;
  return `<span class="lot-log-chip"${titleAttr}>${escapeHtml(decision)}</span>`;
}

function renderLotDetailLogs(sessions, rejectedEvents = []) {
  const rows = [];
  for (const s of sessions) {
    const cleanPlate = cleanPlateValue(s.plate) || '-';
    rows.push({
      at: s.entry_time,
      direction: 'in',
      plate: cleanPlate,
      card: s.rfid_card,
      status: 'checked_in',
      aiMatch: null,
      vehicleType: s.entry_vehicle_type || null,
      vehicleColor: s.entry_vehicle_color || null,
      aiColorMatch: null,
      gateDecision: s.exit_time ? null : s.gate_decision,
      decisionReason: s.exit_time ? null : s.decision_reason
    });
    if (s.exit_time) {
      rows.push({
        at: s.exit_time,
        direction: 'out',
        plate: cleanPlate,
        card: s.rfid_card,
        status: 'checked_out',
        aiMatch: s.ai_plate_match ?? null,
        aiExitPlate: cleanPlateValue(s.ai_exit_plate) || null,
        vehicleType: s.exit_vehicle_type || null,
        vehicleColor: s.exit_vehicle_color || null,
        entryColor: s.entry_vehicle_color || null,
        aiColorMatch: s.ai_color_match ?? null,
        gateDecision: s.gate_decision || null,
        decisionReason: s.decision_reason || null
      });
    }
  }
  for (const ev of rejectedEvents || []) {
    rows.push({
      at: ev.received_at,
      direction: ev.direction || 'in',
      plate: '-',
      card: ev.card_id || '-',
      status: ev.result_status || 'rejected',
      aiMatch: null,
      vehicleType: null,
      vehicleColor: null,
      aiColorMatch: null,
      gateDecision: null,
      decisionReason: REJECTED_RFID_MESSAGES[ev.result_status] || ev.result_status
    });
  }
  rows.sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime());

  const logSig = `${lotDetailState.selectedLotId || 0}:${JSON.stringify(rows)}`;
  if (logSig === lastDetailLogSig) return;
  lastDetailLogSig = logSig;

  els.lotDetailLogBody.innerHTML = '';
  if (!rows.length) {
    els.lotDetailLogBody.innerHTML = '<tr><td colspan="8" class="empty">No gate activity for this lot yet.</td></tr>';
    return;
  }

  for (let idx = 0; idx < rows.length; idx += 1) {
    const row = rows[idx];
    const tr = document.createElement('tr');
    const directionLabel = row.direction === 'in' ? 'IN' : 'OUT';
    let statusChipHtml;
    if (row.status === 'checked_in') {
      statusChipHtml = '<span class="lot-log-chip lot-log-chip-in">Parked</span>';
    } else if (row.status === 'checked_out') {
      statusChipHtml = '<span class="lot-log-chip lot-log-chip-out">Exited</span>';
    } else {
      const rejText = row.status === 'already_in'
        ? 'Rejected (Inside)'
        : row.status === 'not_found'
          ? 'Rejected (No Entry)'
          : `Rejected (${row.status})`;
      statusChipHtml = `<span class="lot-log-chip lot-log-chip-warn" title="${escapeHtml(row.decisionReason || '')}">${escapeHtml(rejText)}</span>`;
    }
    const aiLabel = row.aiMatch === null
      ? '-'
      : row.aiMatch
        ? '<span class="lot-log-chip lot-log-chip-in">Match</span>'
        : `<span class="lot-log-chip lot-log-chip-out">Mismatch</span>${row.aiExitPlate ? ` <span class="lot-log-ai-detected mono">(${escapeHtml(row.aiExitPlate)})</span>` : ''}`;

    const typeEng = row.vehicleType ? translateVehicleType(row.vehicleType) : '';
    const colorEng = row.vehicleColor ? translateVehicleColor(row.vehicleColor) : '';
    const vehicleText = [typeEng, colorEng].filter(Boolean).join(' · ');
    let vehicleHtml = '-';
    if (row.direction === 'out' && row.aiColorMatch === true && vehicleText) {
      vehicleHtml = `<span class="lot-log-chip lot-log-chip-in">${escapeHtml(vehicleText)}</span>`;
    } else if (row.direction === 'out' && row.aiColorMatch === false && vehicleText) {
      vehicleHtml = `<span class="lot-log-chip lot-log-chip-out" title="In: ${escapeHtml(translateVehicleColor(row.entryColor))} / Out: ${escapeHtml(colorEng)}">${escapeHtml(vehicleText)} · Diff</span>`;
    } else if (vehicleText) {
      vehicleHtml = `<span class="chip chip-neutral">${escapeHtml(vehicleText)}</span>`;
    }

    tr.className = `lot-log-row ${idx % 2 === 0 ? 'lot-log-even' : 'lot-log-odd'}`;
    tr.innerHTML = `
      <td class="mono" title="${escapeHtml(fmtDate(row.at))}">${fmtTimeShort(row.at)}</td>
      <td><span class="lot-log-chip ${row.direction === 'in' ? 'lot-log-chip-in' : 'lot-log-chip-out'}">${directionLabel}</span></td>
      <td class="mono" style="font-weight:700;">${escapeHtml(row.plate)}</td>
      <td>${vehicleHtml}</td>
      <td class="mono">${escapeHtml(row.card)}</td>
      <td>${statusChipHtml}</td>
      <td>${aiLabel}</td>
      <td>${formatGateChip(row.gateDecision, row.decisionReason)}</td>
    `;
    els.lotDetailLogBody.appendChild(tr);
  }
}

// ---- 4-Layer Protected RFID Capture Chip Logic ----
function setCaptureStatusChip(el, state, label, message = null) {
  if (!el) return;
  el.classList.remove('is-ok', 'is-off', 'is-warn');
  el.classList.add(state === 'ok' ? 'is-ok' : state === 'warn' ? 'is-warn' : 'is-off');
  el.textContent = message || `${label}: ${state === 'ok' ? 'Scan OK' : 'Idle'}`;
}

const OK_PULSE_MS = 4000;
const WARN_PULSE_MS = 3000;
const MIN_OK_VISIBLE_MS = 1500;

function labelForKind(kind) {
  return kind === 'entry' ? 'RFID In' : 'RFID Out';
}

function targetForKind(kind) {
  return kind === 'entry' ? els.lotEntryCaptureStatus : els.lotExitCaptureStatus;
}

function startCapturePulse(kind, tone, durationMs, message = null) {
  capturePulseState[kind] = { startedAt: Date.now(), durationMs, tone };
  setCaptureStatusChip(targetForKind(kind), tone, labelForKind(kind), message);
}

function canInterruptOkPulse(kind) {
  const state = capturePulseState[kind];
  if (!state || state.tone !== 'ok') return true;
  return Date.now() - state.startedAt >= MIN_OK_VISIBLE_MS;
}

function maybeExpirePulse(kind) {
  const state = capturePulseState[kind];
  if (state && Date.now() - state.startedAt >= state.durationMs) {
    capturePulseState[kind] = null;
    setCaptureStatusChip(targetForKind(kind), 'off', labelForKind(kind));
  }
}

function pulseCaptureStatus(kind, ok, snapshot = null, isBaseline = false) {
  if (!ok) {
    capturePulseState[kind] = null;
    setCaptureStatusChip(targetForKind(kind), 'off', labelForKind(kind));
    return;
  }
  // Dedup key MUST NOT include image_url because backend rotates snapshot JWT every poll.
  const pulseKey = snapshot
    ? `ok:${snapshot.session_id || '-'}:${snapshot.direction || '-'}:${snapshot.timestamp || '-'}`
    : null;
  if (isBaseline) {
    if (pulseKey) lastCapturePulseKeys[kind] = pulseKey;
    setCaptureStatusChip(targetForKind(kind), 'off', labelForKind(kind));
    return;
  }
  if (pulseKey && lastCapturePulseKeys[kind] === pulseKey) {
    maybeExpirePulse(kind);
    return;
  }
  if (pulseKey) lastCapturePulseKeys[kind] = pulseKey;
  startCapturePulse(kind, 'ok', OK_PULSE_MS);
}

const REJECTED_RFID_MESSAGES = {
  already_in: 'Already inside (not checked out)',
  not_found: 'No active entry session',
  plate_unreadable: 'Entry plate unreadable — barrier kept closed',
  duplicate_plate: 'Plate already inside lot on another card',
  plate_mismatch: 'Plate mismatch — barrier kept closed',
  lot_full: 'Parking lot is full',
  card_inactive: 'RFID card is disabled'
};

function rejectedPulseKey(event) {
  return `warn:${event.card_id}:${event.direction}:${event.received_at}`;
}

function pulseRejectedStatus(event) {
  const kind = event.direction === 'in' ? 'entry' : 'exit';
  const pulseKey = rejectedPulseKey(event);
  if (lastRejectedPulseKeys[kind] === pulseKey) {
    maybeExpirePulse(kind);
    return;
  }
  if (!canInterruptOkPulse(kind)) return;
  lastRejectedPulseKeys[kind] = pulseKey;
  const reason = REJECTED_RFID_MESSAGES[event.result_status] || event.result_status;
  startCapturePulse(kind, 'warn', WARN_PULSE_MS, `${labelForKind(kind)}: ${reason} (${event.card_id})`);
}

function updateExitDecisionBanner(latestOut) {
  if (!els.lotExitDecisionChip) return;
  els.lotExitDecisionChip.className = 'gate-decision-banner';
  if (!latestOut || !latestOut.gate_decision) {
    els.lotExitDecisionChip.textContent = 'Waiting for gate event';
    return;
  }
  const gd = latestOut.gate_decision;
  if (gd === 'auto_open' || gd === 'soc_approved') {
    els.lotExitDecisionChip.classList.add('is-open');
  } else if (gd === 'soc_rejected') {
    els.lotExitDecisionChip.classList.add('is-reject');
  } else {
    els.lotExitDecisionChip.classList.add('is-pending');
  }
  els.lotExitDecisionChip.textContent = translateDecisionReason(latestOut.decision_reason, gd);
}

function setCaptureStatusIdle() {
  capturePulseState.entry = null;
  capturePulseState.exit = null;
  lastCapturePulseKeys.entry = null;
  lastCapturePulseKeys.exit = null;
  lastRejectedPulseKeys.entry = null;
  lastRejectedPulseKeys.exit = null;
  lastCaptureImgKeys.entry = '';
  lastCaptureImgKeys.exitRef = '';
  lastCaptureImgKeys.exit = '';
  captureBaselineLotId = null;
  setCaptureImgIfChanged('entry', els.lotEntryCaptureImg, '', null);
  setCaptureImgIfChanged('exitRef', els.lotExitCaptureRefImg, '', null);
  setCaptureImgIfChanged('exit', els.lotExitCaptureImg, '', null);
  setCaptureStatusChip(els.lotEntryCaptureStatus, 'off', 'RFID In');
  setCaptureStatusChip(els.lotExitCaptureStatus, 'off', 'RFID Out');
  updateExitDecisionBanner(null);
}

function applyCaptureStatus(status, lotId) {
  const isFirstLoadForLot = captureBaselineLotId !== lotId;
  if (isFirstLoadForLot) {
    captureBaselineLotId = lotId;
    lastCaptureImgKeys.entry = '';
    lastCaptureImgKeys.exitRef = '';
    lastCaptureImgKeys.exit = '';
  }

  const latestIn = status?.latest_in || null;
  if (latestIn) {
    // Pulse immediately on session presence; do not wait for image_url.
    const inKey = `${lotId}:${latestIn.session_id || ''}:${latestIn.timestamp || ''}:${snapshotBasePath(latestIn.image_url)}`;
    setCaptureImgIfChanged('entry', els.lotEntryCaptureImg, inKey, latestIn.image_url);
    pulseCaptureStatus('entry', true, latestIn, isFirstLoadForLot);
  } else {
    setCaptureImgIfChanged('entry', els.lotEntryCaptureImg, '', null);
    setCaptureStatusChip(els.lotEntryCaptureStatus, 'off', 'RFID In');
  }

  const latestOut = status?.latest_out || null;
  updateExitDecisionBanner(latestOut);
  if (latestOut) {
    const pairedIn = status?.paired_in_for_out || null;
    const refKey = `${lotId}:${pairedIn?.session_id || ''}:${pairedIn?.timestamp || ''}:${snapshotBasePath(pairedIn?.image_url)}`;
    const outKey = `${lotId}:${latestOut.session_id || ''}:${latestOut.timestamp || ''}:${snapshotBasePath(latestOut.image_url)}`;
    setCaptureImgIfChanged('exitRef', els.lotExitCaptureRefImg, refKey, pairedIn?.image_url);
    setCaptureImgIfChanged('exit', els.lotExitCaptureImg, outKey, latestOut.image_url);
    pulseCaptureStatus('exit', true, latestOut, isFirstLoadForLot);
  } else {
    setCaptureImgIfChanged('exitRef', els.lotExitCaptureRefImg, '', null);
    setCaptureImgIfChanged('exit', els.lotExitCaptureImg, '', null);
    setCaptureStatusChip(els.lotExitCaptureStatus, 'off', 'RFID Out');
  }

  const rejectedIn = status?.rejected_in || null;
  const rejectedOut = status?.rejected_out || null;
  if (isFirstLoadForLot) {
    if (rejectedIn) lastRejectedPulseKeys.entry = rejectedPulseKey(rejectedIn);
    if (rejectedOut) lastRejectedPulseKeys.exit = rejectedPulseKey(rejectedOut);
    return;
  }
  if (rejectedIn) pulseRejectedStatus(rejectedIn);
  if (rejectedOut) pulseRejectedStatus(rejectedOut);
}

const CAPTURE_STATUS_POLL_MS = 1000;
let captureStatusPollingLotId = null;
let captureStatusPollTimer = null;

async function pollCaptureStatusLoop(lotId) {
  if (captureStatusPollingLotId !== lotId) return;
  if (!document.hidden && appState.settings?.autoRefresh) {
    try {
      const status = await api(`/api/v1/parking-lots/${lotId}/capture-status`);
      if (captureStatusPollingLotId !== lotId) return;
      applyCaptureStatus(status, lotId);
    } catch {
      // ignore transient poll failures
    }
  }
  if (captureStatusPollingLotId !== lotId) return;
  captureStatusPollTimer = setTimeout(() => pollCaptureStatusLoop(lotId), CAPTURE_STATUS_POLL_MS);
}

async function startCaptureStatusPolling(lotId) {
  if (captureStatusPollingLotId === lotId) return;
  stopCaptureStatusPolling();
  captureStatusPollingLotId = lotId;
  await pollCaptureStatusLoop(lotId);
}

export function stopCaptureStatusPolling() {
  captureStatusPollingLotId = null;
  if (captureStatusPollTimer) {
    clearTimeout(captureStatusPollTimer);
    captureStatusPollTimer = null;
  }
}

function renderSimulateRfidButton() {
  if (els.lotSimulateRfidBtn) {
    const show = rfidTestModeEnabled && Boolean(lotDetailState.currentLot);
    els.lotSimulateRfidBtn.style.display = show ? '' : 'none';
    els.lotSimulateRfidBtn.textContent = lotDetailState.testCardActive
      ? 'Simulate RFID (Out)'
      : 'Simulate RFID (In)';
  }
  if (els.lotSimModeChip) {
    els.lotSimModeChip.textContent = rfidTestModeEnabled ? 'Test Mode' : 'Off';
    els.lotSimModeChip.className = `chip ${rfidTestModeEnabled ? 'chip-in' : 'chip-neutral'}`;
  }
  if (els.simTargetLotInfo) {
    const lot = lotDetailState.currentLot;
    els.simTargetLotInfo.textContent = lot
      ? `Target: ${lot.name} (#${lot.id})`
      : 'Create a parking lot first to run simulations';
  }
}

function setLotGateControlsEnabled(enabled) {
  if (els.lotRemoteOpenInBtn) els.lotRemoteOpenInBtn.disabled = !enabled;
  if (els.lotRemoteOpenOutBtn) els.lotRemoteOpenOutBtn.disabled = !enabled;
  if (els.lotAnprUploadBtn) els.lotAnprUploadBtn.disabled = !enabled;
  if (els.lotAnprCameraBtn) els.lotAnprCameraBtn.disabled = !enabled;
}

function renderAnprSessionOptions(sessions) {
  if (!els.lotAnprSessionSelect) return;
  const prev = els.lotAnprSessionSelect.value;
  els.lotAnprSessionSelect.innerHTML = '<option value="">Auto match by plate</option>';
  for (const s of sessions) {
    if (s.status !== 'in') continue;
    const opt = document.createElement('option');
    opt.value = String(s.session_id);
    opt.textContent = `#${s.session_id} · ${cleanPlateValue(s.plate) || 'Unknown'} (${s.rfid_card})`;
    els.lotAnprSessionSelect.appendChild(opt);
  }
  if (prev) els.lotAnprSessionSelect.value = prev;
}

async function updateCurrentLotSetting(patch) {
  const lot = lotDetailState.currentLot;
  if (!lot) return;
  await api(`/api/v1/parking-lots/${lot.id}`, {
    method: 'PUT',
    body: JSON.stringify({
      name: lot.name,
      capacity: lot.capacity,
      fee: lot.fee,
      entry_camera_id: lot.entry_camera_id,
      exit_camera_id: lot.exit_camera_id,
      ai_enabled: patch.ai_enabled ?? Boolean(lot.ai_enabled),
      auto_gate_enabled: patch.auto_gate_enabled ?? Boolean(lot.auto_gate_enabled),
      rfid_usb_port: lot.rfid_usb_port ?? null
    })
  });
  lotDetailState.currentLot = { ...lot, ...patch };
}

function resetLotDetailPanel() {
  detailRequestSeq += 1;
  lotDetailState.selectedLotId = null;
  saveNav({ selectedLotId: null });
  lotDetailState.currentLot = null;
  lotDetailState.lastSessions = [];
  closeLotDetailStreams();
  stopCaptureStatusPolling();
  els.lotDetailTitle.textContent = 'Gate Station';
  els.lotDetailAiToggle.checked = false;
  els.lotDetailAiToggle.disabled = true;
  if (els.lotDetailAutoGateToggle) {
    els.lotDetailAutoGateToggle.checked = false;
    els.lotDetailAutoGateToggle.disabled = true;
  }
  setLotGateControlsEnabled(false);
  renderAnprSessionOptions([]);
  renderSimulateRfidButton();
  els.lotDetailLogBody.innerHTML = '<tr><td colspan="8" class="empty">Select a parking lot above.</td></tr>';
  setCaptureStatusIdle();
  setLotPlaceholder('entry', 'No entry camera assigned');
  setLotPlaceholder('exit', 'No exit camera assigned');
  highlightSelectedLotRow();
}

async function refreshLotFeed() {
  const targetId = lotDetailState.selectedLotId
    || Number(els.liveLotSelect?.value || 0)
    || appState.parkingLots[0]?.id
    || null;
  if (!targetId) {
    resetLotDetailPanel();
    return;
  }
  closeLotDetailStreams();
  stopCaptureStatusPolling();
  setLotPlaceholder('entry', 'Refreshing entry stream…');
  setLotPlaceholder('exit', 'Refreshing exit stream…');
  try {
    await withButtonBusy(els.lotDetailCloseBtn, 'Refreshing…', () => openParkingLotDetail(targetId));
    notify('Gate feed refreshed', 'success');
  } catch (err) {
    notify(`Refresh feed failed: ${err.message}`, 'error');
  }
}

function openSnapshotLightbox(row, lotName) {
  if (!els.snapshotLightboxModal || !els.snapshotLightboxImg) return;
  const fullUrl = absoluteApiUrl(row.image_url);
  const srcUrl = absoluteApiUrlNoCache(row.image_url);
  if (els.snapshotLightboxTitle) {
    els.snapshotLightboxTitle.textContent = `${String(row.direction || '').toUpperCase()} Snapshot · ${cleanPlateValue(row.plate) || 'Unknown'}`;
  }
  if (els.snapshotLightboxMeta) {
    els.snapshotLightboxMeta.textContent = `${fmtDate(row.timestamp)} · ${lotName} · Card: ${row.rfid_card || '-'} · ${cameraNameById(row.camera_id)}`;
  }
  els.snapshotLightboxImg.src = srcUrl || EMPTY_SNAPSHOT_SRC;
  if (els.snapshotLightboxDownloadBtn) {
    els.snapshotLightboxDownloadBtn.href = fullUrl || '#';
    els.snapshotLightboxDownloadBtn.style.display = fullUrl ? 'inline-flex' : 'none';
  }
  els.snapshotLightboxModal.classList.remove('is-hidden');
}

function closeSnapshotLightbox() {
  els.snapshotLightboxModal?.classList.add('is-hidden');
  if (els.snapshotLightboxImg) els.snapshotLightboxImg.src = '';
}

export async function openParkingLotDetail(lotId) {
  const reqSeq = ++detailRequestSeq;
  const prevSelectedLotId = lotDetailState.selectedLotId;
  lotDetailState.selectedLotId = lotId;
  highlightSelectedLotRow();

  let data;
  try {
    data = await api(`/api/v1/parking-lots/${lotId}/overview?limit=100`);
  } catch (err) {
    if (reqSeq === detailRequestSeq && prevSelectedLotId !== lotId) {
      lotDetailState.selectedLotId = prevSelectedLotId;
      highlightSelectedLotRow();
    } else if (reqSeq === detailRequestSeq && lotDetailState.selectedLotId === lotId) {
      resetLotDetailPanel();
    }
    throw err;
  }
  if (reqSeq !== detailRequestSeq) return;

  lotDetailState.selectedLotId = lotId;
  saveNav({ selectedLotId: lotId });
  lotDetailState.currentLot = data.lot;
  lotDetailState.lastSessions = data.sessions || [];
  els.lotDetailTitle.textContent = `${data.lot.name} (#${data.lot.id})`;
  els.lotDetailAiToggle.disabled = false;
  els.lotDetailAiToggle.checked = Boolean(data.lot.ai_enabled);
  if (els.lotDetailAutoGateToggle) {
    els.lotDetailAutoGateToggle.disabled = false;
    els.lotDetailAutoGateToggle.checked = Boolean(data.lot.auto_gate_enabled);
  }
  setLotGateControlsEnabled(true);
  syncTestCardActive();
  renderAnprSessionOptions(lotDetailState.lastSessions);
  renderLotDetailLogs(lotDetailState.lastSessions, data.rejected_events || []);
  highlightSelectedLotRow();
  await startCaptureStatusPolling(lotId);
  ensureLotStreams(data.lot);
}

export async function refreshSnapshotList() {
  const lotId = els.snapshotLotFilter.value;
  const query = lotId ? `?lot_id=${lotId}&limit=100` : '?limit=100';
  const rows = await api(`/api/v1/snapshots${query}`);

  els.snapshotBody.innerHTML = '';
  if (!rows.length) {
    els.snapshotBody.innerHTML = '<tr><td colspan="7" class="empty">No snapshots captured yet.</td></tr>';
    return;
  }

  for (const row of rows) {
    const lotName = appState.parkingLots?.find((x) => x.id === row.lot_id)?.name || (row.lot_id ? `#${row.lot_id}` : '-');
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="mono">${fmtDate(row.timestamp)}</td>
      <td>${escapeHtml(lotName)}</td>
      <td><span class="chip ${row.direction === 'in' ? 'chip-in' : 'chip-out'}">${String(row.direction || '').toUpperCase()}</span></td>
      <td class="mono">${escapeHtml(cleanPlateValue(row.plate) || '-')}</td>
      <td class="mono">${escapeHtml(row.rfid_card || '-')}</td>
      <td>${escapeHtml(cameraNameById(row.camera_id))}</td>
      <td><button class="ghost compact-btn snapshot-view-btn" type="button">View</button></td>
    `;
    tr.querySelector('.snapshot-view-btn')?.addEventListener('click', () => openSnapshotLightbox(row, lotName));
    els.snapshotBody.appendChild(tr);
  }
}

export function initParking(opts = {}) {
  hooks.onLotsLoaded = opts.onLotsLoaded || null;
  hooks.onGateEvent = opts.onGateEvent || null;
  hooks.onLotReset = opts.onLotReset || null;
  setCaptureStatusIdle();

  els.liveResetLotBtn?.addEventListener('click', () => {
    const targetId = Number(els.liveLotSelect?.value || lotDetailState.selectedLotId || appState.parkingLots[0]?.id || 0);
    resetLotWithConfirm(targetId, 'active');
  });
  els.lotWipeDemoBtn?.addEventListener('click', () => {
    const targetId = Number(lotDetailState.selectedLotId || appState.parkingLots[0]?.id || 0);
    resetLotWithConfirm(targetId, 'wipe_all');
  });

  for (const btn of els.lotTabBtns) {
    btn.addEventListener('click', () => {
      const target = btn.dataset.lotTab;
      for (const b of els.lotTabBtns) b.classList.toggle('is-active', b.dataset.lotTab === target);
      for (const p of els.lotTabPanels) p.classList.toggle('is-active', p.dataset.lotPanel === target);
      if (target === 'snapshots') {
        refreshSnapshotList().catch((err) => notify(`Snapshots error: ${err.message}`, 'warn'));
      }
    });
  }

  els.snapshotLightboxCloseBtn?.addEventListener('click', closeSnapshotLightbox);
  els.snapshotLightboxModal?.addEventListener('click', (ev) => {
    if (ev.target === els.snapshotLightboxModal) closeSnapshotLightbox();
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.snapshotLightboxModal && !els.snapshotLightboxModal.classList.contains('is-hidden')) {
      closeSnapshotLightbox();
    }
  });
  els.liveLotSelect?.addEventListener('change', async () => {
    const lid = Number(els.liveLotSelect.value || 0);
    if (!lid) return;
    await openParkingLotDetail(lid);
    highlightSelectedLotRow();
  });

  window.addEventListener('scp:open-lot', (ev) => {
    const lid = Number(ev.detail?.lotId || 0);
    if (lid) {
      lotDetailState.selectedLotId = lid;
      saveNav({ selectedLotId: lid });
      if (appState.currentView === 'live') {
        openParkingLotDetail(lid).catch((err) => notify(`Lots error: ${err.message}`, 'error'));
      }
    }
  });

  const savedLotId = loadNav().selectedLotId;
  if (savedLotId) lotDetailState.selectedLotId = savedLotId;

  // Lot modal controls
  els.openLotModalBtn?.addEventListener('click', () => openLotModal(null));
  els.lotModalCloseBtn?.addEventListener('click', closeLotModal);
  els.lotCancelEditBtn?.addEventListener('click', closeLotModal);
  els.lotModal?.addEventListener('click', (ev) => {
    if (ev.target === els.lotModal) closeLotModal();
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.lotModal && !els.lotModal.classList.contains('is-hidden')) {
      closeLotModal();
    }
  });

  els.lotForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const name = els.lotName.value.trim();
    if (!name) return;
    const editId = els.lotEditId.value ? Number(els.lotEditId.value) : null;
    const method = editId ? 'PUT' : 'POST';
    const path = editId ? `/api/v1/parking-lots/${editId}` : '/api/v1/parking-lots';

    const submitBtn = ev.submitter || els.lotSubmitBtn;
    try {
      const saved = await withButtonBusy(submitBtn, 'Saving…', () => api(path, {
        method,
        body: JSON.stringify({
          name,
          capacity: els.lotCapacity && els.lotCapacity.value !== '' ? Number(els.lotCapacity.value) : defaultLotCapacity,
          moto_capacity: els.lotMotoCapacity && els.lotMotoCapacity.value !== '' ? Number(els.lotMotoCapacity.value) : 30,
          fee: els.lotFee && els.lotFee.value !== '' ? Number(els.lotFee.value) : defaultLotFee,
          entry_camera_id: els.lotEntryCamera?.value ? Number(els.lotEntryCamera.value) : null,
          exit_camera_id: els.lotExitCamera?.value ? Number(els.lotExitCamera.value) : null,
          slot_camera_id: els.lotSlotCamera?.value ? Number(els.lotSlotCamera.value) : null,
          ai_enabled: Boolean(els.lotAiEnabled.checked),
          auto_gate_enabled: Boolean(els.lotAutoGateEnabled?.checked),
          rfid_usb_port: els.lotRfidPort && els.lotRfidPort.value.trim() ? els.lotRfidPort.value.trim() : null
        })
      }));
      notify(editId ? 'Parking lot updated' : 'Parking lot created', 'success');
      closeLotModal();
      const targetOpenId = editId || saved?.id || null;
      await Promise.all([
        loadParkingLots(),
        refreshSnapshotList(),
        targetOpenId ? openParkingLotDetail(targetOpenId) : Promise.resolve()
      ]);
    } catch (err) {
      notify(`Save failed: ${err.message}`, 'error');
    }
  });

  els.lotSimCardSelect?.addEventListener('change', syncTestCardActive);

  els.lotDetailCloseBtn.addEventListener('click', refreshLotFeed);

  els.lotSimulateRfidBtn?.addEventListener('click', async () => {
    const lot = lotDetailState.currentLot;
    if (!lot) return;
    const cardId = activeSimCardId();
    const direction = lotDetailState.testCardActive ? 'out' : 'in';
    try {
      const result = await withButtonBusy(els.lotSimulateRfidBtn, 'Sending…', () => api('/api/v1/rfid-events', {
        method: 'POST',
        body: JSON.stringify({
          card_id: cardId,
          direction,
          lot_id: lot.id,
          source: 'parking-lot-simulate-button'
        })
      }));
      if (result.status === 'checked_in' || result.status === 'checked_out') {
        lotDetailState.testCardActive = result.status === 'checked_in';
      }
      renderSimulateRfidButton();
      const rejected = ['already_in', 'not_found', 'plate_mismatch', 'plate_unreadable', 'duplicate_plate', 'lot_full', 'card_inactive', 'soc_pending'].includes(result.status);
      const msg = result.decision_reason
        ? translateDecisionReason(result.decision_reason, result.gate_decision)
        : (result.message || result.status);
      notify(`RFID Simulate (${direction === 'in' ? 'In' : 'Out'}): ${msg}`, rejected ? 'warn' : 'success');
      await openParkingLotDetail(lot.id);
      hooks.onGateEvent?.(lot.id);
    } catch (err) {
      notify(`RFID simulation failed: ${err.message}`, 'error');
    }
  });

  els.lotDetailAiToggle.addEventListener('change', async () => {
    const lot = lotDetailState.currentLot;
    if (!lot) return;
    const nextEnabled = els.lotDetailAiToggle.checked;
    els.lotDetailAiToggle.disabled = true;
    try {
      await updateCurrentLotSetting({ ai_enabled: nextEnabled });
      notify(nextEnabled ? 'AI ANPR enabled' : 'AI ANPR disabled', 'success');
      await loadParkingLots();
    } catch (err) {
      els.lotDetailAiToggle.checked = !nextEnabled;
      notify(`Failed to toggle AI: ${err.message}`, 'error');
    } finally {
      els.lotDetailAiToggle.disabled = !lotDetailState.currentLot;
    }
  });

  els.lotDetailAutoGateToggle?.addEventListener('change', async () => {
    const lot = lotDetailState.currentLot;
    if (!lot) return;
    const nextAuto = els.lotDetailAutoGateToggle.checked;
    els.lotDetailAutoGateToggle.disabled = true;
    try {
      await updateCurrentLotSetting({ auto_gate_enabled: nextAuto });
      notify(nextAuto ? 'Auto Gate enabled' : 'Auto Gate disabled', 'success');
      await loadParkingLots();
    } catch (err) {
      els.lotDetailAutoGateToggle.checked = !nextAuto;
      notify(`Failed to toggle Auto Gate: ${err.message}`, 'error');
    } finally {
      els.lotDetailAutoGateToggle.disabled = !lotDetailState.currentLot;
    }
  });

  const triggerRemoteGate = async (direction, btn) => {
    const lot = lotDetailState.currentLot;
    if (!lot) return;
    try {
      const res = await withButtonBusy(btn, 'Opening…', () => api(`/api/v1/parking-lots/${lot.id}/remote-gate`, {
        method: 'POST',
        body: JSON.stringify({ direction, action: 'open' })
      }));
      notify(translateApiMessage(res.message, 'Barrier command sent'), 'success');
    } catch (err) {
      notify(`Barrier command failed: ${err.message}`, 'error');
    }
  };

  els.lotRemoteOpenInBtn?.addEventListener('click', () => triggerRemoteGate('in', els.lotRemoteOpenInBtn));
  els.lotRemoteOpenOutBtn?.addEventListener('click', () => triggerRemoteGate('out', els.lotRemoteOpenOutBtn));

  if (els.lotAnprUploadBtn && els.lotAnprImageInput) {
    els.lotAnprUploadBtn.addEventListener('click', () => {
      if (lotDetailState.currentLot) els.lotAnprImageInput.click();
    });
    els.lotAnprImageInput.addEventListener('change', async () => {
      const lot = lotDetailState.currentLot;
      const file = els.lotAnprImageInput.files?.[0];
      if (!lot || !file) return;
      const fd = new FormData();
      fd.append('direction', els.lotAnprDirectionSelect?.value || 'in');
      fd.append('file', file);
      const manualPlate = (els.lotAnprPlateInput?.value || '').trim();
      const targetSession = (els.lotAnprSessionSelect?.value || '').trim();
      if (manualPlate) fd.append('plate_override', manualPlate);
      if (targetSession) fd.append('session_id', targetSession);
      try {
        const res = await withButtonBusy(els.lotAnprUploadBtn, 'Scanning…', () => api(`/api/v1/parking-lots/${lot.id}/anpr-gate-image`, {
          method: 'POST',
          body: fd
        }));
        notify(
          translateDecisionReason(res.decision_reason, res.gate_decision) || res.status,
          res.gate_decision === 'auto_open' ? 'success' : 'warn'
        );
        await loadParkingLots();
        await refreshSnapshotList();
        await openParkingLotDetail(lot.id);
        hooks.onGateEvent?.();
      } catch (err) {
        notify(`ANPR image test failed: ${err.message}`, 'error');
      } finally {
        els.lotAnprImageInput.value = '';
      }
    });
  }

  els.lotAnprCameraBtn?.addEventListener('click', async () => {
    const lot = lotDetailState.currentLot;
    if (!lot) return;
    const direction = els.lotAnprDirectionSelect?.value || 'in';
    const plateOverride = (els.lotAnprPlateInput?.value || '').trim() || null;
    const sessionId = els.lotAnprSessionSelect?.value ? Number(els.lotAnprSessionSelect.value) : null;
    try {
      const res = await withButtonBusy(els.lotAnprCameraBtn, 'Scanning…', () => api(`/api/v1/parking-lots/${lot.id}/anpr-gate`, {
        method: 'POST',
        body: JSON.stringify({ direction, plate_override: plateOverride, session_id: sessionId })
      }));
      notify(
        translateDecisionReason(res.decision_reason, res.gate_decision) || res.status,
        res.gate_decision === 'auto_open' ? 'success' : 'warn'
      );
      await loadParkingLots();
      await refreshSnapshotList();
      await openParkingLotDetail(lot.id);
      hooks.onGateEvent?.();
    } catch (err) {
      notify(`ANPR camera scan failed: ${err.message}`, 'error');
    }
  });

  els.snapshotLotFilter.addEventListener('change', () => {
    refreshSnapshotList().catch((err) => notify(`Snapshots error: ${err.message}`, 'error'));
  });
  els.snapshotRefreshBtn.addEventListener('click', () => {
    refreshSnapshotList()
      .then(() => notify('Snapshots refreshed', 'success'))
      .catch((err) => notify(`Snapshots error: ${err.message}`, 'error'));
  });
}
