// Closed lab maintenance variant. Use existing encrypted unicast peers plus
// a separate provisioned lab authority. The bridge never confirms on behalf
// of an application. A lost reply requires a new authenticated state query.
#ifndef LAB_IQ_MODE_BENCH
#error "Explicit mode bench build required"
#endif
#include "mode_bench.h"
#include "mode_peers.h"
#include "mode_auth.h"
#include "lab_mode.h"
#include "lab_keys.h"
#include "esp_now.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "psa/crypto.h"
#include <stddef.h>
#include <stdio.h>
#include <string.h>

// B is the only remote leaf. A and S31 must have direct wired control.
enum { LEAF = 1, NONCE = 12, BODY = 200 };
typedef struct {
    uint8_t magic[3], kind, nonce[NONCE];
    char text[BODY];
    uint8_t tag[32];
} packet_t;
_Static_assert(sizeof(packet_t) == 248, "ESP-NOW v1 payload");
typedef struct { int peer; packet_t packet; } incoming_t;
typedef struct {
    uint8_t nonce[NONCE];
    int64_t deadline;
} challenge_t;
static struct {
    int id, owner;
    char boot[17], leaf[13], operation[17];
    challenge_t ticket[3];
    int64_t owner_until;
    mbedtls_svc_key_id_t key;
    QueueHandle_t queue;
    bool ready;
} radio;

static const uint8_t *peer_mac(int id) { return id ? macs[id] : external0; }
static void hex_nonce(char *s, const uint8_t *p, size_t n) {
    static const char digits[]="0123456789abcdef";
    for (size_t j=0; j<n; ++j) {
        *s++=digits[p[j] >> 4];
        *s++=digits[p[j] & 15];
    }
    *s=0;
}

static bool on_channel(void) {
    // IDF 6.1 writes one byte to the enum on C5 and S31. A missing
    // driver write must also reject this request.
    uint8_t primary=0;
    wifi_second_chan_t second=(wifi_second_chan_t)0xff;
    return esp_wifi_get_channel(&primary, &second)==ESP_OK &&
           primary==11 && second==WIFI_SECOND_CHAN_NONE;
}

static bool auth(packet_t *p, int peer, bool sending) {
    const psa_algorithm_t alg=PSA_ALG_HMAC(PSA_ALG_SHA_256);
    struct {
        uint8_t src[6], dst[6], payload[offsetof(packet_t, tag)];
    } message;
    memcpy(message.src,peer_mac(sending ? radio.id : peer),6);
    memcpy(message.dst,peer_mac(sending ? peer : radio.id),6);
    memcpy(message.payload,p,sizeof(message.payload));
    if (!sending)
        return psa_mac_verify(radio.key,alg,(uint8_t*)&message,sizeof(message),
                              p->tag,sizeof(p->tag))==PSA_SUCCESS;
    size_t n=0;
    return psa_mac_compute(radio.key,alg,(uint8_t*)&message,sizeof(message),
                           p->tag,sizeof(p->tag),&n)==PSA_SUCCESS && n==sizeof(p->tag);
}

static bool submit(int peer, uint8_t kind, const uint8_t nonce[NONCE], const char *text) {
    packet_t m={.magic={'L','M','1'},.kind=kind};
    if (!on_channel() || strlen(text)>=BODY) return false;
    memcpy(m.nonce,nonce,NONCE);
    strcpy(m.text,text);
    return auth(&m,peer,true) &&
           esp_now_send(peer_mac(peer),(uint8_t*)&m,sizeof(m))==ESP_OK;
}

static void receive_mode(const esp_now_recv_info_t *info,const uint8_t *data,int len) {
    if (!info || !info->src_addr || !info->des_addr || !info->rx_ctrl ||
        info->rx_ctrl->channel!=11 || !data || len!=sizeof(packet_t) ||
        memcmp(info->des_addr,peer_mac(radio.id),6) || memcmp(data,"LM1",3)) return;
    for (int i=0;i<3;++i) {
        if ((i==LEAF)==(radio.id==LEAF) || memcmp(info->src_addr,peer_mac(i),6)) continue;
        incoming_t item={.peer=i};
        memcpy(&item.packet,data,sizeof(item.packet));
        xQueueSend(radio.queue,&item,0);
        return;
    }
}

