// Dedicated point-to-point link only. Do not route this bearer-token protocol.
#ifdef CONFIG_IDF_TARGET_ESP32S31
#include "ether_key.h"
#include "esp_eth.h"
#include "lwip/sockets.h"
#include <fcntl.h>
static int eth_fd=-1;
static struct sockaddr_in client;
static char packet[1300];
static bool network_command;

static esp_err_t ethernet_init(void){
    esp_eth_handle_t ethernet;
    // PHY wiring and RGMII delays of the S31 board used by the IQ streamer.
    eth_mac_config_t mc = ETH_MAC_DEFAULT_CONFIG();
    mc.rx_task_prio = 22;
    mc.flags |= ETH_MAC_FLAG_PIN_TO_CORE;
    eth_esp32_emac_config_t ec = ETH_ESP32_EMAC_DEFAULT_CONFIG();
    ec.smi_gpio.mdc_num = 5;
    ec.smi_gpio.mdio_num = 6;
    eth_phy_config_t pc = ETH_PHY_DEFAULT_CONFIG();
    pc.phy_addr = -1;
    pc.reset_gpio_num = 7;
    esp_eth_mac_t *mac = esp_eth_mac_new_esp32(&ec, &mc);
    esp_eth_phy_t *phy = esp_eth_phy_new_generic(&pc);
    if(!mac||!phy)return ESP_ERR_NO_MEM;
    esp_eth_config_t config = ETH_DEFAULT_CONFIG(mac, phy);
    TRY(esp_eth_driver_install(&config, &ethernet));
    bool autoneg = true;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_S_AUTONEGO, &autoneg));
    uint32_t v = 0xa001;
    esp_eth_phy_reg_rw_data_t reg = {.reg_addr = 0x1e, .reg_value_p = &v};
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_WRITE_PHY_REG, &reg));
    reg.reg_addr = 0x1f;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_READ_PHY_REG, &reg));
    v |= 1u << 8;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_WRITE_PHY_REG, &reg));
    v = 0xa003;
    reg.reg_addr = 0x1e;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_WRITE_PHY_REG, &reg));
    reg.reg_addr = 0x1f;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_READ_PHY_REG, &reg));
    v = (v & ~255u) | (13u << 4) | 13u;
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_WRITE_PHY_REG, &reg));

    esp_netif_config_t nc=ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *net=esp_netif_new(&nc);
    if(!net)return ESP_ERR_NO_MEM;
    TRY(esp_netif_attach(net,esp_eth_new_netif_glue(ethernet)));
    esp_netif_dhcpc_stop(net);
    esp_netif_ip_info_t ip={0};
    ip.ip.addr=inet_addr("169.254.195.90");
    ip.netmask.addr=inet_addr("255.255.0.0");
    TRY(esp_netif_set_ip_info(net,&ip));
    TRY(esp_eth_start(ethernet));
    int fd=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    if(fd<0)return ESP_FAIL;
    struct sockaddr_in addr={.sin_family=AF_INET,.sin_port=htons(48781),.sin_addr.s_addr=ip.ip.addr};
    if(bind(fd,(struct sockaddr*)&addr,sizeof(addr))||fcntl(fd,F_SETFL,O_NONBLOCK)<0){
        close(fd);return ESP_FAIL;
    }
    eth_fd=fd;
    return ESP_OK;
}
static void ethernet_poll(void){
    if(eth_fd<0)return;
    socklen_t len=sizeof(client);
    int n=recvfrom(eth_fd,packet,124,0,(struct sockaddr*)&client,&len);
    if(n<44||client.sin_addr.s_addr!=inet_addr("169.254.195.89")||
       memcmp(packet,CSI_ETH_KEY " ",33)||packet[41]!=' ')return;
    packet[n]=0;
    char line[84];
    memcpy(line,packet+42,n-41);
    if(strcmp(line,"INFO")&&strcmp(line,"STOP")&&strcmp(line,"HOME")&&
       strncmp(line,"CFG 2 ",6)&&strncmp(line,"RUN ",4)&&strncmp(line,"ARM ",4)&&
       strncmp(line,"PULL ",5)&&strncmp(line,"FREE ",5)&&strncmp(line,"PRES ",5)&&
       strncmp(line,"WHO ",4)&&strncmp(line,"PSTAT ",6)&&
       strncmp(line,"READ2 ",6)&&strncmp(line,"READ3 ",6))return;
    // Preserve the original request nonce for all replies in this range.
    memcpy(packet,packet+33,8);
    network_command=true;
    command(line);
    network_command=false;
}
static void reply_line(const char *out,int n){
    if(!network_command){emit(out,n);return;}
    memcpy(packet+8,out,n);
    sendto(eth_fd,packet,n+8,0,(struct sockaddr*)&client,sizeof(client));
}
#else
static void ethernet_poll(void){}
static void reply_line(const char *out,int n){emit(out,n);}
#endif
