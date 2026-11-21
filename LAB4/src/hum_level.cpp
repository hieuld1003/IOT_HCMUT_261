#include "hum_level.h"

enum { LV_DRY = 0, LV_OK = 1, LV_HUMID = 2, LV_DANGER = 3 };
static const char *LV_NAME[] = { "dry", "ok", "humid", "danger" };
static int level = LV_OK;
const char *glob_hum_level = "ok";

const char *humLevel(float h)
{
  int target;
  if (h >= H_DANGER) target = LV_DANGER;
  else if (h >= H_HUMID) target = LV_HUMID;
  else if (h >= H_DRY) target = LV_OK;
  else target = LV_DRY;

  if (level == LV_DANGER && target < LV_DANGER && h >= H_DANGER - H_HYST)
    target = LV_DANGER;
  if (level == LV_HUMID && target < LV_HUMID && h >= H_HUMID - H_HYST)
    target = LV_HUMID;
  if (level == LV_DRY && target == LV_OK && h < H_DRY + H_HYST)
    target = LV_DRY;

  if (target != level)
  {
    Serial.printf("[HUM] level %s -> %s (%.1f %%)\n", LV_NAME[level], LV_NAME[target], h);
    level = target;
  }
  return LV_NAME[level];
}

const char *tempLevel(float t)
{
  if (t >= T_DANGER) return "danger";
  if (t >= T_WARNING) return "warning";
  if (t >= T_CAUTION) return "caution";
  return "normal";
}
