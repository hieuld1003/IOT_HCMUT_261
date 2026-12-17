// Slide-over Gate & RFID Simulator Drawer: 4 one-click scenarios + Advanced Controls.
import { api } from '../api.js';
import { appState } from '../state.js';
import { els } from '../dom.js';
import { notify, withButtonBusy } from '../ui.js';
import { getCurrentLot, isRfidTestModeEnabled } from './parking.js';

const hooks = { onAfterSimulation: null };

function setScenarioLog(msg) {
  if (els.simScenarioStatus) els.simScenarioStatus.textContent = msg;
}

function getTargetLot() {
  return getCurrentLot() || appState.parkingLots?.[0] || null;
}

function activeScenarioCardId() {
  return (els.lotSimCardSelect?.value || 'WEBTEST0001').trim() || 'WEBTEST0001';
}

export function syncSimulatorDrawerHeader() {
  const lot = getTargetLot();
  if (els.simTargetLotInfo) {
    els.simTargetLotInfo.textContent = lot
      ? `Target: ${lot.name}`
      : 'Create a parking lot first to run simulations';
  }
  const enabled = isRfidTestModeEnabled();
  if (els.openSimulatorBtn) {
    els.openSimulatorBtn.style.display = enabled ? '' : 'none';
  }
}

export function openSimulatorDrawer() {
  syncSimulatorDrawerHeader();
  if (!els.simulatorDrawerBackdrop) return;
  els.simulatorDrawerBackdrop.inert = false;
  els.simulatorDrawerBackdrop.setAttribute('aria-hidden', 'false');
  els.simulatorDrawerBackdrop.classList.add('is-open');
}

export function closeSimulatorDrawer() {
  if (!els.simulatorDrawerBackdrop) return;
  if (els.simulatorDrawerBackdrop.contains(document.activeElement)) {
    document.activeElement.blur();
  }
  els.simulatorDrawerBackdrop.classList.remove('is-open');
  els.simulatorDrawerBackdrop.setAttribute('aria-hidden', 'true');
  els.simulatorDrawerBackdrop.inert = true;
  if (els.openSimulatorBtn && els.openSimulatorBtn.offsetParent !== null) {
    els.openSimulatorBtn.focus();
  }
}

async function runValidEntryScenario() {
  const lot = getTargetLot();
  if (!lot) {
    notify('Create a parking lot first in Setup & System.', 'warn');
    setScenarioLog('No parking lot available.');
    return;
  }
  const cardId = activeScenarioCardId();
  const res = await withButtonBusy(els.simScenarioValidIn, 'Running…', () =>
    api('/api/v1/rfid-events', {
      method: 'POST',
      body: JSON.stringify({
        card_id: cardId,
        direction: 'in',
        lot_id: lot.id,
        plate: '51A12345',
        source: 'web-sim-valid-entry'
      })
    })
  );
  setScenarioLog(`Valid Entry -> status=${res.status}, session=#${res.session_id || '-'}, card=${cardId}`);
  notify(`Simulated Entry (${cardId}): ${res.status}`, res.status === 'already_in' ? 'warn' : 'success');
  await hooks.onAfterSimulation?.(lot.id);
}

async function runMatchingExitScenario() {
  const lot = getTargetLot();
  if (!lot) {
    notify('Create a parking lot first in Setup & System.', 'warn');
    setScenarioLog('No parking lot available.');
    return;
  }
  const cardId = activeScenarioCardId();
  let matchPlate = '51A12345';
  try {
    const active = await api(`/api/v1/sessions?active_only=true&limit=30&lot_id=${lot.id}`);
    const found = (active || []).find((s) => s.rfid_card === cardId);
    if (!found) {
      setScenarioLog(`No active parked session for ${cardId}. Run "Simulate Valid Entry" first.`);
      notify(`No active parked session for ${cardId}`, 'warn');
      return;
    }
    if (found.plate) matchPlate = found.plate;
  } catch {
    // proceed with default plate
  }

  const res = await withButtonBusy(els.simScenarioMatchOut, 'Running…', () =>
    api('/api/v1/rfid-events', {
      method: 'POST',
      body: JSON.stringify({
        card_id: cardId,
        direction: 'out',
        lot_id: lot.id,
        plate: matchPlate,
        source: 'web-sim-match-exit'
      })
    })
  );
  setScenarioLog(`Matching Exit -> status=${res.status}, gate=${res.gate_decision || '-'}, fee=${res.fee ?? '-'}`);
  notify(`Simulated Matching Exit (${cardId}): ${res.status}`, res.status === 'checked_out' ? 'success' : 'warn');
  await hooks.onAfterSimulation?.(lot.id);
}

