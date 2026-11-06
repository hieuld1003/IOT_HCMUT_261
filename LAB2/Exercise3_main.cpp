#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

#define LED_PIN GPIO_NUM_48
#define NEO_PIN 45
#define LED_COUNT 1

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    vTaskDelay(pdMS_TO_TICKS(1500));
    digitalWrite(LED_PIN, LOW);
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}

void task_neo_blinky(void *pvParameters) {
  Adafruit_NeoPixel strip(LED_COUNT, NEO_PIN, NEO_GRB + NEO_KHZ800);
  const uint32_t colors[] = {
      strip.Color(255, 0, 0),
      strip.Color(0, 255, 0),
      strip.Color(0, 0, 255),
  };
  const uint32_t durations[] = {1000, 2000, 2000};

  strip.begin();
  strip.clear();
  strip.show();

  size_t color_index = 0;
  while (true) {
    strip.setPixelColor(0, colors[color_index]);
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(durations[color_index]));
    color_index = (color_index + 1) % 3;
  }
}

void setup() {
  Serial.begin(115200);
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_neo_blinky, "NEO Blinky", 2048, NULL, 1, NULL);
}

void loop() {
}
