#include "task_neopixel.h"
#include <Adafruit_NeoPixel.h>

#define NEO_PIN 45
#define LED_COUNT 1

void task_neopixel(void *pvParameters) {
  Adafruit_NeoPixel strip(LED_COUNT, NEO_PIN, NEO_GRB + NEO_KHZ800);
  strip.begin();
  strip.clear();
  strip.show();

  bool blink_on = false;

  while (true) {
    if (sensor_error()) {
      blink_on = !blink_on;
      strip.setPixelColor(0, blink_on ? strip.Color(255, 255, 0)
                                      : strip.Color(0, 0, 0));
      strip.show();
      vTaskDelay(pdMS_TO_TICKS(500));
      continue;
    }
    blink_on = false;

    float t = glob_temperature;
    uint32_t color;
    if (t < 20.0f)      color = strip.Color(0, 0, 255);
    else if (t < 28.0f) color = strip.Color(0, 255, 0);
    else                color = strip.Color(255, 0, 0);

    strip.setPixelColor(0, color);
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}
