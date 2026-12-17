// RFID Cards view: card registry (search/edit/delete), test event sender, and deduplicated RFID event log.
import { api } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import {
  notify,
  showScanTick,
  fmtDate,
  fmtTimeShort,
  fmtMoney,
  fmtDuration,
  escapeHtml,
  cleanPlateValue,
  withButtonBusy
} from '../ui.js';
import { confirmDialog } from '../confirm-dialog.js';

const MAX_SEEN_KEYS = 500;
const seenCaptureEventKeys = new Set();
const seenRejectedEventKeys = new Set();
const hooks = { onEvent: null, onCardsChanged: null };

let hasSyncedInitialLogs = false;

function trackBoundedKey(setObj, key) {
  if (setObj.has(key)) return false;
  if (setObj.size >= MAX_SEEN_KEYS) {
    const oldest = setObj.values().next().value;
    if (oldest !== undefined) setObj.delete(oldest);
  }
  setObj.add(key);
  return true;
}

export const RFID_STATUS_LABELS = {
  checked_in: 'Checked In',
  checked_out: 'Checked Out',
  already_in: 'Already Inside (ignored)',
  not_found: 'No Active Session',
  plate_mismatch: 'Plate Mismatch',
  session_in: 'Vehicle Entered',
  session_out: 'Vehicle Exited'
};

const REJECTED_STATUSES = new Set(['already_in', 'not_found', 'plate_mismatch']);

export function renderRfidLogs() {
  els.rfidLogBody.innerHTML = '';
  if (!appState.rfidLogs.length) {
    els.rfidLogBody.innerHTML = '<tr><td colspan="4" class="empty">No RFID events yet</td></tr>';
    return;
  }
  for (const item of appState.rfidLogs) {
    const tr = document.createElement('tr');
    const statusLabel = RFID_STATUS_LABELS[item.status] || item.status;
    tr.innerHTML = `
      <td class="mono" title="${escapeHtml(fmtDate(item.at))}">${fmtTimeShort(item.at)}</td>
      <td class="mono">${escapeHtml(item.card_id)}</td>
      <td class="${REJECTED_STATUSES.has(item.status) ? 'rfid-log-rejected' : ''}">${escapeHtml(statusLabel)}</td>
      <td class="mono">${escapeHtml(cleanPlateValue(item.plate)) || '-'}</td>
    `;
    els.rfidLogBody.appendChild(tr);
  }
}

export async function refreshRfidEventLogs() {
  try {
    const logs = await api('/api/v1/logs?hours=24&limit=80');
    const mapped = [];
    const seenSessionDir = new Set();

    for (const row of logs) {
      if (row.type !== 'rfid_in' && row.type !== 'rfid_out' && row.type !== 'session_in' && row.type !== 'session_out') {
        continue;
      }
      const details = row.details || {};
      const snapshotUrl = details.exit_snapshot_url || details.entry_snapshot_url || null;
      if ((row.type === 'session_in' || row.type === 'session_out') && snapshotUrl) {
        // Dedup key MUST NOT include snapshotUrl because backend rotates snapshot JWT every poll.
        const key = `${row.type}:${details.session_id || '-'}`;
        if (trackBoundedKey(seenCaptureEventKeys, key) && hasSyncedInitialLogs) {
          const dirLabel = row.type === 'session_in' ? 'entry' : 'exit';
          showScanTick(`RFID ${dirLabel} captured`);
          notify(`RFID ${dirLabel} snapshot captured`, 'success');
        }
      }
      if ((row.type === 'rfid_in' || row.type === 'rfid_out') && REJECTED_STATUSES.has(details.result_status)) {
        const key = `reject:${row.type}:${details.card_id}:${row.timestamp}`;
        if (trackBoundedKey(seenRejectedEventKeys, key) && hasSyncedInitialLogs) {
          const label = RFID_STATUS_LABELS[details.result_status] || details.result_status;
          showScanTick(`Card ${details.card_id}: ${label}`);
          notify(`Card ${details.card_id}: ${label}`, 'warn');
        }
      }

      const dir = row.type.endsWith('_out') ? 'out' : 'in';
      const sid = details.session_id;
      if (sid != null && !REJECTED_STATUSES.has(details.result_status)) {
        const dedupRowKey = `${sid}:${dir}`;
        if (seenSessionDir.has(dedupRowKey)) continue;
        seenSessionDir.add(dedupRowKey);
      }

      mapped.push({
        at: row.timestamp,
        card_id: details.card_id || details.rfid_card || '-',
        status: details.result_status || row.type,
        plate: cleanPlateValue(details.plate) || '-'
      });
      if (mapped.length >= 30) break;
    }
    hasSyncedInitialLogs = true;
    appState.rfidLogs = mapped;
    renderRfidLogs();
  } catch (err) {
    if (appState.currentView === 'passes') notify(`RFID logs error: ${err.message}`, 'warn');
  }
}

