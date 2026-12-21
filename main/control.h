// ESP-NOW encrypted unicast only. The broadcast probes carry no control data.
#include "lab_keys.h"
#include "frame_cache.h"
typedef struct {
    uint32_t magic, op, epoch, ch, mode, period;
} control_t;
static QueueHandle_t controls;
static int owner=-1, target=-1;
static control_t remote_cmd;
typedef struct {
    uint32_t magic,epoch,index,count,bytes;
    frame_t frame;
} cache_reply_t;
static QueueHandle_t answers;
static int recorder=-1;
static int64_t deadline;
static atomic_int asking=-1;
static void touch_cache(void){
    // Abandoned ARM still recovers quickly on CH11. Once recording starts,
    // retain data while the relay finishes a 122.8 s burst or drains its peer.
    deadline=esp_timer_get_time()+(used ? 180000000LL : 30000000LL);
}
static void release_cache(void){
    recorder=-1;
    frozen=false;
    release_frame_cache();
}
static const uint8_t *address(int n){return n==0?external0:macs[n];}

// Independent of the measurement epoch. Never arm, drain or retune for presence.
enum { ANNOUNCE=6, PRESENCE_QUERY=7, PRESENCE_REPLY=8, BOARD_QUERY=9 };
static atomic_uint last_beat[3], echoed[3];
static int64_t next_beat;
static bool idle_radio(void){
    return !ready && !until && source<0 && owner<0 && recorder<0 && target<0;
}
static void send_presence(int peer,unsigned op,unsigned nonce){
    control_t m={0x354c5443,op,nonce,0,0,0};
    esp_now_send(address(peer),(uint8_t*)&m,sizeof(m));
}
#include "board_info.h"
#include "cache_range.h"
static esp_err_t presence(int peer,unsigned nonce,char *out){
    if(peer<0||peer>2||peer==id)return ESP_ERR_INVALID_ARG;
    if(!idle_radio())return ESP_ERR_INVALID_STATE;
    unsigned ack=0;
    if(nonce){
        echoed[peer]=0;
        for(int attempt=0;attempt<2&&!ack;attempt++){
            send_presence(peer,PRESENCE_QUERY,nonce);
            int64_t stop=esp_timer_get_time()+80000;
            while(esp_timer_get_time()<stop){
                if(echoed[peer]==nonce){ack=nonce;break;}
                vTaskDelay(1);
            }
        }
    }
    unsigned beat=last_beat[peer];
    unsigned age=(unsigned)(esp_timer_get_time()/1000)-beat;
    sprintf(out,"@PRES %d %u %d",peer,ack,beat&&age<60000?(int)age:-1);
    return ESP_OK;
}

