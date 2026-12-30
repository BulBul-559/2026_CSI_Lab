from experiments.analysis.phase_plot import np, plt, Path, style
from itertools import combinations
import csv,hashlib
p=Path('runs/positions1217')
out=p/'templates'
out.mkdir(exist_ok=True)
ref=p/'COM13.csv'
assert hashlib.sha256(ref.read_bytes()).hexdigest()=='d406df8ae13139782da3faa60858bd04dcb4a34f4a5e76b8ac08202dae92939d'
k,x,t,*_=np.loadtxt(ref,delimiter=',',skiprows=1).T
assert np.array_equal(k,np.r_[np.arange(-122,-1),np.arange(2,123)])
def rms(a):return np.sqrt(np.mean(a**2,axis=-1))
def corr(a,b):return np.corrcoef(a,b)[0,1]
def read(path):
    with np.load(path) as d:
        q=d['qi']
        h=(q[...,1]+1j*q[...,0])[...,(k+122).astype(int)]
        h=h[:,(h!=0).all(axis=(0,2))]
        a=np.unwrap(np.angle(h),axis=-1)
        return np.rad2deg(a-a.mean(-1,keepdims=True)-(a@k/(k@k))[...,None]*k)
chs=[1,6,11]
names=['P0','P1','P2','P3']
colors=['#145ba3','#c54d06','#00856e','#8b46aa']
labels=['P0 原位','P1','P2','P3 回位']
T={}; rows=[]; channel=[]; sub={}
for name in ['old']+names:
    root=Path('runs/ch1217') if name=='old' else p/name
    data={(r,c):read(root/f'r{r}-{c}.npz') for r in (1,2,3) for c in chs}
    full=np.concatenate(list(data.values()),axis=1)
    y=T[name]=np.median(full,axis=1)
    if name=='old':assert np.allclose(y[0],t,rtol=0,atol=1e-8)
    rounds=np.array([np.median(np.concatenate([data[r,c] for c in chs],axis=1),axis=1) for r in (1,2,3)])
    repeat=np.max([rms(a-b) for a,b in combinations(rounds,2)],axis=0)
    for c in chs:
        a=sub[name,c]=np.median(np.concatenate([data[r,c] for r in (1,2,3)],axis=1),axis=1)
        channel.append([name,c,corr(a[1],t),rms(a[1]-t),rms(a[1]-y[1]),rms(a[0]-t)])
    for i,port in enumerate(['COM13','COM9']):
        a=y[i]
        vals=[full.shape[1],corr(a,t),rms(a-t),repeat[i],rms(a),max(abs(a-t)),k[np.argmax(abs(a-t))],corr(a[abs(k)<=96],t[abs(k)<=96]),rms(a-y[0])]
        rows.append([name,port,*vals])
        print(name,port,np.round(vals,3))
        if i==1:
            f=np.exp(-1j*np.deg2rad(a))
            np.savetxt(out/f'{name}_COM9.csv',np.c_[k,x,a,f.real,f.imag,rounds[:,i].T],header='k,normalized,template_deg,factor_re,factor_im,r1_deg,r2_deg,r3_deg',comments='',delimiter=',',fmt='%.10g')
def save(file,header,values):
    with open(out/file,'w',newline='') as fp:
        w=csv.writer(fp);w.writerow(header.split(','));w.writerows(values)
save('summary.csv','group,device,n,r,rmse_deg,max_round_pair_rmse_deg,rms_deg,max_abs_deg,k_at_max,r_inner96,rmse_vs_same_run_COM13_deg',rows)
save('channels.csv','group,ch,r_vs_fixed,rmse_vs_fixed,rmse_vs_own,COM13_rmse_vs_fixed',channel)
pairs=[]
for i,j in combinations(T,2):
    a,b=T[i][1],T[j][1]
    pairs.append([i,j,corr(a,b),rms(a-b),rms(T[i][0]-T[j][0])])
    print(i,j,np.round(pairs[-1][2:],3))
save('pairs.csv','a,b,r_COM9,rmse_COM9,rmse_COM13',pairs)
save('all.csv','k,normalized,fixed_deg,'+','.join(f'{i}_{n}' for i in T for n in ['COM13','COM9']),zip(k,x,t,*np.vstack(list(T.values()))))
print('CH errors',np.round([r[3] for r in channel[3:]],2))
def line(ax,a,col,label,ls='-',width=1.9):
    for s in [k<0,k>0]:
        ax.plot(k[s],a[s],ls,color=col,lw=width,label=label if s[0] else None)
fig,axs=plt.subplots(3,1,figsize=(11,9.2),sharex=True)
for j,(ax,title,lim) in enumerate(zip(axs,['COM9 各组模板与固定参考','COM9 各组模板减去固定参考','COM13 同期重算模板减去固定参考'],[35,16,16])):
    style(ax)
    ax.set_title(title,loc='left',pad=7,fontsize=12)
    ax.set(ylim=(-lim,lim),xlim=(-124,124),ylabel='相位 (°)' if j==0 else '差值 (°)')
    ax.axhline(0,color='#7991a8',lw=.8)
    ax.axvspan(-2,2,color='#e0e5eb')
    for n,col,l in zip(names,colors,labels):
        line(ax,T[n][int(j!=2)]-(t if j else 0),col,l,'-.' if n=='P3' else '-')
    if j==0:line(ax,t,'#202834','COM13 固定参考','--',2.3)
axs[-1].set_xticks([-122,-96,-64,-32,0,32,64,96,122])
axs[-1].set_xlabel('子载波索引')
fig.suptitle('不同天线位置的相位模板   /   HE20',fontsize=18,y=.985)
fig.legend(*axs[0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.95),ncol=5,frameon=False)
fig.subplots_adjust(top=.87,hspace=.32,left=.09,right=.965,bottom=.105)
fig.text(.5,.02,'每组按子载波汇总三个信道、三轮实测报文，取相位残差中位数   |   下两幅使用相同纵轴范围',ha='center',fontsize=10)
fig.savefig(out/'templates.png',dpi=160)
plt.close(fig)
fig,axs=plt.subplots(2,2,figsize=(12,7),sharex=True,sharey=True)
for ax,n,l in zip(axs.flat,names,labels):
    style(ax)
    ax.set_title(l,loc='left')
    ax.axhline(0,color='#8495a4',lw=.8)
    for c,col in zip(chs,colors):line(ax,sub[n,c][1]-t,col,f'CH {c}')
    line(ax,T[n][1]-t,'#222637','三信道合并','--',2.2)
    ax.set(xlim=(-124,124),xticks=[-122,-61,0,61,122])
for ax in axs[:,0]:ax.set_ylabel('相位差 (°)')
for ax in axs[-1]:ax.set_xlabel('子载波索引')
fig.suptitle('COM9   /   各信道与固定 COM13 模板的差值',fontsize=17)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.93),ncol=4,frameon=False)
fig.subplots_adjust(top=.81,bottom=.11,hspace=.21,wspace=.06,left=.08,right=.97)
fig.savefig(out/'channels.png',dpi=150)
plt.close(fig)
