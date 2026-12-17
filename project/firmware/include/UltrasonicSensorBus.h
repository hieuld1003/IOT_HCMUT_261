#pragma once

#include <Arduino.h>
#include <Wire.h>
#include <driver/gpio.h>
#include "esp32-hal-matrix.h"
#include <math.h>
#include <string.h>

/**
 * Shared sequential ultrasonic sensor driver & multi-interface prober
 * (GPIO / SWAPPED GPIO / I2C 0x57 / UART 9600) with median burst filtering
 * and hysteresis-debounced obstacle/car detection.
 */
namespace UltrasonicBus {

constexpr uint8_t kBurstSamples = 3;
constexpr unsigned long kTimeoutUs = 28000UL;
constexpr uint8_t kHcI2cAddr = 0x57;
constexpr uint8_t kHcI2cCmd = 0x01;
constexpr uint8_t kHcUartCmd = 0xA0;
constexpr uint32_t kAsyncMeasureMs = 130;

enum SensorMode : uint8_t {
  MODE_GPIO = 0,
  MODE_I2C = 1,
  MODE_UART = 2
};

struct Slot {
  Slot() = default;
  Slot(uint8_t slotId,
       const char *slotLabel,
       const char *portLbl,
       const char *tLbl,
       const char *eLbl,
       uint8_t defTrig,
       uint8_t defEcho)
      : id(slotId),
        name(slotLabel),
        portLabel(portLbl),
        trigLabel(tLbl),
        echoLabel(eLbl),
        defaultTrigPin(defTrig),
        defaultEchoPin(defEcho),
        activePinA(defTrig),
        activePinB(defEcho) {}

  uint8_t id = 0;
  const char *name = "";
  const char *portLabel = "";
  const char *trigLabel = "";
  const char *echoLabel = "";
  uint8_t defaultTrigPin = 0;
  uint8_t defaultEchoPin = 0;

  uint8_t activePinA = 0;
  uint8_t activePinB = 0;
  SensorMode mode = MODE_GPIO;
  bool pinsSwapped = false;
  const char *trigDiag = "?";
  const char *echoDiag = "?";

  float burstCm[kBurstSamples] = {0};
  uint8_t burstValidCount = 0;

  bool hasLatest = false;
  bool stuckHigh = false;
  float medianCm = 0.0f;
  uint32_t medianUs = 0;
  float jitterCm = 0.0f;
  uint8_t lastValidCount = 0;

  uint32_t okCount = 0;
  uint32_t timeoutCount = 0;
  uint32_t stuckCount = 0;
  float sessionMinCm = 9999.0f;
  float sessionMaxCm = 0.0f;
  double sumCm = 0.0;

