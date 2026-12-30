import time, datetime as dt, json, sys, urllib.request
from pathlib import Path
from experiments.measurements import phase_capture as pc
from experiments.legacy.radio import options
root = Path('runs/static-1215')
root.mkdir(exist_ok=False)
url='http://127.0.0.1:8768'
def post(action):
    urllib.request.urlopen(urllib.request.Request(url+'/api/'+action,data=b'',headers={'Origin':url}),timeout=3).close()
def stamp():
    return dt.datetime.now().astimezone().isoformat(timespec='milliseconds')
try:
    resume=not json.load(urllib.request.urlopen(url+'/api/status',timeout=3))['paused']
except OSError:
    resume=False
if resume: post('pause')
records=[]
orig=pc.command
deadline=time.monotonic()+max(0,dt.datetime.fromisoformat(sys.argv[1]).timestamp()-time.time())
def timed(port,cmd):
    global deadline
    if cmd.startswith('TX START'):
        time.sleep(max(0,deadline-time.monotonic()))
        rec={'start':stamp()}
        out=orig(port,cmd)
        deadline=time.monotonic()+90
        records.append(rec)
        print(rec,flush=True)
        return out
    out=orig(port,cmd)
    records[-1]['stop_ack']=stamp()
    return out
pc.command=timed
try:
    for i in range(1,4):
        time.sleep(max(0,deadline-time.monotonic()-3))
        args=options().parse_args([])
        args.seconds=30
        args.out=root/f'run{i}'
        pc.collect(args)
        (root/'times.json').write_text(json.dumps(records,indent=2))
finally:
    if resume: post('start')
