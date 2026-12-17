// AI Lab: 4-Cam Re-ID (default sticky verdict), Single-Image & Live Cam AI, and ONNX Models.
import { api, wsCameraUrlAsync } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import {
  escapeHtml,
  notify,
  withButtonBusy,
  translateVehicleType,
  translateVehicleColor
} from '../ui.js';
import {
  initSlotLab,
  handleSlotLabImageFile,
  renderSlotLabCameraOptions,
  stopSlotLabLiveTest
} from './ai-slot.js';

const FONT_MONO = "'Cascadia Mono', 'Consolas', ui-monospace, SFMono-Regular, monospace";

const MODEL_ROLES = {
  'LP_detector.onnx': 'License plate localization',
  'LP_ocr.onnx': 'License plate character OCR',
  'moto_paint_seg.onnx': 'Motorbike body paint segmentation',
  'vehicle_color_vcor.onnx': 'Vehicle paint color classifier (VCOR)',
  'vehicle_reid_0001.onnx': 'Vehicle appearance Re-ID embedding',
  'yolo11n-seg.onnx': 'Vehicle detection & segmentation (YOLO11)',
  'yolov8n.onnx': 'Vehicle detection (COCO)',
  'plate_detect.onnx': 'License plate localization',
  'plate_ocr.onnx': 'License plate character OCR',
  'osnet_x0_25_vehicle.onnx': 'Vehicle appearance Re-ID (OSNet)',
  'color_classifier.onnx': 'Paint color classification',
  'vehicle_type.onnx': 'Vehicle type classifier'
};

function isImageFile(file) {
  if (!file) return false;
  if (file.type && file.type.startsWith('image/')) return true;
  return /\.(jpe?g|png|webp|gif|bmp)$/i.test(file.name || '');
}

function extractClipboardImageFile(ev) {
  const cd = ev.clipboardData;
  if (!cd) return null;
  if (cd.items) {
    for (const item of cd.items) {
      if (item.kind === 'file' || (item.type && item.type.startsWith('image/'))) {
        const blob = item.getAsFile();
        if (blob && (item.type?.startsWith('image/') || isImageFile(blob))) return blob;
      }
    }
  }
  if (cd.files && cd.files.length > 0) {
    for (const file of cd.files) {
      if (isImageFile(file)) return file;
    }
  }
  return null;
}

function safeColorHex(hex, fallback = '#0284c7') {
  return typeof hex === 'string' && /^#[0-9a-fA-F]{3,8}$/.test(hex.trim()) ? hex.trim() : fallback;
}

function readableTextColorHex(hex, fallback = 'var(--text)') {
  const clean = safeColorHex(hex, '');
  if (clean.length !== 7) return fallback;
  const r = parseInt(clean.slice(1, 3), 16);
  const g = parseInt(clean.slice(3, 5), 16);
  const b = parseInt(clean.slice(5, 7), 16);
  const luma = 0.299 * r + 0.587 * g + 0.114 * b;
  const isDark = document.documentElement.dataset.theme === 'dark';
  if (isDark && luma < 85) return '#e2e8f0';
  if (!isDark && luma > 185) return '#334155';
  return clean;
}

function boxesNearlyEqual(boxA, boxB, tol = 14) {
  if (!boxA || !boxB || boxA.length !== 4 || boxB.length !== 4) return false;
  return (
    Math.abs(boxA[0] - boxB[0]) <= tol
    && Math.abs(boxA[1] - boxB[1]) <= tol
    && Math.abs(boxA[2] - boxB[2]) <= tol
    && Math.abs(boxA[3] - boxB[3]) <= tol
  );
}

function drawBoxWithTag(ctx, box, label, strokeColor, lineWidth, fontSize, dashed = false) {
  if (!box || box.length !== 4) return;
  const [x1, y1, x2, y2] = box;
  if (x2 <= x1 || y2 <= y1) return;

  ctx.save();
  ctx.strokeStyle = strokeColor;
  ctx.lineWidth = lineWidth;
  if (dashed) ctx.setLineDash([7, 5]);
  ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
  ctx.setLineDash([]);

  if (label) {
    ctx.font = `bold ${fontSize}px 'Calibri', 'Segoe UI', sans-serif`;
    const tw = ctx.measureText(label).width + 10;
    const th = fontSize + 8;
    const ty = y1 - th > 2 ? y1 - th : Math.min(ctx.canvas.height - th - 2, y1 + 2);
    ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
    ctx.fillRect(x1, ty, tw, th);
    ctx.fillStyle = strokeColor;
    ctx.fillText(label, x1 + 5, ty + fontSize);
  }
  ctx.restore();
}

function drawCornerSummaryBadge(ctx, width, result) {
  if (!result) return;
  const parts = [];
  if (result.vehicle_type) parts.push(translateVehicleType(result.vehicle_type));
  if (result.vehicle_color) {
    const primary = translateVehicleColor(result.vehicle_color);
    if (result.is_two_tone && result.secondary_color) {
      parts.push(`Two-tone: ${primary} & ${translateVehicleColor(result.secondary_color)}`);
    } else {
      parts.push(`${primary} (${Math.round((result.color_confidence || 0) * 100)}%)`);
    }
  }
  if (!parts.length) return;

  const badgeText = parts.join(' · ');
  const hex = safeColorHex(result.color_hex, '#38bdf8');
  ctx.save();
  const fontSize = Math.max(13, Math.round(width / 36));
  ctx.font = `bold ${fontSize}px 'Calibri', 'Segoe UI', sans-serif`;
  const tw = ctx.measureText(badgeText).width + 38;
  const bh = fontSize + 16;
  const pad = 10;
  ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
  if (ctx.roundRect) {
    ctx.beginPath();
    ctx.roundRect(pad, pad, tw, bh, 6);
    ctx.fill();
  } else {
    ctx.fillRect(pad, pad, tw, bh);
  }

  ctx.beginPath();
  ctx.arc(pad + 15, pad + bh / 2, 6, 0, 2 * Math.PI);
  ctx.fillStyle = hex;
  ctx.fill();
  ctx.strokeStyle = '#cbd5e1';
  ctx.lineWidth = 1.5;
  ctx.stroke();

  ctx.fillStyle = '#f8fafc';
  ctx.fillText(badgeText, pad + 27, pad + bh / 2 + fontSize / 3);
  ctx.restore();
}

function drawAiResultOverlays(ctx, width, result, opts = {}) {
  if (!result) return;
  const lineW = Math.max(2, Math.round(width / 280));
  const tagFont = Math.max(12, Math.round(width / 46));
  const plateFont = Math.max(13, Math.round(width / 36));

  if (result.vehicle_box && result.vehicle_box.length === 4) {
    const typeConf = result.vehicle_type_confidence != null
      ? ` (${Math.round(result.vehicle_type_confidence * 100)}%)`
      : '';
    const vTag = result.vehicle_type ? `${translateVehicleType(result.vehicle_type)}${typeConf}` : 'Vehicle';
    drawBoxWithTag(ctx, result.vehicle_box, vTag, '#34d399', lineW, tagFont, true);
  }

  const showRoi = result.roi_box && result.roi_box.length === 4 && (
    opts.alwaysShowRoi || !boxesNearlyEqual(result.vehicle_box, result.roi_box)
  );
  if (showRoi) {
    drawBoxWithTag(
      ctx,
      result.roi_box,
      opts.roiLabel || 'Color ROI',
      '#fbbf24',
      lineW,
      tagFont,
      true
    );
  }

  if (result.detections && result.detections.length) {
    for (const det of result.detections) {
      if (!det.box) continue;
      const label = det.confidence != null
        ? `${det.plate} (${Math.round(det.confidence * 100)}%)`
        : det.plate;
      drawBoxWithTag(ctx, det.box, label, '#38bdf8', Math.max(2, Math.round(width / 250)), plateFont, false);
    }
  }

  if (opts.showCornerBadge) {
    drawCornerSummaryBadge(ctx, width, result);
  }
}

