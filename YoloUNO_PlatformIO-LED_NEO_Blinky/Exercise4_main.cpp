#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

#define LED_PIN GPIO_NUM_48
#define NEO_PIN 45
#define LED_COUNT 1

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    vTaskDelay(pdMS_TO_TICKS(2000));
    digitalWrite(LED_PIN, LOW);
    vTaskDelay(pdMS_TO_TICKS(2000));
  }
}

void task_neo_rainbow(void *pvParameters) {
  Adafruit_NeoPixel strip(LED_COUNT, NEO_PIN, NEO_GRB + NEO_KHZ800);
  const uint32_t colors[] = {
      strip.Color(255, 0, 0),
      strip.Color(255, 255, 0),
      strip.Color(0, 255, 0),
      strip.Color(0, 255, 255),
      strip.Color(0, 0, 255),
  };

  strip.begin();
  strip.clear();
  strip.show();

  size_t color_index = 0;
  while (true) {
    strip.setPixelColor(0, colors[color_index]);
    strip.show();
    vTaskDelay(pdMS_TO_TICKS(3000));
    color_index = (color_index + 1) % 5;
  }
}

void setup() {
  Serial.begin(115200);
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_neo_rainbow, "NEO Rainbow", 2048, NULL, 1, NULL);
}

void loop() {
}
