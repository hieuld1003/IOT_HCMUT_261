// 8-Slot Hybrid Guidance Panel (Zone A Ultrasonic + Zone B Camera AI + ROI Polygons + Moto Counter)
import { api, API_BASE, getToken } from '../api.js';
import { els } from '../dom.js';
import { escapeHtml, notify, withButtonBusy } from '../ui.js';

const PRESET_1X4_REVERSED = {
  B4: [[0.06, 0.34], [0.24, 0.34], [0.24, 0.86], [0.06, 0.86]],
  B3: [[0.29, 0.34], [0.48, 0.34], [0.48, 0.86], [0.29, 0.86]],
  B2: [[0.53, 0.34], [0.72, 0.34], [0.72, 0.86], [0.53, 0.86]],
  B1: [[0.77, 0.34], [0.95, 0.34], [0.95, 0.86], [0.77, 0.86]]
};

const PRESET_2X2 = {
  B1: [[0.08, 0.08], [0.46, 0.08], [0.46, 0.46], [0.08, 0.46]],
  B2: [[0.54, 0.08], [0.92, 0.08], [0.92, 0.46], [0.54, 0.46]],
  B3: [[0.08, 0.54], [0.46, 0.54], [0.46, 0.92], [0.08, 0.92]],
  B4: [[0.54, 0.54], [0.92, 0.54], [0.92, 0.92], [0.54, 0.92]]
};

const DEFAULT_POLYGONS = PRESET_1X4_REVERSED;

let currentLotId = null;
let currentMapData = null;
let previewBlobUrl = null;
let previewBusy = false;
let lastPreviewFetchAt = 0;

// ROI Modal state
let roiActiveSlot = 'B1';
let roiPolygons = structuredClone(DEFAULT_POLYGONS);
let roiBgImage = null;

function setChip(el, text, cls) {
  if (!el) return;
  el.textContent = text;
  el.className = `chip ${cls}`;
}

function renderBayGrid(container, slots, guidedCode) {
  if (!container) return;
  container.innerHTML = '';
  if (!slots.length) {
    container.innerHTML = '<p class="empty">No slots</p>';
    return;
  }

  for (const slot of slots) {
    const isGuided = Boolean(guidedCode && guidedCode === slot.slot_code && !slot.occupied && !slot.fault);
    const tile = document.createElement('button');
    tile.type = 'button';

    let stateCls = 'is-free';
    let badgeCls = 'chip-in';
    let badgeText = 'FREE';
    if (slot.fault) {
      stateCls = 'is-fault';
      badgeCls = 'chip-warn';
      badgeText = 'FAULT';
    } else if (slot.occupied) {
      stateCls = 'is-occupied';
      badgeCls = 'chip-danger';
      badgeText = 'CAR';
    } else if (isGuided) {
      badgeCls = 'chip-blue';
      badgeText = 'GUIDE>';
    } else if (slot.reserved) {
      badgeCls = 'chip-warn';
      badgeText = 'WAIT';
    }

    tile.className = `slot-bay-tile ${stateCls}${isGuided ? ' is-guided' : ''}`;
    tile.title = `Click to toggle ${slot.slot_code} (${slot.detection_source}) manually`;

    let subText = '-';
    if (slot.detection_source === 'ultrasonic') {
      subText = slot.fault
        ? 'Sensor STUCK / ERR'
        : slot.distance_cm != null
          ? `${slot.distance_cm.toFixed(1)} cm`
          : 'Waiting ESP-NOW';
    } else {
      const parts = [];
      if (slot.yolo_conf != null) parts.push(`Y:${slot.yolo_conf.toFixed(2)}`);
      if (slot.diff_score != null) parts.push(`D:${slot.diff_score.toFixed(2)}`);
      if (slot.has_baseline) parts.push('Cal');
      subText = parts.length ? parts.join(' · ') : `Mode: ${slot.detect_mode}`;
    }

    tile.innerHTML = `
      <div class="slot-bay-top">
        <span class="slot-bay-code">${escapeHtml(slot.slot_code)}</span>
        <span class="chip ${badgeCls}">${badgeText}</span>
      </div>
      <div class="slot-bay-sub">${escapeHtml(subText)}</div>
    `;

    tile.addEventListener('click', async () => {
      if (!currentLotId) return;
      try {
        const nextOcc = !slot.occupied;
        const updated = await api(`/api/v1/parking-lots/${currentLotId}/slots/${slot.slot_code}`, {
          method: 'PUT',
          body: JSON.stringify({ occupied: nextOcc, fault: false })
        });
        renderSlotMap(updated);
        notify(`${slot.slot_code} set to ${nextOcc ? 'OCCUPIED' : 'FREE'}`, 'info');
      } catch (err) {
        notify(`Slot toggle failed: ${err.message}`, 'error');
      }
    });

    container.appendChild(tile);
  }
}

