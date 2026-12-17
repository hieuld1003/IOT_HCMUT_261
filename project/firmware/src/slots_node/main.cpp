#include <Arduino.h>
#include <string.h>

#include "EspNowProtocol.h"
#include "UltrasonicSensorBus.h"

#ifndef SLOT1_TRIG
#define SLOT1_TRIG 18 // D9
#endif
#ifndef SLOT1_ECHO
#define SLOT1_ECHO 21 // D10
#endif

#ifndef SLOT2_TRIG
#define SLOT2_TRIG 10 // D7
#endif
#ifndef SLOT2_ECHO
#define SLOT2_ECHO 17 // D8
#endif

#ifndef SLOT3_TRIG
#define SLOT3_TRIG 8 // D5
#endif
#ifndef SLOT3_ECHO
#define SLOT3_ECHO 9 // D6
#endif

#ifndef SLOT4_TRIG
#define SLOT4_TRIG 6 // D3
#endif
#ifndef SLOT4_ECHO
#define SLOT4_ECHO 7 // D4
#endif

#ifndef LED_PIN
#define LED_PIN 48
#endif

#ifndef BOOT_PIN
#define BOOT_PIN 0
#endif

#ifndef NEOPIXEL_PIN
#define NEOPIXEL_PIN 45
#endif

#ifndef OCCUPIED_THRESHOLD_CM
#define OCCUPIED_THRESHOLD_CM 6.5f
#endif

#ifndef HYSTERESIS_CM
#define HYSTERESIS_CM 0.2f
#endif

#ifndef DEBOUNCE_CYCLES
#define DEBOUNCE_CYCLES 2
#endif

