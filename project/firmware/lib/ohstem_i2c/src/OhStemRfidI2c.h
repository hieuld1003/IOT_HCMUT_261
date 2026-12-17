#pragma once

#include <Arduino.h>
#include <Wire.h>

class OhStemRfidI2c {
public:
  static constexpr uint8_t DEFAULT_ADDR = 0x2C;

  enum Status : uint8_t {
    STATUS_OK = 1,
    STATUS_NO_TAG = 2,
    STATUS_ERR = 3
  };

  struct TagInfo {
    bool success = false;
    uint8_t uidLength = 0;
    uint8_t uid[10] = {0};
    uint32_t dec32 = 0;
    char uidColon[32] = {0};
    char uidPlain[24] = {0};
    const char *type = "";
  };

  OhStemRfidI2c() = default;

  bool begin(TwoWire &wire = Wire, uint8_t preferredAddr = DEFAULT_ADDR);
  TagInfo readTagID();

  void reset();
  void antennaOn();
  void antennaOff();

  bool isConnected() const { return connected_; }
  uint8_t address() const { return addr_; }
  uint8_t chipVersion() const { return version_; }

private:
  bool probeAddress(uint8_t addr);
  void initChip();

  bool writeReg(uint8_t reg, uint8_t val);
  bool writeFifo(const uint8_t *data, size_t len);
  uint8_t readReg(uint8_t reg, bool *ok = nullptr);
  void setFlags(uint8_t reg, uint8_t mask);
  void clearFlags(uint8_t reg, uint8_t mask);

  Status toCard(uint8_t cmd,
                const uint8_t *send,
                size_t sendLen,
                uint8_t *recv,
                size_t *recvLen,
                uint16_t *validBits);
  void calcCrc(const uint8_t *data, size_t len, uint8_t outCrc[2]);
  Status request(uint8_t mode, uint16_t *atqaBits);
  Status anticoll(uint8_t anticolCmd, uint8_t outUid5[5]);
  bool selectTag(const uint8_t uid5[5], uint8_t anticolCmd);
  bool detectTag();

  TwoWire *wire_ = nullptr;
  uint8_t addr_ = DEFAULT_ADDR;
  uint8_t version_ = 0;
  bool connected_ = false;
  bool lastPollHadTag_ = false;
};
