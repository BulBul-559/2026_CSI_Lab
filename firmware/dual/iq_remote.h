// Remote C5 B: exactly one authorized sample in a confirmed IQ boot.
#pragma once
#include "iq_air_window.h"
#include "iq_retained.h"

enum { IQR_WINDOWS=(IQW_COUNT+15)/16, IQR_UART=88 };
typedef struct {
    char key[62]; // boot16 SP round10 SP run32 NUL
    uint32_t round;
    bool consumed, pending, verified, reported, bound, final_check;
    int64_t expires;
    uint8_t tag[16];
    uint16_t delivered[IQR_WINDOWS];
    uint32_t wired[3];
} iqr_session_t;

static inline bool iqr_key(const char *s,uint32_t *round) {
    const char *hex="0123456789abcdef";
    if (strspn(s,hex)!=16 || s[16]!=' ') return false;
    const char *p=s+17;
    return iqw_dec(&p,INT32_MAX,round) && *round &&
           strspn(p,hex)==32 && !p[32];
}

static inline bool iqr_start(iqr_session_t *r,const char *key,const char *boot) {
    uint32_t round;
    if (r->consumed || !iqr_key(key,&round) || memcmp(key,boot,16)) return false;
    strcpy(r->key,key);
    r->round=round;
    r->consumed=true;
    return true;
}

static inline bool iqr_all(const iqr_session_t *r) {
    for (unsigned i=0;i<IQR_WINDOWS;++i)
        if (r->delivered[i]!=(i==IQR_WINDOWS-1 ? 0x000fu : 0xffffu)) return false;
    return true;
}

static inline bool iqr_wired_all(const iqr_session_t *r) {
    return r->wired[0]==UINT32_MAX && r->wired[1]==UINT32_MAX &&
           r->wired[2]==0x00ffffffu;
}

// The command task, not a Wi-Fi callback, owns this interface.
void iq_remote_init(iq_retained_t *h);
void iq_remote_poll(void);
bool iq_remote_online(void);
void iq_remote_capture(const char *boot, uint32_t round);
bool iq_remote_uart(const char *line, bool (*write_fn)(const void *,size_t),
                    bool (*drained)(void), void (*emit)(const char *));
