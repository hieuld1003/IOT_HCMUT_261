// AI Lab -> Slot AI: Isolated sandbox tester (Single Image + Live Camera + Canvas Polygon Draw)
import { api, wsCameraUrlAsync } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import { escapeHtml, notify, withButtonBusy } from '../ui.js';

const STORAGE_POLYS_KEY = 'scp_ai_lab_slot_polygons_v2';
const STORAGE_BASELINES_KEY = 'scp_ai_lab_slot_baselines_v2';
const SLOT_CODES = ['B4', 'B3', 'B2', 'B1'];
const POLL_INTERVAL_MS = 800;

// Default 1x4 reversed B4 -> B1 left-to-right because the overhead cam is mounted opposite to front view
const PRESET_1X4 = {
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

function loadJsonStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : structuredClone(fallback);
  } catch {
    return structuredClone(fallback);
  }
}

function saveJsonStorage(key, val) {
  try {
    if (val == null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(val));
  } catch {
    // ignore quota errors
  }
}

const labState = {
  polygons: loadJsonStorage(STORAGE_POLYS_KEY, PRESET_1X4),
  baselines: loadJsonStorage(STORAGE_BASELINES_KEY, null),
  activeSlot: 'B4',
  drawMode: false,

  imageFile: null,
  imageBitmap: null,
  imageResult: null,
  imageSeq: 0,

  ws: null,
  polling: false,
  pollTimer: null,
  animFrame: null,
  pendingFrame: null,
  decoding: false,
  liveResult: null,
  liveBitmap: null
};

function updateBaselineUi() {
  const count = labState.baselines
    ? SLOT_CODES.filter((c) => Boolean(labState.baselines[c])).length
    : 0;
  if (els.aiSlotBaselineChip) {
    if (count > 0) {
      els.aiSlotBaselineChip.textContent = `Baseline Ready (${count}/4)`;
      els.aiSlotBaselineChip.className = 'chip chip-in';
    } else {
      els.aiSlotBaselineChip.textContent = 'No Empty Baseline';
      els.aiSlotBaselineChip.className = 'chip chip-neutral';
    }
  }
}

function updateDrawUi() {
  const pts = labState.polygons[labState.activeSlot] || [];
  if (els.aiSlotDrawModeBtn) {
    els.aiSlotDrawModeBtn.textContent = `Draw on Canvas: ${labState.drawMode ? 'On' : 'Off'}`;
    els.aiSlotDrawModeBtn.classList.toggle('is-active', labState.drawMode);
  }
  if (els.aiSlotClearPolyBtn) {
    els.aiSlotClearPolyBtn.textContent = `Clear ${labState.activeSlot}`;
  }
  for (const btn of els.aiSlotRoiTabs || []) {
    btn.classList.toggle('is-active', btn.dataset.labSlot === labState.activeSlot);
  }
  if (els.aiSlotDrawHint) {
    els.aiSlotDrawHint.textContent = labState.drawMode
      ? `Click 4 corners on Image/Live canvas for ${labState.activeSlot} (${pts.length}/4 pts)`
      : 'Use presets or turn Draw On to trace custom bays';
  }
  els.aiSlotImageCanvas?.classList.toggle('is-drawing', labState.drawMode);
  els.aiSlotLiveCanvas?.classList.toggle('is-drawing', labState.drawMode);
}

function setPolygons(nextPolys) {
  labState.polygons = structuredClone(nextPolys);
  saveJsonStorage(STORAGE_POLYS_KEY, labState.polygons);
  updateDrawUi();
}

function setBaselines(nextBase) {
  labState.baselines = nextBase ? structuredClone(nextBase) : null;
  saveJsonStorage(STORAGE_BASELINES_KEY, labState.baselines);
  updateBaselineUi();
}

function invalidateSlotBaseline(code) {
  if (!labState.baselines || !labState.baselines[code]) return;
  delete labState.baselines[code];
  const anyLeft = SLOT_CODES.some((c) => Boolean(labState.baselines[c]));
  setBaselines(anyLeft ? labState.baselines : null);
}

