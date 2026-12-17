import { wsCameraUrlAsync } from './api.js';

// Shared JPEG-over-WebSocket -> canvas player (HTTP-MJPEG or WebRTC fallback).
// Latest-wins strategy: overwrites pendingFrame instead of queuing to prevent frame lag.
export function createJpegCanvasPlayer({ cameraId, canvas, onFirstFrame, onOpen, onError }) {
  const ctx = canvas.getContext('2d');
  let pendingFrame = null;
  let decoding = false;
  let rafId = null;
  let ws = null;
  let stopped = false;
  let gotFirstFrame = false;
  let backoffMs = 1000;
  let reconnectTimer = null;

  function scheduleDraw() {
    if (decoding || rafId !== null) return;
    rafId = requestAnimationFrame(() => draw().catch(() => {}));
  }

  async function draw() {
    rafId = null;
    if (decoding) return;
    decoding = true;

    const frame = pendingFrame;
    pendingFrame = null;
    if (frame) {
      try {
        const bitmap = await createImageBitmap(new Blob([frame], { type: 'image/jpeg' }));
        if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
          canvas.width = bitmap.width;
          canvas.height = bitmap.height;
        }
        if (!gotFirstFrame) {
          gotFirstFrame = true;
          onFirstFrame?.();
        }
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        bitmap.close();
      } catch {
        // Ignore corrupted frame so the render loop continues smoothly.
      }
    }

    decoding = false;
    if (pendingFrame) scheduleDraw();
  }

  function scheduleReconnect() {
    if (stopped || reconnectTimer) return;
    const delay = backoffMs;
    backoffMs = Math.min(8000, backoffMs * 2);
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      if (!stopped) connect();
    }, delay);
  }

  async function connect() {
    if (stopped) return;
    let url;
    try {
      url = await wsCameraUrlAsync(cameraId);
    } catch {
      onError?.();
      scheduleReconnect();
      return;
    }
    if (stopped) return;

    ws = new WebSocket(url);
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      backoffMs = 1000;
      onOpen?.();
    };
    ws.onmessage = (ev) => {
      pendingFrame = ev.data;
      scheduleDraw();
    };
    ws.onerror = () => {
      onError?.();
    };
    ws.onclose = (ev) => {
      if (stopped) return;
      if (ev.code === 1008 || ev.code === 4401) {
        stopped = true;
        onError?.();
        return;
      }
      onError?.();
      scheduleReconnect();
    };
  }

  connect();

  return {
    stop() {
      stopped = true;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.close();
        ws = null;
      }
    }
  };
}
