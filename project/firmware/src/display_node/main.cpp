#include <Arduino.h>
#include <U8g2lib.h>
#include <Wire.h>
#include <string.h>

#include "EspNowProtocol.h"

#ifndef OLED_DRIVER_SH1106
#define OLED_DRIVER_SH1106 1
#endif

#ifndef I2C_SDA_PIN
#define I2C_SDA_PIN 11 // Grove I2C1 on YoloUNO
#endif
#ifndef I2C_SCL_PIN
#define I2C_SCL_PIN 12
#endif

#ifndef OLED_ROTATION
#define OLED_ROTATION U8G2_R0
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

namespace {

constexpr uint32_t kSlotsLinkTimeoutMs = 5000;
constexpr uint32_t kGateLinkTimeoutMs = 5000;
constexpr uint32_t kRenderIntervalMs = 200;
constexpr uint32_t kOledRetryIntervalMs = 2000;

#if OLED_DRIVER_SH1106
U8G2_SH1106_128X64_NONAME_F_HW_I2C u8g2(OLED_ROTATION, U8X8_PIN_NONE);
constexpr const char *kDriverName = "SH1106";
#else
U8G2_SSD1306_128X64_NONAME_F_HW_I2C u8g2(OLED_ROTATION, U8X8_PIN_NONE);
constexpr const char *kDriverName = "SSD1306";
#endif

bool oledReady = false;
uint8_t oledAddr = 0;
uint32_t lastOledRetryMs = 0;
uint32_t lastRenderMs = 0;

constexpr uint32_t kBootDebounceMs = 35UL;
constexpr uint32_t kBootLongHoldMs = 700UL;

bool espNowReady = false;
uint32_t cmdTxSeq = 0;

bool bootRawPressed = false;
bool bootStablePressed = false;
uint32_t bootDebounceMs = 0;
uint32_t bootPressStartMs = 0;
bool bootLongHandled = false;

portMUX_TYPE rxMux = portMUX_INITIALIZER_UNLOCKED;
volatile bool slotsDirty = false;
volatile bool gateDirty = false;
volatile bool camSlotsDirty = false;
ParkingProto::SlotsPacket rxSlotsBuf = {};
ParkingProto::GatePacket rxGateBuf = {};
ParkingProto::CameraSlotsPacket rxCamSlotsBuf = {};

ParkingProto::SlotsPacket latestSlots = {};
ParkingProto::GatePacket latestGate = {};
ParkingProto::CameraSlotsPacket latestCamSlots = {};
ParkingProto::GuidanceResult guidance;
bool hasSlotsData = false;
bool hasGateData = false;
bool hasCamSlotsData = false;
uint32_t lastSlotsRxMs = 0;
uint32_t lastGateRxMs = 0;
uint32_t lastCamSlotsRxMs = 0;
constexpr uint32_t kCamSlotsTimeoutMs = 7500UL;

bool isSlotsOnlineNow() {
  return hasSlotsData && ((millis() - lastSlotsRxMs) <= kSlotsLinkTimeoutMs);
}

bool isCamSlotsOnline() {
  return hasCamSlotsData && ((millis() - lastCamSlotsRxMs) <= kCamSlotsTimeoutMs) &&
         (latestCamSlots.pcOnline != 0U) && (latestCamSlots.bCount > 0U);
}

ParkingProto::GuidanceResult computeFreshGuidance() {
  const ParkingProto::SlotsPacket emptySlots = {};
  const ParkingProto::SlotsPacket &sRef = isSlotsOnlineNow() ? latestSlots : emptySlots;
  const ParkingProto::CameraSlotsPacket *cPtr = isCamSlotsOnline() ? &latestCamSlots : nullptr;
  return ParkingProto::computeGuidance(sRef, cPtr);
}

void formatSlotCardCompact(char *buf, size_t len, uint8_t mask) {
  snprintf(buf,
           len,
           "[%c%c%c%c]",
           (mask & 0x01U) ? '1' : '_',
           (mask & 0x02U) ? '2' : '_',
           (mask & 0x04U) ? '3' : '_',
           (mask & 0x08U) ? '4' : '_');
}

void sendGateCommand(ParkingProto::GateCmdType cmd, uint8_t arg, const char *reason) {
  if (!espNowReady) {
    return;
  }
  ParkingProto::GateCmdPacket pkt = {};
  pkt.cmd = static_cast<uint8_t>(cmd);
  pkt.arg = arg;
  ParkingProto::finalizePacket(pkt, ParkingProto::MSG_GATE_CMD, ++cmdTxSeq);
  const bool ok = ParkingProto::sendBroadcast(pkt);
  Serial.printf("[ESPNOW TX:%s] seq=%lu ok=%d | cmd=%u arg=%u\r\n",
                reason,
                static_cast<unsigned long>(pkt.seq),
                ok ? 1 : 0,
                pkt.cmd,
                pkt.arg);
}

void setStatusLed(uint8_t r, uint8_t g, uint8_t b) {
  neopixelWrite(NEOPIXEL_PIN, r, g, b);
}

void onEspNowRecv(const uint8_t * /*macAddr*/, const uint8_t *data, int dataLen) {
  ParkingProto::SlotsPacket sp;
  if (ParkingProto::validatePacket(data, dataLen, ParkingProto::MSG_SLOTS_STATUS, sp)) {
    portENTER_CRITICAL(&rxMux);
    rxSlotsBuf = sp;
    slotsDirty = true;
    portEXIT_CRITICAL(&rxMux);
    return;
  }

  ParkingProto::GatePacket gp;
  if (ParkingProto::validatePacket(data, dataLen, ParkingProto::MSG_GATE_EVENT, gp)) {
    portENTER_CRITICAL(&rxMux);
    rxGateBuf = gp;
    gateDirty = true;
    portEXIT_CRITICAL(&rxMux);
    return;
  }

  ParkingProto::CameraSlotsPacket cp;
  if (ParkingProto::validatePacket(data, dataLen, ParkingProto::MSG_CAMERA_SLOTS, cp)) {
    portENTER_CRITICAL(&rxMux);
    rxCamSlotsBuf = cp;
    camSlotsDirty = true;
    portEXIT_CRITICAL(&rxMux);
  }
}

bool probeAndInitOled() {
  Wire.end();
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN, 100000);
  Wire.setTimeOut(30);

