#pragma once

#include <Arduino.h>
#include <Wire.h>

class OhStemRelay4Ch {
public:
  static constexpr uint8_t DEFAULT_ADDR = 0x11;
  static constexpr uint8_t CMD_CHANNEL_CTRL = 0x10;
  static constexpr uint8_t CMD_SAVE_I2C_ADDR = 0x11;

  OhStemRelay4Ch() = default;

  bool begin(TwoWire &wire = Wire, uint8_t addr = DEFAULT_ADDR);
  bool setChannel(uint8_t channel, bool on);
  bool setChannels(uint8_t mask);
  bool setAll(bool on);
  bool toggleChannel(uint8_t channel);

  bool getChannel(uint8_t channel) const;
  uint8_t mask() const { return channelMask_; }
  uint8_t address() const { return addr_; }
  bool isConnected() const { return connected_; }

private:
  bool writeMask(uint8_t mask);

  TwoWire *wire_ = nullptr;
  uint8_t addr_ = DEFAULT_ADDR;
  uint8_t channelMask_ = 0x00;
  bool connected_ = false;
};
