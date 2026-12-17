// Pending Review Queue & Exception Review Modal (with inline Edit Plate + Live Exit Cam).
import { api } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import { createStreamSession } from '../stream.js';
import { createJpegCanvasPlayer } from '../jpeg-stream.js';
import { updatePendingKpi } from './overview.js';
import {
  notify,
  fmtDate,
  fmtMoney,
  absoluteApiUrlNoCache,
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

const socState = {
  items: [],
  pendingCount: 0,
  selectedSessionId: null,
  modalOpen: false,
  liveSession: null,
  liveCameraId: null,
  noteDirty: false,
  plateEditDirty: false,
  lastModalSessionId: null,
  lastEntryImgKey: '',
  lastExitImgKey: '',
  lastQueueSig: ''
};

const hooks = { onResolved: null };

export function applyHealthConfig(res) {
  if (res) appState.health = res;
}

function snapshotBasePath(url) {
  return url ? String(url).split('?')[0] : '';
}

function decisionChip(decision) {
  if (decision === 'auto_open') return '<span class="chip chip-in">Auto Open</span>';
  if (decision === 'soc_approved') return '<span class="chip chip-in">Approved</span>';
  if (decision === 'soc_rejected') return '<span class="chip chip-danger">Held</span>';
  if (decision === 'checking') return '<span class="chip chip-blue">Checking</span>';
  return '<span class="chip chip-warn">Pending</span>';
}

export function stopSocLiveStream() {
  if (socState.liveSession) {
    socState.liveSession.stop();
    socState.liveSession = null;
  }
  socState.liveCameraId = null;
  if (els.socLiveWrap) els.socLiveWrap.style.display = 'none';
  if (els.socLiveVideo) els.socLiveVideo.classList.remove('is-live');
  if (els.socLiveCanvas) els.socLiveCanvas.style.display = '';
  if (els.socLiveStatus) setStreamStatusChip(els.socLiveStatus, null);
  if (els.socLiveCamBtn) els.socLiveCamBtn.textContent = 'Live Exit Cam';
}

export function closeReviewModal() {
  stopSocLiveStream();
  socState.modalOpen = false;
  socState.noteDirty = false;
  socState.plateEditDirty = false;
  socState.lastModalSessionId = null;
  els.socReviewModal?.classList.add('is-hidden');
}

function updatePendingBadge(count) {
  const n = Number(count || 0);
  if (els.socPendingBadge) {
    els.socPendingBadge.textContent = String(n);
    els.socPendingBadge.classList.toggle('is-hidden', n <= 0);
  }
  updatePendingKpi(n);
}

export async function refreshSocBadge() {
  try {
    const res = await api('/api/v1/sessions/exceptions?status=pending&limit=1');
    socState.pendingCount = Number(res?.pending_count || 0);
    updatePendingBadge(socState.pendingCount);
  } catch {
    // ignore transient background poll errors
  }
}

function renderLotFilterOptions(lots) {
  if (!els.socLotFilter) return;
  const current = els.socLotFilter.value;
  els.socLotFilter.innerHTML = '<option value="">All Lots</option>';
  for (const lot of lots) {
    const opt = document.createElement('option');
    opt.value = String(lot.id);
    opt.textContent = `${lot.name} (#${lot.id})`;
    els.socLotFilter.appendChild(opt);
  }
  if (current) els.socLotFilter.value = current;
}

function setDiffCard(cardEl, tone, valueText) {
  if (!cardEl) return;
  cardEl.className = `soc-diff-card${tone ? ` ${tone}` : ''}`;
  const valEl = cardEl.querySelector('.val');
  if (valEl) valEl.textContent = valueText;
}

function renderSelectedDetail(item) {
  if (!item) {
    stopSocLiveStream();
    return;
  }

  if (els.socDetailTitle) {
    els.socDetailTitle.textContent = `Exception Review · Session #${item.id} · ${item.lot_name || (item.lot_id ? `Lot #${item.lot_id}` : 'N/A')}`;
  }

  if (els.socDetailReason) {
    els.socDetailReason.className = 'gate-decision-banner';
    if (item.gate_decision === 'soc_approved' || item.gate_decision === 'auto_open') {
      els.socDetailReason.classList.add('is-open');
    } else if (item.gate_decision === 'soc_rejected') {
      els.socDetailReason.classList.add('is-reject');
    } else {
      els.socDetailReason.classList.add('is-pending');
    }
    const baseReason = translateDecisionReason(item.decision_reason, item.gate_decision);
    const resolvedSuffix = item.soc_resolved_by
      ? ` · Resolved by ${item.soc_resolved_by}${item.soc_resolved_at ? ` (${fmtDate(item.soc_resolved_at)})` : ''}`
      : '';
    els.socDetailReason.textContent = `${baseReason}${resolvedSuffix}`;
  }

  const alreadyOpened = item.gate_decision === 'auto_open' || item.gate_decision === 'soc_approved';
  const alreadyHeld = item.gate_decision === 'soc_rejected';
  if (els.socApproveOpenBtn) els.socApproveOpenBtn.disabled = alreadyOpened;
  if (els.socRejectHoldBtn) els.socRejectHoldBtn.disabled = alreadyOpened || alreadyHeld;

  const inPlate = cleanPlateValue(item.plate) || '-';
  const outPlate = cleanPlateValue(item.ai_exit_plate) || '?';
  const plateTone = item.ai_plate_match === true
    ? 'is-ok'
    : item.ai_plate_match === false
      ? 'is-mismatch'
      : 'is-warn';
  setDiffCard(els.socDiffPlate, plateTone, `${inPlate} -> ${outPlate}`);

  const inType = translateVehicleType(item.entry_vehicle_type);
  const outType = translateVehicleType(item.exit_vehicle_type);
  const typeTone = item.entry_vehicle_type && item.exit_vehicle_type
    ? (item.entry_vehicle_type === item.exit_vehicle_type ? 'is-ok' : 'is-mismatch')
    : '';
  setDiffCard(els.socDiffType, typeTone, `${inType} -> ${outType}`);

  const inColor = translateVehicleColor(item.entry_vehicle_color);
  const outColor = translateVehicleColor(item.exit_vehicle_color);
  const colorTone = item.ai_color_match === true
    ? 'is-ok'
    : item.ai_color_match === false
      ? 'is-mismatch'
      : '';
  setDiffCard(els.socDiffColor, colorTone, `${inColor} -> ${outColor}`);

  if (els.socEntryImg) {
    const entryKey = item.entry_snapshot_url
      ? `${item.id}:${snapshotBasePath(item.entry_snapshot_url)}`
      : '__EMPTY__';
    if (socState.lastEntryImgKey !== entryKey) {
      socState.lastEntryImgKey = entryKey;
      els.socEntryImg.src = item.entry_snapshot_url ? absoluteApiUrlNoCache(item.entry_snapshot_url) : EMPTY_SNAPSHOT_SRC;
    }
  }
  if (els.socExitImg) {
    const exitKey = item.exit_snapshot_url
      ? `${item.id}:${snapshotBasePath(item.exit_snapshot_url)}`
      : '__EMPTY__';
    if (socState.lastExitImgKey !== exitKey) {
      socState.lastExitImgKey = exitKey;
      els.socExitImg.src = item.exit_snapshot_url ? absoluteApiUrlNoCache(item.exit_snapshot_url) : EMPTY_SNAPSHOT_SRC;
    }
  }

  if (els.socMetaEntryPlate) els.socMetaEntryPlate.textContent = cleanPlateValue(item.plate) || 'Unrecognized';
  if (els.socMetaExitPlate) els.socMetaExitPlate.textContent = cleanPlateValue(item.ai_exit_plate) || 'Unrecognized';
  if (els.socMetaTypes) els.socMetaTypes.textContent = `${inType} / ${outType}`;
  if (els.socMetaColors) els.socMetaColors.textContent = `${inColor} / ${outColor}`;
  if (els.socMetaCard) {
    els.socMetaCard.textContent = `${item.rfid_card || '-'} (${(item.auth_method || 'rfid').toUpperCase()}) · ${fmtDate(item.entry_time)}`;
  }
  if (els.socMetaFee) {
    els.socMetaFee.textContent = fmtMoney(item.fee, item.currency);
  }

  const sessionChanged = socState.lastModalSessionId !== item.id;
  if (sessionChanged) {
    socState.lastModalSessionId = item.id;
    socState.noteDirty = false;
    socState.plateEditDirty = false;
  }

  if (els.socEditPlateInput) {
    const suggestedPlate = cleanPlateValue(item.plate) || cleanPlateValue(item.ai_exit_plate) || '';
    if (sessionChanged || (!socState.plateEditDirty && document.activeElement !== els.socEditPlateInput)) {
      els.socEditPlateInput.value = suggestedPlate;
    }
  }
  if (els.socActionNote) {
    if (sessionChanged || (!socState.noteDirty && document.activeElement !== els.socActionNote)) {
      els.socActionNote.value = item.soc_note || '';
    }
  }

  const exitCamId = item.exit_camera_id || appState.parkingLots?.find((l) => l.id === item.lot_id)?.exit_camera_id || null;
  if (els.socLiveCamBtn) els.socLiveCamBtn.disabled = !exitCamId;
  if (els.socLiveCamLabel) {
    const camObj = appState.cameras?.find((c) => c.id === Number(exitCamId));
    els.socLiveCamLabel.textContent = camObj ? camObj.name : (exitCamId ? `Camera #${exitCamId}` : '-');
  }
  if (socState.liveCameraId && socState.liveCameraId !== exitCamId) {
    stopSocLiveStream();
  }
}

export function openReviewModal(sessionId) {
  const item = socState.items.find((x) => x.id === Number(sessionId));
  if (!item || !els.socReviewModal) return;
  socState.selectedSessionId = item.id;
  socState.modalOpen = true;
  socState.lastModalSessionId = null;
  renderSelectedDetail(item);
  els.socReviewModal.classList.remove('is-hidden');
}

function renderQueueList() {
  if (!els.socQueueList) return;

  if (!socState.items.length) {
    socState.lastQueueSig = '';
    els.socQueueList.innerHTML = '<p class="empty">No exceptions in queue.</p>';
    socState.selectedSessionId = null;
    if (socState.modalOpen) closeReviewModal();
    return;
  }

  const queueSig = JSON.stringify(socState.items.map((item) => [
    item.id,
    item.lot_id,
    item.lot_name,
    item.plate,
    item.ai_exit_plate,
    item.entry_vehicle_type,
    item.entry_vehicle_color,
    item.exit_vehicle_color,
    item.gate_decision,
    item.decision_reason,
    item.soc_note,
    item.soc_resolved_by,
    item.soc_resolved_at,
    snapshotBasePath(item.entry_snapshot_url),
    snapshotBasePath(item.exit_snapshot_url)
  ]));

  if (queueSig !== socState.lastQueueSig) {
    socState.lastQueueSig = queueSig;
    els.socQueueList.innerHTML = '';

    for (const item of socState.items) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = `live-exc-card${item.gate_decision === 'soc_pending' ? ' is-pending' : ''}`;
      card.dataset.sessionId = String(item.id);
      const inPlate = cleanPlateValue(item.plate) || 'Unknown';
      const outPlate = cleanPlateValue(item.ai_exit_plate) || '?';
      const lotLabel = item.lot_name || (item.lot_id ? `Lot #${item.lot_id}` : 'Lot');
      const vType = translateVehicleType(item.entry_vehicle_type);
      const vColor = translateVehicleColor(item.entry_vehicle_color);
      card.innerHTML = `
        <div class="live-exc-card-head">
          <span class="mono" style="font-weight:700;">#${item.id} · ${escapeHtml(inPlate)}</span>
          ${decisionChip(item.gate_decision)}
        </div>
        <div class="live-exc-reason">
          Plate: <strong class="mono">${escapeHtml(inPlate)}</strong> → <strong class="mono">${escapeHtml(outPlate)}</strong> · ${escapeHtml(vType)} · ${escapeHtml(vColor)}
        </div>
        <div class="live-exc-foot">
          <span>${escapeHtml(lotLabel)} · ${fmtDate(item.exit_time || item.entry_time)}</span>
          <span class="chip chip-blue">Compare &amp; Decide</span>
        </div>
      `;
      card.addEventListener('click', () => openReviewModal(item.id));
      els.socQueueList.appendChild(card);
    }
  }

  if (socState.modalOpen && socState.selectedSessionId != null) {
    const activeItem = socState.items.find((x) => x.id === socState.selectedSessionId);
    if (activeItem) {
      renderSelectedDetail(activeItem);
    } else {
      closeReviewModal();
    }
  }
}

