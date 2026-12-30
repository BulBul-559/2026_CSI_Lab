// Diagnostic app only. No RF, networking, measurement or data path.
#include "sdkconfig.h"
#if !defined(LAB_S31_RESET_BENCH) || !CONFIG_IDF_TARGET_ESP32S31
#error "Explicit S31 reset bench required"
#endif
#include "lab_mode.h"
#include "driver/uart.h"
#include "esp_rom_sys.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <stdio.h>
#include <string.h>

#ifdef LAB_CSI_IMAGE
#ifdef CONFIG_SPIRAM
#error "The source slot must match the CSI application without PSRAM"
#endif
#define SLOT "csi"
#define BAUD 921600
#else
#include "esp_psram.h"
#if !CONFIG_SPIRAM_BOOT_INIT || !CONFIG_SPIRAM_BOOT_HW_INIT || !CONFIG_SPIRAM_MEMTEST || \
    !CONFIG_SPIRAM_MODE_OCT || CONFIG_SPIRAM_SPEED != 250 || !CONFIG_SPIRAM_USE_CAPS_ALLOC || \
    defined(CONFIG_SPIRAM_IGNORE_NOTFOUND)
#error "Keep the S31 IQ boot checks"
#endif
#define SLOT "iq"
#define BAUD 2000000
#endif

static char boot[17], mac[13], build[17];
static unsigned reason, ram;

static bool emit(const char *s) {
    int n=(int)strlen(s);
    return uart_write_bytes(UART_NUM_0,s,n)==n &&
           uart_wait_tx_done(UART_NUM_0,pdMS_TO_TICKS(1000))==ESP_OK;
}

static void process(const char *line) {
    char out[256];
    if (!strcmp(line,"SRESET")) {
        unsigned largest=(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
        snprintf(out,sizeof(out),"@SRESET 1 " SLOT " %s %u %u %u %u CSI-LAB/S31/RESET/1/" SLOT "\n",
                 boot,reason,ram,largest,(unsigned)!lab_mode_reserved());
        emit(out);
        return;
    }
#ifdef LAB_CSI_IMAGE
    if (!strcmp(line,"INFO")) {
        // CSI v3 inventory envelope only. No bands, modes or cache slots.
        snprintf(out,sizeof(out),
                 "@CAP 1 2 %s 0.6.0 %s %s %llu %u 0 0 4 0 0 usb %u|S31_RESET_ONLY\n"
                 "@LAB 2 0 0 0 0 0 0 0 0\n",
                 mac,build,boot,(unsigned long long)(esp_timer_get_time()/1000),
                 (unsigned)esp_reset_reason(),(unsigned)!lab_mode_reserved());
        emit(out);
        return;
    }
#endif
    if (!lab_mode_command(line,true,out,sizeof(out))) {
        emit("@ERR RESET_ONLY\n");
        return;
    }
    if (!emit(out)) return; // Never trigger a reset on a failed UART write.
    if (strncmp(out,"@COMMIT ",8)) return;
#ifdef LAB_CSI_IMAGE
    // The mode service has persisted the journal and selected OTA_1. No
    // pending request or timed reset can enter this path without a COMMIT.
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_rom_software_reset_system();
#else
    lab_mode_sent();
#endif
}

void app_main(void) {
    reason=(unsigned)esp_rom_get_reset_reason(0);
#ifndef LAB_CSI_IMAGE
    ram=(unsigned)esp_psram_get_size();
    ESP_ERROR_CHECK(esp_psram_is_initialized() && ram &&
        heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT)>=2u*8257536u
        ? ESP_OK : ESP_FAIL);
#endif
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0,2048,0,0,NULL,0));
    ESP_ERROR_CHECK(uart_set_baudrate(UART_NUM_0,BAUD));
    lab_mode_init();
    char line[256];
    ESP_ERROR_CHECK(lab_mode_command("MINFO",true,line,sizeof(line)) &&
                    !strncmp(line,"@MODE 1 ",8) && strlen(line)>=57 ? ESP_OK : ESP_FAIL);
    memcpy(mac,line+8,12);
    memcpy(boot,line+21,16);
    memcpy(build,line+38+sizeof(SLOT),16);
    bool discard=false;
    size_t n=0;
    for (;;) {
        uint8_t ch;
        if (uart_read_bytes(UART_NUM_0,&ch,1,portMAX_DELAY)!=1) continue;
        if (ch=='\n') {
            line[n]=0;
            if (discard) emit("@ERR ARG\n");
            else if (n) process(line);
            discard=false;
            n=0;
        } else if (ch<32 || ch>126 || n>=sizeof(line)-1) discard=true;
        else if (!discard) line[n++]=(char)ch;
    }
}
