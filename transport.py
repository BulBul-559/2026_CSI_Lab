"""S31 direct copper link and ESP-NOW buffered readout."""
import base64
from pathlib import Path
import re
import secrets
import socket
import struct
import time
import zlib
from modes import HEAD

ETH='169.254.195.90'
LOCAL='169.254.195.89'
KEY=Path(__file__).parent/'main'/'ether_key.h'


class Ethernet:
    def __init__(self):
        self.key=re.search(rb'"([0-9a-f]{32})"',KEY.read_bytes())[1]
        self.sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.sock.bind((LOCAL,0))
        self.sock.connect((ETH,48781))

    def exchange(self,cmd):
        nonce=secrets.token_hex(4).encode()
        self.sock.settimeout(.6 if cmd.startswith('PULL') else .35)
        self.sock.send(self.key+b' '+nonce+b' '+cmd.encode())
        until=time.monotonic()+1
        while time.monotonic()<until:
            data=self.sock.recv(1400)
            if data.startswith(nonce):return data[8:]
        raise TimeoutError('S31 网口无响应')

    def close(self):
        self.sock.close()


def wire_row(row):
    return [*row[:8],base64.b64encode(row[8]).decode(),*row[9:]]


def unpack_frame(data,gen):
    if len(data)<HEAD.size+5 or zlib.crc32(data[:-4])!=int.from_bytes(data[-4:],'little'):
        raise ValueError('缓存帧 CRC 错误')
    magic,epoch,seq,ts,drop,n,fmt,ch,sec,bad,rssi=HEAD.unpack_from(data)
    if magic!=b'C5IQ' or gen!=epoch or len(data)!=HEAD.size+5+n:
        raise ValueError('缓存帧会话或长度不符')
    noise=struct.unpack_from('b',data,HEAD.size)[0]
    return wire_row((seq,ts,fmt,n,ch,sec,rssi,bad,data[HEAD.size+1:-4],drop,noise))


class Burst:
    def __init__(self,c,command):
        self.command=command
        self.cfg=c
        self.remote=c['cache']
        self.status={}
        self.phase='准备'
        self.active=None
        self.next_poll=0
        self.index=0
        self.limit=0
        self.stats=None

    def send(self,line):
        return self.command(self.cfg['src'],line)

    def arm(self):
        for i in self.remote:
            self.send(f'ARM {i} '+'{ch} {mode} {force} {period} {gen}'.format(**self.cfg))

    def pull(self,i,n):
        stats=self.stats
        for attempt in range(3):
            try:
                if stats is not None:
                    stats['requests']+=1
                    stats['retries']+=int(attempt>0)
                    begin=time.monotonic_ns()
                try:
                    _,raw=self.send(f"PULL {i} {self.cfg['gen']} {n}")
                finally:
                    if stats is not None:
                        elapsed=time.monotonic_ns()-begin
                        stats['request_ns']+=elapsed
                        stats['slowest_ns']=max(stats['slowest_ns'],elapsed)
                if stats is not None:
                    stats['reply_bytes']+=len(raw)
                tag,count,cap,*data=raw.split()
                if tag!=b'@RAM':raise ValueError('缓存回复缺失')
                self.status[str(i)]=dict(capacity=int(cap),count=int(count))
                if n<65534:
                    begin=time.monotonic_ns()
                    row=unpack_frame(bytes.fromhex(data[0].decode()),self.cfg['gen'])
                    if stats is not None:
                        stats['decode_ns']+=time.monotonic_ns()-begin
                        stats['frames']+=1
                    return row
                return
            except (IndexError,ValueError,TimeoutError,OSError):
                if attempt==2:raise ValueError(f'无线接收板 {i} 缓存读取失败，请检查供电和固件')

    def close(self):
        self.send('STOP')
        for i in self.remote:self.send(f"FREE {i} {self.cfg['gen']}")

    def advance(self,arm,n,rows):
        now=time.monotonic()
        if not arm:
            if self.active:
                self.send('STOP')
                self.active=None
                self.phase='就绪'
            if now>=self.next_poll:
                for i in self.remote:self.pull(i,65535)
                self.next_poll=now+4
                self.phase='就绪'
            return
        if self.active!=arm:
            self.active=arm
            self.phase='准备'
            self.start=now+.35
            self.index=0
        if self.phase=='准备' and now>=self.start:
            for i in self.remote:self.pull(i,65534)
            count=min(n+max(8,n//5),min(v['capacity'] for v in self.status.values()))
            if count<n:raise ValueError('可用缓存不足')
            self.end=time.monotonic()+count*self.cfg['period']/1e6+.04
            self.phase='采集中'
            self.next_poll=0
        if self.phase=='采集中':
            now=time.monotonic()
            if now>=self.end:
                self.send('STOP')
                time.sleep(.06)
                for i in self.remote:self.pull(i,65535)
                self.limit=max(v['count'] for v in self.status.values())
                self.phase='回传中'
            elif now>=self.next_poll:
                self.send('RUN '+str(min(2500,max(1,int((self.end-now)*1000)))))
                self.next_poll=now+1
        if self.phase=='回传中':
            for j in range(3):
                if self.index>=self.limit:
                    self.phase='已回传'
                    break
                for i in self.remote:
                    if self.index<self.status[str(i)]['count']:
                        rows.setdefault(str(i),[]).append(self.pull(i,self.index))
                self.index+=1
