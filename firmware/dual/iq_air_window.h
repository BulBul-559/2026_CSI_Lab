// C5 bench only. LM1 checks the peers, channel, nonce and HMAC before any
// receive function below. This layer only handles canonical IQB1 byte ranges.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

enum {
    IQW_BYTES = 2 * 179456,
    IQW_UNIT = 160,
    IQW_COUNT = (IQW_BYTES + IQW_UNIT - 1) / IQW_UNIT,
    IQW_SLOTS = 16,
    IQW_HEAD = 36,
    IQW_FRAME = IQW_HEAD + IQW_UNIT,
    IQW_BODY = 200
};
_Static_assert(IQW_COUNT == 2244 && IQW_BYTES % IQW_UNIT == 32, "Unexpected C5 plan");
_Static_assert(IQW_FRAME <= IQW_BODY, "LM1 payload overflow");

typedef uint32_t (*iqw_crc_t)(uint32_t, const uint8_t *, uint32_t);
typedef struct {
    char boot[17], tag_hex[33];
    uint8_t tag[16];
    uint32_t round, crc, first, mask;
} iqw_request_t;

typedef struct {
    iqw_request_t req;
    uint32_t seen;
    bool ended, invalid;
    uint8_t frames[IQW_SLOTS][IQW_FRAME];
} iqw_window_t;

static inline void iqw_write(uint8_t *p, uint32_t n) {
    for (unsigned i=0; i<4; ++i) p[i]=(uint8_t)(n>>(8*i));
}

static inline uint32_t iqw_read(const uint8_t *p) {
    return p[0] | ((uint32_t)p[1]<<8) | ((uint32_t)p[2]<<16) | ((uint32_t)p[3]<<24);
}

static inline bool iqw_hex(const char *p, unsigned count, uint32_t *value) {
    const char *digits="0123456789abcdef";
    uint32_t n=0;
    for (unsigned i=0; i<count; ++i) {
        const char *d=strchr(digits,p[i]);
        if (!p[i] || !d) return false;
        n=(n<<4) | (uint32_t)(d-digits);
    }
    *value=n;
    return true;
}

static inline bool iqw_dec(const char **cursor, uint32_t limit, uint32_t *value) {
    const char *p=*cursor;
    if (*p<'0' || *p>'9' || (*p=='0' && p[1]!=' ')) return false;
    uint32_t n=0;
    while (*p!=' ') {
        if (*p<'0' || *p>'9') return false;
        unsigned digit=(unsigned)(*p++-'0');
        if (n>(limit-digit)/10u) return false;
        n=n*10u+digit;
    }
    *value=n;
    *cursor=p+1;
    return true;
}

// One 16-aligned base plus a nonempty subset, including on repair requests.
static inline bool iqw_parse(const char *s, iqw_request_t *out) {
    const char *hex="0123456789abcdef";
    if (!s || !out || strncmp(s,"IHWINDOW ",9) || strlen(s)>96) return false;
    iqw_request_t r={0};
    const char *p=s+9;
    if (strspn(p,hex)!=16 || p[16]!=' ') return false;
    memcpy(r.boot,p,16);
    p+=17;
    if (!iqw_dec(&p,INT32_MAX,&r.round) || !r.round ||
        !iqw_hex(p,8,&r.crc) || p[8]!=' ') return false;
    p+=9;
    if (strspn(p,hex)!=32 || p[32]!=' ') return false;
    memcpy(r.tag_hex,p,32);
    for (unsigned i=0; i<16; ++i) {
        uint32_t byte;
        if (!iqw_hex(p+2*i,2,&byte)) return false;
        r.tag[i]=(uint8_t)byte;
    }
    p+=33;
    if (!iqw_dec(&p,IQW_COUNT-1u,&r.first) || r.first%IQW_SLOTS ||
        !iqw_hex(p,4,&r.mask) || p[4] || !r.mask) return false;
    unsigned room=IQW_COUNT-r.first;
    if (room<IQW_SLOTS && r.mask>>room) return false;
    *out=r;
    return true;
}

