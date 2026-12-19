"""Run python multi_view.py for the CSI4 firmware. No transmission until Apply."""
import threading, time, json
import numpy as np
from collections import deque,namedtuple
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from modes import Lab,PORTS,MODES,FMT,expected,choices,Path
from viewer import render
from spatial import differential
from radio import Frame
LabFrame=namedtuple('LabFrame',(*Frame._fields,'noise_floor'))

ROOT=Path(__file__).resolve().parent
def load_template(path):
    k,x,deg,re,im=np.loadtxt(path,delimiter=',',skiprows=1).T
    tones=np.r_[np.arange(-122,-1),np.arange(2,123)]
    if not np.array_equal(k,tones) or not np.allclose(x,k/128) or not np.all(np.abs(deg)<180):
        raise ValueError('模板频点或相位无效')
    rotation=np.exp(-1j*np.deg2rad(deg))
    if not np.allclose(rotation,re+1j*im,atol=1e-7):
        raise ValueError('模板复数系数无效')
    factor=np.ones(245,np.complex64)
    factor[tones+122]=rotation
    factor.flags.writeable=False
    return factor

try:
    TEMPLATE=load_template(ROOT/'he20_com13.csv')
except (OSError,ValueError) as exc:
    print('COM13 模板不可用',exc)
    TEMPLATE=None

ORIGIN='http://127.0.0.1:8770'
NAMES=['C5 板载','C5 外置','S31']
if PORTS[0]!='COM6':
    NAMES[:2]=['C5 外置 A','C5 外置 B']
class Monitor:
    def __init__(self):
        self.settings=(2,11,4,0,10000)
        self.change=threading.Event()
        self.lock=threading.Lock()
        self.requested=False
        self.lease=0
        self.error=''
        self.stream=None
    def run(self):
        while True:
            self.change.wait()
            self.change.clear()
            self.stream=None
            if not self.requested:continue
            lab=Lab()
            try:
                settings=self.settings
                src,ch,m,f,period=settings
                status=lab.config(*settings)
                for i,s in status.items():
                    if s[1] or s[2]!=ch:raise RuntimeError(f'{PORTS[i]} 配置失败 {s}')
                rx=[SimpleNamespace(name=PORTS[i],number=i,rows=deque(maxlen=4200),last=0,reference=None,
                        count=0,bad=0,fmt='',wrong=0,temp=status[i][7]/1000) for i in lab.rx]
                self.stream=(settings,rx)
                fmt,size=expected(m,f)
                renewal=0
                while not self.change.is_set() and self.requested and time.monotonic()<self.lease:
                    now=time.monotonic()
                    if now>=renewal:
                        reply=lab.cmd(src,'RUN 3000')
                        if reply[1]:raise RuntimeError(str(reply))
                        renewal=now+1
                    for r in rx:
                        for seq,ts,actual,n,primary,sec,rssi,bad,data,drop,noise in lab.read(r.number,with_noise=True):
                            r.fmt=f'{FMT[actual] if actual<len(FMT) else actual} · {n} B · CH {primary}'
                            if (actual!=fmt or n not in (size,size+2) or primary!=ch or bad or
                                    (m in (2,12) and sec!=(1 if ch==157 else 2))):
                                r.wrong+=1
                                continue
                            fr=LabFrame(seq,ts,0,drop,rssi,bad,data[:size],noise)
                            if r.reference is None:r.reference=fr
                            r.count+=1
                            r.rows.append(fr)
                            r.last=now
                        r.bad=lab.crc[r.number]
                        if now-r.last>1.1:r.rows.clear()
                    time.sleep(.002)
            except Exception as exc:
                self.error=str(exc)
            finally:
                if lab.src in lab.ports:
                    try:lab.cmd(lab.src,'STOP')
                    except Exception:pass
                lab.close()
                if not self.change.is_set():self.requested=False
    def snapshot(self,q):
        stream=self.stream
        settings,rx=stream or (self.settings,[])
        src,ch,m,f,period=settings
        width=expected(m,f)[1]//2
        spatial = src==2 and ch in (1,6,11) and width and len(rx)==2 and q.get('spatial')==['1']
        compatible=src==2 and ch in (1,6,11) and m==4 and not f and width==245
        factor=TEMPLATE if compatible and q.get('template')==['1'] else None
        if spatial:
            # Both views must end at the same packet even while more frames arrive.
            rx=[SimpleNamespace(**{**vars(r),'rows':r.rows.copy()}) for r in rx]
        meta,pixels=render(rx,q,width,factor) if rx and width else ({},b'')
        meta.update(templateLoaded=TEMPLATE is not None,templateAllowed=compatible,templateOn=factor is not None)
        if spatial:
            meta['spatial']=differential(rx)
        warns=[]
        for r in rx:
            if r.wrong:warns.append(f'{r.name} 已排除 {r.wrong} 条格式不符或无效的数据')
            rows=r.rows.copy()
            if len(rows)>=10 and len({x.tones for x in list(rows)[-10:]})==1:warns.append(r.name+' CSI 重复')
        if not width:warns.append('该模式在实测中没有 CSI 输出，仅用于验证发送。')
        live=sum(time.monotonic()-r.last<1 for r in rx)
        state='双路接收中' if live==2 else '单路接收中' if live else '等待 CSI'
        if self.change.is_set() or not stream:state='正在配置'
        meta.update(tx=NAMES[src]+' '+PORTS[src],period=period,settings=settings,paused=not self.requested,
          state=state,width=width,error=self.error or ' · '.join(warns),
          links=[dict(name=NAMES[r.number],port=r.name,fmt=r.fmt) for r in rx])
        return json.dumps(meta,ensure_ascii=False).encode()+b'\n'+pixels