export async function refreshSoc() {
  const lotId = els.socLotFilter?.value || '';
  const status = els.socStatusFilter?.value || 'pending';
  const params = new URLSearchParams({ status, limit: '100' });
  if (lotId) params.set('lot_id', lotId);

  const queueData = await api(`/api/v1/sessions/exceptions?${params.toString()}`);
  const lots = appState.parkingLots?.length ? appState.parkingLots : await api('/api/v1/parking-lots');
  if (lots && lots.length && !appState.parkingLots?.length) appState.parkingLots = lots;

  renderLotFilterOptions(appState.parkingLots || []);
  socState.pendingCount = Number(queueData?.pending_count || 0);
  socState.items = queueData?.items || [];
  updatePendingBadge(socState.pendingCount);
  renderQueueList();
}

async function resolveSelectedException(action, btn) {
  const item = socState.items.find((x) => x.id === socState.selectedSessionId);
  if (!item) return;
  const note = (els.socActionNote?.value || '').trim() || null;
  const rawCorrected = (els.socEditPlateInput?.value || '').trim();
  const correctedPlate = rawCorrected || null;

  const res = await withButtonBusy(btn, 'Saving…', () =>
    api(`/api/v1/sessions/${item.id}/soc-action`, {
      method: 'POST',
      body: JSON.stringify({ action, note, corrected_plate: correctedPlate })
    })
  );
  socState.noteDirty = false;
  socState.plateEditDirty = false;
  notify(
    translateApiMessage(res?.message, action === 'approve_open' ? 'Approved and gate opened' : 'Vehicle held'),
    action === 'approve_open' ? 'success' : 'warn'
  );
  closeReviewModal();
  await refreshSoc();
  await hooks.onResolved?.(item.lot_id);
}