namespace {

constexpr size_t kNumSlots = 4;
constexpr uint32_t kPingDecayGapMs = 32;
constexpr uint32_t kPrintIntervalMs = 700;
constexpr uint32_t kHeartbeatIntervalMs = 750;

constexpr float kThresholdPresetsCm[] = {5.0f, 6.5f, 8.0f, 10.0f, 15.0f, 25.0f};
constexpr size_t kNumPresets = sizeof(kThresholdPresetsCm) / sizeof(kThresholdPresetsCm[0]);

UltrasonicBus::Slot slots[kNumSlots] = {
    UltrasonicBus::Slot(1, "A1", "D10-D9", "D9", "D10", SLOT1_TRIG, SLOT1_ECHO),
    UltrasonicBus::Slot(2, "A2", "D8-D7 ", "D7", "D8 ", SLOT2_TRIG, SLOT2_ECHO),
    UltrasonicBus::Slot(3, "A3", "D6-D5 ", "D5", "D6 ", SLOT3_TRIG, SLOT3_ECHO),
    UltrasonicBus::Slot(4, "A4", "D4-D3 ", "D3", "D4 ", SLOT4_TRIG, SLOT4_ECHO),
};

float occupiedThresholdCm = OCCUPIED_THRESHOLD_CM;
size_t thresholdPresetIdx = 1;
bool streamLive = true;
bool espNowReady = false;

UltrasonicBus::SequentialScanner<kNumSlots> scanner(
    slots, kPingDecayGapMs, occupiedThresholdCm, HYSTERESIS_CM, DEBOUNCE_CYCLES);

uint32_t espNowSeq = 0;
uint32_t lastTxMs = 0;
uint32_t lastPrintMs = 0;
uint8_t lastSentOccMask = 0xFFU;
uint8_t lastSentFaultMask = 0xFFU;
constexpr uint32_t kBootDebounceMs = 35UL;
bool bootRawPressed = false;
bool bootStablePressed = false;
uint32_t bootDebounceMs = 0;

void setNeoPixelColor(uint8_t r, uint8_t g, uint8_t b) {
  neopixelWrite(NEOPIXEL_PIN, r, g, b);
}

void updateParkingIndicators() {
  uint8_t occupiedCount = 0;
  bool anyFault = false;
  for (const UltrasonicBus::Slot &s : slots) {
    if (s.occupied) {
      occupiedCount++;
    }
    if (s.stuckHigh) {
      anyFault = true;
    }
  }

  digitalWrite(LED_PIN, (occupiedCount > 0) ? HIGH : LOW);

  if (anyFault && ((millis() / 300UL) % 2UL == 0UL)) {
    setNeoPixelColor(40, 0, 40);
  } else if (occupiedCount == 0) {
    setNeoPixelColor(0, 32, 0);
  } else if (occupiedCount < kNumSlots) {
    setNeoPixelColor(36, 20, 0);
  } else {
    setNeoPixelColor(40, 0, 0);
  }
}

ParkingProto::SlotsPacket buildSlotsPacketSnapshot() {
  ParkingProto::SlotsPacket pkt = {};
  pkt.aCount = static_cast<uint8_t>(kNumSlots);
  pkt.bCount = 0;
  pkt.bOccupiedMask = 0;
  for (size_t i = 0; i < kNumSlots; ++i) {
    const uint8_t bit = static_cast<uint8_t>(1U << i);
    if (slots[i].occupied) {
      pkt.aOccupiedMask |= bit;
    }
    if (slots[i].stuckHigh) {
      pkt.aFaultMask |= bit;
    }
    pkt.aDistMm[i] = UltrasonicBus::encodeDistMm(slots[i]);
  }
  return pkt;
}

ParkingProto::SlotsPacket buildSlotsPacket() {
  ParkingProto::SlotsPacket pkt = buildSlotsPacketSnapshot();
  ParkingProto::finalizePacket(pkt, ParkingProto::MSG_SLOTS_STATUS, ++espNowSeq);
  return pkt;
}

void broadcastSlotsStatus(const char *reason, bool logTx) {
  if (!espNowReady) {
    return;
  }
  const ParkingProto::SlotsPacket pkt = buildSlotsPacket();
  const bool ok = ParkingProto::sendBroadcast(pkt);
  lastTxMs = millis();
  lastSentOccMask = pkt.aOccupiedMask;
  lastSentFaultMask = pkt.aFaultMask;

  if (logTx) {
    const ParkingProto::GuidanceResult g = ParkingProto::computeGuidance(pkt);
    Serial.printf("[ESPNOW TX:%s] seq=%lu ok=%d | occMask=0x%02X fault=0x%02X | Free=%u/%u -> Guide=%s\r\n",
                  reason,
                  static_cast<unsigned long>(pkt.seq),
                  ok ? 1 : 0,
                  pkt.aOccupiedMask,
                  pkt.aFaultMask,
                  g.freeCount,
                  g.totalCount,
                  g.recommendedLabel);
  }
}

const char *slotBadge(const UltrasonicBus::Slot &s) {
  if (s.stuckHigh) {
    return "ERR ";
  }
  return s.occupied ? "CAR " : "FREE";
}

void printSlotCell(const UltrasonicBus::Slot &s) {
  Serial.printf("%s(%s,%s): ", s.name, s.portLabel, UltrasonicBus::modeName(s));
  if (s.stuckHigh) {
    Serial.printf("STUCK_HIGH           [%s]", slotBadge(s));
  } else if (!s.hasLatest) {
    Serial.printf("NO_ECHO              [%s]", slotBadge(s));
  } else if (s.mode == UltrasonicBus::MODE_GPIO) {
    Serial.printf("%5.1fcm(%4luus,j%3.1f) [%s]",
                  s.medianCm,
                  static_cast<unsigned long>(s.medianUs),
                  s.jitterCm,
                  slotBadge(s));
  } else {
    Serial.printf("%5.1fcm (non-GPIO)   [%s]", s.medianCm, slotBadge(s));
  }
}

void printLotDashboard(bool forcePrint) {
  const uint32_t now = millis();
  if (!forcePrint && (!streamLive || (now - lastPrintMs) < kPrintIntervalMs)) {
    return;
  }
  lastPrintMs = now;

  const ParkingProto::SlotsPacket pkt = buildSlotsPacketSnapshot();
  const ParkingProto::GuidanceResult g = ParkingProto::computeGuidance(pkt);

  Serial.printf("[LOT Free %u/%u | thr<=%.1fcm | Guide: %-4s]  A1:[%s] A2:[%s] A3:[%s] A4:[%s]\r\n",
                g.freeCount,
                kNumSlots,
                occupiedThresholdCm,
                g.recommendedLabel,
                slotBadge(slots[0]),
                slotBadge(slots[1]),
                slotBadge(slots[2]),
                slotBadge(slots[3]));
  Serial.print("  ");
  printSlotCell(slots[0]);
  Serial.print(" | ");
  printSlotCell(slots[1]);
  Serial.println();
  Serial.print("  ");
  printSlotCell(slots[2]);
  Serial.print(" | ");
  printSlotCell(slots[3]);
  Serial.println();
}

void printStatsSummary() {
  Serial.println("\r\n================ A1..A4 ULTRASONIC STATS ================");
  for (const UltrasonicBus::Slot &s : slots) {
    const double avg = (s.okCount > 0) ? (s.sumCm / s.okCount) : 0.0;
    Serial.printf("  %s (%s | %s): ok=%-4lu tout=%-3lu stuck=%-3lu",
                  s.name,
                  s.portLabel,
                  UltrasonicBus::modeName(s),
                  static_cast<unsigned long>(s.okCount),
                  static_cast<unsigned long>(s.timeoutCount),
                  static_cast<unsigned long>(s.stuckCount));
    if (s.okCount > 0) {
      Serial.printf(" | min=%5.1f avg=%5.1f max=%5.1f cm [%s]\r\n",
                    s.sessionMinCm,
                    avg,
                    s.sessionMaxCm,
                    slotBadge(s));
    } else {
      Serial.printf(" | min=   -- avg=   -- max=   -- cm [%s]\r\n", slotBadge(s));
    }
  }
  Serial.println("=========================================================");
}

void runProbeAll() {
  Serial.println("\r\n[DIAG] Probing 4 slots A1..A4 (D10-D9 .. D4-D3)...");
  scanner.probeAll();
  Serial.println("[DIAG] Done.\r\n");
}

void printHelp() {
  Serial.println("\r\n--- SLOTS_NODE (A1..A4 -> ESP-NOW) Commands ---");
  Serial.println("  t : Cycle car-detection threshold (5.0 / 6.5 / 8.0 / 10.0 / 15.0 / 25.0 cm)");
  Serial.println("  p : Force send ESP-NOW SlotsPacket immediately");
  Serial.println("  s : Print min/avg/max summary for A1..A4");
  Serial.println("  c : Clear stats counters");
  Serial.println("  d : Re-run GPIO/I2C/UART diagnostics on D10-D9..D4-D3");
  Serial.println("  r : Toggle live stream print (ON/OFF)");
  Serial.println("  h : Show this help");
  Serial.println("-------------------------------------------------");
}

void handleSerialCommands() {
  while (Serial.available() > 0) {
    const int ch = Serial.read();
    switch (ch) {
      case 't':
      case 'T':
        thresholdPresetIdx = (thresholdPresetIdx + 1) % kNumPresets;
        occupiedThresholdCm = kThresholdPresetsCm[thresholdPresetIdx];
        Serial.printf("[CFG] Threshold -> <= %.1f cm (clear > %.1f cm)\r\n",
                      occupiedThresholdCm,
                      occupiedThresholdCm + HYSTERESIS_CM);
        break;
      case 'p':
      case 'P':
        broadcastSlotsStatus("MANUAL", true);
        break;
      case 's':
      case 'S':
        printStatsSummary();
        break;
      case 'c':
      case 'C':
        for (UltrasonicBus::Slot &s : slots) {
          UltrasonicBus::resetSlotStats(s);
        }
        Serial.println("[STATS] Cleared A1..A4 stats.");
        break;
      case 'd':
      case 'D':
        runProbeAll();
        updateParkingIndicators();
        broadcastSlotsStatus("PROBE", true);
        break;
      case 'r':
      case 'R':
        streamLive = !streamLive;
        Serial.printf("[UI] Live stream %s\r\n", streamLive ? "ON" : "OFF");
        break;
      case 'h':
      case 'H':
      case '?':
        printHelp();
        break;
      default:
        break;
    }
  }
}

} // namespace