  const uint8_t candidates[] = {0x3C, 0x3D};
  for (uint8_t addr : candidates) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      oledAddr = addr;
      u8g2.setI2CAddress(static_cast<uint8_t>(oledAddr << 1));
      u8g2.setBusClock(400000);
      u8g2.begin();
      u8g2.setPowerSave(0);
      u8g2.setContrast(255);
      oledReady = true;
      Serial.printf("[OLED OK] %s @ 0x%02X (SDA=GPIO%d, SCL=GPIO%d)\r\n",
                    kDriverName,
                    oledAddr,
                    I2C_SDA_PIN,
                    I2C_SCL_PIN);
      return true;
    }
  }
  oledReady = false;
  Serial.printf("[OLED] Not found on SDA=GPIO%d, SCL=GPIO%d\r\n",
                I2C_SDA_PIN,
                I2C_SCL_PIN);
  return false;
}

void updateDisplayIndicators(bool slotsOnline) {
  if (!slotsOnline) {
    setStatusLed(0, 16, 36);
    digitalWrite(LED_PIN, LOW);
    return;
  }
  if (guidance.isFull) {
    setStatusLed(40, 0, 0);
    digitalWrite(LED_PIN, HIGH);
  } else if (guidance.occupiedCount > 0) {
    setStatusLed(36, 20, 0);
    digitalWrite(LED_PIN, HIGH);
  } else {
    setStatusLed(0, 32, 0);
    digitalWrite(LED_PIN, LOW);
  }
}

void drawSingleSlotBox(uint8_t x, uint8_t y, uint8_t w, uint8_t h,
                       char prefix, uint8_t num, bool fault, bool occ, bool isTarget,
                       bool blinkOn, bool compact8, bool offline = false) {
  char lbl[6];
  if (offline) {
    u8g2.setDrawColor(1);
    u8g2.drawFrame(x, y, w, h);
    u8g2.drawStr(compact8 ? (x + 2) : (x + 9), y + 11, "--");
    return;
  }
  if (fault) {
    u8g2.setDrawColor(1);
    u8g2.drawFrame(x, y, w, h);
    if (compact8) {
      u8g2.drawStr(x + 2, y + 11, "!!");
    } else {
      snprintf(lbl, sizeof(lbl), "%c%u!", prefix, static_cast<unsigned>(num));
      u8g2.drawStr(x + 6, y + 11, lbl);
    }
  } else if (occ) {
    snprintf(lbl, sizeof(lbl), "%c%u", prefix, static_cast<unsigned>(num));
    u8g2.setDrawColor(1);
    u8g2.drawBox(x, y, w, h);
    u8g2.setDrawColor(0);
    u8g2.drawStr(compact8 ? (x + 3) : (x + 9), y + 11, lbl);
    u8g2.setDrawColor(1);
  } else {
    u8g2.setDrawColor(1);
    u8g2.drawFrame(x, y, w, h);
    if (isTarget) {
      if (blinkOn) {
        u8g2.drawFrame(x + 1, y + 1, w - 2, h - 2);
      }
      if (compact8) {
        snprintf(lbl, sizeof(lbl), "%c%u", prefix, static_cast<unsigned>(num));
        u8g2.drawStr(x + 3, y + 11, lbl);
      } else {
        snprintf(lbl, sizeof(lbl), ">%c%u", prefix, static_cast<unsigned>(num));
        u8g2.drawStr(x + 6, y + 11, lbl);
      }
    } else {
      snprintf(lbl, sizeof(lbl), "%c%u", prefix, static_cast<unsigned>(num));
      u8g2.drawStr(compact8 ? (x + 3) : (x + 9), y + 11, lbl);
    }
  }
}

