from __future__ import annotations

import os
import threading
import time
from queue import Empty, Full, Queue
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote

import cv2
import numpy as np
from sqlalchemy import and_, select

from app.core.config import get_settings
from app.modules.cameras.model import Camera
from app.modules.plates.model import PlateRead
from app.services.mediamtx import MediaMTXClient
from app.services.plate_recognizer import PlateDetection, PlateRecognizer, normalize_plate

# OPENCV_FFMPEG_CAPTURE_OPTIONS là env var DÙNG CHUNG cho toàn process (mọi camera worker
# thread đều đọc/ghi cùng 1 biến này) - nếu không khoá, 2 camera khác loại nguồn (1 RTSP +
# 1 HTTP/MJPEG) mở gần như đồng thời có thể đọc nhầm giá trị của nhau (race condition).
# Đã tự phát hiện + verify: nếu 1 camera RTSP mở trước đó set rtsp_transport;tcp vào biến
# này, rồi 1 camera HTTP mở SAU (cùng process) mà không dọn lại biến -> HTTP capture vẫn
# isOpened()=True nhưng read()/retrieve() luôn fail (option rtsp_transport không hợp lệ
# với protocol HTTP) - lỗi thầm lặng, không exception, rất khó nhận ra nếu không test kỹ.
_capture_open_lock = threading.Lock()
_usb_locks_guard = threading.Lock()
_usb_device_locks: dict[int, threading.Lock] = {}


def _usb_lock_for(device_index: int) -> threading.Lock:
    """Khoá riêng cho từng chỉ số webcam USB để worker mới không mở trùng handle khi
    worker cũ đang giải phóng device, mà không phải chờ camera RTSP/HTTP khác timeout."""
    with _usb_locks_guard:
        lock = _usb_device_locks.get(device_index)
        if lock is None:
            lock = threading.Lock()
            _usb_device_locks[device_index] = lock
        return lock


def parse_camera_source(source: str) -> tuple[bool, int | str]:
    """Phát hiện nguồn camera có phải là webcam USB (chỉ số device index) hay không.
    Hỗ trợ các định dạng: '0', '1', 'usb://0', 'webcam://0', 'usb:0', 'device://0'."""
    s = str(source).strip()
    if s.isdigit():
        return True, int(s)
    lower = s.lower()
    for prefix in ("usb://", "webcam://", "usb:", "device://", "device:"):
        if lower.startswith(prefix):
            val = lower[len(prefix):].strip()
            if val.isdigit():
                return True, int(val)
    return False, s


@dataclass
class StreamConfig:
    target_fps: int = 15
    jpeg_quality: int = 70
    max_width: int = 1280
    capture_skip_grabs: int = 1
    infer_every_n_frames: int = 6
    plate_dedupe_seconds: int = 8
    enable_inference: bool = True
    # Xem comment ở core/config.py:Settings.stream_periodic_reconnect_seconds.
    periodic_reconnect_seconds: int = 1800
    # ==== WebRTC/MediaMTX (xem core/config.py) ====
    # Khi bật: camera nguồn rtsp:// được đăng ký path trên MediaMTX (browser xem qua WebRTC),
    # và AI worker + fallback JPEG đọc lại từ RTSP re-publish của MediaMTX thay vì nối thẳng
    # camera -> camera chỉ chịu đúng 1 kết nối. Tắt: mọi thứ chạy như cũ (nối thẳng camera).
    webrtc_enabled: bool = False
    mediamtx_api_url: str = ""
    mediamtx_rtsp_base: str = ""
    internal_token: str = ""