function drawPolygonOverlay(ctx, w, h, evalResult) {
  const lineW = Math.max(2, Math.round(w / 320));
  const fontSz = Math.max(12, Math.round(w / 52));
  const slotMap = Object.fromEntries((evalResult?.slots || []).map((s) => [s.slot_code, s]));

  // Draw any detected YOLO vehicles (useful if angled cam or real cars)
  for (const veh of evalResult?.yolo_vehicles || []) {
    if (!veh.box || veh.box.length !== 4) continue;
    const [x1, y1, x2, y2] = veh.box;
    ctx.save();
    ctx.strokeStyle = '#fbbf24';
    ctx.lineWidth = lineW;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
    ctx.setLineDash([]);
    ctx.font = `bold ${fontSz}px 'Calibri', 'Segoe UI', sans-serif`;
    const lbl = `${veh.label || 'Car'} ${Math.round((veh.conf || 0) * 100)}%`;
    const tw = ctx.measureText(lbl).width + 8;
    const ty = Math.max(2, y1 - fontSz - 6);
    ctx.fillStyle = 'rgba(15, 23, 42, 0.86)';
    ctx.fillRect(x1, ty, tw, fontSz + 6);
    ctx.fillStyle = '#fbbf24';
    ctx.fillText(lbl, x1 + 4, ty + fontSz + 1);
    ctx.restore();
  }

  for (const code of SLOT_CODES) {
    const pts = labState.polygons[code] || [];
    if (!pts.length) continue;
    const slotRes = slotMap[code];
    const isDrawingTarget = labState.drawMode && code === labState.activeSlot;

    let stroke = '#22c55e';
    let fill = 'rgba(34, 197, 94, 0.14)';
    if (isDrawingTarget) {
      stroke = '#38bdf8';
      fill = 'rgba(56, 189, 248, 0.22)';
    } else if (slotRes?.occupied) {
      stroke = '#ef4444';
      fill = 'rgba(239, 68, 68, 0.20)';
    }

    ctx.save();
    ctx.strokeStyle = stroke;
    ctx.fillStyle = fill;
    ctx.lineWidth = isDrawingTarget ? lineW + 1.5 : lineW;
    if (isDrawingTarget) ctx.setLineDash([7, 4]);
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const px = p[0] * w;
      const py = p[1] * h;
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    if (pts.length >= 3) ctx.closePath();
    if (pts.length >= 3) ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);

    if (labState.drawMode) {
      for (const p of pts) {
        ctx.fillStyle = isDrawingTarget ? '#0284c7' : stroke;
        ctx.beginPath();
        ctx.arc(p[0] * w, p[1] * h, isDrawingTarget ? 5 : 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    const p0 = pts[0];
    const tx = Math.max(4, Math.min(w - 130, p0[0] * w + 4));
    const ty = Math.max(fontSz + 8, p0[1] * h + fontSz + 6);
    let label = code;
    if (slotRes) {
      const stateTxt = slotRes.occupied ? 'CAR' : 'FREE';
      const parts = [`${code} [${stateTxt}]`];
      if (slotRes.diff_score != null) parts.push(`D:${slotRes.diff_score.toFixed(2)}`);
      if (slotRes.yolo_conf > 0) parts.push(`Y:${slotRes.yolo_conf.toFixed(2)}`);
      label = parts.join(' ');
    } else if (labState.drawMode) {
      label = `${code} (${pts.length}/4)`;
    }

    ctx.font = `bold ${fontSz}px 'Cascadia Mono', 'Consolas', monospace`;
    const bw = ctx.measureText(label).width + 10;
    const bh = fontSz + 8;
    ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
    ctx.fillRect(tx - 2, ty - fontSz - 3, bw, bh);
    ctx.fillStyle = stroke;
    ctx.fillText(label, tx + 3, ty);
    ctx.restore();
  }
}

function polyCenterX(poly) {
  if (!Array.isArray(poly) || !poly.length) return 1.0;
  return poly.reduce((acc, p) => acc + Number(p[0] || 0), 0) / poly.length;
}

function renderSlotTiles(containerEl, slots) {
  if (!containerEl) return;
  containerEl.innerHTML = '';
  const baseList = slots && slots.length
    ? [...slots]
    : SLOT_CODES.map((c) => ({ slot_code: c, occupied: false, yolo_conf: 0, diff_score: null, pending: true }));
  const list = baseList.sort((a, b) => polyCenterX(labState.polygons[a.slot_code]) - polyCenterX(labState.polygons[b.slot_code]));

  for (const s of list) {
    const tile = document.createElement('button');
    tile.type = 'button';
    const isActiveDraw = labState.drawMode && labState.activeSlot === s.slot_code;
    const cls = s.pending ? '' : (s.occupied ? 'is-occupied' : 'is-free');
    tile.className = `slot-bay-tile ${cls}${isActiveDraw ? ' is-guided' : ''}`;
    tile.title = `Select ${s.slot_code} polygon for editing`;

    const badgeCls = s.pending ? 'chip-neutral' : (s.occupied ? 'chip-danger' : 'chip-in');
    const badgeTxt = s.pending ? '--' : (s.occupied ? 'CAR' : 'FREE');
    const subParts = [];
    if (s.diff_score != null) subParts.push(`D:${s.diff_score.toFixed(3)}`);
    else subParts.push('D:--');
    subParts.push(`Y:${Number(s.yolo_conf || 0).toFixed(2)}`);
    if (s.has_baseline) subParts.push('Cal');

    tile.innerHTML = `
      <div class="slot-bay-top">
        <span class="slot-bay-code">${escapeHtml(s.slot_code)}</span>
        <span class="chip ${badgeCls}">${badgeTxt}</span>
      </div>
      <div class="slot-bay-sub">${escapeHtml(subParts.join(' · '))}</div>
    `;
    tile.addEventListener('click', () => {
      labState.activeSlot = s.slot_code;
      updateDrawUi();
      redrawImageCanvas();
      redrawLiveCanvas();
    });
    containerEl.appendChild(tile);
  }
}

function redrawImageCanvas() {
  const canvas = els.aiSlotImageCanvas;
  const bmp = labState.imageBitmap;
  if (!canvas || !bmp) return;
  if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
    canvas.width = bmp.width;
    canvas.height = bmp.height;
  }
  const ctx = canvas.getContext('2d');
  if (els.aiSlotImageSimulateBlur?.checked) {
    ctx.save();
    ctx.filter = 'blur(3.5px) brightness(0.82)';
    ctx.drawImage(bmp, 0, 0);
    ctx.restore();
  } else {
    ctx.drawImage(bmp, 0, 0);
  }
  drawPolygonOverlay(ctx, bmp.width, bmp.height, labState.imageResult);
}

function redrawLiveCanvas() {
  const canvas = els.aiSlotLiveCanvas;
  const bmp = labState.liveBitmap;
  if (!canvas || !bmp) return;
  if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
    canvas.width = bmp.width;
    canvas.height = bmp.height;
  }
  const ctx = canvas.getContext('2d');
  ctx.drawImage(bmp, 0, 0);
  drawPolygonOverlay(ctx, bmp.width, bmp.height, labState.liveResult);
}