  bool occupied = false;
  uint8_t pendingFlipCount = 0;
  uint8_t noEchoStreak = 0;
};

inline void resetPinToCleanGpio(uint8_t pin) {
  pinMatrixOutDetach(pin, false, false);
  gpio_reset_pin(static_cast<gpio_num_t>(pin));
}

inline const char *classifyPinState(uint8_t pin) {
  pinMode(pin, INPUT_PULLDOWN);
  delayMicroseconds(300);
  const int vPd = digitalRead(pin);

  pinMode(pin, INPUT_PULLUP);
  delayMicroseconds(300);
  const int vPu = digitalRead(pin);

  pinMode(pin, INPUT);
  if (vPd == HIGH) {
    return "DRIVEN_HIGH";
  }
  if (vPu == LOW) {
    return "DRIVEN_LOW";
  }
  return "FLOATING";
}

inline bool pingGpioPins(uint8_t trigPin,
                         uint8_t echoPin,
                         float &outCm,
                         uint32_t &outUs,
                         bool &outStuck) {
  const uint32_t waitStart = micros();
  while (digitalRead(echoPin) == HIGH) {
    if ((micros() - waitStart) > 4000UL) {
      outStuck = true;
      return false;
    }
  }
  outStuck = false;

  digitalWrite(trigPin, LOW);
  delayMicroseconds(4);
  digitalWrite(trigPin, HIGH);
  delayMicroseconds(10);
  digitalWrite(trigPin, LOW);

  const unsigned long dur = pulseIn(echoPin, HIGH, kTimeoutUs);
  if (dur == 0) {
    return false;
  }

  outUs = static_cast<uint32_t>(dur);
  outCm = (static_cast<float>(dur) * 0.0343f) * 0.5f;
  return true;
}

inline bool decodeDistanceUmBytes(uint8_t b0, uint8_t b1, uint8_t b2, float &outCm) {
  const uint32_t um = (static_cast<uint32_t>(b0) << 16) |
                      (static_cast<uint32_t>(b1) << 8) |
                      static_cast<uint32_t>(b2);
  const float cm = static_cast<float>(um) / 10000.0f;
  if (cm < 0.2f || cm > 650.0f) {
    return false;
  }
  outCm = cm;
  return true;
}

inline bool beginAndTriggerI2c(uint8_t sdaPin, uint8_t sclPin) {
  Wire1.begin(sdaPin, sclPin, 100000);
  Wire1.setTimeOut(30);
  Wire1.beginTransmission(kHcI2cAddr);
  if (Wire1.endTransmission() != 0) {
    Wire1.end();
    resetPinToCleanGpio(sdaPin);
    resetPinToCleanGpio(sclPin);
    return false;
  }
  Wire1.beginTransmission(kHcI2cAddr);
  Wire1.write(kHcI2cCmd);
  if (Wire1.endTransmission() != 0) {
    Wire1.end();
    resetPinToCleanGpio(sdaPin);
    resetPinToCleanGpio(sclPin);
    return false;
  }
  return true;
}

inline bool readAndEndI2c(uint8_t sdaPin, uint8_t sclPin, float &outCm) {
  bool ok = false;
  if (Wire1.requestFrom(kHcI2cAddr, static_cast<uint8_t>(3)) >= 3) {
    const uint8_t b0 = static_cast<uint8_t>(Wire1.read());
    const uint8_t b1 = static_cast<uint8_t>(Wire1.read());
    const uint8_t b2 = static_cast<uint8_t>(Wire1.read());
    ok = decodeDistanceUmBytes(b0, b1, b2, outCm);
  }
  Wire1.end();
  resetPinToCleanGpio(sdaPin);
  resetPinToCleanGpio(sclPin);
  return ok;
}

inline void beginAndTriggerUart(uint8_t rxPin, uint8_t txPin) {
  Serial1.begin(9600, SERIAL_8N1, rxPin, txPin);
  delay(8);
  while (Serial1.available() > 0) {
    Serial1.read();
  }
  Serial1.write(kHcUartCmd);
}

inline bool readAndEndUart(uint8_t rxPin, uint8_t txPin, float &outCm) {
  bool ok = false;
  if (Serial1.available() >= 3) {
    const uint8_t b0 = static_cast<uint8_t>(Serial1.read());
    const uint8_t b1 = static_cast<uint8_t>(Serial1.read());
    const uint8_t b2 = static_cast<uint8_t>(Serial1.read());
    ok = decodeDistanceUmBytes(b0, b1, b2, outCm);
  }
  Serial1.end();
  resetPinToCleanGpio(rxPin);
  resetPinToCleanGpio(txPin);
  return ok;
}

inline const char *modeName(const Slot &s) {
  if (s.mode == MODE_I2C) {
    return s.pinsSwapped ? "I2C*" : "I2C ";
  }
  if (s.mode == MODE_UART) {
    return s.pinsSwapped ? "UART*" : "UART";
  }
  return s.pinsSwapped ? "SWAP" : "GPIO";
}

inline bool tryGpioDirection(uint8_t trigPin,
                             uint8_t echoPin,
                             float &outCm,
                             bool &anyStuckHigh) {
  resetPinToCleanGpio(trigPin);
  resetPinToCleanGpio(echoPin);
  pinMode(trigPin, OUTPUT);
  pinMode(echoPin, INPUT);
  digitalWrite(trigPin, LOW);
  delay(40);

  anyStuckHigh = false;
  uint32_t us = 0;
  for (int attempt = 0; attempt < 3; ++attempt) {
    bool stuck = false;
    if (pingGpioPins(trigPin, echoPin, outCm, us, stuck)) {
      return true;
    }
    if (stuck) {
      anyStuckHigh = true;
    }
    delay(40);
  }
  return false;
}

inline void probeSlot(Slot &s) {
  resetPinToCleanGpio(s.defaultTrigPin);
  resetPinToCleanGpio(s.defaultEchoPin);
  s.trigDiag = classifyPinState(s.defaultTrigPin);
  s.echoDiag = classifyPinState(s.defaultEchoPin);
  delay(40);

  s.mode = MODE_GPIO;
  s.pinsSwapped = false;
  s.activePinA = s.defaultTrigPin;
  s.activePinB = s.defaultEchoPin;
  s.stuckHigh = false;
  s.burstValidCount = 0;

  const bool anyDrivenHigh =
      (strcmp(s.trigDiag, "DRIVEN_HIGH") == 0) || (strcmp(s.echoDiag, "DRIVEN_HIGH") == 0);
  const bool preferSwappedBySignature =
      (strcmp(s.trigDiag, "DRIVEN_LOW") == 0) && (strcmp(s.echoDiag, "FLOATING") == 0);

  float cm = 0.0f;

  if (!anyDrivenHigh) {
    const uint8_t firstTrig = preferSwappedBySignature ? s.defaultEchoPin : s.defaultTrigPin;
    const uint8_t firstEcho = preferSwappedBySignature ? s.defaultTrigPin : s.defaultEchoPin;
    const char *firstTrigLbl = preferSwappedBySignature ? s.echoLabel : s.trigLabel;
    const char *firstEchoLbl = preferSwappedBySignature ? s.trigLabel : s.echoLabel;

    bool firstStuck = false;
    if (tryGpioDirection(firstTrig, firstEcho, cm, firstStuck)) {
      s.mode = MODE_GPIO;
      s.pinsSwapped = preferSwappedBySignature;
      s.activePinA = firstTrig;
      s.activePinB = firstEcho;
      s.stuckHigh = false;
      Serial.printf("  %s (%s): %s OK (TRIG=%s/GPIO%u ECHO=%s/GPIO%u, test=%.1fcm)\r\n",
                    s.name,
                    s.portLabel,
                    s.pinsSwapped ? "SWAPPED GPIO" : "GPIO",
                    firstTrigLbl,
                    s.activePinA,
                    firstEchoLbl,
                    s.activePinB,
                    cm);
      return;
    }

    const uint8_t secondTrig = preferSwappedBySignature ? s.defaultTrigPin : s.defaultEchoPin;
    const uint8_t secondEcho = preferSwappedBySignature ? s.defaultEchoPin : s.defaultTrigPin;
    const char *secondTrigLbl = preferSwappedBySignature ? s.trigLabel : s.echoLabel;
    const char *secondEchoLbl = preferSwappedBySignature ? s.echoLabel : s.trigLabel;

    bool secondStuck = false;
    if (tryGpioDirection(secondTrig, secondEcho, cm, secondStuck)) {
      s.mode = MODE_GPIO;
      s.pinsSwapped = !preferSwappedBySignature;
      s.activePinA = secondTrig;
      s.activePinB = secondEcho;
      s.stuckHigh = false;
      Serial.printf("  %s (%s): %s OK (TRIG=%s/GPIO%u ECHO=%s/GPIO%u, test=%.1fcm)\r\n",
                    s.name,
                    s.portLabel,
                    s.pinsSwapped ? "SWAPPED GPIO" : "GPIO",
                    secondTrigLbl,
                    s.activePinA,
                    secondEchoLbl,
                    s.activePinB,
                    cm);
      return;
    }

    s.mode = MODE_GPIO;
    s.pinsSwapped = preferSwappedBySignature;
    s.activePinA = firstTrig;
    s.activePinB = firstEcho;
    resetPinToCleanGpio(s.activePinA);
    resetPinToCleanGpio(s.activePinB);
    pinMode(s.activePinA, OUTPUT);
    pinMode(s.activePinB, INPUT);
    digitalWrite(s.activePinA, LOW);
    s.stuckHigh = firstStuck || secondStuck;
    Serial.printf("  %s (%s): %s idle (TRIG:%s=%s | ECHO:%s=%s)\r\n",
                  s.name,
                  s.portLabel,
                  s.pinsSwapped ? "SWAPPED GPIO" : "GPIO",
                  firstTrigLbl,
                  preferSwappedBySignature ? s.echoDiag : s.trigDiag,
                  firstEchoLbl,
                  preferSwappedBySignature ? s.trigDiag : s.echoDiag);
    return;
  }

  const uint8_t pairs[2][2] = {
      {s.defaultEchoPin, s.defaultTrigPin},
      {s.defaultTrigPin, s.defaultEchoPin},
  };
  for (uint8_t p = 0; p < 2; ++p) {
    if (beginAndTriggerI2c(pairs[p][0], pairs[p][1])) {
      delay(kAsyncMeasureMs);
      if (readAndEndI2c(pairs[p][0], pairs[p][1], cm)) {
        s.mode = MODE_I2C;
        s.pinsSwapped = (p == 1);
        s.activePinA = pairs[p][0];
        s.activePinB = pairs[p][1];
        pinMode(s.activePinA, INPUT);
        pinMode(s.activePinB, INPUT);
        Serial.printf("  %s (%s): I2C 0x%02X OK (SDA=GPIO%u SCL=GPIO%u, test=%.1fcm)\r\n",
                      s.name,
                      s.portLabel,
                      kHcI2cAddr,
                      s.activePinA,
                      s.activePinB,
                      cm);
        return;
      }
    }
  }

  for (uint8_t p = 0; p < 2; ++p) {
    beginAndTriggerUart(pairs[p][0], pairs[p][1]);
    delay(kAsyncMeasureMs);
    if (readAndEndUart(pairs[p][0], pairs[p][1], cm)) {
      s.mode = MODE_UART;
      s.pinsSwapped = (p == 1);
      s.activePinA = pairs[p][0];
      s.activePinB = pairs[p][1];
      pinMode(s.activePinA, INPUT);
      pinMode(s.activePinB, INPUT);
      Serial.printf("  %s (%s): UART 9600 OK (RX=GPIO%u TX=GPIO%u, test=%.1fcm)\r\n",
                    s.name,
                    s.portLabel,
                    s.activePinA,
                    s.activePinB,
                    cm);
      return;
    }
  }

  s.mode = MODE_GPIO;
  s.pinsSwapped = false;
  s.activePinA = s.defaultTrigPin;
  s.activePinB = s.defaultEchoPin;
  resetPinToCleanGpio(s.activePinA);
  resetPinToCleanGpio(s.activePinB);
  pinMode(s.activePinA, OUTPUT);
  pinMode(s.activePinB, INPUT);
  digitalWrite(s.activePinA, LOW);
  s.stuckHigh = (strcmp(s.echoDiag, "DRIVEN_HIGH") == 0);
  Serial.printf("  %s (%s): GPIO FAULT (TRIG:%s=%s | ECHO:%s=%s)\r\n",
                s.name,
                s.portLabel,
                s.trigLabel,
                s.trigDiag,
                s.echoLabel,
                s.echoDiag);
}

inline void sortFloatArray(float *arr, uint8_t len) {
  for (uint8_t i = 0; i < len; ++i) {
    for (uint8_t j = i + 1; j < len; ++j) {
      if (arr[j] < arr[i]) {
        const float tmp = arr[i];
        arr[i] = arr[j];
        arr[j] = tmp;
      }
    }
  }
}

inline void finalizeBurstAndOccupancy(Slot &s,
                                      float thresholdCm,
                                      float hysteresisCm,
                                      uint8_t debounceCycles,
                                      bool &outChanged) {
  outChanged = false;
  s.lastValidCount = s.burstValidCount;
  if (s.burstValidCount == 0) {
    s.hasLatest = false;
    if (s.stuckHigh) {
      s.stuckCount++;
      s.noEchoStreak = 0;
      if (s.mode == MODE_GPIO) {
        s.echoDiag = classifyPinState(s.activePinB);
      }
    } else {
      s.timeoutCount++;
      if (s.noEchoStreak < 255U) {
        s.noEchoStreak++;
      }
    }
  } else {
    float sorted[kBurstSamples];
    memcpy(sorted, s.burstCm, sizeof(float) * s.burstValidCount);
    sortFloatArray(sorted, s.burstValidCount);

    s.hasLatest = true;
    s.stuckHigh = false;
    s.noEchoStreak = 0;
    s.medianCm = sorted[s.burstValidCount / 2];
    s.jitterCm = sorted[s.burstValidCount - 1] - sorted[0];
    s.medianUs = static_cast<uint32_t>(lroundf((s.medianCm * 2.0f) / 0.0343f));

    s.okCount++;
    s.sumCm += static_cast<double>(s.medianCm);
    if (s.medianCm < s.sessionMinCm) {
      s.sessionMinCm = s.medianCm;
    }
    if (s.medianCm > s.sessionMaxCm) {
      s.sessionMaxCm = s.medianCm;
    }
  }
  s.burstValidCount = 0;

  if (s.stuckHigh) {
    s.pendingFlipCount = 0;
    return;
  }

  bool rawOccupied = s.occupied;
  if (!s.hasLatest) {
    rawOccupied = s.occupied && (s.noEchoStreak < 2U);
  } else if (!s.occupied) {
    rawOccupied = (s.medianCm <= thresholdCm);
  } else {
    rawOccupied = (s.medianCm <= (thresholdCm + hysteresisCm));
  }

  if (rawOccupied != s.occupied) {
    s.pendingFlipCount++;
    if (s.pendingFlipCount >= debounceCycles) {
      s.occupied = rawOccupied;
      s.pendingFlipCount = 0;
      outChanged = true;
    }
  } else {
    s.pendingFlipCount = 0;
  }
}

inline uint16_t encodeDistMm(const Slot &s) {
  if (s.stuckHigh || !s.hasLatest || s.medianCm < 0.0f) {
    return 0xFFFFU;
  }
  const long mm = lroundf(s.medianCm * 10.0f);
  if (mm < 0) {
    return 0;
  }
  if (mm > 65534L) {
    return 65534U;
  }
  return static_cast<uint16_t>(mm);
}

inline void resetSlotStats(Slot &s) {
  s.okCount = 0;
  s.timeoutCount = 0;
  s.stuckCount = 0;
  s.sessionMinCm = 9999.0f;
  s.sessionMaxCm = 0.0f;
  s.sumCm = 0.0;
  s.noEchoStreak = 0;
}

/**
 * Stateful sequential scanner driving 1..N ultrasonic slots one ping at a time
 * so adjacent bays never acoustically cross-talk.
 */
template <size_t N>
class SequentialScanner {
public:
  SequentialScanner(Slot (&slotArray)[N],
                    uint32_t decayGapMs,
                    float &thresholdRef,
                    float hysteresisCm,
                    uint8_t debounceCycles)
      : slots_(slotArray),
        decayGapMs_(decayGapMs),
        thresholdCm_(thresholdRef),
        hysteresisCm_(hysteresisCm),
        debounceCycles_(debounceCycles) {}

