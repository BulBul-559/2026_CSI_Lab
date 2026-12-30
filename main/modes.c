#include "driver/uart.h"
#ifdef CONFIG_IDF_TARGET_ESP32C5
#include "driver/usb_serial_jtag.h"
#endif
#include "die_temp.h"
#include "esp_now.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_rom_crc.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "nvs_flash.h"
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#ifdef LAB_IQ_SYNC_BENCH
#include "iq_tx.h"
#endif

static const uint8_t macs[][6]={{0x10,0xbd,0xa3,0xdf,0x2d,0x8c},{0x10,0xbd,0xa3,0xf3,0xc1,0x28},{0x1c,0x29,4,0xd1,0xfe,0xb0}};
static const uint8_t bc[6]={255,255,255,255,255,255};
static int id;
static const uint8_t external0[6]={0x10,0xbd,0xa3,0xe6,0x65,0x64};
static bool use_native_usb;
static atomic_int source=-1;
static atomic_uint drops, ok, fail, until, gen;
static atomic_bool busy;
static atomic_bool frozen;
static atomic_int stream_dst=-1;
static QueueHandle_t stream_done;
static QueueHandle_t queue;
static esp_timer_handle_t timer;
static uint32_t payload[12]={0x34495343};
static bool ready;
typedef struct __attribute__((packed)){
    char magic[4];
    uint32_t epoch,seq,stamp,drop;
    uint16_t len;
    uint8_t fmt,ch,second,bad;
    int8_t rssi,noise_floor,buf[512];
} frame_t;

