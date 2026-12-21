"""CSI4 board protocol, bounded probe and link matrix. Run from projects/CSI_Lab."""
import csv, time, zlib, struct, sys, secrets
from pathlib import Path
from collections import Counter
import numpy as np
from radio import open_port

PORTS=['COM6','COM9','COM8']
from serial.tools import list_ports
external_port=next((p.device for p in list_ports.comports() if p.serial_number=='5C94142152'),None)
if external_port:
    PORTS[0]=external_port
MODES=['Legacy OFDM','HT20','HT40','VHT20','HE SU','HE DCM','HE ER SU','HE ER DCM','HT20 SGI','11b']
MODES+=['LR 250K','LR 500K']+[name+' SGI' for name in MODES[2:8]]
FMT=['11b','OFDM','HT','VHT','HE SU','HE MU','HE ER SU','HE TB']
HEAD=struct.Struct('<4sIIIIHBBBBb')
def choices(ch):
    if ch in (1,6):return [4,1]
    return [m for m in range(len(MODES)) if not ((ch==11 and m in (3,13)) or (ch==157 and m in (9,10,11)))]
def expected(mode,force):
    if mode>=12:mode-=10
    if mode in (10,11):return -2,0
    return [1,2,2,3,4,4,6,6,2,0][mode],106 if force else [106,114,234,114,490,490,490,490,114,0][mode]

class Lab:
    def __init__(self):
        self.ports={}
        self.buf={}
        self.crc={}
    def close(self):
        for i, p in self.ports.items():
            try:
                p.close()
            except Exception as exc:
                # A removed USB handle must not prevent peer cleanup or upload.
                print(f"Board {i} close failed: {exc}", file=sys.stderr)
        self.ports.clear()
    def cmd(self,i,cmd):
        self.extra=b''
        if i not in self.ports:
            p=self.ports[i]=open_port(PORTS[i],[4000000 if external_port else 115200,4000000,921600][i])
            p.timeout=.012
            self.cmd(i,'INFO')
        p=self.ports[i]
        if hasattr(p,'exchange'):
            buf=p.exchange(cmd)
            vals=list(map(int,buf.split(b'@LAB ')[-1].splitlines()[0].split()))
            if len(vals)!=9 or vals[0]!=i:raise ValueError('以太网设备编号不匹配')
            self.extra=buf.split(b'@LAB ')[0].strip()
            return vals
        p.reset_input_buffer()
        p.write(('\n'+cmd+'\n').encode())
        until=time.monotonic()+1.2
        buf=b''
        while time.monotonic()<until:
            buf+=p.read(p.in_waiting or 1)
            if b'@LAB ' in buf and b'\n' in buf.split(b'@LAB ')[-1]:
                vals=list(map(int,buf.split(b'@LAB ')[-1].splitlines()[0].split()))
                if vals[0]!=i or len(vals)!=9: raise ValueError((PORTS[i],vals))
                self.extra=buf.split(b'@LAB ')[0].strip()
                return vals
        raise TimeoutError((PORTS[i],cmd,buf[-100:]))
    def config(self,src,ch,mode,force,period):
        if mode==0:force=1  # S31 legacy RX otherwise repeats a stale buffer.
        if ch not in (1,6,11,157) or mode not in choices(ch) or src not in range(2 if ch==157 else 3) or force not in (0,1) or not 500<=period<=100000: raise ValueError('配置超出范围')
        self.src=src
        self.rx=[i for i in range(2 if ch==157 else 3) if i!=src]
        self.gen=secrets.randbits(31)
        self.states={}
        for i in [src]+self.rx:
            self.buf[i]=bytearray()
            self.crc[i]=0
            self.states[i]=self.cmd(i,f'CFG {src} {ch} {mode} {force} {period} {self.gen}')
            # IDF 6.1 sometimes validates a 5 GHz peer against the last 2.4 GHz
            # protocol mask. Warm up AX without starting TX, then retry once.
            if i==src and ch==157 and self.states[i][1]==0x3066:
                self.cmd(i,f'CFG {src} 11 4 0 {period} 0')
                self.states[i]=self.cmd(i,f'CFG {src} {ch} {mode} {force} {period} {self.gen}')
        return self.states
    def read(self,i,with_noise=False):
        p=self.ports[i]
        b=self.buf[i]
        b.extend(p.read(p.in_waiting))
        frames=[]
        while len(b)>=HEAD.size:
            if not b.startswith((b'C4IQ',b'C5IQ')):
                k=min((j for j in (b.find(b'C4IQ'),b.find(b'C5IQ')) if j>=0),default=-1)
                del b[:k if k>=0 else -3]
                continue
            _,gen,seq,ts,drop,n,fmt,ch,second,bad,rssi=HEAD.unpack_from(b)
            if not 0<n<=508:
                del b[:4]
                continue
            start=HEAD.size+int(b.startswith(b'C5IQ'))
            end=start+n
            if len(b)<end+4:break
            if zlib.crc32(b[:end])!=int.from_bytes(b[end:end+4],'little'):
                self.crc[i]+=1
                del b[:4]
                continue
            if gen==self.gen:
                row=(seq,ts,fmt,n,ch,second,rssi,bad,bytes(b[start:end]),drop)
                if with_noise:
                    noise=struct.unpack_from('b',b,HEAD.size)[0] if start>HEAD.size else None
                    row+=(noise,)
                frames.append(row)
            del b[:end+4]
        return frames

