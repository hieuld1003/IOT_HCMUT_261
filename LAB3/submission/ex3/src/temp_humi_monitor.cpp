#include "temp_humi_monitor.h"
DHT20 dht20;
LiquidCrystal_I2C lcd(33, 16, 2);

static bool sim_error = false;

void temp_humi_monitor(void *pvParameters) {
    Wire.begin(11, 12);
    Serial.begin(115200);
    dht20.begin();
    lcd.begin();
    lcd.clear();

    while (1) {
        while (Serial.available()) {
            char c = Serial.read();
            if (c == 'e' || c == 'E') {
                sim_error = !sim_error;
                Serial.println(sim_error ? "Simulated sensor error: ON" : "Simulated sensor error: OFF");
            }
        }

        dht20.read();
        float temperature = dht20.getTemperature();
        float humidity = dht20.getHumidity();

        if (isnan(temperature) || isnan(humidity)) {
            Serial.println("Failed to read from DHT sensor!");
            temperature = humidity = -1;
        }

        if (sim_error) {
            temperature = humidity = 0;
        }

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

        vTaskDelay(5000);
    }
}