void drawBottomSlotBar() {
  const uint8_t y = 48;
  const uint8_t h = 15;
  const bool blinkOn = ((millis() / 450UL) % 2UL) == 0UL;
  const bool camActive = isCamSlotsOnline();
  const bool slotsOnline = isSlotsOnlineNow();

  if (camActive) {
    // 8 compact boxes: A1..A4 on left (1..60), B1..B4 on right (67..126)
    static constexpr uint8_t kX8[8] = {1, 16, 31, 46, 67, 82, 97, 112};
    static constexpr uint8_t kW8 = 14;
    u8g2.setFont(u8g2_font_5x7_tf);
    u8g2.setDrawColor(1);
    u8g2.drawVLine(63, y + 1, h - 2);
    for (uint8_t i = 0; i < 4; ++i) {
      const uint8_t bit = static_cast<uint8_t>(1U << i);
      const bool fault = slotsOnline && ((latestSlots.aFaultMask & bit) != 0U);
      const bool occ = slotsOnline && ((latestSlots.aOccupiedMask & bit) != 0U);
      const bool isTarget = slotsOnline && (!guidance.isFull && guidance.recommendedIdx == i);
      drawSingleSlotBox(kX8[i], y, kW8, h, 'A', i + 1U, fault, occ, isTarget, blinkOn, true, !slotsOnline);
    }
    const uint8_t bCount = (latestCamSlots.bCount <= 4U) ? latestCamSlots.bCount : 4U;
    for (uint8_t i = 0; i < bCount; ++i) {
      const uint8_t bit = static_cast<uint8_t>(1U << i);
      const bool occ = (latestCamSlots.bOccupiedMask & bit) != 0U;
      const bool isTarget = (!guidance.isFull && guidance.recommendedIdx == (4U + i));
      drawSingleSlotBox(kX8[4U + i], y, kW8, h, 'B', i + 1U, false, occ, isTarget, blinkOn, true);
    }
    return;
  }

  static constexpr uint8_t kX[4] = {1, 33, 65, 97};
  static constexpr uint8_t kW = 30;
  u8g2.setFont(u8g2_font_6x10_tf);
  for (uint8_t i = 0; i < 4; ++i) {
    const uint8_t bit = static_cast<uint8_t>(1U << i);
    const bool fault = (latestSlots.aFaultMask & bit) != 0U;
    const bool occ = (latestSlots.aOccupiedMask & bit) != 0U;
    const bool isTarget = (!guidance.isFull && guidance.recommendedIdx == i);
    drawSingleSlotBox(kX[i], y, kW, h, 'A', i + 1U, fault, occ, isTarget, blinkOn, false);
  }
}

