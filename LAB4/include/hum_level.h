#ifndef __HUM_LEVEL_H__
#define __HUM_LEVEL_H__
#include <Arduino.h>
#define H_DRY 30.0f
#define H_HUMID 60.0f
#define H_DANGER 70.0f
#define H_HYST 1.0f
#define T_CAUTION 30.0f
#define T_WARNING 35.0f
#define T_DANGER 40.0f
extern const char *glob_hum_level;
const char *humLevel(float h);
const char *tempLevel(float t);
#endif
