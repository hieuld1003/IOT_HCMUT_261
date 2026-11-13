#include "global.h"
float glob_temperature = 0;
float glob_humidity = 0;
String ssid = "ESP32-TEAM01";
String password = "12345678";
String wifi_ssid = "";
String wifi_password = "";
bool isWifiConnected = false;
SemaphoreHandle_t xBinarySemaphoreInternet = NULL;
