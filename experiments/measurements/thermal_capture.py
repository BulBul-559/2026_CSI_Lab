"""Stream both C5 receivers to disk while keeping a bounded TX lease."""
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import time
import json
from experiments.legacy import radio

def capture(args):
    dest=args.out
    dest.mkdir(parents=True,exist_ok=False)
    def save(obj):
        (dest/'session.json').write_text(json.dumps(obj,indent=2))
    with ExitStack() as stack:
        raws=[stack.enter_context((dest/f'rx{i}.bin').open('wb',buffering=262144)) for i in (1,2)]
        notes=[stack.enter_context((dest/f'rx{i}.txt').open('w',encoding='ascii',errors='replace')) for i in (1,2)]
        txlog=stack.enter_context((dest/'tx.jsonl').open('w'))
        with radio.connect(args,capacity=100) as (tx,rx,before):
            if 'mc' not in before or before['mc'] < -10000:
                raise ValueError(before)
            for r,s,n in zip(rx,raws,notes):
                print(r.status,flush=True)
                if ' mc=' not in r.status or 'mc=-999999' in r.status:
                    raise ValueError('No valid chip temperature')
                r.record_file=s
                r.status_file=n
            def send(cmd):
                answer=radio.command(tx,cmd)
                print(json.dumps(answer),file=txlog,flush=True)
                return answer
            session=dict(duration=args.seconds, start=datetime.now().astimezone().isoformat(),before=before)
            save(session)
            start=time.monotonic()
            ctl=send('TX START 15')
            print(session['start'],ctl,flush=True)
            renew=5.
            report=2.
            tick=.25
            while tick<args.seconds:
                time.sleep(max(0,start+tick-time.monotonic()))
                if time.monotonic()>=start+args.seconds: break
                if any(r.error or (tick>4 and time.monotonic()-r.last>3) for r in rx):
                    raise RuntimeError([(r.name,r.status,r.error) for r in rx])
                if tick>=renew:
                    ctl=send('TX START 15')
                    renew+=5.
                else:
                    ctl=send('TX STATUS')
                if not ctl['active']: raise RuntimeError('TX interrupted')
                if tick>=report:
                    for s in raws:s.flush()
                    print(round(tick,2),ctl['mc'],ctl['accepted']-before['accepted'],
                          [(r.count,r.bad,r.status) for r in rx], flush=True)
                    report=30 if report==2 else report+30
                tick=max(tick+.25,time.monotonic()-start+.01)
            time.sleep(max(0,start+args.seconds-time.monotonic()))
            send('TX STOP')
            session.update(stop=datetime.now().astimezone().isoformat(),elapsed=time.monotonic()-start)
            time.sleep(.55)
            session['after']=send('TX STATUS')
            session['sent']=session['after']['accepted']-before['accepted']
            session['receivers']=[dict(name=r.name,records=r.count,crc=r.bad,status=r.status,error=r.error) for r in rx]
            save(session)
            print(json.dumps(session,indent=2),flush=True)
    for s,r in zip(raws,rx):
        assert Path(s.name).stat().st_size==r.count*radio.WIRE.size

if __name__=='__main__':
    p=radio.options()
    p.add_argument('--seconds',type=int,choices=range(5,3601),metavar='S',default=600)
    p.add_argument('--out',type=Path,required=True)
    capture(p.parse_args())