function toggleLiveExitCamera() {
  if (socState.liveSession) {
    stopSocLiveStream();
    return;
  }
  const item = socState.items.find((x) => x.id === socState.selectedSessionId);
  const exitCamId = item?.exit_camera_id || appState.parkingLots?.find((l) => l.id === item?.lot_id)?.exit_camera_id || null;
  if (!exitCamId || !els.socLiveWrap || !els.socLiveVideo || !els.socLiveCanvas) return;

  els.socLiveCanvas.width = 1280;
  els.socLiveCanvas.height = 720;
  els.socLiveWrap.style.display = '';
  if (els.socLiveCamBtn) els.socLiveCamBtn.textContent = 'Hide Live Cam';
  socState.liveCameraId = exitCamId;
  socState.liveSession = createStreamSession({
    cameraId: exitCamId,
    video: els.socLiveVideo,
    canvas: els.socLiveCanvas,
    showVideo: () => {
      els.socLiveVideo.classList.add('is-live');
      els.socLiveCanvas.style.display = 'none';
    },
    showCanvas: () => {
      els.socLiveVideo.classList.remove('is-live');
      els.socLiveCanvas.style.display = '';
    },
    startJpeg: () =>
      createJpegCanvasPlayer({
        cameraId: exitCamId,
        canvas: els.socLiveCanvas
      }),
    onMode: (mode) => setStreamStatusChip(els.socLiveStatus, mode)
  });
  socState.liveSession.start();
}

