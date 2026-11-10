#include "task_led_blinky.h"

#define LED_PIN GPIO_NUM_48

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);
  bool led_on = false;
  uint32_t last_toggle = millis();

  while (true) {
#if LAB_EXERCISE >= 3
    if (sensor_error()) {
      led_on = true;
      digitalWrite(LED_PIN, HIGH);
      last_toggle = millis();
      vTaskDelay(pdMS_TO_TICKS(50));
      continue;
    }
#endif

#if LAB_EXERCISE >= 2
    float h = glob_humidity;
    uint32_t interval_ms;
    if (h < 40.0f)       interval_ms = 2000;
    else if (h <= 60.0f) interval_ms = 1000;
    else                 interval_ms = 500;
#else
    uint32_t interval_ms = 1000;
#endif

    if (millis() - last_toggle >= interval_ms) {
      led_on = !led_on;
      last_toggle = millis();
    }
    digitalWrite(LED_PIN, led_on ? HIGH : LOW);
    vTaskDelay(pdMS_TO_TICKS(50));
  }
}