function formatVehicleTypeHtml(result) {
  if (!result || !result.vehicle_type) {
    return '<span class="muted" style="font-weight:normal; font-size:0.86rem;">Not detected</span>';
  }
  const typeText = escapeHtml(translateVehicleType(result.vehicle_type));
  const confText = result.vehicle_type_confidence != null
    ? ` <small class="muted" style="font-weight:normal;">(${Math.round(result.vehicle_type_confidence * 100)}%)</small>`
    : '';
  return `<span class="chip chip-in">${typeText}</span>${confText}`;
}

function formatColorSummaryHtml(result) {
  if (!result || !result.vehicle_color) {
    return '<span class="muted" style="font-weight:normal; font-size:0.86rem;">Unknown</span>';
  }
  const hex = safeColorHex(result.color_hex);
  const textHex = readableTextColorHex(hex);
  const colorName = escapeHtml(translateVehicleColor(result.vehicle_color));
  const confPercent = Math.round((result.color_confidence || 0) * 100);
  let html = `
    <span style="display:inline-block; width:12px; height:12px; border-radius:50%; background:${hex}; border:1.5px solid #94a3b8; vertical-align:middle;"></span>
    <span style="color:${textHex}; font-weight:700;">${colorName}</span>
    <small class="muted" style="font-weight:normal;">(${confPercent}%)</small>
  `;
  if (result.is_two_tone && result.secondary_color) {
    const secHex = safeColorHex(result.secondary_hex, '#f59e0b');
    const secName = escapeHtml(translateVehicleColor(result.secondary_color));
    html += `
      <div style="font-size:0.8rem; color:var(--warn); margin-top:2px; width:100%; font-weight:600;">
        <span>Two-tone: </span>
        <span style="display:inline-block; width:9px; height:9px; border-radius:50%; background:${secHex}; border:1px solid #94a3b8; vertical-align:middle;"></span>
        <b>${secName}</b>
      </div>
    `;
  }
  if (result.occlusion_ratio != null && Number(result.occlusion_ratio) >= 0.45) {
    const occPct = Math.round(Number(result.occlusion_ratio) * 100);
    html += `<div style="font-size:0.78rem; color:var(--muted); margin-top:2px; width:100%;">Occlusion: <b>${occPct}%</b></div>`;
  }
  return html;
}

function renderColorBreakdownBars(containerEl, result) {
  if (!containerEl) return;
  containerEl.innerHTML = '';
  if (!result || !result.color_breakdown || !result.color_breakdown.length) return;
  for (const item of result.color_breakdown.slice(0, 3)) {
    const pct = Math.max(0, Math.min(100, Number(item.percent) || 0));
    const barHex = safeColorHex(
      item.hex,
      item.color === result.vehicle_color ? safeColorHex(result.color_hex) : '#64748b'
    );
    const barItem = document.createElement('div');
    barItem.className = 'ai-color-bar-item';
    barItem.innerHTML = `
      <div class="ai-color-bar-header">
        <span>${escapeHtml(translateVehicleColor(item.color))}</span>
        <b class="mono">${pct}%</b>
      </div>
      <div class="ai-color-bar-bg">
        <div class="ai-color-bar-fill" style="width:${pct}%; background:${barHex};"></div>
      </div>
    `;
    containerEl.appendChild(barItem);
  }
}

function formatFileSize(bytes) {
  const n = Number(bytes || 0);
  if (!n) return '';
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

export function renderAiCameraOptions() {
  const selects = [
    { el: els.aiCameraSelect, defaultIdx: 0 },
    { el: els.aiDualCamSelectEntryFront, defaultIdx: 0 },
    { el: els.aiDualCamSelectEntryRear, defaultIdx: 1 },
    { el: els.aiDualCamSelectExitFront, defaultIdx: 0 },
    { el: els.aiDualCamSelectExitRear, defaultIdx: 1 }
  ];

  for (const { el, defaultIdx } of selects) {
    if (!el) continue;
    const selected = el.value;
    el.innerHTML = '';
    if (!appState.cameras.length) {
      const option = document.createElement('option');
      option.value = '';
      option.textContent = 'No cameras available';
      el.appendChild(option);
      continue;
    }
    for (const camera of appState.cameras) {
      const option = document.createElement('option');
      option.value = String(camera.id);
      option.textContent = `${camera.name} (#${camera.id})`;
      el.appendChild(option);
    }
    if (selected && appState.cameras.some((x) => String(x.id) === selected)) {
      el.value = selected;
    } else if (appState.cameras[defaultIdx]) {
      el.value = String(appState.cameras[defaultIdx].id);
    } else if (appState.cameras[0]) {
      el.value = String(appState.cameras[0].id);
    }
  }
  if (els.aiLiveStartBtn && !liveState.polling) {
    els.aiLiveStartBtn.disabled = !appState.cameras.length;
  }
  renderSlotLabCameraOptions();
}

export async function refreshAiStatus() {
  try {
    const data = await api('/api/v1/ai/status');
    const details = Array.isArray(data.model_details) && data.model_details.length
      ? data.model_details
      : (data.uploaded_models || []).map((name) => ({ name, size_bytes: null }));
    if (els.aiStatusText) {
      const reidTag = data.reid_available ? 'OSNet Re-ID active' : 'HSV color Re-ID fallback';
      els.aiStatusText.textContent = details.length
        ? `${details.length} ONNX model(s) ready · ${reidTag}.`
        : `No model files uploaded yet · ${reidTag}.`;
    }
    els.aiModelsList.innerHTML = '';
    if (!details.length) {
      els.aiModelsList.innerHTML = '<li class="model-card"><div class="m-desc">No models uploaded.</div></li>';
      return;
    }
    for (const item of details) {
      const modelName = typeof item === 'string' ? item : item.name;
      const sizeStr = typeof item === 'object' && item.size_bytes != null ? formatFileSize(item.size_bytes) : '';
      const li = document.createElement('li');
      li.className = 'model-card';
      const role = MODEL_ROLES[modelName] || 'Custom ONNX model';
      li.innerHTML = `
        <div class="m-name">${escapeHtml(modelName)}</div>
        <div class="m-desc">${escapeHtml(role)}</div>
        ${sizeStr ? `<div class="m-size">${escapeHtml(sizeStr)}</div>` : ''}
      `;
      els.aiModelsList.appendChild(li);
    }
  } catch (err) {
    if (els.aiStatusText) els.aiStatusText.textContent = `AI API unavailable: ${err.message}`;
    els.aiModelsList.innerHTML = '<li class="model-card"><div class="m-desc">Unable to load model list.</div></li>';
  }
}

// ---- Live Camera AI Test ----
const liveState = {
  ws: null,
  pollTimer: null,
  polling: false,
  detections: [],
  lastResult: null,
  pendingFrame: null,
  decoding: false,
  animFrame: null
};

const AI_POLL_INTERVAL_MS = 800;

function drawLiveOverlay(bitmap) {
  const canvas = els.aiLiveCanvas;
  if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
  }
  const ctx = canvas.getContext('2d');
  ctx.drawImage(bitmap, 0, 0);

  const overlayResult = liveState.lastResult || { detections: liveState.detections };
  drawAiResultOverlays(ctx, bitmap.width, overlayResult, { showCornerBadge: true });
}

function consumeLiveFrame() {
  if (liveState.decoding) return;
  liveState.decoding = true;
  const frame = liveState.pendingFrame;
  liveState.pendingFrame = null;
  if (!frame) {
    liveState.decoding = false;
    return;
  }
  const blob = new Blob([frame], { type: 'image/jpeg' });
  createImageBitmap(blob)
    .then((bitmap) => {
      drawLiveOverlay(bitmap);
      bitmap.close();
    })
    .catch(() => {})
    .finally(() => {
      liveState.decoding = false;
      if (liveState.pendingFrame) {
        if (liveState.animFrame) cancelAnimationFrame(liveState.animFrame);
        liveState.animFrame = requestAnimationFrame(consumeLiveFrame);
      }
    });
}

