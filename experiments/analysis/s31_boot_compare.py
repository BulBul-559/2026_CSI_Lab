from experiments.analysis.phase_plot import np,plt,Path,style
import hashlib,json,csv
from itertools import combinations
p=Path('runs/s31boot1217')
prior=Path('runs/positions1217')
ref=prior/'COM13.csv'
assert hashlib.sha256(ref.read_bytes()).hexdigest()=='d406df8ae13139782da3faa60858bd04dcb4a34f4a5e76b8ac08202dae92939d'
k,x,t,*_=np.loadtxt(ref,delimiter=',',skiprows=1).T
def rms(z):return np.sqrt(np.mean(z**2,axis=-1))
def read(d,r,c):
    with np.load(d/f'r{r}-{c}.npz') as a:
        q=a['qi']
        h=(q[...,1]+1j*q[...,0])[...,(k+122).astype(int)]
        good=(h!=0).all(axis=(0,2))
        u=np.unwrap(np.angle(h[:,good]),axis=-1)
        z=np.rad2deg(u-u.mean(-1,keepdims=True)-(u@k/(k@k))[...,None]*k)
        return z,a['rssi'][:,good]
chs=[1,6,11]
ports=['COM13','COM9']
dirs={'pre':Path('runs/boot1217/B3c')}
dirs.update({q.name:q for q in sorted(p.glob('S*')) if q.is_dir() and (q/'r3-11.npz').exists()})
T={}; C={}; stats=[];bych=[]
old=np.genfromtxt(prior/'templates/all.csv',delimiter=',',names=True)
for name,d in dirs.items():
    m=json.loads((d/'summary.json').read_text())
    assert len(m)==9 and all(a['mode']=='HE SU' and a['ports']==['COM13','COM9','COM8'] for a in m)
    if name!='pre':
        initial=json.loads((d/'initial.json').read_text())
        assert initial['COM13'][-1]==initial['COM9'][-1]==prev
        assert initial['COM8'][-1]==(prev if name.endswith('c') else 0)
    prev=m[-1]['settings']['2'][-1]
    data={(r,c):read(d,r,c) for r in range(1,4) for c in chs}
    full=np.concatenate([v[0] for v in data.values()],axis=1)
    y=T[name]=np.median(full,axis=1)

    repeat=np.max([rms(a-b) for a,b in combinations([np.median(np.concatenate([data[r,c][0] for c in chs],axis=1),axis=1) for r in (1,2,3)],2)],axis=0)
    print(name,m[0]['start'],sum(a['paired'] for a in m),full.shape[1],sum(sum(a['crc'].values()) for a in m))
    for c in chs:
        z=C[name,c]=np.median(np.concatenate([data[r,c][0] for r in range(1,4)],axis=1),axis=1)
        rss=np.median(np.concatenate([data[r,c][1] for r in range(1,4)],axis=1),axis=1)
        for i,port in enumerate(ports):bych.append([name,port,c,rss[i],rms(z[i]-t),rms(z[i]-C['pre',c][i]),rms(z[i]-C['S1',c][i]) if 'S1' in T else 0])
    for i,port in enumerate(ports):
        vals=[rms(y[i]-t),np.corrcoef(y[i],t)[0,1],rms(y[i]-T['pre'][i]),rms(y[i]-T['S1'][i]) if 'S1' in T else 0,repeat[i],np.median([a['settings'][str(i)][7] for a in m])/1000,rms(y[i]-old['old_'+port])]
        print(port,np.round(vals,4))
        stats.append([name,port,m[0]['start'],full.shape[1],*vals])
def save(file,h,rows):
    with open(p/file,'w',newline='') as f:
        w=csv.writer(f);w.writerow(h.split(','));w.writerows(rows)
save('summary.csv','session,device,time,n,vs_fixed_deg,r,vs_pre_deg,vs_S1_deg,max_repeat_deg,median_temp_C,vs_own_initial_deg',stats)
save('channel.csv','session,device,ch,rssi,vs_fixed_deg,vs_pre_deg,vs_S1_deg',bych)
save('templates.csv','k,normalized,fixed_deg,'+','.join(f'{n}_{port}' for n in T for port in ports),zip(k,x,t,*np.vstack(list(T.values()))))
fig,axs=plt.subplots(3,2,figsize=(13,9),sharex=True,sharey='row')
colors=['#8994a2','#1166ab','#16a2bf','#d46012','#00846b','#724fba','#bc386a','#637c1a']
def line(ax,y,label,color,ls):
    for s in (k<0,k>0):
        ax.plot(k[s],y[s],ls,color=color,lw=1.8,label=label if s[0] else None)