void mode_bench_init(void) {
    uint8_t mac[6];
    char mode[256];
    if (esp_wifi_get_mac(WIFI_IF_STA,mac)!=ESP_OK || !on_channel() ||
        !lab_mode_command("MINFO",true,mode,sizeof(mode)) ||
        strncmp(mode,"@MODE 1 ",8) || strlen(mode)<38) return;
    for (radio.id=0;radio.id<3;++radio.id)
        if (!memcmp(mac,peer_mac(radio.id),6)) break;
    if (radio.id>=3) return;
    memcpy(radio.boot,mode+21,16);
    hex_nonce(radio.leaf,peer_mac(LEAF),6);
    if (psa_crypto_init()!=PSA_SUCCESS) return;
    psa_key_attributes_t attributes=PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attributes,PSA_KEY_TYPE_HMAC);
    psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_SIGN_MESSAGE|PSA_KEY_USAGE_VERIFY_MESSAGE);
    psa_set_key_algorithm(&attributes,PSA_ALG_HMAC(PSA_ALG_SHA_256));
    psa_status_t status=psa_import_key(&attributes,mode_authority,sizeof(mode_authority),&radio.key);
    psa_reset_key_attributes(&attributes);
    if (status!=PSA_SUCCESS) return;
    radio.queue=xQueueCreate(3,sizeof(incoming_t));
    if (!radio.queue) return;
#ifdef LAB_CSI_IMAGE
    // init_control already installed its encrypted peers. Never run the CSI
    // control task or poll Ethernet in this dedicated maintenance executable.
    if (esp_now_unregister_recv_cb()!=ESP_OK) return;
#else
    if (radio.id!=LEAF || esp_now_init()!=ESP_OK || esp_now_set_pmk(pmk)!=ESP_OK) return;
    for (int i=0;i<3;++i) {
        if (i==LEAF) continue;
        esp_now_peer_info_t peer={.channel=11,.ifidx=WIFI_IF_STA,.encrypt=true};
        memcpy(peer.peer_addr,peer_mac(i),6);
        memcpy(peer.lmk,lmk,16);
        if (esp_now_add_peer(&peer)!=ESP_OK) return;
    }
#endif
    if (esp_now_register_recv_cb(receive_mode)!=ESP_OK) return;
    radio.ready=true;
}

static bool allowed(const char *p) {
    if (!strcmp(p,"MINFO")) return true;
    size_t n=strlen(p);
    if (n<17 || n>143 || p[n-13]!=' ' || strcmp(p+n-12,radio.leaf) ||
        strstr(p,"  ") || strspn(p," ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")!=n)
        return false;
    return !strncmp(p,"MPREP ",6) || !strncmp(p,"MABORT ",7) ||
           !strncmp(p,"MCOMMIT ",8) || !strncmp(p,"MCONFIRM ",9);
}

void mode_bench_poll(void) {
    incoming_t item;
    if (!radio.ready || radio.id!=LEAF || !xQueueReceive(radio.queue,&item,0)) return;
    packet_t *p=&item.packet;
    const int sender=item.peer;
    if (!auth(p,sender,false) || !on_channel() || p->text[BODY-1]) return;
    challenge_t *ticket=radio.ticket+sender;
    const int64_t now=esp_timer_get_time();
    if (p->kind=='Q' && !p->text[0]) {
        char echo[2*NONCE+1];
        hex_nonce(echo,p->nonce,NONCE);
        esp_fill_random(ticket->nonce,NONCE);
        ticket->deadline=now+500000;
        if (!submit(sender,'R',ticket->nonce,echo)) ticket->deadline=0;
        return;
    }
    if (p->kind!='C' || now>=ticket->deadline ||
        memcmp(p->nonce,ticket->nonce,NONCE) || !allowed(p->text)) return;
    ticket->deadline=0;
    char answer[256];
    if (strcmp(p->text,"MINFO") && now<radio.owner_until && sender!=radio.owner) {
        submit(sender,'A',p->nonce,"@ERR BUSY\n");
        return;
    }
    // Dedicated image always owns CH11. All OTA identity, trial checks and
    // recording of pending operations remain in the original mode service.
    if (!lab_mode_command(p->text,true,answer,sizeof(answer))) return;
    if (!strncmp(answer,"@PREP ",6) && now>=radio.owner_until) {
        radio.owner=sender;
        radio.owner_until=now+30000000;
    }
    if (!strncmp(answer,"@ABORT ",7)) radio.owner_until=0;
    submit(sender,'A',p->nonce,answer);
    lab_mode_sent();
}

