"""HE20 historical captures: residual phase, on fixed axes. Run in projects/CSI_Lab."""
from experiments.analysis.phase_plot import plt,np,Path
from experiments.legacy.viewer import slopes
import json
k=np.arange(-122,123)
mask=abs(k)>1
x=k[mask]
def residual(z):
    z=z.copy()
    z[:,~mask]=np.nan
    z*=np.exp(-1j*slopes(np.angle(z)))
    a=np.unwrap(np.angle(z[:,mask]),axis=1)
    return np.rad2deg(a-a.mean(axis=1,keepdims=True))
def profile(q):
    h=q[...,1]+1j*q[...,0]
    # Symmetric phase second differences cancel constant and linear terms.
    d=[]
    for center in (-62,62):
        j=center+122
        product=h[:,j-60]*h[:,j+60]*h[:,j].conj()**2
        d.append(np.median(np.angle(product[abs(product)>0],deg=True)))
    print('raw curvature',np.round(d,1))
    return np.median(residual(h),axis=0)
def rms(x):return np.mean(x*x)**.5
def report(group,ref):
    for name,p in group.items():
        print(name, 'corr, rms, diff rms, 4 samples:',round(np.corrcoef(p,ref)[0,1],4),round(rms(p),2),round(rms(p-ref),2),np.round(p[[0,55,175,-1]],1))
def draw(ax,group,title):
    for name,p in group.items():
        y=np.full(len(k),np.nan)
        y[mask]=p
        ax.plot(k,y,label=name,lw=1.55)
    ax.set_title(title)
    ax.set_xticks([-122,-61,0,61,122])
    ax.grid(alpha=.2)
    ax.axhline(0,color='gray',lw=.6)
    ax.legend(fontsize=8,ncol=2)
    ax.set_xlabel('子载波索引')
    ax.set_ylabel('相位残差 (°)')
if __name__=='__main__':
    desk={}
    for letter in ['A','B','C','D','E','ExtPair01']:
        path=Path('runs/spacing-'+letter)
        meta=json.loads((path/'session.json').read_text())
        for port,q in zip(meta['order'],np.load(path/'paired.npz')['qi']):
            desk[letter+' '+port]=profile(q)
    ref=desk['A COM9']
    modes={}
    for p in sorted(Path('runs/modes4').glob('*-?-?-4-0.npz')):
        ch,a,b,*_=p.stem.split('-')
        names=['C5板','C5外','S31']
        modes[ch+' '+names[int(a)]+'→'+names[int(b)]]=profile(np.load(p)['qi'])
    report(desk,ref)
    report(modes,ref)
    z=80*np.exp(1j*(np.linspace(-np.pi,np.pi,100)[:,None]+.04*k))
    print('synthetic float and quantized rms',rms(residual(z)),rms(residual(z.real.round()+1j*z.imag.round())))
    corr=np.corrcoef(list(desk.values()))
    print('min corr',corr.min())
    fig,axes=plt.subplots(2,2,figsize=(12,7.5),sharey=True,layout='constrained')
    draw(axes[0,0],{n:p for n,p in desk.items() if n.endswith('COM9')},'同一外置 C5 · 不同摆位与批次')
    draw(axes[0,1],{n:p for n,p in desk.items() if n.startswith(('A ','Ext'))},'板载与两块外置 C5 · S31 发射')
    draw(axes[1,0],{n:p for n,p in modes.items() if n.startswith('11 ')},'信道 11 · 三块板轮换收发（短测）')
    draw(axes[1,1],{n:p for n,p in modes.items() if 'S31' not in n},'信道 11 与 157 · 两块 C5 互发（短测）')
    fig.suptitle('HE20  |  逐包去截距和线性斜率，按子载波取中位数',fontsize=15)
    fig.savefig('runs/phase-shape.png',dpi=130)
