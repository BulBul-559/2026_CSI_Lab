// One independently checked record per datagram or COBS-delimited UART frame.
// READ2 encapsulates the original single-index cache reply. READ3 additionally
// checks the request number and the CRC saved by the C5 at capture time.
#pragma once
typedef struct __attribute__((packed)) {
    char magic[4];
    uint8_t version,peer,kind,records;
    uint32_t epoch,request;
    uint16_t start,index,count,capacity,bytes;
} range_header_t;
_Static_assert(sizeof(range_header_t)==26,"unexpected range header");
_Static_assert(sizeof(range_header_t)+sizeof(frame_t)+12<=1200,"UDP payload too long");

static void reply_range(range_header_t header,frame_t *f){
    static uint8_t raw[600],encoded[612];
    int64_t start=esp_timer_get_time();
    size_t n=sizeof(header);
    if(f){
        if(!f->len||f->len>508||f->epoch!=header.epoch||memcmp(f->magic,"C5IQ",4)||f->bad)return;
        unsigned size=offsetof(frame_t,buf)+f->len;
        uint32_t crc=frame_crc(f);
        if(header.version==3&&memcmp(f->buf+508,&crc,4))return;
        header.bytes=size+4;
        memcpy(raw+n,f,size);
        memcpy(raw+n+size,&crc,4);
        n+=size+4;
    }
    memcpy(raw,&header,sizeof(header));
    uint32_t outer=esp_rom_crc32_le(0,raw,n);
    memcpy(raw+n,&outer,4);
    n+=4;
#ifdef CONFIG_IDF_TARGET_ESP32S31
    if(network_command)reply_line((const char*)raw,n);
    else
#endif
    {
        // Leave zeroes exclusively at packet boundaries, even amid log output.
        unsigned code=1,at=2;
        encoded[0]=0;
        for(size_t i=0;i<n;i++){
            if(!raw[i]){
                encoded[code]=at-code;
                code=at++;
            }else{
                encoded[at++]=raw[i];
                if(at-code==255){
                    encoded[code]=255;
                    code=at++;
                }
            }
        }
        encoded[code]=at-code;
        encoded[at++]=0;
        emit(encoded,at);
    }
    if(f)pull_stats.encode_us+=esp_timer_get_time()-start;
}

static void stream_range(const char *line){
    unsigned dst,epoch,request,first,mask;
    bool batch=line[4]=='3';
    if(sscanf(line+6,"%u %u %u %u %u",&dst,&epoch,&request,&first,&mask)!=5||
       dst>1||dst==id||until||busy||source!=id||recorder>=0||!epoch||epoch!=gen||
       !request||first>CACHE_SLOTS||mask>0xffff||(!batch&&mask>1))return;
    if(pull_stats.epoch!=epoch){
        memset(&pull_stats,0,sizeof(pull_stats));
        pull_stats.epoch=epoch;
    }
    range_header_t h={.magic={'C','S','B','2'},.version=batch?3:2,.peer=dst,
        .kind=!mask,.records=!!mask,.epoch=epoch,.request=request,.start=first};
    control_t msg={0x354c5443,batch?READ_RANGE:4,epoch,batch||mask?first:CACHE_QUERY,mask,request};
    if(mask){
        pull_stats.pulls+=__builtin_popcount(mask);
        pull_stats.sends++;
    }
    xQueueReset(batch?ranges:answers);
    asking=dst;
    int64_t limit=esp_timer_get_time()+280000;
    if(esp_now_send(address(dst),(uint8_t*)&msg,sizeof(msg))==ESP_OK){
        do{
            int64_t before=esp_timer_get_time();
            if(before>limit)break;
            frame_t *frame;
            static range_reply_t a;
            static cache_reply_t b;
            QueueHandle_t input=batch?ranges:answers;
            bool found=xQueueReceive(input,batch?(void*)&a:(void*)&b,pdMS_TO_TICKS(52));
            if(mask){
                pull_stats.wait_us+=esp_timer_get_time()-before;
                unsigned depth=uxQueueMessagesWaiting(input)+(found?1:0);
                if(depth>pull_stats.peak)pull_stats.peak=depth;
            }
            if(!found)break;
            if(batch){
                if(a.request!=request||a.magic!=RANGE_MAGIC||a.epoch!=epoch||
                   a.index>CACHE_QUERY||a.capacity>CACHE_SLOTS||a.count>a.capacity)continue;
                h.count=a.count; h.capacity=a.capacity; h.index=a.index; frame=&a.frame;
            }else{
                if(b.magic!=0x35584951||b.epoch!=epoch||b.index!=msg.ch||
                   b.bytes>CACHE_SLOTS||b.count>b.bytes)continue;
                h.count=b.count; h.capacity=b.bytes; h.index=b.index; frame=&b.frame;
            }
            if(!mask){
                if(h.index==CACHE_QUERY)reply_range(h,NULL);
                break;
            }
            if(h.index>=h.count||h.index<first||h.index-first>=16)continue;
            unsigned bit=1U<<(h.index-first);
            if(!(mask&bit))continue;
            reply_range(h,frame);
            mask&=~bit;
        }while(mask);
    }
    if(mask)pull_stats.timeouts++;
    asking=-1;
}
