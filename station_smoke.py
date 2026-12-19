"""Acceptance on two dedicated test instances only, with real boards."""
import base64,json,time,http.client,hashlib
from pathlib import Path

def call(op,port=8785,**d):
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=6)
    conn.request('POST','/'+op,json.dumps(d),{'Origin':'http://127.0.0.1:'+str(port)})
    r=conn.getresponse()
    body=r.read()
    conn.close()
    if r.status!=200:raise RuntimeError(body.decode())
    if op.split('?')[0]=='api/frame':return json.loads(body.split(b'\n')[0])
    return json.loads(body)

def wait(predicate):
    for _ in range(50):
        s=call('state',8786)
        if predicate(s):return s
        time.sleep(.2)
    raise RuntimeError((s['nodes'],s['links'],s['error']))

if __name__=='__main__':
    print(call('state')['nodes'],flush=True)
    task=call('task',name='Acceptance only',bs=[0,0,1])['id']
    try:
        for src,ch,rx,decision in [(2,11,[0,1],'save'),(0,157,[1],'discard'),(1,6,[0],'discard')]:
            call('start',src=src,ch=ch,mode=4,force=0,period=10000,rx=rx)
            s=wait(lambda s:all(v['count']>150 for v in s['links'].values()))
            print(src,ch,s['links'],call('api/frame',8786)['state'],flush=True)
            call('record',8786,gen=s['cfg']['gen'],task=task,name='Test',xyz={'0':[1,0,1],'1':[2,0,1]},n=100)
            s=wait(lambda s:not s['shot'])
            p=s['points'][0]
            assert p['status']=='review' and p['task']==task
            print(p['id'],p['first'],p['last'],p['rssi'],flush=True)
            call(decision,id=p['id'])
            if decision=='save':
                data=call('download',8786,id=p['id'])
                assert len(data['frames'])==100
                for f in data['frames']:
                    assert f['0'][:2]==f['1'][:2]
                    for row in f.values():assert len(base64.b64decode(row[8]))==490
                deadline=time.monotonic()+25
                for node in 'AB':
                    path=Path(f'runs/test{node}/records/{data["hub"]}-point-{p["id"]}.json')
                    while not path.exists() and time.monotonic()<deadline:
                        call('state')
                        time.sleep(.3)
                    assert json.loads(path.read_bytes())==data
                    print(node,hashlib.sha256(path.read_bytes()).hexdigest(),flush=True)
            else:assert not any(x['id']==p['id'] for x in call('state')['points'])
    finally:call('stop')