function renderSlotMap(data) {
  currentMapData = data;
  if (!data || !data.guidance) return;
  const g = data.guidance;
  const slots = data.slots || [];

  const guideLabel = g.is_full
    ? 'BAI DAY (0/8)'
    : `GUIDE -> ${g.recommended_slot}${g.turn_hint ? ` (${g.turn_hint})` : ''}`;
  setChip(els.slotGuideChip, guideLabel, g.is_full ? 'chip-danger' : 'chip-blue');
  setChip(
    els.slotGateOnlineChip,
    g.gate_node_online ? `Gate: ${g.gate_state}` : 'Gate: Offline',
    g.gate_node_online ? 'chip-in' : 'chip-neutral'
  );
  setChip(
    els.slotNodesOnlineChip,
    g.slots_node_online ? 'Zone A: Online' : 'Zone A: Offline',
    g.slots_node_online ? 'chip-in' : 'chip-neutral'
  );
  setChip(
    els.slotCoreiotChip,
    g.coreiot_connected ? 'CoreIOT: Connected' : 'CoreIOT: Off',
    g.coreiot_connected ? 'chip-in' : 'chip-neutral'
  );

  if (els.slotTelemetryLine) {
    els.slotTelemetryLine.textContent =
      `Lot #${data.lot_id} · Car free: ${g.free_car_slots}/${g.total_car_slots} ` +
      `(A:${g.zone_a_free}/${g.zone_a_total} · B:${g.zone_b_free}/${g.zone_b_total}) · ` +
      `Slot Cam: ${data.slot_camera_id ? `#${data.slot_camera_id}` : 'Unassigned'}`;
  }

  if (els.slotMetricEntryUs) {
    els.slotMetricEntryUs.textContent = `Entry US: ${g.entry_sensor ? 'CAR' : 'Clear'}${g.entry_dist_cm != null ? ` (${g.entry_dist_cm}cm)` : ''}`;
  }
  if (els.slotMetricExitUs) {
    els.slotMetricExitUs.textContent = `Exit US: ${g.exit_sensor ? 'CAR' : 'Clear'}${g.exit_dist_cm != null ? ` (${g.exit_dist_cm}cm)` : ''}`;
  }
  if (els.slotMetricRelay) {
    const chs = [g.relay_entry_on ? 'CH1' : null, g.relay_exit_on ? 'CH2' : null].filter(Boolean);
    els.slotMetricRelay.textContent = `Relay: ${chs.length ? chs.join('+') : 'Idle'}`;
  }
  if (els.slotMetricEspLoss) {
    els.slotMetricEspLoss.textContent = `ESP-NOW: ${g.espnow_rx} rx (${g.espnow_loss_pct}% loss)`;
  }
  if (els.slotMetricAiLatency) {
    els.slotMetricAiLatency.textContent = `Slot AI: ${g.ai_slot_latency_ms != null ? `${g.ai_slot_latency_ms}ms` : '-'}`;
  }
  if (els.slotMotoLabel) {
    els.slotMotoLabel.textContent = `Moto: ${g.moto_occupied}/${g.moto_capacity}`;
  }
  if (els.slotZoneACount) {
    els.slotZoneACount.textContent = `${g.zone_a_free}/${g.zone_a_total} free`;
    els.slotZoneACount.className = `chip mono ${g.zone_a_free > 0 ? 'chip-in' : 'chip-danger'}`;
  }
  if (els.slotZoneBCount) {
    els.slotZoneBCount.textContent = `${g.zone_b_free}/${g.zone_b_total} free`;
    els.slotZoneBCount.className = `chip mono ${g.zone_b_free > 0 ? 'chip-in' : 'chip-danger'}`;
  }

  const zoneA = slots.filter((s) => s.detection_source === 'ultrasonic');
  const zoneB = slots.filter((s) => s.detection_source === 'camera_ai');
  if (zoneB[0]?.detect_mode && els.slotDetectModeSelect) {
    els.slotDetectModeSelect.value = zoneB[0].detect_mode;
  }

  renderBayGrid(els.slotGridZoneA, zoneA, g.recommended_slot);
  renderBayGrid(els.slotGridZoneB, zoneB, g.recommended_slot);
}