async function pollLiveDetections(cameraId) {
  try {
    const result = await api('/api/v1/ai/test-camera', {
      method: 'POST',
      body: JSON.stringify({ camera_id: cameraId, mode: 'general' })
    });
    liveState.detections = result.detections || [];
    liveState.lastResult = result;

    if (!result.frame_available) {
      els.aiLiveStatus.textContent = 'Running — waiting for camera frame…';
      return;
    }

    const parts = [];
    if (liveState.detections.length) {
      const plates = liveState.detections
        .map((d) => `${escapeHtml(d.plate)} (${Math.round((d.confidence || 0) * 100)}%)`)
        .join(', ');
      parts.push(`Plate: <b class="mono">${plates}</b>`);
    }
    if (result.vehicle_type) {
      parts.push(`Type: <b>${escapeHtml(translateVehicleType(result.vehicle_type))}</b>`);
    }
    if (result.vehicle_color) {
      const textHex = readableTextColorHex(result.color_hex);
      parts.push(`Color: <b style="color:${textHex}">${escapeHtml(translateVehicleColor(result.vehicle_color))}</b> (${Math.round((result.color_confidence || 0) * 100)}%)`);
    }

    els.aiLiveStatus.innerHTML = parts.length
      ? `Running · ${parts.join(' | ')}`
      : 'Running · No vehicle or plate detected';
  } catch (err) {
    els.aiLiveStatus.textContent = `AI error: ${err.message}`;
  }
}

async function pollLoop(cameraId) {
  if (!liveState.polling) return;
  await pollLiveDetections(cameraId);
  if (!liveState.polling) return;
  liveState.pollTimer = setTimeout(() => pollLoop(cameraId), AI_POLL_INTERVAL_MS);
}

function setLiveControlsRunning(running) {
  els.aiLiveStartBtn.disabled = running || !appState.cameras.length;
  els.aiLiveStopBtn.disabled = !running;
  els.aiCameraSelect.disabled = running;
  els.aiLiveCanvas.style.display = running ? 'block' : 'none';
  els.aiLivePlaceholder.style.display = running ? 'none' : 'block';
}

export async function startAiLiveTest() {
  if (liveState.ws || liveState.polling) return;
  const cameraId = Number(els.aiCameraSelect.value || 0);
  if (!cameraId) {
    notify('Select a camera first', 'warn');
    return;
  }

  liveState.detections = [];
  liveState.lastResult = null;
  liveState.polling = true;
  setLiveControlsRunning(true);
  els.aiLiveStatus.textContent = 'Connecting camera…';

  let url;
  try {
    url = await wsCameraUrlAsync(cameraId);
  } catch (err) {
    stopSingleLiveTest();
    notify(`Stream auth failed: ${err.message}`, 'error');
    return;
  }
  if (!liveState.polling) return;

  const ws = new WebSocket(url);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (ev) => {
    liveState.pendingFrame = ev.data;
    consumeLiveFrame();
  };
  ws.onclose = () => {
    if (liveState.ws === ws) els.aiLiveStatus.textContent = 'Camera stream disconnected';
  };
  ws.onerror = () => {};
  liveState.ws = ws;

  pollLoop(cameraId);
}

function stopSingleLiveTest() {
  liveState.polling = false;
  if (liveState.pollTimer) {
    clearTimeout(liveState.pollTimer);
    liveState.pollTimer = null;
  }
  if (liveState.ws) {
    liveState.ws.onmessage = null;
    liveState.ws.onclose = null;
    liveState.ws.onerror = null;
    liveState.ws.close();
    liveState.ws = null;
  }
  if (liveState.animFrame) {
    cancelAnimationFrame(liveState.animFrame);
    liveState.animFrame = null;
  }
  liveState.pendingFrame = null;
  liveState.decoding = false;
  liveState.detections = [];
  liveState.lastResult = null;

  if (els.aiLiveCanvas) {
    const ctx = els.aiLiveCanvas.getContext('2d');
    ctx.clearRect(0, 0, els.aiLiveCanvas.width, els.aiLiveCanvas.height);
  }
  if (els.aiLiveStatus) els.aiLiveStatus.textContent = '';
  setLiveControlsRunning(false);
}

export function stopAiLiveTest() {
  stopSingleLiveTest();
  stopSlotLabLiveTest();
  if (typeof FOUR_CAM_SLOTS !== 'undefined') {
    FOUR_CAM_SLOTS.forEach((c) => stopDualSlotLive(c.key));
  }
}

// ---- 4 Sub-Tabs: 4-Cam Re-ID (default) | Image & Live | Slot AI | Models ----
let currentAiSubtab = 'color'; // 'color' | 'plate' | 'slot' | 'models'

function switchAiSubtab(tab) {
  if (currentAiSubtab !== tab) {
    if (currentAiSubtab === 'plate') stopSingleLiveTest();
    if (currentAiSubtab === 'slot') stopSlotLabLiveTest();
    if (currentAiSubtab === 'color' && typeof FOUR_CAM_SLOTS !== 'undefined') {
      FOUR_CAM_SLOTS.forEach((c) => stopDualSlotLive(c.key));
    }
  }
  currentAiSubtab = tab;
  els.aiSubtabColorBtn?.classList.toggle('is-active', tab === 'color');
  els.aiSubtabPlateBtn?.classList.toggle('is-active', tab === 'plate');
  els.aiSubtabSlotBtn?.classList.toggle('is-active', tab === 'slot');
  els.aiSubtabModelsBtn?.classList.toggle('is-active', tab === 'models');
  els.aiSubpanelColor?.classList.toggle('is-active', tab === 'color');
  els.aiSubpanelPlate?.classList.toggle('is-active', tab === 'plate');
  els.aiSubpanelSlot?.classList.toggle('is-active', tab === 'slot');
  els.aiSubpanelModels?.classList.toggle('is-active', tab === 'models');
}

function initAiSubtabs() {
  els.aiSubtabColorBtn?.addEventListener('click', () => switchAiSubtab('color'));
  els.aiSubtabPlateBtn?.addEventListener('click', () => switchAiSubtab('plate'));
  els.aiSubtabSlotBtn?.addEventListener('click', () => {
    switchAiSubtab('slot');
    renderSlotLabCameraOptions();
  });
  els.aiSubtabModelsBtn?.addEventListener('click', () => {
    switchAiSubtab('models');
    refreshAiStatus().catch(() => {});
  });
}

// ---- Single Image Analysis ----
let lastImageTestFile = null;
let imageTestSeq = 0;

function renderImageTestResult(bitmap, result, file, blurred = false) {
  const canvas = els.aiImageCanvas;
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  const ctx = canvas.getContext('2d');
  if (blurred) {
    ctx.save();
    ctx.filter = 'blur(3.5px) brightness(0.82)';
    ctx.drawImage(bitmap, 0, 0);
    ctx.restore();
  } else {
    ctx.drawImage(bitmap, 0, 0);
  }

  drawAiResultOverlays(ctx, bitmap.width, result, { showCornerBadge: true });

  const fileName = file.name || 'Clipboard image';
  const fileSizeKb = file.size ? ` · ${(file.size / 1024).toFixed(1)} KB` : '';
  const blurTag = blurred ? ' · [Blur]' : '';
  els.aiImageMeta.textContent = `${fileName} · ${bitmap.width}×${bitmap.height}px${fileSizeKb}${blurTag}`;

  if (result.detections && result.detections.length) {
    els.aiImagePlateResult.innerHTML = result.detections
      .map((d) => `<span class="chip chip-in mono" style="font-size:0.9rem; padding:4px 12px;">${escapeHtml(d.plate)} <small style="opacity:0.75;">(${Math.round((d.confidence || 0) * 100)}%)</small></span>`)
      .join(' ');
  } else {
    els.aiImagePlateResult.innerHTML = '<span class="muted" style="font-weight:normal; font-size:0.86rem;">No plate detected</span>';
  }

  if (els.aiImageVehicleTypeResult) els.aiImageVehicleTypeResult.innerHTML = formatVehicleTypeHtml(result);
  if (els.aiImageColorResult) els.aiImageColorResult.innerHTML = formatColorSummaryHtml(result);
  if (els.aiImageColorBars) renderColorBreakdownBars(els.aiImageColorBars, result);

  els.aiImageResultWrap.style.display = 'block';
}