static void receive(void *ctx,wifi_csi_info_t *c){
    int s=source;
    if(frozen||!c||s<0||s==id||!c->buf||!c->payload||!c->len||c->len>508)return;
    if(memcmp(c->mac,macs[s],6)&&(s!=0||memcmp(c->mac,external0,6)))return;
    for(int p=0;p+16<=c->payload_len&&p<=64;p++){
        const uint8_t *b=c->payload+p;
        if(memcmp(b,"CSI4",4))continue;
        frame_t f={.magic={'C','5','I','Q'},.len=c->len,.fmt=c->rx_ctrl.cur_bb_format,.ch=c->rx_ctrl.channel,
            .noise_floor=c->rx_ctrl.noise_floor,
            .second=c->rx_ctrl.second,.bad=c->first_word_invalid,.rssi=c->rx_ctrl.rssi,.drop=drops};
        memcpy(&f.epoch,b+4,12);
        if(f.epoch!=gen)return;
        memcpy(f.buf,c->buf,c->len);
        if(!xQueueSend(queue,&f,0))drops++;
        return;
    }
}
static void sent(const esp_now_send_info_t *info,esp_now_send_status_t status){
    if(!info||!info->des_addr)return;
    int dst=stream_dst;
    if(dst>=0&&!memcmp(info->des_addr,dst?macs[dst]:external0,6)){
        uint8_t ack=status==ESP_NOW_SEND_SUCCESS;
        xQueueSend(stream_done,&ack,0);
    }
    if(memcmp(info->des_addr,bc,6))return;
#ifdef LAB_IQ_SYNC_BENCH
    if(iq_tx_sent(status==ESP_NOW_SEND_SUCCESS))return;
#endif
    if(status==ESP_NOW_SEND_SUCCESS)ok++;else fail++;
    busy=false;
}
static void tick(void *unused){
    uint32_t now=esp_timer_get_time();
    uint32_t end=until;
    if(!end || (int32_t)(end-now)<=0){until=0;return;}
    if(atomic_exchange(&busy,true))return;
    payload[2]++;
    payload[3]=now;
    if(esp_now_send(bc,(uint8_t*)payload,sizeof(payload))!=ESP_OK){fail++;busy=false;}
}
static void emit(const void *buf,int n){
#ifdef CONFIG_IDF_TARGET_ESP32C5
    if(use_native_usb){
        if(usb_serial_jtag_write_bytes(buf,n,pdMS_TO_TICKS(15))!=n)drops++;
        return;
    }
#endif
    if(uart_write_bytes(UART_NUM_0,buf,n)!=n)drops++;
}
#define TRY(x) do{esp_err_t e=(x);if(e)return e;}while(0)
static esp_err_t setup(int src,int ch,int mode,int force,int interval,unsigned epoch){
    bool short_gi=mode==8||(mode>=12&&mode<=17);
    if(mode>=12&&mode<=17)mode-=10;
    if(src<0||src>2||mode<0||mode>11||interval<500||interval>100000||
        (ch!=11&&ch!=157&&!((ch==1||ch==6)&&!short_gi&&(mode==4||mode==1)))||(ch==157&&(id==2||src==2||mode>=9))||(mode==3&&ch==11))return ESP_ERR_INVALID_ARG;
    bool wide=mode==2;
    bool he=mode>=4&&mode<=7;
    bool five=ch==157;
    if(esp_timer_is_active(timer))TRY(esp_timer_stop(timer));
    if(busy)return ESP_ERR_INVALID_STATE;
    source=-1;
    esp_wifi_set_csi(false);
    esp_wifi_set_promiscuous(false);
#ifdef CONFIG_IDF_TARGET_ESP32C5
    TRY(esp_wifi_set_band_mode(five?WIFI_BAND_MODE_5G_ONLY:WIFI_BAND_MODE_2G_ONLY));
#endif
    int proto=five?WIFI_PROTOCOL_11A:WIFI_PROTOCOL_11B|WIFI_PROTOCOL_11G;
    proto|=WIFI_PROTOCOL_11N;
    if(mode==3||(he&&five))proto|=WIFI_PROTOCOL_11AC;
    if(he)proto|=WIFI_PROTOCOL_11AX;
    if(mode>=10)proto|=WIFI_PROTOCOL_LR;
    TRY(esp_wifi_set_protocol(WIFI_IF_STA,proto));
    TRY(esp_wifi_set_bandwidth(WIFI_IF_STA,wide?WIFI_BW40:WIFI_BW20));
    TRY(esp_wifi_set_channel(ch,wide?(five?WIFI_SECOND_CHAN_ABOVE:WIFI_SECOND_CHAN_BELOW):WIFI_SECOND_CHAN_NONE));
    if(src==id){
        wifi_phy_mode_t phy[]={five?WIFI_PHY_MODE_11A:WIFI_PHY_MODE_11G,WIFI_PHY_MODE_HT20,WIFI_PHY_MODE_HT40,
            WIFI_PHY_MODE_VHT20,WIFI_PHY_MODE_HE20,WIFI_PHY_MODE_HE20,WIFI_PHY_MODE_HE20,WIFI_PHY_MODE_HE20,
            WIFI_PHY_MODE_HT20,WIFI_PHY_MODE_11B,WIFI_PHY_MODE_LR,WIFI_PHY_MODE_LR};
        esp_now_rate_config_t rate={.phymode=phy[mode],.rate=mode==0?WIFI_PHY_RATE_24M:mode==9?WIFI_PHY_RATE_1M_L:
            mode==10?WIFI_PHY_RATE_LORA_250K:mode==11?WIFI_PHY_RATE_LORA_500K:short_gi?WIFI_PHY_RATE_MCS0_SGI:WIFI_PHY_RATE_MCS0_LGI,
            .ersu=mode==6||mode==7,.dcm=mode==5||mode==7};
        TRY(esp_now_set_peer_rate_config(bc,&rate));
        payload[1]=epoch;payload[2]=0;
        TRY(esp_timer_start_periodic(timer,interval));
    }else{
        TRY(esp_wifi_set_promiscuous(true));
        wifi_csi_config_t cfg={.enable=1,.acquire_csi_legacy=1,.acquire_csi_force_lltf=force,.acquire_csi_ht20=1,
            .acquire_csi_ht40=1,.acquire_csi_vht=1,.acquire_csi_su=1,.acquire_csi_mu=1,.acquire_csi_dcm=1,
            .acquire_csi_beamformed=1,.lltf_bit_mode=1};
        TRY(esp_wifi_set_csi_rx_cb(receive,NULL));
        TRY(esp_wifi_set_csi_config(&cfg));
        TRY(esp_wifi_set_csi(true));
    }
    gen=epoch;source=src;ok=0;fail=0;drops=0;
    return ESP_OK;
}
#include "control.h"
#ifdef LAB_CSI_IMAGE
#include "lab_mode.h"
#endif
static void command(char *line);
#include "ether.h"
#include "readout.h"
#ifdef LAB_IQ_SYNC_BENCH
typedef struct {
    int temperature;
    unsigned controls, frames;
    uint8_t primary;
    wifi_second_chan_t second;
    esp_err_t rc;
} tx_check_t;
static const char *tx_last_claim="NONE";
static esp_err_t tx_last_rc;

