from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

# Client tối giản cho MediaMTX Control API (v3) - chỉ dùng stdlib urllib để KHÔNG kéo thêm
# dependency (httpx/requests) vào image vốn đã nặng vì opencv/onnxruntime trên NUC. Các lời
# gọi ở đây thưa (chỉ khi camera được bật/tắt/xoá) nên chạy đồng bộ, đơn giản là đủ.
#
# Backend là bên DUY NHẤT quản lý path của MediaMTX: mỗi camera RTSP <-> 1 path tên cam<id>,
# source trỏ thẳng URL RTSP của camera, sourceOnDemand=yes để MediaMTX chỉ nối camera khi có
# người đọc (browser WebRTC hoặc AI worker) - camera vì thế chỉ chịu đúng 1 kết nối.


class MediaMTXClient:
    def __init__(
        self,
        api_url: str,
        timeout: float = 2.0,
        unreachable_cooldown: float = 30.0,
    ) -> None:
        # Bỏ dấu "/" cuối để ghép path cho gọn.
        self._base = api_url.rstrip("/")
        self._timeout = timeout
        self._unreachable_cooldown = unreachable_cooldown
        self._state_lock = threading.Lock()
        self._unreachable_until = 0.0
        self._ever_connected = False
        self._probe_thread: threading.Thread | None = None
        self._probe_done = threading.Event()

    @property
    def is_reachable(self) -> bool:
        with self._state_lock:
            return self._ever_connected

    @staticmethod
    def path_name(camera_id: int) -> str:
        return f"cam{camera_id}"

    def _mark_reachable(self) -> None:
        with self._state_lock:
            self._ever_connected = True
            self._unreachable_until = 0.0

    def _mark_unreachable(self) -> None:
        with self._state_lock:
            self._ever_connected = False
            self._unreachable_until = time.monotonic() + self._unreachable_cooldown

    def _probe_worker(self) -> None:
        try:
            url = f"{self._base}/v3/config/paths/list"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    _ = resp.read()
                self._mark_reachable()
            except urllib.error.HTTPError:
                # Server phản hồi HTTP (kể cả 401/404) tức là MediaMTX đang chạy.
                self._mark_reachable()
            except (urllib.error.URLError, TimeoutError, OSError):
                self._mark_unreachable()
        finally:
            self._probe_done.set()

    def probe_async(self) -> None:
        """Thăm dò MediaMTX ở background để nếu đang chạy bare-metal (Windows không resolve
        được hostname `mediamtx`), DNS timeout (~7s) chạy nền từ lúc khởi động, không làm
        lag thao tác thêm/xoá camera trên UI."""
        with self._state_lock:
            if time.monotonic() < self._unreachable_until:
                return
            if self._probe_thread and self._probe_thread.is_alive():
                return
            self._probe_done.clear()
            self._probe_thread = threading.Thread(
                target=self._probe_worker,
                daemon=True,
                name="mediamtx-probe",
            )
            self._probe_thread.start()

    def _ensure_reachable(self, wait_timeout: float = 0.6) -> bool:
        with self._state_lock:
            if time.monotonic() < self._unreachable_until:
                return False
            if self._ever_connected:
                return True
        self.probe_async()
        # Docker Compose DNS nội bộ phản hồi vài ms; nếu quá wait_timeout chưa xong
        # (thường do Windows DNS/NetBIOS rơi vào timeout ~7s cho host không tồn tại), coi
        # như chưa kết nối được và cooldown để không block HTTP handler.
        if not self._probe_done.wait(timeout=wait_timeout):
            self._mark_unreachable()
            return False
        with self._state_lock:
            return self._ever_connected

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | None]:
        url = f"{self._base}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                raw = resp.read()
                parsed = json.loads(raw) if raw else None
                self._mark_reachable()
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            # 400 khi add path đã tồn tại / xoá path không tồn tại - caller tự xử lý.
            self._mark_reachable()
            return exc.code, None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            # MediaMTX chưa sẵn sàng / không kết nối được - đánh dấu cooldown để các
            # thao tác tiếp theo không lặp lại 7s DNS timeout.
            self._mark_unreachable()
            print(f"[MEDIAMTX] {method} {path} lỗi kết nối: {exc}")
            return 0, None

    def upsert_camera_path(self, camera_id: int, rtsp_url: str) -> bool:
        """Tạo/cập nhật path cam<id> trỏ tới RTSP camera. Idempotent: nếu đã tồn tại thì
        replace để URL luôn khớp với DB (camera có thể được sửa source_url)."""
        if not self._ensure_reachable(wait_timeout=0.6):
            return False
        name = self.path_name(camera_id)
        conf = {
            "source": rtsp_url,
            # Chỉ kết nối camera khi có reader -> camera chịu tối đa 1 kết nối, và tự ngắt
            # khi không ai xem (tiết kiệm băng thông/CPU trên NUC).
            "sourceOnDemand": True,
            # Ép TCP cho ổn định (khớp cấu hình phía backend & Docker Desktop/Windows).
            "rtspTransport": "tcp",
        }
        # /add trả 400 nếu path đã tồn tại -> fallback sang /replace (POST, không phải PATCH)
        # để ghi đè cấu hình. Xảy ra khi backend restart mà MediaMTX vẫn giữ path cũ: bootstrap
        # re-add path đã có, cần replace để source luôn khớp DB (camera có thể đã đổi URL).
        status, _ = self._request("POST", f"/v3/config/paths/add/{name}", conf)
        if status in (200, 201):
            return True
        if status == 0:
            return False
        status, _ = self._request("POST", f"/v3/config/paths/replace/{name}", conf)
        return status in (200, 201)

    def remove_camera_path(self, camera_id: int) -> bool:
        if not self._ensure_reachable(wait_timeout=0.2):
            return True
        name = self.path_name(camera_id)
        status, _ = self._request("DELETE", f"/v3/config/paths/delete/{name}")
        # 200 = xoá được, 404/400 = vốn không tồn tại -> coi như đã sạch.
        return status in (200, 201, 404, 400)