async function runMismatchExitScenario() {
  const lot = getTargetLot();
  if (!lot) {
    notify('Create a parking lot first in Setup & System.', 'warn');
    setScenarioLog('No parking lot available.');
    return;
  }
  const exec = async () => {
    const [inResp, outResp] = await Promise.all([
      fetch('./assets/demo/red_front.jpg'),
      fetch('./assets/demo/mazda_white_front.jpg')
    ]);
    if (!inResp.ok || !outResp.ok) throw new Error('Demo images not found.');
    const inFile = new File([await inResp.blob()], 'red_front.jpg', { type: 'image/jpeg' });
    const outFile = new File([await outResp.blob()], 'mazda_white_front.jpg', { type: 'image/jpeg' });

    const fdIn = new FormData();
    fdIn.append('direction', 'in');
    fdIn.append('file', inFile);
    const entryRes = await api(`/api/v1/parking-lots/${lot.id}/anpr-gate-image`, {
      method: 'POST',
      body: fdIn,
      timeoutMs: 25000
    });

    const fdOut = new FormData();
    fdOut.append('direction', 'out');
    fdOut.append('file', outFile);
    if (entryRes?.session_id) fdOut.append('session_id', String(entryRes.session_id));
    return api(`/api/v1/parking-lots/${lot.id}/anpr-gate-image`, {
      method: 'POST',
      body: fdOut,
      timeoutMs: 25000
    });
  };

  const exitRes = await withButtonBusy(els.simScenarioMismatchOut, 'Creating…', exec);
  setScenarioLog(
    `Mismatch Exception -> session=#${exitRes?.session_id || '-'}, decision=${exitRes?.gate_decision || 'soc_pending'}`
  );
  notify(`Exception queued (#${exitRes?.session_id || '?'}) in Pending Review`, 'warn');
  await hooks.onAfterSimulation?.(lot.id);
}

async function runRejectTapScenario() {
  const lot = getTargetLot();
  if (!lot) {
    notify('Create a parking lot first in Setup & System.', 'warn');
    setScenarioLog('No parking lot available.');
    return;
  }
  const res = await withButtonBusy(els.simScenarioRejectTap, 'Testing…', () =>
    api('/api/v1/rfid-events', {
      method: 'POST',
      body: JSON.stringify({
        card_id: 'UNKNOWN_DEMO_999',
        direction: 'out',
        lot_id: lot.id,
        source: 'web-sim-reject-tap'
      })
    })
  );
  setScenarioLog(`Rejected Tap -> status=${res.status}, message=${res.message || 'No active session'}`);
  notify(`Rejected Tap: ${res.status}`, 'warn');
  await hooks.onAfterSimulation?.(lot.id);
}

export function initSimulator(opts = {}) {
  hooks.onAfterSimulation = opts.onAfterSimulation || null;

  els.openSimulatorBtn?.addEventListener('click', openSimulatorDrawer);
  els.closeSimulatorBtn?.addEventListener('click', closeSimulatorDrawer);
  els.simulatorDrawerBackdrop?.addEventListener('click', (ev) => {
    if (ev.target === els.simulatorDrawerBackdrop) closeSimulatorDrawer();
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && els.simulatorDrawerBackdrop?.classList.contains('is-open')) {
      closeSimulatorDrawer();
    }
  });

  els.simScenarioValidIn?.addEventListener('click', () => {
    runValidEntryScenario().catch((err) => notify(`Simulation failed: ${err.message}`, 'error'));
  });
  els.simScenarioMatchOut?.addEventListener('click', () => {
    runMatchingExitScenario().catch((err) => notify(`Simulation failed: ${err.message}`, 'error'));
  });
  els.simScenarioMismatchOut?.addEventListener('click', () => {
    runMismatchExitScenario().catch((err) => notify(`Simulation failed: ${err.message}`, 'error'));
  });
  els.simScenarioRejectTap?.addEventListener('click', () => {
    runRejectTapScenario().catch((err) => notify(`Simulation failed: ${err.message}`, 'error'));
  });
}
