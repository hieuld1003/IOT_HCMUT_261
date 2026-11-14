#include "global.h"
#include "mainserver.h"
#include "sensor_avg.h"
#include "hum_level.h"

void internet_task(void *pvParameters)
{
  while (1) {
    if (xSemaphoreTake(xBinarySemaphoreInternet, portMAX_DELAY) == pdTRUE) {
      Serial.println("[NET] Internet ready");
    }
  }
}

void sensor_task(void *pvParameters)
{
  while (1) {
    glob_temperature = 28.0 + random(0, 300) / 100.0;
    glob_humidity = 60.0 + random(0, 500) / 100.0;
    addSample(glob_temperature, glob_humidity);
    float t_avg, h_avg;
    if (getAverage(&t_avg, &h_avg)) {
      glob_hum_level = humLevel(h_avg);
      Serial.printf("raw T=%.2f H=%.2f | avg T=%.2f H=%.2f\n",
                    glob_temperature, glob_humidity, t_avg, h_avg);
    }
    vTaskDelay(pdMS_TO_TICKS(2000));
  }
}

void setup()
{
  Serial.begin(115200);
  xBinarySemaphoreInternet = xSemaphoreCreateBinary();
  sensorAvgInit();
  xTaskCreate(main_server_task, "server", 8192, NULL, 2, NULL);
  xTaskCreate(internet_task, "internet", 4096, NULL, 1, NULL);
  xTaskCreate(sensor_task, "sensor", 4096, NULL, 1, NULL);
}

void loop() { vTaskDelay(pdMS_TO_TICKS(1000)); }
