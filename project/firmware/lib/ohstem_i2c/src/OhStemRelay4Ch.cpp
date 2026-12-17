#include "OhStemRelay4Ch.h"

bool OhStemRelay4Ch::begin(TwoWire &wire, uint8_t addr) {
  wire_ = &wire;
  addr_ = addr;
  channelMask_ = 0x00;

  wire_->beginTransmission(addr_);
  connected_ = (wire_->endTransmission() == 0);
  if (!connected_) {
    return false;
  }

  return writeMask(0x00);
}

bool OhStemRelay4Ch::setChannel(uint8_t channel, bool on) {
  if (channel == 0) {
    return setAll(on);
  }
  if (channel > 4) {
    return false;
  }

  uint8_t next = channelMask_;
  const uint8_t bit = static_cast<uint8_t>(1U << (channel - 1U));
  if (on) {
    next |= bit;
  } else {
    next &= static_cast<uint8_t>(~bit);
  }
  return writeMask(next);
}

bool OhStemRelay4Ch::setChannels(uint8_t mask) {
  return writeMask(static_cast<uint8_t>(mask & 0x0F));
}

bool OhStemRelay4Ch::setAll(bool on) {
  return writeMask(on ? 0x0F : 0x00);
}

bool OhStemRelay4Ch::toggleChannel(uint8_t channel) {
  if (channel == 0) {
    return writeMask(static_cast<uint8_t>(channelMask_ ^ 0x0F));
  }
  if (channel > 4) {
    return false;
  }
  return writeMask(static_cast<uint8_t>(channelMask_ ^ (1U << (channel - 1U))));
}

bool OhStemRelay4Ch::getChannel(uint8_t channel) const {
  if (channel == 0) {
    return (channelMask_ & 0x0F) != 0;
  }
  if (channel > 4) {
    return false;
  }
  return ((channelMask_ >> (channel - 1U)) & 0x01U) != 0;
}

bool OhStemRelay4Ch::writeMask(uint8_t mask) {
  if (!wire_) {
    return false;
  }
  const uint8_t targetMask = static_cast<uint8_t>(mask & 0x0F);

  uint8_t err = 4;
  for (uint8_t attempt = 0; attempt < 3U; ++attempt) {
    wire_->beginTransmission(addr_);
    wire_->write(CMD_CHANNEL_CTRL);
    wire_->write(targetMask);
    err = wire_->endTransmission();
    if (err == 0U) {
      channelMask_ = targetMask;
      connected_ = true;
      return true;
    }
    delayMicroseconds(250);
  }
  connected_ = false;
  return false;
}
