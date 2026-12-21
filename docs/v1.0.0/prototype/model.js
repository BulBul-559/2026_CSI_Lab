"use strict";

// 独立的评审样本。数据只存在当前页面内存中。
const pages = {home:'总览',queue:'联合队列',field:'现场',coverage:'采集覆盖',devices:'设备',data:'数据',calibration:'校准'}
const paths = {
  wave:'M1 13h5L10 3l4 18 4-12 2 4h3',
  next:'M4 12h16m-7-7 7 7-7 7',
  check:'M5 12l4 4L19 6',
  move:'M12 21V3m-7 7 7-7 7 7',
  down:'M12 3v18m-7-7 7 7 7-7',
  gear:'M12 9a3 3 0 1 0 .01 0M9 4l1-2h4l1 2 2 1 2 .1 2 3-1 2v4l1 2-2 3-2 .1-2 .9-1 2h-4l-1-2-2-1H5l-2-3 1-2v-4L3 8l2-3h2z',
  pin:'M12 22S4 14 4 10a8 8 0 1 1 16 0c0 4-8 12-8 12zM12 7a3 3 0 1 0 .01 0',
  moon:'M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11z',
  screen:'M3 4h18v13H3zM8 21h8m-4-4v4',
  radio:'M3 7q9-9 18 0M6 11q6-6 12 0M9 15q3-3 6 0M12 19v1',
  alert:'M11 4q1-2 2 0l9 15q1 2-1 2H3q-2 0-1-2zM12 9v5m0 3v.5',
  chip:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M2 9h3m-3 6h3m4 4v3m6-3v3m4-13h3m-3 6h3',
  stack:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  back:'M20 12H4m7-7-7 7 7 7'
}
const icon = key=>`<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="${paths[key]}"/></svg>`
const safe = s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
function b(action,text,cls='',props=''){
  return `<button type="button" class="${cls}" data-go="${action}" ${props}>${text}</button>`
}
const link=(id,text,cls='')=>`<a href="#${id}" class="action ${cls}">${text}</a>`
const badge=(text,cls='blue')=>`<span class="tag ${cls}">${text}</span>`
const bar=(n,m,label,cls='')=>`<progress class="${cls}" value="${n}" max="${m}" aria-label="${label}"></progress>`
const subtitle='教四 115　/　Job 03　/　T001'
const title=(s,actions='',trail=subtitle)=>`<div class="pagehead split"><div><small>${trail}</small><h1>${s}</h1></div><div class="row">${actions}</div></div>`
const opts=(labels,current)=>labels.map((x,i)=>`<option value="${i}" ${current===i?'selected':''}>${x}</option>`).join('')
const toggle=(key,text,checked)=>`<label class="toggle"><input type="checkbox" data-change="${key}" ${checked?'checked':''}>${text}</label>`
const stats=(items)=>`<section class="box metrics">${items.map(([k,v,t])=>`<div><small>${k}</small><strong>${v}</strong>${t||''}</div>`).join('')}</section>`
const task=i=>`任务 ${String(i+1).padStart(2,'0')}`
const point=i=>`R${String(i+2).padStart(3,'0')}`
const config=['CH1 · HE20','CH1 · HT20','CH6 · HE20','CH6 · HT20','CH11 · HE20','CH11 · HT20']
const statusName={ok:'已通过',todo:'未到访',retry:'待复采',skip:'已跳过',wait:'待审核'}
const statusColor={ok:'good',todo:'muted',retry:'bad',skip:'warn',wait:'blue'}
const fixture=()=>Array.from({length:17},(_,r)=>config.map((_,c)=>r<5?'ok':r===6?c===3?'retry':c===5?'skip':'ok':'todo'))
const state={
  cells:fixture(),stage:'move',decisions:Array(6).fill(''),reason:Array(6).fill(''),detail:-1,
  settings:[false,false,false,true,true,true,true,true,true],paused:false, pro:false,
  order:1, gaps:true, custom:Array.from({length:17},(_,i)=>i),single:null,
  selected:[6,3],column:-1,filter:0, mode:2, preset:0,check:0,ack:false,
  alias:'移动探头', view:0, phy:0, dataRow:4, cal:0, compensate:false, bin:true
}
const eligible=s=>s==='todo'||s==='retry'
function counts(){
  const all=state.cells.flat()
  return {...Object.fromEntries(Object.keys(statusName).map(k=>[k,all.filter(v=>v===k).length])),
    done:state.cells.filter(row=>row.every(v=>v==='ok')).length,
    left:all.filter(eligible).length}
}
const stages={move:'摆位',ready:'静置',record:'录制',drain:'回传',save:'封存',review:'复核',error:'异常',done:'结果'}
const routes=['三板 USB','S31 网口 + 双 USB','S31 网口 + 双缓存','PC-A + MiniHost','移动探头离线']
