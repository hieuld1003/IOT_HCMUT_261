#include <Arduino.h>
#include <Wire.h>
#include <esp_system.h>
#include <math.h>
#include <string.h>

#include "EspNowProtocol.h"
#include "OhStemRelay4Ch.h"
#include "OhStemRfidI2c.h"
#include "UltrasonicSensorBus.h"

#ifndef I2C_SDA_PIN
#define I2C_SDA_PIN 11
#endif
#ifndef I2C_SCL_PIN
#define I2C_SCL_PIN 12
#endif
#ifndef RFID_I2C_ADDR
#define RFID_I2C_ADDR 0x2C
#endif
#ifndef RELAY_I2C_ADDR
#define RELAY_I2C_ADDR 0x11
#endif

#ifndef BUZZER_PIN
#define BUZZER_PIN 47
#endif
#ifndef BUZZER_ACTIVE_LOW
#define BUZZER_ACTIVE_LOW 1
#endif
#ifndef BUZZER_VOLUME
#define BUZZER_VOLUME 100
#endif

#ifndef SERVO1_PIN
#define SERVO1_PIN 48 // D13 - Servo XANH (CONG VAO)
#endif
#ifndef SERVO2_PIN
#define SERVO2_PIN 5 // D2 - Servo TIM (CONG RA)
#endif
#ifndef SERVO2_INVERTED
#define SERVO2_INVERTED 0
#endif

#ifndef GATE_CLOSE_ANGLE
#define GATE_CLOSE_ANGLE 90
#endif
#ifndef GATE_OPEN_DELTA_DEG
#define GATE_OPEN_DELTA_DEG 70
#endif
#ifndef GATE_OPEN_ANGLE
#define GATE_OPEN_ANGLE (GATE_CLOSE_ANGLE - GATE_OPEN_DELTA_DEG)
#endif
#ifndef GATE_WAIT_ENTRY_TIMEOUT_MS
#define GATE_WAIT_ENTRY_TIMEOUT_MS 15000UL
#endif

#ifndef GATE_CAR_THRESHOLD_CM
#define GATE_CAR_THRESHOLD_CM 5.0f
#endif
#ifndef GATE_CAR_HYSTERESIS_CM
#define GATE_CAR_HYSTERESIS_CM 0.2f
#endif

#ifndef US_ENTRY_TRIG
#define US_ENTRY_TRIG 6 // D3 - OhStem V3 (cung phia Servo XANH - CONG VAO)
#endif
#ifndef US_ENTRY_ECHO
#define US_ENTRY_ECHO 7 // D4
#endif
#ifndef US_EXIT_TRIG
#define US_EXIT_TRIG 18 // D9 - HC-SR04 (cung phia Servo TIM - CONG RA)
#endif
#ifndef US_EXIT_ECHO
#define US_EXIT_ECHO 21 // D10
#endif

#ifndef NEOPIXEL_PIN
#define NEOPIXEL_PIN 45
#endif

