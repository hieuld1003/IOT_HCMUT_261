import os
import time
import cv2
import numpy as np

def scan_and_open_all(max_cams=6):
    caps = {}
    print("[INFO] Đang tìm các webcam USB đang kết nối...")
    for idx in range(max_cams):
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
        if cap.isOpened():
            ret, _ = cap.read()
            if ret:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                caps[idx] = cap
                print(f"[FOUND] Nhận diện thành công: CAMERA [{idx}]")
            else:
                cap.release()
        else:
            cap.release()
    return caps

def draw_label(frame, text, color=(0, 255, 0)):
    h, w = frame.shape[:2]
    # Vẽ thanh viền tối phía trên
    cv2.rectangle(frame, (0, 0), (w, 60), (0, 0, 0), -1)
    # Vẽ chữ lớn
    cv2.putText(frame, text, (15, 42), cv2.FONT_HERSHEY_DUPLEX, 1.1, color, 2, cv2.LINE_AA)
    # Vẽ thông tin hướng dẫn
    hint = "Lay tay che thu de nhan dien"
    cv2.putText(frame, hint, (15, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return frame

def main():
    caps = scan_and_open_all()
    if not caps:
        print("[ERROR] Không tìm thấy camera USB nào! Vui lòng kiểm tra lại dây cắm.")
        return

    cam_indices = sorted(caps.keys())
    print(f"\n[OK] Đang mở cùng lúc {len(cam_indices)} camera: {cam_indices}")
    print("[TIP] Ban chi can gio tay hoac che vao tung camera de biet no la so may!")
    print("[TIP] Nhan 'q' hoac 'ESC' de dong cua so.\n")

    win_name = "NHAN DIEN CAMERA USB (Lay tay che vao cam de biet so) - Nhan Q de thoat"
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)

    # Kích thước chuẩn cho mỗi ô preview
    tile_w, tile_h = 480, 360

    try:
        while True:
            tiles = []
            for idx in cam_indices:
                cap = caps[idx]
                ret, frame = cap.read()
                if not ret or frame is None:
                    frame = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
                    cv2.putText(frame, f"CAM [{idx}] (Mat tin hieu)", (20, tile_h // 2),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                else:
                    frame = cv2.resize(frame, (tile_w, tile_h), interpolation=cv2.INTER_LINEAR)
                    frame = draw_label(frame, f">> CAMERA [{idx}] <<", color=(0, 255, 255) if idx == 0 else (0, 255, 0))

                tiles.append(frame)

            # Ghép khung hình hiển thị
            n = len(tiles)
            if n == 1:
                grid = tiles[0]
            elif n == 2:
                grid = np.hstack([tiles[0], tiles[1]])
            elif n == 3:
                blank = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
                top = np.hstack([tiles[0], tiles[1]])
                bot = np.hstack([tiles[2], blank])
                grid = np.vstack([top, bot])
            else: # 4 camera trở lên
                top = np.hstack([tiles[0], tiles[1]])
                bot = np.hstack([tiles[2], tiles[3]])
                grid = np.vstack([top, bot])

            cv2.imshow(win_name, grid)

            key = cv2.waitKey(1) & 0xFF
            if key == ord('q') or key == 27:
                break

    finally:
        for cap in caps.values():
            cap.release()
        cv2.destroyAllWindows()
        print("[INFO] Da dong tat ca camera.")

if __name__ == "__main__":
    main()