async function handleImageFile(file) {
  if (!file) return;
  if (!isImageFile(file)) {
    notify('Select a valid image file (JPG, PNG, WebP)', 'warn');
    return;
  }

  const seq = ++imageTestSeq;
  lastImageTestFile = file;
  const simulateBlur = Boolean(els.aiImageSimulateBlur?.checked);

  els.aiImageDropzone.style.display = 'none';
  els.aiImageResultWrap.style.display = 'none';
  els.aiImageLoading.style.display = 'flex';

  try {
    const form = new FormData();
    form.append('file', file);
    const result = await api(`/api/v1/ai/test-image?mode=general&simulate_blur=${simulateBlur}`, {
      method: 'POST',
      body: form,
      timeoutMs: 25000
    });
    if (seq !== imageTestSeq) return;

    const bitmap = await createImageBitmap(file);
    if (seq !== imageTestSeq) {
      try { bitmap.close(); } catch (_) {}
      return;
    }
    renderImageTestResult(bitmap, result, file, simulateBlur);
    bitmap.close();
  } catch (err) {
    if (seq !== imageTestSeq) return;
    notify(`Image analysis failed: ${err.message}`, 'error');
    resetImageTester();
  } finally {
    if (seq === imageTestSeq) els.aiImageLoading.style.display = 'none';
  }
}

function resetImageTester() {
  imageTestSeq += 1;
  lastImageTestFile = null;
  els.aiImageResultWrap.style.display = 'none';
  els.aiImageLoading.style.display = 'none';
  els.aiImageDropzone.style.display = 'block';
  if (els.aiImageFileInput) els.aiImageFileInput.value = '';
  if (els.aiImagePlateResult) els.aiImagePlateResult.textContent = '-';
  if (els.aiImageVehicleTypeResult) els.aiImageVehicleTypeResult.textContent = '-';
  if (els.aiImageColorResult) els.aiImageColorResult.textContent = '-';
  if (els.aiImageColorBars) els.aiImageColorBars.innerHTML = '';
  if (els.aiImageMeta) els.aiImageMeta.textContent = '';
  if (els.aiImageCanvas) {
    const ctx = els.aiImageCanvas.getContext('2d');
    ctx.clearRect(0, 0, els.aiImageCanvas.width, els.aiImageCanvas.height);
  }
}

function bindImageDropEvents(targetEl, onDropFile) {
  if (!targetEl) return;
  ['dragenter', 'dragover'].forEach((eventName) => {
    targetEl.addEventListener(eventName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      targetEl.classList.add('is-dragover');
    });
  });
  ['dragleave', 'dragend', 'drop'].forEach((eventName) => {
    targetEl.addEventListener(eventName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      targetEl.classList.remove('is-dragover');
    });
  });
  targetEl.addEventListener('drop', (e) => {
    const files = e.dataTransfer?.files;
    if (files && files.length > 0) onDropFile(files[0]);
  });
}

function initImageTester() {
  if (!els.aiImageDropzone) return;

  els.aiImageBrowseBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    els.aiImageFileInput?.click();
  });
  els.aiImageDropzone.addEventListener('click', () => els.aiImageFileInput?.click());
  els.aiImageFileInput?.addEventListener('change', () => {
    const file = els.aiImageFileInput.files?.[0];
    els.aiImageFileInput.value = '';
    if (file) handleImageFile(file);
  });
  els.aiImageResetBtn?.addEventListener('click', resetImageTester);
  els.aiImageSimulateBlur?.addEventListener('change', () => {
    if (lastImageTestFile) handleImageFile(lastImageTestFile);
  });
  bindImageDropEvents(els.aiImageDropzone, handleImageFile);
  bindImageDropEvents(els.aiImageResultWrap, handleImageFile);
}

// ---- 4-Cam Entry vs Exit Re-ID ----
const FOUR_CAM_SLOTS = [
  { key: 'entry_front', suffix: 'EntryFront', lane: 'entry', angle: 'front', label: 'Entry · Front', roiLabel: 'Hood / Body ROI' },
  { key: 'entry_rear', suffix: 'EntryRear', lane: 'entry', angle: 'rear', label: 'Entry · Rear', roiLabel: 'Rear / Trunk ROI' },
  { key: 'exit_front', suffix: 'ExitFront', lane: 'exit', angle: 'front', label: 'Exit · Front', roiLabel: 'Hood / Body ROI' },
  { key: 'exit_rear', suffix: 'ExitRear', lane: 'exit', angle: 'rear', label: 'Exit · Rear', roiLabel: 'Rear / Trunk ROI' }
];

const REAL_DEMO_PRESETS = {
  car_match: {
    label: 'White Car 29D-095.66 (4-Cam Match)',
    files: {
      entry_front: 'white_in_front.jpg',
      entry_rear: 'white_in_rear.jpg',
      exit_front: 'white_out_front.jpg',
      exit_rear: 'white_rear.jpg'
    }
  },
  car_diff: {
    label: 'Red Car 30A-699.19 vs White Car 14A-092.90 (Mismatch)',
    files: {
      entry_front: 'red_front.jpg',
      entry_rear: 'red_rear.jpg',
      exit_front: 'mazda_white_front.jpg',
      exit_rear: 'mazda_white_rear.jpg'
    }
  },
  moto_match: {
    label: 'Red Motorbike 59-M1 035.19 (Match)',
    files: {
      entry_rear: 'moto_red_in_rear.jpg',
      exit_rear: 'moto_red_out_rear.jpg'
    }
  },
  moto_diff: {
    label: 'Red 59-L1 064.58 vs Blue 51-R5 6273 (Mismatch)',
    files: {
      entry_rear: 'moto_red_rear.jpg',
      exit_rear: 'moto_blue_out_rear.jpg'
    }
  }
};

function createEmptySlotState() {
  return {
    source: 'image',
    file: null,
    bitmap: null,
    result: null,
    mode: 'auto',
    customRoi: null,
    dragging: null,
    cameraId: 0,
    ws: null,
    polling: false,
    pollTimer: null,
    animFrame: null,
    pendingFrame: null,
    decoding: false,
    liveTick: 0
  };
}

const fourCamState = {
  activeSlot: 'entry_front',
  compareSeq: 0,
  slots: Object.fromEntries(FOUR_CAM_SLOTS.map((s) => [s.key, createEmptySlotState()]))
};

function getSlotCfg(slotKey) {
  return FOUR_CAM_SLOTS.find((s) => s.key === slotKey) || FOUR_CAM_SLOTS[0];
}

function getSlotEls(slotKey) {
  const { suffix } = getSlotCfg(slotKey);
  return {
    card: els[`aiSlot${suffix}`],
    statusText: els[`ai${suffix}StatusText`],
    liveControls: els[`aiLiveControls${suffix}`],
    camSelect: els[`aiDualCamSelect${suffix}`],
    liveBtn: els[`aiDualLiveBtn${suffix}`],
    liveStatus: els[`aiLiveStatus${suffix}`],
    dropzone: els[`aiDropzone${suffix}`],
    fileInput: els[`aiFileInput${suffix}`],
    stageWrap: els[`aiStageWrap${suffix}`],
    canvas: els[`aiCanvas${suffix}`],
    resetBtn: els[`aiReset${suffix}Btn`],
    meta: els[`aiMeta${suffix}`],
    roiBar: els[`aiRoiBar${suffix}`],
    roiHint: els[`aiRoiHint${suffix}`],
    resultBox: els[`ai${suffix}Result`],
    barsBox: els[`ai${suffix}Bars`]
  };
}

