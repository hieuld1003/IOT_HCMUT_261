// Analytics -> Reports: KPIs + theme-aware Canvas bar charts.
import { api, tzOffsetMinutes } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import { notify, fmtDuration, fmtMoney, escapeHtml } from '../ui.js';

const CHART_HEIGHT = 240;
let lastStats = null;
const chartHitTargets = new WeakMap();

export function populateLotFilter(lots) {
  if (!els.reportsLotFilter) return;
  const prev = els.reportsLotFilter.value;
  els.reportsLotFilter.innerHTML = '<option value="">All Lots</option>';
  for (const lot of lots || []) {
    const opt = document.createElement('option');
    opt.value = String(lot.id);
    opt.textContent = lot.name;
    els.reportsLotFilter.appendChild(opt);
  }
  if (prev && Array.from(els.reportsLotFilter.options).some((o) => o.value === prev)) {
    els.reportsLotFilter.value = prev;
  }
}

function getChartTheme() {
  const styles = getComputedStyle(document.documentElement);
  return {
    grid: styles.getPropertyValue('--line').trim() || '#e2e8f0',
    muted: styles.getPropertyValue('--muted').trim() || '#64748b',
    text: styles.getPropertyValue('--text').trim() || '#0f172a',
    entry: styles.getPropertyValue('--green').trim() || '#059669',
    exit: styles.getPropertyValue('--accent').trim() || '#0284c7'
  };
}

function prepareCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || canvas.parentElement.clientWidth || 600;
  const cssH = CHART_HEIGHT;
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  return { ctx, w: cssW, h: cssH };
}

function computeNiceAxis(rawMax) {
  const m = Math.max(1, Number(rawMax || 0));
  if (m <= 4) {
    return { niceMax: m, steps: m };
  }
  const roughStep = m / 4;
  const mag = 10 ** Math.floor(Math.log10(roughStep));
  const norm = roughStep / mag;
  const stepUnit = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10;
  const step = Math.max(1, stepUnit * mag);
  const steps = Math.max(1, Math.ceil(m / step));
  return { niceMax: step * steps, steps };
}

function drawAxes(ctx, w, h, pad, rawMax, theme) {
  const { niceMax, steps } = computeNiceAxis(rawMax);
  ctx.strokeStyle = theme.grid;
  ctx.fillStyle = theme.muted;
  ctx.font = '11px Calibri, Segoe UI, sans-serif';
  ctx.lineWidth = 1;
  for (let i = 0; i <= steps; i += 1) {
    const y = pad.top + (h - pad.top - pad.bottom) * (i / steps);
    const val = Math.round(niceMax * (1 - i / steps));
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(w - pad.right, y);
    ctx.stroke();
    ctx.fillText(String(val), 6, y + 3);
  }
  return niceMax;
}

function ensureTooltip(canvas) {
  const wrap = canvas.parentElement;
  if (!wrap) return null;
  let tip = wrap.querySelector('.chart-hover-tip');
  if (!tip) {
    tip = document.createElement('div');
    tip.className = 'chart-hover-tip';
    tip.style.cssText = 'position:absolute;pointer-events:none;display:none;background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:5px 9px;font-size:0.76rem;box-shadow:var(--shadow-sm);z-index:20;color:var(--text);white-space:nowrap;';
    wrap.appendChild(tip);
    canvas.addEventListener('mousemove', (ev) => {
      const targets = chartHitTargets.get(canvas) || [];
      const rect = canvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const hit = targets.find((t) => x >= t.x0 && x <= t.x1);
      if (!hit) {
        tip.style.display = 'none';
        return;
      }
      tip.innerHTML = hit.html;
      tip.style.display = 'block';
      const tipX = Math.min(wrap.clientWidth - tip.offsetWidth - 6, Math.max(6, x - tip.offsetWidth / 2));
      tip.style.left = `${tipX}px`;
      tip.style.top = '8px';
    });
    canvas.addEventListener('mouseleave', () => {
      tip.style.display = 'none';
    });
  }
  return tip;
}

