from experiments.analysis.phase_plot import np,plt,style,Path
import json
k=np.r_[-122:-1,2:123]
def rms(x):
    return np.sqrt(np.mean(x*x,axis=-1))
def med(x):
    return np.median(x,axis=0)
def analyze(letter):
    root=Path('runs/spacing-'+letter)
    d=np.load(root/'paired.npz')
    q=d['qi']
    z=(q[...,1]+1j*q[...,0])[:,:,k+122]
    h=z[0]*z[1].conj()
    ph=np.angle(h*np.exp(-1j*np.angle(h.sum(1))[:,None]),deg=True)
    db=20*np.log10(np.maximum(abs(z),1))
    db-=np.median(db,axis=2,keepdims=True)
    th=np.unwrap(np.angle(z),axis=2)
    th-=th.mean(axis=2,keepdims=True)
    th=np.rad2deg(th-(th@k/(k@k))[...,None]*k)
    print(letter,'gap',np.diff(d['tx_us']).max()/1000,'zero',np.sum(abs(z)==0),'unique',[len(np.unique(x,axis=0)) for x in q])
    profiles=[]
    for name,x in zip(['phase','amp','fixed db','moved db','fixed phase','moved phase'],[ph,db[0]-db[1],*db,*th]):
        u=med(x)
        profiles.append(u)
        blocks=np.array([med(b) for b in np.array_split(x,6)])
        print(name,'median profile RMS, median packet, first-last change, block RMS min-max',np.round([rms(u),np.median(rms(x)),rms(blocks[0]-blocks[-1]),min(rms(blocks)),max(rms(blocks))],4))
    return np.array(profiles)
a,b=map(analyze,'AB')
print('AB change',rms(a-b))
fig,axes=plt.subplots(2,2,figsize=(12,6.8),layout='constrained')
for i,ax in enumerate(axes.flat):
    style(ax)
    ax.set_title(['两路相位差 · 去公共旋转，保留斜率（°）','两路相对幅度差（dB）','板载 C5 · 相对幅度（dB）','外置 C5 · 相对幅度（dB）'][i],loc='left')
    for data,col,label in [(a,'#1769ad','A  约 6 cm'),(b,'#d06022','B  间距增大')]:
        y=np.full(245,np.nan)
        y[k+122]=data[i]
        ax.plot(np.arange(-122,123),y,color=col,lw=1.7,label=label)
    ax.set_xticks([-122,-61,0,61,122])
    ax.set_xlim(-122,122)
    if i>=2:ax.set_xlabel('子载波索引')
    if i==0:ax.legend(ncol=2,frameon=False)
lo,hi=zip(*(ax.get_ylim() for ax in axes[1]))
for ax in axes[1]:ax.set_ylim(min(lo),max(hi))
fig.suptitle('移动外置天线前后   /   各 30 秒逐子载波中位数   ·   差值为板载减外置',fontsize=15)
fig.savefig('runs/spacing-AB.png',dpi=160)
np.savetxt('runs/spacing-AB.csv',np.column_stack([k,a.T,b.T]),delimiter=',',header='k,'+','.join(g+'_'+s for g in 'AB' for s in ('diff_deg','diff_db','fixed_db','external_db','fixed_detrended_deg','external_detrended_deg')),comments='',fmt='%.6f')