async function fetchPreviewBlobUrl(lotId) {
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`${API_BASE}/api/v1/parking-lots/${lotId}/slots/preview.jpg?_ts=${Date.now()}`, {
    headers,
    cache: 'no-store'
  });
  if (!res.ok) return null;
  const blob = await res.blob();
  return URL.createObjectURL(blob);
}

async function refreshPreviewImage(lotId, slotCameraId) {
  if (!els.slotCamPreviewImg || !els.slotCamPreviewEmpty) return;
  if (!slotCameraId) {
    els.slotCamPreviewImg.classList.remove('is-ready');
    els.slotCamPreviewEmpty.style.display = 'block';
    els.slotCamPreviewEmpty.textContent = 'Assign Slot Camera (B1-B4) in Lot Edit to preview';
    return;
  }
  if (previewBusy || (Date.now() - lastPreviewFetchAt) < 1500) return;
  previewBusy = true;
  lastPreviewFetchAt = Date.now();
  try {
    const nextUrl = await fetchPreviewBlobUrl(lotId);
    if (!nextUrl) {
      els.slotCamPreviewImg.classList.remove('is-ready');
      els.slotCamPreviewEmpty.style.display = 'block';
      els.slotCamPreviewEmpty.textContent = 'Waiting for Slot Camera frame...';
      return;
    }
    if (previewBlobUrl) URL.revokeObjectURL(previewBlobUrl);
    previewBlobUrl = nextUrl;
    els.slotCamPreviewImg.src = nextUrl;
    els.slotCamPreviewImg.classList.add('is-ready');
    els.slotCamPreviewEmpty.style.display = 'none';
  } catch {
    // keep existing preview frame if transient fetch fails
  } finally {
    previewBusy = false;
  }
}

export async function refreshSlotsMap(lotId) {
  if (!lotId) return;
  currentLotId = Number(lotId);
  try {
    const data = await api(`/api/v1/parking-lots/${currentLotId}/slots`);
    renderSlotMap(data);
    refreshPreviewImage(currentLotId, data.slot_camera_id);
  } catch {
    // ignored on background polls
  }
}

// ---- Interactive 4-Corner Polygon Editor (#slotRoiModal) ----
function redrawRoiCanvas() {
  const canvas = els.slotRoiCanvas;
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  if (roiBgImage) {
    ctx.drawImage(roiBgImage, 0, 0, w, h);
  } else {
    ctx.fillStyle = '#0f172a';
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = '#1e293b';
    ctx.lineWidth = 1;
    for (let x = 0; x < w; x += 64) {
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
    }
    for (let y = 0; y < h; y += 64) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }
    ctx.fillStyle = '#94a3b8';
    ctx.font = '14px sans-serif';
    ctx.fillText('No live camera frame yet — click Scan B1-B4 or Reload Frame once camera streams', 24, 32);
  }

  for (const code of ['B1', 'B2', 'B3', 'B4']) {
    const pts = roiPolygons[code] || [];
    const active = code === roiActiveSlot;
    if (!pts.length) continue;

    ctx.save();
    ctx.strokeStyle = active ? '#38bdf8' : '#22c55e';
    ctx.fillStyle = active ? 'rgba(56, 189, 248, 0.22)' : 'rgba(34, 197, 94, 0.14)';
    ctx.lineWidth = active ? 3 : 2;
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const px = p[0] * w;
      const py = p[1] * h;
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    if (pts.length >= 3) ctx.closePath();
    ctx.fill();
    ctx.stroke();

    pts.forEach((p, idx) => {
      const px = p[0] * w;
      const py = p[1] * h;
      ctx.fillStyle = active ? '#0284c7' : '#16a34a';
      ctx.beginPath();
      ctx.arc(px, py, active ? 5 : 4, 0, Math.PI * 2);
      ctx.fill();
      if (idx === 0) {
        ctx.font = 'bold 14px monospace';
        ctx.fillStyle = '#ffffff';
        ctx.fillText(code, px + 8, py + 16);
      }
    });
    ctx.restore();
  }

  const ptsCount = (roiPolygons[roiActiveSlot] || []).length;
  if (els.slotRoiClearCurrentBtn) {
    els.slotRoiClearCurrentBtn.textContent = `Redraw ${roiActiveSlot} (${ptsCount}/4 pts)`;
  }
}

