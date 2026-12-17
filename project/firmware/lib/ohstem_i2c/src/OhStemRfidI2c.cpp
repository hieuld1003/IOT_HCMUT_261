#include "OhStemRfidI2c.h"
#include <stdio.h>
#include <string.h>

namespace {
constexpr uint8_t REG_COMMAND = 0x01;
constexpr uint8_t REG_COM_I_EN = 0x02;
constexpr uint8_t REG_DIV_I_EN = 0x03;
constexpr uint8_t REG_COM_IRQ = 0x04;
constexpr uint8_t REG_DIV_IRQ = 0x05;
constexpr uint8_t REG_ERROR = 0x06;
constexpr uint8_t REG_STATUS_2 = 0x08;
constexpr uint8_t REG_FIFO_DATA = 0x09;
constexpr uint8_t REG_FIFO_LEVEL = 0x0A;
constexpr uint8_t REG_CONTROL = 0x0C;
constexpr uint8_t REG_BIT_FRAMING = 0x0D;
constexpr uint8_t REG_MODE = 0x11;
constexpr uint8_t REG_TX_CONTROL = 0x14;
constexpr uint8_t REG_TX_ASK = 0x15;
constexpr uint8_t REG_CRC_RESULT_MSB = 0x21;
constexpr uint8_t REG_CRC_RESULT_LSB = 0x22;
constexpr uint8_t REG_T_MODE = 0x2A;
constexpr uint8_t REG_T_PRESCALER = 0x2B;
constexpr uint8_t REG_T_RELOAD_HI = 0x2C;
constexpr uint8_t REG_T_RELOAD_LO = 0x2D;
constexpr uint8_t REG_VERSION = 0x37;

constexpr uint8_t CMD_IDLE = 0x00;
constexpr uint8_t CMD_CALC_CRC = 0x03;
constexpr uint8_t CMD_TRANSCEIVE = 0x0C;
constexpr uint8_t CMD_MF_AUTHENT = 0x0E;
constexpr uint8_t CMD_SOFT_RESET = 0x0F;

constexpr uint8_t TAG_CMD_REQIDL = 0x26;
constexpr uint8_t TAG_CMD_ANTCOL1 = 0x93;
constexpr uint8_t TAG_CMD_ANTCOL2 = 0x95;
constexpr uint8_t TAG_CMD_ANTCOL3 = 0x97;

constexpr uint32_t TOCARD_TIMEOUT_MS = 45;
constexpr uint32_t CRC_TIMEOUT_MS = 20;
} // namespace

bool OhStemRfidI2c::begin(TwoWire &wire, uint8_t preferredAddr) {
  wire_ = &wire;
  connected_ = false;
  lastPollHadTag_ = false;
  version_ = 0;

  const uint8_t candidates[] = {preferredAddr, 0x2C, 0x2D, 0x2E, 0x2F, 0x28};
  for (uint8_t cand : candidates) {
    if (probeAddress(cand)) {
      addr_ = cand;
      connected_ = true;
      break;
    }
  }

  if (!connected_) {
    return false;
  }

  initChip();
  bool verOk = false;
  version_ = readReg(REG_VERSION, &verOk);
  if (!verOk) {
    connected_ = false;
    return false;
  }
  return true;
}

bool OhStemRfidI2c::probeAddress(uint8_t addr) {
  wire_->beginTransmission(addr);
  return wire_->endTransmission() == 0;
}

void OhStemRfidI2c::initChip() {
  reset();
  delay(50);
  writeReg(REG_T_MODE, 0x80);
  writeReg(REG_T_PRESCALER, 0xA9);
  writeReg(REG_T_RELOAD_HI, 0x03);
  writeReg(REG_T_RELOAD_LO, 0xE8);
  writeReg(REG_TX_ASK, 0x40);
  writeReg(REG_MODE, 0x3D);
  writeReg(REG_DIV_I_EN, 0x80);
  writeReg(REG_COM_I_EN, 0x20);
  antennaOn();
}

void OhStemRfidI2c::reset() {
  writeReg(REG_COMMAND, CMD_SOFT_RESET);
}

void OhStemRfidI2c::antennaOn() {
  setFlags(REG_TX_CONTROL, 0x83);
}

void OhStemRfidI2c::antennaOff() {
  clearFlags(REG_TX_CONTROL, 0x03);
}

bool OhStemRfidI2c::writeReg(uint8_t reg, uint8_t val) {
  if (!wire_) {
    return false;
  }
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  wire_->write(val);
  return wire_->endTransmission() == 0;
}

bool OhStemRfidI2c::writeFifo(const uint8_t *data, size_t len) {
  if (!wire_) {
    return false;
  }
  wire_->beginTransmission(addr_);
  wire_->write(REG_FIFO_DATA);
  if (len > 0) {
    wire_->write(data, len);
  }
  return wire_->endTransmission() == 0;
}

