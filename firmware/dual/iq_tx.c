// One finite UART-authorized ESP-NOW reference and optional scheduled frames.
// No air command parsing, no periodic sender, no retransmission, no flash I/O.
#include "iq_tx.h"
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

enum { IDLE, READY, ACTIVE, DONE, FAILED, STOPPED };
enum { CLEAR, WAITING, WRITING, COMPLETE };
enum { LAST_OFFSET_US=7400, WINDOW_GUARD_US=10000, MAX_LATE_US=200 };
static const char *const phases[]={"idle","ready","active","done","failed","stopped"};
static const char digits[]="0123456789abcdef";

typedef struct {
    uint32_t round, delay, ttl, offsets[5], callback_origin;
    uint8_t token[32];
} reservation_t;

typedef struct {
    char kind;
    unsigned slot;
    int target, queued, callback, ok;
    iq_tx_submission_t call;
} event_t;

static struct {
    iq_tx_hooks_t io;
    char mac_hex[13], boot[17];
    uint8_t mac[6];
    reservation_t plan;
    event_t events[6];
    unsigned phase, count, queued, acked;
    const char *fault;
    int64_t expires, anchor, quiet_until;
    bool held, isolated, authorized;
} tx;

// The send callback only latches an observation; the UART loop owns all
// decisions. A timed-out broadcast blocks reuse until we see its callback.
static atomic_int flight;
static int64_t callback_time;
static bool callback_ok;

void iq_tx_init(const uint8_t mac[6], const char *boot, iq_tx_hooks_t hooks) {
    memset(&tx,0,sizeof(tx));
    tx.io=hooks;
    tx.fault="-";
    memcpy(tx.mac,mac,6);
    for (size_t i=0;i<6;i++) {
        tx.mac_hex[2*i]=digits[mac[i]>>4];
        tx.mac_hex[2*i+1]=digits[mac[i]&15];
    }
    if (strlen(boot)==16 && strspn(boot,digits)==16) memcpy(tx.boot,boot,16);
    atomic_store(&flight,CLEAR);
}

bool iq_tx_sent(bool ok) {
    int expected=WAITING;
    if (!atomic_compare_exchange_strong(&flight,&expected,WRITING)) return false;
    callback_time=tx.io.now_us();
    callback_ok=ok;
    atomic_store(&flight,COMPLETE);
    return true;
}

bool iq_tx_reserved(void) { return tx.held; }

bool iq_tx_urgent(int64_t horizon_us) {
    if (tx.phase!=ACTIVE) return false;
    if (atomic_load(&flight)!=CLEAR) return true;
    return tx.queued<tx.count &&
           tx.anchor+tx.events[tx.queued].target-tx.io.now_us()<=horizon_us;
}

static void finish(unsigned phase, const char *reason) {
    tx.phase=phase;
    tx.fault=reason;
}

void iq_tx_cancel(void) {
    if (tx.phase==READY || tx.phase==ACTIVE) finish(STOPPED,"STOP");
}

static int64_t cutoff(unsigned i) {
    // Conservative soft evidence. A callback is not the on-air frame end.
    return tx.anchor+tx.events[i].target+(i==0 ? 4000 : 500);
}

static void dispatch(void) {
    unsigned i=tx.queued;
    event_t *e=&tx.events[i];
    iq_tx_frame_t f={.magic={'I','Q','B','1'},.kind=e->kind,.channel=11,
                     .slot=e->slot,.seq=i,.round_id=tx.plan.round};
    memcpy(f.source,tx.mac,6);
    memcpy(f.token,tx.plan.token,32);
    // The first call to submit defines a software proxy, not RF start time.
    int64_t at=tx.io.now_us();
    if (!i) {
        tx.anchor=at;
        tx.quiet_until=at+tx.plan.delay+WINDOW_GUARD_US;
    }
    int64_t latest=tx.anchor+e->target+MAX_LATE_US;
    if (at>latest || at>=tx.expires || tx.quiet_until>=tx.expires) {
        finish(FAILED,"LATE");
        return;
    }
    atomic_store(&flight,WAITING);
    if (!tx.io.submit(&f,latest,&e->call)) {
        atomic_store(&flight,CLEAR);
        finish(FAILED,"SEND");
        return;
    }
    e->queued=(int)(at-tx.anchor);
    tx.queued++;
}

