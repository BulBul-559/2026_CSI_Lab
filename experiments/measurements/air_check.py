"""Short radio-only acceptance test. Never opens the transmitter port."""
import sys,time,secrets
from experiments.legacy import modes

def test(src, ch, ids, mode=4):
    lab=modes.Lab()
    gen=lab.gen=secrets.randbits(30)+1
    bridge=ids[0]
    try:
        for i in ids:
            assert lab.cmd(i,'HOME')[1]==0
            lab.buf[i]=bytearray()
            lab.crc[i]=0
        print('relay',src,ch,lab.cmd(bridge,f'AIR {src} {ch} {mode} 10000 {gen}'),flush=True)
        for i in ids:
            print('rx',lab.cmd(i,f'CFG {src} {ch} {mode} 0 10000 {gen}'),flush=True)
        for j in range(6):
            lab.ports[bridge].write(b'KEEP\n')
            end=time.monotonic()+.8
            rows={i:[] for i in ids}
            while time.monotonic()<end:
                for i in ids:rows[i].extend(lab.read(i,True))
                time.sleep(.003)
            print(j,[(i,len(r),r[-1][:8] if r else None) for i,r in rows.items()],flush=True)
    finally:
        if bridge in lab.ports:
            for _ in range(3):
                lab.ports[bridge].write(b'HALT\n')
                time.sleep(.06)
        for i in lab.ports:lab.cmd(i,'HOME')
        lab.close()

if __name__=='__main__':
    src,ch,*ids=map(int,sys.argv[1:])
    test(src,ch,ids)