void setup() {
  pinMode(LED_PIN, OUTPUT);
  pinMode(BOOT_PIN, INPUT_PULLUP);
  digitalWrite(LED_PIN, LOW);
  setNeoPixelColor(0, 16, 32);

  Serial.setTxBufferSize(1024);
  Serial.begin(115200);
  for (int i = 0; i < 10; ++i) {
    setNeoPixelColor(0, (i % 2 == 0) ? 16 : 0, (i % 2 == 0) ? 32 : 0);
    delay(250);
  }

  Serial.println("\r\n=== SLOTS_NODE (A1..A4 Ultrasonic -> ESP-NOW) ===");
  Serial.printf("[CFG] Threshold <= %.1f cm (clear > %.1f cm, debounce=%u)\r\n",
                occupiedThresholdCm,
                occupiedThresholdCm + HYSTERESIS_CM,
                DEBOUNCE_CYCLES);

  espNowReady = ParkingProto::initEspNowBroadcast(nullptr);
  Serial.printf("[ESPNOW] init=%s | STA MAC=%s | channel=%d\r\n",
                espNowReady ? "OK" : "FAILED",
                WiFi.macAddress().c_str(),
                ESPNOW_CHANNEL);

  runProbeAll();
  updateParkingIndicators();
  broadcastSlotsStatus("BOOT", true);
  printHelp();
}

