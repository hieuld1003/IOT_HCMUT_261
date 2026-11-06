#include <Arduino.h>

#define LED_PIN GPIO_NUM_48

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    vTaskDelay(pdMS_TO_TICKS(1000));
    digitalWrite(LED_PIN, LOW);
    vTaskDelay(pdMS_TO_TICKS(2000));
  }
}

void setup() {
  Serial.begin(115200);
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
}

void loop() {
}
