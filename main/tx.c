#include "driver/uart.h"
#include "die_temp.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "nvs_flash.h"
#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#define CHANNEL 11
#define MAX_PAYLOAD 240

static const uint8_t broadcast[6] = {255, 255, 255, 255, 255, 255};
static uint8_t payload[MAX_PAYLOAD] = "S31-CSI-1";
static esp_timer_handle_t timer;
static atomic_uint active, in_flight;
static atomic_uint accepted, done, failed, skipped;
static atomic_uint deadline_ms;
static unsigned period_us = 4000;
static unsigned payload_length = MAX_PAYLOAD;
static unsigned rate_mbps = 6;
static bool fixed_rate;

static esp_err_t set_rate(unsigned mbps)
{
    wifi_phy_rate_t speed = WIFI_PHY_RATE_6M;
    if (mbps == 24) speed = WIFI_PHY_RATE_24M;
    if (mbps == 54) speed = WIFI_PHY_RATE_54M;
    esp_now_rate_config_t rate = {.phymode = WIFI_PHY_MODE_11G, .rate = speed};
    return esp_now_set_peer_rate_config(broadcast, &rate);
}

static void sent(const esp_now_send_info_t *info, esp_now_send_status_t status)
{
    (void)info;
    atomic_fetch_add(status == ESP_NOW_SEND_SUCCESS ? &done : &failed, 1);
    atomic_store(&in_flight, false);
}

static void send_tick(void *arg)
{
    (void)arg;
    if (!atomic_load(&active)) {
        return;
    }
    if ((int32_t)(atomic_load(&deadline_ms) - (uint32_t)(esp_timer_get_time() / 1000)) <= 0) {
        atomic_store(&active, false);
        return;
    }
    if (atomic_exchange(&in_flight, true)) {
        atomic_fetch_add(&skipped, 1);
        return;
    }
    uint32_t sequence = atomic_load(&accepted);
    memcpy(payload + 12, &sequence, sizeof(sequence));
    uint32_t stamp = (uint32_t)esp_timer_get_time();
    memcpy(payload + 16, &stamp, sizeof(stamp));
    if (esp_now_send(broadcast, payload, payload_length) == ESP_OK) {
        atomic_fetch_add(&accepted, 1);
    } else {
        atomic_fetch_add(&failed, 1);
        atomic_store(&in_flight, false);
    }
}

static void initialize_radio(void)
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

    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW20));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CHANNEL, WIFI_SECOND_CHAN_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(32));
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_send_cb(sent));
    esp_now_peer_info_t peer = {.channel = CHANNEL, .ifidx = WIFI_IF_STA};
    memcpy(peer.peer_addr, broadcast, sizeof(broadcast));
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    fixed_rate = set_rate(rate_mbps) == ESP_OK;
    const esp_timer_create_args_t timer_config = {
        .callback = send_tick, .name = "iq_probe_tx", .skip_unhandled_events = true,
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_config, &timer));
    ESP_ERROR_CHECK(esp_timer_start_periodic(timer, period_us));
}

static bool configure(unsigned period, unsigned length, unsigned speed)
{
    if (atomic_load(&active) || atomic_load(&in_flight) || period < 125 || period > 100000 ||
        length < 20 || length > MAX_PAYLOAD || (speed != 6 && speed != 24 && speed != 54)) {
        return false;
    }
    if (set_rate(speed) != ESP_OK) {
        return false;
    }
    ESP_ERROR_CHECK(esp_timer_stop(timer));
    period_us = period;
    payload_length = length;
    rate_mbps = speed;
    fixed_rate = true;
    ESP_ERROR_CHECK(esp_timer_start_periodic(timer, period_us));
    return true;
}

static void process_command(const char *line)
{
    unsigned seconds = 0;
    unsigned period, size, speed;
    if (sscanf(line, "TX START %u", &seconds) == 1 && seconds >= 1 && seconds <= 120) {
        atomic_store(&deadline_ms, (uint32_t)(esp_timer_get_time() / 1000) + seconds * 1000);
        atomic_store(&active, true);
    } else if (strcmp(line, "TX STOP") == 0) {
        atomic_store(&active, false);
    } else if (sscanf(line, "TX SET %u %u %u", &period, &size, &speed) == 3) {
        if (!configure(period, size, speed)) {
            const char failure[] = "ERR TX SET requires a stopped sender and supported settings\n";
            uart_write_bytes(UART_NUM_0, failure, sizeof(failure) - 1);
            return;
        }
    } else if (strcmp(line, "TX STATUS") != 0) {
        return;
    }
    char reply[230];
    uint8_t primary = 0;
    wifi_second_chan_t secondary;
    if (esp_wifi_get_channel(&primary, &secondary) != ESP_OK) {
        primary = 0;
    }
    int length = snprintf(reply, sizeof(reply),
        "S31TX channel=%u period_us=%u payload=%u fixed_6m=%u rate_mbps=%u active=%u "
        "accepted=%u done=%u failed=%u skipped=%u mc=%d us=%" PRIu32 "\n",
        primary, period_us, payload_length, fixed_rate && rate_mbps == 6, rate_mbps, atomic_load(&active),
        atomic_load(&accepted), atomic_load(&done), atomic_load(&failed), atomic_load(&skipped),
        die_milli_c(), (uint32_t)esp_timer_get_time());
    uart_write_bytes(UART_NUM_0, reply, length);
}

void app_main(void)
{
    initialize_radio();
    start_temperature();
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 1024, 0, 0, NULL, 0));
    char line[64];
    unsigned position = 0;
    while (true) {
        uint8_t byte;
        if (uart_read_bytes(UART_NUM_0, &byte, 1, portMAX_DELAY) != 1) {
            continue;
        }
        if (byte == '\n') {
            line[position] = '\0';
            process_command(line);
            position = 0;
        } else if (byte != '\r' && position + 1 < sizeof(line)) {
            line[position++] = byte;
        }
    }
}