for i,port in enumerate(ports):
    for row,ax in enumerate(axs[:,i]):
        style(ax)
        ax.set_xlim(-124,124)
        ax.set_xticks([-122,-61,0,61,122])
        ax.axhline(0,color='#7f8c9a',lw=.65)
        if row==0:ax.set_title(port+['   近端','   遮挡端'][i],loc='left')
        if row==2:ax.set_xlabel('子载波索引')
        if not i:ax.set_ylabel(['相位模板 (°)','相对固定模板 (°)','相对首次上电 S1 (°)'][row])
        for n,col in zip(T,colors):
            if row==2 and n in ('S1','pre'):continue
            base=[0,t,T['S1'][i]][row]
            line(ax,T[n][i]-base,{'pre':'上轮末次','control':'S1 通电复测'}.get(n,n.replace('c',' 再测')),col,'--' if n=='control' or n.endswith('c') else '-')
        if row==0:line(ax,t,'固定 COM13 模板','#162b40',':')
fig.suptitle('S31 单独重新上电后的相位模板   /   HE20',y=.99,fontsize=18)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.955),ncol=5,frameon=False)
fig.subplots_adjust(top=.84,left=.07,right=.98,bottom=.108,hspace=.14,wspace=.06)
fig.text(.5,.022,'每组汇总 CH1、6、11 三轮实测报文，逐子载波取相位残差中位数   |   每行左右共用纵轴',ha='center')
fig.savefig(p/'compare.png',dpi=150)
plt.close(fig)
series=list(T)[1:]
save('pairs.csv','a,b,COM13_deg,COM9_deg',[[a,b,*rms(T[a]-T[b])] for a,b in combinations(series,2)])
for a,b in combinations(series,2):
    print(a,b,np.round(rms(T[a]-T[b]),3))
starts=[n for n in series if not n.endswith('c')]
if len(starts)>1:
    for label,pairs in [('between',list(combinations(starts,2))),('within',[(n,n+'c') for n in starts if n+'c' in T])]:
        if pairs:
            print(label,np.mean([rms(T[a]-T[b]) for a,b in pairs],axis=0))
            for c in chs:print(c,np.round(np.mean([rms(C[a,c]-C[b,c]) for a,b in pairs],axis=0),2))
print('total',sum(row[3] for row in stats if row[0]!='pre' and row[1]=='COM13'))
labels=['上轮','S1','S1 再测','S2','S2 再测','S3','S3 再测'][:len(T)]
fig,axes=plt.subplots(1,2,figsize=(11,4.7))
limit=max(10,np.ceil(max(r[4] for r in bych)))
for i,ax in enumerate(axes):
    values=np.array([[rms(C[n,c][i]-t) for c in chs]+[rms(T[n][i]-t)] for n in T])
    im=ax.imshow(values,cmap='YlGnBu',aspect='auto',vmin=0,vmax=limit)
    ax.set_yticks(np.arange(len(labels)),labels)
    ax.set_xticks(range(4),['CH1','CH6','CH11','合并'])
    ax.tick_params(length=0,pad=7)
    ax.set_title(ports[i],pad=10)
    for (j,h),v in np.ndenumerate(values):
        ax.text(h,j,f'{v:.2f}',ha='center',va='center',color='white' if v>limit*.55 else '#18364b')
    ax.axvline(2.5,color='white',lw=3)
    for j in range(1,len(labels),2):ax.axhline(j-.5,color='white',lw=2)
fig.suptitle('与固定 COM13 模板的 RMS 差异（°）',fontsize=16)
fig.subplots_adjust(top=.80,bottom=.17,wspace=.29,left=.085,right=.98)
fig.text(.5,.03,'合并列按三个信道的全部有效报文重建模板后计算   |   再测期间 C5 保持通电',ha='center',fontsize=10)
fig.savefig(p/'channels.png',dpi=160)
plt.close(fig)