function renderImageResultUi(result, file) {
  labState.imageResult = result;
  redrawImageCanvas();

  const fileName = file?.name || 'Clipboard image';
  const kb = file?.size ? ` · ${(file.size / 1024).toFixed(1)} KB` : '';
  const blurTag = els.aiSlotImageSimulateBlur?.checked ? ' · [Blur]' : '';
  if (els.aiSlotImageMeta) {
    els.aiSlotImageMeta.textContent = `${fileName} · ${result.width}×${result.height}px${kb}${blurTag}`;
  }

  const slots = result.slots || [];
  const freeCount = slots.filter((s) => !s.occupied).length;
  if (els.aiSlotImageSummary) {
    const tone = freeCount === 0 ? 'chip-danger' : 'chip-in';
    els.aiSlotImageSummary.innerHTML = `
      <span class="chip ${tone}">${freeCount}/${slots.length} FREE</span>
      <span class="muted mono" style="font-size:0.82rem;">${result.latency_ms}ms · ${escapeHtml(result.detect_mode)} (thr=${result.diff_threshold})</span>
    `;
  }
  renderSlotTiles(els.aiSlotImageGrid, slots);
  if (els.aiSlotImageCalibrateBtn) els.aiSlotImageCalibrateBtn.disabled = false;
  if (els.aiSlotImageResultWrap) els.aiSlotImageResultWrap.style.display = 'block';
}