  void probeAll() {
    Wire1.end();
    Serial1.end();
    asyncPending_ = false;
    sampleCursor_ = 0;
    slotCursor_ = 0;
    for (size_t i = 0; i < N; ++i) {
      probeSlot(slots_[i]);
      delay(35);
    }
    lastPingEndMs_ = millis();
  }

  // Advances 1 ping step when ready. Returns true if a full slot cycle just finalized
  // (meaning slots_[slotIndex] has fresh medianCm / occupied / stuckHigh).
  bool step(size_t &outFinalizedIdx, bool &outOccupancyChanged, bool &outFullSweepDone) {
    outFinalizedIdx = slotCursor_;
    outOccupancyChanged = false;
    outFullSweepDone = false;

    const uint32_t now = millis();
    Slot &s = slots_[slotCursor_];

    if (asyncPending_) {
      if ((now - asyncStartMs_) < kAsyncMeasureMs) {
        return false;
      }
      asyncPending_ = false;
      float cm = 0.0f;
      const bool ok = (s.mode == MODE_I2C)
                          ? readAndEndI2c(s.activePinA, s.activePinB, cm)
                          : readAndEndUart(s.activePinA, s.activePinB, cm);
      pinMode(s.activePinA, INPUT);
      pinMode(s.activePinB, INPUT);
      if (ok && s.burstValidCount < kBurstSamples) {
        s.burstCm[s.burstValidCount++] = cm;
      }
      lastPingEndMs_ = millis();
      return finishSample(outFinalizedIdx, outOccupancyChanged, outFullSweepDone);
    }

    if ((now - lastPingEndMs_) < decayGapMs_) {
      return false;
    }

    if (s.mode == MODE_GPIO) {
      float cm = 0.0f;
      uint32_t us = 0;
      bool stuck = false;
      if (pingGpioPins(s.activePinA, s.activePinB, cm, us, stuck)) {
        s.stuckHigh = false;
        if (s.burstValidCount < kBurstSamples) {
          s.burstCm[s.burstValidCount++] = cm;
        }
      } else {
        s.stuckHigh = stuck;
      }
      lastPingEndMs_ = millis();
      return finishSample(outFinalizedIdx, outOccupancyChanged, outFullSweepDone);
    }

    bool started = true;
    if (s.mode == MODE_I2C) {
      started = beginAndTriggerI2c(s.activePinA, s.activePinB);
    } else {
      beginAndTriggerUart(s.activePinA, s.activePinB);
    }
    if (started) {
      asyncPending_ = true;
      asyncStartMs_ = millis();
      return false;
    }

    lastPingEndMs_ = millis();
    return finishSample(outFinalizedIdx, outOccupancyChanged, outFullSweepDone);
  }

