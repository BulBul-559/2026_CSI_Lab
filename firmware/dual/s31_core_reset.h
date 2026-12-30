// S31 wired bench only. The application and the original management service
// still own identity, OTA confirmation, rollback and dispatch.
#pragma once
#include "sdkconfig.h"
#if !defined(LAB_S31_CORE_RESET) || !defined(LAB_CSI_IMAGE) || !CONFIG_IDF_TARGET_ESP32S31 || defined(LAB_IQ_SYNC_BENCH)
#error "S31 core reset needs the dedicated wired CSI image"
#endif
#include "driver/uart.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <string.h>

// Called synchronously by the UART task for a successful lab_mode_command.
// Only the service can generate @COMMIT after selecting the new OTA slot.
// On a failed drain the journal stays committed and busy. Do not retry the
// write or restart on some later, unrelated status query.
static bool s31_mode_reply(const char *reply) {
    const int n = (int)strlen(reply);
    if (uart_write_bytes(UART_NUM_0, reply, n) != n) return false;
    if (strncmp(reply, "@COMMIT ", 8)) return true;
    if (uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)) != ESP_OK) return false;
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_rom_software_reset_system();
    return true;
}