async function runSlotImageAnalysis({ calibrateEmpty = false } = {}) {
  const file = labState.imageFile;
  if (!file) return;

  const seq = ++labState.imageSeq;
  const detectMode = els.aiSlotDetectMode?.value || 'auto';
  const simulateBlur = Boolean(els.aiSlotImageSimulateBlur?.checked);

  if (els.aiSlotImageDropzone) els.aiSlotImageDropzone.style.display = 'none';
  if (!labState.imageBitmap && els.aiSlotImageResultWrap) els.aiSlotImageResultWrap.style.display = 'none';
  if (els.aiSlotImageLoading) els.aiSlotImageLoading.style.display = 'flex';

  try {
    const form = new FormData();
    form.append('file', file);
    form.append('detect_mode', detectMode);
    form.append('calibrate_empty', String(Boolean(calibrateEmpty)));
    form.append('polygons_json', JSON.stringify(labState.polygons));
    if (!calibrateEmpty && labState.baselines) {
      form.append('baselines_json', JSON.stringify(labState.baselines));
    }
    form.append('simulate_blur', String(simulateBlur));

    const result = await api('/api/v1/ai/slot-test-image', {
      method: 'POST',
      body: form,
      timeoutMs: 25000
    });
    if (seq !== labState.imageSeq) return;

    if (calibrateEmpty && result.baselines) {
      setBaselines(result.baselines);
      notify('Sandbox empty baseline calibrated from this image', 'success');
    }

    if (!labState.imageBitmap) {
      const bmp = await createImageBitmap(file);
      if (seq !== labState.imageSeq) {
        try { bmp.close(); } catch (_) {}
        return;
      }
      labState.imageBitmap = bmp;
    }
    renderImageResultUi(result, file);
  } catch (err) {
    if (seq !== labState.imageSeq) return;
    notify(`Slot image test failed: ${err.message}`, 'error');
    if (!labState.imageBitmap) resetSlotImageTester();
  } finally {
    if (seq === labState.imageSeq && els.aiSlotImageLoading) {
      els.aiSlotImageLoading.style.display = 'none';
    }
  }
}

export async function handleSlotLabImageFile(file) {
  if (!file) return;
  const valid = (file.type && file.type.startsWith('image/')) || /\.(jpe?g|png|webp|gif|bmp)$/i.test(file.name || '');
  if (!valid) {
    notify('Select a valid image file (JPG, PNG, WebP)', 'warn');
    return;
  }
  if (labState.imageBitmap) {
    try { labState.imageBitmap.close(); } catch (_) {}
    labState.imageBitmap = null;
  }
  labState.imageFile = file;
  labState.imageResult = null;
  await runSlotImageAnalysis({ calibrateEmpty: false });
}

