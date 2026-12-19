from pathlib import Path
import csv, numpy as np
ROOT=Path('runs/thermal-1215').resolve()
OUT=ROOT/'results'
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4,landscape
from pypdf import PdfReader

def tabledata(name):
    with (OUT/(name+'.csv')).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))

dest=ROOT.parents[1]/'output/pdf'
dest.mkdir(parents=True,exist_ok=True)
out=dest/'CSI-thermal-20261215.pdf'
for n,file in (('reg','msyh.ttc'),('bold','msyhbd.ttc')):
    pdfmetrics.registerFont(TTFont(n,'C:/Windows/Fonts/'+file,subfontIndex=0))
W,H=landscape(A4)
c=canvas.Canvas(str(out),pagesize=(W,H))
c.setTitle('CSI 静态实验 | 10 分钟自相关与温度漂移')
c.setAuthor('CSI 实验记录')
ink='#142e45'; teal='#006e67'; dim='#4b6477'; grey='#e0e9ef'; white='#ffffff'
def txt(x,y,s,size=10,col=ink,b=False,a=0):
    font='bold' if b else 'reg'
    c.setFont(font,size); c.setFillColor(HexColor(col))
    w=pdfmetrics.stringWidth(s,font,size)
    assert 0<x-w*a and x+w*(1-a)<W-18, s
    c.drawString(x-w*a,H-y,s)
def box(x,y,w,h,col):
    c.setFillColor(HexColor(col)); c.rect(x,H-y-h,w,h,fill=1,stroke=0)
def page(n,title,sub):
    box(0,0,W,5,teal)
    txt(40,30,'CSI    /    10 分钟静态实验      •      2026.12.15',9,teal,True)
    txt(W-40,30,'时间自相关与温度   /   S31 发射，C5 接收',9,dim,True,1)
    txt(40,64,title,21,ink,True)
    txt(40,87,sub,10.6,dim)
    box(40,552,W-80,.7,grey)
    txt(40,572,'信道 11   /   2462 MHz   /   L-LTF   /   20 MHz              RX1  板载天线 COM6       RX2  外置天线 COM9',8.5,dim)
    txt(W-40,572,f'{n:02d}   /   03',9,teal,True,1)
def header(y,s):
    box(40,y-11,3.5,13,teal);txt(52,y,s,12,ink,True)
def tbl(y,head,rows,widths,h=24):
    widths=np.array(widths,dtype=float)
    widths*=(W-80)/sum(widths)
    for i,row in enumerate([head]+rows):
        top=y+i*h
        box(40,top,W-80,h,ink if i==0 else ('#eff5f8' if i%2 else '#fafcfd'))
        x=40
        for j,(word,w) in enumerate(zip(row,widths)):
            assert pdfmetrics.stringWidth(word,'bold',9.6)<w-5,word
            txt(x+w/2,top+h*.67,word,9.6,white if i==0 else (teal if j==0 else ink),not i or not j,.5)
            x+=w
def image(name,y,h):
    c.drawImage(str(OUT/name),36,H-y-h,width=W-72,height=h,preserveAspectRatio=True)
def note(y,s):
    txt(40,y,s,9.8,dim)

