#include "task_led_blinky.h"

#define LED_PIN GPIO_NUM_48

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);
  bool led_on = false;
  uint32_t last_toggle = millis();

  while (true) {
    uint32_t interval_ms = 1000;

    if (millis() - last_toggle >= interval_ms) {
      led_on = !led_on;
      last_toggle = millis();
    }
    digitalWrite(LED_PIN, led_on ? HIGH : LOW);
    vTaskDelay(pdMS_TO_TICKS(50));
  }
}
