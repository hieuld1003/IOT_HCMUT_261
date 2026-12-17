import { api, setToken, getToken, API_BASE } from './api.js';

const el = (id) => document.getElementById(id);

const loginForm = el('loginForm');
const resetForm = el('resetForm');
const resetModal = el('resetModal');

function bindPasswordToggle(btnId, inputId) {
  const btn = el(btnId);
  const input = el(inputId);
  if (!btn || !input) return;
  btn.addEventListener('click', () => {
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.textContent = show ? 'Hide' : 'Show';
    btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  });
}

bindPasswordToggle('toggleLoginPassword', 'loginPassword');
bindPasswordToggle('toggleResetPassword', 'resetNewPassword');

function setBusy(form, busy, idleText) {
  const btn = form.querySelector('button[type="submit"]');
  if (!btn) return;
  if (!btn.dataset.idle) btn.dataset.idle = btn.textContent;
  btn.disabled = busy;
  btn.textContent = busy ? 'Processing…' : (idleText || btn.dataset.idle);
}

function friendlyError(message) {
  const msg = String(message || '').trim();
  if (!msg) return 'Sign in failed.';
  if (msg.includes('Failed to fetch')) return `Cannot connect to backend (${API_BASE}).`;
  if (msg.includes('Request timeout')) return 'Request timed out. Please try again.';
  return msg;
}

function openReset() {
  el('resetError').textContent = '';
  resetForm.reset();
  resetModal.classList.remove('is-hidden');
  el('resetUsername').focus();
}

function closeReset() {
  resetModal.classList.add('is-hidden');
}

if (getToken()) {
  window.location.replace('index.html');
}

loginForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  el('loginError').textContent = '';
  const username = el('loginUsername').value.trim();
  const password = el('loginPassword').value;
  if (!username || !password) {
    el('loginError').textContent = 'Enter both username and password.';
    return;
  }
  setBusy(loginForm, true);
  try {
    const res = await api('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password })
    });
    setToken(res.access_token, res.username);
    window.location.replace('index.html');
  } catch (err) {
    el('loginError').textContent = friendlyError(err?.message);
  } finally {
    setBusy(loginForm, false);
  }
});

el('showReset').addEventListener('click', openReset);
el('resetClose').addEventListener('click', closeReset);
el('resetCancel').addEventListener('click', closeReset);
resetModal.addEventListener('click', (ev) => {
  if (ev.target === resetModal) closeReset();
});
window.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && !resetModal.classList.contains('is-hidden')) closeReset();
});

resetForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  el('resetError').textContent = '';
  const username = el('resetUsername').value.trim();
  const newPassword = el('resetNewPassword').value;
  if (!username || !newPassword) {
    el('resetError').textContent = 'Enter username and new password.';
    return;
  }
  setBusy(resetForm, true);
  try {
    await api('/api/v1/auth/reset-password', {
      method: 'POST',
      body: JSON.stringify({ username, new_password: newPassword })
    });
    closeReset();
    el('loginUsername').value = username;
    el('loginPassword').value = '';
    el('loginPassword').focus();
    el('loginOk').textContent = `Password reset for "${username}". You can now sign in.`;
  } catch (err) {
    el('resetError').textContent = friendlyError(err?.message);
  } finally {
    setBusy(resetForm, false);
  }
});
