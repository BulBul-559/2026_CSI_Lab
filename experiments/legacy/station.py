"""CSI 实验台 · distributed capture, local UI and authenticated TLS node API."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qs,urlsplit
from experiments.legacy.station_core import Hub,pack,check
from experiments.legacy.station_node import Node

from csi_lab.resources import ROOT as BASE


def credentials(folder):
    cert=folder/'server.pem'
    key=folder/'server.key'
    pair=folder/'join.json'
    if not pair.exists():
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','730',
                        '-subj','/CN=csi-lab','-keyout',str(key),'-out',str(cert)],check=True,
                       env={**os.environ,'MSYS2_ARG_CONV_EXCL':'*'})
        pair.write_bytes(pack(dict(cert=cert.read_text(),token=secrets.token_hex(32))))
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,key)
    return ctx,json.loads(pair.read_bytes())['token']


def client(host,port,pair):
    auth=json.loads(Path(pair).read_bytes())
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname=False
    ctx.load_verify_locations(cadata=auth['cert'])
    local=threading.local()
    def call(op,d):
        conn=getattr(local,'conn',None)
        if not conn:
            conn=local.conn=http.client.HTTPSConnection(host,port,context=ctx,timeout=5)
        try:
            conn.request('POST','/'+op,pack(d),{'Authorization':'Bearer '+auth['token']})
            r=conn.getresponse()
            body=r.read()
            if r.status!=200:raise ValueError(body.decode()[:250])
            return body
        except Exception:
            conn.close()
            raise
    return call


def dispatch(hub,op,d):
    with hub.lock:
        if op=='frame':
            hub.tick()
            return hub.mon.snapshot(parse_qs(d['q']))
        result=hub.action(op,d)
    return pack(result)


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    timeout=10
    disable_nagle_algorithm=True
    def log_message(self,*args):pass

    def reply(self,data,mime='application/json',status=200):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','SAMEORIGIN')
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        return not self.server.token and self.headers.get('Host')==self.server.authority

    def do_GET(self):
        if not self.local():return self.send_error(403)
        if self.path=='/':
            return self.reply((BASE/'station.html').read_bytes(),'text/html; charset=utf-8')
        if self.path=='/live':
            return self.reply((BASE/'multi.html').read_bytes(),'text/html; charset=utf-8')
        self.send_error(404)

    def do_POST(self):
        if self.server.token:
            if not secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+self.server.token):
                return self.send_error(403)
        elif not self.local() or self.headers.get('Origin')!='http://'+self.server.authority:
            return self.send_error(403)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<=n<=8000000:return self.send_error(413)
            u=urlsplit(self.path)
            op=u.path[1:]
            if not self.server.token and op=='push':return self.send_error(403)
            d=json.loads(self.rfile.read(n)) if n else {}
            if op=='api/frame':op,d='frame',{'q':u.query}
            data=self.server.call(op,d)
            self.reply(data,'application/octet-stream' if op=='frame' else 'application/json')
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:
            self.reply(str(e).encode(),'text/plain; charset=utf-8',400)


def serve(host,port,call,ctx=None,token=None):
    server=ThreadingHTTPServer((host,port),Handler)
    server.call,server.token=call,token
    server.authority=f'{host}:{server.server_port}'
    if ctx:
        # Defer TLS handshake to worker threads.
        server.socket=ctx.wrap_socket(server.socket,server_side=True,do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--name',default=socket.gethostname())
    ap.add_argument('--data',type=Path,default=BASE/'station-data')
    ap.add_argument('--ui',type=int,default=8780)
    ap.add_argument('--port',type=int,default=8781)
    role=ap.add_mutually_exclusive_group()
    role.add_argument('--bind',help='Hub LAN IPv4 for TLS API')
    role.add_argument('--join',help='Hub IP')
    ap.add_argument('--pair',type=Path)
    ap.add_argument('--ports',help='0=COM13,1=COM9 or none. Default auto by USB serial.')
    a=ap.parse_args()
    check(re.fullmatch(r'[\w.-]{1,64}',a.name),'节点名仅支持字母、数字、点、下划线和短横线')
    ports=None
    if a.ports is not None:
        ports={} if a.ports=='none' else dict(x.split('=') for x in a.ports.split(','))
        check(all(k in ('0','1','2') and re.fullmatch('COM[0-9]+',v) for k,v in ports.items()),'串口映射错误')
    a.data.mkdir(parents=True,exist_ok=True)
    if a.join:
        call=client(a.join,a.port,a.pair or a.data/'join.json')
    else:
        hub=Hub(a.data)
        def call(op,d):return dispatch(hub,op,d)
        if a.bind:
            ctx,token=credentials(a.data)
            serve(a.bind,a.port,call,ctx,token)
    serve('127.0.0.1',a.ui,call)
    node=Node(a.name,ports,a.data,call)
    threading.Thread(target=node.run,daemon=True).start()
    print(f'CSI http://127.0.0.1:{a.ui}/',flush=True)
    while True:
        time.sleep(.5)
        if not a.join:
            with hub.lock:hub.tick()

if __name__=='__main__':main()
