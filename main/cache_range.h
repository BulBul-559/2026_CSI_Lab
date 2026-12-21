// Version 3 uses one encrypted request for a bounded bitmap of cache slots.
// The sender waits for each ESP-NOW completion. The host owns all retries.
#pragma once
enum { READ_RANGE=10, RANGE_MAGIC=0x33534752 };
typedef struct {
    uint32_t magic, request, epoch, index, count, capacity;
    frame_t frame;
} range_reply_t;
static QueueHandle_t ranges;

static void send_range(int peer,control_t m){
    if(!m.period||m.mode>0xffff||(m.ch>capacity&&(m.ch!=CACHE_QUERY||m.mode)))return;
    touch_cache();
    range_reply_t reply={.magic=RANGE_MAGIC,.request=m.period,.epoch=m.epoch,
        .index=CACHE_QUERY,.count=used,.capacity=capacity};
    if(!m.mode){
        if(m.ch==CACHE_QUERY){
            esp_now_send(address(peer),(uint8_t*)&reply,sizeof(reply));
            return;
        }
        // Seal only after the host has stopped TX and seen stable totals.
        if(used!=m.ch||uxQueueMessagesWaiting(queue))return;
        frozen=true;
        esp_now_send(address(peer),(uint8_t*)&reply,sizeof(reply));
        return;
    }
    if(!frozen)return;
    esp_now_rate_config_t fast={.phymode=WIFI_PHY_MODE_11G,.rate=WIFI_PHY_RATE_12M};
    esp_now_rate_config_t base={.phymode=WIFI_PHY_MODE_11B,.rate=WIFI_PHY_RATE_1M_L};
    bool changed=esp_now_set_peer_rate_config(address(peer),&fast)==ESP_OK;
    for(unsigned bit=0;bit<16;bit++){
        if(!(m.mode&(1U<<bit)))continue;
        reply.index=m.ch+bit;
        if(!read_frame(reply.index,&reply.frame))continue;
        stream_dst=peer;
        xQueueReset(stream_done);
        uint8_t ack;
        if(esp_now_send(address(peer),(uint8_t*)&reply,sizeof(reply))!=ESP_OK||
           !xQueueReceive(stream_done,&ack,pdMS_TO_TICKS(40)))break;
        stream_dst=-1;
    }
    stream_dst=-1;
    if(changed)esp_now_set_peer_rate_config(address(peer),&base);
}
