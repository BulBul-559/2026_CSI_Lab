// Shared by CSI (ota_0) and IQ (ota_1). This module never writes an app image.
#include "lab_mode.h"
#include "esp_app_desc.h"
#include "esp_mac.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"
#include "nvs_flash.h"
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#ifndef CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE
#error "Both images require rollback"
#endif

typedef struct {
    char op[17], source[17], target_elf[65];
    uint32_t generation;
    uint8_t slot;
} journal_t;
static struct {
    char mac[13], boot[17], running[65], other[65];
    const esp_partition_t *current, *peer;
    journal_t saved, draft;
    int64_t deadline;
    uint32_t generation;
    bool installed, valid, reboot;
    atomic_bool pending;
    esp_timer_handle_t timer;
} m;

static void hex(char *dst, const uint8_t *p, size_t n) {
    const char digits[] = "0123456789abcdef";
    for (size_t i=0; i<n; i++) {
        dst[2*i]=digits[p[i]>>4];
        dst[2*i+1]=digits[p[i]&15];
    }
    dst[2*n]=0;
}

static bool id_ok(const char *s) {
    return strlen(s)==16 && strspn(s, "0123456789abcdef")==16;
}

static bool journal(bool save) {
    nvs_handle_t h;
    esp_err_t err=nvs_open_from_partition("control","mode",NVS_READWRITE,&h);
    if (err!=ESP_OK) return false;
    if (save) {
        err=nvs_set_blob(h,"switch",&m.draft,sizeof(m.draft));
        if (err==ESP_OK) err=nvs_commit(h);
    } else {
        size_t len=sizeof(m.saved);
        err=nvs_get_blob(h,"switch",&m.saved,&len);
        if (err==ESP_ERR_NVS_NOT_FOUND) err=ESP_OK;
        else if (err==ESP_OK && (len!=sizeof(m.saved) || m.saved.op[16] ||
                 m.saved.source[16] || m.saved.target_elf[64] || !id_ok(m.saved.op)))
            err=ESP_ERR_INVALID_STATE;
    }
    nvs_close(h);
    return err==ESP_OK;
}

// Only an unconfirmed, new slot may time out. IDF rolls it back on reset.
// No software retry if the previous image is no longer usable.
static void expire(void *arg) {
    (void)arg;
    if (atomic_exchange(&m.pending,false)) esp_restart();
}

void lab_mode_init(void) {
    uint8_t mac[6], boot[8];
    ESP_ERROR_CHECK(esp_read_mac(mac,ESP_MAC_WIFI_STA));
    esp_fill_random(boot,sizeof(boot));
    hex(m.mac,mac,sizeof(mac));
    hex(m.boot,boot,sizeof(boot));
    hex(m.running,esp_app_get_description()->app_elf_sha256,32);
    m.current=esp_ota_get_running_partition();
    m.peer=esp_ota_get_next_update_partition(m.current);
    if (!m.current || !m.peer || esp_ota_get_app_partition_count()!=2) return;
#ifdef LAB_CSI_IMAGE
    if (m.current->subtype!=ESP_PARTITION_SUBTYPE_APP_OTA_0) return;
#else
    if (m.current->subtype!=ESP_PARTITION_SUBTYPE_APP_OTA_1) return;
#endif
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(m.current,&state)!=ESP_OK) return;
    const bool trial=state==ESP_OTA_IMG_PENDING_VERIFY;
    if (trial && esp_ota_check_rollback_is_possible()) {
        esp_timer_create_args_t args={.callback=expire,.name="slot-check"};
        ESP_ERROR_CHECK(esp_timer_create(&args,&m.timer));
        atomic_store(&m.pending,true);
        ESP_ERROR_CHECK(esp_timer_start_once(m.timer,30000000));
    }
    esp_app_desc_t app;
    if (esp_ota_get_partition_description(m.peer,&app)!=ESP_OK) return;
    hex(m.other,app.app_elf_sha256,32);
    if (!strcmp(m.running,m.other) || nvs_flash_init_partition("control")!=ESP_OK ||
        !journal(false)) return;
    if (trial && (!atomic_load(&m.pending) || m.saved.slot!=m.current->subtype ||
        strcmp(m.saved.target_elf,m.running) || !strcmp(m.saved.source,m.boot))) return;
    m.valid=state==ESP_OTA_IMG_VALID;
    m.installed=m.valid || trial;
}

bool lab_mode_reserved(void) {
    return !m.installed || !m.valid || m.reboot || esp_timer_get_time()<m.deadline;
}

