#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

#define NEO_PIN 45
#define LED_COUNT 1
#define LED_PIN GPIO_NUM_48

#ifndef LAB_EXERCISE
#define LAB_EXERCISE 5
#endif

static void wait_ms(uint32_t milliseconds) {
  vTaskDelay(pdMS_TO_TICKS(milliseconds));
}

#if LAB_EXERCISE == 1

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    wait_ms(1000);
    digitalWrite(LED_PIN, LOW);
    wait_ms(2000);
  }
}

#elif LAB_EXERCISE == 2

volatile bool led_on = false;

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    led_on = true;
    digitalWrite(LED_PIN, HIGH);
    wait_ms(2000);
    led_on = false;
    digitalWrite(LED_PIN, LOW);
    wait_ms(2000);
  }
}

void task_neo_blinky(void *pvParameters) {
  Adafruit_NeoPixel strip(LED_COUNT, NEO_PIN, NEO_GRB + NEO_KHZ800);
  strip.begin();
  strip.clear();
  strip.show();

  bool displayed_led_on = false;
  while (true) {
    if (displayed_led_on != led_on) {
      displayed_led_on = led_on;
      strip.setPixelColor(0, displayed_led_on
                                  ? strip.Color(255, 0, 0)
                                  : strip.Color(0, 0, 0));
      strip.show();
    }
    wait_ms(10);
  }
}

#elif LAB_EXERCISE == 3

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    wait_ms(1500);
    digitalWrite(LED_PIN, LOW);
    wait_ms(500);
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
    wait_ms(durations[color_index]);
    color_index = (color_index + 1) % 3;
  }
}

#elif LAB_EXERCISE == 4

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    wait_ms(2000);
    digitalWrite(LED_PIN, LOW);
    wait_ms(2000);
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
    wait_ms(3000);
    color_index = (color_index + 1) % 5;
  }
}

#elif LAB_EXERCISE == 5

void task_led_blinky(void *pvParameters) {
  pinMode(LED_PIN, OUTPUT);

  while (true) {
    digitalWrite(LED_PIN, HIGH);
    wait_ms(1000);
    digitalWrite(LED_PIN, LOW);
    wait_ms(1000);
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
    wait_ms(7000);

    strip.setPixelColor(0, strip.Color(255, 255, 0));
    strip.show();
    wait_ms(2000);

    strip.setPixelColor(0, strip.Color(0, 255, 0));
    strip.show();
    wait_ms(5000);
  }
}

#else
#error "LAB_EXERCISE must be between 1 and 5"
#endif

void setup() {
  Serial.begin(115200);

#if LAB_EXERCISE == 1
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
#elif LAB_EXERCISE == 2
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_neo_blinky, "NEO Blinky", 2048, NULL, 1, NULL);
#elif LAB_EXERCISE == 3
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_neo_blinky, "NEO Blinky", 2048, NULL, 1, NULL);
#elif LAB_EXERCISE == 4
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_neo_rainbow, "NEO Rainbow", 2048, NULL, 1, NULL);
#elif LAB_EXERCISE == 5
  xTaskCreate(task_led_blinky, "LED Blinky", 2048, NULL, 1, NULL);
  xTaskCreate(task_traffic_light, "Traffic Light", 2048, NULL, 1, NULL);
#endif
}

void loop() {
}