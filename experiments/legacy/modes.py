"""Legacy CSI4 probe. Port discovery is only needed for a bench connection."""
import csv, time, sys
from functools import lru_cache
from pathlib import Path
from collections import Counter
import numpy as np
from serial.tools import list_ports
from csi_lab.hardware.protocol import MODES, FMT, HEAD, choices, expected, Lab as _Lab
from csi_lab.hardware.serial_io import open_port

@lru_cache(maxsize=1)
def bench_ports():
    external = next((p.device for p in list_ports.comports() if p.serial_number == "5C94142152"), None)
    return [external or "COM6", "COM9", "COM8"], external

def __getattr__(name):
    if name == "PORTS":
        return bench_ports()[0]
    if name == "external_port":
        return bench_ports()[1]
    raise AttributeError(name)

class Lab(_Lab):
    """Preserve automatic bench wiring for the original standalone tools."""
    def cmd(self, i, cmd):
        if i not in self.ports:
            ports, external = bench_ports()
            p = self.ports[i] = open_port(ports[i], [4000000 if external else 115200,4000000,921600][i])
            p.timeout = .012
            super().cmd(i, "INFO")
        return super().cmd(i, cmd)

def probe(lab,src,ch,m,f,period=10000,ms=650):
    PORTS = bench_ports()[0]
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