static const char *slot_name(const esp_partition_t *p) {
    return p && p->subtype==ESP_PARTITION_SUBTYPE_APP_OTA_0?"csi":"iq";
}

static bool number(const char *s, uint32_t *out, uint32_t lo, uint32_t hi) {
    size_t len=strlen(s);
    if (!len || len>10 || strspn(s,"0123456789")!=len) return false;
    unsigned long long n=strtoull(s,NULL,10);
    if (n<lo || n>hi) return false;
    *out=(uint32_t)n;
    return true;
}

#define REJECT(code) do { snprintf(out,capacity,"@ERR " #code "\n");return true; } while(0)

bool lab_mode_command(const char *line, bool idle, char *out, size_t capacity) {
    if (!strcmp(line,"MINFO")) {
        snprintf(out,capacity,"@MODE 1 %s %s %s %s %s %s %d %s\n",m.mac,m.boot,
                 slot_name(m.current),m.running,m.other[0]?m.other:"-",
                 !m.installed?"invalid":m.valid?"valid":"pending",
                 idle && !m.reboot, m.saved.op[0]?m.saved.op:"-");
        return true;
    }
    if (line[0]!='M') {
        if (lab_mode_reserved() && strcmp(line,"INFO") && strcmp(line,"STOP")) REJECT(RESERVED);
        return false;
    }
    if (!m.installed || m.reboot) REJECT(UNAVAILABLE);
    char copy[192], *fields[9], *next=NULL;
    if (strlen(line)>=sizeof(copy)) REJECT(SYNTAX);
    strcpy(copy,line);
    size_t n=0;
    for (char *s=strtok_r(copy," ",&next); s; s=strtok_r(NULL," ",&next)) {
        if (n>=9) REJECT(SYNTAX);
        fields[n++]=s;
    }
    if ((n!=4 && n!=8) || !id_ok(fields[1]) || strcmp(fields[2],m.boot) ||
        strcmp(fields[n-1],m.mac)) REJECT(IDENTITY);
    const char *op=fields[1];
    const int64_t now=esp_timer_get_time();
    if (!strcmp(fields[0],"MCONFIRM") && n==4) {
        if (!idle || strcmp(op,m.saved.op) || m.saved.slot!=m.current->subtype ||
            strcmp(m.saved.target_elf,m.running)) REJECT(STATE);
        if (!m.valid) {
            if (!atomic_exchange(&m.pending,false)) REJECT(TIMEOUT);
            esp_timer_stop(m.timer);
            if (esp_ota_mark_app_valid_cancel_rollback()!=ESP_OK) {
                atomic_store(&m.pending,true);
                ESP_ERROR_CHECK(esp_timer_start_once(m.timer,1000000));
                REJECT(CONFIRM);
            }
            m.valid=true;
        }
        snprintf(out,capacity,"@CONFIRM %s\n",op);
    } else if (!strcmp(fields[0],"MPREP") && n==8) {
        uint32_t ttl, generation;
        if (!idle || !m.valid || strcmp(fields[3],slot_name(m.peer)) ||
            strcmp(fields[4],m.other) || !number(fields[5],&ttl,1000,30000) ||
            !number(fields[6],&generation,1,2147483647) || generation<m.generation ||
            !strcmp(op,m.saved.op)) REJECT(PREP);
        if (now<m.deadline) {
            if (strcmp(op,m.draft.op) || generation!=m.generation) REJECT(BUSY);
        } else {
            if (!strcmp(op,m.draft.op)) REJECT(STALE);
            strcpy(m.draft.op,op);
            strcpy(m.draft.source,m.boot);
            strcpy(m.draft.target_elf,m.other);
            m.draft.slot=m.peer->subtype;
            m.draft.generation=m.generation=generation;
            m.deadline=now+(int64_t)ttl*1000;
        }
        snprintf(out,capacity,"@PREP %s\n",op);
    } else if (!strcmp(fields[0],"MABORT") && n==4) {
        if (strcmp(op,m.draft.op)) REJECT(STALE);
        m.deadline=0;
        snprintf(out,capacity,"@ABORT %s\n",op);
    } else if (!strcmp(fields[0],"MCOMMIT") && n==4) {
        if (!idle || !m.valid || now>=m.deadline || strcmp(op,m.draft.op)) REJECT(STALE);
        m.deadline=0;
        if (!journal(true) || esp_ota_set_boot_partition(m.peer)!=ESP_OK) REJECT(COMMIT);
        m.reboot=true;
        snprintf(out,capacity,"@COMMIT %s\n",op);
    } else REJECT(SYNTAX);
    return true;
}

void lab_mode_sent(void) {
    if (!m.reboot) return;
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_restart();
}
