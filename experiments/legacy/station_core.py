"""Single writer for distributed CSI. All transitions run under Hub.lock."""
import base64
import json
import math
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import zlib
from collections import deque, OrderedDict
from types import SimpleNamespace

from experiments.legacy.multi_view import LabFrame, Monitor, NAMES
from experiments.legacy.modes import choices, expected, MODES

NAMES[:2] = ['C5 外置 A','C5 外置 B']


def check(ok, message):
    if not ok:
        raise ValueError(message)


def xyz(v):
    check(isinstance(v,list) and len(v)==3 and all(type(x) in (int,float) and math.isfinite(x) for x in v),'请填写完整的 XYZ 坐标')
    return v


def label(s):
    check(isinstance(s,str) and 0<len(s.strip())<=80,'名称需为 1–80 个字符')
    return s.strip()


def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def pack(v):
    return json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


class Hub:
    def __init__(self, root):
        self.lock=threading.RLock()
        self.db=sqlite3.connect(Path(root)/'lab.sqlite',check_same_thread=False)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY, uid TEXT);
          INSERT OR IGNORE INTO identity VALUES(1,lower(hex(randomblob(8))));
          CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, name TEXT, bs TEXT, created TEXT);
          CREATE TABLE IF NOT EXISTS points(id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, meta TEXT, raw BLOB);
        """)
        self.uid=self.db.execute('SELECT uid FROM identity').fetchone()[0]
        self.probe=secrets.randbits(30)+1
        self.mon=Monitor()
        self.cfg=None
        self.nodes={}
        self.rx={}
        self.shot=None
        self.pending=OrderedDict()
        self.seen={}
        self.lease=0
        self.last_error=''

    def online(self):
        return {k:v for k,v in self.nodes.items() if time.monotonic()-v['seen']<3}

    def tick(self):
        now=time.monotonic()
        if self.shot and (not set(self.shot['sessions']).issubset(self.online()) or
                          (not self.cfg['cache'] and any(now-r.last>2.5 for r in self.rx.values()))):
            self.shot=None
            self.pending.clear()
            self.last_error='接收中断，本次录制已取消，请在连接稳定后重采'
        if self.shot and now>self.shot['deadline']:
            self.shot=None
            self.last_error='采集超时，未写入残缺测点。检查接收状态后重采'
        if self.cfg and now>self.lease and not self.shot:
            self.stop()

    def stop(self):
        self.cfg=None
        self.mon.requested=False
        self.mon.stream=None
        self.pending.clear()

    def start(self,d):
        check(not self.shot,'请先取消当前采集')
        s,ch,m,f,p=[int(d[k]) for k in ('src','ch','mode','force','period')]
        ids=sorted(set(map(int,d['rx'])))
        check(s in (0,1,2) and ids and set(ids)<={0,1} and s not in ids,'请选择不同的收发板')
        check(ch in (1,6,11,157) and not (ch==157 and s==2) and m in choices(ch)
              and expected(m,f)[1] and f in (0,1) and 500<=p<=100000,'不支持该配置')
        if m==0:f=1
        nodes=self.online()
        path=d.get('path','air')
        cache=sorted(set(map(int,d.get('cache',[]))))
        check(path in ('air','usb','ethernet') and set(cache)<=set(ids),'控制链路选择无效')
        check(not cache or path!='air','无线缓存需要有线发射板转发')
        tx=None
        tx_port=None
        if path!='air':
            if path=='ethernet':
                check(s==2,'仅 S31 支持 RJ45')
                candidates=[k for k,v in nodes.items() if v['info'].get('eth',{}).get('ok')]
            else:candidates=[k for k,v in nodes.items() if str(s) in v['ports']]
            check(len(candidates)==1,'发射板未连接或重复，请在待机时检测设备')
            tx=candidates[0]
            tx_port='169.254.195.90' if path=='ethernet' else nodes[tx]['ports'][str(s)]
        owners={}
        for i in ids:
            if i in cache:
                owners[str(i)]=tx
                continue
            found=[k for k,v in nodes.items() if str(i) in v['ports']]
            check(len(found)==1,'接收板离线或被多个节点重复声明')
            owners[str(i)]=found[0]
        if path!='air':
            check(all(nodes[k]['version']>=2 for k in set(owners.values())|{tx}),'请先更新参与节点')
        gen=secrets.randbits(30)+1
        self.cfg=dict(src=s,ch=ch,mode=m,phy=MODES[m],force=f,period=p,rx=ids,gen=gen,
                      owners=owners,bridge=ids[0] if path=='air' else None,path=path,txNode=tx,txPort=tx_port,cache=cache,
                      ports={i:('ESP-NOW' if int(i) in cache else nodes[k]['ports'][i]) for i,k in owners.items()})
        self.lease=time.monotonic()+15
        self.rx={}
        self.seen={}
        for i in ids:
            name=owners[str(i)]+' / '+self.cfg['ports'][str(i)]
            self.rx[i]=SimpleNamespace(name=name,number=i,rows=deque(maxlen=4200),last=0,reference=None,
                                        count=0,bad=0,fmt='',wrong=0,temp=0)
            self.seen[i]=OrderedDict()
        self.mon.settings=(s,ch,m,f,p)
        self.mon.requested=True
        self.mon.stream=(self.mon.settings,list(self.rx.values()))
        self.last_error=''

    def ingest(self,d):
        key=label(d['node'])
        now=time.monotonic()
        self.nodes[key]=dict(seen=now,ports=d['ports'],error=d.get('error',''),gen=d.get('gen'),saved=d.get('saved',0),session=d.get('session'),
                             version=d.get('version',1),info=d.get('info',{}),tele=d.get('tele',{}),burst=d.get('burst'),probe=d.get('probe'))
        c=self.cfg
        if self.shot and key in self.shot['sessions'] and (d.get('gen')!=c['gen'] or
                self.shot['sessions'][key]!=d.get('session')):
            self.shot=None
            self.pending.clear()
            self.last_error='接收节点重新连接，已取消本次录制，请重采'
        if c and c['gen']==d.get('gen'):
            fmt,size=expected(c['mode'],c['force'])
            for k,rows in d['rows'].items():
                i=int(k)
                if c['owners'].get(k)!=key:continue
                r=self.rx[i]
                r.bad=d['crc'][k]
                for row in rows:
                    seq,ts,actual,n,ch,sec,rssi,bad,encoded,drop,noise=row
                    data=base64.b64decode(encoded,validate=True)
                    if (bad or fmt!=actual or ch!=c['ch'] or n not in (size,size+2) or len(data)!=n
                        or (c['mode'] in (2,12) and sec!=(1 if ch==157 else 2))):
                        r.wrong+=1
                        continue
                    pair=(seq,ts)
                    seen=self.seen[i]
                    if pair in seen:continue
                    seen[pair]=True
                    if len(seen)>5000:seen.popitem(last=False)
                    fr=LabFrame(seq,ts,0,drop,rssi,bad,data[:size],noise)
                    if r.reference is None:r.reference=fr
                    r.fmt=f"{c['phy']} · {n} B · CH {ch}"
                    r.count+=1
                    r.last=now
                    r.rows.append(fr)
                    if self.shot and d.get('arm')==self.shot['id']:
                        parts=self.pending.setdefault(pair,{})
                        parts[k]=row
                        if len(parts)==len(self.rx):
                            self.shot['frames'].append(self.pending.pop(pair))
                            if len(self.shot['frames'])>=self.shot['n']:self.finish()
                        if len(self.pending)>5000:self.pending.popitem(last=False)
        if (self.shot and c['cache'] and key==c['txNode'] and d.get('arm')==self.shot['id']
                and (d.get('burst') or {}).get('phase')=='已回传'):
            self.last_error=f"仅收到 {len(self.shot['frames'])}/{self.shot['n']} 对有效报文，未保存，请重采"
            self.shot=None
            self.pending.clear()
        out=dict(cfg=c,arm=self.shot and self.shot['id'],n=self.shot['n'] if self.shot else 0,probe=self.probe)
        if d.get('sync'):
            out['uid']=self.uid
            out['archives']=[i for i,m in self.db.execute("SELECT id,meta FROM points WHERE status='saved'")
                             if key in json.loads(m)['radio']['owners'].values()]
        return out

    def record(self,d):
        check(self.cfg and not self.shot,'请先启动接收，或等待当前采集完成')
        check(d['gen']==self.cfg['gen'],'收发配置已改变，请核对后再录制')
        check(not self.db.execute("SELECT 1 FROM points WHERE status='review'").fetchone(),'请先处理待确认记录')
        c=self.cfg
        participants=set(c['owners'].values())
        if c['txNode']:participants.add(c['txNode'])
        check(participants.issubset(self.online()),'节点离线')
        if c['cache']:
            burst=self.nodes[c['txNode']]['burst']
            check(burst and burst['phase']=='就绪','无线缓存尚未就绪')
            check(type(d['n']) is int and d['n']<=min(burst['boards'][str(i)]['capacity'] for i in c['cache']),'超出无线板可用容量')
        else:check(all(time.monotonic()-r.last<1.5 for r in self.rx.values()),'仍在等待有效 CSI')
        sessions={k:self.nodes[k]['session'] for k in participants}
        check(all(self.nodes[k]['gen']==self.cfg['gen'] for k in sessions),'正在重连，请稍候')
        task=self.db.execute('SELECT id,name,bs FROM tasks WHERE id=?',(d['task'],)).fetchone()
        check(task,'请选择任务')
        n=d['n']
        check(type(n) is int and 1<=n<=5000,'每次采集 1–5000 包')
        self.pending.clear()
        meta=dict(task=task[0],task_name=task[1],bs=json.loads(task[2]),name=label(d['name']),
                  xyz={str(i):xyz(d['xyz'][str(i)]) for i in self.rx},unit='m',radio=self.cfg,
                  started=stamp(),note=str(d.get('note',''))[:500])
        self.shot=dict(id=secrets.token_hex(8),n=n,meta=meta,frames=[],sessions=sessions,
                       deadline=time.monotonic()+max(60 if c['cache'] else 15,5*n*self.cfg['period']/1e6))
        self.last_error=''

    def finish(self):
        shot=self.shot
        frames=shot['frames']
        first=str(next(iter(self.rx)))
        frames.sort(key=lambda x:x[first][0])
        meta=dict(shot['meta'],n=len(frames),ended=stamp(),first=frames[0][first][0],last=frames[-1][first][0],
                  rssi={k:round(sum(f[k][6] for f in frames)/len(frames),2) for k in frames[0]})
        with self.db:
            self.db.execute("INSERT INTO points(status,meta,raw) VALUES('review',?,?)",
                            (pack(meta).decode(),zlib.compress(pack(frames),1)))
        self.shot=None
        self.pending.clear()

    def archive(self,i):
        rec=self.db.execute("SELECT meta,raw FROM points WHERE id=? AND status='saved'",(i,)).fetchone()
        check(rec,'无此已保存测点')
        return dict(version=1,hub=self.uid,id=i,meta=json.loads(rec[0]),fields='seq tx_us fmt bytes ch secondary rssi invalid qi_base64 drops noise_floor'.split(),
                    frames=json.loads(zlib.decompress(rec[1])))

    def action(self,op,d):
        self.tick()
        if op=='push':return self.ingest(d)
        if op=='download':return self.archive(d['id'])
        if op=='probe':
            check(not self.cfg,'请先停止收发再检测设备')
            self.probe+=1
        elif op=='start':self.start(d)
        elif op=='stop':
            check(not self.shot,'请先取消采集')
            self.stop()
        elif op=='task':
            with self.db:
                cur=self.db.execute('INSERT INTO tasks(name,bs,created) VALUES(?,?,?)',(label(d['name']),json.dumps(xyz(d['bs'])),stamp()))
            return dict(id=cur.lastrowid)
        elif op=='record':self.record(d)
        elif op=='cancel':
            check(self.shot and d['id']==self.shot['id'],'采集已结束')
            self.shot=None
            self.pending.clear()
        elif op in ('save','discard'):
            with self.db:
                sql="UPDATE points SET status='saved'" if op=='save' else 'DELETE FROM points'
                check(self.db.execute(sql+" WHERE id=? AND status='review'",(d['id'],)).rowcount,'记录已处理')
        elif op=='state':
            self.lease=time.monotonic()+15
            return dict(nodes=self.online(),cfg=self.cfg,error=self.last_error,probe=self.probe,
                links={i:dict(count=r.count,bad=r.bad,wrong=r.wrong,rssi=r.rows[-1].rssi if r.rows else None,
                              live=time.monotonic()-r.last<1.5) for i,r in self.rx.items()} if self.cfg else {},
                shot=self.shot and dict(id=self.shot['id'],n=self.shot['n'],count=len(self.shot['frames']),meta=self.shot['meta']),
                tasks=[dict(id=i,name=name,bs=json.loads(bs)) for i,name,bs in self.db.execute('SELECT id,name,bs FROM tasks ORDER BY id DESC')],
                points=[dict(id=i,status=s,**json.loads(m)) for i,s,m in self.db.execute('SELECT id,status,meta FROM points ORDER BY id DESC')])
        else:raise ValueError('未知操作')
        return {}
