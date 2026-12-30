from experiments.analysis.watch_plots import *
from experiments.analysis.watch_analyze import blocks
def dev(z):return rms(z-np.median(z,0))
def fit(z,q):
    q=q-q.mean()
    return z-z.mean(-1,keepdims=True)-(z@q/(q@q))[...,None]*q
def pct(x):return np.round(np.percentile(x,[5,50,95]),2)
out=[]
for port in ports:
    for c in chs:
        ids=idx(port,c)
        a=A[ids];z=Z[ids]
        ampdev=dev(a)
        dt=dev(z)
        edge=k<-80
        r={'port':port,'ch':c}
        for key,region in [('whole',k!=0),('inner',abs(k)<=96),('left',k<0),('right',k>0),('no_low',~edge)]:
            u=fit(z[:,region],k[region])
            r[key+'_dev']=np.median(dev(u))
            r[key+'_dev95']=np.percentile(dev(u),95)
        for key in ['noise','rssi','txT','rxT','amp_min','amp_span','start','end','within','within95','jumps','clip']:
            v=g(ids,key)
            r[key+'_min']=min(v);r[key+'_max']=max(v)
        for field in ['fixed','time_dev','amp_dev','amp_span','within','rssi','noise','rxT','txT']:
            v=g(ids,field)
            for item in chs:
                q=v[g(ids,'prev')==item]
                r[field+'_from'+str(item)]=np.median(q) if len(q) else ''
        r['amp_phase_changes']=corr(rms(np.diff(a,axis=0)),rms(np.diff(z,axis=0)))
        r['phase_span']=corr(dt,g(ids,'amp_span'))
        r['phase_noise']=corr(dt,g(ids,'noise'))
        r['phase_rssi']=corr(dt,g(ids,'rssi'))
        r['low_amp']=np.median(a[:,edge])
        r['high_amp']=np.median(a[:,k>80])
        r['low_jitter']=np.median(dev(z[:,edge]))
        r['high_jitter']=np.median(dev(z[:,k>80]))
        r['low_amp_phase']=corr(a[:,edge].mean(1),rms(z-t))
        r['phase_template_amp']=corr(g(ids,'fixed'),g(ids,'amp_span'))
        r['phase_amp_dev']=corr(dt,ampdev)
        r['phase_amp_1st']=corr(dt[:len(dt)//2],ampdev[:len(dt)//2])
        r['phase_amp_2nd']=corr(dt[len(dt)//2:],ampdev[len(dt)//2:])
        out.append(r)
        print(port,c,'dev, inner, no_low, low/high jitter, low/high amp, r_amp, r_step, r_low',np.round([r[j] for j in 'whole_dev inner_dev no_low_dev low_jitter high_jitter low_amp high_amp phase_amp_dev amp_phase_changes low_amp_phase'.split()],2))
        if c==11:
            print('noise rss rxT txT span minK',*[pct(g(ids,y)) for y in ['noise','rssi','rxT','txT','amp_span','min_k']])
            print('fixed/prev',r['fixed_from1'],r['fixed_from6'],'dev/prev',r['time_dev_from1'],r['time_dev_from6'],'start/end',pct(g(ids,'start')-g(ids,'end')))
            print('phase95 clean',pct(dt[(g(ids,'crc')==0)&(g(ids,'used')>=165)]))
save('checks.csv',out)
for c in chs:
    i,j=[idx(port,c) for port in ports]
    print(c,'two rx fixed/time_dev/amp/RSSI',np.round([corr(g(i,y),g(j,y)) for y in ['fixed','time_dev','amp_dev','rssi']],2))
print('paired/sent',sum(b['paired'] for b in blocks),sum(b['sent'] for b in blocks),'CRC',sum(sum(b['crc'].values()) for b in blocks))
