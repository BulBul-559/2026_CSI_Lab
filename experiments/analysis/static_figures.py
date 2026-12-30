from experiments.analysis.static_summary import *
from experiments.analysis.phase_plot import plt, style, COLORS, INK, DIM

def plot_run(folder, lab):
    data = np.load(folder/'phases.npz')
    t = data['time_s']
    left=t>=5
    zoom=(t>=5)&(t<5.05)
    fig, ax=plt.subplots(5,2,figsize=(13,7.1),gridspec_kw={'width_ratios':[1.7,1]})
    fig.subplots_adjust(left=.148,right=.989,top=.916,bottom=.075,hspace=.40,wspace=.14)
    titles=['RX1 原始相位','RX2 原始相位','两路相位差','单子载波预测残差','多子载波补偿残差']
    fig.text(.148,.96,'验证段  /  5 至 30 秒',weight='bold',fontsize=13)
    fig.text(ax[0,1].get_position().x0,.96,'局部放大  /  验证段前 50 毫秒',weight='bold',fontsize=13)
    for i,(row,c,v) in enumerate(zip(ax,[*COLORS,'#125178'],[*data['degrees'],data['balanced_deg']])):
        lim=180 if i<3 else max(30 if i==4 else 60,10*np.ceil(np.max(abs(v[left]))/10))
        pos=row[0].get_position()
        fig.text(.008,(pos.y0+pos.y1)/2,titles[i],color=c,va='center',size=12)
        for col in row:
            style(col)
            col.set_ylim(-lim*1.03,lim*1.03)
            col.set_yticks([-lim,0,lim],labels=[f'-{lim:.0f}°','0°',f'{lim:.0f}°'])
            col.tick_params(labelsize=10)
            col.axhline(0,color='#93a8be',lw=.6,zorder=0)
        row[0].scatter(t[left],v[left],c=c,s=1.4,alpha=.28,linewidths=0)
        row[0].set_xlim(5,30)
        row[1].scatter((t[zoom]-5)*1000,v[zoom],c=c,s=10,linewidths=0)
        row[1].set_xlim(0,50)
        if i>=3:
            j=np.argmax(abs(v[left]))
            row[0].scatter(t[left][j],v[left][j],c='#c04532',s=20,linewidths=0,zorder=3)
    fig.savefig(folder/'static-panel.png',dpi=175)
    plt.close(fig)

if __name__=='__main__':
    for j,f in enumerate(PATHS[2:],1):
        plot_run(f,j)
