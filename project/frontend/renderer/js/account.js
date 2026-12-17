// Account module: session badge, change password, admin reset, and sign out.
import { api, getToken, clearToken } from './api.js';
import { appState } from './state.js';
import { els } from './dom.js';
import { notify, withButtonBusy } from './ui.js';
import { confirmDialog } from './confirm-dialog.js';

export function isAuthenticated() {
  return Boolean(getToken());
}

export function goToLogin() {
  window.location.replace('login.html');
}

export function renderUserState() {
  const isLogged = Boolean(appState.user.username);
  els.userBadge.textContent = isLogged ? appState.user.username : 'Guest';
  els.userBadge.classList.toggle('badge-online', isLogged);
  els.userBadge.title = isLogged ? `Signed in as ${appState.user.username}` : 'Guest';
  els.userStateText.textContent = isLogged
    ? `Signed in as ${appState.user.username}`
    : 'Not signed in.';
  els.logoutBtn.disabled = !isLogged;
  if (els.sidebarLogoutBtn) els.sidebarLogoutBtn.disabled = !isLogged;
}

export function initAccount(hooks = {}) {
  els.changePwForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    els.cpError.textContent = '';
    const oldPw = els.cpOld.value;
    const newPw = els.cpNew.value;
    const confirmPw = els.cpConfirm.value;
    if (!oldPw || !newPw) {
      els.cpError.textContent = 'Enter current and new passwords.';
      return;
    }
    if (newPw !== confirmPw) {
      els.cpError.textContent = 'New passwords do not match.';
      return;
    }
    const btn = ev.submitter || els.changePwForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(btn, 'Updating…', () => api('/api/v1/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({ old_password: oldPw, new_password: newPw })
      }));
      els.changePwForm.reset();
      notify('Password updated', 'success');
    } catch (err) {
      els.cpError.textContent = err.message;
      notify(`Password update failed: ${err.message}`, 'error');
    }
  });

  els.resetPwForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    els.resetError.textContent = '';
    const username = els.resetUser.value.trim();
    const newPw = els.resetNew.value;
    if (!username || !newPw) {
      els.resetError.textContent = 'Enter username and new password.';
      return;
    }
    const agreed = await confirmDialog({
      title: 'Reset User Password',
      message: `Reset password for account "${username}" and revoke existing tokens?`,
      confirmText: 'Reset Password',
      tone: 'danger'
    });
    if (!agreed) return;

    const btn = ev.submitter || els.resetPwForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(btn, 'Resetting…', () => api('/api/v1/auth/reset-password', {
        method: 'POST',
        body: JSON.stringify({ username, new_password: newPw })
      }));
      els.resetPwForm.reset();
      notify(`Password reset for ${username}`, 'success');
    } catch (err) {
      els.resetError.textContent = err.message;
      notify(`Password reset failed: ${err.message}`, 'error');
    }
  });

  const handleLogout = () => {
    hooks.onLogout?.();
    appState.user.username = '';
    clearToken();
    notify('Signed out', 'success');
    goToLogin();
  };

  els.logoutBtn.addEventListener('click', handleLogout);
  els.sidebarLogoutBtn?.addEventListener('click', handleLogout);
}