void renderOledScreen() {
  if (!oledReady) {
    return;
  }

  const uint32_t now = millis();
  const bool slotsOnline = hasSlotsData && ((now - lastSlotsRxMs) <= kSlotsLinkTimeoutMs);
  const bool gateOnline = hasGateData && ((now - lastGateRxMs) <= kGateLinkTimeoutMs);
  const bool camActive = isCamSlotsOnline();
  const uint8_t gState = gateOnline ? latestGate.gateState : ParkingProto::GATE_IDLE;
  const uint8_t activeCards = gateOnline ? latestGate.activeCardCount : 0;
  const uint8_t maxCards = (gateOnline && latestGate.maxCards > 0)
                               ? latestGate.maxCards
                               : (camActive && latestCamSlots.totalCapacity > 0
                                      ? latestCamSlots.totalCapacity
                                      : ParkingProto::kMaxCards);
  const uint8_t slotMask = gateOnline ? latestGate.slotCardMask : 0;
  const bool isVipGate = gateOnline && (latestGate.priorityActive != 0U) &&
                         (gState == ParkingProto::GATE_ENTRY_OPEN ||
                          gState == ParkingProto::GATE_ENTRY_CAR_PASSING ||
                          gState == ParkingProto::GATE_EXIT_OPEN ||
                          gState == ParkingProto::GATE_EXIT_CAR_PASSING);
  const bool gateAlert = gateOnline && (gState == ParkingProto::GATE_DENIED_FULL ||
                                        gState == ParkingProto::GATE_DENIED_BAD_CARD ||
                                        gState == ParkingProto::GATE_DENIED_SOC ||
                                        gState == ParkingProto::GATE_DENIED_ENTRY_SOC);

  char cardCompact[10];
  formatSlotCardCompact(cardCompact, sizeof(cardCompact), slotMask);

  u8g2.clearBuffer();
  u8g2.setDrawColor(1);

  // Top Yellow Zone (y=0..15): Header / VIP / Alert + link status [S+G+P+]
  u8g2.setFont(u8g2_font_6x10_tf);
  if (gateAlert) {
    u8g2.drawStr(2, 11, "! CANH BAO !");
  } else if (isVipGate) {
    u8g2.drawBox(0, 0, 80, 13);
    u8g2.setDrawColor(0);
    u8g2.drawStr(6, 10, "MO UU TIEN");
    u8g2.setDrawColor(1);
  } else {
    char topLeft[20];
    if (camActive) {
      snprintf(topLeft, sizeof(topLeft), "XE:%u/%u", activeCards, maxCards);
    } else {
      snprintf(topLeft, sizeof(topLeft), "BAI XE [%u/%u]", activeCards, maxCards);
    }
    u8g2.drawStr(2, 11, topLeft);
  }
  char linkTag[14];
  if (camActive) {
    snprintf(linkTag,
             sizeof(linkTag),
             "%s%sP+",
             slotsOnline ? "S+" : "S-",
             gateOnline ? "G+" : "G-");
    u8g2.drawStr(88, 11, linkTag);
  } else {
    snprintf(linkTag,
             sizeof(linkTag),
             "%s %s",
             slotsOnline ? "S+" : "S-",
             gateOnline ? "G+" : "G-");
    u8g2.drawStr(96, 11, linkTag);
  }
  u8g2.drawHLine(0, 14, 128);

  // Center Blue Zone (y=16..46)
  if (!slotsOnline && !camActive) {
    u8g2.setFont(u8g2_font_6x12_tf);
    u8g2.drawStr(8, 29, "CHO CAM BIEN A1-A4");
    u8g2.setFont(u8g2_font_6x10_tf);
    if (gateOnline) {
      char cardMsg[24];
      snprintf(cardMsg, sizeof(cardMsg), "The:%s (%u/%u)", cardCompact, activeCards, maxCards);
      u8g2.drawStr(10, 42, cardMsg);
    } else {
      u8g2.drawStr(14, 42, "Dang doi ESP-NOW...");
    }
    u8g2.drawStr(13, 58, "BOOT:Vao / Giu:Ra");
    u8g2.sendBuffer();
    return;
  }

  if (gateAlert) {
    u8g2.setDrawColor(1);
    u8g2.drawBox(2, 17, 124, 28);
    u8g2.setDrawColor(0);
    char subMsg[26];
    if (gState == ParkingProto::GATE_DENIED_FULL) {
      u8g2.setFont(u8g2_font_7x13B_tf);
      u8g2.drawStr(8, 30, "TU CHOI: BAI DAY");
      u8g2.setFont(u8g2_font_6x10_tf);
      snprintf(subMsg,
               sizeof(subMsg),
               "Cho:%u/%u | Xe:%u/%u",
               guidance.freeCount,
               guidance.totalCount,
               activeCards,
               maxCards);
      u8g2.drawStr(6, 42, subMsg);
    } else if (gState == ParkingProto::GATE_DENIED_SOC) {
      u8g2.setFont(u8g2_font_7x13B_tf);
      u8g2.drawStr(12, 30, "CHO DUYET SOC!");
      u8g2.setFont(u8g2_font_6x10_tf);
      u8g2.drawStr(8, 42, "Sai bien/khop the ra");
    } else if (gState == ParkingProto::GATE_DENIED_ENTRY_SOC) {
      u8g2.setFont(u8g2_font_7x13B_tf);
      u8g2.drawStr(14, 30, "CANH BAO VAO!");
      u8g2.setFont(u8g2_font_6x10_tf);
      u8g2.drawStr(6, 42, "Sai bien/chua doc bien");
    } else {
      u8g2.setFont(u8g2_font_7x13B_tf);
      u8g2.drawStr(18, 30, "SAI THE RFID!");
      u8g2.setFont(u8g2_font_6x10_tf);
      snprintf(subMsg, sizeof(subMsg), "The khong hop le");
      u8g2.drawStr(16, 42, subMsg);
    }
    u8g2.setDrawColor(1);
    drawBottomSlotBar();
    u8g2.sendBuffer();
    return;
  }

  if (isVipGate) {
    u8g2.setFont(u8g2_font_6x10_tf);
    const bool isExit = (gState == ParkingProto::GATE_EXIT_OPEN ||
                         gState == ParkingProto::GATE_EXIT_CAR_PASSING);
    u8g2.drawStr(2, 24, isExit ? "UU TIEN: RA" : "UU TIEN: VAO");
    u8g2.drawStr(2, 34, "Nhan vien mo");
    u8g2.drawStr(2, 44, isExit ? "Khong xoa the" : "Khong luu the");

    u8g2.drawRFrame(80, 17, 46, 28, 4);
    u8g2.setFont(u8g2_font_10x20_tf);
    const int labelX = guidance.isFull ? 83 : 93;
    u8g2.drawStr(labelX, 38, guidance.recommendedLabel);
    drawBottomSlotBar();
    u8g2.sendBuffer();
    return;
  }

  if (guidance.isFull) {
    u8g2.setFont(u8g2_font_10x20_tf);
    u8g2.drawStr(24, 34, "BAI DAY!");
    u8g2.setFont(u8g2_font_6x10_tf);
    if (camActive && latestCamSlots.pcFullAlert != 0U) {
      u8g2.drawStr(4, 45, "CANH BAO FULL (PC)");
    } else if (camActive) {
      char fullLine[26];
      if (latestCamSlots.motoCapacity > 0U) {
        snprintf(fullLine, sizeof(fullLine), "FULL 0/%u | M:%u/%u",
                 guidance.totalCount,
                 latestCamSlots.motoOccupied,
                 latestCamSlots.motoCapacity);
      } else {
        snprintf(fullLine, sizeof(fullLine), "FULL 0/%u | Cho xe ra", guidance.totalCount);
      }
      u8g2.drawStr(4, 45, fullLine);
    } else if (gateOnline) {
      char fullLine[26];
      snprintf(fullLine, sizeof(fullLine), "FULL 0/4 | %s", cardCompact);
      u8g2.drawStr(13, 45, fullLine);
    } else {
      u8g2.drawStr(4, 45, "FULL - Cho trong 0/4");
    }
  } else {
    u8g2.setFont(u8g2_font_6x10_tf);
    char line1[20];
    if (gState == ParkingProto::GATE_ENTRY_OPEN ||
        gState == ParkingProto::GATE_ENTRY_CAR_PASSING) {
      if (latestGate.assignedSlotIdx < 4U) {
        snprintf(line1, sizeof(line1), "VAO -> O A%u", static_cast<unsigned>(latestGate.assignedSlotIdx + 1U));
      } else if (latestGate.assignedSlotIdx < 8U) {
        snprintf(line1, sizeof(line1), "VAO -> O B%u", static_cast<unsigned>(latestGate.assignedSlotIdx - 3U));
      } else {
        snprintf(line1, sizeof(line1), "CONG VAO MO:");
      }
    } else if (gState == ParkingProto::GATE_EXIT_OPEN ||
               gState == ParkingProto::GATE_EXIT_CAR_PASSING) {
      if (latestGate.assignedSlotIdx < 4U) {
        snprintf(line1, sizeof(line1), "RA <- O A%u", static_cast<unsigned>(latestGate.assignedSlotIdx + 1U));
      } else if (latestGate.assignedSlotIdx < 8U) {
        snprintf(line1, sizeof(line1), "RA <- O B%u", static_cast<unsigned>(latestGate.assignedSlotIdx - 3U));
      } else {
        snprintf(line1, sizeof(line1), "CONG RA MO :");
      }
    } else {
      snprintf(line1, sizeof(line1), "CHI DAN VAO:");
    }
    u8g2.drawStr(2, 24, line1);

    char subLine[24];
    if (gState == ParkingProto::GATE_EXIT_OPEN ||
        gState == ParkingProto::GATE_EXIT_CAR_PASSING) {
      snprintf(subLine, sizeof(subLine), "Hen gap lai!");
    } else if (guidance.turnHint[0] != '\0') {
      snprintf(subLine, sizeof(subLine), "%s %u/%u",
               guidance.turnHint,
               guidance.freeCount,
               guidance.totalCount);
    } else {
      snprintf(subLine, sizeof(subLine), "Trong: %u/%u o",
               guidance.freeCount,
               guidance.totalCount);
    }
    u8g2.drawStr(2, 34, subLine);

    char cardLine[24];
    if (camActive) {
      const uint8_t bCountClamped = (latestCamSlots.bCount <= 4U) ? latestCamSlots.bCount : 4U;
      const uint8_t bMaskMask = static_cast<uint8_t>((1U << bCountClamped) - 1U);
      const unsigned bFree = static_cast<unsigned>(
          __builtin_popcount((~latestCamSlots.bOccupiedMask) & bMaskMask));
      const unsigned aFree = slotsOnline
                                 ? static_cast<unsigned>(__builtin_popcount(
                                       (~latestSlots.aOccupiedMask & ~latestSlots.aFaultMask) & 0x0FU))
                                 : 0U;
      if (latestCamSlots.motoCapacity > 0U) {
        if (slotsOnline) {
          snprintf(cardLine, sizeof(cardLine), "A%u B%u M%u/%u",
                   aFree, bFree, latestCamSlots.motoOccupied, latestCamSlots.motoCapacity);
        } else {
          snprintf(cardLine, sizeof(cardLine), "A- B%u M%u/%u",
                   bFree, latestCamSlots.motoOccupied, latestCamSlots.motoCapacity);
        }
      } else if (slotsOnline) {
        snprintf(cardLine, sizeof(cardLine), "A:%u B:%u trong", aFree, bFree);
      } else {
        snprintf(cardLine, sizeof(cardLine), "A:- B:%u trong", bFree);
      }
    } else if (gateOnline) {
      snprintf(cardLine, sizeof(cardLine), "The:%s", cardCompact);
    } else {
      snprintf(cardLine, sizeof(cardLine), "Gate:OFFLINE");
    }
    u8g2.drawStr(2, 44, cardLine);

    // Highlight box on right for target bay (A1..A4 or B1..B4)
    u8g2.drawRFrame(80, 17, 46, 28, 4);
    u8g2.setFont(u8g2_font_10x20_tf);
    const int labelX = (strlen(guidance.recommendedLabel) >= 4U) ? 83 : 93;
    u8g2.drawStr(labelX, 38, guidance.recommendedLabel);
  }

  drawBottomSlotBar();
  u8g2.sendBuffer();
}

