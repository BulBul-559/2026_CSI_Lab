#include "driver/uart.h"
#include "die_temp.h"
#include "driver/usb_serial_jtag.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_rom_crc.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#define CHANNEL 11
static const uint8_t sender[] = {0x1c, 0x29, 0x04, 0xd1, 0xfe, 0xb0};
static const uint8_t native_board[] = {0x10,0xbd,0xa3,0xdf,0x2d,0x8c};
static QueueHandle_t samples;
static atomic_uint dropped, seen, unmatched, unsupported;
static bool native;

typedef struct __attribute__((packed)) {
    char magic[4];
    uint32_t seq, tx_us, rx_us, drops;
    int8_t rssi;
    uint8_t invalid;
    int8_t tones[106];
    uint32_t crc;
} sample_t;
_Static_assert(sizeof(sample_t) == 132, "dual CSI wire layout");

static void csi_received(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || memcmp(info->mac, sender, 6) ||
        info->rx_ctrl.channel != CHANNEL) return;
    atomic_fetch_add(&seen, 1);
    if (info->len != 106 && info->len != 108) {
        atomic_fetch_add(&unsupported, 1);
        return;
    }
    // Locate our ESP-NOW probe inside the vendor action frame, without
    // relying on a particular SDK's offset for the vendor element.
    const uint8_t *body = info->payload;
    int n = info->payload_len;
    int i = 0;
    if (body) {
        for (; i + 20 <= n && i <= 64; i++)
            if (!memcmp(body + i, "S31-CSI-1", 9)) break;
    }
    if (!body || i + 20 > n || i > 64) {
        atomic_fetch_add(&unmatched, 1);
        return;
    }
    sample_t s = {.magic = {'D','C','S','1'}, .rx_us = info->rx_ctrl.timestamp,
                  .rssi = info->rx_ctrl.rssi, .invalid = info->first_word_invalid};
    memcpy(&s.seq, body + i + 12, 4);
    memcpy(&s.tx_us, body + i + 16, 4);
    memcpy(s.tones, info->buf, sizeof(s.tones));
    if (xQueueSend(samples, &s, 0) != pdTRUE) atomic_fetch_add(&dropped, 1);
}

static void output(const void *data, unsigned len)
{
    int written = native ? usb_serial_jtag_write_bytes(data, len, pdMS_TO_TICKS(20))
                         : uart_write_bytes(UART_NUM_0, data, len);
    if (written != len) atomic_fetch_add(&dropped, 1);
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_country_code("CN", false));
    ESP_ERROR_CHECK(esp_wifi_start());
    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, mac));
    native = !memcmp(mac, native_board, 6);
    if (native) {
        usb_serial_jtag_driver_config_t serial = {.rx_buffer_size = 256, .tx_buffer_size = 16384};
        ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&serial));
    } else {
        const uart_config_t uart = {.baud_rate = 4000000, .data_bits = UART_DATA_8_BITS,
            .parity = UART_PARITY_DISABLE, .stop_bits = UART_STOP_BITS_1,
            .flow_ctrl = UART_HW_FLOWCTRL_DISABLE, .source_clk = UART_SCLK_DEFAULT};
        ESP_ERROR_CHECK(uart_param_config(UART_NUM_0, &uart));
        ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0, 11, 12, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
        ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 512, 16384, 0, NULL, 0));
    }
    samples = xQueueCreate(128, sizeof(sample_t));
    ESP_ERROR_CHECK(samples ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(esp_wifi_set_band_mode(WIFI_BAND_MODE_2G_ONLY));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CHANNEL, WIFI_SECOND_CHAN_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW20));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    wifi_csi_config_t config = {.enable = 1, .acquire_csi_legacy = 1,
        .acquire_csi_force_lltf = 1, .acquire_csi_ht20 = 1, .lltf_bit_mode = 1};
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_received, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&config));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
    start_temperature();
    uint32_t last_tx = 0;
    int64_t next_status = 0;
    for (;;) {
        sample_t s;
        if (xQueueReceive(samples, &s, pdMS_TO_TICKS(20)) == pdTRUE) {
            s.drops = atomic_load(&dropped);
            last_tx = s.tx_us;
            s.crc = esp_rom_crc32_le(0, (const uint8_t *)&s, sizeof(s)-4);
            output(&s, sizeof(s));
        }
        int64_t now = esp_timer_get_time();
        if (now >= next_status) {
            char status[150];
            int n = snprintf(status, sizeof(status),
                "DUALRX id=%d ch=%d seen=%u unmatched=%u unsupported=%u dropped=%u mc=%d us=%lu\n",
                native ? 1 : 2, CHANNEL, atomic_load(&seen), atomic_load(&unmatched),
                atomic_load(&unsupported), atomic_load(&dropped), die_milli_c(), (unsigned long)last_tx);
            output(status, n);
            next_status = now + 250000;
        }
    }
}
