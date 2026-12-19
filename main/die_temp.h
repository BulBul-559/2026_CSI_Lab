#pragma once
#include "driver/temperature_sensor.h"

// Only call from the control/output task, outside Wi-Fi callbacks.
static temperature_sensor_handle_t sensor;
static void start_temperature(void)
{
    temperature_sensor_config_t cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
    ESP_ERROR_CHECK(temperature_sensor_install(&cfg, &sensor));
    ESP_ERROR_CHECK(temperature_sensor_enable(sensor));
}

static int die_milli_c(void)
{
    float t;
    if (temperature_sensor_get_celsius(sensor, &t) != ESP_OK) return -999999;
    return (int)(t * 1000);
}