static bool wait_for(uint8_t kind, const uint8_t *nonce, packet_t *packet) {
    int64_t end=esp_timer_get_time()+750000;
    incoming_t item;
    char echo[2*NONCE+1];
    hex_nonce(echo,nonce,NONCE);
    while (esp_timer_get_time()<end) {
        if (!xQueueReceive(radio.queue,&item,1)) continue;
        packet_t *p=&item.packet;
        if (item.peer!=LEAF || p->kind!=kind || p->text[BODY-1] || !auth(p,LEAF,false))
            continue;
        if (kind=='R' ? strcmp(p->text,echo)!=0 : memcmp(p->nonce,nonce,NONCE)!=0)
            continue;
        *packet=*p;
        return true;
    }
    return false;
}

// The wired task executes one command at a time. Keep its local slot valid
// between commands too, including when the remote reply was lost in flight.
bool mode_bench_bridge_busy(void) {
    return radio.ready && radio.id!=LEAF && esp_timer_get_time()<radio.owner_until;
}

static void bridge_reservation(const char *command, const char *reply) {
    const char *op=strchr(command,' ');
    if (!op) return;
    ++op;
    if (strspn(op,"0123456789abcdef")!=16 || op[16]!=' ') return;
    if ((!strncmp(command,"MPREP ",6) && (!reply || !strncmp(reply,"@PREP ",6))) ||
        (!strncmp(command,"MCOMMIT ",8) && (!reply || !strncmp(reply,"@COMMIT ",8)))) {
        memcpy(radio.operation,op,16);
        // Maximum TTL / trial period plus radio transit and reboot margin.
        radio.owner_until=esp_timer_get_time()+31000000;
    } else if (reply && (!strncmp(reply,"@CONFIRM ",9) || !strncmp(reply,"@ABORT ",7)) &&
               !memcmp(radio.operation,op,16)) {
        radio.owner_until=0;
    }
}

void mode_bench_bridge(const char *line, char *out, size_t capacity) {
    snprintf(out,capacity,"@WERR UNAVAILABLE\n");
    if (!radio.ready || radio.id==LEAF || lab_mode_reserved() || !on_channel()) return;
    if (strncmp(line,"WBR ",4) || strlen(line)<39 || line[20]!=' ' || line[33]!=' ' ||
        memcmp(line+4,radio.boot,16) || memcmp(line+21,radio.leaf,12) || !allowed(line+34)) {
        snprintf(out,capacity,"@WERR IDENTITY\n");
        return;
    }
    uint8_t query[NONCE];
    packet_t reply;
    esp_fill_random(query,sizeof(query));
    xQueueReset(radio.queue);
    if (!submit(LEAF,'Q',query,"") || !wait_for('R',query,&reply)) {
        snprintf(out,capacity,"@WERR CHALLENGE\n");
        return;
    }
    uint8_t ticket[NONCE];
    memcpy(ticket,reply.nonce,NONCE);
    bool submitted=submit(LEAF,'C',ticket,line+34);
    if (!submitted || !wait_for('A',ticket,&reply)) {
        if (submitted) bridge_reservation(line+34,NULL);
        snprintf(out,capacity,"@WERR UNKNOWN\n");
        return;
    }
    bridge_reservation(line+34,reply.text);
    snprintf(out,capacity,"@WBR %s %s",radio.leaf,reply.text);
}