function resolveBackendMode(slotKey, roiMode) {
  const cfg = getSlotCfg(slotKey);
  if (roiMode === 'full') return 'full_vehicle';
  if (roiMode === 'custom') return 'general';
  return cfg.angle === 'rear' ? 'rear' : 'front';
}

function syncExitBlurVisual() {
  const blurred = Boolean(els.aiFourExitBlurToggle?.checked);
  for (const cfg of FOUR_CAM_SLOTS) {
    if (cfg.lane !== 'exit') continue;
    getSlotEls(cfg.key).stageWrap?.classList.toggle('is-blurred', blurred);
  }
}

function setDualActiveSlot(slotKey) {
  fourCamState.activeSlot = slotKey;
  for (const cfg of FOUR_CAM_SLOTS) {
    const isFocused = cfg.key === slotKey;
    const sEls = getSlotEls(cfg.key);
    sEls.card?.classList.toggle('is-focused', isFocused);
    if (sEls.statusText) {
      sEls.statusText.textContent = isFocused ? 'Selected (Ctrl+V)' : 'Click to paste';
    }
  }
}

function drawFourCamSlotCanvas(slotKey) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  const cfg = getSlotCfg(slotKey);
  const canvas = sEls.canvas;
  if (!canvas || !s?.bitmap) return;

  canvas.width = s.bitmap.width || 640;
  canvas.height = s.bitmap.height || 400;
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(s.bitmap, 0, 0, canvas.width, canvas.height);

  if (s.result) {
    drawAiResultOverlays(ctx, canvas.width, s.result, {
      roiLabel: s.mode === 'custom' ? 'Custom ROI' : cfg.roiLabel,
      alwaysShowRoi: s.mode === 'custom',
      showCornerBadge: true
    });
  }

  if (s.dragging) {
    const { startX, startY, curX, curY } = s.dragging;
    const x = Math.min(startX, curX);
    const y = Math.min(startY, curY);
    const w = Math.abs(curX - startX);
    const h = Math.abs(curY - startY);
    ctx.save();
    ctx.fillStyle = 'rgba(2, 132, 199, 0.16)';
    ctx.fillRect(x, y, w, h);
    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = Math.max(2, Math.round(canvas.width / 240));
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(x, y, w, h);
    ctx.restore();
  }
}

function renderSlotResultBox(slotKey, result) {
  const sEls = getSlotEls(slotKey);
  if (!sEls.resultBox) return;

  if (!result) {
    sEls.resultBox.innerHTML = '<span class="muted">No image</span>';
    if (sEls.barsBox) sEls.barsBox.innerHTML = '';
    return;
  }

  const plateHtml = result.detections?.length
    ? `<div style="margin-bottom:4px;">Plate: <b style="color:var(--accent); font-family:${FONT_MONO};">${escapeHtml(result.detections[0].plate)}</b></div>`
    : '<div style="margin-bottom:4px;"><span class="muted" style="font-size:0.8rem;">No plate detected</span></div>';

  sEls.resultBox.innerHTML = `
    ${plateHtml}
    <div>${formatColorSummaryHtml(result)}</div>
    <div style="margin-top:4px; font-size:0.82rem;">Type: ${formatVehicleTypeHtml(result)}</div>
  `;
  renderColorBreakdownBars(sEls.barsBox, result);
}

function formatPairChipHtml(chipEl, pairData) {
  if (!chipEl) return;
  chipEl.className = 'ai-reid-chip';
  if (!pairData) {
    chipEl.textContent = '--';
    return;
  }
  const pct = Number(pairData.similarity_pct || 0);
  const cls = pct >= 70 ? 'is-high' : pct >= 50 ? 'is-mid' : 'is-low';
  chipEl.classList.add(cls);
  chipEl.textContent = `${pct.toFixed(1)}% (OSNet ${Number(pairData.osnet_cosine || 0).toFixed(2)} · HSV ${Number(pairData.hist_similarity || 0).toFixed(2)})`;
}

function renderLaneColorSummary(targetEl, frontRes, rearRes) {
  if (!targetEl) return;
  const parts = [];
  if (frontRes?.vehicle_color) {
    parts.push(`F: <b style="color:${readableTextColorHex(frontRes.color_hex)}">${escapeHtml(translateVehicleColor(frontRes.vehicle_color))}</b>`);
  }
  if (rearRes?.vehicle_color) {
    parts.push(`R: <b style="color:${readableTextColorHex(rearRes.color_hex)}">${escapeHtml(translateVehicleColor(rearRes.vehicle_color))}</b>`);
  }
  if (!parts.length) {
    targetEl.innerHTML = '<span class="muted">-</span>';
    return;
  }
  const typeLabel = frontRes?.vehicle_type || rearRes?.vehicle_type;
  const typePrefix = typeLabel
    ? `<span class="chip chip-in" style="margin-right:4px;">${escapeHtml(translateVehicleType(typeLabel))}</span>`
    : '';
  targetEl.innerHTML = `${typePrefix}${parts.join(' · ')}`;
}

function setBannerState(cls, tag, reason) {
  if (els.aiDualVerdictBanner) els.aiDualVerdictBanner.className = `ai-compare-banner ${cls}`;
  if (els.aiDualVerdictTag) els.aiDualVerdictTag.textContent = tag;
  if (els.aiDualVerdictReason) els.aiDualVerdictReason.textContent = reason;
}

function formatMatchModeLabel(mode) {
  switch (mode) {
    case 'EXACT': return { cls: 'is-high', label: 'Plate + Re-ID Match' };
    case 'FUZZY': return { cls: 'is-high', label: 'Fuzzy OCR + Re-ID' };
    case 'APPEARANCE_ONLY': return { cls: 'is-mid', label: 'Appearance Only' };
    case 'MISMATCH': return { cls: 'is-low', label: 'Mismatch Alert' };
    default: return { cls: '', label: 'IDLE' };
  }
}

function resetComparisonSummary(message) {
  setBannerState(
    'uncertain',
    'WAITING FOR ENTRY & EXIT',
    message || 'Pick a preset or drop/paste images into Entry and Exit slots.'
  );
  if (els.aiDualPlateVal) els.aiDualPlateVal.textContent = '-';
  if (els.aiDualReIdScoreVal) els.aiDualReIdScoreVal.textContent = '-';
  if (els.aiDualFrontColorVal) els.aiDualFrontColorVal.textContent = '-';
  if (els.aiDualRearColorVal) els.aiDualRearColorVal.textContent = '-';
  formatPairChipHtml(els.aiPairFrontBadge, null);
  formatPairChipHtml(els.aiPairRearBadge, null);
  if (els.aiMatchModeBadge) {
    els.aiMatchModeBadge.className = 'ai-reid-chip';
    els.aiMatchModeBadge.textContent = 'IDLE';
  }
}