function resetSlotImageTester() {
  labState.imageSeq += 1;
  labState.imageFile = null;
  labState.imageResult = null;
  if (labState.imageBitmap) {
    try { labState.imageBitmap.close(); } catch (_) {}
    labState.imageBitmap = null;
  }
  if (els.aiSlotImageResultWrap) els.aiSlotImageResultWrap.style.display = 'none';
  if (els.aiSlotImageLoading) els.aiSlotImageLoading.style.display = 'none';
  if (els.aiSlotImageDropzone) els.aiSlotImageDropzone.style.display = 'block';
  if (els.aiSlotImageFileInput) els.aiSlotImageFileInput.value = '';
  if (els.aiSlotImageCalibrateBtn) els.aiSlotImageCalibrateBtn.disabled = true;
  if (els.aiSlotImageGrid) els.aiSlotImageGrid.innerHTML = '';
  if (els.aiSlotImageSummary) els.aiSlotImageSummary.textContent = '-';
  if (els.aiSlotImageCanvas) {
    const ctx = els.aiSlotImageCanvas.getContext('2d');
    ctx.clearRect(0, 0, els.aiSlotImageCanvas.width, els.aiSlotImageCanvas.height);
  }
}

// ---- Live Camera Slot Test ----
function setSlotLiveUiRunning(running) {
  if (els.aiSlotLiveStartBtn) els.aiSlotLiveStartBtn.disabled = running || !appState.cameras.length;
  if (els.aiSlotLiveStopBtn) els.aiSlotLiveStopBtn.disabled = !running;
  if (els.aiSlotLiveCalibrateBtn) els.aiSlotLiveCalibrateBtn.disabled = !running;
  if (els.aiSlotCameraSelect) els.aiSlotCameraSelect.disabled = running;
  if (els.aiSlotLiveCanvas) els.aiSlotLiveCanvas.style.display = running ? 'block' : 'none';
  if (els.aiSlotLivePlaceholder) els.aiSlotLivePlaceholder.style.display = running ? 'none' : 'block';
}

function consumeSlotLiveFrame() {
  if (labState.decoding) return;
  labState.decoding = true;
  const frame = labState.pendingFrame;
  labState.pendingFrame = null;
  if (!frame) {
    labState.decoding = false;
    return;
  }
  const blob = new Blob([frame], { type: 'image/jpeg' });
  createImageBitmap(blob)
    .then((bmp) => {
      if (labState.liveBitmap) {
        try { labState.liveBitmap.close(); } catch (_) {}
      }
      labState.liveBitmap = bmp;
      redrawLiveCanvas();
    })
    .catch(() => {})
    .finally(() => {
      labState.decoding = false;
      if (labState.pendingFrame) {
        if (labState.animFrame) cancelAnimationFrame(labState.animFrame);
        labState.animFrame = requestAnimationFrame(consumeSlotLiveFrame);
      }
    });
}

async function pollSlotLive(cameraId) {
  try {
    const result = await api('/api/v1/ai/slot-test-camera', {
      method: 'POST',
      body: JSON.stringify({
        camera_id: cameraId,
        detect_mode: els.aiSlotDetectMode?.value || 'auto',
        polygons: labState.polygons,
        baselines: labState.baselines
      })
    });
    labState.liveResult = result;
    if (!result.frame_available) {
      if (els.aiSlotLiveStatus) els.aiSlotLiveStatus.textContent = 'Running — waiting for camera frame…';
      return;
    }
    renderSlotTiles(els.aiSlotLiveGrid, result.slots);
    redrawLiveCanvas();
    const freeCount = (result.slots || []).filter((s) => !s.occupied).length;
    if (els.aiSlotLiveStatus) {
      const baseTxt = labState.baselines ? 'Baseline Calibrated' : 'No Baseline (YOLO only)';
      els.aiSlotLiveStatus.textContent = `Running · Free ${freeCount}/${result.slots.length} · ${result.latency_ms}ms · ${baseTxt}`;
    }
  } catch (err) {
    if (els.aiSlotLiveStatus) els.aiSlotLiveStatus.textContent = `Slot AI error: ${err.message}`;
  }
}

async function pollSlotLoop(cameraId) {
  if (!labState.polling) return;
  await pollSlotLive(cameraId);
  if (!labState.polling) return;
  labState.pollTimer = setTimeout(() => pollSlotLoop(cameraId), POLL_INTERVAL_MS);
}