void iq_tx_poll(void) {
    if (!tx.held) return;
    if (tx.isolated && atomic_load(&flight)==CLEAR) return;
    int64_t at=tx.io.now_us();
    if (atomic_load(&flight)==COMPLETE) {
        tx.isolated=false;
        unsigned i=tx.queued-1;
        event_t *e=&tx.events[i];
        int64_t delta=callback_time-tx.anchor;
        e->callback=delta>INT32_MAX ? -1 : (int)delta;
        e->ok=callback_ok ? 1 : 0;
        if (callback_ok) tx.acked++;
        if (tx.phase==ACTIVE) {
            if (!callback_ok) finish(FAILED,"NACK");
            else if (callback_time>cutoff(i)) finish(FAILED,"LATE_ACK");
            else if (!i && tx.plan.callback_origin) {
                // Shift only the remaining targets, once. ITIME and all
                // subsequent deadlines still use R submission as time zero.
                // A callback cannot enlarge the original UART lease.
                if (delta<0) finish(FAILED,"LATE_ACK");
                else {
                    for (unsigned j=1;j<tx.count;j++) tx.events[j].target+=(int)delta;
                    tx.quiet_until+=delta;
                    if (tx.quiet_until>=tx.expires) finish(FAILED,"EXPIRED");
                }
            }
        }
        atomic_store(&flight,CLEAR);
    }
    if ((tx.phase==READY || tx.phase==ACTIVE) && at>=tx.expires) finish(FAILED,"EXPIRED");
    if (atomic_load(&flight)!=CLEAR) {
        if (at>cutoff(tx.queued-1)) {
            if (tx.phase==ACTIVE) finish(FAILED,"TIMEOUT");
            tx.isolated=true;
        }
        return;
    }
    if (tx.phase==ACTIVE) {
        if (tx.queued==tx.count) {
            if (at>=tx.quiet_until) finish(DONE,"-");
        } else if (at>=tx.anchor+tx.events[tx.queued].target) {
            dispatch();
        }
    }
    if (tx.phase!=ACTIVE && tx.phase!=READY && (!tx.queued || at>=tx.quiet_until)) {
        tx.isolated=!tx.io.home();
        tx.held=tx.isolated;
        if (tx.isolated && tx.phase==DONE) finish(FAILED,"HOME");
    }
}

static bool number(const char *p, uint32_t lo, uint32_t hi, uint32_t *result) {
    if (!*p || strlen(p)>10) return false;
    uint64_t n=0;
    while (*p) {
        if (*p<'0' || *p>'9') return false;
        n=10*n+(*p++-'0');
    }
    if (n<lo || n>hi) return false;
    *result=(uint32_t)n;
    return true;
}

static bool parse(char **v, reservation_t *p) {
    if (strlen(v[4])!=64 || strspn(v[4],digits)!=64 || strcmp(v[5],"11") ||
        !number(v[6],5000,500000,&p->delay) || !number(v[7],1000,30000,&p->ttl)) return false;
    uint8_t nonzero=0;
    for (int i=0;i<32;i++) {
        int hi=(int)(strchr(digits,v[4][2*i])-digits);
        int lo=(int)(strchr(digits,v[4][2*i+1])-digits);
        p->token[i]=(uint8_t)(hi*16+lo);
        nonzero|=p->token[i];
    }
    uint32_t previous=0;
    for (int i=0;i<5;i++) {
        uint32_t *offset=&p->offsets[i];
        if (!number(v[8+i],0,LAST_OFFSET_US,offset)) return false;
        if (*offset) {
            if (*offset<previous+1000) return false;
            previous=*offset;
        }
    }
    return nonzero!=0;
}

static void reserve(const reservation_t *plan) {
    static const char kinds[]="RADVDB";
    static const unsigned slots[]={0,0,1,0,2,0};
    tx.plan=*plan;
    tx.count=tx.queued=tx.acked=0;
    for (int i=0;i<=5;i++) {
        if (i && !plan->offsets[i-1]) continue;
        int target=i ? (int)(plan->delay+plan->offsets[i-1]) : 0;
        tx.events[tx.count++]=(event_t){kinds[i],slots[i],target,-1,-1,-1,{-1,-1}};
    }
    tx.expires=tx.io.now_us()+(int64_t)plan->ttl*1000;
    tx.quiet_until=0;
    tx.held=true;
    tx.isolated=tx.authorized=false;
    tx.phase=READY;
    tx.fault="-";
}

