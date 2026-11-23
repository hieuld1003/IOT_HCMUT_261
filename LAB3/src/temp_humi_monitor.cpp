#include "temp_humi_monitor.h"
DHT20 dht20;
LiquidCrystal_I2C lcd(33, 16, 2);

#if LAB_EXERCISE >= 3
static bool sim_error = false;
#endif

#if LAB_EXERCISE >= 4
#define FILTER_SAMPLES 5
#define FILTER_INTERVAL_MS 100
#endif

#if LAB_EXERCISE == 4
#define TEMP_THRESHOLD 0.15f
#define HUMI_THRESHOLD 0.5f
#endif

#if LAB_EXERCISE >= 5
#define EMA_ALPHA 0.3f
#define MIN_VALID_SAMPLES 3
#define TEMP_MIN_VALID -40.0f
#define TEMP_MAX_VALID 85.0f
#define HUMI_MIN_VALID 0.0f
#define HUMI_MAX_VALID 100.0f

static float median(const float *a, int n) {
    float s[FILTER_SAMPLES];
    for (int i = 0; i < n; i++) s[i] = a[i];
    for (int i = 1; i < n; i++) {
        float key = s[i];
        int j = i - 1;
        while (j >= 0 && s[j] > key) {
            s[j + 1] = s[j];
            j--;
        }
        s[j + 1] = key;
    }
    return (n % 2) ? s[n / 2] : (s[n / 2 - 1] + s[n / 2]) / 2.0f;
}
#endif

#if LAB_EXERCISE >= 4
static bool read_once(float &t, float &h) {
    if (dht20.requestData() != 0) return false;
    uint32_t start = millis();
    while (dht20.isMeasuring()) {
        if (millis() - start > 200) return false;
        vTaskDelay(pdMS_TO_TICKS(5));
    }
    if (dht20.readData() < 0) return false;
    if (dht20.convert() != DHT20_OK) return false;
    t = dht20.getTemperature();
    h = dht20.getHumidity();
#if LAB_EXERCISE >= 5
    if (t < TEMP_MIN_VALID || t > TEMP_MAX_VALID) return false;
    if (h < HUMI_MIN_VALID || h > HUMI_MAX_VALID) return false;
#endif
    return true;
}
#endif

void temp_humi_monitor(void *pvParameters) {

    Wire.begin(11, 12);
    Serial.begin(115200);
    dht20.begin();
    lcd.begin();
    lcd.clear();

#if LAB_EXERCISE >= 4
    float filtered_t = 0;
    float filtered_h = 0;
    bool have_value = false;
#endif

    while (1) {
#if LAB_EXERCISE >= 3
        while (Serial.available()) {
            char c = Serial.read();
            if (c == 'e' || c == 'E') {
                sim_error = !sim_error;
                Serial.println(sim_error ? "Simulated sensor error: ON" : "Simulated sensor error: OFF");
            }
        }
#endif

#if LAB_EXERCISE >= 4
        uint32_t cycle_start = millis();
        float t_s[FILTER_SAMPLES];
        float h_s[FILTER_SAMPLES];
        int good = 0;

        for (int i = 0; i < FILTER_SAMPLES; i++) {
            float t, h;
            if (read_once(t, h)) {
                t_s[good] = t;
                h_s[good] = h;
                good++;
            }
            if (i < FILTER_SAMPLES - 1) vTaskDelay(pdMS_TO_TICKS(FILTER_INTERVAL_MS));
        }

#if LAB_EXERCISE >= 5
        if (good >= MIN_VALID_SAMPLES) {
            float t_med = median(t_s, good);
            float h_med = median(h_s, good);
            if (!have_value) {
                filtered_t = t_med;
                filtered_h = h_med;
                have_value = true;
            } else {
                filtered_t += EMA_ALPHA * (t_med - filtered_t);
                filtered_h += EMA_ALPHA * (h_med - filtered_h);
            }
            Serial.printf("Valid: %d  Median T: %.2f  H: %.2f  -> EMA T: %.2f  H: %.2f\n",
                          good, t_med, h_med, filtered_t, filtered_h);
        } else {
            Serial.println("Failed to read from DHT sensor!");
        }
#else
        if (good == FILTER_SAMPLES) {
            float t_sum = 0, h_sum = 0;
            float t_min = t_s[0], t_max = t_s[0], h_min = h_s[0], h_max = h_s[0];
            for (int i = 0; i < good; i++) {
                t_sum += t_s[i];
                h_sum += h_s[i];
                if (t_s[i] < t_min) t_min = t_s[i];
                if (t_s[i] > t_max) t_max = t_s[i];
                if (h_s[i] < h_min) h_min = h_s[i];
                if (h_s[i] > h_max) h_max = h_s[i];
            }
            float t_spread = t_max - t_min;
            float h_spread = h_max - h_min;
            bool accept = !have_value || (t_spread < TEMP_THRESHOLD && h_spread < HUMI_THRESHOLD);
            Serial.printf("Spread T: %.2f  H: %.2f  -> %s\n", t_spread, h_spread, accept ? "accepted" : "rejected");
            if (accept) {
                filtered_t = t_sum / good;
                filtered_h = h_sum / good;
                have_value = true;
            }
        } else {
            Serial.println("Failed to read from DHT sensor!");
        }
#endif

        float temperature = filtered_t;
        float humidity = filtered_h;
#else
        dht20.read();
        float temperature = dht20.getTemperature();
        float humidity = dht20.getHumidity();

        if (isnan(temperature) || isnan(humidity)) {
            Serial.println("Failed to read from DHT sensor!");
            temperature = humidity = -1;
        }
#endif

#if LAB_EXERCISE >= 3
        if (sim_error) {
            temperature = humidity = 0;
        }
#endif

        glob_temperature = temperature;
        glob_humidity = humidity;

        Serial.print("Humidity: ");
        Serial.print(humidity);
        Serial.print("%  Temperature: ");
        Serial.print(temperature);
        Serial.println("°C");

        lcd.setCursor(0, 0);
        lcd.print("Temp: ");
        lcd.print(glob_temperature, 2);
        lcd.print((char)223);
        lcd.print("C   ");
        lcd.setCursor(0, 1);
        lcd.print("Humi: ");
        lcd.print(glob_humidity, 2);
        lcd.print(" %   ");

#if LAB_EXERCISE >= 4
        uint32_t elapsed = millis() - cycle_start;
        vTaskDelay(pdMS_TO_TICKS(elapsed < 5000 ? 5000 - elapsed : 0));
#else
        vTaskDelay(pdMS_TO_TICKS(5000));
#endif
    }
}