uint8_t OhStemRfidI2c::readReg(uint8_t reg, bool *ok) {
  if (!wire_) {
    if (ok) {
      *ok = false;
    }
    return 0;
  }
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  if (wire_->endTransmission(false) != 0) {
    if (ok) {
      *ok = false;
    }
    return 0;
  }
  if (wire_->requestFrom(addr_, static_cast<uint8_t>(1)) != 1) {
    if (ok) {
      *ok = false;
    }
    return 0;
  }
  if (ok) {
    *ok = true;
  }
  return static_cast<uint8_t>(wire_->read());
}

void OhStemRfidI2c::setFlags(uint8_t reg, uint8_t mask) {
  const uint8_t cur = readReg(reg);
  writeReg(reg, static_cast<uint8_t>(cur | mask));
}

void OhStemRfidI2c::clearFlags(uint8_t reg, uint8_t mask) {
  const uint8_t cur = readReg(reg);
  writeReg(reg, static_cast<uint8_t>(cur & static_cast<uint8_t>(~mask)));
}

OhStemRfidI2c::Status OhStemRfidI2c::toCard(uint8_t cmd,
                                             const uint8_t *send,
                                             size_t sendLen,
                                             uint8_t *recv,
                                             size_t *recvLen,
                                             uint16_t *validBits) {
  if (recvLen) {
    *recvLen = 0;
  }
  if (validBits) {
    *validBits = 0;
  }

  uint8_t irqEn = 0;
  uint8_t waitIrq = 0;
  if (cmd == CMD_MF_AUTHENT) {
    irqEn = 0x12;
    waitIrq = 0x10;
  } else if (cmd == CMD_TRANSCEIVE) {
    irqEn = 0x77;
    waitIrq = 0x30;
  }

  writeReg(REG_COMMAND, CMD_IDLE);
  writeReg(REG_COM_IRQ, 0x7F);
  setFlags(REG_FIFO_LEVEL, 0x80);
  writeFifo(send, sendLen);
  writeReg(REG_COMMAND, cmd);
  if (cmd == CMD_TRANSCEIVE) {
    setFlags(REG_BIT_FRAMING, 0x80);
  }

  uint8_t irq = 0;
  bool timedOut = true;
  const uint32_t startMs = millis();
  while ((millis() - startMs) < TOCARD_TIMEOUT_MS) {
    bool readOk = false;
    irq = readReg(REG_COM_IRQ, &readOk);
    if (!readOk) {
      connected_ = false;
      clearFlags(REG_BIT_FRAMING, 0x80);
      return STATUS_ERR;
    }
    if ((irq & waitIrq) || (irq & 0x01U)) {
      timedOut = false;
      break;
    }
    delayMicroseconds(200);
  }

  clearFlags(REG_BIT_FRAMING, 0x80);
  if (timedOut) {
    return STATUS_ERR;
  }

  if ((readReg(REG_ERROR) & 0x1BU) != 0x00U) {
    return STATUS_ERR;
  }

  if (irq & irqEn & 0x01U) {
    return STATUS_NO_TAG;
  }

  if (cmd == CMD_TRANSCEIVE && recv && recvLen) {
    uint8_t fifoCount = readReg(REG_FIFO_LEVEL);
    const uint8_t lbits = static_cast<uint8_t>(readReg(REG_CONTROL) & 0x07U);
    if (validBits) {
      *validBits = (lbits != 0U)
                       ? static_cast<uint16_t>((fifoCount > 0 ? fifoCount - 1 : 0) * 8U + lbits)
                       : static_cast<uint16_t>(fifoCount * 8U);
    }
    if (fifoCount == 0U) {
      fifoCount = 1U;
    } else if (fifoCount > 16U) {
      fifoCount = 16U;
    }
    for (uint8_t i = 0; i < fifoCount; ++i) {
      recv[i] = readReg(REG_FIFO_DATA);
    }
    *recvLen = fifoCount;
  }

  return STATUS_OK;
}

void OhStemRfidI2c::calcCrc(const uint8_t *data, size_t len, uint8_t outCrc[2]) {
  writeReg(REG_COMMAND, CMD_IDLE);
  clearFlags(REG_DIV_IRQ, 0x04);
  setFlags(REG_FIFO_LEVEL, 0x80);
  writeFifo(data, len);
  writeReg(REG_COMMAND, CMD_CALC_CRC);

  const uint32_t startMs = millis();
  while ((millis() - startMs) < CRC_TIMEOUT_MS) {
    if (readReg(REG_DIV_IRQ) & 0x04U) {
      break;
    }
    delayMicroseconds(100);
  }
  writeReg(REG_COMMAND, CMD_IDLE);
  outCrc[0] = readReg(REG_CRC_RESULT_LSB);
  outCrc[1] = readReg(REG_CRC_RESULT_MSB);
}