mon=Monitor()
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,data,mime='application/octet-stream'):
        self.send_response(200)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.path=='/':
            html=(ROOT/'multi.html').read_text(encoding='utf8')
            if PORTS[0]!='COM6':
                html=html.replace('COM6 板载 − COM9 外置',f'{PORTS[0]} 外置 A − COM9 外置 B')
                html=html.replace("'板载天线','外置天线'","'外置 A','外置 B'")
                html=html.replace("'C5 板载 · COM6','C5 外置 · COM9'",f"'C5 外置 A · {PORTS[0]}','C5 外置 B · COM9'")
                html=html.replace("$('#sender').value=five?'0':'2'","$('#sender').options[0].disabled=true;$('#sender').value=five?'1':'2'")
            return self.reply(html.encode(),'text/html; charset=utf-8')
        if self.path=='/matrix.csv':return self.reply((ROOT/'runs/modes4.csv').read_bytes(),'text/csv')
        self.send_error(404)
    def do_POST(self):
        if self.headers.get('Origin')!=ORIGIN or self.headers.get('Host')!='127.0.0.1:8770':
            return self.send_error(403)
        u=urlsplit(self.path)
        q=parse_qs(u.query)
        if u.path=='/api/frame':
            mon.lease=time.monotonic()+4
            with mon.lock:return self.reply(mon.snapshot(q))
        if u.path=='/api/start':
            try:
                s,c,m,f,p=[int(q[k][0]) for k in ('src','ch','phy','force','period')]
                if c not in (1,6,11,157) or m not in choices(c) or s not in range(2 if c==157 else 3) or f not in (0,1) or not 500<=p<=100000:raise ValueError()
            except (KeyError,ValueError):return self.send_error(400)
            mon.settings=s,c,m,1 if m==0 else f,p
            mon.lease=time.monotonic()+4
            mon.error=''
            mon.requested=True
        elif u.path=='/api/pause':mon.requested=False
        else:return self.send_error(404)
        mon.change.set()
        self.reply(b'OK')
if __name__=='__main__':
    server=ThreadingHTTPServer(('127.0.0.1',8770),Handler)
    threading.Thread(target=mon.run,daemon=True).start()
    print(ORIGIN,flush=True)
    server.serve_forever()