class CameraWorker:
    def __init__(
        self,
        camera_id: int,
        source_url: str,
        recognizer: PlateRecognizer,
        config: StreamConfig,
        on_detection,
    ) -> None:
        self.camera_id = camera_id
        self.source_url = source_url
        self._recognizer = recognizer
        self._config = config
        self._on_detection = on_detection
        # URL mà vòng capture thực sự mở: mặc định = source_url (nối thẳng camera). Khi bật
        # WebRTC và camera là rtsp:// thật, đọc lại từ RTSP re-publish của MediaMTX (path
        # cam<id>) - camera nhờ đó chỉ chịu 1 kết nối duy nhất từ MediaMTX. source_url gốc
        # vẫn giữ nguyên để đăng ký path và để hiển thị/nhận diện loại nguồn.
        self._capture_url = self._resolve_capture_url()

        self._lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._frame_cond = threading.Condition(self._lock)
        self._latest_jpeg: bytes | None = None
        self._latest_ts: float = 0.0
        self._latest_seq: int = 0
        self._runtime_status: str = "idle"
        self._last_error: str | None = None
        self._latest_frame_bgr: np.ndarray | None = None
        self._latest_frame_seq: int = 0
        self._running = threading.Event()
        self._capture_thread: threading.Thread | None = None
        self._encode_thread: threading.Thread | None = None
        self._infer_thread: threading.Thread | None = None
        self._infer_queue: Queue[np.ndarray] = Queue(maxsize=1)
        # Đếm số client đang xem qua JPEG-WS (fallback). ON-DEMAND: khi = 0 và AI tắt, vòng
        # capture + encode NGHỈ hẳn (không kéo camera, không nén JPEG) - viewer WebRTC lấy
        # hình thẳng từ MediaMTX nên không mở JPEG-WS, backend nhờ đó không tốn CPU giải mã
        # H.264 + nén JPEG cho đường fallback không ai dùng. Xem _wants_capture/_wants_encode.
        self._viewers = 0
        self._state_cond = threading.Condition()

    def _set_runtime(self, status: str, error: str | None = None) -> None:
        with self._lock:
            self._runtime_status = status
            self._last_error = error

    def set_recognizer(self, recognizer: PlateRecognizer) -> None:
        self._recognizer = recognizer

    def runtime_info(self) -> dict[str, object]:
        with self._lock:
            ts = self._latest_ts
            status = self._runtime_status
            err = self._last_error
        age = round(max(0.0, time.time() - ts), 2) if ts > 0 else None
        return {
            "runtime_status": status,
            "last_frame_age_seconds": age,
            "last_error": err,
            "viewer_count": self._viewer_count(),
        }

    def _notify_state(self) -> None:
        self._state_cond.notify_all()

    def add_viewer(self) -> None:
        with self._state_cond:
            self._viewers += 1
            self._notify_state()

    def remove_viewer(self) -> None:
        with self._state_cond:
            if self._viewers > 0:
                self._viewers -= 1
            self._notify_state()

    def set_viewer_count(self, count: int) -> None:
        with self._state_cond:
            self._viewers = max(0, int(count))
            self._notify_state()

    def _viewer_count(self) -> int:
        with self._state_cond:
            return self._viewers

    def _wants_capture(self) -> bool:
        # Cần kéo frame (và giữ kết nối camera) khi có người xem JPEG-WS HOẶC bật AI inference.
        return self._config.enable_inference or self._viewer_count() > 0

    def _wants_encode(self) -> bool:
        # JPEG chỉ phục vụ client JPEG-WS - không ai xem thì không nén.
        return self._viewer_count() > 0

    def _uses_mediamtx(self) -> bool:
        return bool(
            self._config.webrtc_enabled
            and self._config.mediamtx_rtsp_base
            and self.source_url.lower().startswith("rtsp://")
        )

    def _resolve_capture_url(self) -> str:
        if not self._uses_mediamtx():
            return self.source_url
        base = self._config.mediamtx_rtsp_base.rstrip("/")
        name = MediaMTXClient.path_name(self.camera_id)
        token = quote(self._config.internal_token or "", safe="")
        return f"{base}/{name}?token={token}"

    def start(self) -> None:
        if self._capture_thread and self._capture_thread.is_alive():
            return
        self._running.set()
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True, name=f"cam-capture-{self.camera_id}")
        self._encode_thread = threading.Thread(target=self._encode_loop, daemon=True, name=f"cam-encode-{self.camera_id}")
        self._capture_thread.start()
        self._encode_thread.start()
        # Infer thread CHỈ chạy khi bật AI - camera hiển thị thuần WebRTC (AI tắt) không cần,
        # tránh 1 thread thừa + 1 vòng queue.get(timeout) mỗi camera (quan trọng khi nhiều cam).
        if self._config.enable_inference:
            self._infer_thread = threading.Thread(target=self._infer_loop, daemon=True, name=f"cam-infer-{self.camera_id}")
            self._infer_thread.start()

    def stop(self) -> None:
        with self._state_cond:
            self._running.clear()
            self._notify_state()
        with self._frame_cond:
            self._frame_cond.notify_all()
        if self._capture_thread and self._capture_thread.is_alive():
            self._capture_thread.join(timeout=2)
        if self._encode_thread and self._encode_thread.is_alive():
            self._encode_thread.join(timeout=2)
        if self._infer_thread and self._infer_thread.is_alive():
            self._infer_thread.join(timeout=2)
        self._capture_thread = None
        self._encode_thread = None
        self._infer_thread = None
        self._set_runtime("idle", None)

    def latest_frame(self) -> tuple[bytes | None, float]:
        with self._lock:
            return self._latest_jpeg, self._latest_ts

    def latest_packet(self) -> tuple[bytes | None, float, int]:
        with self._lock:
            return self._latest_jpeg, self._latest_ts, self._latest_seq

    def wait_for_next_packet(self, last_seq: int, timeout: float = 0.2) -> tuple[bytes | None, float, int]:
        with self._frame_cond:
            if self._running.is_set() and self._latest_seq <= last_seq:
                self._frame_cond.wait_for(
                    lambda: (not self._running.is_set()) or (self._latest_seq > last_seq),
                    timeout=timeout,
                )
            return self._latest_jpeg, self._latest_ts, self._latest_seq

    def latest_frame_bgr(self) -> np.ndarray | None:
        # Trả thẳng frame BGR thô mới nhất (nguồn của _encode_loop) - dùng cho AI test-camera
        # để khỏi phải giải mã lại JPEG (vốn vừa được encode TỪ chính frame này) chỉ để lấy
        # lại mảng BGR, tốn CPU vô ích trên máy yếu (NUC) và cộng dồn thêm độ trễ mỗi lần poll.
        with self._frame_lock:
            if self._latest_frame_bgr is None:
                return None
            return self._latest_frame_bgr.copy()

    def _open_capture(self):
        settings = get_settings()
        # Mở URL capture thực tế (có thể là RTSP re-publish của MediaMTX thay vì camera trực
        # tiếp - xem _resolve_capture_url). Cả 2 đều là rtsp:// nên nhánh set option bên dưới
        # áp dụng như nhau.
        source = self._capture_url
        is_usb, usb_idx_or_source = parse_camera_source(source)

        if is_usb:
            idx = int(usb_idx_or_source)
            backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY] if os.name == "nt" else [cv2.CAP_ANY]
            with _usb_lock_for(idx):
                for backend in backends:
                    cap = cv2.VideoCapture(idx, backend)
                    if cap.isOpened():
                        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                        cap.set(cv2.CAP_PROP_FPS, self._config.target_fps)
                        return cap
                    cap.release()
                return None

        with _capture_open_lock:
            if source.startswith('rtsp://'):
                # rtsp_transport là AVOption của FFmpeg, KHÔNG phải query string của URL -
                # gắn "?rtsp_transport=tcp" vào URL (cách cũ) bị FFmpeg's RTSP demuxer bỏ
                # qua hoàn toàn, nên transport thực tế luôn rơi về UDP mặc định (dù đặt
                # STREAM_RTSP_TRANSPORT=tcp). Phải đi qua OPENCV_FFMPEG_CAPTURE_OPTIONS.
                # UDP qua NAT của Docker Desktop (WSL2/Hyper-V) trên Windows bị timeout sau
                # ~30s (conntrack UDP) -> luồng đứng hình, chỉ TCP mới ổn định trong container.
                transport = settings.stream_rtsp_transport.strip().lower() or "tcp"
                ffmpeg_opts = (settings.stream_ffmpeg_capture_options or "").strip()
                combined_opts = f"rtsp_transport;{transport}"
                if ffmpeg_opts:
                    combined_opts = f"{combined_opts}|{ffmpeg_opts}"
                # OpenCV/FFmpeg backend reads this env var when opening VideoCapture.
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = combined_opts
            else:
                # QUAN TRỌNG: nếu không dọn, giá trị rtsp_transport còn sót lại từ lần mở
                # camera RTSP trước đó (biến process-wide) sẽ áp nhầm vào nguồn HTTP/MJPEG
                # này -> isOpened()=True nhưng read()/retrieve() luôn fail âm thầm, không
                # exception. Đã tự verify được lỗi này bằng cách tái hiện chính xác kịch
                # bản: mở 1 rtsp:// (dù connect fail) rồi mở tiếp http:// trong cùng
                # process -> http bị hỏng cho tới khi biến này được dọn sạch.
                os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)

            cap = cv2.VideoCapture()
            # Buffer 1 frame only: always read the freshest frame → minimal latency.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FPS, self._config.target_fps)
            # Set TRƯỚC khi open() để thực sự chặn được lần mở đầu (không phải best-effort
            # như code cũ) - đảm bảo open() không giữ khoá quá ~5s dù camera mất kết nối
            # im lặng, để các camera khác không bị treo theo dù đang chờ chung khoá.
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000)
            if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3000)
            cap.open(source, cv2.CAP_FFMPEG)
        return cap

    def _resize_if_needed(self, frame):
        if self._config.max_width <= 0:
            return frame
        h, w = frame.shape[:2]
        if w <= self._config.max_width:
            return frame
        ratio = self._config.max_width / float(w)
        # INTER_LINEAR thay vì INTER_AREA: rẻ hơn đáng kể trên CPU yếu (NUC) với chất
        # lượng downscale gần như không khác biệt sau khi ảnh còn bị nén JPEG quality 82
        # ngay sau đó - đổi vài ms CPU/frame lấy latency thấp hơn, tránh vòng capture bị
        # chậm hơn tốc độ camera đẩy frame (nguyên nhân gây backlog tích lũy thật sự).
        return cv2.resize(frame, (self._config.max_width, int(h * ratio)), interpolation=cv2.INTER_LINEAR)

    def _capture_loop(self) -> None:
        cap = None
        frame_counter = 0
        read_failures = 0
        reconnect_backoff = 0.15
        cap_opened_at = 0.0
        was_capturing = False

        while self._running.is_set():
            # ON-DEMAND: không có người xem JPEG và AI tắt -> nhả capture, camera ngừng bị
            # kéo (MediaMTX sourceOnDemand tự ngắt kết nối tới camera). Poll nhẹ chờ nhu cầu
            # quay lại (1 client fallback JPEG kết nối, hoặc AI được bật). Khi vừa rời trạng
            # thái đang chạy, dọn frame cũ để lần xem lại không thấy/không nhận diện nhầm
            # khung hình cũ cách đây lâu.
            if not self._wants_capture():
                self._set_runtime("idle", None)
                if cap is not None:
                    self._release_capture(cap)
                    cap = None
                if was_capturing:
                    with self._frame_lock:
                        self._latest_frame_bgr = None
                    with self._lock:
                        self._latest_jpeg = None
                    was_capturing = False
                read_failures = 0
                reconnect_backoff = 0.15
                with self._state_cond:
                    if self._running.is_set() and not self._wants_capture():
                        self._state_cond.wait(timeout=0.1)
                continue

            was_capturing = True
            loop_started = time.time()

            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                self._set_runtime("reconnecting", None)
                cap = self._open_capture()
                if not cap or not cap.isOpened():
                    self._set_runtime("reconnecting", "Unable to open camera source")
                    time.sleep(min(reconnect_backoff, 1.5))
                    reconnect_backoff = min(reconnect_backoff * 1.6, 1.5)
                    continue
                # Reset backoff on successful open.
                reconnect_backoff = 0.15
                read_failures = 0
                cap_opened_at = loop_started

            # Reconnect chủ động định kỳ dù stream đang khỏe (không có read_failures) -
            # xem comment ở StreamConfig.periodic_reconnect_seconds. Mở lại tạo phiên
            # RTSP/HTTP MỚI bắt đầu từ "hiện tại", xóa sạch mọi backlog đã tích lũy âm
            # thầm trong buffer FFmpeg/OS - việc mà chỉ chờ lỗi mới reconnect không làm
            # được (stream vẫn "sống" nên không bao giờ tự trigger nhánh trên).
            reconnect_after = self._config.periodic_reconnect_seconds
            if reconnect_after > 0 and (loop_started - cap_opened_at) >= reconnect_after:
                cap.release()
                cap = None
                self._set_runtime("reconnecting", None)
                print(f"[CAMERA {self.camera_id}] Periodic reconnect after {reconnect_after}s (chống trễ tích lũy)")
                continue

            if not cap.grab():
                read_failures += 1
                # Avoid reconnect storm for transient decoder hiccups.
                if read_failures < 6:
                    time.sleep(0.02)
                    continue
                cap.release()
                cap = None
                read_failures = 0
                self._set_runtime("reconnecting", "Camera grab failed")
                time.sleep(min(reconnect_backoff, 1.5))
                reconnect_backoff = min(reconnect_backoff * 1.4, 1.5)
                continue

            if self.source_url.startswith("rtsp://"):
                for _ in range(max(0, self._config.capture_skip_grabs)):
                    if not cap.grab():
                        break

            ok, frame = cap.retrieve()
            if not ok or frame is None:
                read_failures += 1
                if read_failures < 6:
                    time.sleep(0.02)
                    continue
                cap.release()
                cap = None
                read_failures = 0
                self._set_runtime("reconnecting", "Camera retrieve failed")
                time.sleep(min(reconnect_backoff, 1.5))
                reconnect_backoff = min(reconnect_backoff * 1.4, 1.5)
                continue

            read_failures = 0
            self._set_runtime("streaming", None)

            frame = self._resize_if_needed(frame)
            with self._frame_lock:
                self._latest_frame_bgr = frame
                self._latest_frame_seq += 1

            if self._config.enable_inference and self._config.infer_every_n_frames > 0 and frame_counter % self._config.infer_every_n_frames == 0:
                self._submit_infer_frame(frame)

            frame_counter += 1
            elapsed = time.time() - loop_started
            # Cap to target_fps. For RTSP, grab() already paces to the source
            # rate so this usually sleeps ~0; no forced floor → no added latency.
            sleep_s = (1.0 / self._config.target_fps) - elapsed
            if sleep_s > 0:
                time.sleep(sleep_s)

        if cap is not None:
            self._release_capture(cap)

    def _release_capture(self, cap) -> None:
        is_usb, usb_idx_or_source = parse_camera_source(self._capture_url)
        if is_usb:
            with _usb_lock_for(int(usb_idx_or_source)):
                cap.release()
            return
        cap.release()

    def _encode_loop(self) -> None:
        last_encoded_seq = 0
        while self._running.is_set():
            # ON-DEMAND: không ai xem JPEG-WS thì không nén (viewer WebRTC không dùng đường này).
            if not self._wants_encode():
                # Đợi bằng Condition để đánh thức tức thì (<1ms) khi có viewer mới hoặc stop().
                with self._state_cond:
                    if self._running.is_set() and not self._wants_encode():
                        self._state_cond.wait(timeout=0.2)
                continue

            frame: np.ndarray | None = None
            current_seq = 0
            with self._frame_lock:
                if self._latest_frame_bgr is not None and self._latest_frame_seq > last_encoded_seq:
                    frame = self._latest_frame_bgr.copy()
                    current_seq = self._latest_frame_seq

            if frame is None:
                time.sleep(0.003)
                continue

            encoded_ok, jpeg = cv2.imencode(
                ".jpg",
                frame,
                [
                    int(cv2.IMWRITE_JPEG_QUALITY), self._config.jpeg_quality,
                    int(cv2.IMWRITE_JPEG_OPTIMIZE), 0,
                ],
            )
            if not encoded_ok:
                time.sleep(0.001)
                continue

            now_ts = time.time()
            with self._frame_cond:
                self._latest_jpeg = jpeg.tobytes()
                self._latest_ts = now_ts
                self._latest_seq += 1
                self._frame_cond.notify_all()
            last_encoded_seq = current_seq

    def _submit_infer_frame(self, frame: np.ndarray) -> None:
        # Keep only the newest frame for inference to avoid backlog.
        frame_copy = frame.copy()
        try:
            self._infer_queue.put_nowait(frame_copy)
            return
        except Full:
            pass

        try:
            _ = self._infer_queue.get_nowait()
        except Empty:
            pass

        try:
            self._infer_queue.put_nowait(frame_copy)
        except Full:
            return

    def _infer_loop(self) -> None:
        while self._running.is_set():
            try:
                frame = self._infer_queue.get(timeout=0.5)
            except Empty:
                continue

            try:
                detections = self._recognizer.detect(frame)
                if detections:
                    self._on_detection(self.camera_id, detections)
            except Exception:
                continue