export function initSoc(opts = {}) {
  hooks.onResolved = opts.onResolved || null;

  els.socRefreshBtn?.addEventListener('click', () => {
    refreshSoc()
      .then(() => notify('Review queue refreshed', 'success'))
      .catch((err) => notify(`Review queue error: ${err.message}`, 'error'));
  });
  els.socLotFilter?.addEventListener('change', () => {
    refreshSoc().catch((err) => notify(`Review queue error: ${err.message}`, 'error'));
  });
  els.socStatusFilter?.addEventListener('change', () => {
    refreshSoc().catch((err) => notify(`Review queue error: ${err.message}`, 'error'));
  });

  els.socReviewCloseBtn?.addEventListener('click', closeReviewModal);
  els.socReviewModal?.addEventListener('click', (ev) => {
    if (ev.target === els.socReviewModal) closeReviewModal();
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.socReviewModal && !els.socReviewModal.classList.contains('is-hidden')) {
      closeReviewModal();
    }
  });

  els.socLiveCamBtn?.addEventListener('click', toggleLiveExitCamera);
  els.socEditPlateInput?.addEventListener('input', () => {
    socState.plateEditDirty = true;
  });
  els.socActionNote?.addEventListener('input', () => {
    socState.noteDirty = true;
  });
  els.socApproveOpenBtn?.addEventListener('click', () => {
    resolveSelectedException('approve_open', els.socApproveOpenBtn).catch((err) =>
      notify(`Approve failed: ${err.message}`, 'error')
    );
  });
  els.socRejectHoldBtn?.addEventListener('click', () => {
    resolveSelectedException('reject_hold', els.socRejectHoldBtn).catch((err) =>
      notify(`Hold failed: ${err.message}`, 'error')
    );
  });
}
