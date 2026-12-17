// Shared UI utilities: notifications, animated toast stack, persistent history, formatters, and translators.
import { API_BASE, getToken } from './api.js';
import { appState } from './state.js';
import { els } from './dom.js';

const NOTIF_STORAGE_KEY = 'scp_notifications_v1';
const MAX_NOTIF_HISTORY = 150;
const MAX_VISIBLE_TOASTS = 3;
let lastDedupMsg = '';
let lastDedupAt = 0;

const HTML_ESCAPE_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

export const STREAM_STATUS_LABELS = {
  connecting: 'Connecting…',
  webrtc: 'WebRTC',
  jpeg: 'JPEG',
  error: 'Offline'
};

export function setStreamStatusChip(el, mode) {
  if (!el) return;
  el.className = `stream-status ${mode ? `mode-${mode}` : 'mode-none'}`;
  el.textContent = mode ? (STREAM_STATUS_LABELS[mode] || '') : '';
}

function readStoredNotifications() {
  try {
    const raw = localStorage.getItem(NOTIF_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writeStoredNotifications(list) {
  try {
    localStorage.setItem(NOTIF_STORAGE_KEY, JSON.stringify(list.slice(0, MAX_NOTIF_HISTORY)));
  } catch {
    // ignore quota errors
  }
  window.dispatchEvent(new CustomEvent('notificationschange'));
}

export function getNotifications() {
  return readStoredNotifications();
}

export function getUnreadNotificationCount() {
  return readStoredNotifications().filter((n) => !n.read).length;
}

export function markAllNotificationsRead() {
  const list = readStoredNotifications().map((n) => ({ ...n, read: true }));
  writeStoredNotifications(list);
}

export function clearNotificationHistory() {
  writeStoredNotifications([]);
}

function spawnAnimatedToast(message, type = 'info') {
  const stack = document.getElementById('toastStack');
  if (!stack) return;

  while (stack.children.length >= MAX_VISIBLE_TOASTS) {
    stack.lastElementChild?.remove();
  }

  const normalizedType = ['success', 'warn', 'error', 'info'].includes(type) ? type : 'info';
  const durationMs = normalizedType === 'error' ? 6500 : normalizedType === 'warn' ? 4500 : 3200;

  const toast = document.createElement('div');
  toast.className = `toast-item is-${normalizedType}`;
  toast.style.setProperty('--toast-ms', `${durationMs}ms`);
  toast.innerHTML = `
    <div class="toast-body">
      <span class="notif-dot is-${normalizedType}"></span>
      <div class="toast-msg">${escapeHtml(message)}</div>
      <button type="button" class="toast-close" aria-label="Dismiss notification">&times;</button>
    </div>
    <div class="toast-progress-track">
      <div class="toast-progress-bar"></div>
    </div>
  `;

  let timer = null;
  let remaining = durationMs;
  let startedAt = Date.now();
  const dismiss = () => {
    if (toast.dataset.leaving === '1') return;
    toast.dataset.leaving = '1';
    if (timer) clearTimeout(timer);
    toast.classList.add('is-leaving');
    setTimeout(() => toast.remove(), 190);
  };

  timer = setTimeout(dismiss, durationMs);
  toast.addEventListener('mouseenter', () => {
    if (timer) clearTimeout(timer);
    remaining -= Date.now() - startedAt;
  });
  toast.addEventListener('mouseleave', () => {
    startedAt = Date.now();
    timer = setTimeout(dismiss, Math.max(700, remaining));
  });
  toast.querySelector('.toast-close')?.addEventListener('click', dismiss);

  stack.prepend(toast);
}

export function notify(message, type = 'info') {
  const msg = String(message || '').trim();
  if (!msg) return;

  // Keep #globalNotice updated (visually-hidden aria-live) for screen readers & Playwright assertions.
  if (els.globalNotice) {
    els.globalNotice.textContent = msg;
    els.globalNotice.dataset.level = type;
  }

  const now = Date.now();
  const signature = `${type}:${msg}`;
  if (signature === lastDedupMsg && now - lastDedupAt < 650) {
    return;
  }
  lastDedupMsg = signature;
  lastDedupAt = now;

  const current = readStoredNotifications();
  current.unshift({
    id: `${now}-${Math.random().toString(36).slice(2, 7)}`,
    message: msg,
    type,
    timestamp: new Date(now).toISOString(),
    read: false
  });
  writeStoredNotifications(current);
  spawnAnimatedToast(msg, type);
}

export async function withButtonBusy(button, busyLabel, fn) {
  if (!button) return fn();
  const prevHtml = button.innerHTML;
  const prevDisabled = button.disabled;
  const titleEl = button.querySelector('strong');
  button.disabled = true;
  if (busyLabel) {
    if (titleEl) titleEl.textContent = busyLabel;
    else button.textContent = busyLabel;
  }
  try {
    return await fn();
  } finally {
    button.disabled = prevDisabled;
    button.innerHTML = prevHtml;
  }
}

export function showScanTick(message = 'RFID scan accepted') {
  spawnAnimatedToast(message, 'success');
}

export function fmtDate(ts) {
  if (!ts) return '-';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '-';
  return d.toLocaleString('en-GB', {
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false
  });
}

export function fmtTimeShort(ts) {
  if (!ts) return '-';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '-';
  return d.toLocaleTimeString('en-GB', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false
  });
}

export function fmtMoney(amount, currency = '') {
  const n = Number(amount || 0);
  const rawCurr = String(currency || '').trim();
  const unit = rawCurr === 'đ' || rawCurr === '₫' ? 'VND' : rawCurr;
  return `${n.toLocaleString('en-US')}${unit ? ' ' + unit : ''}`;
}

export function fmtDuration(minutes) {
  const m = Math.max(0, Math.round(Number(minutes || 0)));
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return rem ? `${h}h ${String(rem).padStart(2, '0')}m` : `${h}h`;
}

// Map backend Vietnamese vehicle type names to concise English.
const VEHICLE_TYPE_MAP = {
  'ô tô': 'Car',
  'xe máy': 'Motorbike',
  'xe tải': 'Truck',
  'xe buýt': 'Bus',
  'xe van': 'Van',
  'xe đạp': 'Bicycle',
  'car': 'Car',
  'motorcycle': 'Motorbike',
  'motorbike': 'Motorbike',
  'truck': 'Truck',
  'bus': 'Bus',
  'van': 'Van',
  'bicycle': 'Bicycle',
  'không xác định': 'Unknown'
};

export function translateVehicleType(raw) {
  if (!raw) return '-';
  const key = String(raw).trim().toLowerCase();
  return VEHICLE_TYPE_MAP[key] || String(raw);
}

// Map backend Vietnamese color labels to concise English + hex swatch.
const VEHICLE_COLOR_MAP = {
  'trắng': { label: 'White', hex: '#f8fafc' },
  'đen': { label: 'Black', hex: '#1e293b' },
  'xám / bạc': { label: 'Silver / Gray', hex: '#94a3b8' },
  'xám': { label: 'Gray', hex: '#94a3b8' },
  'bạc': { label: 'Silver', hex: '#cbd5e1' },
  'be / kem': { label: 'Beige', hex: '#e7d7b9' },
  'be': { label: 'Beige', hex: '#e7d7b9' },
  'đỏ': { label: 'Red', hex: '#dc2626' },
  'hồng': { label: 'Pink', hex: '#ec4899' },
  'cam': { label: 'Orange', hex: '#f97316' },
  'vàng': { label: 'Yellow', hex: '#eab308' },
  'nâu': { label: 'Brown', hex: '#92400e' },
  'xanh dương': { label: 'Blue', hex: '#2563eb' },
  'xanh lá': { label: 'Green', hex: '#16a34a' },
  'tím': { label: 'Purple', hex: '#9333ea' },
  'không xác định': { label: 'Unknown', hex: '#94a3b8' },
  'white': { label: 'White', hex: '#f8fafc' },
  'black': { label: 'Black', hex: '#1e293b' },
  'silver': { label: 'Silver / Gray', hex: '#94a3b8' },
  'gray': { label: 'Silver / Gray', hex: '#94a3b8' },
  'grey': { label: 'Silver / Gray', hex: '#94a3b8' },
  'beige': { label: 'Beige', hex: '#e7d7b9' },
  'red': { label: 'Red', hex: '#dc2626' },
  'pink': { label: 'Pink', hex: '#ec4899' },
  'orange': { label: 'Orange', hex: '#f97316' },
  'yellow': { label: 'Yellow', hex: '#eab308' },
  'brown': { label: 'Brown', hex: '#92400e' },
  'blue': { label: 'Blue', hex: '#2563eb' },
  'green': { label: 'Green', hex: '#16a34a' },
  'purple': { label: 'Purple', hex: '#9333ea' },
  'unknown': { label: 'Unknown', hex: '#94a3b8' }
};

export function translateVehicleColor(raw) {
  if (!raw) return '-';
  const key = String(raw).trim().toLowerCase();
  return VEHICLE_COLOR_MAP[key]?.label || String(raw);
}

export function colorSwatchHex(raw) {
  if (!raw) return '#94a3b8';
  const key = String(raw).trim().toLowerCase();
  return VEHICLE_COLOR_MAP[key]?.hex || '#94a3b8';
}

export function renderColorBadge(raw) {
  if (!raw) return '<span class="muted">-</span>';
  const label = translateVehicleColor(raw);
  const hex = colorSwatchHex(raw);
  return `<span style="display:inline-flex;align-items:center;gap:6px;"><span class="color-dot" style="background:${hex};"></span>${escapeHtml(label)}</span>`;
}

// Clean inline SVG placeholder so <img> never renders a broken-image icon when no snapshot exists.
export const EMPTY_SNAPSHOT_SRC =
  'data:image/svg+xml;utf8,'
  + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200">'
    + '<rect width="320" height="200" fill="none"/>'
    + '<rect x="132" y="66" width="56" height="40" rx="6" fill="none" stroke="#64748b" stroke-width="2"/>'
    + '<circle cx="160" cy="86" r="10" fill="none" stroke="#64748b" stroke-width="2"/>'
    + '<text x="160" y="132" fill="#94a3b8" font-family="Segoe UI,sans-serif" font-size="13" text-anchor="middle">No snapshot</text>'
    + '</svg>'
  );

const VN_CHAR_RE = /[\u00C0-\u00FF\u0102\u0103\u0110\u0111\u0128\u0129\u0168\u0169\u01A0\u01A1\u01AF\u01B0\u1EA0-\u1EF9]/;

export function translateDecisionReason(reason, decision = '') {
  const raw = String(reason || '').trim();
  if (!raw) {
    if (decision === 'auto_open') return 'Verified match — barrier auto-opened.';
    if (decision === 'soc_approved') return 'Approved by operator — barrier opened.';
    if (decision === 'soc_rejected') return 'Held by operator for inspection.';
    if (decision === 'soc_pending') return 'Requires operator verification.';
    return 'Waiting for gate event';
  }
  if (!VN_CHAR_RE.test(raw)) return raw;
  const low = raw.toLowerCase();
  if (low.includes('chưa đọc được biển số') && (low.includes('cổng vào') || low.includes('camera vào'))) {
    return 'Entry camera could not read plate — gate kept closed.';
  }
  if (low.includes('chưa đọc được biển số')) return 'Exit camera could not read plate — pending operator review.';
  if (low.includes('đang ở trong bãi') || low.includes('trùng biển')) {
    return 'Vehicle plate already active inside lot — duplicate entry denied.';
  }
  if (low.includes('không khớp thẻ đăng ký')) return 'Entry plate does not match registered RFID card — gate kept closed.';
  if (low.includes('đã đầy')) return 'Parking lot is full — entry denied.';
  if (low.includes('đang bị khóa')) return 'RFID card is disabled — entry denied.';
  if (low.includes('bãi đỗ đã bị xóa')) return 'Parking lot was deleted.';
  if (low.includes('reset')) return 'Parking lot state reset cleanly.';
  if (low.includes('khớp cổng vào')) return 'Entry plate verified — barrier opened.';
  if (low.includes('không khớp biển số') || low.includes('lệch biển')) return 'Exit plate does not match entry plate — pending review.';
  if (low.includes('lệch màu') || low.includes('khác màu')) return 'Vehicle color mismatch between entry and exit — pending review.';
  if (low.includes('loại xe')) return 'Vehicle type mismatch between entry and exit — pending review.';
  if (low.includes('quẹt thẻ rfid hợp lệ')) return 'Valid RFID card at exit gate — barrier opened.';
  if (low.includes('khớp') && low.includes('mở cổng')) return 'Entry/Exit attributes matched — barrier auto-opened.';
  if (low.includes('duyệt') || low.includes('xác nhận')) return 'Approved by operator — remote barrier opened.';
  if (low.includes('từ chối') || low.includes('giữ xe')) return 'Vehicle held by operator for manual inspection.';
  if (low.includes('vào bãi') || low.includes('ghi nhận vào')) return 'Entry recorded — barrier opened.';
  if (decision === 'auto_open') return 'Verified match — barrier auto-opened.';
  if (decision === 'soc_pending') return 'Mismatch detected — pending operator verification.';
  if (decision === 'soc_approved') return 'Approved by operator — barrier opened.';
  if (decision === 'soc_rejected') return 'Vehicle held by operator.';
  return 'Gate decision logged.';
}

export function cleanPlateValue(raw) {
  const s = String(raw ?? '').trim();
  if (!s || s === '__NONE__') return '';
  return s;
}

export function translateLogMessage(message) {
  let msg = String(message || '');
  msg = msg.replace(/\b__NONE__\b/g, '-');
  msg = msg.replace(/^XE VÀO:/i, 'ENTRY:');
  msg = msg.replace(/^XE RA:/i, 'EXIT:');
  msg = msg.replace(/^Biển số:/i, 'Plate:');
  msg = msg.replace(/^Quẹt thẻ/i, 'RFID scan');
  msg = msg.replace(/^Thêm camera/i, 'Added camera');
  msg = msg.replace(/^Xóa camera/i, 'Removed camera');
  return msg;
}

export function translateApiMessage(message, fallback = '') {
  const raw = String(message || '').trim();
  if (!raw) return fallback;
  if (!VN_CHAR_RE.test(raw)) return raw;
  const low = raw.toLowerCase();
  if (low.includes('mở cổng') && low.includes('vào')) return 'Entry barrier command sent';
  if (low.includes('mở cổng') && low.includes('ra')) return 'Exit barrier command sent';
  if (low.includes('mở cổng')) return 'Remote barrier command sent';
  if (low.includes('duyệt')) return 'Approved and gate opened';
  if (low.includes('từ chối') || low.includes('giữ xe')) return 'Vehicle held for inspection';
  return fallback || raw;
}

// Keep backend-issued short-lived snapshot token intact; only append auth token if absent.
function withToken(url) {
  if (url.includes('token=')) return url;
  const token = getToken();
  if (!token) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

export function absoluteApiUrl(path) {
  if (!path) return '';
  if (path.startsWith('http://') || path.startsWith('https://')) return withToken(path);
  return withToken(`${API_BASE}${path}`);
}

export function absoluteApiUrlNoCache(path) {
  const base = absoluteApiUrl(path);
  if (!base) return '';
  const sep = base.includes('?') ? '&' : '?';
  return `${base}${sep}_ts=${Date.now()}`;
}

export function cameraNameById(cameraId) {
  const cam = appState.cameras.find((x) => x.id === cameraId);
  return cam ? `${cam.name} (#${cam.id})` : '-';
}

export function occRate(occupied, capacity) {
  const cap = Number(capacity || 0);
  if (cap <= 0) return 0;
  return Math.min(100, Math.round((Number(occupied || 0) / cap) * 100));
}

export function occClass(rate) {
  if (rate >= 90) return 'is-high';
  if (rate >= 60) return 'is-mid';
  return '';
}