async function startSlotLiveTest() {
  if (labState.ws || labState.polling) return;
  const cameraId = Number(els.aiSlotCameraSelect?.value || 0);
  if (!cameraId) {
    notify('Select a camera first', 'warn');
    return;
  }
  labState.liveResult = null;
  labState.polling = true;
  setSlotLiveUiRunning(true);
  renderSlotTiles(els.aiSlotLiveGrid, []);
  if (els.aiSlotLiveStatus) els.aiSlotLiveStatus.textContent = 'Connecting camera…';

  let url;
  try {
    url = await wsCameraUrlAsync(cameraId);
  } catch (err) {
    stopSlotLabLiveTest();
    notify(`Stream auth failed: ${err.message}`, 'error');
    return;
  }
  if (!labState.polling) return;

  const ws = new WebSocket(url);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (ev) => {
    labState.pendingFrame = ev.data;
    consumeSlotLiveFrame();
  };
  ws.onclose = () => {
    if (labState.ws === ws && els.aiSlotLiveStatus) {
      els.aiSlotLiveStatus.textContent = 'Camera stream disconnected';
    }
  };
  ws.onerror = () => {};
  labState.ws = ws;

  pollSlotLoop(cameraId);
}

export function stopSlotLabLiveTest() {
  labState.polling = false;
  if (labState.pollTimer) {
    clearTimeout(labState.pollTimer);
    labState.pollTimer = null;
  }
  if (labState.ws) {
    labState.ws.onmessage = null;
    labState.ws.onclose = null;
    labState.ws.onerror = null;
    labState.ws.close();
    labState.ws = null;
  }
  if (labState.animFrame) {
    cancelAnimationFrame(labState.animFrame);
    labState.animFrame = null;
  }
  labState.pendingFrame = null;
  labState.decoding = false;
  labState.liveResult = null;
  if (labState.liveBitmap) {
    try { labState.liveBitmap.close(); } catch (_) {}
    labState.liveBitmap = null;
  }
  if (els.aiSlotLiveCanvas) {
    const ctx = els.aiSlotLiveCanvas.getContext('2d');
    ctx.clearRect(0, 0, els.aiSlotLiveCanvas.width, els.aiSlotLiveCanvas.height);
  }
  if (els.aiSlotLiveStatus) els.aiSlotLiveStatus.textContent = '';
  setSlotLiveUiRunning(false);
}

async function calibrateFromLiveCamera() {
  const cameraId = Number(els.aiSlotCameraSelect?.value || 0);
  if (!cameraId) return;
  try {
    const res = await withButtonBusy(els.aiSlotLiveCalibrateBtn, 'Calibrating…', () =>
      api('/api/v1/ai/slot-calibrate-camera', {
        method: 'POST',
        body: JSON.stringify({
          camera_id: cameraId,
          detect_mode: els.aiSlotDetectMode?.value || 'auto',
          polygons: labState.polygons
        })
      })
    );
    if (res?.baselines) {
      setBaselines(res.baselines);
    }
    labState.liveResult = res;
    renderSlotTiles(els.aiSlotLiveGrid, res.slots);
    redrawLiveCanvas();
    notify('Sandbox empty baseline calibrated from live camera', 'success');
  } catch (err) {
    notify(`Live calibrate failed: ${err.message}`, 'error');
  }
}

export function renderSlotLabCameraOptions() {
  const el = els.aiSlotCameraSelect;
  if (!el) return;
  const prev = el.value;
  el.innerHTML = '';
  if (!appState.cameras.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No cameras available';
    el.appendChild(opt);
    setSlotLiveUiRunning(labState.polling);
    return;
  }
  for (const cam of appState.cameras) {
    const opt = document.createElement('option');
    opt.value = String(cam.id);
    opt.textContent = `${cam.name} (#${cam.id})`;
    el.appendChild(opt);
  }

  const activeLotId = Number(els.liveLotSelect?.value || 0);
  const activeLot = (appState.parkingLots || []).find((l) => l.id === activeLotId) || appState.parkingLots?.[0];
  const preferredSlotCam = activeLot?.slot_camera_id;
  if (prev && appState.cameras.some((c) => String(c.id) === prev)) {
    el.value = prev;
  } else if (preferredSlotCam && appState.cameras.some((c) => c.id === preferredSlotCam)) {
    el.value = String(preferredSlotCam);
  } else {
    el.value = String(appState.cameras[appState.cameras.length - 1].id);
  }
  if (!labState.polling) setSlotLiveUiRunning(false);
}