OhStemRfidI2c::Status OhStemRfidI2c::request(uint8_t mode, uint16_t *atqaBits) {
  writeReg(REG_BIT_FRAMING, 0x07);
  uint8_t recv[16] = {0};
  size_t recvLen = 0;
  uint16_t bits = 0;
  Status stat = toCard(CMD_TRANSCEIVE, &mode, 1, recv, &recvLen, &bits);
  if (atqaBits) {
    *atqaBits = bits;
  }
  if (stat != STATUS_OK || bits != 0x10U) {
    return STATUS_ERR;
  }
  return STATUS_OK;
}

OhStemRfidI2c::Status OhStemRfidI2c::anticoll(uint8_t anticolCmd, uint8_t outUid5[5]) {
  const uint8_t cmd[2] = {anticolCmd, 0x20};
  uint8_t recv[16] = {0};
  size_t recvLen = 0;
  uint16_t bits = 0;

  writeReg(REG_BIT_FRAMING, 0x00);
  Status stat = toCard(CMD_TRANSCEIVE, cmd, sizeof(cmd), recv, &recvLen, &bits);
  if (stat != STATUS_OK || recvLen != 5U) {
    return STATUS_ERR;
  }

  uint8_t check = 0;
  for (int i = 0; i < 4; ++i) {
    check ^= recv[i];
  }
  if (check != recv[4]) {
    return STATUS_ERR;
  }

  memcpy(outUid5, recv, 5);
  return STATUS_OK;
}

bool OhStemRfidI2c::selectTag(const uint8_t uid5[5], uint8_t anticolCmd) {
  uint8_t buf[9] = {0};
  buf[0] = anticolCmd;
  buf[1] = 0x70;
  memcpy(&buf[2], uid5, 5);
  calcCrc(buf, 7, &buf[7]);

  uint8_t back[16] = {0};
  size_t backLen = 0;
  uint16_t backBits = 0;
  const Status stat = toCard(CMD_TRANSCEIVE, buf, sizeof(buf), back, &backLen, &backBits);
  return (stat == STATUS_OK) && (backBits == 0x18U);
}

bool OhStemRfidI2c::detectTag() {
  uint16_t atqa = 0;
  return request(TAG_CMD_REQIDL, &atqa) == STATUS_OK;
}

OhStemRfidI2c::TagInfo OhStemRfidI2c::readTagID() {
  TagInfo info;
  if (!connected_) {
    return info;
  }

  bool present = detectTag();
  if (!present && lastPollHadTag_) {
    present = detectTag();
  }
  if (!present) {
    lastPollHadTag_ = false;
    return info;
  }

  uint8_t uid5[5] = {0};
  uint8_t rawUid[10] = {0};
  uint8_t rawLen = 0;

  if (anticoll(TAG_CMD_ANTCOL1, uid5) != STATUS_OK || !selectTag(uid5, TAG_CMD_ANTCOL1)) {
    lastPollHadTag_ = false;
    return info;
  }

  if (uid5[0] == 0x88U) {
    memcpy(&rawUid[rawLen], &uid5[1], 3);
    rawLen += 3;

    if (anticoll(TAG_CMD_ANTCOL2, uid5) != STATUS_OK || !selectTag(uid5, TAG_CMD_ANTCOL2)) {
      lastPollHadTag_ = false;
      return info;
    }

    if (uid5[0] == 0x88U) {
      memcpy(&rawUid[rawLen], &uid5[1], 3);
      rawLen += 3;
      if (anticoll(TAG_CMD_ANTCOL3, uid5) != STATUS_OK || !selectTag(uid5, TAG_CMD_ANTCOL3)) {
        lastPollHadTag_ = false;
        return info;
      }
      memcpy(&rawUid[rawLen], &uid5[0], 4);
      rawLen += 4;
    } else {
      memcpy(&rawUid[rawLen], &uid5[0], 4);
      rawLen += 4;
    }
  } else {
    memcpy(&rawUid[rawLen], &uid5[0], 4);
    rawLen += 4;
  }

  info.success = true;
  info.uidLength = rawLen;
  memcpy(info.uid, rawUid, rawLen);
  info.type = (rawLen == 4U) ? "classic" : "ntag";

  info.dec32 = 0;
  const uint8_t decBytes = (rawLen >= 4U) ? 4U : rawLen;
  for (uint8_t i = 0; i < decBytes; ++i) {
    info.dec32 = (info.dec32 << 8) | rawUid[i];
  }

  char *colonPtr = info.uidColon;
  char *plainPtr = info.uidPlain;
  for (uint8_t i = 0; i < rawLen; ++i) {
    if (i > 0) {
      *colonPtr++ = ':';
    }
    snprintf(colonPtr, 3, "%02X", rawUid[i]);
    colonPtr += 2;
    snprintf(plainPtr, 3, "%02X", rawUid[i]);
    plainPtr += 2;
  }
  *colonPtr = '\0';
  *plainPtr = '\0';

  lastPollHadTag_ = true;
  return info;
}
