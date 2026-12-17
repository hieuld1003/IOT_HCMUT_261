#pragma once

#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <string.h>

#ifndef ESPNOW_CHANNEL
#define ESPNOW_CHANNEL 1
#endif

namespace ParkingProto {

constexpr uint16_t kMagic = 0x504BU; // 'PK'
constexpr uint8_t kVersion = 3U;
constexpr uint8_t kMaxCards = 4U;
constexpr uint8_t kBroadcastMac[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

enum MsgType : uint8_t {
  MSG_SLOTS_STATUS = 1,
  MSG_GATE_EVENT = 2,
  MSG_GATE_CMD = 3,
  MSG_CAMERA_SLOTS = 4
};

enum GateState : uint8_t {
  GATE_IDLE = 0,
  GATE_ENTRY_OPEN = 1,
  GATE_ENTRY_CAR_PASSING = 2,
  GATE_EXIT_OPEN = 3,
  GATE_EXIT_CAR_PASSING = 4,
  GATE_DENIED_FULL = 5,
  GATE_DENIED_BAD_CARD = 6,
  GATE_DENIED_SOC = 7,
  GATE_DENIED_ENTRY_SOC = 8
};

enum GateCmdType : uint8_t {
  CMD_PRIORITY_ENTRY = 1, // Short press BOOT -> Staff priority open ENTRY (no card stored)
  CMD_PRIORITY_EXIT = 2,  // Long press BOOT  -> Staff priority open EXIT  (no card removed)
  CMD_CLEAR_CARDS = 3
};

struct __attribute__((packed)) SlotsPacket {
  uint16_t magic;
  uint8_t version;
  uint8_t msgType;
  uint32_t seq;
  uint8_t aCount;        // 4 (A1..A4)
  uint8_t aOccupiedMask; // bit 0..3 -> A1..A4 (1 = CAR, 0 = FREE)
  uint8_t aFaultMask;    // bit 0..3 -> A1..A4 (1 = sensor fault)
  uint8_t bCount;        // 0 now; future camera B1..B4
  uint8_t bOccupiedMask; // 0 now; future camera B1..B4
  uint16_t aDistMm[4];   // median distance in mm (0xFFFF = NO_ECHO / ERR)
  uint8_t checksum;
};

struct __attribute__((packed)) GatePacket {
  uint16_t magic;
  uint8_t version;
  uint8_t msgType;
  uint32_t seq;
  uint8_t gateState;       // GateState
  uint8_t activeCardCount; // 0..4 active cards currently bound to bays A1..A4
  uint8_t maxCards;        // kMaxCards (4)
  uint8_t slotCardMask;    // bit 0..3 -> 1 if bay A1..A4 holds a memorized card
  uint8_t assignedSlotIdx; // 0..3 for pending/current bay, 0xFF if none/VIP
  uint8_t priorityActive;  // 1 when gate opened by employee BOOT button (no card)
  uint8_t entrySensor;     // 1 = car detected <= 5.0 cm at entry (D4-D3)
  uint8_t exitSensor;      // 1 = car detected <= 5.0 cm at exit  (D10-D9)
  uint16_t entryDistMm;    // 0xFFFF = NO_ECHO / ERR
  uint16_t exitDistMm;     // 0xFFFF = NO_ECHO / ERR
  char cardUid[32];        // latest active card UID (or denied UID on alert)
  uint8_t checksum;
};

struct __attribute__((packed)) GateCmdPacket {
  uint16_t magic;
  uint8_t version;
  uint8_t msgType; // MSG_GATE_CMD
  uint32_t seq;
  uint8_t cmd;     // GateCmdType
  uint8_t arg;     // Reserved (0)
  uint8_t checksum;
};

struct __attribute__((packed)) CameraSlotsPacket {
  uint16_t magic;
  uint8_t version;
  uint8_t msgType; // MSG_CAMERA_SLOTS
  uint32_t seq;
  uint8_t pcOnline;       // 1 when PC FastAPI Gateway heartbeat active
  uint8_t bCount;         // 0 or 4 (B1..B4 camera slots)
  uint8_t bOccupiedMask;  // bit 0..3 -> B1..B4 (1 = CAR, 0 = FREE)
  uint8_t activeSessions; // total active vehicles tracked by PC
  uint8_t totalCapacity;  // total configured capacity (e.g. 8)
  uint8_t pcAssignedIdx;  // 0..3=A1..A4, 4..7=B1..B4, 0xFF=auto/none
  uint8_t motoOccupied;   // live motorbike count tracked by PC / CoreIOT
  uint8_t motoCapacity;   // configured motorbike capacity on PC
  uint8_t pcFullAlert;    // 1 when manual/CoreIOT FULL alert is active
  uint8_t checksum;
};

inline uint8_t computeXorChecksum(const uint8_t *bytes, size_t len) {
  uint8_t c = 0x5AU;
  for (size_t i = 0; i < len; ++i) {
    c ^= bytes[i];
    c = static_cast<uint8_t>((c << 1) | (c >> 7));
  }
  return c;
}

template <typename T>
inline void finalizePacket(T &pkt, MsgType type, uint32_t seq) {
  pkt.magic = kMagic;
  pkt.version = kVersion;
  pkt.msgType = static_cast<uint8_t>(type);
  pkt.seq = seq;
  pkt.checksum = computeXorChecksum(reinterpret_cast<const uint8_t *>(&pkt),
                                    sizeof(T) - sizeof(pkt.checksum));
}

template <typename T>
inline bool validatePacket(const uint8_t *data, int len, MsgType expectedType, T &outPkt) {
  if (!data || len != static_cast<int>(sizeof(T))) {
    return false;
  }
  T tmp;
  memcpy(&tmp, data, sizeof(T));
  if (tmp.magic != kMagic || tmp.version != kVersion ||
      tmp.msgType != static_cast<uint8_t>(expectedType)) {
    return false;
  }
  const uint8_t expectedCsum = computeXorChecksum(
      reinterpret_cast<const uint8_t *>(&tmp),
      sizeof(T) - sizeof(tmp.checksum));
  if (tmp.checksum != expectedCsum) {
    return false;
  }
  outPkt = tmp;
  return true;
}

inline bool initEspNowBroadcast(esp_now_recv_cb_t recvCb) {
  WiFi.mode(WIFI_STA);
  WiFi.disconnect(false, true);
  delay(40);
  esp_wifi_set_promiscuous(true);
  esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE);
  esp_wifi_set_promiscuous(false);

  if (esp_now_init() != ESP_OK) {
    return false;
  }
  if (recvCb != nullptr) {
    esp_now_register_recv_cb(recvCb);
  }

  esp_now_peer_info_t peerInfo = {};
  memcpy(peerInfo.peer_addr, kBroadcastMac, 6);
  peerInfo.channel = ESPNOW_CHANNEL;
  peerInfo.encrypt = false;
  peerInfo.ifidx = WIFI_IF_STA;

  const esp_err_t err = esp_now_add_peer(&peerInfo);
  return (err == ESP_OK || err == ESP_ERR_ESPNOW_EXIST);
}

template <typename T>
inline bool sendBroadcast(const T &pkt) {
  return esp_now_send(kBroadcastMac,
                      reinterpret_cast<const uint8_t *>(&pkt),
                      sizeof(T)) == ESP_OK;
}

struct GuidanceResult {
  bool isFull = true;
  uint8_t freeCount = 0;
  uint8_t totalCount = 0;
  uint8_t occupiedCount = 0;
  uint8_t faultCount = 0;
  char recommendedLabel[8] = "FULL"; // "A1".."A4", "B1".."B4", or "FULL"
  char turnHint[16] = "";            // "" / "QUEO TRAI" / "DI THANG" when Zone B is active
  uint8_t recommendedIdx = 0xFF;     // 0..3 for A1..A4, 4..7 for B1..B4
};

inline GuidanceResult computeGuidance(const SlotsPacket &slots,
                                       const CameraSlotsPacket *cam = nullptr) {
  GuidanceResult g;
  const uint8_t aCount = (slots.aCount <= 4U) ? slots.aCount : 4U;
  const bool usePcCam = (cam != nullptr) && (cam->pcOnline != 0U) && (cam->bCount > 0U);
  const uint8_t bCount = usePcCam
                             ? ((cam->bCount <= 4U) ? cam->bCount : 4U)
                             : ((slots.bCount <= 4U) ? slots.bCount : 4U);
  const uint8_t bOccMask = usePcCam ? cam->bOccupiedMask : slots.bOccupiedMask;
  g.totalCount = static_cast<uint8_t>(aCount + bCount);

  bool found = false;
  for (uint8_t i = 0; i < aCount; ++i) {
    const uint8_t bit = static_cast<uint8_t>(1U << i);
    const bool fault = (slots.aFaultMask & bit) != 0U;
    const bool occ = (slots.aOccupiedMask & bit) != 0U;
    if (fault) {
      g.faultCount++;
      continue;
    }
    if (occ) {
      g.occupiedCount++;
    } else {
      g.freeCount++;
      if (!found) {
        found = true;
        g.isFull = false;
        g.recommendedIdx = i;
        snprintf(g.recommendedLabel, sizeof(g.recommendedLabel), "A%u", static_cast<unsigned>(i + 1U));
        if (bCount > 0) {
          snprintf(g.turnHint, sizeof(g.turnHint), "QUEO TRAI");
        }
      }
    }
  }

  for (uint8_t i = 0; i < bCount; ++i) {
    const uint8_t bit = static_cast<uint8_t>(1U << i);
    const bool occ = (bOccMask & bit) != 0U;
    if (occ) {
      g.occupiedCount++;
    } else {
      g.freeCount++;
      if (!found) {
        found = true;
        g.isFull = false;
        g.recommendedIdx = static_cast<uint8_t>(4U + i);
        snprintf(g.recommendedLabel, sizeof(g.recommendedLabel), "B%u", static_cast<unsigned>(i + 1U));
        snprintf(g.turnHint, sizeof(g.turnHint), "DI THANG");
      }
    }
  }

  // Respect explicit bay assigned by PC backend when valid (0..3 -> A1..A4, 4..7 -> B1..B4)
  if (usePcCam && cam->pcAssignedIdx < 8U && cam->pcFullAlert == 0U) {
    const uint8_t idx = cam->pcAssignedIdx;
    if (idx < 4U && idx < aCount && (slots.aFaultMask & (1U << idx)) == 0U) {
      g.isFull = false;
      g.recommendedIdx = idx;
      snprintf(g.recommendedLabel, sizeof(g.recommendedLabel), "A%u", static_cast<unsigned>(idx + 1U));
      if (bCount > 0U) {
        snprintf(g.turnHint, sizeof(g.turnHint), "QUEO TRAI");
      } else {
        g.turnHint[0] = '\0';
      }
    } else if (idx >= 4U && (idx - 4U) < bCount) {
      const uint8_t bIdx = static_cast<uint8_t>(idx - 4U);
      g.isFull = false;
      g.recommendedIdx = idx;
      snprintf(g.recommendedLabel, sizeof(g.recommendedLabel), "B%u", static_cast<unsigned>(bIdx + 1U));
      snprintf(g.turnHint, sizeof(g.turnHint), "DI THANG");
    }
  }

  // If operator/CoreIOT manually forces FULL alert, override guidance to FULL while keeping raw counts
  if (cam != nullptr && cam->pcOnline != 0U && cam->pcFullAlert != 0U) {
    g.isFull = true;
    g.freeCount = 0;
    g.recommendedIdx = 0xFFU;
    snprintf(g.recommendedLabel, sizeof(g.recommendedLabel), "FULL");
    g.turnHint[0] = '\0';
  }

  return g;
}

inline const char *gateStateName(uint8_t st) {
  switch (st) {
    case GATE_IDLE:              return "IDLE";
    case GATE_ENTRY_OPEN:        return "ENTRY_OPEN";
    case GATE_ENTRY_CAR_PASSING: return "ENTRY_PASSING";
    case GATE_EXIT_OPEN:         return "EXIT_OPEN";
    case GATE_EXIT_CAR_PASSING:  return "EXIT_PASSING";
    case GATE_DENIED_FULL:       return "DENIED_FULL";
    case GATE_DENIED_BAD_CARD:   return "DENIED_BAD_CARD";
    case GATE_DENIED_SOC:        return "DENIED_SOC";
    case GATE_DENIED_ENTRY_SOC:  return "DENIED_ENTRY_SOC";
    default:                     return "UNKNOWN";
  }
}

} // namespace ParkingProto