void loop() {
  const uint32_t now = millis();
  const bool rawBoot = (digitalRead(BOOT_PIN) == LOW);
  if (rawBoot != bootRawPressed) {
    bootRawPressed = rawBoot;
    bootDebounceMs = now;
  }
  if ((now - bootDebounceMs) >= kBootDebounceMs && rawBoot != bootStablePressed) {
    bootStablePressed = rawBoot;
    if (bootStablePressed) {
      runProbeAll();
      updateParkingIndicators();
      broadcastSlotsStatus("BOOT_BTN", true);
    }
  }

  handleSerialCommands();

  size_t idx = 0;
  bool changed = false;
  bool fullSweep = false;
  if (scanner.step(idx, changed, fullSweep)) {
    if (changed) {
      Serial.printf("[EVENT] %s (%s) -> %s (dist=%.1fcm)\r\n",
                    slots[idx].name,
                    slots[idx].portLabel,
                    slots[idx].occupied ? "CAR DETECTED" : "SLOT FREE",
                    slots[idx].hasLatest ? slots[idx].medianCm : -1.0f);
      updateParkingIndicators();
      broadcastSlotsStatus("CHANGE", true);
      printLotDashboard(true);
    } else if (fullSweep) {
      updateParkingIndicators();
      printLotDashboard(false);
    }
  }

  // Also check if fault mask changed even without occupancy flip, or periodic heartbeat
  const uint32_t nowTx = millis();
  uint8_t curFaultMask = 0;
  for (size_t i = 0; i < kNumSlots; ++i) {
    if (slots[i].stuckHigh) {
      curFaultMask |= static_cast<uint8_t>(1U << i);
    }
  }
  if (curFaultMask != lastSentFaultMask) {
    broadcastSlotsStatus("FAULT", true);
  } else if ((nowTx - lastTxMs) >= kHeartbeatIntervalMs) {
    broadcastSlotsStatus("HB", false);
  }
}
