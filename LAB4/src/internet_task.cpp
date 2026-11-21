#include "internet_task.h"
#include <WiFi.h>
#include <PubSubClient.h>
#include "global.h"
#include "sensor_avg.h"
#include "hum_level.h"
#include "secrets.h"

#define PUBLISH_INTERVAL_MS 10000UL
#define BACKOFF_MIN_MS 1000UL
#define BACKOFF_MAX_MS 30000UL
#define TOPIC_TELEMETRY "v1/devices/me/telemetry"

static WiFiClient net;
static PubSubClient mqtt(net);

static bool brokerConnect()
{
  String id = "LAB4_" + String((uint32_t)ESP.getEfuseMac(), HEX);
  return mqtt.connect(id.c_str(), COREIOT_TOKEN, NULL);
}

static bool sendAlarm(const char *name, float value)
{
  char msg[96];
  snprintf(msg, sizeof(msg), "{\"alarm\":\"%s\",\"alarm_value\":%.2f}", name, value);
  bool ok = mqtt.publish(TOPIC_TELEMETRY, msg);
  Serial.printf("[MQTT] alarm %s %s\n", name, ok ? "sent" : "FAILED");
  return ok;
}

static void runSession()
{
  mqtt.setServer(COREIOT_HOST, COREIOT_PORT);
  mqtt.setSocketTimeout(5);
  unsigned long backoff = BACKOFF_MIN_MS;
  unsigned long next_try = 0;
  unsigned long last_pub = 0;
  bool published_once = false;
  bool temp_alarm = false;
  bool hum_alarm = false;

  while (isWifiConnected)
  {
    if (!mqtt.connected())
    {
      if ((long)(millis() - next_try) >= 0)
      {
        Serial.println("[MQTT] connecting...");
        if (brokerConnect())
        {
          Serial.println("[MQTT] connected");
          backoff = BACKOFF_MIN_MS;
          published_once = false;
        }
        else
        {
          Serial.printf("[MQTT] failed rc=%d, retry in %lu ms\n", mqtt.state(), backoff);
          next_try = millis() + backoff;
          backoff = (backoff * 2 > BACKOFF_MAX_MS) ? BACKOFF_MAX_MS : backoff * 2;
        }
      }
    }
    else
    {
      mqtt.loop();
      float t, h;
      if (getAverage(&t, &h))
      {
        const char *tl = tempLevel(t);
        const char *hl = glob_hum_level;

        if (!published_once || millis() - last_pub >= PUBLISH_INTERVAL_MS)
        {
          char msg[160];
          snprintf(msg, sizeof(msg),
                   "{\"temperature\":%.2f,\"humidity\":%.2f,\"temp_level\":\"%s\",\"hum_level\":\"%s\"}",
                   t, h, tl, hl);
          bool ok = mqtt.publish(TOPIC_TELEMETRY, msg);
          Serial.printf("[MQTT] publish %s: %s\n", ok ? "ok" : "FAILED", msg);
          last_pub = millis();
          published_once = true;
        }

        if (strcmp(tl, "danger") == 0)
        {
          if (!temp_alarm && sendAlarm("temperature_danger", t))
            temp_alarm = true;
        }
        else if (t < T_DANGER - 1.0f)
        {
          temp_alarm = false;
        }

        if (strcmp(hl, "danger") == 0)
        {
          if (!hum_alarm && sendAlarm("humidity_danger", h))
            hum_alarm = true;
        }
        else
        {
          hum_alarm = false;
        }
      }
    }
    vTaskDelay(pdMS_TO_TICKS(200));
  }

  if (mqtt.connected())
    mqtt.disconnect();
  Serial.println("[NET] Wi-Fi lost, MQTT stopped");
}

void internet_task(void *pvParameters)
{
  while (1)
  {
    if (xSemaphoreTake(xBinarySemaphoreInternet, portMAX_DELAY) == pdTRUE)
    {
      Serial.println("[NET] Internet ready");
      runSession();
    }
  }
}
