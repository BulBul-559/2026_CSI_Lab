from experiments.analysis.watch_plots import *
fig,axs=plt.subplots(2,2,figsize=(12,7.5),sharex=True,sharey='row')
for j,port in enumerate(ports):
    ids=idx(port,11)
    for i,z in enumerate([A,Z-t]):
        ax=axs[i,j]
        style(ax)
        splitline(ax,np.median(z[ids],axis=0),'#637789','全程 CH11 中位数','--')
        for b,col in zip([143,158],['#be4c08','#0c73ad']):
            v=ids[g(ids,'j')==b][0]
            splitline(ax,z[v],col,f"第 {float(rows[v]['sec']):.0f} 秒")
        ax.set_xticks([-122,-61,0,61,122]);ax.set_xlim(-123,123)
        if i==0:ax.set_title(port,loc='left')
        else:ax.set_xlabel('子载波索引')
        if j==0:ax.set_ylabel(['相对幅度 (dB)','减去固定模板后的相位 (°)'][i])
        for b in [143,158]:
            v=ids[g(ids,'j')==b][0]
            if i==0:print(port,b,k[z[v].argmin()],z[v].min(),z[v].max(),rows[v]['time_dev'],rows[v]['crc'])
fig.suptitle('CH11 两次波动中的频响',fontsize=17)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.93),ncol=3,frameon=False)
fig.subplots_adjust(top=.805,bottom=.145,left=.084,right=.972,wspace=.08,hspace=.16)
fig.text(.5,.02,'两次测量均为同一发射包的双路配对数据   |   彩色曲线各取约 1.8 秒内的逐频点中位数',ha='center',fontsize=10)
fig.savefig(p/'events.png',dpi=150)
plt.close(fig)
