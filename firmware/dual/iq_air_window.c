// Included only by generated, isolated LM1 translation units. The UART
// task drives all traffic. Neither side sends anything from a callback.
#if !defined(LAB_IQ_AIR_WINDOW) || !defined(LAB_IQ_RETAINED_RADIO) || !CONFIG_IDF_TARGET_ESP32C5
#error "Dedicated C5 radio window staging required"
#endif
#include "esp_rom_crc.h"
_Static_assert((int)BODY==(int)IQW_BODY, "Wrong LM1 budget");

static uint32_t iqw_crc(uint32_t seed, const uint8_t *p, uint32_t n) {
    return esp_rom_crc32_le(seed,p,n);
}

#ifdef LAB_CSI_IMAGE

// Only one in-flight request is permitted. The bitmap and payloads are
// finalized before UART output, independent of delivery order on the air.
static iqw_window_t window;
static bool iqw_pending;

static void iqw_collect(const char *line, const uint8_t ticket[NONCE], char *out, size_t cap) {
    int64_t end=esp_timer_get_time()+750000;
    iqw_pending=false;
    snprintf(out,cap,"@WERR WINDOW\n");
    memset(&window,0,sizeof(window));
    if (!iqw_parse(line,&window.req)) return;
    while (esp_timer_get_time()<end && !window.ended) {
        incoming_t item;
        if (!xQueueReceive(radio.queue,&item,1)) continue;
        packet_t *p=&item.packet;
        if (item.peer!=LEAF || (p->kind!='D' && p->kind!='E') ||
            memcmp(p->nonce,ticket,NONCE) || !auth(p,LEAF,false)) continue;
        if (!on_channel() || lab_mode_reserved() || esp_timer_get_time()>=end ||
            !iqw_receive(&window,p->kind,(const uint8_t *)p->text,iqw_crc)) return;
    }
    const char *status=iqw_status(&window);
    if (!status || !on_channel() || lab_mode_reserved()) return;
    int n=snprintf(out,cap,"@WBR %s @IHWINDOW 1 %s %u %04x %04x %u %s\n",
                   radio.leaf,window.req.tag_hex,(unsigned)window.req.first,
                   (unsigned)window.req.mask,(unsigned)window.seen,iqw_bytes(&window),status);
    if (n<0 || (size_t)n>=cap) {
        snprintf(out,cap,"@WERR WINDOW\n");
        return;
    }
    iqw_pending=true;
}

void iqw_emit_pending(void (*emit)(const void *,int)) {
    if (!iqw_pending) return;
    iqw_pending=false;
    for (unsigned slot=0;slot<IQW_SLOTS;++slot) {
        if (!(window.seen&(1u<<slot))) continue;
        unsigned length=IQW_HEAD+iqw_length(window.req.first+slot);
        emit(window.frames[slot],(int)length);
    }
    memset(&window,0,sizeof(window));
}

#else

_Static_assert((int)IQW_BYTES==(int)IQ_RETAINED_BYTES, "Wrong IQ length");
static QueueHandle_t iqw_events;
static uint32_t iqw_waiting;
static bool iqw_registered, iqw_stalled;

static void iqw_sent(const esp_now_send_info_t *info, esp_now_send_status_t status) {
    if (!info || !info->des_addr || memcmp(info->des_addr,peer_mac(link_state.peer),6) ||
        !__atomic_exchange_n(&iqw_waiting,0,__ATOMIC_ACQ_REL)) return;
    uint8_t delivered=status==ESP_NOW_SEND_SUCCESS;
    xQueueSend(iqw_events,&delivered,0);
}

static bool iqw_start(void) {
    iqw_events=xQueueCreate(1,sizeof(uint8_t));
    if (!iqw_events || esp_now_register_send_cb(iqw_sent)!=ESP_OK) return false;
    iqw_registered=true;
    return true;
}

static bool iqw_stop(void) {
    __atomic_store_n(&iqw_waiting,0,__ATOMIC_RELEASE);
    if (!iqw_registered) return true;
    iqw_registered=false;
    return esp_now_unregister_send_cb()==ESP_OK;
}

// All outbound traffic including R and A uses the same single-flight gate.
// An absent callback poisons this link, so it can never acknowledge a later
// packet accidentally. An explicit negative delivery permits a selective gap.
static bool iqw_transmit(int peer, const packet_t *packet, int64_t deadline) {
    if (iqw_stalled || !iqw_registered || !link_authorized(peer) || !on_channel())
        return false;
    int64_t now=esp_timer_get_time();
    if (now>=deadline) return false;
    if (deadline>now+40000) deadline=now+40000;
    __atomic_store_n(&iqw_waiting,1,__ATOMIC_RELEASE);
    if (esp_now_send(peer_mac(peer),(const uint8_t *)packet,sizeof(*packet))==ESP_OK) {
        uint8_t delivered;
        while (esp_timer_get_time()<deadline && link_authorized(peer)) {
            if (xQueueReceive(iqw_events,&delivered,1))
                return delivered && esp_timer_get_time()<deadline && link_authorized(peer);
        }
    }
    __atomic_store_n(&iqw_waiting,0,__ATOMIC_RELEASE);
    iqw_stalled=true;
    return false;
}

static void iqw_stream(int peer, const packet_t *command) {
    iqw_request_t request;
    const iq_retained_t *h=link_state.held;
    int64_t deadline=esp_timer_get_time()+500000;
    if (!iqw_parse(command->text,&request) || !link_authorized(peer) ||
        !iq_retained_identity(h,request.boot,request.round) || h->crc!=request.crc ||
        !intact(h)) return;
    packet_t p={.magic={'L','M','1'},.kind='D'};
    memcpy(p.nonce,command->nonce,NONCE);
    uint32_t confirmed=0;
    for (unsigned slot=0;slot<IQW_SLOTS;++slot) {
        uint32_t bit=1u<<slot;
        if (!(request.mask&bit)) continue;
        if (iqw_stalled || !link_authorized(peer) || esp_timer_get_time()>=deadline ||
            !iqw_data(&request,request.first+slot,h->data,iqw_crc,(uint8_t *)p.text) ||
            !auth(&p,peer,true)) return;
        if (iqw_transmit(peer,&p,deadline)) confirmed|=bit;
    }
    p.kind='E';
    if (iqw_stalled || !link_authorized(peer) || !intact(h) ||
        !iqw_end(&request,confirmed,(uint8_t *)p.text) || !auth(&p,peer,true)) return;
    (void)iqw_transmit(peer,&p,deadline);
}
#endif