static void on_control(const esp_now_recv_info_t *info,const uint8_t *data,int len){
    if(!info||memcmp(info->des_addr,address(id),6))return;
    if(len==sizeof(board_info_t)){
        int wanted=info_peer;
        if(wanted>=0&&!memcmp(info->src_addr,address(wanted),6))xQueueSend(info_queue,data,0);
        return;
    }
    int peer=asking;
    if(len==sizeof(range_reply_t)&&peer>=0&&!memcmp(info->src_addr,address(peer),6)){
        xQueueSend(ranges,data,0);return;
    }
    if(len==sizeof(cache_reply_t)&&peer>=0&&!memcmp(info->src_addr,address(peer),6)){
        xQueueSend(answers,data,0);return;
    }
    if(len!=sizeof(control_t))return;
    for(int i=0;i<3;i++){
        if(i==id||memcmp(info->src_addr,address(i),6))continue;
        control_t msg;
        memcpy(&msg,data,sizeof(msg));
        if(msg.magic!=0x354c5443||msg.op>READ_RANGE||!msg.epoch)return;
        if(msg.op==ANNOUNCE){last_beat[i]=(unsigned)(esp_timer_get_time()/1000);return;}
        if(msg.op==PRESENCE_REPLY){echoed[i]=msg.epoch;return;}
        msg.op|=(uint32_t)i<<8;
        xQueueSend(controls,&msg,0);
        break;
    }
}
static void init_control(void){
    init_frame_cache();
    init_board_info();
    answers=xQueueCreate(2,sizeof(cache_reply_t));assert(answers);
    ranges=xQueueCreate(16,sizeof(range_reply_t));assert(ranges);
    stream_done=xQueueCreate(1,sizeof(uint8_t));assert(stream_done);
    controls=xQueueCreate(8,sizeof(control_t));assert(controls);
    ESP_ERROR_CHECK(esp_now_set_pmk(pmk));
    for(int i=0;i<3;i++){
        if(i==id)continue;
        esp_now_peer_info_t peer={.channel=0,.ifidx=WIFI_IF_STA,.encrypt=true};
        memcpy(peer.peer_addr,address(i),6);
        memcpy(peer.lmk,lmk,16);
        ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    }
    ESP_ERROR_CHECK(esp_now_register_recv_cb(on_control));
}
static void home(void){
    next_beat=esp_timer_get_time()+350000+id*290000;
    release_cache();
    until=0;ready=false;owner=-1;source=-1;
    if(esp_timer_is_active(timer))esp_timer_stop(timer);
    esp_wifi_set_csi(false);
    esp_wifi_set_promiscuous(false);
#ifdef CONFIG_IDF_TARGET_ESP32C5
    esp_wifi_set_band_mode(WIFI_BAND_MODE_2G_ONLY);
#endif
    esp_wifi_set_protocol(WIFI_IF_STA,WIFI_PROTOCOL_11B|WIFI_PROTOCOL_11G|WIFI_PROTOCOL_11N|WIFI_PROTOCOL_11AX);
    esp_wifi_set_bandwidth(WIFI_IF_STA,WIFI_BW20);
    esp_wifi_set_channel(11,WIFI_SECOND_CHAN_NONE);
}
static void service_control(void){
    if(recorder>=0&&esp_timer_get_time()>deadline)home();
    if(owner>=0&&!until)home();
    control_t m;
    if(!xQueueReceive(controls,&m,0)){
        int64_t now=esp_timer_get_time();
        if(idle_radio()&&now>=next_beat){
            next_beat=now+1900000+id*37000;
            for(int i=0;i<3;i++)if(i!=id)send_presence(i,ANNOUNCE,(unsigned)now|1);
        }
        return;
    }
    int sender=m.op>>8,op=m.op&255;
    if(op==BOARD_QUERY){
        if(idle_radio())reply_board(sender,m.epoch);
        return;
    }
    if(op==PRESENCE_QUERY){
        if(idle_radio())send_presence(sender,PRESENCE_REPLY,m.epoch);
        return;
    }
    if(op==3&&id<2&&source<0&&m.mode<18&&m.period>=500&&m.period<=100000){
        if(setup(sender,m.ch&255,m.mode,(m.ch>>8)&1,m.period,m.epoch)){home();return;}
        reserve_frame_cache();
        recorder=sender;
        touch_cache();
        return;
    }
    if(op==READ_RANGE&&sender==recorder&&m.epoch==gen){
        send_range(sender,m);
        return;
    }
    if(op==4&&sender==recorder&&m.epoch==gen){
        if(m.ch==CACHE_CLEAR&&!frozen)used=0;
        touch_cache();
        cache_reply_t ans={.magic=0x35584951,.epoch=m.epoch,.index=m.ch,.count=used,.bytes=capacity};
        if(m.ch<used&&!read_frame(m.ch,&ans.frame)){
            // Old and new relays both reject invalid lengths before encoding.
            ans.frame.len=UINT16_MAX;
        }
        esp_now_send(address(sender),(uint8_t*)&ans,sizeof(ans));
        return;
    }
    if(op==5&&sender==recorder&&m.epoch==gen){home();return;}
    if(op==1&&source<0){
        if(m.mode>17||m.period<500||m.period>100000)return;
        esp_err_t rc=setup(id,m.ch,m.mode,0,m.period,m.epoch);
        if(rc==0x3066&&m.ch==157){
            setup(id,11,4,0,m.period,0);
            rc=setup(id,m.ch,m.mode,0,m.period,m.epoch);
        }
        if(rc){home();return;}
        owner=sender;
    }
    if(owner!=sender||gen!=m.epoch)return;
    if(!op)home();
    else until=(uint32_t)esp_timer_get_time()+4000000;
}
// The command loop is the only writer. Count data pulls only, excluding
// capacity checks and clears so the host can retain its PULL baseline.
static struct {
    unsigned epoch, pulls, sends, timeouts, peak;
    int64_t wait_us, encode_us;
} pull_stats;
static esp_err_t pull_report(unsigned epoch,char *out){
    if(!epoch||epoch!=pull_stats.epoch)return ESP_ERR_INVALID_STATE;
    sprintf(out,"@PSTAT %u %u %u %u %u %lld %lld",epoch,pull_stats.pulls,pull_stats.sends,
        pull_stats.timeouts,pull_stats.peak,(long long)pull_stats.wait_us,(long long)pull_stats.encode_us);
    return ESP_OK;
}
static esp_err_t cache_control(int dst,control_t msg,char *out){
    if(dst<0||dst>1||dst==id||!msg.epoch||until||recorder>=0)return ESP_ERR_INVALID_ARG;
    msg.magic=0x354c5443;
    if(msg.op!=4){
        for(int j=0;j<3;j++){
            esp_now_send(address(dst),(uint8_t*)&msg,sizeof(msg));
            vTaskDelay(pdMS_TO_TICKS(24));
        }
        return ESP_OK;
    }
    cache_reply_t ans;
    bool data=msg.ch<CACHE_CLEAR;
    if(msg.epoch!=pull_stats.epoch){
        memset(&pull_stats,0,sizeof(pull_stats));
        pull_stats.epoch=msg.epoch;
    }
    if(data)pull_stats.pulls++;
    xQueueReset(answers);
    asking=dst;
    for(int j=0;j<4;j++){
        int64_t start=esp_timer_get_time();
        esp_now_send(address(dst),(uint8_t*)&msg,sizeof(msg));
        bool ok=xQueueReceive(answers,&ans,pdMS_TO_TICKS(70));
        int64_t received=esp_timer_get_time();
        if(data){
            pull_stats.sends++;
            pull_stats.wait_us+=received-start;
            unsigned depth=uxQueueMessagesWaiting(answers)+(ok?1:0);
            if(depth>pull_stats.peak)pull_stats.peak=depth;
            if(!ok)pull_stats.timeouts++;
        }
        if(!ok||ans.magic!=0x35584951||ans.epoch!=msg.epoch||ans.index!=msg.ch)continue;
        asking=-1;
        int n=sprintf(out,"@RAM %u %u ",(unsigned)ans.count,(unsigned)ans.bytes);
        if(msg.ch<ans.count){
            frame_t *f=&ans.frame;
            if(f->len>508||f->epoch!=msg.epoch)return ESP_FAIL;
            int size=offsetof(frame_t,buf)+f->len;
            uint32_t crc=esp_rom_crc32_le(0,(uint8_t*)f,size);
            memcpy(f->buf+f->len,&crc,4);
            const char *hex="0123456789abcdef";
            for(int i=0;i<size+4;i++){
                uint8_t v=((uint8_t*)f)[i];
                out[n++]=hex[v>>4];out[n++]=hex[v&15];
            }
        }
        out[n]=0;
        if(data)pull_stats.encode_us+=esp_timer_get_time()-received;
        return ESP_OK;
    }
    asking=-1;
    return ESP_ERR_TIMEOUT;
}
static esp_err_t relay(int dst,int ch,int mode,int period,unsigned epoch){
    if(id==2||dst==id||dst<0||dst>2||!epoch||owner>=0||use_native_usb)return ESP_ERR_INVALID_ARG;
    home();
    target=dst;
    remote_cmd=(control_t){0x354c5443,1,epoch,ch,mode,period};
    for(int j=0;j<4;j++){
        esp_now_send(address(dst),(uint8_t*)&remote_cmd,sizeof(remote_cmd));
        vTaskDelay(pdMS_TO_TICKS(30));
    }
    return ESP_OK;
}
