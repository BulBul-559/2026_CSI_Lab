"""Validate continuous tracking against independent one-second periodograms."""
from experiments.analysis.thermal_metrics import *
import sys

folder=Path(sys.argv[1])
results=folder/'results'
base=json.loads((results/'metrics.json').read_text())['tx0_us']
d=np.genfromtxt(results/'seconds.csv',names=True,delimiter=',',encoding='utf-8-sig')
checks=[]
for i in (1,2):
    a=load_frame(folder/f'rx{i}.bin',False)
    time=(a['tx'].astype(np.int64)-base)/1e6
    for j in range(0,len(d),30):
        x=a[(time>=j)&(time<j+1)]
        f=acquire_frequency((x['rx']-x['rx'][0]).astype(np.int64),unit(x['qi'][:,31,1]+1j*x['qi'][:,31,0]))
        y=d[f'rx{i}_rate'][j]
        checks.append(dict(rx=i,second=j,periodogram_Hz=f,tracking_Hz=y,diff_Hz=f-y))
table(results/'verification.csv',checks)
print('Max difference',max(abs(row['diff_Hz']) for row in checks))