function openCardEditModal(card) {
  if (!els.rfidCardEditModal) return;
  els.rfidEditCardId.value = card.card_id;
  els.rfidEditPlate.value = cleanPlateValue(card.plate) || '';
  els.rfidEditOwner.value = card.owner_name || '';
  els.rfidEditActive.checked = Boolean(card.is_active);
  els.rfidCardEditModal.classList.remove('is-hidden');
  els.rfidEditPlate.focus();
}

function closeCardEditModal() {
  els.rfidCardEditModal?.classList.add('is-hidden');
}

export async function loadRfidCards() {
  try {
    appState.rfidCards = await api('/api/v1/rfid/cards');
    renderRfidCards();
    hooks.onCardsChanged?.(appState.rfidCards);
  } catch (err) {
    notify(`Failed to load RFID cards: ${err.message}`, 'error');
  }
}

function renderRfidCards() {
  const q = (els.rfidCardSearch?.value || '').trim().toLowerCase();
  const cards = (appState.rfidCards || []).filter((c) => {
    if (!q) return true;
    return (
      String(c.card_id || '').toLowerCase().includes(q)
      || String(c.plate || '').toLowerCase().includes(q)
      || String(c.owner_name || '').toLowerCase().includes(q)
    );
  });

  els.rfidCardBody.innerHTML = '';
  if (!cards.length) {
    els.rfidCardBody.innerHTML = '<tr><td colspan="5" class="empty">No matching RFID cards</td></tr>';
    return;
  }
  for (const card of cards) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="mono" style="font-weight:600;">${escapeHtml(card.card_id)}</td>
      <td class="mono">${escapeHtml(cleanPlateValue(card.plate) || '-')}</td>
      <td>${escapeHtml(card.owner_name) || '-'}</td>
      <td><span class="chip ${card.is_active ? 'chip-in' : 'chip-neutral'}">${card.is_active ? 'Active' : 'Disabled'}</span></td>
      <td>
        <div class="compact-actions">
          <button class="ghost compact-btn use-card-btn" type="button" data-card-id="${escapeHtml(card.card_id)}" title="Fill into Test Event">Use</button>
          <button class="ghost compact-btn edit-card-btn" type="button" data-card-id="${escapeHtml(card.card_id)}">Edit</button>
          <button class="danger-soft compact-btn delete-card-btn" type="button" data-card-id="${escapeHtml(card.card_id)}">Delete</button>
        </div>
      </td>
    `;
    els.rfidCardBody.appendChild(tr);
  }

  for (const btn of els.rfidCardBody.querySelectorAll('.use-card-btn')) {
    btn.addEventListener('click', () => {
      const card = appState.rfidCards.find((c) => c.card_id === btn.dataset.cardId);
      if (!card) return;
      if (els.rfidCard) els.rfidCard.value = card.card_id;
      if (els.rfidPlate) els.rfidPlate.value = '';
      els.rfidCard?.focus();
      notify(`Card ${card.card_id} prefilled`, 'info');
    });
  }

  for (const btn of els.rfidCardBody.querySelectorAll('.edit-card-btn')) {
    btn.addEventListener('click', () => {
      const card = appState.rfidCards.find((c) => c.card_id === btn.dataset.cardId);
      if (card) openCardEditModal(card);
    });
  }

  for (const btn of els.rfidCardBody.querySelectorAll('.delete-card-btn')) {
    btn.addEventListener('click', async () => {
      const cardId = btn.dataset.cardId;
      const agreed = await confirmDialog({
        title: 'Delete RFID Card',
        message: `Delete card ${cardId}?`,
        confirmText: 'Delete',
        tone: 'danger'
      });
      if (!agreed) return;
      try {
        await api(`/api/v1/rfid/cards/${encodeURIComponent(cardId)}`, { method: 'DELETE' });
        notify('Card deleted', 'success');
        await loadRfidCards();
      } catch (err) {
        notify(`Delete failed: ${err.message}`, 'error');
      }
    });
  }
}

export function initRfid(opts = {}) {
  hooks.onEvent = opts.onEvent || null;
  hooks.onCardsChanged = opts.onCardsChanged || null;

  els.rfidCardSearch?.addEventListener('input', renderRfidCards);
  els.rfidCardEditCloseBtn?.addEventListener('click', closeCardEditModal);
  els.rfidCardEditCancelBtn?.addEventListener('click', closeCardEditModal);
  els.rfidCardEditModal?.addEventListener('click', (ev) => {
    if (ev.target === els.rfidCardEditModal) closeCardEditModal();
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.rfidCardEditModal && !els.rfidCardEditModal.classList.contains('is-hidden')) {
      closeCardEditModal();
    }
  });

  els.rfidCardEditForm?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const cardId = els.rfidEditCardId.value.trim();
    const plate = els.rfidEditPlate.value.trim();
    const owner = els.rfidEditOwner.value.trim();
    const isActive = Boolean(els.rfidEditActive.checked);
    if (!cardId || !plate) return;

    const btn = ev.submitter || els.rfidCardEditForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(btn, 'Saving…', () =>
        api(`/api/v1/rfid/cards/${encodeURIComponent(cardId)}`, {
          method: 'PUT',
          body: JSON.stringify({ plate, owner_name: owner || null, is_active: isActive })
        })
      );
      closeCardEditModal();
      notify(`Card ${cardId} updated`, 'success');
      await loadRfidCards();
    } catch (err) {
      notify(`Update failed: ${err.message}`, 'error');
    }
  });

  els.rfidForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const cardId = els.rfidCard.value.trim();
    const direction = els.rfidDirection.value;
    const lotIdRaw = els.rfidLot.value;
    const plate = els.rfidPlate.value.trim();
    const source = els.rfidSource.value.trim() || 'web-rfid-tester';
    if (!cardId) return;

    const btn = ev.submitter || els.rfidForm.querySelector('[type="submit"]');
    try {
      const result = await withButtonBusy(btn, 'Sending…', () => api('/api/v1/rfid-events', {
        method: 'POST',
        body: JSON.stringify({
          card_id: cardId,
          direction,
          lot_id: lotIdRaw ? Number(lotIdRaw) : null,
          plate: plate || null,
          source,
          data: { by: 'web-dashboard' }
        })
      }));

      appState.rfidLogs.unshift({ ...result, at: new Date().toISOString(), card_id: cardId });
      appState.rfidLogs = appState.rfidLogs.slice(0, 30);
      renderRfidLogs();

      const feeText = (result.fee != null)
        ? ` · Fee: ${fmtMoney(result.fee, result.currency || '')}${result.duration_minutes != null ? ' (' + fmtDuration(result.duration_minutes) + ')' : ''}`
        : '';
      const aiText = result.ai_plate_match === true
        ? ' · AI: Plate Match'
        : result.ai_plate_match === false
          ? ` · AI: Plate Mismatch${result.ai_exit_plate ? ` (Read: ${result.ai_exit_plate})` : ''}`
          : '';
      const statusLabel = RFID_STATUS_LABELS[result.status] || result.status;
      const capText = result.snapshot_path ? ' · Photo captured' : '';
      const noticeType = REJECTED_STATUSES.has(result.status) || result.ai_plate_match === false ? 'warn' : 'success';
      showScanTick(`Card ${cardId}: ${statusLabel}`);
      notify(`${statusLabel}${capText}${feeText}${aiText}`, noticeType);

      els.rfidPlate.value = '';
      if (hooks.onEvent) await hooks.onEvent();
      await refreshRfidEventLogs();
    } catch (err) {
      notify(`RFID event failed: ${err.message}`, 'error');
    }
  });

  els.rfidCardForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const cardId = els.rfidCardId.value.trim();
    const plate = els.rfidCardPlate.value.trim();
    const owner = els.rfidCardOwner.value.trim();
    if (!cardId || !plate) return;

    const btn = ev.submitter || els.rfidCardForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(btn, 'Adding…', () => api('/api/v1/rfid/cards', {
        method: 'POST',
        body: JSON.stringify({ card_id: cardId, plate, owner_name: owner || null })
      }));
      notify('RFID card added', 'success');
      els.rfidCardForm.reset();
      await loadRfidCards();
    } catch (err) {
      notify(`Failed to add card: ${err.message}`, 'error');
    }
  });
}