static const char *tx_bench_radio(tx_check_t *s){
    // S31 IDF 6.1 writes only the low byte of the secondary-channel enum.
    // Zero the upper bytes and fail closed if the driver writes nothing.
    s->primary=0;
    s->second=(wifi_second_chan_t)0xff;
    s->rc=esp_wifi_get_channel(&s->primary,&s->second);
    if(!idle_radio())return "RADIO";
    if(busy)return "SENDING";
    if(lab_mode_reserved())return "MODE";
    if(esp_timer_is_active(timer))return "TIMER";
    if(s->rc!=ESP_OK)return "CHANNEL_API";
    if(s->primary!=11||s->second!=WIFI_SECOND_CHAN_NONE)return "CHANNEL";
    return NULL;
}
static const char *tx_bench_check(tx_check_t *s){
    s->temperature=die_milli_c();
    const char *err=tx_bench_radio(s);
    s->controls=uxQueueMessagesWaiting(controls);
    s->frames=uxQueueMessagesWaiting(queue);
    if(err)return err;
    if(s->temperature < -10000||s->temperature > 80000)return "TEMP";
    if(s->controls)return "CONTROL_QUEUE";
    if(s->frames)return "FRAME_QUEUE";
    return NULL;
}
static bool tx_bench_claim(void){
    tx_check_t s;
    const char *err=tx_bench_check(&s);
    if(err){tx_last_claim=err;tx_last_rc=s.rc;return false;}
    esp_now_rate_config_t rate={.phymode=WIFI_PHY_MODE_HE20,.rate=WIFI_PHY_RATE_MCS0_LGI};
    tx_last_rc=esp_now_set_peer_rate_config(bc,&rate);
    tx_last_claim=tx_last_rc==ESP_OK?"OK":"RATE";
    return tx_last_rc==ESP_OK;
}
static bool tx_bench_command(const char *line,char *out,size_t size){
    if(!strcmp(line,"IREADY")){
        if(iq_tx_reserved()){snprintf(out,size,"@ERR RESERVED\n");return true;}
        tx_check_t s;
        const char *err=tx_bench_check(&s);
        uint8_t protocol=0;
        wifi_bandwidth_t bandwidth=(wifi_bandwidth_t)0xff;
        esp_err_t proto_rc=esp_wifi_get_protocol(WIFI_IF_STA,&protocol);
        esp_err_t bw_rc=esp_wifi_get_bandwidth(WIFI_IF_STA,&bandwidth);
        snprintf(out,size,"@IREADY %s %x %u %u %d %u %u %x %u %x %u %s %x\n",
            err?err:"OK",(unsigned)s.rc,(unsigned)s.primary,(unsigned)s.second,
            s.temperature,s.controls,s.frames,(unsigned)proto_rc,(unsigned)protocol,
            (unsigned)bw_rc,(unsigned)bandwidth,tx_last_claim,(unsigned)tx_last_rc);
        return true;
    }
    if(!iq_tx_command(line,out,size))return false;
    if((!strncmp(line,"IPREP ",6)||!strncmp(line,"IPREPC ",7))&&
       !strcmp(out,"@ERR BUSY\n")&&!iq_tx_reserved())
        snprintf(out,size,"@ERR %s_%x\n",tx_last_claim,(unsigned)tx_last_rc);
    return true;
}
static bool tx_bench_submit(const iq_tx_frame_t *frame,int64_t latest,iq_tx_submission_t *call){
    if(!idle_radio()||busy||lab_mode_reserved())return false;
    int64_t enter=esp_timer_get_time();
    if(enter>latest)return false;
    call->enter_us=enter;
    esp_err_t rc=esp_now_send(bc,(const uint8_t*)frame,sizeof(*frame));
    call->return_us=esp_timer_get_time();
    return rc==ESP_OK;
}
static bool tx_bench_home(void){
    xQueueReset(controls);home();
    tx_check_t s;
    return !tx_bench_radio(&s);
}
static void tx_bench_init(const uint8_t mac[6]){
    char status[256], boot[17]={0};
    if(lab_mode_command("MINFO",false,status,sizeof(status)))
        (void)sscanf(status,"@MODE 1 %*12s %16s",boot);
    iq_tx_init(mac,boot,(iq_tx_hooks_t){.now_us=esp_timer_get_time,.claim=tx_bench_claim,
        .submit=tx_bench_submit,.home=tx_bench_home});
}
#endif
static void command(char *line){
    int src,ch,mode,force,interval;
    unsigned epoch,ms;
    esp_err_t rc=ESP_OK;
    static char out[1250];
    out[0]=0;
#ifdef LAB_IQ_SYNC_BENCH
    if(iq_tx_reserved()){
        if(!strcmp(line,"STOP"))iq_tx_cancel();
        reply_line("@ERR RESERVED\n",14);
        return;
    }
#endif
#ifdef LAB_CSI_IMAGE
    // Only the physical UART loop accepts slot changes. Existing network and
    // radio handlers cannot select a partition, even during maintenance.
    if(lab_mode_reserved() && strcmp(line,"INFO") && strcmp(line,"STOP")){
        reply_line("@ERR RESERVED\n",14);
        return;
    }
#endif
    if(!strncmp(line,"READ3 ",6)){
        stream_range(line);
        return;
    }else if(!strcmp(line,"INFO")){
        describe_board(out);
    }else if(sscanf(line,"WHO %d %u",&src,&epoch)==2){
        rc=query_board(src,epoch,out);
    }else if(sscanf(line,"PSTAT %u",&epoch)==1){
        rc=range_report(epoch,out);
    }else if(sscanf(line,"PRES %d %u",&src,&epoch)==2){
        rc=presence(src,epoch,out);
    }else if(sscanf(line,"ARM %d %d %d %d %d %u",&src,&ch,&mode,&force,&interval,&epoch)==6){
        rc=cache_control(src,(control_t){0,3,epoch,(unsigned)ch|((unsigned)force<<8),mode,interval});
    }else if(sscanf(line,"FREE %d %u",&src,&epoch)==2){
        rc=cache_control(src,(control_t){0,5,epoch,0,0,0});
    }else if(sscanf(line,"AIR %d %d %d %d %u",&src,&ch,&mode,&interval,&epoch)==5){
        rc=relay(src,ch,mode,interval,epoch);
    }else if(!strcmp(line,"KEEP")||!strcmp(line,"HALT")){
        if(target>=0&&source==target&&gen==remote_cmd.epoch){
            remote_cmd.op=line[0]=='K'?2:0;
            esp_now_send(address(target),(uint8_t*)&remote_cmd,sizeof(remote_cmd));
        }
        return;
    }else if(!strcmp(line,"HOME")){
        home();target=-1;
    }else if(sscanf(line,"CFG %d %d %d %d %d %u",&src,&ch,&mode,&force,&interval,&epoch)==6){
        // A wired reconfiguration supersedes any previous wireless recording.
        if(recorder>=0)home();
        until=0;ready=false;owner=-1;
        rc=setup(src,ch,mode,force,interval,epoch);
        ready=rc==ESP_OK;
    }else if(sscanf(line,"RUN %u",&ms)==1&&ready&&source==id&&ms>0&&ms<=5000){
        until=(uint32_t)esp_timer_get_time()+ms*1000;
    }else if(!strcmp(line,"STOP"))until=0;
    else rc=ESP_ERR_INVALID_ARG;
    uint8_t primary=0;wifi_second_chan_t sec=0;
    esp_wifi_get_channel(&primary,&sec);
    int offset=strlen(out);
    int n=snprintf(out+offset,sizeof(out)-offset,"\n@LAB %d %d %d %d %u %u %u %d %u\n",id,rc,primary,sec,ok,fail,drops,die_milli_c(),gen);
    reply_line(out,n+offset);
}
void app_main(void){
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t init=WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_country_code("CN",false));
    ESP_ERROR_CHECK(esp_wifi_start());
    uint8_t mac[6];ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA,mac));
    for(id=0;id<3;id++)if(!memcmp(mac,macs[id],6))break;
    use_native_usb=(id==0);
    if(!memcmp(mac,external0,6))id=0;
    if(id>=3)return;
