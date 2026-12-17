// Shared confirmation modal replacing native window.confirm().
import { els } from './dom.js';

let activeResolve = null;

function close(result) {
  els.confirmModal.classList.add('is-hidden');
  const resolve = activeResolve;
  activeResolve = null;
  resolve?.(result);
}

export function confirmDialog({
  title = 'Confirm',
  message = '',
  confirmText = 'Confirm',
  cancelText = 'Cancel',
  tone = 'warn'
} = {}) {
  if (activeResolve) close(false);

  els.confirmModalTitle.textContent = title;
  els.confirmModalMessage.textContent = message;
  els.confirmModalConfirmBtn.textContent = confirmText;
  els.confirmModalCancelBtn.textContent = cancelText;
  els.confirmModalIcon.textContent = tone === 'danger' ? '!' : '?';
  els.confirmModalIcon.className = `confirm-icon is-${tone}`;
  els.confirmModal.classList.remove('is-hidden');
  els.confirmModalConfirmBtn.focus();

  return new Promise((resolve) => {
    activeResolve = resolve;
  });
}

export function initConfirmDialog() {
  els.confirmModalConfirmBtn.addEventListener('click', () => close(true));
  els.confirmModalCancelBtn.addEventListener('click', () => close(false));
  els.confirmModalCloseBtn.addEventListener('click', () => close(false));
  els.confirmModal.addEventListener('click', (ev) => {
    if (ev.target === els.confirmModal) close(false);
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !els.confirmModal.classList.contains('is-hidden')) close(false);
  });
}
