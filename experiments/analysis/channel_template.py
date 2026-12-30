"""Estimate one COM13 phase template and evaluate transfer to COM9."""
from experiments.analysis.phase_plot import np,plt,Path,style
import csv,sys
p=Path(sys.argv[1] if len(sys.argv)>1 else 'runs/ch1217')
out=p/'template'
out.mkdir(exist_ok=True)
chs=[1,6,11]
colors=['#1266ab','#cf5714','#008271']
mask=abs(np.arange(-122,123))>1
k=np.arange(-122,123)[mask]
x=k/128
def rms(a):
    return np.sqrt(np.mean(a**2,axis=-1))
def read(c,r):
    with np.load(p/f'r{r}-{c}.npz') as d:
        q=d['qi']
        h=(q[...,1]+1j*q[...,0])[...,mask]
        valid=(h!=0).all(axis=(0,2))
        a=np.unwrap(np.angle(h[:,valid]),axis=-1)
        z=np.rad2deg(a-a.mean(-1,keepdims=True)-(a@k/(k@k))[...,None]*k)
        return z,d['keys'][valid]
data={c:[read(c,r) for r in range(1,4)] for c in chs}
def template(channels):
    return np.median(np.concatenate([z[0] for c in channels for z,_ in data[c]]),axis=0)
t=template(chs)
factor=np.exp(-1j*np.deg2rad(t))
np.savetxt(out/'COM13.csv',np.c_[k,x,t,factor.real,factor.imag],delimiter=',',header='k,normalized,template_deg,factor_re,factor_im',comments='',fmt='%.10g')
print('template',t.min(),t.max(),rms(t))
before=[];after=[];bands=[]
with open(out/'metrics.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['channel','pairs','before_curve_rms_deg','after_curve_rms_deg','other_channels_template_rms_deg','before_packet_rms_median_deg','after_packet_rms_median_deg','r1_deg','r2_deg','r3_deg'])
    for c in chs:
        b=np.concatenate([z[1] for z,_ in data[c]])
        a=b-t
        rr=np.array([np.median(z[1],axis=0)-t for z,_ in data[c]])
        u=np.median(b,axis=0)
        v=np.median(a,axis=0)
        assert np.allclose(v,u-t)
        before.append(u);after.append(v);bands.append(rr)
        stats=[c,len(b),rms(u),rms(v),rms(u-template([d for d in chs if d!=c])),np.median(rms(b)),np.median(rms(a)),*rms(rr)]
        print(np.round(stats,3),'min,max',k[v.argmin()],v.min(),k[v.argmax()],v.max(),'middle',v[120:122])
        w.writerow(stats)
        np.savez_compressed(out/f'COM9_CH{c}.npz',k=k,keys=np.concatenate([key for _,key in data[c]]),round_id=np.repeat([1,2,3],[len(key) for _,key in data[c]]),before_deg=b,after_deg=a,template_deg=t)
np.savetxt(out/'curves.csv',np.array([k,x,t,*before,*after]).T,delimiter=',',header='k,normalized,template_deg,before1,before6,before11,after1,after6,after11',comments='',fmt='%.8g')
def axes_setup(ax,title,lim):
    style(ax)
    ax.set_title(title,loc='left',fontsize=12,pad=9,weight='bold')
    ax.set(xlim=(-1,1),ylim=(-lim,lim),ylabel='相位残差 (°)')
    ax.axhline(0,color='#7890a4',lw=.9)
    ax.axvspan(-2/128,2/128,color='#dfe5ec')
def line(ax,y,col,label,ls='-',band=None):
    for s in [x<0,x>0]:
        if band is not None:ax.fill_between(x[s],band.min(0)[s],band.max(0)[s],color=col,alpha=.17)
        ax.plot(x[s],y[s],color=col,ls=ls,lw=2.1,label=label if s[0] else None)
fig,axs=plt.subplots(3,1,figsize=(10.8,9),sharex=True)
for ax,title,lim,ys in zip(axs,['COM9   补偿前，与 COM13 模板对照','COM9   补偿后，同一纵轴','COM9   补偿后，放大查看三轮变化'],[50,50,20],[before,after,after]):
    axes_setup(ax,title,lim)
    for i,c in enumerate(chs):
        line(ax,ys[i],colors[i],f'CH {c}',band=bands[i] if ax==axs[-1] else None)
line(axs[0],t,'#38374d','COM13 共用模板','--')
fig.suptitle('HE20   /   近端相位模板对遮挡端的补偿效果',fontsize=17,y=.985)
fig.legend(*axs[0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.953),ncol=4,frameon=False)
axs[-1].set_xlabel('归一化频率   ·   相对中心频率偏移 / 10 MHz')
fig.text(.5,.02,'曲线为各子载波的相位中位数    |    阴影为三轮中位数范围    |    中心灰带为未使用的子载波',ha='center',fontsize=10)
fig.subplots_adjust(top=.872,bottom=.105,hspace=.32,left=.09,right=.965)
fig.savefig(out/'comparison.png',dpi=160)
plt.close(fig)
fig,axs=plt.subplots(3,2,figsize=(11,7.7),sharex=True)
for i,c in enumerate(chs):
    d=np.load(out/f'COM9_CH{c}.npz')
    for j,key in enumerate(['before_deg','after_deg']):
        ax=axs[i,j]
        img=np.full((len(d[key]),245),np.nan)
        img[:,mask]=d[key]
        ax.set_facecolor('#dae2ea')
        im=ax.imshow(img,aspect='auto',interpolation='nearest',extent=[-122.5,122.5,len(img),0],cmap='viridis',vmin=-35,vmax=35)
        boundaries=np.r_[0,np.flatnonzero(np.diff(d['round_id']))+1,len(img)]
        for b in boundaries[1:-1]:ax.axhline(b,color='white',lw=1.4)
        ax.set_yticks((boundaries[1:]+boundaries[:-1])/2,['第 1 轮','第 2 轮','第 3 轮'] if not j else ['']*3,fontsize=9)
        ax.set_xticks([-122,-61,0,61,122])
        ax.tick_params(length=0,pad=5)
        for spine in ax.spines.values():spine.set_visible(False)
        if not j:ax.set_ylabel(f'CH {c}',weight='bold')
        if not i:ax.set_title(['补偿前','减去 COM13 模板后'][j],pad=10)
        if i==2:ax.set_xlabel('子载波索引')
fig.subplots_adjust(left=.105,right=.885,top=.875,bottom=.13,hspace=.09,wspace=.04)
fig.colorbar(im,cax=fig.add_axes([.91,.13,.018,.745]),ticks=[-35,-20,0,20,35],label='相位残差 (°)',extend='both')
fig.suptitle('COM9   /   三轮逐包相位残差',fontsize=17,y=.98)
fig.text(.5,.022,'每行一包，按采集顺序从上到下排列   |   白线分隔各轮   |   所有面板共用 ±35° 色标，超限截色',ha='center',fontsize=10)
fig.savefig(out/'waterfall.png',dpi=180)
plt.close(fig)