function renderFourCamComparison(data) {
  for (const cfg of FOUR_CAM_SLOTS) {
    const slotRes = data[cfg.key] || null;
    if (!slotRes) continue;
    fourCamState.slots[cfg.key].result = slotRes;
    renderSlotResultBox(cfg.key, slotRes);
    drawFourCamSlotCanvas(cfg.key);
  }

  const verdictMap = {
    MATCHED: { cls: 'matched', tag: 'MATCH — OPEN GATE' },
    MISMATCH: { cls: 'mismatch', tag: 'MISMATCH — HOLD VEHICLE' },
    UNCERTAIN: { cls: 'uncertain', tag: 'MANUAL CHECK REQUIRED' }
  };
  const vMeta = verdictMap[data.verdict] || verdictMap.UNCERTAIN;
  const fallbackReason = data.verdict === 'MATCHED'
    ? 'Entry and Exit vehicle identity verified.'
    : data.verdict === 'MISMATCH'
      ? 'Vehicle attributes or license plate do not match between Entry and Exit.'
      : 'Insufficient visual confidence — manual verification needed.';
  setBannerState(vMeta.cls, vMeta.tag, data.reason_en || data.reason || fallbackReason);

  if (els.aiDualPlateVal) {
    const pIn = data.entry_plate ? escapeHtml(data.entry_plate) : '<span class="muted">?</span>';
    const pOut = data.exit_plate ? escapeHtml(data.exit_plate) : '<span class="muted">?</span>';
    els.aiDualPlateVal.innerHTML = `<span style="font-family:${FONT_MONO};">${pIn} &rarr; ${pOut}</span>`;
  }

  if (els.aiDualReIdScoreVal) {
    if (data.overall_similarity_pct == null) {
      els.aiDualReIdScoreVal.innerHTML = '<span class="muted">Need same-angle pair</span>';
    } else {
      const pct = Number(data.overall_similarity_pct);
      const colorVar = pct >= 70 ? 'var(--green)' : pct >= 52 ? 'var(--warn)' : 'var(--danger)';
      els.aiDualReIdScoreVal.innerHTML = `<b style="color:${colorVar}; font-family:${FONT_MONO};">${pct.toFixed(1)}%</b> <small class="muted">Re-ID</small>`;
    }
  }

  renderLaneColorSummary(els.aiDualFrontColorVal, data.entry_front, data.entry_rear);
  renderLaneColorSummary(els.aiDualRearColorVal, data.exit_front, data.exit_rear);

  formatPairChipHtml(els.aiPairFrontBadge, data.front_pair);
  formatPairChipHtml(els.aiPairRearBadge, data.rear_pair);

  if (els.aiMatchModeBadge) {
    const mInfo = formatMatchModeLabel(data.plate_match_mode);
    els.aiMatchModeBadge.className = `ai-reid-chip ${mInfo.cls}`.trim();
    els.aiMatchModeBadge.textContent = mInfo.label;
  }
}

function bitmapToJpegBlob(bitmap) {
  return new Promise((resolve) => {
    if (!bitmap) return resolve(null);
    const off = document.createElement('canvas');
    off.width = bitmap.width || 640;
    off.height = bitmap.height || 400;
    off.getContext('2d').drawImage(bitmap, 0, 0, off.width, off.height);
    off.toBlob((blob) => resolve(blob), 'image/jpeg', 0.9);
  });
}

async function collectSlotUpload(slotKey) {
  const s = fourCamState.slots[slotKey];
  if (s.source === 'image' && s.file) return s.file;
  if (s.source === 'camera' && s.bitmap) {
    const blob = await bitmapToJpegBlob(s.bitmap);
    return blob ? new File([blob], `${slotKey}_live.jpg`, { type: 'image/jpeg' }) : null;
  }
  return null;
}

async function refreshFourCamAnalysis() {
  const seq = ++fourCamState.compareSeq;
  const activeEntries = [];
  for (const cfg of FOUR_CAM_SLOTS) {
    const up = await collectSlotUpload(cfg.key);
    if (seq !== fourCamState.compareSeq) return;
    if (up) activeEntries.push({ cfg, file: up, slotState: fourCamState.slots[cfg.key] });
  }

  if (activeEntries.length === 0) {
    resetComparisonSummary();
    return;
  }

  if (activeEntries.length === 1) {
    const { cfg, file, slotState } = activeEntries[0];
    if (slotState.source === 'camera' && slotState.result) {
      resetComparisonSummary(`Detected on ${cfg.label} — add an image on the opposite lane to compare.`);
      return;
    }
    const sEls = getSlotEls(cfg.key);
    if (sEls.resultBox) sEls.resultBox.textContent = 'Analyzing…';
    const simulateBlur = cfg.lane === 'exit' && Boolean(els.aiFourExitBlurToggle?.checked);
    const mode = resolveBackendMode(cfg.key, slotState.mode);
    const params = new URLSearchParams({ mode });
    if (simulateBlur) params.set('simulate_blur', 'true');
    if (slotState.mode === 'custom' && slotState.customRoi) {
      params.set('roi', slotState.customRoi.join(','));
    }
    const form = new FormData();
    form.append('file', file);
    try {
      const res = await api(`/api/v1/ai/test-image?${params.toString()}`, {
        method: 'POST',
        body: form,
        timeoutMs: 25000
      });
      if (seq !== fourCamState.compareSeq) return;
      slotState.result = res;
      renderSlotResultBox(cfg.key, res);
      drawFourCamSlotCanvas(cfg.key);
      resetComparisonSummary(`Analyzed ${cfg.label} — add an image on the opposite lane to run Re-ID.`);
    } catch (err) {
      if (seq !== fourCamState.compareSeq) return;
      if (sEls.resultBox) sEls.resultBox.textContent = `AI error: ${err.message}`;
    }
    return;
  }

  setBannerState('uncertain', 'ANALYZING 4-CAM RE-ID…', 'Running ANPR, color classification, and OSNet Re-ID…');
  const form = new FormData();
  const simulateExitBlur = Boolean(els.aiFourExitBlurToggle?.checked);
  form.append('simulate_exit_blur', simulateExitBlur ? 'true' : 'false');

  for (const { cfg, file, slotState } of activeEntries) {
    form.append(cfg.key, file);
    form.append(`${cfg.key}_mode`, resolveBackendMode(cfg.key, slotState.mode));
    if (slotState.mode === 'custom' && slotState.customRoi) {
      form.append(`${cfg.key}_roi`, slotState.customRoi.join(','));
    }
  }

  try {
    const res = await api('/api/v1/ai/compare-four-cam', {
      method: 'POST',
      body: form,
      timeoutMs: 30000
    });
    if (seq !== fourCamState.compareSeq) return;
    renderFourCamComparison(res);
  } catch (err) {
    if (seq !== fourCamState.compareSeq) return;
    setBannerState('uncertain', 'COMPARISON FAILED', err.message || 'Unable to run 4-Cam comparison.');
  }
}

async function setSlotImageBitmap(slotKey, file) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  if (s.bitmap) {
    try { s.bitmap.close(); } catch (_) {}
  }
  s.file = file;
  s.bitmap = await createImageBitmap(file);
  if (sEls.dropzone) sEls.dropzone.style.display = 'none';
  if (sEls.stageWrap) sEls.stageWrap.style.display = 'block';
  if (sEls.meta) sEls.meta.textContent = `${s.bitmap.width}×${s.bitmap.height}px`;
  syncExitBlurVisual();
  drawFourCamSlotCanvas(slotKey);
}

async function handleDualSlotImage(slotKey, file, forcedMode, forcedRoi) {
  if (!isImageFile(file)) {
    notify('Select or paste a valid image file', 'warn');
    return;
  }
  const s = fourCamState.slots[slotKey];
  if (s.source !== 'image') setDualSlotSource(slotKey, 'image');
  const nextMode = forcedMode || (forcedRoi === undefined ? 'auto' : s.mode);
  s.customRoi = forcedRoi !== undefined ? forcedRoi : null;
  applySlotRoiModeUi(slotKey, nextMode);

  setDualActiveSlot(slotKey);
  try {
    await setSlotImageBitmap(slotKey, file);
    await refreshFourCamAnalysis();
  } catch (err) {
    notify(`Unable to read image: ${err.message}`, 'error');
  }
}

function resetDualSlot(slotKey, silent = false) {
  stopDualSlotLive(slotKey);
  const s = fourCamState.slots[slotKey];
  if (s.bitmap) {
    try { s.bitmap.close(); } catch (_) {}
  }
  const keepSource = s.source;
  const keepCamId = s.cameraId;
  fourCamState.slots[slotKey] = {
    ...createEmptySlotState(),
    source: keepSource,
    cameraId: keepCamId
  };
  const sEls = getSlotEls(slotKey);
  if (sEls.fileInput) sEls.fileInput.value = '';
  if (sEls.stageWrap) sEls.stageWrap.style.display = 'none';
  if (sEls.dropzone) sEls.dropzone.style.display = keepSource === 'image' ? 'block' : 'none';
  if (sEls.meta) sEls.meta.textContent = '';
  applySlotRoiModeUi(slotKey, 'auto');
  renderSlotResultBox(slotKey, null);
  if (!silent) refreshFourCamAnalysis();
}