function drawGroupedBars(canvas, labels, seriesA, seriesB, revenues = []) {
  if (!canvas) return;
  const theme = getChartTheme();
  const { ctx, w, h } = prepareCanvas(canvas);
  const pad = { top: 20, right: 12, bottom: 26, left: 34 };
  const rawMax = Math.max(1, ...seriesA, ...seriesB);
  const axisMax = drawAxes(ctx, w, h, pad, rawMax, theme);
  ensureTooltip(canvas);

  const plotW = w - pad.left - pad.right;
  const plotH = h - pad.top - pad.bottom;
  const groupW = plotW / Math.max(1, labels.length);
  const barW = Math.max(4, Math.min(18, groupW / 3));
  const targets = [];

  for (let i = 0; i < labels.length; i += 1) {
    const cx = pad.left + groupW * i + groupW / 2;
    const aH = (seriesA[i] / axisMax) * plotH;
    const bH = (seriesB[i] / axisMax) * plotH;
    ctx.fillStyle = theme.entry;
    ctx.fillRect(cx - barW - 1, pad.top + plotH - aH, barW, aH);
    ctx.fillStyle = theme.exit;
    ctx.fillRect(cx + 1, pad.top + plotH - bH, barW, bH);

    if (labels.length <= 16) {
      ctx.font = '10px Calibri, Segoe UI, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillStyle = theme.muted;
      if (seriesA[i] > 0) ctx.fillText(String(seriesA[i]), cx - barW / 2 - 1, pad.top + plotH - aH - 3);
      if (seriesB[i] > 0) ctx.fillText(String(seriesB[i]), cx + barW / 2 + 1, pad.top + plotH - bH - 3);
    }

    if (labels.length <= 16 || i % 2 === 0) {
      ctx.fillStyle = theme.muted;
      ctx.font = '11px Calibri, Segoe UI, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(labels[i], cx, h - 8);
      ctx.textAlign = 'left';
    }
    const revStr = revenues[i] != null ? ` · Rev: ${Number(revenues[i]).toLocaleString('en-US')}` : '';
    targets.push({
      x0: pad.left + groupW * i,
      x1: pad.left + groupW * (i + 1),
      html: `<strong>${escapeHtml(labels[i])}</strong> · In: ${seriesA[i]} · Out: ${seriesB[i]}${escapeHtml(revStr)}`
    });
  }
  chartHitTargets.set(canvas, targets);
}

function drawBars(canvas, labels, values) {
  if (!canvas) return;
  const theme = getChartTheme();
  const { ctx, w, h } = prepareCanvas(canvas);
  const pad = { top: 20, right: 12, bottom: 26, left: 34 };
  const rawMax = Math.max(1, ...values);
  const axisMax = drawAxes(ctx, w, h, pad, rawMax, theme);
  ensureTooltip(canvas);

  const plotW = w - pad.left - pad.right;
  const plotH = h - pad.top - pad.bottom;
  const slot = plotW / Math.max(1, values.length);
  const barW = Math.max(4, slot * 0.62);
  const targets = [];

  for (let i = 0; i < values.length; i += 1) {
    const cx = pad.left + slot * i + slot / 2;
    const bH = (values[i] / axisMax) * plotH;
    ctx.fillStyle = theme.exit;
    ctx.fillRect(cx - barW / 2, pad.top + plotH - bH, barW, bH);
    if (values[i] > 0) {
      ctx.fillStyle = theme.muted;
      ctx.font = '10px Calibri, Segoe UI, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(String(values[i]), cx, pad.top + plotH - bH - 3);
    }
    if (i % 2 === 0) {
      ctx.fillStyle = theme.muted;
      ctx.font = '11px Calibri, Segoe UI, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(labels[i], cx, h - 8);
      ctx.textAlign = 'left';
    }
    targets.push({
      x0: pad.left + slot * i,
      x1: pad.left + slot * (i + 1),
      html: `<strong>${String(i).padStart(2, '0')}:00</strong> · Entries: ${values[i]}`
    });
  }
  chartHitTargets.set(canvas, targets);
}

function renderReports(stats) {
  lastStats = stats;
  els.rpRevenue.textContent = fmtMoney(stats.total_revenue, stats.currency);
  els.rpSessions.textContent = stats.total_sessions;
  els.rpAvgDuration.textContent = fmtDuration(stats.avg_duration_minutes);

  let peakHour = 0;
  let peakVal = -1;
  stats.by_hour.forEach((v, h) => {
    if (v > peakVal) { peakVal = v; peakHour = h; }
  });
  els.rpPeakHour.textContent = peakVal > 0 ? `${String(peakHour).padStart(2, '0')}:00` : '-';

  const dailyLabels = stats.daily.map((d) => d.date.slice(5));
  drawGroupedBars(
    els.dailyChartCanvas,
    dailyLabels,
    stats.daily.map((d) => d.checkins),
    stats.daily.map((d) => d.checkouts),
    stats.daily.map((d) => d.revenue)
  );
  const hourLabels = stats.by_hour.map((_, h) => String(h));
  drawBars(els.hourChartCanvas, hourLabels, stats.by_hour);
}

export async function refreshReports() {
  const days = Number(els.reportsDays?.value || 7);
  const lotId = els.reportsLotFilter?.value || '';
  const params = new URLSearchParams({
    days: String(days),
    tz_offset: String(tzOffsetMinutes())
  });
  if (lotId) params.set('lot_id', lotId);
  const stats = await api(`/api/v1/dashboard/stats?${params.toString()}`);
  renderReports(stats);
}

export function initReports() {
  els.reportsDays?.addEventListener('change', () => {
    refreshReports().catch((err) => notify(`Reports error: ${err.message}`, 'error'));
  });
  els.reportsLotFilter?.addEventListener('change', () => {
    refreshReports().catch((err) => notify(`Reports error: ${err.message}`, 'error'));
  });
  els.reportsRefreshBtn?.addEventListener('click', () => {
    refreshReports()
      .then(() => notify('Reports refreshed', 'success'))
      .catch((err) => notify(`Reports error: ${err.message}`, 'error'));
  });

  const redraw = () => {
    if (appState.currentView === 'analytics' && appState.analyticsTab === 'reports' && lastStats) {
      renderReports(lastStats);
    }
  };
  window.addEventListener('resize', redraw);
  window.addEventListener('themechange', redraw);
}