class CameraStreamManager:
    def __init__(
        self,
        db_session_factory,
        recognizer: PlateRecognizer,
        config: StreamConfig,
    ) -> None:
        self._db_session_factory = db_session_factory
        self._recognizer = recognizer
        self._config = config
        self._workers: dict[int, CameraWorker] = {}
        self._workers_lock = threading.Lock()
        self._viewer_ids: dict[int, set[int]] = {}
        self._anon_viewers: dict[int, int] = {}
        self._cam_op_locks: dict[int, threading.Lock] = {}
        # Client quản lý path MediaMTX - chỉ tạo khi bật WebRTC và có địa chỉ Control API.
        # Tắt WebRTC (hoặc chạy bare-metal không có MediaMTX) -> None, mọi thao tác path
        # được bỏ qua, camera nối thẳng như kiến trúc cũ.
        self._mediamtx: MediaMTXClient | None = (
            MediaMTXClient(config.mediamtx_api_url)
            if config.webrtc_enabled and config.mediamtx_api_url
            else None
        )
        if self._mediamtx is not None:
            self._mediamtx.probe_async()

    def _op_lock_for(self, camera_id: int) -> threading.Lock:
        with self._workers_lock:
            lock = self._cam_op_locks.get(camera_id)
            if lock is None:
                lock = threading.Lock()
                self._cam_op_locks[camera_id] = lock
            return lock

    def _total_viewers_locked(self, camera_id: int) -> int:
        return len(self._viewer_ids.get(camera_id, ())) + self._anon_viewers.get(camera_id, 0)

    def _is_rtsp(self, source_url: str) -> bool:
        return source_url.lower().startswith("rtsp://")

    @property
    def recognizer_name(self) -> str:
        return self._recognizer.__class__.__name__

    @property
    def recognizer(self) -> PlateRecognizer:
        return self._recognizer

    def bootstrap_enabled_cameras(self) -> None:
        with self._db_session_factory() as db:
            cameras = db.scalars(select(Camera).where(Camera.enabled.is_(True))).all()
        for camera in cameras:
            self._start_camera(camera.id, camera.source_url)

    def shutdown(self) -> None:
        with self._workers_lock:
            ids = list(self._workers.keys())
        for camera_id in ids:
            self._stop_camera(camera_id)

    def upsert_camera(self, camera: Camera) -> None:
        with self._op_lock_for(camera.id):
            if camera.enabled:
                self._start_camera(camera.id, camera.source_url)
            else:
                self._stop_camera(camera.id, source_url=camera.source_url)

    def set_enabled(self, camera_id: int, enabled: bool) -> None:
        with self._db_session_factory() as db:
            camera = db.get(Camera, camera_id)
            if not camera:
                return
            source_url = camera.source_url
        with self._op_lock_for(camera_id):
            if enabled:
                self._start_camera(camera_id, source_url)
            else:
                self._stop_camera(camera_id, source_url=source_url)

    def remove_camera(self, camera_id: int, source_url: str | None = None) -> None:
        with self._op_lock_for(camera_id):
            self._stop_camera(camera_id, source_url=source_url)

    def get_latest_frame(self, camera_id: int) -> tuple[bytes | None, float]:
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return None, 0.0
        return worker.latest_frame()

    def get_latest_packet(self, camera_id: int) -> tuple[bytes | None, float, int]:
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return None, 0.0, 0
        return worker.latest_packet()

    def wait_for_next_packet(self, camera_id: int, last_seq: int, timeout: float = 0.2) -> tuple[bytes | None, float, int]:
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return None, 0.0, 0
        return worker.wait_for_next_packet(last_seq, timeout=timeout)

    def get_camera_runtime(self, camera_id: int, enabled: bool) -> dict[str, object]:
        if not enabled:
            return {"runtime_status": "disabled", "last_frame_age_seconds": None, "last_error": None, "viewer_count": 0}
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return {"runtime_status": "idle", "last_frame_age_seconds": None, "last_error": None, "viewer_count": 0}
        return worker.runtime_info()

    def reload_recognizer(self, new_recognizer: PlateRecognizer) -> None:
        with self._workers_lock:
            self._recognizer = new_recognizer
            workers = list(self._workers.values())
        for worker in workers:
            worker.set_recognizer(new_recognizer)

    def get_all_runtime_summary(self, cameras: list[Camera]) -> dict[str, int]:
        streaming = 0
        reconnecting = 0
        idle = 0
        enabled_count = 0
        for cam in cameras:
            if not cam.enabled:
                continue
            enabled_count += 1
            info = self.get_camera_runtime(cam.id, cam.enabled)
            st = info.get("runtime_status")
            if st == "streaming":
                streaming += 1
            elif st == "reconnecting":
                reconnecting += 1
            else:
                idle += 1
        return {
            "total": len(cameras),
            "enabled": enabled_count,
            "streaming": streaming,
            "reconnecting": reconnecting,
            "idle": idle,
        }

    def detect_on_image(self, frame_bgr: np.ndarray) -> list[PlateDetection]:
        return self._recognizer.detect(frame_bgr)

    def add_stream_viewer(self, camera_id: int, viewer_id: int | None = None) -> None:
        # WS controller gọi khi 1 client JPEG-WS kết nối -> lưu viewer_id ở manager để không
        # mất lượt đếm nếu WS nối tới trước lúc worker khởi tạo/khởi động lại, đồng thời đánh
        # thức vòng capture/encode on-demand của worker hiện tại (nếu có).
        with self._workers_lock:
            if viewer_id is not None:
                self._viewer_ids.setdefault(camera_id, set()).add(viewer_id)
            else:
                self._anon_viewers[camera_id] = self._anon_viewers.get(camera_id, 0) + 1
            count = self._total_viewers_locked(camera_id)
            worker = self._workers.get(camera_id)
        if worker:
            worker.set_viewer_count(count)

    def remove_stream_viewer(self, camera_id: int, viewer_id: int | None = None) -> None:
        with self._workers_lock:
            if viewer_id is not None:
                viewers = self._viewer_ids.get(camera_id)
                if viewers is not None:
                    viewers.discard(viewer_id)
                    if not viewers:
                        self._viewer_ids.pop(camera_id, None)
            else:
                cur = self._anon_viewers.get(camera_id, 0)
                if cur <= 1:
                    self._anon_viewers.pop(camera_id, None)
                else:
                    self._anon_viewers[camera_id] = cur - 1
            count = self._total_viewers_locked(camera_id)
            worker = self._workers.get(camera_id)
        if worker:
            worker.set_viewer_count(count)

    def grab_latest_frame(self, camera_id: int, timeout_sec: float = 2.5) -> np.ndarray | None:
        """Grab a copy of the latest decoded BGR frame, waking on-demand capture briefly if idle."""
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return None
        frame = worker.latest_frame_bgr()
        if frame is not None:
            return frame.copy()
        worker.add_viewer()
        try:
            deadline = time.time() + max(0.2, float(timeout_sec))
            while time.time() < deadline:
                frame = worker.latest_frame_bgr()
                if frame is not None:
                    return frame.copy()
                time.sleep(0.05)
            return None
        finally:
            worker.remove_viewer()

    def test_camera_ai(self, camera_id: int) -> tuple[bool, list[PlateDetection], np.ndarray | None]:
        with self._workers_lock:
            worker = self._workers.get(camera_id)
        if not worker:
            return False, [], None

        # Với on-demand, khi không có viewer JPEG nào và AI tắt thì capture đang NGHỈ ->
        # chưa có frame. Tạm đăng ký 1 viewer để đánh thức capture rồi chờ frame mới nhất
        # (AI live test ở FE vốn cũng mở sẵn 1 JPEG-WS nên thường có frame ngay, đây là lưới
        # an toàn cho lệnh test đứng một mình). Luôn remove_viewer ở finally để không kẹt.
        worker.add_viewer()
        try:
            frame_bgr = None
            deadline = time.time() + 5.0
            while time.time() < deadline:
                frame_bgr = worker.latest_frame_bgr()
                if frame_bgr is not None:
                    break
                time.sleep(0.05)
            if frame_bgr is None:
                return False, [], None

            # Thử lại trên vài frame MỚI liên tiếp nếu chưa đọc được biển - xem comment ở
            # Settings.plate_detect_retry_attempts. Dừng ngay khi có kết quả -> trường hợp
            # phổ biến (frame đầu đã đọc được) không tốn thêm gì.
            settings = get_settings()
            max_attempts = max(1, settings.plate_detect_retry_attempts)
            retry_interval = max(0.0, settings.plate_detect_retry_interval_seconds)
            last_frame = frame_bgr
            for attempt in range(max_attempts):
                detections = self._recognizer.detect(frame_bgr)
                if detections:
                    return True, detections, frame_bgr
                last_frame = frame_bgr
                if attempt < max_attempts - 1:
                    time.sleep(retry_interval)
                    fresh_frame = worker.latest_frame_bgr()
                    frame_bgr = fresh_frame if fresh_frame is not None else frame_bgr
            return True, [], last_frame
        finally:
            worker.remove_viewer()

    def _start_camera(self, camera_id: int, source_url: str) -> None:
        with self._workers_lock:
            existing = self._workers.pop(camera_id, None)
        if existing:
            existing.stop()
            if self._mediamtx is not None and self._is_rtsp(existing.source_url) and not self._is_rtsp(source_url):
                self._mediamtx.remove_camera_path(camera_id)

        # Đăng ký path MediaMTX TRƯỚC khi worker mở capture (chỉ khi nguồn là rtsp://).
        if self._mediamtx is not None and self._is_rtsp(source_url):
            self._mediamtx.upsert_camera_path(camera_id, source_url)

        worker = CameraWorker(
            camera_id=camera_id,
            source_url=source_url,
            recognizer=self._recognizer,
            config=self._config,
            on_detection=self._handle_plate_detections,
        )
        with self._workers_lock:
            worker.set_viewer_count(self._total_viewers_locked(camera_id))
            self._workers[camera_id] = worker
        worker.start()

    def _stop_camera(self, camera_id: int, source_url: str | None = None) -> None:
        with self._workers_lock:
            worker = self._workers.pop(camera_id, None)
        if worker:
            worker.stop()
        was_rtsp = (
            (worker is not None and self._is_rtsp(worker.source_url))
            or (source_url is not None and self._is_rtsp(source_url))
        )
        # Chỉ dọn path MediaMTX nếu đây là camera RTSP (nguồn USB/HTTP không dùng MediaMTX).
        if self._mediamtx is not None and was_rtsp:
            self._mediamtx.remove_camera_path(camera_id)

    def _handle_plate_detections(self, camera_id: int, detections: list[PlateDetection]) -> None:
        now = datetime.utcnow()
        min_seen = now - timedelta(seconds=self._config.plate_dedupe_seconds)

        with self._db_session_factory() as db:
            for detection in detections:
                plate = normalize_plate(detection.plate)
                if not plate:
                    continue

                duplicate_stmt = (
                    select(PlateRead)
                    .where(
                        and_(
                            PlateRead.camera_id == camera_id,
                            PlateRead.plate == plate,
                            PlateRead.seen_at >= min_seen,
                        )
                    )
                    .order_by(PlateRead.seen_at.desc())
                    .limit(1)
                )
                duplicate = db.scalar(duplicate_stmt)
                if duplicate:
                    continue

                db.add(
                    PlateRead(
                        camera_id=camera_id,
                        plate=plate,
                        confidence=detection.confidence,
                        seen_at=now,
                        linked=False,
                    )
                )

            db.commit()