void printGuidanceLog(const char *reason) {
  const uint32_t now = millis();
  const bool slotsOnline = hasSlotsData && ((now - lastSlotsRxMs) <= kSlotsLinkTimeoutMs);
  const bool gateOnline = hasGateData && ((now - lastGateRxMs) <= kGateLinkTimeoutMs);
  const uint8_t maxCards = (gateOnline && latestGate.maxCards > 0)
                               ? latestGate.maxCards
                               : ParkingProto::kMaxCards;
  char cardCompact[10];
  formatSlotCardCompact(cardCompact, sizeof(cardCompact), gateOnline ? latestGate.slotCardMask : 0);

  if (!slotsOnline) {
    Serial.printf("[OLED:%s] Slots=OFFLINE | Gate=%s (vip=%u cards=%s %u/%u)\r\n",
                  reason,
                  gateOnline ? ParkingProto::gateStateName(latestGate.gateState) : "OFFLINE",
                  gateOnline ? latestGate.priorityActive : 0U,
                  cardCompact,
                  gateOnline ? latestGate.activeCardCount : 0U,
                  maxCards);
    return;
  }

  Serial.printf("[OLED:%s] Free=%u/%u -> Guide=%s%s%s | A=[%c,%c,%c,%c] | Cards=%s (%u/%u) | Gate=%s%s\r\n",
                reason,
                guidance.freeCount,
                guidance.totalCount,
                guidance.recommendedLabel,
                (guidance.turnHint[0] != '\0') ? " " : "",
                guidance.turnHint,
                (latestSlots.aFaultMask & 0x01U) ? '!' : ((latestSlots.aOccupiedMask & 0x01U) ? 'X' : '_'),
                (latestSlots.aFaultMask & 0x02U) ? '!' : ((latestSlots.aOccupiedMask & 0x02U) ? 'X' : '_'),
                (latestSlots.aFaultMask & 0x04U) ? '!' : ((latestSlots.aOccupiedMask & 0x04U) ? 'X' : '_'),
                (latestSlots.aFaultMask & 0x08U) ? '!' : ((latestSlots.aOccupiedMask & 0x08U) ? 'X' : '_'),
                cardCompact,
                gateOnline ? latestGate.activeCardCount : 0U,
                maxCards,
                gateOnline ? ParkingProto::gateStateName(latestGate.gateState) : "OFFLINE",
                (gateOnline && latestGate.priorityActive) ? " [VIP]" : "");
}

