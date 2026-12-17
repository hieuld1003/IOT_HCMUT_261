import { createStreamSession } from './stream.js';
import { createJpegCanvasPlayer } from './jpeg-stream.js';
import { setStreamStatusChip, withButtonBusy } from './ui.js';
import { loadNav, saveNav } from './state.js';
import { confirmDialog } from './confirm-dialog.js';

export function createCameraModule({ els, state, api, notify, onCameraMutated, onCamerasUpdated }) {
  const cameraViews = new Map();

  const cardObserver = ('IntersectionObserver' in window)
    ? new IntersectionObserver((entries) => {
        for (const entry of entries) {
          const view = cameraViews.get(Number(entry.target.dataset.id));
          view?.setOffscreen(!entry.isIntersecting);
        }
      }, { root: null, rootMargin: '200px 0px', threshold: 0 })
    : null;

  const focusRuntime = {
    cameraId: null,
    session: null
  };
  let editingCameraId = null;

  function findCameraById(cameraId) {
    return state.cameras.find((cam) => cam.id === cameraId) || null;
  }

  function closeFocusSocket() {
    if (focusRuntime.session) {
      focusRuntime.session.stop();
      focusRuntime.session = null;
    }
    focusRuntime.cameraId = null;
    if (els.focusVideo) els.focusVideo.classList.remove('is-live');
    if (els.focusCanvas) els.focusCanvas.style.display = '';
    setStreamStatusChip(els.focusStreamStatus, null);
  }

  function renderFocusHeader() {
    const camera = findCameraById(state.focusedCameraId);
    if (!camera) {
      els.focusPanel.classList.add('is-hidden');
      els.focusTitle.textContent = 'Camera Focus';
      els.focusMeta.textContent = 'Select a camera';
      els.focusPlaceholder.textContent = 'No camera selected';
      els.focusPlaceholder.style.display = 'block';
      return;
    }

    els.focusPanel.classList.remove('is-hidden');
    els.focusTitle.textContent = `${camera.name} (#${camera.id})`;
    els.focusMeta.textContent = `${camera.enabled ? 'Online' : 'Disabled'} · ${camera.source_url}`;
  }

  function isCamerasViewActive() {
    return state.currentView === 'setup' && state.setupTab === 'cameras';
  }

  function openFocusSocket(cameraId) {
    if (focusRuntime.session && focusRuntime.cameraId === cameraId) return;

    closeFocusSocket();
    const camera = findCameraById(cameraId);
    if (!camera || !camera.enabled || !isCamerasViewActive()) {
      els.focusPlaceholder.textContent = camera && !camera.enabled ? 'Camera disabled' : 'Waiting for video…';
      els.focusPlaceholder.style.display = 'block';
      return;
    }

    focusRuntime.cameraId = cameraId;
    focusRuntime.session = createStreamSession({
      cameraId,
      video: els.focusVideo,
      canvas: els.focusCanvas,
      showVideo: () => {
        els.focusVideo.classList.add('is-live');
        els.focusCanvas.style.display = 'none';
        els.focusPlaceholder.style.display = 'none';
      },
      showCanvas: () => {
        els.focusVideo.classList.remove('is-live');
        els.focusCanvas.style.display = '';
      },
      startJpeg: () => createJpegCanvasPlayer({
        cameraId,
        canvas: els.focusCanvas,
        onFirstFrame: () => { els.focusPlaceholder.style.display = 'none'; }
      }),
      onMode: (mode) => setStreamStatusChip(els.focusStreamStatus, mode)
    });
    focusRuntime.session.start();
  }

  function syncFocusedCamera() {
    for (const [id, view] of cameraViews.entries()) {
      view.setFocused(state.focusedCameraId === id);
      view.setFocusStreamPaused(state.focusedCameraId === id && isCamerasViewActive());
    }

    const focused = findCameraById(state.focusedCameraId);
    if (!focused) {
      renderFocusHeader();
      closeFocusSocket();
      return;
    }

    renderFocusHeader();
    if (isCamerasViewActive()) {
      openFocusSocket(focused.id);
    } else {
      closeFocusSocket();
    }
  }

  function setFocusedCamera(cameraId) {
    state.focusedCameraId = cameraId;
    saveNav({ focusedCameraId: cameraId });
    syncFocusedCamera();
  }

  function clearFocusedCamera(message = null) {
    state.focusedCameraId = null;
    saveNav({ focusedCameraId: null });
    closeFocusSocket();
    syncFocusedCamera();
    if (message) notify(message, 'warn');
  }

  function closeEditModal() {
    editingCameraId = null;
    els.cameraEditModal.classList.add('is-hidden');
    els.cameraEditForm.reset();
  }

  function openEditModal(camera) {
    editingCameraId = camera.id;
    els.cameraEditCameraId.textContent = `#${camera.id}`;
    els.cameraEditName.value = camera.name;
    els.cameraEditUrl.value = camera.source_url;
    els.cameraEditEnabled.checked = Boolean(camera.enabled);
    els.cameraEditModal.classList.remove('is-hidden');
    els.cameraEditName.focus();
  }

  async function submitEditModal(ev) {
    ev.preventDefault();
    if (!editingCameraId) return;

    const name = els.cameraEditName.value.trim();
    const sourceUrl = els.cameraEditUrl.value.trim();
    const enabled = els.cameraEditEnabled.checked;

    if (!name || !sourceUrl) {
      notify('Enter camera name and source URL', 'warn');
      return;
    }

    const submitBtn = ev.submitter || els.cameraEditForm.querySelector('[type="submit"]');
    try {
      await withButtonBusy(submitBtn, 'Saving…', () => api(`/api/v1/cameras/${editingCameraId}`, {
        method: 'PUT',
        body: JSON.stringify({ name, source_url: sourceUrl, enabled })
      }));

      closeEditModal();
      await loadCameras();
      await onCameraMutated();
      notify('Camera updated', 'success');
    } catch (err) {
      notify(`Failed to update camera: ${err.message}`, 'error');
    }
  }

  function createCameraCard(camera) {
    const card = document.createElement('article');
    card.className = 'camera-card';
    card.dataset.id = String(camera.id);

    card.innerHTML = `
      <div class="camera-head">
        <div>
          <div class="name"></div>
          <div class="status"></div>
        </div>
        <div class="head-right">
          <span class="stream-status mode-none"></span>
          <button class="toggle" type="button"></button>
        </div>
      </div>
      <div class="preview">
        <video class="stream-video" autoplay muted playsinline></video>
        <canvas></canvas>
        <span class="placeholder">Waiting for video…</span>
      </div>
      <div class="camera-actions">
        <span class="url"></span>
        <div class="camera-btns">
          <button class="mini-btn focus" type="button">Focus</button>
          <button class="mini-btn edit" type="button">Edit</button>
          <button class="mini-btn danger" type="button">Delete</button>
        </div>
      </div>
    `;

    const nameEl = card.querySelector('.name');
    const statusEl = card.querySelector('.status');
    const streamStatusEl = card.querySelector('.stream-status');
    const toggleBtn = card.querySelector('.toggle');
    const urlEl = card.querySelector('.url');
    const focusBtn = card.querySelector('.mini-btn.focus');
    const editBtn = card.querySelector('.mini-btn.edit');
    const deleteBtn = card.querySelector('.mini-btn.danger');
    const canvas = card.querySelector('canvas');
    const video = card.querySelector('video');
    const placeholder = card.querySelector('.placeholder');

    canvas.width = 1280;
    canvas.height = 720;

    const local = {
      session: null,
      paused: false,
      pausedForFocus: false,
      offscreen: Boolean(cardObserver)
    };

    function renderHeader(next) {
      nameEl.textContent = next.name;
      statusEl.textContent = next.enabled ? 'Live' : 'Off';
      statusEl.title = next.runtime_status ? `AI Worker: ${next.runtime_status}` : '';
      urlEl.textContent = next.source_url;
      toggleBtn.textContent = next.enabled ? 'Enabled' : 'Disabled';
      toggleBtn.className = `toggle ${next.enabled ? 'on' : ''}`;
    }

    const setStreamStatus = (mode) => setStreamStatusChip(streamStatusEl, mode);

    function startCardStream() {
      if (local.paused || local.pausedForFocus || local.offscreen || !isCamerasViewActive()) return;
      if (!camera.enabled || local.session) return;

      local.session = createStreamSession({
        cameraId: camera.id,
        video,
        canvas,
        showVideo: () => {
          video.classList.add('is-live');
          canvas.style.display = 'none';
          placeholder.style.display = 'none';
        },
        showCanvas: () => {
          video.classList.remove('is-live');
          canvas.style.display = '';
        },
        startJpeg: () => createJpegCanvasPlayer({
          cameraId: camera.id,
          canvas,
          onFirstFrame: () => { placeholder.style.display = 'none'; }
        }),
        onMode: setStreamStatus
      });
      local.session.start();
    }

    function stopCardStream() {
      if (local.session) {
        local.session.stop();
        local.session = null;
      }
      setStreamStatus(null);
      video.classList.remove('is-live');
      canvas.style.display = '';
    }

    async function toggleCamera() {
      try {
        await withButtonBusy(toggleBtn, 'Saving…', async () => {
          await api(`/api/v1/cameras/${camera.id}`, {
            method: 'PATCH',
            body: JSON.stringify({ enabled: !camera.enabled })
          });
          await loadCameras();
          await onCameraMutated();
        });
      } catch (err) {
        notify(`Failed to toggle camera: ${err.message}`, 'error');
      }
    }

    async function deleteCamera() {
      const agreed = await confirmDialog({
        title: 'Delete Camera',
        message: `Delete camera "${camera.name}" (#${camera.id})?`,
        confirmText: 'Delete',
        tone: 'danger'
      });
      if (!agreed) return;

      try {
        await api(`/api/v1/cameras/${camera.id}`, { method: 'DELETE' });
        if (state.focusedCameraId === camera.id) {
          clearFocusedCamera('Focused camera was deleted');
        }
        await loadCameras();
        await onCameraMutated();
        notify('Camera deleted', 'success');
      } catch (err) {
        notify(`Failed to delete camera: ${err.message}`, 'error');
      }
    }

    const focusFromPreview = () => {
      setFocusedCamera(camera.id);
      notify(`Focused ${camera.name}`, 'success');
    };
    toggleBtn.addEventListener('click', toggleCamera);
    focusBtn.addEventListener('click', focusFromPreview);
    canvas.addEventListener('dblclick', focusFromPreview);
    video.addEventListener('dblclick', focusFromPreview);
    editBtn.addEventListener('click', () => openEditModal(camera));
    deleteBtn.addEventListener('click', deleteCamera);

    renderHeader(camera);
    if (camera.enabled) {
      startCardStream();
    } else {
      placeholder.textContent = 'Camera disabled';
    }

    return {
      card,
      update(nextCamera) {
        camera = nextCamera;
        renderHeader(camera);
        if (!camera.enabled) {
          stopCardStream();
          placeholder.style.display = 'block';
          placeholder.textContent = 'Camera disabled';
          return;
        }
        if (!local.paused && !local.pausedForFocus && isCamerasViewActive() && !local.session) {
          startCardStream();
        }
      },
      pause() {
        local.paused = true;
        stopCardStream();
      },
      resume() {
        local.paused = false;
        if (camera.enabled && !local.pausedForFocus && isCamerasViewActive() && !local.session) {
          startCardStream();
        }
      },
      setFocusStreamPaused(pausedForFocus) {
        local.pausedForFocus = pausedForFocus;
        if (pausedForFocus) {
          stopCardStream();
          return;
        }
        if (!local.paused && camera.enabled && isCamerasViewActive() && !local.session) {
          startCardStream();
        }
      },
      setOffscreen(off) {
        if (local.offscreen === off) return;
        local.offscreen = off;
        if (off) stopCardStream();
        else startCardStream();
      },
      setFocused(isFocused) {
        card.classList.toggle('is-focused', isFocused);
      },
      destroy() {
        stopCardStream();
        card.remove();
      }
    };
  }

  async function loadCameras() {
    const cameras = await api('/api/v1/cameras');
    state.cameras = cameras;

    const existingEmpty = document.getElementById('cameraEmptyCard');
    if (existingEmpty) existingEmpty.remove();

    const seen = new Set();
    for (const camera of cameras) {
      seen.add(camera.id);
      const existing = cameraViews.get(camera.id);
      if (existing) {
        existing.update(camera);
        continue;
      }

      const view = createCameraCard(camera);
      cameraViews.set(camera.id, view);
      els.cameraGrid.appendChild(view.card);
      cardObserver?.observe(view.card);
    }

    for (const [id, view] of cameraViews.entries()) {
      if (!seen.has(id)) {
        cardObserver?.unobserve(view.card);
        view.destroy();
        cameraViews.delete(id);
      }
    }

    if (cameras.length === 0) {
      const emptyCard = document.createElement('article');
      emptyCard.id = 'cameraEmptyCard';
      emptyCard.className = 'panel';
      emptyCard.innerHTML = '<div class="panel-content"><p class="empty">No cameras configured yet. Add a camera above to start streaming.</p></div>';
      els.cameraGrid.appendChild(emptyCard);
    }

    if (state.focusedCameraId != null && !state.cameras.some((cam) => cam.id === state.focusedCameraId)) {
      clearFocusedCamera();
    } else {
      syncFocusedCamera();
    }

    if (!isCamerasViewActive()) {
      pauseAllCameraStreams();
    }

    await onCamerasUpdated(state.cameras);
  }

  function pauseAllCameraStreams() {
    for (const view of cameraViews.values()) view.pause();
  }

  function resumeAllCameraStreams() {
    for (const view of cameraViews.values()) view.resume();
  }

  function activateDashboardStreams() {
    resumeAllCameraStreams();
    syncFocusedCamera();
  }

  function deactivateDashboardStreams() {
    pauseAllCameraStreams();
    closeFocusSocket();
  }

  function init() {
    els.focusCanvas.width = 1280;
    els.focusCanvas.height = 720;

    if (state.focusedCameraId == null) {
      const savedFocus = loadNav().focusedCameraId;
      if (savedFocus != null) state.focusedCameraId = savedFocus;
    }

    renderFocusHeader();

    els.focusCloseBtn.addEventListener('click', () => clearFocusedCamera());
    els.focusFullscreenBtn.addEventListener('click', async () => {
      if (!document.fullscreenElement) {
        try {
          await els.focusPanel.requestFullscreen();
        } catch (err) {
          notify(`Fullscreen unavailable: ${err.message}`, 'warn');
        }
        return;
      }
      await document.exitFullscreen();
    });

    els.cameraEditForm.addEventListener('submit', submitEditModal);
    els.cameraEditCancelBtn.addEventListener('click', closeEditModal);
    els.cameraEditCloseBtn.addEventListener('click', closeEditModal);
    els.cameraEditModal.addEventListener('click', (ev) => {
      if (ev.target === els.cameraEditModal) closeEditModal();
    });
    window.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && !els.cameraEditModal.classList.contains('is-hidden')) {
        closeEditModal();
      }
    });
  }

  return {
    init,
    loadCameras,
    activateDashboardStreams,
    deactivateDashboardStreams,
    setFocusedCamera,
    clearFocusedCamera,
    syncFocusedCamera
  };
}
