#ifndef __GLOBAL_H__
#define __GLOBAL_H__

#include <Arduino.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

#ifndef LAB_EXERCISE
#define LAB_EXERCISE 5
#endif

extern float glob_temperature;
extern float glob_humidity;

inline bool sensor_error() {
  return glob_temperature == 0.0f && glob_humidity == 0.0f;
}

#endif
