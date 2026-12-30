// Included in the isolated leaf after the LM1 and IQB1 implementations.
// One command task owns the snapshot. No callback can invoke this dispatcher.
#if !defined(LAB_IQ_REMOTE) || defined(LAB_CSI_IMAGE)
#error "Dedicated C5 IQ remote leaf only"
#endif
#include "freertos/task.h"

static iq_retained_t *snapshot;

static bool iqr_live(void) {
    return run.verified && iq_retained_identity(snapshot,radio.boot,run.round) &&
           !lab_mode_reserved() && esp_timer_get_time()<run.expires;
}

static void iqr_dispatch(int peer,const packet_t *p) {
    const char *line=p->text;
    char out[256];
    if (!link_authorized(peer)) return;
    if (*line=='M') {
        bool idle=!iq_retained_busy(snapshot) && !run.pending;
        if (!idle && strcmp(line,"MINFO")) {
            submit(peer,'A',p->nonce,"@ERR BUSY\n");
            return;
        }
        if (!lab_mode_command(line,idle,out,sizeof(out))) return;
        submit(peer,'A',p->nonce,out);
        if (idle) lab_mode_sent();
        return;
    }
    if (lab_mode_reserved()) return;
    if (!strncmp(line,"WSNAP ",6)) {
        if (iq_retained_busy(snapshot) || !iqr_start(&run,line+6,radio.boot)) return;
        snprintf(out,sizeof(out),"@WSNAP 1 %s ACCEPTED\n",run.key);
        // A missing delivery callback consumes this boot but never starts ADC.
        run.pending=submit(peer,'A',p->nonce,out);
        return;
    }
    if (!run.consumed || run.pending) return;
    if (!strncmp(line,"WSTAT ",6) && !strcmp(line+6,run.key)) {
        iq_retained_status_t status;
        if (!iqr_live() || !iq_retained_status(snapshot,radio.boot,run.round,link_crc,&status)
            || !status.intact || !iqr_live()) {
            run.verified=false;
            snprintf(out,sizeof(out),"@WSTAT 1 %s FAILED\n",run.key);
            submit(peer,'A',p->nonce,out);
            return;
        }
        snprintf(out,sizeof(out),"@WSTAT 1 %s READY %u %08x %08x 1\n",run.key,
                 (unsigned)status.bytes,(unsigned)status.original_crc,(unsigned)status.observed_crc);
        if (submit(peer,'A',p->nonce,out)) {
            run.reported=true;
            run.final_check=iqr_all(&run);
        }
        return;
    }
    if (!run.reported || !iqr_live()) return;
    if (!strncmp(line,"IHWINDOW ",9)) {
        iqw_request_t req;
        if (!iqw_parse(line,&req) || !iq_retained_identity(snapshot,req.boot,req.round) ||
            req.crc!=snapshot->crc || (run.bound && memcmp(run.tag,req.tag,16))) return;
        run.bound=true;
        memcpy(run.tag,req.tag,16);
        run.final_check=false;
        iqw_stream(peer,p);
        return;
    }
    if (!strncmp(line,"WFREE ",6)) {
        unsigned crc=(unsigned)snapshot->crc;
        snprintf(out,sizeof(out),"WFREE %s %08x SAVED",run.key,crc);
        if (strcmp(line,out) || !run.final_check || !iqr_all(&run) || !intact(snapshot) ||
            !iqr_live()) return;
        run.verified=false;
        free(snapshot->data);
        *snapshot=(iq_retained_t){0};
        snprintf(out,sizeof(out),"@WFREE 1 %s %08x RELEASED\n",run.key,crc);
        submit(peer,'A',p->nonce,out);
    }
}

static void iqr_take(void) {
    run.pending=false;
    if (!link_authorized(0) || lab_mode_reserved() || !on_channel()) return;
    char boot[17];
    memcpy(boot,radio.boot,sizeof(boot));
    radio.ready=false;
    memset(radio.ticket,0,sizeof(radio.ticket));
    bool clean=esp_now_unregister_recv_cb()==ESP_OK;
    if (!iqw_stop()) clean=false;
    if (esp_now_deinit()!=ESP_OK) clean=false;
    if (psa_destroy_key(radio.key)!=PSA_SUCCESS) clean=false;
    if (!clean) return;  // No capture or queue reuse if shutdown was uncertain.
    vQueueDelete(radio.queue);
    vQueueDelete(iqw_events);
    iqw_events=NULL;
    memset(&radio,0,sizeof(radio));
    if (esp_wifi_set_mode(WIFI_MODE_NULL)==ESP_OK && esp_wifi_set_promiscuous(true)==ESP_OK &&
        esp_wifi_set_channel(11,WIFI_SECOND_CHAN_NONE)==ESP_OK) {
        vTaskDelay(pdMS_TO_TICKS(30));
        if (!lab_mode_reserved() && on_channel()) iq_remote_capture(boot,run.round);
    }
    // Always attempt to regain management. Releasing the original allocation
    // or rebooting is never a recovery step, even if MAC recovery fails.
    bool restored=restore_sta();
    run.verified=restored && !strcmp(boot,radio.boot) &&
        iq_retained_identity(snapshot,boot,run.round) && intact(snapshot);
    run.expires=esp_timer_get_time()+60000000LL;
}

void iq_remote_init(iq_retained_t *h) {
    if (snapshot || !h) return;
    link_state.held=snapshot=h;
    link_state.peer=0; // C5 A alone
    mode_bench_init();
}

void iq_remote_poll(void) {
    if (radio.ready) mode_bench_poll();
    if (run.pending) iqr_take();
}

bool iq_remote_online(void) {
    return radio.ready;
}

// Wired rescue uses the original 4096 B IQB1 codec, with separate evidence.
// Count only complete local frames whose UART transmitter actually drained.
static bool (*write_wire)(const void *,size_t);
static bool (*drain_wire)(void);
static unsigned wire_index;
static bool iqr_wire(const void *p,size_t n) {
    if (n==36) {
        wire_index=iqw_read((const uint8_t *)p+20);
        return wire_index<IQR_UART && write_wire(p,n);
    }
    if (wire_index>=IQR_UART || !write_wire(p,n) || !drain_wire()) return false;
    run.wired[wire_index/32]|=1u<<(wire_index%32);
    snapshot->uart_done=iqr_wired_all(&run);
    return true;
}

bool iq_remote_uart(const char *line,bool (*write_fn)(const void *,size_t),
                    bool (*drained)(void),void (*emit)(const char *)) {
    bool get=!strncmp(line,"IHGET",5), release=!strncmp(line,"IHFREE",6);
    if (!get && !release) return false;
    if (!iq_retained_busy(snapshot) || esp_timer_get_time()<run.expires) {
        emit("ERR IH BUSY\n");
        return true;
    }
    if (get) {
        write_wire=write_fn;
        drain_wire=drained;
        wire_index=IQR_UART;
        iq_retained_get(snapshot,line,iqw_crc,iqr_wire,emit);
        write_wire=NULL;
        drain_wire=NULL;
    } else {
        char expected[80];
        snprintf(expected,sizeof(expected),"IHFREE %s %u %08x SAVED",snapshot->boot,
                 (unsigned)snapshot->round,(unsigned)snapshot->crc);
        if (strcmp(expected,line) || !iqr_wired_all(&run)) emit("ERR IH UNSAVED\n");
        else iq_retained_command(snapshot,line,link_crc,emit);
    }
    return true;
}
