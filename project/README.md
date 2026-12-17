# Smart Car Parking System with Hybrid Slot Guidance, ANPR, and CoreIOT Integration

**Course Project – CO3037 Internet of Things Application Development (Semester 261, Class CC01)**  
Ho Chi Minh City University of Technology (HCMUT) – VNU-HCM | Instructor: Dr. Nguyễn Hòa Hưng

- **Source Code (`project/`):** [`https://github.com/hieuld1003/IOT_HCMUT_261/tree/main/project`](https://github.com/hieuld1003/IOT_HCMUT_261/tree/main/project)
- **Demo Video:** [Google Drive (03:50)](https://drive.google.com/file/d/1Q0Y5d_i3GVmd0DEw5f-KGQrDpwFrsfr3/view?usp=drivesdk)
- **Report LaTeX Source:** [`report/main.tex`](report/main.tex)

---

## 1. Group Members & Task Assignment

| No. | Full Name | Student ID | Assigned Responsibilities | Share |
| :---: | :--- | :---: | :--- | :---: |
| 1 | Đoàn Quang Đăng | 2352249 | Hardware wiring, 3-node ESP32-S3 (YoloUNO) PlatformIO firmware, and ESP-NOW wireless communication (`T06`) | 34% |
| 2 | Lương Đức Hiếu | 2352324 | PC Local IoT Gateway (FastAPI / SQLite / USB Serial), Edge AI ANPR & Zone B Slot AI, and Local WebApp UI (`T08`, `T09`, `T10`, `N06`) | 33% |
| 3 | Chu Lê Hoàng | 2352346 | CoreIOT Gateway synchronization, Dashboard, RuleChain & Threshold Alarms, experimental benchmarking, and report (`T11`, `T12`, `T13`, `T15`) | 33% |

---

## 2. System Overview & Claimed Grading Elements

This benchtop 8-bay smart car parking system combines **ESP-NOW multi-node wireless sensing (`T06`)**, a **PC Local IoT Gateway with Edge AI (`T08`, `T09`, `T10`, `N06`)**, and **CoreIOT Cloud Gateway synchronization (`T11`, `T12`, `T13`, `T15`)**:

- **Zone A (`A1`–`A4`, Ultrasonic):** Scanned by `slots_node` (YoloUNO ESP32-S3) via 4 HC-SR04 / OhStem V3 sensors (`<= 6.5 cm`, 3-sample median, 0.2 cm hysteresis, 2-cycle debounce) and broadcast over ESP-NOW Channel 1.
- **Gate Controller (`gate_node`):** Reads I2C RC522 RFID (`0x2C`), detects waiting vehicles with Entry/Exit ultrasonic sensors (`<= 5.0 cm`), drives dual SG90 barrier servos (50 Hz LEDC PWM) and 4-channel I2C relay (`0x11`) from an external 5V rail, bridges USB CDC (`115200 bps`) $\leftrightarrow$ ESP-NOW, and fails over automatically to standalone `A1`–`A4` card-memory mode after `7.5 s` without PC heartbeat.
- **Roadside Guidance (`display_node`):** 128$\times$64 SH1106 I2C OLED showing the 8-bay map (`A1`–`A4`, `B1`–`B4`), free count, motorbike counter, recommended bay, turn hint (`QUEO TRAI` / `DI THANG`), link badges (`S+G+P+`), and `BOOT` priority override buttons.
- **PC Local IoT Gateway (`backend/` + `frontend/`):** FastAPI (`:8010`) + SQLite (WAL) executing two-stage YOLOv5 ONNX Vietnamese ANPR (`LP_detector.onnx`, `LP_ocr.onnx`) on Entry/Exit webcams, hybrid Zone B occupancy (`yolo11n-seg.onnx` + calibrated `achrom_v2` HSV/Canny baseline) every `2.0 s`, Pending Review Security Override Check (SOC) queue, and CoreIOT MQTT Gateway sync (`v1/gateway/*`).
- **CoreIOT Cloud (`coreiot/`):** 16-widget Dashboard (`CoreIOT_Dashboard_SmartParking.json`) and 25-node Root RuleChain (`CoreIOT_RuleChain_SmartParking.json`) managing 4 virtual sub-devices (`SmartParking_Gateway`, `Gate_Node_01`, `Sensor_Zone_A`, `Camera_Zone_B`), threshold alarms, and bidirectional RPCs (`open_entry`, `open_exit`, `adjust_moto`, `set_full_alert`).

**Self-Assessed Score Summary:** Technology `8/8` (raw sum `9.0`: `T06=1.5`, `T08=1.0`, `T09=1.0`, `T10=1.0`, `T11=1.0`, `T12=1.0`, `T13=0.5`, `T15=2.0`) + Advanced `1/1` (`N06=1.0`).

---

## 3. Repository Directory Structure

```text
project/
├── backend/
│   ├── app/
│   │   ├── core/config.py                      # Environment settings (ports, AI thresholds, CoreIOT)
│   │   ├── database/                           # SQLAlchemy engine & SQLite WAL initialization
│   │   ├── modules/                            # auth, cameras, parking_lots, parking_slots,
│   │   │                                       # rfid, sessions, plates, ai, coreiot, dashboard, logs
│   │   ├── services/
│   │   │   ├── yolo_onnx_plate_recognizer.py   # 2-stage YOLOv5 ONNX ANPR engine
│   │   │   ├── slot_camera_monitor.py          # Zone B yolo11n-seg + calibrated baseline monitor
│   │   │   ├── rfid_usb_reader.py              # Non-blocking COM8 USB CDC serial bridge & queue
│   │   │   └── coreiot_gateway.py              # CoreIOT MQTT Gateway (4 virtual sub-devices)
│   │   └── main.py                             # FastAPI lifespan, workers & static UI mount
│   ├── data/models_store/                      # LP_detector.onnx, LP_ocr.onnx, yolo11n-seg.onnx
│   ├── .env.example                            # Sanitized configuration template
│   └── requirements.txt
├── frontend/renderer/                          # Static 5-module WebApp HTML/CSS/ES-module JS (:8010)
├── firmware/                                   # PlatformIO 3-node ESP32-S3 (YoloUNO) project
│   ├── boards/yolo_uno.json
│   ├── include/{EspNowProtocol.h, UltrasonicSensorBus.h}
│   ├── lib/ohstem_i2c/                         # OhStem I2C RC522 RFID & 4-ch Relay drivers
│   ├── src/{gate_node, slots_node, display_node}/main.cpp
│   ├── nap_tat_ca.ps1                          # Batch build/flash script for COM7/COM8/COM16
│   └── platformio.ini
├── coreiot/
│   ├── CoreIOT_Dashboard_SmartParking.json     # Importable 16-widget CoreIOT Dashboard
│   └── CoreIOT_RuleChain_SmartParking.json     # Importable 25-node CoreIOT RuleChain
├── Scripts/identify_cameras.py                 # Helper to probe local USB webcam indices
├── report/                                     # LaTeX report source (main.tex) and figures (assets/)
├── run_backend.bat / run_backend.ps1           # One-click Windows backend launcher
├── check_cams.bat                              # One-click webcam index detector
└── README.md
```

---

## 4. Hardware Pinout Summary

All three YoloUNO (ESP32-S3) boards share I2C pins `SDA = GPIO 11`, `SCL = GPIO 12`, `NEOPIXEL = GPIO 45`, `BOOT = GPIO 0`, and ESP-NOW **Channel 1**. Power `gate_node` via an external **5V supply** (common GND) to prevent brownouts during dual SG90 servo + relay actuation.

| Node (Default Port) | Peripheral | Interface | ESP32-S3 GPIO | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `slots_node` (`COM7`) | Ultrasonic `A1`–`A4` | GPIO Trig/Echo | `18/21`, `10/17`, `8/9`, `6/7` | $\le 6.5\,\text{cm}$ threshold, `0.2 cm` hysteresis |
| `gate_node` (`COM8`) | Entry / Exit US | GPIO Trig/Echo | `6/7` (Entry), `18/21` (Exit) | $\le 5.0\,\text{cm}$ vehicle transit threshold |
| `gate_node` (`COM8`) | Entry / Exit Servos | 50 Hz LEDC PWM | `GPIO 48` (In), `GPIO 5` (Out) | Closed `90°`, Open `20°` |
| `gate_node` (`COM8`) | RFID RC522 / Relay 4CH | I2C (`0x2C` / `0x11`) | `SDA 11 / SCL 12` | Relay Ch1 Entry, Ch2 Exit (3x I2C retry) |
| `gate_node` (`COM8`) | Buzzer | LEDC PWM | `GPIO 47` | Active-low audible feedback |
| `display_node` (`COM16`) | OLED 1.3" SH1106 | I2C (`U8g2`) | `SDA 11 / SCL 12` | 128$\times$64 px, `200 ms` refresh |

---

## 5. Environment Requirements, Installation & Running

### Prerequisites
- **Firmware:** PlatformIO Core (or VS Code PlatformIO IDE), Espressif32 platform (`yolo_uno`), `olikraus/U8g2@^2.36.0`, USB CDC drivers (`COM7`, `COM8`, `COM16`).
- **PC Gateway:** Python `>= 3.10` (`3.12` tested) with dependencies in [`backend/requirements.txt`](backend/requirements.txt) (`fastapi==0.116.1`, `uvicorn[standard]==0.35.0`, `sqlalchemy==2.0.43`, `onnxruntime==1.27.0`, `opencv-python-headless==4.12.0.88`, `numpy==2.2.6`, `pyserial==3.5`, `paho-mqtt==2.1.0`, `pyjwt==2.10.1`, `python-dotenv==1.1.1`).

### Step 1: Clone & Configure Backend
```powershell
git clone https://github.com/hieuld1003/IOT_HCMUT_261.git
cd IOT_HCMUT_261\project

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt

Copy-Item backend\.env.example backend\.env
```
Edit `backend\.env` (never commit `.env` or real tokens to Git):
- Set `RFID_USB_PORT=COM8` (adjust to your `gate_node` COM port).
- Keep `ANPR_USE_APPEARANCE_COMPARE=false` and `STREAM_WEBRTC_ENABLED=false` for USB webcam benchtop operation.

### Step 2: Configure CoreIOT Cloud
1. Sign in at `https://app.coreiot.io`, go to **Entities $\rightarrow$ Devices $\rightarrow$ `+ Add device`**, create `SmartParking_PC_Gateway` with **`Is gateway` checked**, and copy its **Access Token**.
2. Go to **Dashboards $\rightarrow$ `+` $\rightarrow$ Import dashboard** and import [`coreiot/CoreIOT_Dashboard_SmartParking.json`](coreiot/CoreIOT_Dashboard_SmartParking.json).
3. Go to **Rule chains $\rightarrow$ `+` $\rightarrow$ Import rule chain**, import [`coreiot/CoreIOT_RuleChain_SmartParking.json`](coreiot/CoreIOT_RuleChain_SmartParking.json), and set it as **Root Rule Chain**.

### Step 3: Flash ESP32-S3 Nodes & Launch PC Gateway
> Ensure the PC backend is stopped before flashing so `COM8` is free.

```powershell
# 1. Build and flash all 3 YoloUNO boards (COM7, COM8, COM16)
cd firmware
.\nap_tat_ca.ps1

# 2. Connect gate_node external 5V rail + 3 USB cameras, then start PC Gateway
cd ..
.\run_backend.bat
```

Verify startup terminal logs show:
- `Loaded recognizer: app.services.yolo_onnx_plate_recognizer:YoloOnnxPlateRecognizer`
- `[RFID USB] Connected: COM8`
- `[SLOT AI] Monitor started`
- `[COREIOT] Connected to CoreIOT Gateway MQTT`

### Step 4: Initial WebApp Setup
1. Open `http://localhost:8010` (default login: `admin` / `admin`).
2. Under **Setup & System $\rightarrow$ Cameras** & **Parking Lots**, assign the 3 USB cameras (`cam vao`, `cam ra`, `cam slot B`) and enable **AI ANPR** and **Auto-open barrier on match**.
3. Under **Setup & System $\rightarrow$ System**, paste the CoreIOT Gateway Access Token, enable CoreIOT MQTT Gateway, and click **Save & Connect**.
4. In **Live Operations**, with bays `B1`–`B4` empty, click **Scan B1-B4 Now** $\rightarrow$ **Calibrate Empty B1-B4**.