function resetAllFourSlots() {
  for (const cfg of FOUR_CAM_SLOTS) resetDualSlot(cfg.key, true);
  setDualActiveSlot('entry_front');
  resetComparisonSummary();
}

function setDualSlotSource(slotKey, source) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  if (s.source === source) return;
  if (s.polling) stopDualSlotLive(slotKey);
  s.source = source;

  document.querySelectorAll(`.ai-source-btn[data-slot="${slotKey}"]`).forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.source === source);
  });

  if (source === 'camera') {
    if (sEls.liveControls) sEls.liveControls.style.display = 'flex';
    if (sEls.dropzone) sEls.dropzone.style.display = 'none';
  } else {
    if (sEls.liveControls) sEls.liveControls.style.display = 'none';
    if (s.file && s.bitmap) {
      if (sEls.dropzone) sEls.dropzone.style.display = 'none';
      if (sEls.stageWrap) sEls.stageWrap.style.display = 'block';
    } else {
      if (sEls.dropzone) sEls.dropzone.style.display = 'block';
      if (sEls.stageWrap) sEls.stageWrap.style.display = 'none';
    }
  }
}

function stopDualSlotLive(slotKey) {
  const s = fourCamState.slots[slotKey];
  if (!s) return;
  s.polling = false;
  if (s.pollTimer) { clearTimeout(s.pollTimer); s.pollTimer = null; }
  if (s.ws) {
    s.ws.onmessage = null;
    s.ws.onclose = null;
    s.ws.onerror = null;
    s.ws.close();
    s.ws = null;
  }
  if (s.animFrame) { cancelAnimationFrame(s.animFrame); s.animFrame = null; }
  s.pendingFrame = null;
  s.decoding = false;

  const sEls = getSlotEls(slotKey);
  if (sEls.liveBtn) {
    sEls.liveBtn.textContent = 'Start Cam';
    sEls.liveBtn.classList.remove('is-running');
  }
  if (sEls.camSelect) sEls.camSelect.disabled = false;
  if (sEls.liveStatus) sEls.liveStatus.textContent = 'Stopped';
}

function consumeDualSlotFrame(slotKey) {
  const s = fourCamState.slots[slotKey];
  if (!s.polling || s.decoding || !s.pendingFrame) return;
  s.decoding = true;
  const buf = s.pendingFrame;
  s.pendingFrame = null;
  const blob = new Blob([buf], { type: 'image/jpeg' });
  createImageBitmap(blob)
    .then((bitmap) => {
      if (s.bitmap) { try { s.bitmap.close(); } catch (_) {} }
      s.bitmap = bitmap;
      const sEls = getSlotEls(slotKey);
      if (sEls.stageWrap) sEls.stageWrap.style.display = 'block';
      if (sEls.meta) sEls.meta.textContent = `LIVE ${bitmap.width}×${bitmap.height}`;
      drawFourCamSlotCanvas(slotKey);
    })
    .catch(() => {})
    .finally(() => {
      s.decoding = false;
      if (s.pendingFrame && s.polling) {
        s.animFrame = requestAnimationFrame(() => consumeDualSlotFrame(slotKey));
      }
    });
}

async function pollDualSlotLive(slotKey, cameraId) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  try {
    const roiStr = s.mode === 'custom' && s.customRoi ? s.customRoi.join(',') : null;
    const res = await api('/api/v1/ai/test-camera', {
      method: 'POST',
      body: JSON.stringify({
        camera_id: cameraId,
        mode: resolveBackendMode(slotKey, s.mode),
        roi: roiStr
      })
    });
    if (!s.polling) return;
    if (!res.frame_available) {
      if (sEls.liveStatus) sEls.liveStatus.textContent = 'Waiting for frame';
      return;
    }
    s.result = res;
    renderSlotResultBox(slotKey, res);
    if (s.bitmap) drawFourCamSlotCanvas(slotKey);
    if (sEls.liveStatus) {
      const pTxt = res.detections?.[0]?.plate || 'No plate';
      sEls.liveStatus.textContent = `${pTxt} · ${translateVehicleColor(res.vehicle_color)}`;
    }
    s.liveTick += 1;
    const readySlots = FOUR_CAM_SLOTS.filter((c) => {
      const st = fourCamState.slots[c.key];
      return (st.source === 'image' && st.file) || (st.source === 'camera' && st.bitmap);
    }).length;
    if (readySlots >= 2 && s.liveTick % 3 === 1) await refreshFourCamAnalysis();
  } catch (err) {
    if (sEls.liveStatus) sEls.liveStatus.textContent = `Error: ${err.message}`;
  }
}

async function pollDualSlotLoop(slotKey, cameraId) {
  const s = fourCamState.slots[slotKey];
  if (!s.polling) return;
  await pollDualSlotLive(slotKey, cameraId);
  if (!s.polling) return;
  s.pollTimer = setTimeout(() => pollDualSlotLoop(slotKey, cameraId), AI_POLL_INTERVAL_MS);
}

async function startDualSlotLive(slotKey) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  const cameraId = Number(sEls.camSelect?.value || 0);
  if (!cameraId) {
    notify('Select a camera first', 'warn');
    return;
  }
  if (s.polling) return;
  s.cameraId = cameraId;
  s.polling = true;
  s.liveTick = 0;

  if (sEls.liveBtn) {
    sEls.liveBtn.textContent = 'Stop Cam';
    sEls.liveBtn.classList.add('is-running');
  }
  if (sEls.camSelect) sEls.camSelect.disabled = true;
  if (sEls.dropzone) sEls.dropzone.style.display = 'none';
  if (sEls.liveStatus) sEls.liveStatus.textContent = 'Connecting…';

  let url;
  try {
    url = await wsCameraUrlAsync(cameraId);
  } catch (err) {
    stopDualSlotLive(slotKey);
    if (sEls.liveStatus) sEls.liveStatus.textContent = `Auth error: ${err.message}`;
    return;
  }
  if (!s.polling) return;

  const ws = new WebSocket(url);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (ev) => {
    s.pendingFrame = ev.data;
    consumeDualSlotFrame(slotKey);
  };
  ws.onclose = () => {
    if (s.ws === ws && sEls.liveStatus) sEls.liveStatus.textContent = 'Disconnected';
  };
  ws.onerror = () => {};
  s.ws = ws;
  pollDualSlotLoop(slotKey, cameraId);
}

async function fetchDemoAssetFile(filename) {
  const resp = await fetch(`./assets/demo/${filename}`);
  if (!resp.ok) throw new Error(`Failed to fetch demo asset ${filename} (${resp.status})`);
  const blob = await resp.blob();
  return new File([blob], filename, { type: 'image/jpeg' });
}

function applySlotRoiModeUi(slotKey, mode) {
  const s = fourCamState.slots[slotKey];
  const sEls = getSlotEls(slotKey);
  if (!s) return;
  s.mode = mode;
  const isCustom = mode === 'custom';
  sEls.canvas?.classList.toggle('is-custom-mode', isCustom);
  if (sEls.roiHint) sEls.roiHint.style.display = isCustom ? 'block' : 'none';
  sEls.roiBar?.querySelectorAll('.ai-roi-btn').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.mode === mode);
  });
}

async function loadDemoPreset(presetKey) {
  const preset = REAL_DEMO_PRESETS[presetKey];
  if (!preset) return;
  setBannerState('uncertain', 'LOADING PRESET…', `Loading ${preset.label}…`);

  try {
    const loadedEntries = await Promise.all(
      Object.entries(preset.files).map(async ([slotKey, fname]) => [slotKey, await fetchDemoAssetFile(fname)])
    );
    const loadedMap = Object.fromEntries(loadedEntries);

    for (const cfg of FOUR_CAM_SLOTS) {
      stopDualSlotLive(cfg.key);
      if (fourCamState.slots[cfg.key].source !== 'image') setDualSlotSource(cfg.key, 'image');
      if (loadedMap[cfg.key]) {
        fourCamState.slots[cfg.key].customRoi = null;
        applySlotRoiModeUi(cfg.key, 'auto');
        await setSlotImageBitmap(cfg.key, loadedMap[cfg.key]);
      } else {
        resetDualSlot(cfg.key, true);
      }
    }
    setDualActiveSlot(loadedMap.entry_front ? 'entry_front' : 'entry_rear');
    await refreshFourCamAnalysis();
  } catch (err) {
    notify(`Failed to load preset: ${err.message}`, 'error');
    resetComparisonSummary('Could not load demo assets.');
  }
}