function handleCanvasPolygonClick(canvasEl, ev, redrawFn) {
  if (!labState.drawMode || !canvasEl) return;
  const rect = canvasEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const cw = canvasEl.width || rect.width;
  const ch = canvasEl.height || rect.height;
  const scale = Math.min(rect.width / cw, rect.height / ch);
  const drawW = cw * scale;
  const drawH = ch * scale;
  const offX = (rect.width - drawW) * 0.5;
  const offY = (rect.height - drawH) * 0.5;
  const xNorm = Number(Math.max(0, Math.min(1, (ev.clientX - rect.left - offX) / drawW)).toFixed(4));
  const yNorm = Number(Math.max(0, Math.min(1, (ev.clientY - rect.top - offY) / drawH)).toFixed(4));

  const code = labState.activeSlot;
  const cur = Array.isArray(labState.polygons[code]) ? [...labState.polygons[code]] : [];
  const next = cur.length >= 4 ? [[xNorm, yNorm]] : [...cur, [xNorm, yNorm]];
  labState.polygons[code] = next;
  saveJsonStorage(STORAGE_POLYS_KEY, labState.polygons);
  if (next.length === 4) invalidateSlotBaseline(code);
  updateDrawUi();
  redrawFn();

  if (next.length === 4 && labState.imageFile) {
    runSlotImageAnalysis({ calibrateEmpty: false });
  }
}

async function importFromLiveLot() {
  const lotId = Number(els.liveLotSelect?.value || appState.parkingLots?.[0]?.id || 0);
  if (!lotId) {
    notify('No parking lot available to import from', 'warn');
    return;
  }
  try {
    const data = await withButtonBusy(els.aiSlotImportLotBtn, 'Importing…', () =>
      api(`/api/v1/parking-lots/${lotId}/slots`)
    );
    const nextPolys = structuredClone(labState.polygons);
    let imported = 0;
    for (const s of data?.slots || []) {
      if (SLOT_CODES.includes(s.slot_code) && Array.isArray(s.polygon) && s.polygon.length >= 3) {
        nextPolys[s.slot_code] = s.polygon.map((p) => [Number(p[0]), Number(p[1])]);
        imported += 1;
      }
    }
    if (imported > 0) setPolygons(nextPolys);
    if (data?.slot_camera_id && els.aiSlotCameraSelect && !labState.polling) {
      els.aiSlotCameraSelect.value = String(data.slot_camera_id);
    }
    redrawImageCanvas();
    redrawLiveCanvas();
    if (labState.imageFile) await runSlotImageAnalysis({ calibrateEmpty: false });
    notify(`Imported ${imported} polygon(s) from Lot #${lotId} (read-only copy)`, 'success');
  } catch (err) {
    notify(`Import failed: ${err.message}`, 'error');
  }
}

