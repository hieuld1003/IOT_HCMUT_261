#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

#define LED_PIN GPIO_NUM_48
#define NEO_PIN 45
#define LED_COUNT 1

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    vTaskDelay(pdMS_TO_TICKS(1000));
    digitalWrite(LED_PIN, LOW);
    vTaskDelay(pdMS_TO_TICKS(1000));
  }
}

void task_traffic_light(void *pvParameters) {
  Adafruit_NeoPixel strip(LED_COUNT, NEO_PIN, NEO_GRB + NEO_KHZ800);
  strip.begin();
  strip.clear();
  strip.show();

  while (true) {
    strip.setPixelColor(0, strip.Color(255, 0, 0));
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(7000));

    strip.setPixelColor(0, strip.Color(255, 255, 0));
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(2000));

    strip.setPixelColor(0, strip.Color(0, 255, 0));
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(5000));
  }
}

void setup() {
  Serial.begin(115200);
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_traffic_light, "Traffic Light", 2048, NULL, 1, NULL);
}

void loop() {
}