bool consumeEspNowMailboxes() {
  bool needRedraw = false;

  if (slotsDirty) {
    ParkingProto::SlotsPacket sp;
    portENTER_CRITICAL(&rxMux);
    sp = rxSlotsBuf;
    slotsDirty = false;
    portEXIT_CRITICAL(&rxMux);

    const uint8_t prevOcc = latestSlots.aOccupiedMask;
    const uint8_t prevFault = latestSlots.aFaultMask;
    const uint8_t prevB = latestSlots.bOccupiedMask;
    latestSlots = sp;
    const bool firstRx = !hasSlotsData;
    hasSlotsData = true;
    lastSlotsRxMs = millis();
    guidance = computeFreshGuidance();

    if (firstRx || sp.aOccupiedMask != prevOcc || sp.aFaultMask != prevFault || sp.bOccupiedMask != prevB) {
      printGuidanceLog("SLOTS_CHG");
      needRedraw = true;
    }
  }

  if (camSlotsDirty) {
    ParkingProto::CameraSlotsPacket cp;
    portENTER_CRITICAL(&rxMux);
    cp = rxCamSlotsBuf;
    camSlotsDirty = false;
    portEXIT_CRITICAL(&rxMux);

    const uint8_t prevB = latestCamSlots.bOccupiedMask;
    const uint8_t prevAssigned = latestCamSlots.pcAssignedIdx;
    const uint8_t prevAct = latestCamSlots.activeSessions;
    const uint8_t prevOn = latestCamSlots.pcOnline;
    const uint8_t prevMotoOcc = latestCamSlots.motoOccupied;
    const uint8_t prevMotoCap = latestCamSlots.motoCapacity;
    const uint8_t prevFullAlert = latestCamSlots.pcFullAlert;
    latestCamSlots = cp;
    const bool firstCam = !hasCamSlotsData;
    hasCamSlotsData = true;
    lastCamSlotsRxMs = millis();
    guidance = computeFreshGuidance();

    if (firstCam || cp.bOccupiedMask != prevB || cp.pcAssignedIdx != prevAssigned ||
        cp.activeSessions != prevAct || cp.pcOnline != prevOn ||
        cp.motoOccupied != prevMotoOcc || cp.motoCapacity != prevMotoCap ||
        cp.pcFullAlert != prevFullAlert) {
      printGuidanceLog("PC_SLOTS_CHG");
      needRedraw = true;
    }
  }

  if (gateDirty) {
    ParkingProto::GatePacket gp;
    portENTER_CRITICAL(&rxMux);
    gp = rxGateBuf;
    gateDirty = false;
    portEXIT_CRITICAL(&rxMux);

    const uint8_t prevState = latestGate.gateState;
    const uint8_t prevMask = latestGate.slotCardMask;
    const uint8_t prevVip = latestGate.priorityActive;
    const uint8_t prevAssigned = latestGate.assignedSlotIdx;
    latestGate = gp;
    const bool firstRx = !hasGateData;
    hasGateData = true;
    lastGateRxMs = millis();

    if (firstRx || gp.gateState != prevState || gp.slotCardMask != prevMask ||
        gp.priorityActive != prevVip || gp.assignedSlotIdx != prevAssigned) {
      printGuidanceLog("GATE_CHG");
      needRedraw = true;
    }
  }

  return needRedraw;
}

