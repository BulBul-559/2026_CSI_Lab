"use strict";

function topology(){
  const split=state.mode===3, air=state.mode===2, off=state.mode===4, tx=state.mode===0?'USB':'RJ45'
  const lines=[],nodes=[]
  const line=(d,k='ctrl')=>lines.push(`<path d="${d}" class="${k}" marker-end="url(#${k})"/>`)
  const node=(x,y,key,name,detail,k='ctrl')=>nodes.push(`<g transform="translate(${x} ${y})" class="${k}">
    <rect x="-87" y="-34" width="174" height="68" rx="12" fill="var(--panel)" stroke="var(--line)"/>
    <circle cx="-65" cy="-9" r="4.5" fill="currentColor"/><text x="-51" y="-4" font-weight="650">${key}</text>
    <text x="-65" y="18" class="desc">${safe(name)}</text><title>${safe(detail)}</title></g>`)
  node(365,56,'PC-A · Hub','控制与归档','PC-A Hub')
  node(213,182,'本机 Agent','PC-A · 在线','本机设备代理')
  node(582,182,'MiniHost',split?'在线 · B 已绑定':'在线 · 空闲','远端设备代理',split?'ctrl':'idle')
  node(112,377,'Rx A','C5 · '+(air?'无线缓存':'USB · COM13'),'窗边参考机','back')
  node(365,377,'Tx · S31',tx+' · 桥接发射','T001','rf')
  node(618,377,'Rx B',off?'已离线':safeShort(state.alias)+' · '+(air?'缓存':split?'COM3':'COM9'),state.alias,off?'lost':'back')
  line('M316 90V108Q316 118 306 118H211Q201 118 201 128V146')
  line('M232 146V139Q232 129 242 129H332Q342 129 342 119V93','back')
  line('M404 90V106Q404 118 416 118H562Q574 118 574 130V146',split?'ctrl':'idle')
  if(split)line('M600 146V139Q600 129 590 129H448Q437 129 437 118V93','back')
  line('M251 216C251 270 351 251 351 340')
  if(air)line('M375 340C375 233 275 264 275 219','back')
  if(!air){
    line('M160 216C160 270 96 245 96 340')
    line('M120 340C120 265 183 277 183 219','back')
  }
  if(split){
    line('M578 216C578 265 603 260 603 340')
    line('M628 340C628 260 604 265 604 219','back')
  }else if(!air){
      line('M299 182C435 182 394 285 568 285Q600 285 600 317V340',off?'idle':'ctrl')
      if(!off)line('M628 340V290Q628 261 594 261C419 261 465 161 304 161','back')
  }
  line('M277 369H203','rf')
  line('M453 369H527',off?'idle':'rf')
  if(air){
    line('M203 390H274','back')
    line('M527 390H456','back')
  }
  return `<div class="topo"><svg viewBox="0 0 730 435" role="img" aria-label="${routes[state.mode]}，PC-A 管理并封存 A 和 B 的 CSI"><defs>
    ${['ctrl','back','rf','idle'].map(k=>`<marker id="${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4.5" markerHeight="4.5" orient="auto"><path class="${k}" d="M0 0L10 5 0 10Z" fill="currentColor"/></marker>`).join('')}
    </defs>${lines.join('')}${nodes.join('')}</svg></div>
    <div class="paths"><b>控制与数据路径</b><p>PC-A → ${tx} → S31<br>${air?'A、B → 无线缓存 → S31 → PC-A':'A → PC-A · USB<br>B → '+(off?'已离线':split?'MiniHost → PC-A':'PC-A · USB')}<br>S31 ⇢ A${off?'':'、B'} · 无线测量</p></div>
    <div class="legend"><span class="ctrl">→ 控制</span><span class="rf">⇢ 无线测量</span><span class="back">→ CSI 回传</span><span class="idle">··· 空闲 / 失联</span></div>`
}
const safeShort=s=>Array.from(s).slice(0,5).join('')
const mismatch=()=>state.preset>0&&state.preset-1!==state.mode
function devices(){
  const failed=state.mode===4, diff=mismatch(), cleared=!diff||state.ack
  return `${title('设备与会话',b('test','一键自检','primary')+link('field','返回现场'),'管理　/　PC-A Hub　/　自动选路')}
    <div class="layout"><div class="stack"><section class="box stack">
    <div class="split"><h3>${icon('radio')} 当前拓扑</h3><label>模拟接法 <select data-change="mode">${opts(routes,state.mode)}</select></label></div>
    ${topology()}</section>
    <section class="box stack"><div class="split"><h3>${icon('chip')} 设备台账 · C5 B</h3>${badge(failed?'离线':'已应答',failed?'bad':'good')}</div>
    <div class="row"><label>别名 <input id="alias" maxlength="12" value="${safe(state.alias)}" required></label>${b('name','保存名称')}</div>
    <div class="facts"><span>物理标识 <b>B-003</b></span><span>固件 <b>V2 · 样例</b></span><span>缓存 <b>1,024 对目标</b></span><span>运行 <b>${failed?'失联':'2 h 18 min'}</b></span><span>上次重启 <b>上电</b></span><span>最近心跳 <b>${failed?'32 秒前':'1 秒前'}</b></span></div></section></div>
    <aside class="stack"><section class="box stack"><h3>连接预设</h3><small>默认自动选路，预设只作提醒。</small>
    <label>期望接法<select class="wide" data-change="preset">${opts(['自动 · 不指定',...routes.slice(0,4)],state.preset)}</select></label>
    ${failed?'<div role="alert" class="notice bad">移动接收机 B 离线。请恢复供电并重新检查。</div>':diff&&!cleared?`<div class="notice warn">与预设不同。实际使用 ${routes[state.mode]}。</div>${b('ack','按当前接法继续')}`:`<div class="notice good">${diff?'已确认本次接法差异':state.preset?'实际接法与预设一致':'依照当前可用路径连接'}</div>`}</section>
    <section class="box stack"><div class="split"><h3>实验前检查</h3>${badge(state.check===2?'已完成':state.check===1?'已检查':'未检查',state.check===2?'good':'muted')}</div>
    <small>S31 · CH6 HT20 · 100 对</small>
    ${['设备身份与心跳','制式与缓存容量','双路试发与校验','停发与释放资源'].map((s,i)=>{
      const pass=state.check===2||state.check===1&&!failed&&i<2
      return `<div class="split"><span>${s}</span>${pass?badge(icon('check')+'通过','good'):i===0&&failed&&state.check?badge('失败','bad'):badge('待检查','muted')}</div>`
    }).join('')}
    ${state.check===1&&!failed&&cleared?`<p>试发会占用空闲设备，可能清理临时缓存。请确认没有在途数据。</p>${b('trial','确认模拟试发 20 对','primary wide')}`:''}
    ${state.check===2?'<div class="notice good">已配对 20 / 20，CRC 0。设备已释放，未写正式档案。</div>':'<small>先做只读检查，确认后才模拟试发。</small>'}</section></aside></div>`
}
