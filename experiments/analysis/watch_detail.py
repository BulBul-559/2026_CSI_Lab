from experiments.analysis.watch_plots import *
from experiments.analysis.watch_analyze import blocks
stats=[]
def pr(v):return np.round(v,3)
def shape(v):return rms(v-np.median(v,axis=0))
for port in ports:
    for c in chs:
        ids=idx(port,c)
        def u(y):return g(ids,y)
        def med(y):return np.median(u(y))
        z=Z[ids];a=A[ids]
        clean=(u('crc')==0)&(u('used')>=165)&(u('jumps')==0)&(u('clip')==0)
        keep=np.array([np.median(shape(z[v])) for v in [clean, u('prev')==[x for x in chs if x!=c][0],u('prev')==[x for x in chs if x!=c][1]]])
        s=dict(port=port,ch=c,n=len(z),clean=int(clean.sum()),clean_dev=keep[0],clean_fixed=np.median(u('fixed')[clean]),temporal=med('time_dev'),adj=np.median(rms(np.diff(z,axis=0))),amp_adj=np.median(rms(np.diff(a,axis=0))),maxdt=max(u('time_dev')),maxSec=u('sec')[u('time_dev').argmax()],dev_excl_first=np.median(u('time_dev')[u('sec')>60]))
        for y in ['split_deg','amp_split','early_late_deg','half_deg','first_deg','mid_deg','late_deg','within','jumps','clip','noise95','rssi5','rssi95']:
            s[y]=med(y)
        s.update(changed_corr=corr(rms(np.diff(z,axis=0)),rms(np.diff(a,axis=0))),noise95_r=corr(u('time_dev'),u('noise95')),crc_events=int(u('crc').sum()),miss_r=corr(u('time_dev'),u('sent')-u('received')),max_clip=max(u('clip')),max_jumps=max(u('jumps')))
        plain=u('crc')==0
        s.update(crc_free=int(plain.sum()),crc_free_med=np.median(shape(z[plain])),crc_free95=np.percentile(shape(z[plain]),95))
        for minute in range(10):
            b=(u('sec')//60==minute)
            if b.any():
                s['m'+str(minute+1)]=np.median(u('time_dev')[b])
        stats.append(s)
        print(port,c,'clean',s['clean'],'dev/clean, step/split, first/mid/last,stepCorr',pr([s[key] for key in 'temporal clean_dev adj split_deg first_deg mid_deg late_deg changed_corr'.split()]))
        if c==11:
            print('5min bins',[(round(np.median(u('time_dev')[v]),2),round(np.median(u('fixed')[v]),2)) for v in [u('sec')<300,u('sec')>=300] if v.any()])
            print('max dev',s['maxSec'],s['maxdt'],'max clip/jumps',s['max_clip'],s['max_jumps'])
save('split.csv',stats)
fig,axs=plt.subplots(2,2,figsize=(12,8))
for j,port in enumerate(ports):
    for i in range(2):
        ax=axs[i,j];style(ax)
        for c,col in zip(chs,cols):
            ids=idx(port,c)
            z=Z[ids];a=A[ids]
            if i==0:
                v=rms(np.diff(a,axis=0));y=rms(np.diff(z,axis=0))
            else:
                v=A[ids][:,k<-80].mean(axis=1)
                y=g(ids,'fixed')
            ax.scatter(v,y,c=col,s=22,alpha=.65,edgecolors='none',label=f'CH{c}')
        ax.set_xlabel(['相邻两次同信道测量的幅度曲线差异 (dB)','低频端平均相对幅度 (dB)'][i])
        ax.set_ylabel(['对应相位曲线差异 (°)','与固定模板的相位差异 (°)'][i])
        if i==0:ax.set_title(port,loc='left')
        ax.set_ylim(bottom=0)
fig.suptitle('相位变化与幅度频响的关系',fontsize=17,y=.98)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.94),ncol=3,frameon=False)
fig.subplots_adjust(top=.82,bottom=.14,left=.075,right=.97,wspace=.19,hspace=.29)
fig.text(.5,.022,'上图比较相邻测量段，差异均取 RMS   |   下图每点代表一段，低频端取子载波 −122 至 −81   |   左右坐标范围不同',ha='center',fontsize=10)
fig.savefig(p/'relation.png',dpi=155)
plt.close(fig)