  void setSingleSlotFocus(int focusIdx) {
    // -1 scans all slots round-robin; 0..N-1 scans ONLY that slot for faster gate detection
    const int normalized = (focusIdx < 0 || static_cast<size_t>(focusIdx) >= N) ? -1 : focusIdx;
    if (focusIdx_ != normalized) {
      focusIdx_ = normalized;
      asyncPending_ = false;
      sampleCursor_ = 0;
      if (normalized >= 0) {
        slotCursor_ = static_cast<size_t>(normalized);
      } else if (slotCursor_ >= N) {
        slotCursor_ = 0;
      }
      for (size_t i = 0; i < N; ++i) {
        slots_[i].burstValidCount = 0;
      }
    }
  }

private:
  bool finishSample(size_t &outFinalizedIdx, bool &outOccupancyChanged, bool &outFullSweepDone) {
    sampleCursor_++;
    const uint8_t targetSamples = (slots_[slotCursor_].mode == MODE_GPIO) ? kBurstSamples : 1;
    if (sampleCursor_ < targetSamples) {
      return false;
    }
    sampleCursor_ = 0;

    outFinalizedIdx = slotCursor_;
    finalizeBurstAndOccupancy(
        slots_[slotCursor_], thresholdCm_, hysteresisCm_, debounceCycles_, outOccupancyChanged);

    if (focusIdx_ >= 0) {
      slotCursor_ = static_cast<size_t>(focusIdx_);
      outFullSweepDone = true;
      return true;
    }

    slotCursor_++;
    if (slotCursor_ >= N) {
      slotCursor_ = 0;
      outFullSweepDone = true;
    }
    return true;
  }

  Slot (&slots_)[N];
  uint32_t decayGapMs_;
  float &thresholdCm_;
  float hysteresisCm_;
  uint8_t debounceCycles_;
  size_t sampleCursor_ = 0;
  size_t slotCursor_ = 0;
  int focusIdx_ = -1;
  bool asyncPending_ = false;
  uint32_t asyncStartMs_ = 0;
  uint32_t lastPingEndMs_ = 0;
};

} // namespace UltrasonicBus
