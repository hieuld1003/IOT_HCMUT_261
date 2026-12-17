// Live Operations KPIs, Hardware status alert, and Lot Occupancy cards.
import { api, tzOffsetMinutes } from '../api.js';
import { els } from '../dom.js';
import { fmtMoney, occClass, occRate, escapeHtml } from '../ui.js';

export function updatePendingKpi(count) {
  const n = Number(count || 0);
  if (els.mPendingReview) els.mPendingReview.textContent = String(n);
  if (els.mPendingSub) {
    els.mPendingSub.textContent = n > 0
      ? `${n} case(s) waiting for manual check`
      : 'All clear — no exceptions waiting';
  }
  if (els.kpiPendingCard) {
    els.kpiPendingCard.classList.toggle('is-alert-warn', n > 0);
  }
}

function renderHardwareKpi(summary, diag) {
  if (!els.mHardwareVal) return;
  const camOn = Number(summary?.cameras_enabled ?? diag?.cameras?.enabled ?? 0);
  const camTotal = Number(summary?.cameras_total ?? diag?.cameras?.total ?? 0);
  els.mHardwareVal.textContent = `${camOn} / ${camTotal} Cams`;

  let issue = false;
  let subText = 'Monitoring hardware...';

  if (diag) {
    const dbOk = Boolean(diag.db?.ok);
    const streaming = Number(diag.cameras?.streaming || 0);
    const reconnecting = Number(diag.cameras?.reconnecting || 0);
    const rfidEnabled = Boolean(diag.rfid_usb?.enabled);
    const lotReaders = Object.values(diag.rfid_usb?.lot_readers || {});
    const allReaders = [
      ...(diag.rfid_usb?.default_reader ? [diag.rfid_usb.default_reader] : []),
      ...lotReaders
    ];
    const rfidLive = allReaders.filter((r) => Boolean(r?.connected)).length;
    const rfidTotal = allReaders.length;

    const rfidText = !rfidEnabled
      ? 'RFID USB: Off'
      : rfidTotal > 0
        ? `RFID USB: ${rfidLive}/${rfidTotal}`
        : 'RFID USB: Ready';

    subText = `Streams: ${streaming} · ${rfidText}`;
    if (!dbOk) {
      issue = true;
      subText = `Database warning · ${rfidText}`;
    } else if (camTotal > 0 && camOn === 0) {
      issue = true;
    } else if (reconnecting > 0) {
      issue = true;
      subText = `${reconnecting} cam reconnecting · ${rfidText}`;
    } else if (rfidEnabled && rfidTotal > 0 && rfidLive < rfidTotal) {
      issue = true;
    }
  } else {
    subText = camTotal > 0 && camOn === 0 ? 'All cameras disabled' : 'Click to inspect cameras & USB RFID';
    issue = camTotal > 0 && camOn === 0;
  }

  if (els.mHardwareSub) els.mHardwareSub.textContent = subText;
  if (els.kpiHardwareCard) {
    els.kpiHardwareCard.classList.toggle('is-alert-danger', issue);
  }
}

export async function refreshDashboard() {
  const [summary, diag] = await Promise.all([
    api(`/api/v1/dashboard/summary?tz_offset=${tzOffsetMinutes()}`),
    api('/api/v1/dashboard/diagnostics').catch(() => null)
  ]);

  const occupied = Number(summary.total_occupied ?? summary.active_sessions ?? 0);
  const capacity = Number(summary.total_capacity ?? 0);
  const rate = Number(summary.occupancy_rate || 0);

  if (els.mParkedCap) els.mParkedCap.textContent = `${occupied} / ${capacity}`;
  if (els.mOccupancyText) {
    els.mOccupancyText.textContent = `${rate}% occupied · ${summary.active_sessions} active`;
  }
  if (els.mOccupancyBar) els.mOccupancyBar.style.width = `${Math.min(100, rate)}%`;
  if (els.mRevenue) els.mRevenue.textContent = fmtMoney(summary.today_revenue, summary.currency);
  if (els.mRevenueSub) {
    els.mRevenueSub.textContent = `${summary.today_checkins || 0} in · ${summary.today_checkouts || 0} out today`;
  }

  renderHardwareKpi(summary, diag);
}

export function renderOverviewLots(lots) {
  if (!els.overviewLotList) return;
  if (!lots || !lots.length) {
    els.overviewLotList.innerHTML = '<p class="empty">No parking lots configured. Open Setup &amp; System → Parking Lots to add one.</p>';
    return;
  }
  els.overviewLotList.innerHTML = '';
  for (const lot of lots) {
    const occ = Number(lot.occupied || 0);
    const cap = Number(lot.capacity || 0);
    const rate = occRate(occ, cap);
    const row = document.createElement('div');
    row.className = 'occ-row is-clickable';
    row.title = `Select ${lot.name} on Gate Station`;
    row.innerHTML = `
      <div class="occ-name">${escapeHtml(lot.name)}</div>
      <div class="occ-track"><div class="occ-fill ${occClass(rate)}" style="width:${rate}%"></div></div>
      <div class="occ-meta mono"><strong>${occ}</strong>/${cap} · ${rate}%</div>
    `;
    row.addEventListener('click', () => {
      window.dispatchEvent(new CustomEvent('scp:open-lot', { detail: { lotId: lot.id } }));
    });
    els.overviewLotList.appendChild(row);
  }
}

export function initOverview() {
  const openHardwareSetup = () => {
    window.dispatchEvent(new CustomEvent('scp:open-setup-tab', { detail: { subtab: 'cameras' } }));
  };
  els.kpiHardwareCard?.addEventListener('click', openHardwareSetup);
  els.kpiHardwareCard?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      openHardwareSetup();
    }
  });
  els.liveManageLotsBtn?.addEventListener('click', () => {
    window.dispatchEvent(new CustomEvent('scp:open-setup-tab', { detail: { subtab: 'lots' } }));
  });
}

export function refreshOverviewMetrics() {
  return refreshDashboard();
}