async function loadRoiBackgroundFrame() {
  roiBgImage = null;
  if (!currentLotId) {
    redrawRoiCanvas();
    return;
  }
  try {
    const url = await fetchPreviewBlobUrl(currentLotId);
    if (!url) {
      redrawRoiCanvas();
      return;
    }
    const img = new Image();
    img.onload = () => {
      roiBgImage = img;
      if (els.slotRoiCanvas && img.naturalWidth && img.naturalHeight) {
        els.slotRoiCanvas.width = img.naturalWidth;
        els.slotRoiCanvas.height = img.naturalHeight;
      }
      redrawRoiCanvas();
      URL.revokeObjectURL(url);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      redrawRoiCanvas();
    };
    img.src = url;
  } catch {
    redrawRoiCanvas();
  }
}

function selectRoiSlotTab(code) {
  roiActiveSlot = code;
  for (const btn of els.slotRoiTabs || []) {
    btn.classList.toggle('is-active', btn.dataset.roiSlot === code);
  }
  redrawRoiCanvas();
}

function openRoiModal() {
  if (!currentLotId) {
    notify('Select an active parking lot first', 'warn');
    return;
  }
  roiPolygons = structuredClone(DEFAULT_POLYGONS);
  for (const slot of currentMapData?.slots || []) {
    if (DEFAULT_POLYGONS[slot.slot_code] && Array.isArray(slot.polygon) && slot.polygon.length >= 3) {
      roiPolygons[slot.slot_code] = slot.polygon.map((p) => [Number(p[0]), Number(p[1])]);
    }
  }
  selectRoiSlotTab('B1');
  els.slotRoiModal?.classList.remove('is-hidden');
  loadRoiBackgroundFrame();
}

function closeRoiModal() {
  els.slotRoiModal?.classList.add('is-hidden');
}

