#pragma once
#include "esp_app_desc.h"
#include "esp_random.h"
#include "esp_system.h"

// The @LAB trailer stays unchanged. INFO and idle encrypted WHO carry the
// same versioned description. Never reset, reserve slots or change channel.
typedef struct {
    uint32_t magic, nonce;
    char text[208];
} board_info_t;
_Static_assert(sizeof(board_info_t)<=250,"board info must fit ESP-NOW v1");
static QueueHandle_t info_queue;
static atomic_int info_peer=-1;
static unsigned boot_hi,boot_lo;
static uint8_t station_mac[6];

static void init_board_info(void){
    info_queue=xQueueCreate(2,sizeof(board_info_t));
    assert(info_queue);
    boot_hi=esp_random();
    boot_lo=esp_random();
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA,station_mac));
}
static void describe_board(char *out){
    const esp_app_desc_t *app=esp_app_get_description();
    const uint8_t *sha=app->app_elf_sha256, *m=station_mac;
    // Protocol mask, band mask, CSI mode mask, and paths are explicit.
    // An unallocated fallback pool has unknown capacity until ARM.
    snprintf(out,sizeof(((board_info_t*)0)->text),
#ifdef LAB_CSI_IMAGE
        "@CAP 1 %d %02x%02x%02x%02x%02x%02x 0.6.0 "
#else
        "@CAP 1 %d %02x%02x%02x%02x%02x%02x 0.5.0 "
#endif
        "%02x%02x%02x%02x%02x%02x%02x%02x %08x%08x %llu %d %u %d 4 %d %x %s %d |%s %s",
        id,m[0],m[1],m[2],m[3],m[4],m[5],
        sha[0],sha[1],sha[2],sha[3],sha[4],sha[5],sha[6],sha[7],boot_hi,boot_lo,
        (unsigned long long)(esp_timer_get_time()/1000),(int)esp_reset_reason(),
        (unsigned)heap_caps_get_total_size(MALLOC_CAP_SPIRAM),
        id==2?0:external_cache?CACHE_SLOTS:capacity?(int)capacity:-1,
        id==2?1:3,id==2?0x3d1f7:0x3f1ff,
        id==2?"usb,ethernet,air":"usb,cache,air",idle_radio()&&!busy,app->date,app->time);
}
static void reply_board(int sender,unsigned nonce){
    board_info_t a={.magic=0x4942414c,.nonce=nonce};
    describe_board(a.text);
    esp_now_send(address(sender),(uint8_t*)&a,sizeof(a));
}
static esp_err_t query_board(int peer,unsigned nonce,char *out){
    if(peer<0||peer>2||peer==id||!nonce)return ESP_ERR_INVALID_ARG;
    if(!idle_radio())return ESP_ERR_INVALID_STATE;
    xQueueReset(info_queue);
    info_peer=peer;
    for(int attempt=0;attempt<2;attempt++){
        send_presence(peer,BOARD_QUERY,nonce);
        board_info_t a;
        if(xQueueReceive(info_queue,&a,pdMS_TO_TICKS(80))&&
           a.magic==0x4942414c&&a.nonce==nonce){
            info_peer=-1;
            a.text[sizeof(a.text)-1]=0;
            memcpy(out,a.text,sizeof(a.text));
            return ESP_OK;
        }
    }
    info_peer=-1;
    return ESP_ERR_TIMEOUT;
}