void triggerPriorityGate(ParkingProto::GateCmdType cmd, const char *reason) {
  Serial.printf("[VIP BTN] %s -> %s\r\n",
                reason,
                (cmd == ParkingProto::CMD_PRIORITY_EXIT) ? "OPEN EXIT (no card)"
                                                         : "OPEN ENTRY (no card)");
  sendGateCommand(cmd, 0, reason);
}

void pollBootButton() {
  const bool raw = (digitalRead(BOOT_PIN) == LOW);
  const uint32_t now = millis();
  if (raw != bootRawPressed) {
    bootRawPressed = raw;
    bootDebounceMs = now;
  }

  if ((now - bootDebounceMs) >= kBootDebounceMs && raw != bootStablePressed) {
    bootStablePressed = raw;
    if (bootStablePressed) {
      bootPressStartMs = now;
      bootLongHandled = false;
    } else {
      if (!bootLongHandled) {
        triggerPriorityGate(ParkingProto::CMD_PRIORITY_ENTRY, "BOOT_SHORT");
      }
      bootLongHandled = false;
    }
  }

  if (bootStablePressed && !bootLongHandled && (now - bootPressStartMs) >= kBootLongHoldMs) {
    bootLongHandled = true;
    triggerPriorityGate(ParkingProto::CMD_PRIORITY_EXIT, "BOOT_HOLD");
  }
}

