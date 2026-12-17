import { startWhep } from './webrtc.js';
import { api, buildWhepUrlAsync } from './api.js';

// Orchestrates one camera display stream under the hybrid architecture:
//  - rtsp:// camera (webrtc-info available=true): pure WebRTC via MediaMTX.
//  - HTTP/MJPEG / local index: JPEG-over-WS fallback.
export function createStreamSession({
  cameraId,
  video,
  canvas,
  showVideo,
  showCanvas,
  startJpeg,
  stopJpeg,
  onMode,
  connectTimeoutMs = 6000,
  retryMs = 3000
}) {
  let whep = null;
  let jpeg = null;
  let stopped = false;
  let connectTimer = null;
  let retryTimer = null;

  function setMode(mode) {
    if (onMode) { onMode(mode); return; }
    const host = video?.parentElement;
    if (!host) return;
    if (mode) host.dataset.streamMode = mode;
    else delete host.dataset.streamMode;
  }

  function clearTimers() {
    if (connectTimer) { clearTimeout(connectTimer); connectTimer = null; }
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
  }

  function teardownWhep() {
    if (whep) { whep.close(); whep = null; }
  }

  function runJpeg() {
    if (stopped || jpeg) return;
    showCanvas?.();
    setMode('connecting');
    jpeg = startJpeg?.({
      onOpen: () => { if (!stopped) setMode('jpeg'); },
      onFirstFrame: () => { if (!stopped) setMode('jpeg'); },
      onError: () => { if (!stopped) setMode('error'); }
    }) || { stop: () => stopJpeg?.() };
  }

  function scheduleWebRtcRetry(info) {
    if (stopped || retryTimer) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      connectWebRtc(info);
    }, retryMs);
  }

  async function connectWebRtc(info) {
    if (stopped) return;
    showCanvas?.();
    setMode('connecting');

    let whepUrl;
    try {
      whepUrl = await buildWhepUrlAsync(info);
    } catch {
      if (stopped) return;
      setMode('error');
      scheduleWebRtcRetry(info);
      return;
    }
    if (stopped || !whepUrl) return;

    if (connectTimer) clearTimeout(connectTimer);
    connectTimer = setTimeout(() => {
      connectTimer = null;
      if (stopped) return;
      teardownWhep();
      setMode('error');
      scheduleWebRtcRetry(info);
    }, connectTimeoutMs);

    whep = startWhep({
      url: whepUrl,
      video,
      onConnected: () => {
        if (stopped) return;
        clearTimers();
        showVideo?.();
        setMode('webrtc');
      },
      onFailed: () => {
        if (stopped) return;
        clearTimers();
        teardownWhep();
        setMode('error');
        scheduleWebRtcRetry(info);
      }
    });
  }

  async function start() {
    stopped = false;

    let info = null;
    if (video) {
      try {
        info = await api(`/api/v1/cameras/${cameraId}/webrtc`);
      } catch {
        info = null;
      }
    }
    if (stopped) return;

    if (info && info.available) {
      await connectWebRtc(info);
    } else {
      runJpeg();
    }
  }

  function stop() {
    stopped = true;
    clearTimers();
    teardownWhep();
    if (jpeg) {
      try { (jpeg.stop || stopJpeg)?.(); } catch { /* ignore */ }
      jpeg = null;
    }
    setMode(null);
  }

  return { start, stop };
}
