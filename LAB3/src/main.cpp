#include <Arduino.h>
#include "task_led_blinky.h"
#include "task_neopixel.h"
#include "temp_humi_monitor.h"

void setup() {
  Serial.begin(115200);
  xTaskCreate(task_led_blinky,   "LED Blinky",    2048, NULL, 2, NULL);
  xTaskCreate(task_neopixel,     "NeoPixel",      4096, NULL, 2, NULL);
  xTaskCreate(temp_humi_monitor, "TEMP and HUMI", 4096, NULL, 2, NULL);
}

void loop() {}