export function initSlots() {
  els.slotMotoIncBtn?.addEventListener('click', async () => {
    if (!currentLotId) return;
    try {
      await api(`/api/v1/parking-lots/${currentLotId}/moto-counter`, {
        method: 'POST',
        body: JSON.stringify({ delta: 1 })
      });
      await refreshSlotsMap(currentLotId);
    } catch (err) {
      notify(`Moto update failed: ${err.message}`, 'error');
    }
  });

  els.slotMotoDecBtn?.addEventListener('click', async () => {
    if (!currentLotId) return;
    try {
      await api(`/api/v1/parking-lots/${currentLotId}/moto-counter`, {
        method: 'POST',
        body: JSON.stringify({ delta: -1 })
      });
      await refreshSlotsMap(currentLotId);
    } catch (err) {
      notify(`Moto update failed: ${err.message}`, 'error');
    }
  });

  els.slotDetectModeSelect?.addEventListener('change', async () => {
    if (!currentLotId) return;
    try {
      const updated = await api(`/api/v1/parking-lots/${currentLotId}/slots/mode`, {
        method: 'PUT',
        body: JSON.stringify({ detect_mode: els.slotDetectModeSelect.value })
      });
      renderSlotMap(updated);
      notify(`Slot AI mode set to ${els.slotDetectModeSelect.value}`, 'success');
    } catch (err) {
      notify(`Failed to change AI mode: ${err.message}`, 'error');
    }
  });

  els.slotCalibrateBtn?.addEventListener('click', async () => {
    if (!currentLotId) return;
    try {
      const res = await withButtonBusy(els.slotCalibrateBtn, 'Calibrating…', () =>
        api(`/api/v1/parking-lots/${currentLotId}/slots/calibrate`, { method: 'POST' })
      );
      if (res?.map) renderSlotMap(res.map);
      lastPreviewFetchAt = 0;
      await refreshPreviewImage(currentLotId, res?.map?.slot_camera_id);
      notify(res?.message || 'Empty slot baseline calibrated', 'success');
    } catch (err) {
      notify(`Calibrate failed: ${err.message}`, 'error');
    }
  });

  els.slotScanNowBtn?.addEventListener('click', async () => {
    if (!currentLotId) return;
    try {
      const updated = await withButtonBusy(els.slotScanNowBtn, 'Scanning…', () =>
        api(`/api/v1/parking-lots/${currentLotId}/slots/scan-now`, { method: 'POST' })
      );
      renderSlotMap(updated);
      lastPreviewFetchAt = 0;
      await refreshPreviewImage(currentLotId, updated?.slot_camera_id);
      notify(`Scanned B1-B4 in ${updated?.guidance?.ai_slot_latency_ms ?? '-'} ms`, 'success');
    } catch (err) {
      notify(`Scan failed: ${err.message}`, 'error');
    }
  });

  els.slotEditRoiBtn?.addEventListener('click', openRoiModal);
  els.slotRoiCloseBtn?.addEventListener('click', closeRoiModal);
  els.slotRoiCancelBtn?.addEventListener('click', closeRoiModal);
  els.slotRoiModal?.addEventListener('click', (ev) => {
    if (ev.target === els.slotRoiModal) closeRoiModal();
  });

  for (const btn of els.slotRoiTabs || []) {
    btn.addEventListener('click', () => selectRoiSlotTab(btn.dataset.roiSlot));
  }

  els.slotRoiClearCurrentBtn?.addEventListener('click', () => {
    roiPolygons[roiActiveSlot] = [];
    redrawRoiCanvas();
  });

  els.slotRoiPreset1x4Btn?.addEventListener('click', () => {
    roiPolygons = structuredClone(PRESET_1X4_REVERSED);
    redrawRoiCanvas();
  });

  els.slotRoiResetGridBtn?.addEventListener('click', () => {
    roiPolygons = structuredClone(PRESET_2X2);
    redrawRoiCanvas();
  });

  els.slotRoiReloadFrameBtn?.addEventListener('click', () => {
    lastPreviewFetchAt = 0;
    loadRoiBackgroundFrame();
  });

  els.slotRoiCanvas?.addEventListener('click', (ev) => {
    const rect = els.slotRoiCanvas.getBoundingClientRect();
    const xNorm = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
    const yNorm = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
    const pts = roiPolygons[roiActiveSlot] || [];
    if (pts.length >= 4) {
      roiPolygons[roiActiveSlot] = [[xNorm, yNorm]];
    } else {
      pts.push([xNorm, yNorm]);
      roiPolygons[roiActiveSlot] = pts;
    }
    redrawRoiCanvas();
  });

  els.slotRoiSaveBtn?.addEventListener('click', async () => {
    if (!currentLotId) return;
    const items = [];
    for (const code of ['B1', 'B2', 'B3', 'B4']) {
      const pts = roiPolygons[code] || [];
      if (pts.length < 3) {
        notify(`Slot ${code} needs at least 3 points (currently ${pts.length})`, 'warn');
        selectRoiSlotTab(code);
        return;
      }
      items.push({ slot_code: code, polygon: pts });
    }
    try {
      const updated = await withButtonBusy(els.slotRoiSaveBtn, 'Saving…', () =>
        api(`/api/v1/parking-lots/${currentLotId}/slots/polygons`, {
          method: 'PUT',
          body: JSON.stringify({ items })
        })
      );
      renderSlotMap(updated);
      closeRoiModal();
      notify('Saved B1-B4 polygons', 'success');
    } catch (err) {
      notify(`Save polygons failed: ${err.message}`, 'error');
    }
  });
}