static inline unsigned iqw_length(uint32_t index) {
    if (index>=IQW_COUNT) return 0;
    uint32_t remaining=IQW_BYTES-index*IQW_UNIT;
    return remaining>IQW_UNIT ? IQW_UNIT : remaining;
}

static inline bool iqw_requested(const iqw_request_t *r, uint32_t i) {
    return i<IQW_COUNT && i>=r->first && i-r->first<IQW_SLOTS &&
           ((r->mask>>(i-r->first))&1u);
}

// The authenticated D body carries exactly one frame plus zero padding.
static inline bool iqw_data(const iqw_request_t *r, uint32_t index, const uint8_t *raw,
                            iqw_crc_t crc, uint8_t *body) {
    if (!iqw_requested(r,index)) return false;
    unsigned n=iqw_length(index), offset=index*IQW_UNIT;
    memset(body,0,IQW_BODY);
    memcpy(body,"IQB1",4);
    memcpy(body+4,r->tag,16);
    iqw_write(body+20,index);
    iqw_write(body+24,offset);
    iqw_write(body+28,n);
    memcpy(body+IQW_HEAD,raw+offset,n);
    iqw_write(body+32,crc(crc(0,body,32),body+IQW_HEAD,n));
    return true;
}

// The authenticated E body binds callback successes to this exact request.
static inline bool iqw_end(const iqw_request_t *r, uint32_t confirmed, uint8_t *body) {
    if (confirmed & ~r->mask) return false;
    memset(body,0,IQW_BODY);
    memcpy(body,"IWE1",4);
    memcpy(body+4,r->tag,16);
    iqw_write(body+20,r->first);
    iqw_write(body+24,r->mask);
    iqw_write(body+28,confirmed);
    iqw_write(body+32,r->round);
    iqw_write(body+36,r->crc);
    memcpy(body+40,r->boot,16);
    return true;
}

static inline bool iqw_receive(iqw_window_t *w, char kind, const uint8_t *body,
                               iqw_crc_t crc) {
    if (w->ended || w->invalid) return false;
    w->invalid=true;
    if (kind=='E') {
        uint8_t canonical[IQW_BODY];
        uint32_t confirmed=iqw_read(body+28);
        if (!iqw_end(&w->req,confirmed,canonical) || memcmp(canonical,body,IQW_BODY))
            return false;
        w->seen &= confirmed;
        w->ended=true;
    } else if (kind=='D') {
        uint32_t index=iqw_read(body+20);
        if (!iqw_requested(&w->req,index)) return false;
        unsigned n=iqw_length(index);
        if (memcmp(body,"IQB1",4) || memcmp(body+4,w->req.tag,16) ||
            iqw_read(body+24)!=index*IQW_UNIT || iqw_read(body+28)!=n ||
            iqw_read(body+32)!=crc(crc(0,body,32),body+IQW_HEAD,n)) return false;
        for (unsigned j=IQW_HEAD+n;j<IQW_BODY;++j) if (body[j]) return false;
        unsigned slot=index-w->req.first;
        uint32_t bit=1u<<slot;
        if ((w->seen & bit) && memcmp(w->frames[slot],body,IQW_HEAD+n)) return false;
        memcpy(w->frames[slot],body,IQW_HEAD+n);
        w->seen|=bit;
    } else return false;
    w->invalid=false;
    return true;
}

static inline unsigned iqw_bytes(const iqw_window_t *w) {
    if (w->invalid) return 0;
    unsigned n=0;
    for (unsigned i=0;i<IQW_SLOTS;++i)
        if (w->seen & (1u<<i)) n+=IQW_HEAD+iqw_length(w->req.first+i);
    return n;
}

static inline const char *iqw_status(const iqw_window_t *w) {
    if (w->invalid) return NULL;
    if (!w->ended) return "NOEND";
    return w->seen==w->req.mask ? "OK" : "GAPS";
}
