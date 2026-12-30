"""One agent per PC. Map the USB adapter serial, not a machine-specific COM number."""
from csi_lab.board_info import query, verify_identity
from experiments.legacy.transport import Burst,ETH,Ethernet,KEY,wire_row
import json
import os
import secrets
import threading
import time
from pathlib import Path
from serial.tools import list_ports
from experiments.legacy import modes
from experiments.legacy.radio import open_port

SERIALS={'68B1A67CFFBCF0118841157148E9DE0F':'2','5C94142152':'0','5C94141790':'1'}


class Node:
    def __init__(self,name,ports,root,call):
        self.name=name
        self.fixed=ports
        self.root=Path(root)/'records'
        self.root.mkdir(exist_ok=True)
        self.call=call
        self.saved=0
        self.error=''
        self.sync_error=''
        self.todo=('',[])
        self.cfg=None
        self.lab=None
        self.session=None

    def discover(self):
        if self.fixed is not None:return self.fixed
        return {SERIALS[p.serial_number]:p.device for p in list_ports.comports() if p.serial_number in SERIALS}

    def mirror(self):
        while True:
            time.sleep(2)
            try:
                done=0
                uid,ids=self.todo
                for i in ids:
                    dest=self.root/f'{uid}-point-{int(i)}.json'
                    if not dest.exists():
                        raw=self.call('download',{'id':i})
                        data=json.loads(raw)
                        if data['hub']!=uid or data['id']!=i:raise ValueError('记录编号不匹配')
                        tmp=dest.with_suffix('.part')
                        tmp.write_bytes(raw)
                        os.replace(tmp,dest)
                    done+=1
                self.saved=done
                self.sync_error=''
            except Exception as e:
                self.sync_error='本机副本同步失败 '+str(e)

    def probe(self,ports):
        result={}
        for key,port in list(ports.items())+([('eth',ETH)] if KEY.exists() else []):
            i=2 if key=='eth' else int(key)
            lab=modes.Lab()
            try:
                lab.ports[i]=Ethernet() if key=='eth' else open_port(port,921600 if i==2 else 4000000)
                st=lab.cmd(i,'INFO')
                result[key]=dict(ok=not st[1],ch=st[2],temp=st[7]/1000,port=port)
            except Exception as e:
                result[key]=dict(ok=False,port=port,error=str(e)[:100])
            finally:lab.close()
        return result

    def close(self):
        lab=self.lab
        c=self.cfg
        if not lab:return
        b=c['bridge']
        try:
            if self.burst:
                try:self.burst.close()
                except Exception:pass
            if b in lab.ports:
                for _ in range(3):
                    lab.ports[b].write(b'HALT\n')
                    time.sleep(.045)
            for i in lab.ports:
                try:lab.cmd(i,'HOME')
                except Exception:pass
        finally:
            lab.close()
            self.cfg=self.lab=self.burst=None
            self.tx=None
            self.tele={}

    def command(self,i,line):
        st=self.lab.cmd(i,line)
        if st[1]:raise ValueError(f"{i} {line.split()[0]} 返回错误 {st[1]}")
        self.tele[str(i)]=dict(ch=st[2],temp=st[7]/1000,ok=st[4],fail=st[5],epoch=st[8])
        return st,self.lab.extra

    def configure(self,c,ports):
        self.cfg=c
        lab=self.lab=modes.Lab()
        lab.gen=c['gen']
        b=c['bridge']
        self.tx=c['src'] if c.get('txNode')==self.name else None
        self.rx=[i for i in c['rx'] if i not in c['cache'] and c['owners'][str(i)]==self.name]
        for i in self.rx+([] if self.tx is None else [self.tx]):
            if i==self.tx and c['path']=='ethernet':
                lab.ports[i]=Ethernet()
            else:
                lab.ports[i]=open_port(ports[str(i)],921600 if i==2 else 4000000)
                lab.ports[i].timeout=.012
            lab.buf[i]=bytearray()
            lab.crc[i]=0
            verify_identity({'firmware_id':i},query(lab,i,i))
            self.command(i,'HOME')
        if b in lab.ports:
            time.sleep(.45)
            verify_identity({'firmware_id':c['src']},query(lab,b,c['src']))
            self.command(b,'AIR {src} {ch} {mode} {period} {gen}'.format(**c))
        if self.tx is not None and c['cache']:
            time.sleep(.45)
            for i in c['cache']:
                verify_identity({'firmware_id':i},query(lab,self.tx,i))
            self.burst=Burst(c,self.command,lab.ports[self.tx])
            self.burst.arm()
        for i in lab.ports:
            line='CFG {src} {ch} {mode} {force} {period} {gen}'.format(**c)
            try:st,_=self.command(i,line)
            except ValueError:
                if i!=self.tx or c['ch']!=157:raise
                self.command(i,f'CFG {i} 11 4 0 10000 0')
                st,_=self.command(i,line)
            if st[2]!=c['ch'] or st[8]!=c['gen']:raise ValueError('配置失败 '+str(st))
        self.keep=0
        self.session=secrets.token_hex(8)
        self.last=time.monotonic()
        self.error=''

    def run(self):
        threading.Thread(target=self.mirror,daemon=True).start()
        arm=None
        scan=sync=0
        probe_id=0
        info={}
        n=0
        self.tele={}
        self.tx=self.burst=None
        ports={}
        while True:
            try:
                now=time.monotonic()
                if now>=scan:
                    found=self.discover()
                    if found!=ports:
                        info={}
                        ports=found
                    scan=now+2
                c=self.cfg
                rows={}
                crc={}
                if c:
                    b=c['bridge']
                    if self.burst:
                        self.burst.advance(arm,n,rows)
                        for i in self.burst.remote:crc[str(i)]=0
                    elif self.tx is not None and now>=self.keep:
                        st,_=self.command(self.tx,'RUN 3000')
                        if st[8]!=c['gen']:raise ValueError('发射机已重置')
                        self.keep=now+.9
                    if b in self.lab.ports and now>=self.keep:
                        self.lab.ports[b].write(b'KEEP\n')
                        self.keep=now+.75
                    for i in self.rx:
                        frames=self.lab.read(i,True)
                        if frames:self.last=now
                        rows[str(i)]=[wire_row(x) for x in frames]
                        crc[str(i)]=self.lab.crc[i]
                    if self.rx and not c['cache'] and now-self.last>5:
                        raise TimeoutError('5 秒无数据，正在重新连接。请检查发射板供电')
                q=dict(node=self.name,ports=ports,gen=c and c['gen'],session=self.session,arm=arm,rows=rows,crc=crc,
                       info=info,probe=probe_id,tele=self.tele,version=2,
                       burst=dict(phase=self.burst.phase,boards=self.burst.status,index=self.burst.index) if self.burst else None,
                       error=self.error or self.sync_error,sync=now>=sync,saved=self.saved)
                reply=json.loads(self.call('push',q))
                if 'archives' in reply:
                    self.todo=(reply['uid'],reply['archives'])
                    sync=now+5
                new=reply['cfg']
                if not new or (self.name not in new['owners'].values() and new.get('txNode')!=self.name):new=None
                if new!=c:
                    self.close()
                    self.error=''
                    if new:self.configure(new,ports)
                if not reply['cfg'] and (reply['probe']!=probe_id or not info and ports):
                    probe_id=reply['probe']
                    info=self.probe(ports)
                if reply['arm']!=arm and self.lab:
                    for i in self.rx:
                        self.lab.ports[i].reset_input_buffer()
                        self.lab.buf[i].clear()
                arm=reply['arm']
                n=reply['n']
                time.sleep(.012 if self.burst and arm else .025 if new else .35)
            except Exception as exc:
                self.error=str(exc)[:180]
                print(self.name,self.error,flush=True)
                try:self.close()
                except Exception:pass
                time.sleep(1)
