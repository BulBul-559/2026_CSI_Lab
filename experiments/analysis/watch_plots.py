from experiments.analysis.phase_plot import plt,style
from experiments.analysis.watch_analyze import np,p,csv,ports,chs,k,t,rms,corr,save
rows=list(csv.DictReader((p/'segments.csv').open(encoding='utf-8-sig')))
data=np.load(p/'profiles.npz')
Z,A=data['phase'],data['amp']
assert len(rows)==len(Z)
cols=['#116ab2','#008468','#d34a13']
def idx(port,c):return np.array([j for j,b in enumerate(rows) if b['port']==port and int(b['ch'])==c])
def g(ids,key):return np.array([float(rows[i][key]) for i in ids])
def splitline(ax,y,col,l,ls='-'):
    for side in (k<0,k>0):
        ax.plot(k[side],y[side],color=col,lw=1.65,label=l if side[0] else None,ls=ls)
def title(fig,axs,text,foot):
    fig.suptitle(text,y=.987,fontsize=17)
    fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.949),ncol=4,frameon=False)
    fig.subplots_adjust(top=.86,left=.083,right=.976,bottom=.107,hspace=.18,wspace=.12)
    fig.text(.5,.02,foot,ha='center',fontsize=10)
def timelines():
    fig,axs=plt.subplots(4,2,figsize=(13,10),sharex=True,sharey='row')
    for j,port in enumerate(ports):
        for i,(key,lab) in enumerate([('fixed','与固定模板差异 (°)'),('time_dev','相对本信道中位曲线 (°)'),('amp_span','幅度峰谷差 (dB)'),('rssi','RSSI (dBm)')]):
            ax=axs[i,j];style(ax)
            for c,col in zip(chs,cols):
                ids=idx(port,c)
                ax.plot(g(ids,'sec')/60,g(ids,key),'.-',ms=4,color=col,lw=1.1,label=f'CH{c}')
            ax.set_xlim(0,10);ax.set_xticks(np.arange(11))
            if key!='rssi':ax.set_ylim(0,max(float(b[key]) for b in rows)*1.07)
            if j==0:ax.set_ylabel(lab,fontsize=10)
            if i==0:ax.set_title(port+['   近端','   遮挡端'][j],loc='left')
            if i==3:ax.set_xlabel('采集时间 (min)')
    title(fig,axs,'HE20 三信道轮测   /   相位、幅度与接收功率','每点为一段有效同包数据的统计值，连线仅表示趋势   |   前两行均计算 242 个子载波上的 RMS 差异')
    fig.savefig(p/'timeline.png',dpi=155);plt.close(fig)
def profiles():
    fig,axs=plt.subplots(3,2,figsize=(13,9),sharex=True,sharey='row')
    for j,port in enumerate(ports):
        for i,lab in enumerate(['相对幅度 (dB)','减去固定模板后 (°)','相位 P90 − P10 (°)']):
            ax=axs[i,j];style(ax)
            for c,col in zip(chs,cols):
                ids=idx(port,c)
                z=A[ids] if i==0 else Z[ids]-t
                lo,y,hi=np.percentile(z,[10,50,90],axis=0)
                splitline(ax,y if i!=2 else hi-lo,col,f'CH{c}')
                if i!=2:
                    for side in (k<0,k>0):ax.fill_between(k[side],lo[side],hi[side],color=col,alpha=.15)
            ax.set_xlim(-123,123);ax.set_xticks([-122,-61,0,61,122])
            if j==0:ax.set_ylabel(lab)
            if i==0:ax.set_title(port+['   近端','   遮挡端'][j],loc='left')
            if i==2:ax.set_xlabel('子载波索引');ax.set_ylim(bottom=0)
    title(fig,axs,'跨子载波频响   /   哪些频率波动最大？','上两行实线为各段中位曲线的中位数，阴影为第 10 至 90 百分位   |   下排为该区间宽度')
    fig.savefig(p/'profiles.png',dpi=155);plt.close(fig)
if __name__=='__main__':
    timelines();profiles()