function getCanvasPoint(canvas, ev) {
  const rect = canvas.getBoundingClientRect();
  return {
    x: ((ev.clientX - rect.left) * canvas.width) / Math.max(1, rect.width),
    y: ((ev.clientY - rect.top) * canvas.height) / Math.max(1, rect.height)
  };
}

function wireSlotInteractions(cfg) {
  const slotKey = cfg.key;
  const sEls = getSlotEls(slotKey);

  sEls.card?.addEventListener('click', () => setDualActiveSlot(slotKey));
  sEls.liveBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    const s = fourCamState.slots[slotKey];
    if (s.polling) stopDualSlotLive(slotKey);
    else startDualSlotLive(slotKey);
  });
  sEls.dropzone?.addEventListener('click', (e) => {
    e.stopPropagation();
    setDualActiveSlot(slotKey);
    sEls.fileInput?.click();
  });
  sEls.fileInput?.addEventListener('change', (ev) => {
    const file = ev.target.files?.[0];
    ev.target.value = '';
    if (file) handleDualSlotImage(slotKey, file);
  });
  sEls.resetBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    resetDualSlot(slotKey);
  });

  bindImageDropEvents(sEls.card, (file) => handleDualSlotImage(slotKey, file));

  sEls.roiBar?.querySelectorAll('.ai-roi-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const mode = btn.dataset.mode;
      const s = fourCamState.slots[slotKey];
      applySlotRoiModeUi(slotKey, mode);
      if (mode !== 'custom') {
        s.customRoi = null;
        if (s.source === 'camera' && s.polling && s.cameraId) pollDualSlotLive(slotKey, s.cameraId);
        else if (s.file) refreshFourCamAnalysis();
      }
    });
  });

  const canvas = sEls.canvas;
  if (canvas) {
    canvas.addEventListener('mousedown', (e) => {
      const s = fourCamState.slots[slotKey];
      if (s.mode !== 'custom' || !s.bitmap) return;
      const pt = getCanvasPoint(canvas, e);
      s.dragging = { startX: pt.x, startY: pt.y, curX: pt.x, curY: pt.y };
      drawFourCamSlotCanvas(slotKey);
    });
    canvas.addEventListener('mousemove', (e) => {
      const s = fourCamState.slots[slotKey];
      if (!s.dragging) return;
      const pt = getCanvasPoint(canvas, e);
      s.dragging.curX = pt.x;
      s.dragging.curY = pt.y;
      drawFourCamSlotCanvas(slotKey);
    });
    const finishDrag = async () => {
      const s = fourCamState.slots[slotKey];
      if (!s.dragging) return;
      const { startX, startY, curX, curY } = s.dragging;
      s.dragging = null;
      const rx1 = Math.max(0, Math.round(Math.min(startX, curX)));
      const ry1 = Math.max(0, Math.round(Math.min(startY, curY)));
      const rx2 = Math.min(canvas.width, Math.round(Math.max(startX, curX)));
      const ry2 = Math.min(canvas.height, Math.round(Math.max(startY, curY)));
      if ((rx2 - rx1) >= 12 && (ry2 - ry1) >= 12) {
        s.customRoi = [rx1, ry1, rx2, ry2];
        if (s.source === 'camera' && s.polling && s.cameraId) await pollDualSlotLive(slotKey, s.cameraId);
        await refreshFourCamAnalysis();
      } else {
        drawFourCamSlotCanvas(slotKey);
      }
    };
    canvas.addEventListener('mouseup', finishDrag);
    canvas.addEventListener('mouseleave', () => {
      const s = fourCamState.slots[slotKey];
      if (s.dragging) {
        s.dragging = null;
        drawFourCamSlotCanvas(slotKey);
      }
    });
  }
}

function initDualCamTester() {
  document.querySelectorAll('.ai-source-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const slotKey = btn.dataset.slot;
      const source = btn.dataset.source;
      if (slotKey && source && fourCamState.slots[slotKey]) setDualSlotSource(slotKey, source);
    });
  });

  FOUR_CAM_SLOTS.forEach(wireSlotInteractions);

  els.aiDualResetBtn?.addEventListener('click', resetAllFourSlots);
  els.aiFourExitBlurToggle?.addEventListener('change', () => {
    syncExitBlurVisual();
    refreshFourCamAnalysis();
  });

  els.aiDemoCarMatch?.addEventListener('click', () => loadDemoPreset('car_match'));
  els.aiDemoCarDiff?.addEventListener('click', () => loadDemoPreset('car_diff'));
  els.aiDemoMotoMatch?.addEventListener('click', () => loadDemoPreset('moto_match'));
  els.aiDemoMotoDiff?.addEventListener('click', () => loadDemoPreset('moto_diff'));

  document.addEventListener('paste', (e) => {
    const setupActive = document.querySelector('[data-view-panel="setup"]')?.classList.contains('is-active');
    const aiSubpanelActive = document.querySelector('[data-setup-panel="ai"]')?.classList.contains('is-active');
    if (!setupActive || !aiSubpanelActive) return;
    const activeEl = document.activeElement;
    if (activeEl && (activeEl.tagName === 'TEXTAREA' || activeEl.isContentEditable || (activeEl.tagName === 'INPUT' && !['file', 'checkbox', 'button'].includes(activeEl.type)))) {
      return;
    }
    const blob = extractClipboardImageFile(e);
    if (!blob) return;
    e.preventDefault();
    if (currentAiSubtab === 'plate') {
      handleImageFile(blob);
      return;
    }
    if (currentAiSubtab === 'slot') {
      handleSlotLabImageFile(blob);
      return;
    }
    if (currentAiSubtab === 'color') {
      handleDualSlotImage(fourCamState.activeSlot || 'entry_front', blob);
    }
  });

  resetComparisonSummary();
}

export function initAi() {
  els.aiUploadForm?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const file = els.aiModelFile.files?.[0];
    if (!file) return;
    const submitBtn = ev.submitter || els.aiUploadForm.querySelector('[type="submit"]');
    try {
      const form = new FormData();
      form.append('file', file);
      const result = await withButtonBusy(submitBtn, 'Uploading…', () =>
        api('/api/v1/ai/models', { method: 'POST', body: form, timeoutMs: 60000 })
      );
      notify(`Model uploaded: ${result.filename}`, 'success');
      els.aiUploadForm.reset();
      await refreshAiStatus();
    } catch (err) {
      notify(`Upload failed: ${err.message}`, 'error');
    }
  });

  els.aiReloadModelsBtn?.addEventListener('click', async () => {
    try {
      const res = await withButtonBusy(els.aiReloadModelsBtn, 'Reloading…', () =>
        api('/api/v1/ai/reload', { method: 'POST', timeoutMs: 60000 })
      );
      notify(
        res?.recognizer_ready ? 'AI models reloaded' : 'Reloaded (waiting for plate/OCR models)',
        res?.recognizer_ready ? 'success' : 'warn'
      );
      await refreshAiStatus();
    } catch (err) {
      notify(`Model reload failed: ${err.message}`, 'error');
    }
  });

  els.aiLiveStartBtn?.addEventListener('click', startAiLiveTest);
  els.aiLiveStopBtn?.addEventListener('click', stopAiLiveTest);

  initAiSubtabs();
  initImageTester();
  initSlotLab({ bindImageDropEvents });
  initDualCamTester();
}