export function initSlotLab({ bindImageDropEvents }) {
  updateBaselineUi();
  updateDrawUi();
  renderSlotTiles(els.aiSlotLiveGrid, []);

  els.aiSlotDetectMode?.addEventListener('change', () => {
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
  });

  els.aiSlotPreset1x4Btn?.addEventListener('click', () => {
    setPolygons(PRESET_1X4);
    setBaselines(null);
    redrawImageCanvas();
    redrawLiveCanvas();
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
    notify('Applied 1×4 horizontal bay polygons', 'info');
  });

  els.aiSlotPreset2x2Btn?.addEventListener('click', () => {
    setPolygons(PRESET_2X2);
    setBaselines(null);
    redrawImageCanvas();
    redrawLiveCanvas();
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
    notify('Applied 2×2 grid bay polygons', 'info');
  });

  els.aiSlotFlipBtn?.addEventListener('click', () => {
    const p = labState.polygons;
    setPolygons({
      B1: p.B4 || PRESET_1X4.B1,
      B2: p.B3 || PRESET_1X4.B2,
      B3: p.B2 || PRESET_1X4.B3,
      B4: p.B1 || PRESET_1X4.B4
    });
    if (labState.baselines) {
      const b = labState.baselines;
      setBaselines({
        ...(b.B4 ? { B1: b.B4 } : {}),
        ...(b.B3 ? { B2: b.B3 } : {}),
        ...(b.B2 ? { B3: b.B2 } : {}),
        ...(b.B1 ? { B4: b.B1 } : {})
      });
    }
    redrawImageCanvas();
    redrawLiveCanvas();
    renderSlotTiles(els.aiSlotLiveGrid, labState.liveResult?.slots || []);
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
    notify('Flipped slot labels B1↔B4 & B2↔B3', 'info');
  });

  els.aiSlotImportLotBtn?.addEventListener('click', importFromLiveLot);

  els.aiSlotClearBaselineBtn?.addEventListener('click', () => {
    setBaselines(null);
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
    notify('Cleared sandbox empty baseline', 'info');
  });

  for (const btn of els.aiSlotRoiTabs || []) {
    btn.addEventListener('click', () => {
      labState.activeSlot = btn.dataset.labSlot || 'B1';
      updateDrawUi();
      redrawImageCanvas();
      redrawLiveCanvas();
    });
  }

  els.aiSlotDrawModeBtn?.addEventListener('click', () => {
    labState.drawMode = !labState.drawMode;
    updateDrawUi();
    redrawImageCanvas();
    redrawLiveCanvas();
  });

  els.aiSlotClearPolyBtn?.addEventListener('click', () => {
    labState.polygons[labState.activeSlot] = [];
    saveJsonStorage(STORAGE_POLYS_KEY, labState.polygons);
    invalidateSlotBaseline(labState.activeSlot);
    labState.drawMode = true;
    updateDrawUi();
    redrawImageCanvas();
    redrawLiveCanvas();
  });

  // Single image drop / file / calibrate / canvas click
  els.aiSlotImageBrowseBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    els.aiSlotImageFileInput?.click();
  });
  els.aiSlotImageDropzone?.addEventListener('click', () => els.aiSlotImageFileInput?.click());
  els.aiSlotImageFileInput?.addEventListener('change', () => {
    const file = els.aiSlotImageFileInput.files?.[0];
    els.aiSlotImageFileInput.value = '';
    if (file) handleSlotLabImageFile(file);
  });
  els.aiSlotImageResetBtn?.addEventListener('click', resetSlotImageTester);
  els.aiSlotImageSimulateBlur?.addEventListener('change', () => {
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: false });
  });
  els.aiSlotImageCalibrateBtn?.addEventListener('click', () => {
    if (labState.imageFile) runSlotImageAnalysis({ calibrateEmpty: true });
  });
  bindImageDropEvents(els.aiSlotImageDropzone, handleSlotLabImageFile);
  bindImageDropEvents(els.aiSlotImageResultWrap, handleSlotLabImageFile);
  els.aiSlotImageCanvas?.addEventListener('click', (ev) =>
    handleCanvasPolygonClick(els.aiSlotImageCanvas, ev, redrawImageCanvas)
  );

  // Live camera controls & canvas click
  els.aiSlotLiveStartBtn?.addEventListener('click', startSlotLiveTest);
  els.aiSlotLiveStopBtn?.addEventListener('click', stopSlotLabLiveTest);
  els.aiSlotLiveCalibrateBtn?.addEventListener('click', calibrateFromLiveCamera);
  els.aiSlotLiveCanvas?.addEventListener('click', (ev) =>
    handleCanvasPolygonClick(els.aiSlotLiveCanvas, ev, redrawLiveCanvas)
  );
}