#ifdef CONFIG_IDF_TARGET_ESP32C5
    if(use_native_usb){
        usb_serial_jtag_driver_config_t serial={.rx_buffer_size=512,.tx_buffer_size=8192};
        ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&serial));
    }else
#endif
    {
        ESP_ERROR_CHECK(uart_set_baudrate(UART_NUM_0,id==2?921600:4000000));
#ifdef CONFIG_IDF_TARGET_ESP32C5
        ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0,11,12,UART_PIN_NO_CHANGE,UART_PIN_NO_CHANGE));
#endif
        ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0,512,8192,0,NULL,0));
    }
    queue=xQueueCreate(32,sizeof(frame_t)); assert(queue);
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(32));
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_send_cb(sent));
    esp_now_peer_info_t peer={.channel=0,.ifidx=WIFI_IF_STA};
    memcpy(peer.peer_addr,bc,6);ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    esp_timer_create_args_t arg={.callback=tick,.name="probe",.skip_unhandled_events=true};
    ESP_ERROR_CHECK(esp_timer_create(&arg,&timer));
    init_control();
    home();
    start_temperature();
#ifdef CONFIG_IDF_TARGET_ESP32S31
    ethernet_init();
#endif
#ifdef LAB_CSI_IMAGE
    lab_mode_init();
#ifdef LAB_IQ_SYNC_BENCH
    tx_bench_init(mac);