#define REJECT(c) do { snprintf(out,size,"@ERR " #c "\n"); return true; } while(0)

bool iq_tx_command(const char *line, char *out, size_t size) {
    if (line[0]!='I' || !strcmp(line,"INFO")) return false;
    char copy[192], *v[13]={0};
    size_t n=0;
    if (strlen(line)>=sizeof(copy)) REJECT(SYNTAX);
    strcpy(copy,line);
    for (char *s=copy; s;) {
        if (!*s || n>=13) REJECT(SYNTAX);
        v[n++]=s;
        s=strchr(s,' ');
        if (s) *s++=0;
    }
    // Terminal observations only. A diagnostic query cannot advance the plan.
    if (!strcmp(v[0],"ILAT")) {
        uint32_t i;
        if (n!=2) REJECT(SYNTAX);
        if (!number(v[1],0,5,&i) || i>=tx.count) REJECT(INDEX);
        if (tx.phase!=DONE && tx.phase!=FAILED && tx.phase!=STOPPED) REJECT(BUSY);
        const event_t *e=&tx.events[i];
        const iq_tx_submission_t *call=&e->call;
        int64_t enter=call->enter_us<0 ? -1 : call->enter_us-tx.anchor;
        int64_t returned=call->return_us<0 ? -1 : call->return_us-tx.anchor;
        snprintf(out,size,"@ILAT %u %u %lld %lld %d\n",(unsigned)tx.plan.round,
                 (unsigned)i,(long long)enter,(long long)returned,e->callback);
        return true;
    }
    bool stop=!strcmp(v[0],"ISTOP");
    if (!stop) iq_tx_poll();
    if (!strcmp(v[0],"ISTAT") && n==1) {
        snprintf(out,size,"@ISTAT %u %s %u %u %u %s %s\n",(unsigned)tx.plan.round,
            phases[tx.phase],tx.queued,tx.acked,tx.count,tx.fault,
            tx.isolated?"isolated":tx.held?"held":"home");
        return true;
    }
    if (!strcmp(v[0],"ITIME") && n==2) {
        uint32_t i;
        if (!number(v[1],0,5,&i) || i>=tx.count) REJECT(INDEX);
        event_t *e=&tx.events[i];
        snprintf(out,size,"@ITIME %u %u %c %u %u %d %d %d %d\n",(unsigned)tx.plan.round,
                 (unsigned)i,e->kind,e->slot,(unsigned)i,e->target,e->queued,e->callback,e->ok);
        return true;
    }
    if (n<4 || !tx.boot[0] || strcmp(v[1],tx.boot) || strcmp(v[2],tx.mac_hex)) REJECT(IDENTITY);
    reservation_t p={0};
    if (!number(v[3],1,2147483647,&p.round)) REJECT(ROUND);
    p.callback_origin=!strcmp(v[0],"IPREPC");
    if ((p.callback_origin || !strcmp(v[0],"IPREP")) && n==13) {
        if (!parse(v,&p)) REJECT(PLAN);
        if (tx.phase==READY && !memcmp(&p,&tx.plan,sizeof(p))) {
            // The original expiry is immutable even if a UART reply was lost.
        } else {
            if (p.round<=tx.plan.round || !memcmp(p.token,tx.plan.token,32)) REJECT(STALE);
            if (tx.held || !tx.io.claim()) REJECT(BUSY);
            reserve(&p);
        }
        snprintf(out,size,p.callback_origin?"@IPREPC %u\n":"@IPREP %u\n",(unsigned)p.round);
        return true;
    }
    if (n!=4 || p.round!=tx.plan.round) REJECT(STALE);
    if (stop) {
        iq_tx_cancel();
        iq_tx_poll();
        snprintf(out,size,"@ISTOP %u\n",(unsigned)p.round);
    } else if (!strcmp(v[0],"IGO")) {
        if (!tx.authorized) {
            if (tx.phase!=READY || tx.io.now_us()+tx.plan.delay+WINDOW_GUARD_US>=tx.expires)
                REJECT(EXPIRED);
            tx.authorized=true;
            tx.phase=ACTIVE;
            dispatch();
        }
        if (!tx.queued) REJECT(SEND);
        snprintf(out,size,"@IGO %u\n",(unsigned)p.round);
    } else REJECT(SYNTAX);
    return true;
}