void printHelp() {
  Serial.println("\r\n--- DISPLAY_NODE (COM16 OLED) Commands ---");
  Serial.println("  [BOOT btn] Nhan tha (<0.7s) -> Uu tien MO CONG VAO (ko luu the)");
  Serial.println("  [BOOT btn] Nhan giu (>=0.7s)-> Uu tien MO CONG RA  (ko xoa the)");
  Serial.println("  v : Uu tien MO CONG VAO qua ESP-NOW (giong nhan tha BOOT)");
  Serial.println("  o : Uu tien MO CONG RA  qua ESP-NOW (giong nhan giu BOOT)");
  Serial.println("  x : Xoa toan bo 4 o the A1..A4 tren gate_node qua ESP-NOW");
  Serial.println("  s : Print current A1..A4 guidance & gate status");
  Serial.println("  d : Re-init OLED I2C display");
  Serial.println("  h : Show this help");
  Serial.println("-----------------------------------------");
}

void handleSerialCommands() {
  while (Serial.available() > 0) {
    const int ch = Serial.read();
    switch (ch) {
      case 'v':
      case 'V':
        triggerPriorityGate(ParkingProto::CMD_PRIORITY_ENTRY, "SERIAL_VIP_IN");
        break;
      case 'o':
      case 'O':
        triggerPriorityGate(ParkingProto::CMD_PRIORITY_EXIT, "SERIAL_VIP_OUT");
        break;
      case 'x':
      case 'X':
        sendGateCommand(ParkingProto::CMD_CLEAR_CARDS, 0, "CLEAR_4CARDS");
        renderOledScreen();
        break;
      case 's':
      case 'S':
        printGuidanceLog("MANUAL");
        break;
      case 'd':
      case 'D':
        probeAndInitOled();
        renderOledScreen();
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
  setStatusLed(0, 16, 36);

  Serial.setTxBufferSize(1024);
  Serial.begin(115200);
  for (int i = 0; i < 10; ++i) {
    setStatusLed(0, (i % 2 == 0) ? 16 : 0, (i % 2 == 0) ? 36 : 0);
    delay(250);
  }

  Serial.println("\r\n=== DISPLAY_NODE (OLED 128x64 Guidance <- ESP-NOW) ===");
  latestCamSlots.pcAssignedIdx = 0xFFU;
  probeAndInitOled();

  espNowReady = ParkingProto::initEspNowBroadcast(onEspNowRecv);
  Serial.printf("[ESPNOW] init=%s | STA MAC=%s | channel=%d\r\n",
                espNowReady ? "OK" : "FAILED",
                WiFi.macAddress().c_str(),
                ESPNOW_CHANNEL);

  renderOledScreen();
  printHelp();
}

void loop() {
  handleSerialCommands();
  pollBootButton();
  const bool changed = consumeEspNowMailboxes();

  const uint32_t now = millis();
  if (!oledReady && (now - lastOledRetryMs) >= kOledRetryIntervalMs) {
    lastOledRetryMs = now;
    probeAndInitOled();
  }

  const bool aOnline = isSlotsOnlineNow();
  const bool cOnline = isCamSlotsOnline();
  static bool prevAOnline = false;
  static bool prevCOnline = false;
  bool linkFlipped = false;
  if (aOnline != prevAOnline || cOnline != prevCOnline) {
    prevAOnline = aOnline;
    prevCOnline = cOnline;
    guidance = computeFreshGuidance();
    linkFlipped = true;
  }

  const bool slotsOnline = aOnline || cOnline;
  updateDisplayIndicators(slotsOnline);

  if (changed || linkFlipped || (now - lastRenderMs) >= kRenderIntervalMs) {
    lastRenderMs = now;
    renderOledScreen();
  }
}