#endif
#endif
    char line[192];int pos=0;
    bool discard=false;
    while(true){
#ifdef LAB_IQ_SYNC_BENCH
        iq_tx_poll();
        if(!iq_tx_reserved())
#endif
        {
#ifdef LAB_CSI_IMAGE
            if(lab_mode_reserved())xQueueReset(controls);
            else
#endif
            service_control();
        }
        ethernet_poll();
        frame_t frame;
#ifdef LAB_IQ_SYNC_BENCH
        TickType_t wait=iq_tx_urgent(1000LL*(2*portTICK_PERIOD_MS+2))?0:pdMS_TO_TICKS(2);
        if(xQueueReceive(queue,&frame,wait)){
#else
        if(xQueueReceive(queue,&frame,pdMS_TO_TICKS(2))){
#endif
            if(recorder>=0){
                if(!frozen&&frame.epoch==gen&&store_frame(&frame))touch_cache();
                continue;
            }
            int n=offsetof(frame_t,buf)+frame.len;
            uint32_t crc=esp_rom_crc32_le(0,(uint8_t*)&frame,n);
            memcpy(frame.buf+frame.len,&crc,4);
            emit(&frame,n+4);
        }
        uint8_t bytes[64];int count;
#ifdef CONFIG_IDF_TARGET_ESP32C5
        if(use_native_usb)count=usb_serial_jtag_read_bytes(bytes,sizeof(bytes),0);else
#endif
        count=uart_read_bytes(UART_NUM_0,bytes,sizeof(bytes),0);
        for(int j=0;j<count;j++){
            if(bytes[j]=='\n'){
                line[pos]=0;
                if(pos&&!discard){
#ifdef LAB_CSI_IMAGE
                    char answer[256];
                    bool idle=idle_radio()&&!busy;
#ifdef LAB_IQ_SYNC_BENCH
                    idle=idle&&!iq_tx_reserved();
                    if(tx_bench_command(line,answer,sizeof(answer))){
                        emit(answer,strlen(answer));
                    }else
#endif
                    if(lab_mode_command(line,idle,answer,sizeof(answer))){
                        emit(answer,strlen(answer));
                        lab_mode_sent();
                    }else
#endif
                    command(line);
                }
                pos=0;discard=false;
            }else if(bytes[j]!='\r'){
                if(!bytes[j]||pos>=sizeof(line)-1)discard=true;
                else line[pos++]=bytes[j];
            }
        }
    }
}