def probe(lab,src,ch,m,f,period=10000,ms=650):
    st=lab.config(src,ch,m,f,period)
    frames={i:[] for i in lab.rx}
    if not st[src][1] and any(not st[i][1] for i in lab.rx):
        time.sleep(.05)
        lab.cmd(src,f'RUN {ms}')
        until=time.monotonic()+ms/1000+.085
        while time.monotonic()<until:
            for i in lab.rx:frames[i].extend(lab.read(i))
            time.sleep(.003)
    stop=lab.cmd(src,'STOP')
    for i,v in frames.items():
        fmt,n,channel,sec=Counter(x[2:6] for x in v).most_common(1)[0][0] if v else (-1,0,0,0)
        good=[x for x in v if x[2:6]==(fmt,n,channel,sec) and not x[7]]
        exp,size=expected(m,f)
        nz=0
        zeros=''
        common=''
        if good:
            h=np.frombuffer(b''.join(x[8] for x in good),np.int8).reshape(len(good),-1,2)
            nz=int(np.any(h!=0,axis=(0,2)).sum())
            zeros=' '.join(map(str,np.where(~np.any(h!=0,axis=(0,2)))[0]))
            common=int(np.median(np.any(h!=0,axis=2).sum(axis=1)))
            if hasattr(lab,'samples'):
                np.savez_compressed(lab.samples/f'{ch}-{src}-{i}-{m}-{f}.npz',qi=h,seq=np.array([x[0] for x in good]),us=np.array([x[1] for x in good]))
        err=st[src][1] or st[i][1]
        verdict='CONFIG' if err else 'NO_CSI' if not v else 'FORMAT' if fmt!=exp or channel!=ch else 'LENGTH' if n not in (size,size+2) else 'WEAK' if len(good)<5 or nz<5 else 'OK'
        if m in (2,12) and good and sec!=(1 if ch==157 else 2):verdict='WIDTH'
        if verdict=='OK' and len({x[8] for x in good})<5:verdict='FROZEN'
        yield dict(ch=ch,tx=PORTS[src],rx=PORTS[i],mode=MODES[m],force=f,tx_error=st[src][1],rx_error=st[i][1],tx_sec=st[src][3],rx_sec=st[i][3],sent=stop[4],fail=stop[5],received=len(v),valid=len(good),fmt=fmt,length=n,second=sec,nonzero=nz,zero_indices=zeros,median_nonzero=common,crc=lab.crc[i],drops=v[-1][-1] if v else 0,result=verdict)

def matrix(dest):
    lab=Lab()
    lab.samples=Path(dest).with_suffix('')
    lab.samples.mkdir()
    try:
        with open(dest,'x',encoding='utf-8-sig',newline='') as file:
            w=None
            for ch,src in [(157,0),(157,1),(11,2),(11,0),(11,1)]:
                for mode in choices(ch):
                    for f in ([1] if mode==0 else [0] if mode in (9,10,11) else [0,1]):
                        try:
                            for row in probe(lab,src,ch,mode,f):
                                if w is None:
                                    w=csv.DictWriter(file,list(row))
                                    w.writeheader()
                                w.writerow(row)
                                file.flush()
                                print(ch,src,mode,f,row['rx'],row['result'],row['fmt'],row['length'],row['valid'],flush=True)
                        except Exception as e:
                            print(ch,src,mode,f,repr(e),flush=True)
                            lab.close()
                            time.sleep(1.6)
    finally:lab.close()
if __name__=='__main__':
    matrix(sys.argv[1])