namespace {

constexpr uint8_t kBuzzerLedcCh = 0;
constexpr uint8_t kBuzzerResBits = 10;
constexpr uint8_t kServoEntryLedcCh = 2; // Timer 1
constexpr uint8_t kServoExitLedcCh = 3;  // Timer 1
constexpr uint32_t kServoPwmHz = 50;
constexpr uint8_t kServoResBits = 14;
constexpr float kServoPeriodUs = 20000.0f;
constexpr float kServoMinPulseUs = 550.0f;
constexpr float kServoMaxPulseUs = 2450.0f;
constexpr int kServoStepDeg = 3;
constexpr uint32_t kServoStepDelayMs = 18;

constexpr uint8_t kRelayChEntry = 1;
constexpr uint8_t kRelayChExit = 2;

constexpr uint32_t kGatePingGapMs = 35;
constexpr uint8_t kGateDebounceCycles = 2;
constexpr uint32_t kUsPrintIntervalMs = 700;
constexpr uint32_t kRfidPollIntervalMs = 90;
constexpr uint32_t kRfidDebounceMs = 1200;
constexpr uint32_t kSlotsTimeoutMs = 5000;
constexpr uint32_t kGateHeartbeatMs = 1000;
constexpr uint32_t kAlertHoldMs = 2400;
constexpr uint32_t kGatePassingTimeoutMs = 20000UL;
constexpr uint32_t kCarClearConfirmMs = 250UL;

OhStemRelay4Ch relay;
OhStemRfidI2c rfid;

float gateThresholdCm = GATE_CAR_THRESHOLD_CM;
UltrasonicBus::Slot gateSensors[2] = {
    UltrasonicBus::Slot(1, "ENTRY", "D4-D3 ", "D3", "D4 ", US_ENTRY_TRIG, US_ENTRY_ECHO),
    UltrasonicBus::Slot(2, "EXIT ", "D10-D9", "D9", "D10", US_EXIT_TRIG, US_EXIT_ECHO),
};
UltrasonicBus::SequentialScanner<2> gateScanner(
    gateSensors, kGatePingGapMs, gateThresholdCm, GATE_CAR_HYSTERESIS_CM, kGateDebounceCycles);

// Slot-indexed card memory (A1..A4) + gate FSM
constexpr size_t kMaxCards = ParkingProto::kMaxCards;
constexpr uint32_t kPlacementWindowMs = 25000UL;

struct SlotCardRecord {
  char uid[32];
  bool pendingPlacement;
  uint32_t entryMs;
};

SlotCardRecord slotCards[kMaxCards] = {};
uint8_t prevSlotsOccupiedMask = 0;
bool slotsBaselineInitialized = false;

int8_t pendingEntrySlotIdx = -1; // >=0 for RFID entry, -1 for VIP priority entry
int8_t pendingExitSlotIdx = -1;  // >=0 for RFID exit,  -1 for VIP priority exit
bool priorityActive = false;
char lastCardUid[32] = {0};
char deniedCardUid[32] = {0};

ParkingProto::GateState gateState = ParkingProto::GATE_IDLE;
int servoAngles[2] = {GATE_CLOSE_ANGLE, GATE_CLOSE_ANGLE};
int servoTargetAngles[2] = {GATE_CLOSE_ANGLE, GATE_CLOSE_ANGLE};
uint32_t servoNextStepMs[2] = {0, 0};
bool servoPendingRelayOff[2] = {false, false};
uint32_t servoRelayOffAtMs[2] = {0, 0};
uint32_t gateOpenedMs = 0;
uint32_t gatePassingStartMs = 0;
uint32_t carClearSinceMs = 0;
uint32_t deniedUntilMs = 0;

// RFID polling debounce
uint32_t lastRfidPollMs = 0;
uint32_t lastRfidAcceptMs = 0;
uint8_t rfidAbsentCount = 0;
char lastRfidSeen[32] = {0};

// ESP-NOW state
bool espNowReady = false;
uint32_t gateTxSeq = 0;
uint32_t lastGateTxMs = 0;
uint32_t lastUsPrintMs = 0;
bool streamUltrasonic = true;

// PC Gateway & 8-slot Bridge state
constexpr uint32_t kPcSyncTimeoutMs = 7500UL;
constexpr uint32_t kCamTxIntervalMs = 1200UL;
constexpr uint32_t kPcTelemetryIntervalMs = 500UL;
uint32_t lastPcSyncMs = 0;
uint32_t camTxSeq = 0;
uint32_t lastCamTxMs = 0;
uint32_t lastPcTelemetryMs = 0;
uint8_t deniedAlertState = ParkingProto::GATE_IDLE;
uint8_t pcAssignedSlotIdx = 0xFFU;
uint8_t latestIdlePcAssignedIdx = 0xFFU;
char pendingPcCardUid[32] = {0};
ParkingProto::CameraSlotsPacket camSlotsState = {};

struct ToneStep {
  uint16_t freqHz;
  uint16_t durationMs;
};
constexpr size_t kMaxToneQueue = 4;
ToneStep toneQueue[kMaxToneQueue] = {};
uint8_t toneCount = 0;
uint8_t toneIndex = 0;
uint32_t toneStepEndMs = 0;
bool tonePlaying = false;

uint32_t slotsRxCount = 0;
uint32_t slotsLostCount = 0;
uint32_t lastSlotsSeq = 0;
bool relayEntryOn = false;
bool relayExitOn = false;

char pcLineBuf[128] = {0};
size_t pcLineLen = 0;
bool inBracedCmd = false;

bool isPcOnline() {
  return (lastPcSyncMs != 0UL) && ((millis() - lastPcSyncMs) <= kPcSyncTimeoutMs);
}

portMUX_TYPE slotsRxMux = portMUX_INITIALIZER_UNLOCKED;
volatile bool slotsRxPending = false;
ParkingProto::SlotsPacket rxSlotsStaging = {};

portMUX_TYPE cmdRxMux = portMUX_INITIALIZER_UNLOCKED;
volatile bool cmdRxPending = false;
ParkingProto::GateCmdPacket rxCmdStaging = {};

ParkingProto::SlotsPacket latestSlots = {};
ParkingProto::GuidanceResult latestGuidance;
bool hasSlotsPacket = false;
uint32_t lastSlotsRxMs = 0;

uint8_t countActiveCards() {
  uint8_t c = 0;
  for (size_t i = 0; i < kMaxCards; ++i) {
    if (slotCards[i].uid[0] != '\0') {
      c++;
    }
  }
  return c;
}

uint8_t computeSlotCardMask() {
  uint8_t mask = 0;
  for (size_t i = 0; i < kMaxCards; ++i) {
    if (slotCards[i].uid[0] != '\0') {
      mask |= static_cast<uint8_t>(1U << i);
    }
  }
  return mask;
}

int findSlotByCard(const char *uid) {
  if (!uid || uid[0] == '\0') {
    return -1;
  }
  for (size_t i = 0; i < kMaxCards; ++i) {
    if (strcmp(slotCards[i].uid, uid) == 0) {
      return static_cast<int>(i);
    }
  }
  return -1;
}

void freezePendingPlacements() {
  for (size_t i = 0; i < kMaxCards; ++i) {
    slotCards[i].pendingPlacement = false;
  }
}

void clearAllSlotCards() {
  for (size_t i = 0; i < kMaxCards; ++i) {
    slotCards[i].uid[0] = '\0';
    slotCards[i].pendingPlacement = false;
    slotCards[i].entryMs = 0;
  }
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = -1;
  priorityActive = false;
  lastCardUid[0] = '\0';
}

bool isSlotsFresh() {
  return hasSlotsPacket && ((millis() - lastSlotsRxMs) <= kSlotsTimeoutMs);
}

int pickEntrySlot() {
  const bool fresh = isSlotsFresh();
  if (fresh) {
    // Prefer lowest-index bay that is both card-empty and sensor-free (non-faulted)
    for (size_t i = 0; i < kMaxCards; ++i) {
      const uint8_t bit = static_cast<uint8_t>(1U << i);
      const bool occ = (latestSlots.aOccupiedMask & bit) != 0U;
      const bool fault = (latestSlots.aFaultMask & bit) != 0U;
      if (slotCards[i].uid[0] == '\0' && !occ && !fault) {
        return static_cast<int>(i);
      }
    }
    return -1; // All 4 bays occupied (RFID cards + VIP button cars combined) or faulted
  }

  // Fallback when slots_node is offline (standalone gate_node test)
  for (size_t i = 0; i < kMaxCards; ++i) {
    if (slotCards[i].uid[0] == '\0') {
      return static_cast<int>(i);
    }
  }
  return -1;
}

void setStatusLed(uint8_t r, uint8_t g, uint8_t b) {
  neopixelWrite(NEOPIXEL_PIN, r, g, b);
}

void updateIdleStatusLed() {
  const uint8_t cardCount = countActiveCards();
  if (gateState == ParkingProto::GATE_ENTRY_OPEN ||
      gateState == ParkingProto::GATE_ENTRY_CAR_PASSING) {
    setStatusLed(0, 32, 48); // Cyan/Blue = Entry gate (Servo XANH)
  } else if (gateState == ParkingProto::GATE_EXIT_OPEN ||
             gateState == ParkingProto::GATE_EXIT_CAR_PASSING) {
    setStatusLed(28, 0, 44); // Purple = Exit gate (Servo TIM)
  } else if (cardCount >= kMaxCards) {
    setStatusLed(40, 8, 0);  // Orange = 4/4 cards active
  } else if (cardCount > 0) {
    setStatusLed(32, 24, 0); // Amber = 1..3 cards mapped to bays
  } else if (rfid.isConnected()) {
    setStatusLed(0, 28, 0);  // Green = Ready
  } else {
    setStatusLed(40, 0, 0);  // Red = RFID missing
  }
}

void onEspNowRecv(const uint8_t * /*macAddr*/, const uint8_t *data, int dataLen) {
  ParkingProto::SlotsPacket sp;
  if (ParkingProto::validatePacket(data, dataLen, ParkingProto::MSG_SLOTS_STATUS, sp)) {
    portENTER_CRITICAL(&slotsRxMux);
    rxSlotsStaging = sp;
    slotsRxPending = true;
    portEXIT_CRITICAL(&slotsRxMux);
    return;
  }

  ParkingProto::GateCmdPacket cp;
  if (ParkingProto::validatePacket(data, dataLen, ParkingProto::MSG_GATE_CMD, cp)) {
    portENTER_CRITICAL(&cmdRxMux);
    rxCmdStaging = cp;
    cmdRxPending = true;
    portEXIT_CRITICAL(&cmdRxMux);
  }
}

// Forward-free slot mailbox runs after broadcastGateState; keep placeholder removed here.

uint32_t servoAngleToDuty(int angle) {
  const int clamped = constrain(angle, 0, 180);
  const float pulseUs = kServoMinPulseUs +
                        (static_cast<float>(clamped) / 180.0f) *
                            (kServoMaxPulseUs - kServoMinPulseUs);
  const uint32_t maxDuty = 1UL << kServoResBits;
  return static_cast<uint32_t>(lroundf((pulseUs / kServoPeriodUs) * maxDuty));
}

void writeServoAngle(uint8_t gateIdx, int angle) {
  const int clamped = constrain(angle, 0, 180);
  const uint8_t ch = (gateIdx == 0) ? kServoEntryLedcCh : kServoExitLedcCh;
  const int effective = (gateIdx == 1 && SERVO2_INVERTED != 0) ? (180 - clamped) : clamped;
  ledcWrite(ch, servoAngleToDuty(effective));
  servoAngles[gateIdx] = clamped;
}

void setRelayChannelSafe(uint8_t ch, bool on);

void moveServoSmooth(uint8_t gateIdx, int targetAngle) {
  const int target = constrain(targetAngle, 0, 180);
  servoTargetAngles[gateIdx] = target;
  servoPendingRelayOff[gateIdx] = false;
  int cur = servoAngles[gateIdx];
  while (cur != target) {
    if (cur < target) {
      cur = min(cur + kServoStepDeg, target);
    } else {
      cur = max(cur - kServoStepDeg, target);
    }
    writeServoAngle(gateIdx, cur);
    delay(kServoStepDelayMs);
  }
}

void startServoMove(uint8_t gateIdx, int targetAngle, uint32_t initialDelayMs = 0, bool relayOffWhenDone = false) {
  const int target = constrain(targetAngle, 0, 180);
  servoTargetAngles[gateIdx] = target;
  servoNextStepMs[gateIdx] = millis() + initialDelayMs;
  servoPendingRelayOff[gateIdx] = relayOffWhenDone;
  if (servoAngles[gateIdx] == target && relayOffWhenDone) {
    servoRelayOffAtMs[gateIdx] = millis() + 25UL;
  } else {
    servoRelayOffAtMs[gateIdx] = 0;
  }
}

void tickServos() {
  const uint32_t now = millis();
  for (uint8_t i = 0; i < 2; ++i) {
    if (servoAngles[i] != servoTargetAngles[i]) {
      if (static_cast<long>(now - servoNextStepMs[i]) >= 0) {
        int cur = servoAngles[i];
        if (cur < servoTargetAngles[i]) {
          cur = min(cur + kServoStepDeg, servoTargetAngles[i]);
        } else {
          cur = max(cur - kServoStepDeg, servoTargetAngles[i]);
        }
        writeServoAngle(i, cur);
        servoNextStepMs[i] = now + kServoStepDelayMs;
        if (cur == servoTargetAngles[i] && servoPendingRelayOff[i]) {
          servoRelayOffAtMs[i] = now + 25UL;
        }
      }
    } else if (servoPendingRelayOff[i] && static_cast<long>(now - servoRelayOffAtMs[i]) >= 0) {
      servoPendingRelayOff[i] = false;
      setRelayChannelSafe((i == 0) ? kRelayChEntry : kRelayChExit, false);
    }
  }
}

void setupServos() {
  ledcSetup(kServoEntryLedcCh, kServoPwmHz, kServoResBits);
  ledcSetup(kServoExitLedcCh, kServoPwmHz, kServoResBits);
  ledcAttachPin(SERVO1_PIN, kServoEntryLedcCh);
  ledcAttachPin(SERVO2_PIN, kServoExitLedcCh);
  writeServoAngle(0, GATE_CLOSE_ANGLE);
  writeServoAngle(1, GATE_CLOSE_ANGLE);
}

void buzzerSilenceIdle() {
  ledcDetachPin(BUZZER_PIN);
  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(BUZZER_PIN, BUZZER_ACTIVE_LOW ? HIGH : LOW);
}

void startBuzzerTone(uint16_t freqHz) {
  const int vol = constrain(BUZZER_VOLUME, 0, 100);
  if (vol == 0 || freqHz == 0) {
    buzzerSilenceIdle();
    return;
  }
  const uint32_t maxDuty = (1UL << kBuzzerResBits) - 1UL;
  const uint32_t halfDuty = 1UL << (kBuzzerResBits - 1U);
  const uint32_t duty = BUZZER_ACTIVE_LOW
                            ? (maxDuty - ((maxDuty - halfDuty) * static_cast<uint32_t>(vol)) / 100U)
                            : ((halfDuty * static_cast<uint32_t>(vol)) / 100U);

  ledcSetup(kBuzzerLedcCh, freqHz, kBuzzerResBits);
  ledcWrite(kBuzzerLedcCh, duty);
  ledcAttachPin(BUZZER_PIN, kBuzzerLedcCh);
}

void startToneQueue(const ToneStep *steps, uint8_t count) {
  if (!steps || count == 0) {
    tonePlaying = false;
    toneCount = 0;
    buzzerSilenceIdle();
    return;
  }
  toneCount = (count <= kMaxToneQueue) ? count : static_cast<uint8_t>(kMaxToneQueue);
  for (uint8_t i = 0; i < toneCount; ++i) {
    toneQueue[i] = steps[i];
  }
  toneIndex = 0;
  tonePlaying = true;
  startBuzzerTone(toneQueue[0].freqHz);
  toneStepEndMs = millis() + toneQueue[0].durationMs;
}

void tickBuzzer() {
  if (!tonePlaying) {
    return;
  }
  const uint32_t now = millis();
  if (static_cast<long>(now - toneStepEndMs) < 0) {
    return;
  }
  toneIndex++;
  if (toneIndex >= toneCount) {
    tonePlaying = false;
    toneCount = 0;
    buzzerSilenceIdle();
    return;
  }
  startBuzzerTone(toneQueue[toneIndex].freqHz);
  toneStepEndMs = now + toneQueue[toneIndex].durationMs;
}

void playOkBeep() {
  static constexpr ToneStep kOkSteps[] = {{2400, 110}};
  startToneQueue(kOkSteps, 1);
}

void playErrorBeep() {
  static constexpr ToneStep kErrSteps[] = {{750, 95}, {0, 45}, {520, 150}};
  startToneQueue(kErrSteps, 3);
}

void setRelayChannelSafe(uint8_t ch, bool on) {
  bool ok = false;
  if (relay.isConnected()) {
    ok = relay.setChannel(ch, on);
  } else if (relay.begin(Wire, RELAY_I2C_ADDR)) {
    ok = relay.setChannel(ch, on);
  }
  const bool effectiveOn = ok && on;
  if (ch == kRelayChEntry) {
    relayEntryOn = effectiveOn;
  } else if (ch == kRelayChExit) {
    relayExitOn = effectiveOn;
  }
}

void emitPcTelemetry(bool force);

void broadcastCameraSlots(const char *reason) {
  if (!espNowReady) {
    return;
  }
  ParkingProto::CameraSlotsPacket pkt = camSlotsState;
  pkt.pcOnline = isPcOnline() ? 1U : 0U;
  ParkingProto::finalizePacket(pkt, ParkingProto::MSG_CAMERA_SLOTS, ++camTxSeq);
  ParkingProto::sendBroadcast(pkt);
  lastCamTxMs = millis();
  (void)reason;
}

uint8_t getEffectiveGateState() {
  const bool alertActive = (static_cast<long>(deniedUntilMs - millis()) > 0) &&
                           (gateState == ParkingProto::GATE_IDLE);
  if (!alertActive) {
    return static_cast<uint8_t>(gateState);
  }
  if (deniedAlertState != ParkingProto::GATE_IDLE) {
    return deniedAlertState;
  }
  return (deniedCardUid[0] != '\0') ? ParkingProto::GATE_DENIED_BAD_CARD
                                    : ParkingProto::GATE_DENIED_FULL;
}

void broadcastGateState(const char *reason, bool logTx) {
  if (!espNowReady) {
    return;
  }
  ParkingProto::GatePacket pkt = {};
  const uint8_t effectiveState = getEffectiveGateState();
  pkt.gateState = effectiveState;
  pkt.activeCardCount = isPcOnline() ? camSlotsState.activeSessions : countActiveCards();
  pkt.maxCards = (isPcOnline() && camSlotsState.totalCapacity > 0U)
                     ? camSlotsState.totalCapacity
                     : kMaxCards;
  pkt.slotCardMask = computeSlotCardMask();
  if (isPcOnline() && pcAssignedSlotIdx < 8U) {
    pkt.assignedSlotIdx = pcAssignedSlotIdx;
  } else if (pendingEntrySlotIdx >= 0) {
    pkt.assignedSlotIdx = static_cast<uint8_t>(pendingEntrySlotIdx);
  } else if (pendingExitSlotIdx >= 0) {
    pkt.assignedSlotIdx = static_cast<uint8_t>(pendingExitSlotIdx);
  } else {
    pkt.assignedSlotIdx = 0xFFU;
  }
  pkt.priorityActive = priorityActive ? 1U : 0U;
  pkt.entrySensor = gateSensors[0].occupied ? 1 : 0;
  pkt.exitSensor = gateSensors[1].occupied ? 1 : 0;
  pkt.entryDistMm = UltrasonicBus::encodeDistMm(gateSensors[0]);
  pkt.exitDistMm = UltrasonicBus::encodeDistMm(gateSensors[1]);

  const char *uidToSend = lastCardUid;
  if (pkt.gateState == ParkingProto::GATE_DENIED_BAD_CARD ||
      pkt.gateState == ParkingProto::GATE_DENIED_SOC ||
      pkt.gateState == ParkingProto::GATE_DENIED_ENTRY_SOC) {
    uidToSend = deniedCardUid;
  } else if (pendingExitSlotIdx >= 0 && pendingExitSlotIdx < static_cast<int8_t>(kMaxCards)) {
    uidToSend = slotCards[pendingExitSlotIdx].uid;
  } else if (pendingEntrySlotIdx >= 0 && pendingEntrySlotIdx < static_cast<int8_t>(kMaxCards)) {
    uidToSend = slotCards[pendingEntrySlotIdx].uid;
  } else if (priorityActive) {
    uidToSend = "";
  }
  strncpy(pkt.cardUid, uidToSend, sizeof(pkt.cardUid) - 1);
  pkt.cardUid[sizeof(pkt.cardUid) - 1] = '\0';

  ParkingProto::finalizePacket(pkt, ParkingProto::MSG_GATE_EVENT, ++gateTxSeq);
  const bool ok = ParkingProto::sendBroadcast(pkt);
  lastGateTxMs = millis();

  if (logTx) {
    Serial.printf("[ESPNOW TX:%s] seq=%lu ok=%d | state=%s | vip=%u | cards=%u/%u\r\n",
                  reason,
                  static_cast<unsigned long>(pkt.seq),
                  ok ? 1 : 0,
                  ParkingProto::gateStateName(pkt.gateState),
                  pkt.priorityActive,
                  pkt.activeCardCount,
                  pkt.maxCards);
  }
}

void emitPcTelemetry(bool force) {
  const uint32_t now = millis();
  if (!force && (now - lastPcTelemetryMs) < kPcTelemetryIntervalMs) {
    return;
  }
  lastPcTelemetryMs = now;
  const uint8_t relayMask = (relayEntryOn ? 0x01U : 0x00U) | (relayExitOn ? 0x02U : 0x00U);
  const bool sFresh = isSlotsFresh();
  const uint8_t aOcc = sFresh ? (latestSlots.aOccupiedMask & 0x0FU) : 0U;
  const uint8_t aFault = sFresh ? (latestSlots.aFaultMask & 0x0FU) : 0x0FU;
  const uint16_t d0 = sFresh ? latestSlots.aDistMm[0] : 0xFFFFU;
  const uint16_t d1 = sFresh ? latestSlots.aDistMm[1] : 0xFFFFU;
  const uint16_t d2 = sFresh ? latestSlots.aDistMm[2] : 0xFFFFU;
  const uint16_t d3 = sFresh ? latestSlots.aDistMm[3] : 0xFFFFU;
  Serial.printf(
      "{hw_state:gate=%s,entry_us=%u,exit_us=%u,entry_mm=%u,exit_mm=%u,"
      "a_occ=%u,a_fault=%u,d0=%u,d1=%u,d2=%u,d3=%u,esp_rx=%lu,esp_lost=%lu,relay=%u}\r\n",
      ParkingProto::gateStateName(getEffectiveGateState()),
      gateSensors[0].occupied ? 1U : 0U,
      gateSensors[1].occupied ? 1U : 0U,
      static_cast<unsigned>(UltrasonicBus::encodeDistMm(gateSensors[0])),
      static_cast<unsigned>(UltrasonicBus::encodeDistMm(gateSensors[1])),
      static_cast<unsigned>(aOcc),
      static_cast<unsigned>(aFault),
      static_cast<unsigned>(d0),
      static_cast<unsigned>(d1),
      static_cast<unsigned>(d2),
      static_cast<unsigned>(d3),
      static_cast<unsigned long>(slotsRxCount),
      static_cast<unsigned long>(slotsLostCount),
      static_cast<unsigned>(relayMask));
}

void expirePendingPlacements() {
  const uint32_t now = millis();
  for (size_t i = 0; i < kMaxCards; ++i) {
    if (slotCards[i].uid[0] != '\0' && slotCards[i].pendingPlacement &&
        (now - slotCards[i].entryMs) >= kPlacementWindowMs) {
      slotCards[i].pendingPlacement = false;
    }
  }
}

void consumeSlotsMailbox() {
  expirePendingPlacements();
  if (!slotsRxPending) {
    return;
  }
  ParkingProto::SlotsPacket pkt;
  portENTER_CRITICAL(&slotsRxMux);
  pkt = rxSlotsStaging;
  slotsRxPending = false;
  portEXIT_CRITICAL(&slotsRxMux);

  const uint8_t prevOcc = latestSlots.aOccupiedMask;
  const uint8_t prevFault = latestSlots.aFaultMask;
  if (lastSlotsSeq > 0UL && pkt.seq > (lastSlotsSeq + 1UL)) {
    slotsLostCount += (pkt.seq - lastSlotsSeq - 1UL);
  }
  lastSlotsSeq = pkt.seq;
  slotsRxCount++;

  latestSlots = pkt;
  latestGuidance = ParkingProto::computeGuidance(
      latestSlots, isPcOnline() ? &camSlotsState : nullptr);
  const bool firstRx = !hasSlotsPacket;
  hasSlotsPacket = true;
  lastSlotsRxMs = millis();

  const uint8_t validCurOcc = pkt.aOccupiedMask & (~pkt.aFaultMask) & 0x0FU;
  bool bayCardMoved = false;

  if (!slotsBaselineInitialized) {
    prevSlotsOccupiedMask = validCurOcc;
    slotsBaselineInitialized = true;
  } else if (!isPcOnline()) {
    const uint8_t newlyOcc = validCurOcc & (~prevSlotsOccupiedMask);
    prevSlotsOccupiedMask = validCurOcc;

    if (newlyOcc != 0U) {
      // First pass: confirm any pendingPlacement card whose own assigned bay just occupied
      for (size_t bit = 0; bit < kMaxCards; ++bit) {
        if (((newlyOcc >> bit) & 1U) != 0U &&
            slotCards[bit].uid[0] != '\0' &&
            slotCards[bit].pendingPlacement) {
          slotCards[bit].pendingPlacement = false;
          Serial.printf("[BAY SYNC] Confirmed card %s parked in A%u\r\n",
                        slotCards[bit].uid,
                        static_cast<unsigned>(bit + 1U));
        }
      }

      // Second pass: if car parked in a different empty bay, relocate pending RFID card there
      for (size_t bit = 0; bit < kMaxCards; ++bit) {
        if (((newlyOcc >> bit) & 1U) == 0U || slotCards[bit].uid[0] != '\0') {
          continue;
        }
        int origIdx = -1;
        for (size_t j = 0; j < kMaxCards; ++j) {
          const bool origPhysicallyEmpty = ((validCurOcc & (1U << j)) == 0U);
          if (slotCards[j].uid[0] != '\0' && slotCards[j].pendingPlacement && origPhysicallyEmpty) {
            if (origIdx < 0 || slotCards[j].entryMs < slotCards[origIdx].entryMs) {
              origIdx = static_cast<int>(j);
            }
          }
        }
        if (origIdx >= 0) {
          slotCards[bit] = slotCards[origIdx];
          slotCards[bit].pendingPlacement = false;
          slotCards[origIdx].uid[0] = '\0';
          slotCards[origIdx].pendingPlacement = false;
          slotCards[origIdx].entryMs = 0;
          if (pendingEntrySlotIdx == origIdx) {
            pendingEntrySlotIdx = static_cast<int8_t>(bit);
          }
          bayCardMoved = true;
          Serial.printf("[BAY SYNC] Card %s auto-moved A%d -> A%u\r\n",
                        slotCards[bit].uid,
                        origIdx + 1,
                        static_cast<unsigned>(bit + 1U));
        }
      }
    }
  }

  if (firstRx || pkt.aOccupiedMask != prevOcc || pkt.aFaultMask != prevFault) {
    Serial.printf("[ESPNOW RX] A-Slots Free=%u/%u | occMask=0x%02X | Guide=%s\r\n",
                  latestGuidance.freeCount,
                  latestGuidance.totalCount,
                  latestSlots.aOccupiedMask,
                  latestGuidance.recommendedLabel);
    emitPcTelemetry(true);
  }
  if (bayCardMoved) {
    updateIdleStatusLed();
    broadcastGateState("BAY_SYNC", true);
  }
}

void triggerDeniedAlert(ParkingProto::GateState alertState, const char *uid) {
  playErrorBeep();
  deniedAlertState = alertState;
  if (uid != nullptr && uid[0] != '\0') {
    strncpy(deniedCardUid, uid, sizeof(deniedCardUid) - 1);
    deniedCardUid[sizeof(deniedCardUid) - 1] = '\0';
  } else {
    deniedCardUid[0] = '\0';
  }
  deniedUntilMs = millis() + kAlertHoldMs;
  setStatusLed(44, 0, 0);
  broadcastGateState(ParkingProto::gateStateName(alertState), true);
  emitPcTelemetry(true);
}

void openPcEntryGate(const char *uid, uint8_t assignedSlot) {
  priorityActive = false;
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = -1;
  pcAssignedSlotIdx = assignedSlot;
  deniedAlertState = ParkingProto::GATE_IDLE;
  deniedUntilMs = 0;

  if (uid != nullptr && uid[0] != '\0') {
    strncpy(lastCardUid, uid, sizeof(lastCardUid) - 1);
    lastCardUid[sizeof(lastCardUid) - 1] = '\0';
  } else {
    lastCardUid[0] = '\0';
  }

  playOkBeep();
  setRelayChannelSafe(kRelayChEntry, true);
  startServoMove(0, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_ENTRY_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(0);
  updateIdleStatusLed();

  Serial.printf("[GATE PC] ENTRY OPEN -> slotIdx=%u card=%s\r\n",
                static_cast<unsigned>(assignedSlot),
                lastCardUid);
  broadcastGateState("PC_ENTRY_OPEN", true);
  emitPcTelemetry(true);
}

void openPcExitGate(const char *uid) {
  priorityActive = false;
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = -1;
  pcAssignedSlotIdx = 0xFFU;
  deniedAlertState = ParkingProto::GATE_IDLE;
  deniedUntilMs = 0;

  if (uid != nullptr && uid[0] != '\0') {
    strncpy(lastCardUid, uid, sizeof(lastCardUid) - 1);
    lastCardUid[sizeof(lastCardUid) - 1] = '\0';
  } else {
    lastCardUid[0] = '\0';
  }

  playOkBeep();
  setRelayChannelSafe(kRelayChExit, true);
  startServoMove(1, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_EXIT_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(1);
  updateIdleStatusLed();

  Serial.printf("[GATE PC] EXIT OPEN -> card=%s\r\n", lastCardUid);
  broadcastGateState("PC_EXIT_OPEN", true);
  emitPcTelemetry(true);
}

void openEntryGate(const char *uid, int slotIdx) {
  freezePendingPlacements();
  priorityActive = false;
  pendingExitSlotIdx = -1;
  pendingEntrySlotIdx = static_cast<int8_t>(slotIdx);

  strncpy(slotCards[slotIdx].uid, uid, sizeof(slotCards[slotIdx].uid) - 1);
  slotCards[slotIdx].uid[sizeof(slotCards[slotIdx].uid) - 1] = '\0';
  slotCards[slotIdx].pendingPlacement = true;
  slotCards[slotIdx].entryMs = millis();

  strncpy(lastCardUid, uid, sizeof(lastCardUid) - 1);
  lastCardUid[sizeof(lastCardUid) - 1] = '\0';
  deniedUntilMs = 0;
  deniedAlertState = ParkingProto::GATE_IDLE;

  setRelayChannelSafe(kRelayChEntry, true);
  startServoMove(0, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_ENTRY_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(0); // Focus OhStem D4-D3 for fast car detection
  updateIdleStatusLed();

  Serial.printf("[GATE] ENTRY OPEN -> Servo XANH(D13)=%d->%d deg | Card %s -> bay A%d (%u/%u)\r\n",
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE,
                uid,
                slotIdx + 1,
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
  broadcastGateState("ENTRY_OPEN", true);
}

void openPriorityEntryGate(const char *sourceTag) {
  freezePendingPlacements();
  priorityActive = true;
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = -1;
  deniedUntilMs = 0;
  deniedAlertState = ParkingProto::GATE_IDLE;
  lastCardUid[0] = '\0';

  playOkBeep();
  setRelayChannelSafe(kRelayChEntry, true);
  startServoMove(0, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_ENTRY_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(0);
  updateIdleStatusLed();

  Serial.printf("[GATE] VIP PRIORITY ENTRY (%s) -> Servo XANH(D13)=%d->%d deg (NO card stored)\r\n",
                sourceTag,
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE);
  if (isPcOnline()) {
    Serial.printf("{vip:in,src=%s}\r\n", sourceTag);
  }
  broadcastGateState("VIP_ENTRY", true);
  emitPcTelemetry(true);
}

void openExitGate(int slotIdx) {
  priorityActive = false;
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = static_cast<int8_t>(slotIdx);
  strncpy(lastCardUid, slotCards[slotIdx].uid, sizeof(lastCardUid) - 1);
  lastCardUid[sizeof(lastCardUid) - 1] = '\0';
  deniedUntilMs = 0;
  deniedAlertState = ParkingProto::GATE_IDLE;

  setRelayChannelSafe(kRelayChExit, true);
  startServoMove(1, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_EXIT_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(1); // Focus HC-SR04 D10-D9 for fast car detection
  updateIdleStatusLed();

  Serial.printf("[GATE] EXIT OPEN -> Servo TIM(D2)=%d->%d deg | Bay A%d card=%s (%u/%u)\r\n",
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE,
                slotIdx + 1,
                slotCards[slotIdx].uid,
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
  broadcastGateState("EXIT_OPEN", true);
}

void openPriorityExitGate(const char *sourceTag) {
  priorityActive = true;
  pendingEntrySlotIdx = -1;
  pendingExitSlotIdx = -1;
  deniedUntilMs = 0;
  deniedAlertState = ParkingProto::GATE_IDLE;
  lastCardUid[0] = '\0';

  playOkBeep();
  setRelayChannelSafe(kRelayChExit, true);
  startServoMove(1, GATE_OPEN_ANGLE, 35, false);

  gateState = ParkingProto::GATE_EXIT_OPEN;
  gateOpenedMs = millis();
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(1);
  updateIdleStatusLed();

  Serial.printf("[GATE] VIP PRIORITY EXIT (%s) -> Servo TIM(D2)=%d->%d deg (NO card cleared)\r\n",
                sourceTag,
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE);
  if (isPcOnline()) {
    Serial.printf("{vip:out,src=%s}\r\n", sourceTag);
  }
  broadcastGateState("VIP_EXIT", true);
  emitPcTelemetry(true);
}

void closeEntryGate(bool keepPendingCard, const char *reason) {
  startServoMove(0, GATE_CLOSE_ANGLE, 0, true);

  if (!keepPendingCard && pendingEntrySlotIdx >= 0 &&
      pendingEntrySlotIdx < static_cast<int8_t>(kMaxCards)) {
    slotCards[pendingEntrySlotIdx].uid[0] = '\0';
    slotCards[pendingEntrySlotIdx].pendingPlacement = false;
    slotCards[pendingEntrySlotIdx].entryMs = 0;
  }
  pendingEntrySlotIdx = -1;
  pcAssignedSlotIdx = latestIdlePcAssignedIdx;
  camSlotsState.pcAssignedIdx = latestIdlePcAssignedIdx;
  priorityActive = false;
  gateState = ParkingProto::GATE_IDLE;
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(-1);
  const ParkingProto::SlotsPacket emptySlots = {};
  latestGuidance = ParkingProto::computeGuidance(
      isSlotsFresh() ? latestSlots : emptySlots, isPcOnline() ? &camSlotsState : nullptr);
  updateIdleStatusLed();

  Serial.printf("[GATE] ENTRY CLOSED (%s) -> Servo XANH(D13)=%d deg | Cards=%u/%u\r\n",
                reason,
                GATE_CLOSE_ANGLE,
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
  Serial.printf("{gate_done:in,reason=%s}\r\n", reason);
  if (isPcOnline()) {
    broadcastCameraSlots("ENTRY_CLOSE");
  }
  broadcastGateState("ENTRY_CLOSE", true);
  emitPcTelemetry(true);
}

void closeExitGate(bool removePendingCard, const char *reason) {
  startServoMove(1, GATE_CLOSE_ANGLE, 0, true);

  if (removePendingCard && pendingExitSlotIdx >= 0 &&
      pendingExitSlotIdx < static_cast<int8_t>(kMaxCards)) {
    slotCards[pendingExitSlotIdx].uid[0] = '\0';
    slotCards[pendingExitSlotIdx].pendingPlacement = false;
    slotCards[pendingExitSlotIdx].entryMs = 0;
  }
  pendingExitSlotIdx = -1;
  pcAssignedSlotIdx = latestIdlePcAssignedIdx;
  camSlotsState.pcAssignedIdx = latestIdlePcAssignedIdx;
  priorityActive = false;
  gateState = ParkingProto::GATE_IDLE;
  gatePassingStartMs = 0;
  carClearSinceMs = 0;
  gateScanner.setSingleSlotFocus(-1);
  const ParkingProto::SlotsPacket emptySlots = {};
  latestGuidance = ParkingProto::computeGuidance(
      isSlotsFresh() ? latestSlots : emptySlots, isPcOnline() ? &camSlotsState : nullptr);
  updateIdleStatusLed();

  Serial.printf("[GATE] EXIT CLOSED (%s) -> Servo TIM(D2)=%d deg | Cards=%u/%u\r\n",
                reason,
                GATE_CLOSE_ANGLE,
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
  Serial.printf("{gate_done:out,reason=%s}\r\n", reason);
  if (isPcOnline()) {
    broadcastCameraSlots("EXIT_CLOSE");
  }
  broadcastGateState("EXIT_CLOSE", true);
  emitPcTelemetry(true);
}

void consumeCmdMailbox() {
  if (!cmdRxPending) {
    return;
  }
  ParkingProto::GateCmdPacket cmd;
  portENTER_CRITICAL(&cmdRxMux);
  cmd = rxCmdStaging;
  cmdRxPending = false;
  portEXIT_CRITICAL(&cmdRxMux);

  if (cmd.cmd == ParkingProto::CMD_PRIORITY_ENTRY) {
    if (gateState == ParkingProto::GATE_IDLE) {
      openPriorityEntryGate("BOOT_SHORT");
    } else {
      Serial.printf("[ESPNOW CMD] Priority ENTRY ignored - gate busy (%s)\r\n",
                    ParkingProto::gateStateName(gateState));
    }
  } else if (cmd.cmd == ParkingProto::CMD_PRIORITY_EXIT) {
    if (gateState == ParkingProto::GATE_IDLE) {
      openPriorityExitGate("BOOT_HOLD");
    } else {
      Serial.printf("[ESPNOW CMD] Priority EXIT ignored - gate busy (%s)\r\n",
                    ParkingProto::gateStateName(gateState));
    }
  } else if (cmd.cmd == ParkingProto::CMD_CLEAR_CARDS) {
    if (gateState == ParkingProto::GATE_IDLE) {
      clearAllSlotCards();
      deniedUntilMs = 0;
      updateIdleStatusLed();
      Serial.println("[ESPNOW CMD] Cleared all 4 bay card slots (A1..A4).");
      broadcastGateState("CMD_CLEAR", true);
    }
  }
}

void updateGateStateMachine() {
  const uint32_t now = millis();

  if (gateState == ParkingProto::GATE_ENTRY_OPEN) {
    if (gateSensors[0].occupied) {
      gateState = ParkingProto::GATE_ENTRY_CAR_PASSING;
      gatePassingStartMs = now;
      carClearSinceMs = 0;
      Serial.printf("[GATE] ENTRY CAR DETECTED (%.1fcm <= %.1fcm) -> Holding open until clear...\r\n",
                    gateSensors[0].medianCm,
                    gateThresholdCm);
      broadcastGateState("ENTRY_PASSING", true);
    } else if ((now - gateOpenedMs) >= GATE_WAIT_ENTRY_TIMEOUT_MS) {
      Serial.println("[GATE] ENTRY TIMEOUT (15s without car) -> Cancel & remove pending card.");
      closeEntryGate(false, "TIMEOUT_NO_CAR");
    }
    return;
  }

  if (gateState == ParkingProto::GATE_ENTRY_CAR_PASSING) {
    if (gateSensors[0].stuckHigh && (now - gatePassingStartMs) >= 5000UL) {
      Serial.println("[GATE] ENTRY SENSOR FAULT -> Auto-closing barrier safely.");
      closeEntryGate(true, "PASS_SENSOR_FAULT");
      return;
    }
    if ((now - gatePassingStartMs) >= kGatePassingTimeoutMs) {
      Serial.println("[GATE] ENTRY PASSING TIMEOUT -> Auto-closing barrier.");
      closeEntryGate(true, "PASS_TIMEOUT");
      return;
    }
    if (!gateSensors[0].occupied) {
      if (carClearSinceMs == 0UL) {
        carClearSinceMs = now;
      } else if ((now - carClearSinceMs) >= kCarClearConfirmMs) {
        closeEntryGate(true, "CAR_PASSED");
      }
    } else {
      carClearSinceMs = 0UL;
    }
    return;
  }

  if (gateState == ParkingProto::GATE_EXIT_OPEN) {
    if (gateSensors[1].occupied) {
      gateState = ParkingProto::GATE_EXIT_CAR_PASSING;
      gatePassingStartMs = now;
      carClearSinceMs = 0;
      Serial.printf("[GATE] EXIT CAR DETECTED (%.1fcm <= %.1fcm) -> Holding open until clear...\r\n",
                    gateSensors[1].medianCm,
                    gateThresholdCm);
      broadcastGateState("EXIT_PASSING", true);
    } else if ((now - gateOpenedMs) >= GATE_WAIT_ENTRY_TIMEOUT_MS) {
      Serial.println("[GATE] EXIT TIMEOUT (15s without car) -> Closing gate, keeping card memory.");
      closeExitGate(false, "TIMEOUT_NO_CAR");
    }
    return;
  }

  if (gateState == ParkingProto::GATE_EXIT_CAR_PASSING) {
    if (gateSensors[1].stuckHigh && (now - gatePassingStartMs) >= 5000UL) {
      Serial.println("[GATE] EXIT SENSOR FAULT -> Auto-closing barrier safely.");
      closeExitGate(true, "PASS_SENSOR_FAULT");
      return;
    }
    if ((now - gatePassingStartMs) >= kGatePassingTimeoutMs) {
      Serial.println("[GATE] EXIT PASSING TIMEOUT -> Auto-closing barrier.");
      closeExitGate(true, "PASS_TIMEOUT");
      return;
    }
    if (!gateSensors[1].occupied) {
      if (carClearSinceMs == 0UL) {
        carClearSinceMs = now;
      } else if ((now - carClearSinceMs) >= kCarClearConfirmMs) {
        closeExitGate(true, "CAR_PASSED");
      }
    } else {
      carClearSinceMs = 0UL;
    }
  }
}

void pollRfid() {
  if (!rfid.isConnected()) {
    return;
  }
  const uint32_t now = millis();
  if ((now - lastRfidPollMs) < kRfidPollIntervalMs) {
    return;
  }
  lastRfidPollMs = now;

  const OhStemRfidI2c::TagInfo tag = rfid.readTagID();
  if (!tag.success) {
    if (rfidAbsentCount < 10) {
      rfidAbsentCount++;
    }
    if (rfidAbsentCount >= 2 && (now - lastRfidAcceptMs >= kRfidDebounceMs)) {
      lastRfidSeen[0] = '\0';
    }
    return;
  }

  rfidAbsentCount = 0;
  if (strcmp(lastRfidSeen, tag.uidColon) == 0) {
    return;
  }

  strncpy(lastRfidSeen, tag.uidColon, sizeof(lastRfidSeen) - 1);
  lastRfidSeen[sizeof(lastRfidSeen) - 1] = '\0';
  lastRfidAcceptMs = now;

  Serial.printf("\r\n[RFID] UID=%s | DEC=%lu | type=%s\r\n",
                tag.uidColon,
                static_cast<unsigned long>(tag.dec32),
                tag.type);

  if (gateState != ParkingProto::GATE_IDLE) {
    Serial.printf("[RFID] Ignored - gate busy (%s)\r\n", ParkingProto::gateStateName(gateState));
    return;
  }

  // PC Gateway Master mode: forward scan to PC FastAPI backend and let PC decide open/deny!
  if (isPcOnline()) {
    strncpy(pendingPcCardUid, tag.uidColon, sizeof(pendingPcCardUid) - 1);
    pendingPcCardUid[sizeof(pendingPcCardUid) - 1] = '\0';
    const unsigned exitCar = (!gateSensors[1].stuckHigh && gateSensors[1].occupied) ? 1U : 0U;
    const unsigned entryCar = (!gateSensors[0].stuckHigh && gateSensors[0].occupied) ? 1U : 0U;
    Serial.printf("{scan:%s,exit:%u,entry:%u}\r\n", tag.uidColon, exitCar, entryCar);
    emitPcTelemetry(true);
    return;
  }

  // Standalone fallback (when PC Gateway is offline)
  // Case 1: Card ALREADY mapped to a bay (A1..A4) -> EXIT flow
  const int matchedSlot = findSlotByCard(tag.uidColon);
  if (matchedSlot >= 0) {
    playOkBeep();
    openExitGate(matchedSlot);
    return;
  }

  // Case 2: Unknown card while a car is waiting at Exit sensor -> BAD_CARD alert
  const bool exitSensorHasCar = (!gateSensors[1].stuckHigh) && gateSensors[1].occupied;
  if (exitSensorHasCar) {
    triggerDeniedAlert(ParkingProto::GATE_DENIED_BAD_CARD, tag.uidColon);
    Serial.printf("[RFID] EXIT DENIED (BAD CARD) -> %s not bound to any bay (A1..A4)\r\n",
                  tag.uidColon);
    return;
  }

  // Case 3: New ENTRY -> pick free bay (not held by card AND not occupied by VIP/car)
  const int targetSlot = pickEntrySlot();
  if (targetSlot < 0) {
    triggerDeniedAlert(ParkingProto::GATE_DENIED_FULL, "");
    Serial.printf("[RFID] ENTRY DENIED -> NO FREE BAY (cards=%u/%u | slots_free=%u)\r\n",
                  countActiveCards(),
                  static_cast<unsigned>(kMaxCards),
                  isSlotsFresh() ? latestGuidance.freeCount : 0U);
    return;
  }

  playOkBeep();
  openEntryGate(tag.uidColon, targetSlot);
}

void printGateSensorCell(const UltrasonicBus::Slot &s) {
  Serial.printf("%s(%s,%s): ", s.name, s.portLabel, UltrasonicBus::modeName(s));
  if (s.stuckHigh) {
    Serial.print("STUCK_HIGH      [ERR ]");
  } else if (!s.hasLatest) {
    Serial.print("NO_ECHO         [FREE]");
  } else {
    Serial.printf("%5.1fcm(%4luus) [%s]",
                  s.medianCm,
                  static_cast<unsigned long>(s.medianUs),
                  s.occupied ? "CAR " : "FREE");
  }
}

void printLiveUsLine(bool forcePrint) {
  const uint32_t now = millis();
  if (!forcePrint && (!streamUltrasonic || (now - lastUsPrintMs) < kUsPrintIntervalMs)) {
    return;
  }
  lastUsPrintMs = now;

  Serial.print("[GATE US] ");
  printGateSensorCell(gateSensors[0]);
  Serial.print(" | ");
  printGateSensorCell(gateSensors[1]);
  Serial.printf(" | state=%s | vip=%u | cards=%u/%u\r\n",
                ParkingProto::gateStateName(gateState),
                priorityActive ? 1U : 0U,
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
}

void runProbeAll() {
  Serial.println("\r\n[DIAG] Probing ENTRY (D4-D3 OhStem) & EXIT (D10-D9 HC-SR04)...");
  gateScanner.probeAll();
  Serial.println("[DIAG] Done.\r\n");
}

void testSingleServo(uint8_t gateIdx) {
  const char *label = (gateIdx == 0) ? "Servo1 XANH (D13/ENTRY)" : "Servo2 TIM (D2/EXIT)";
  Serial.printf("[TEST] Moving %s: %d -> %d -> %d deg...\r\n",
                label,
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE,
                GATE_CLOSE_ANGLE);
  moveServoSmooth(gateIdx, GATE_OPEN_ANGLE);
  delay(800);
  moveServoSmooth(gateIdx, GATE_CLOSE_ANGLE);
  Serial.printf("[TEST] %s done.\r\n", label);
}

void printStatusSnapshot() {
  const bool slotsFresh = isSlotsFresh();
  Serial.println("\r\n================ GATE_NODE STATUS ================");
  Serial.printf("  Gate FSM : %s | VIP=%u\r\n",
                ParkingProto::gateStateName(gateState),
                priorityActive ? 1U : 0U);
  Serial.printf("  Cards-by-Bay (%u/%u):\r\n",
                countActiveCards(),
                static_cast<unsigned>(kMaxCards));
  for (size_t i = 0; i < kMaxCards; ++i) {
    const uint8_t bit = static_cast<uint8_t>(1U << i);
    const char *bayState = !slotsFresh
                               ? "OFFLINE"
                               : ((latestSlots.aFaultMask & bit)
                                      ? "ERR"
                                      : ((latestSlots.aOccupiedMask & bit) ? "CAR" : "FREE"));
    Serial.printf("    A%u: %-14s [%s]%s\r\n",
                  static_cast<unsigned>(i + 1U),
                  (slotCards[i].uid[0] != '\0') ? slotCards[i].uid : "(empty)",
                  bayState,
                  slotCards[i].pendingPlacement ? " (cho do)" : "");
  }
  Serial.printf("  Servos   : Close=%d deg | Open=%d deg (lift %d deg)\r\n",
                GATE_CLOSE_ANGLE,
                GATE_OPEN_ANGLE,
                GATE_OPEN_DELTA_DEG);
  Serial.printf("  US Thr   : <= %.1f cm (clear > %.1f cm)\r\n",
                gateThresholdCm,
                gateThresholdCm + GATE_CAR_HYSTERESIS_CM);
  if (slotsFresh) {
    Serial.printf("  ESP-NOW A1..A4: Free %u/%u | occMask=0x%02X | Guide=%s\r\n",
                  latestGuidance.freeCount,
                  latestGuidance.totalCount,
                  latestSlots.aOccupiedMask,
                  latestGuidance.recommendedLabel);
  } else {
    Serial.println("  ESP-NOW A1..A4: OFFLINE (no packet in last 5s)");
  }
  Serial.println("==================================================");
}

void printHelp() {
  Serial.println("\r\n--- GATE_NODE (COM8) Commands ---");
  Serial.println("  1 : Test ONLY Entry Servo XANH (D13 / 70 deg)");
  Serial.println("  2 : Test ONLY Exit  Servo TIM  (D2  / 70 deg)");
  Serial.println("  v : VIP Priority ENTRY (open entry gate without card)");
  Serial.println("  o : VIP Priority EXIT  (open exit gate without clearing card)");
  Serial.println("  x : Clear all 4 bay card slots & force IDLE/close");
  Serial.println("  s : Print full status snapshot (A1..A4 cards + sensors + ESP-NOW)");
  Serial.println("  d : Re-probe ENTRY (D4-D3) & EXIT (D10-D9) ultrasonics");
  Serial.println("  r : Toggle live ultrasonic stream print (ON/OFF)");
  Serial.println("  b : Play buzzer test beep");
  Serial.println("  h : Show this help");
  Serial.println("---------------------------------");
}

void executePcLine(const char *cmd) {
  if (!cmd || cmd[0] == '\0') {
    return;
  }
  const uint32_t now = millis();

  if (strcmp(cmd, "pc_hb") == 0) {
    const bool wasOnline = isPcOnline();
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    if (!wasOnline) {
      broadcastCameraSlots("PC_ONLINE");
      broadcastGateState("PC_ONLINE", true);
    }
    return;
  }

  unsigned bCount = 0;
  unsigned bMask = 0;
  unsigned actSess = 0;
  unsigned maxCap = 8;
  unsigned assigned = 255;
  unsigned motoOcc = camSlotsState.motoOccupied;
  unsigned motoCap = camSlotsState.motoCapacity;
  const int syncFields = sscanf(cmd, "pc_sync:%u,%u,%u,%u,%u,%u,%u",
                                &bCount, &bMask, &actSess, &maxCap, &assigned, &motoOcc, &motoCap);
  if (syncFields >= 4) {
    const bool wasOnline = isPcOnline();
    lastPcSyncMs = now;
    const uint8_t nextBCount = static_cast<uint8_t>(bCount <= 4U ? bCount : 4U);
    const uint8_t nextBMask = static_cast<uint8_t>(bMask & 0x0FU);
    const uint8_t nextAct = static_cast<uint8_t>(actSess <= 255U ? actSess : 255U);
    const uint8_t nextCap = static_cast<uint8_t>(maxCap <= 255U ? maxCap : 8U);
    const uint8_t nextAssigned = static_cast<uint8_t>(assigned < 8U ? assigned : 0xFFU);
    const uint8_t nextMotoOcc = (syncFields >= 7)
                                    ? static_cast<uint8_t>(motoOcc <= 255U ? motoOcc : 255U)
                                    : camSlotsState.motoOccupied;
    const uint8_t nextMotoCap = (syncFields >= 7)
                                    ? static_cast<uint8_t>(motoCap <= 255U ? motoCap : 255U)
                                    : camSlotsState.motoCapacity;

    latestIdlePcAssignedIdx = nextAssigned;
    const uint8_t effectiveAssigned =
        (gateState == ParkingProto::GATE_IDLE) ? nextAssigned : camSlotsState.pcAssignedIdx;

    const bool changed = (!wasOnline) ||
                         (camSlotsState.bCount != nextBCount) ||
                         (camSlotsState.bOccupiedMask != nextBMask) ||
                         (camSlotsState.activeSessions != nextAct) ||
                         (camSlotsState.totalCapacity != nextCap) ||
                         (camSlotsState.pcAssignedIdx != effectiveAssigned) ||
                         (camSlotsState.motoOccupied != nextMotoOcc) ||
                         (camSlotsState.motoCapacity != nextMotoCap);
    camSlotsState.pcOnline = 1U;
    camSlotsState.bCount = nextBCount;
    camSlotsState.bOccupiedMask = nextBMask;
    camSlotsState.activeSessions = nextAct;
    camSlotsState.totalCapacity = nextCap;
    camSlotsState.pcAssignedIdx = effectiveAssigned;
    camSlotsState.motoOccupied = nextMotoOcc;
    camSlotsState.motoCapacity = nextMotoCap;
    if (gateState == ParkingProto::GATE_IDLE) {
      pcAssignedSlotIdx = nextAssigned;
    }
    const ParkingProto::SlotsPacket emptySlots = {};
    latestGuidance = ParkingProto::computeGuidance(
        isSlotsFresh() ? latestSlots : emptySlots, &camSlotsState);
    if (changed) {
      broadcastCameraSlots("PC_SYNC");
      broadcastGateState("PC_SYNC", false);
    }
    return;
  }

  unsigned mOcc = 0;
  unsigned mCap = 0;
  if (sscanf(cmd, "moto:%u,%u", &mOcc, &mCap) == 2) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    camSlotsState.motoOccupied = static_cast<uint8_t>(mOcc <= 255U ? mOcc : 255U);
    camSlotsState.motoCapacity = static_cast<uint8_t>(mCap <= 255U ? mCap : 255U);
    broadcastCameraSlots("PC_MOTO");
    return;
  }

  unsigned fullFlag = 0;
  if (sscanf(cmd, "set_full_alert:%u", &fullFlag) == 1) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    camSlotsState.pcFullAlert = (fullFlag != 0U) ? 1U : 0U;
    const ParkingProto::SlotsPacket emptySlots = {};
    latestGuidance = ParkingProto::computeGuidance(
        isSlotsFresh() ? latestSlots : emptySlots, &camSlotsState);
    broadcastCameraSlots("PC_FULL_ALERT");
    return;
  }

  unsigned slotIdx = 255;
  if (strcmp(cmd, "open:in") == 0 || sscanf(cmd, "open:in:%u", &slotIdx) == 1) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    const uint8_t resolvedSlot = static_cast<uint8_t>(slotIdx < 8U ? slotIdx : 0xFFU);
    if (gateState == ParkingProto::GATE_IDLE) {
      if (resolvedSlot < 8U) {
        camSlotsState.pcAssignedIdx = resolvedSlot;
        broadcastCameraSlots("OPEN_IN_SLOT");
      }
      openPcEntryGate(pendingPcCardUid, resolvedSlot);
    } else {
      Serial.printf("[PC CMD] open:in ignored - gate busy (%s)\r\n", ParkingProto::gateStateName(gateState));
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (strcmp(cmd, "open:out") == 0) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    if (gateState == ParkingProto::GATE_IDLE) {
      openPcExitGate(pendingPcCardUid);
    } else {
      Serial.printf("[PC CMD] open:out ignored - gate busy (%s)\r\n", ParkingProto::gateStateName(gateState));
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (strcmp(cmd, "deny:full") == 0) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    if (gateState == ParkingProto::GATE_IDLE) {
      triggerDeniedAlert(ParkingProto::GATE_DENIED_FULL, "");
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (strcmp(cmd, "deny:bad_card") == 0) {
    lastPcSyncMs = now;
    camSlotsState.pcOnline = 1U;
    if (gateState == ParkingProto::GATE_IDLE) {
      triggerDeniedAlert(ParkingProto::GATE_DENIED_BAD_CARD, pendingPcCardUid);
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (strcmp(cmd, "hold:in") == 0) {
    lastPcSyncMs = now;
    if (gateState == ParkingProto::GATE_IDLE) {
      triggerDeniedAlert(ParkingProto::GATE_DENIED_ENTRY_SOC, pendingPcCardUid);
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (strcmp(cmd, "deny:soc") == 0 || strcmp(cmd, "hold:out") == 0) {
    lastPcSyncMs = now;
    if (gateState == ParkingProto::GATE_IDLE) {
      triggerDeniedAlert(ParkingProto::GATE_DENIED_SOC, pendingPcCardUid);
    }
    pendingPcCardUid[0] = '\0';
    return;
  }

  if (sscanf(cmd, "guide:%u", &slotIdx) == 1) {
    lastPcSyncMs = now;
    const uint8_t resolvedGuide = static_cast<uint8_t>(slotIdx < 8U ? slotIdx : 0xFFU);
    latestIdlePcAssignedIdx = resolvedGuide;
    if (gateState == ParkingProto::GATE_IDLE) {
      camSlotsState.pcAssignedIdx = resolvedGuide;
      pcAssignedSlotIdx = resolvedGuide;
      broadcastCameraSlots("PC_GUIDE");
    }
    return;
  }
}

void handleSerialCommands() {
  while (Serial.available() > 0) {
    const int ch = Serial.read();
    if (ch == '{') {
      inBracedCmd = true;
      pcLineLen = 0;
      continue;
    }
    if (inBracedCmd) {
      if (ch == '}') {
        pcLineBuf[pcLineLen] = '\0';
        inBracedCmd = false;
        executePcLine(pcLineBuf);
        pcLineLen = 0;
      } else if (ch == '\n' || ch == '\r') {
        inBracedCmd = false;
        pcLineLen = 0;
      } else if (pcLineLen + 1 < sizeof(pcLineBuf)) {
        pcLineBuf[pcLineLen++] = static_cast<char>(ch);
      }
      continue;
    }
    switch (ch) {
      case '1':
        testSingleServo(0);
        break;
      case '2':
        testSingleServo(1);
        break;
      case 'v':
      case 'V':
        if (gateState == ParkingProto::GATE_IDLE) {
          openPriorityEntryGate("SERIAL_VIP");
        } else {
          Serial.printf("[VIP] Gate busy (%s)\r\n", ParkingProto::gateStateName(gateState));
        }
        break;
      case 'o':
      case 'O':
        if (gateState == ParkingProto::GATE_IDLE) {
          openPriorityExitGate("SERIAL_VIP");
        } else {
          Serial.printf("[VIP] Gate busy (%s)\r\n", ParkingProto::gateStateName(gateState));
        }
        break;
      case 'x':
      case 'X':
        clearAllSlotCards();
        deniedUntilMs = 0;
        deniedAlertState = ParkingProto::GATE_IDLE;
        camSlotsState.pcFullAlert = 0U;
        pcAssignedSlotIdx = latestIdlePcAssignedIdx;
        camSlotsState.pcAssignedIdx = latestIdlePcAssignedIdx;
        tonePlaying = false;
        toneCount = 0;
        buzzerSilenceIdle();
        if (servoAngles[0] != GATE_CLOSE_ANGLE) {
          startServoMove(0, GATE_CLOSE_ANGLE, 0, true);
        } else {
          setRelayChannelSafe(kRelayChEntry, false);
        }
        if (servoAngles[1] != GATE_CLOSE_ANGLE) {
          startServoMove(1, GATE_CLOSE_ANGLE, 0, true);
        } else {
          setRelayChannelSafe(kRelayChExit, false);
        }
        gateState = ParkingProto::GATE_IDLE;
        gatePassingStartMs = 0;
        carClearSinceMs = 0;
        gateScanner.setSingleSlotFocus(-1);
        updateIdleStatusLed();
        Serial.println("[GATE] Manual reset -> cleared A1..A4 cards & closed gates.");
        broadcastGateState("MANUAL_RESET", true);
        emitPcTelemetry(true);
        break;
      case 's':
      case 'S':
        printStatusSnapshot();
        break;
      case 'd':
      case 'D':
        runProbeAll();
        break;
      case 'r':
      case 'R':
        streamUltrasonic = !streamUltrasonic;
        Serial.printf("[UI] Live US stream %s\r\n", streamUltrasonic ? "ON" : "OFF");
        break;
      case 'b':
      case 'B':
        playOkBeep();
        Serial.println("[BUZZER] OK beep played (2400Hz).");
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

void scanI2CBus() {
  Serial.printf("[I2C] Scanning SDA=GPIO%d, SCL=GPIO%d...\r\n", I2C_SDA_PIN, I2C_SCL_PIN);
  for (uint8_t addr = 1; addr < 127; ++addr) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.printf("  -> Found 0x%02X", addr);
      if (addr == RELAY_I2C_ADDR) {
        Serial.print(" (Relay 4CH)");
      } else if (addr >= 0x2C && addr <= 0x2F) {
        Serial.print(" (OhStem RFID I2C)");
      }
      Serial.println();
    }
  }
}

const char *resetReasonToString(esp_reset_reason_t reason) {
  switch (reason) {
    case ESP_RST_POWERON:   return "POWERON";
    case ESP_RST_EXT:       return "EXTERNAL_PIN";
    case ESP_RST_SW:        return "SOFTWARE";
    case ESP_RST_PANIC:     return "PANIC_CRASH";
    case ESP_RST_INT_WDT:   return "INT_WDT";
    case ESP_RST_TASK_WDT:  return "TASK_WDT";
    case ESP_RST_WDT:       return "OTHER_WDT";
    case ESP_RST_BROWNOUT:  return "BROWNOUT (sut ap nguon 5V/3.3V!)";
    default:                return "UNKNOWN";
  }
}

} // namespace

void setup() {
  const esp_reset_reason_t resetReason = esp_reset_reason();
  camSlotsState.pcAssignedIdx = 0xFFU;
  buzzerSilenceIdle();
  setupServos();
  setStatusLed(0, 16, 32);

  Serial.setTxBufferSize(1024);
  Serial.begin(115200);
  for (int i = 0; i < 10; ++i) {
    setStatusLed(0, (i % 2 == 0) ? 16 : 0, (i % 2 == 0) ? 32 : 0);
    delay(250);
  }

  Serial.println("\r\n=== GATE_NODE (RFID + 70deg Servos + Entry/Exit US + ESP-NOW) ===");
  Serial.printf("[BOOT] Reset reason: %s (%d)\r\n",
                resetReasonToString(resetReason),
                static_cast<int>(resetReason));
  if (resetReason == ESP_RST_BROWNOUT) {
    Serial.println("[BOOT] WARNING: BROWNOUT reset! Can nguon 5V du dong / tu 470-1000uF cho servo.");
  }

  espNowReady = ParkingProto::initEspNowBroadcast(onEspNowRecv);
  Serial.printf("[ESPNOW] init=%s | STA MAC=%s | channel=%d\r\n",
                espNowReady ? "OK" : "FAILED",
                WiFi.macAddress().c_str(),
                ESPNOW_CHANNEL);

  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN, 100000);
  Wire.setTimeOut(50);
  scanI2CBus();

  if (relay.begin(Wire, RELAY_I2C_ADDR)) {
    Serial.printf("[RELAY] OK at 0x%02X (CH1=Entry XANH, CH2=Exit TIM)\r\n", relay.address());
    relay.setAll(false);
  } else {
    Serial.printf("[RELAY] NOT FOUND at 0x%02X\r\n", RELAY_I2C_ADDR);
  }

  if (rfid.begin(Wire, RFID_I2C_ADDR)) {
    Serial.printf("[RFID] OK at 0x%02X (ver=0x%02X)\r\n", rfid.address(), rfid.chipVersion());
  } else {
    Serial.println("[RFID] NOT FOUND on I2C1!");
  }

  runProbeAll();
  updateIdleStatusLed();
  broadcastGateState("BOOT", true);
  printHelp();
}

void loop() {
  tickServos();
  tickBuzzer();
  consumeSlotsMailbox();
  consumeCmdMailbox();
  handleSerialCommands();

  size_t idx = 0;
  bool changed = false;
  bool fullSweep = false;
  if (gateScanner.step(idx, changed, fullSweep)) {
    if (changed) {
      Serial.printf("[US EVENT] %s -> %s (dist=%.1fcm)\r\n",
                    gateSensors[idx].name,
                    gateSensors[idx].occupied ? "CAR PRESENT" : "CLEAR",
                    gateSensors[idx].hasLatest ? gateSensors[idx].medianCm : -1.0f);
      broadcastGateState("US_CHG", false);
      emitPcTelemetry(true);
    }
    if (fullSweep) {
      printLiveUsLine(false);
    }
  }

  updateGateStateMachine();
  pollRfid();

  const uint32_t now = millis();
  static bool prevAlertActive = false;
  const bool alertActive = (static_cast<long>(deniedUntilMs - now) > 0) &&
                           (gateState == ParkingProto::GATE_IDLE);
  if (prevAlertActive && !alertActive) {
    deniedAlertState = ParkingProto::GATE_IDLE;
    updateIdleStatusLed();
    broadcastGateState("ALERT_END", false);
    emitPcTelemetry(true);
  }
  prevAlertActive = alertActive;

  static bool prevSlotsFresh = false;
  const bool curSlotsFresh = isSlotsFresh();
  if (prevSlotsFresh && !curSlotsFresh) {
    const ParkingProto::SlotsPacket emptySlots = {};
    latestGuidance = ParkingProto::computeGuidance(
        emptySlots, isPcOnline() ? &camSlotsState : nullptr);
  }
  prevSlotsFresh = curSlotsFresh;

  if (isPcOnline() && (now - lastCamTxMs) >= kCamTxIntervalMs) {
    broadcastCameraSlots("HB");
  }

  emitPcTelemetry(false);

  if ((now - lastGateTxMs) >= kGateHeartbeatMs) {
    broadcastGateState("HB", false);
  }
}
