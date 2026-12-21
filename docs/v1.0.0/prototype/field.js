"use strict";

function mapPreview(){
  return `<svg class="map" viewBox="0 0 320 173" role="img" aria-label="示意图，北朝上，接收机 B 从 R006 向北移动一米至 R007">
    <rect width="320" height="173" fill="var(--soft)"/>
    <path d="M16 16H304V40m0 27v61m0 26v4H16Z" stroke="var(--rail)" fill="none" stroke-width="3"/>
    <path d="M304 40h-25a25 25 0 0 0 25 25m0 63h-25a25 25 0 0 0 25 25" fill="none" stroke="var(--rail)"/>
    <path d="M16 31v22m0 19v22m0 19v22" stroke="var(--act)" stroke-width="3"/>
    ${[47,87,127].map(y=>[65,106,148,190,231].map(x=>`<circle cx="${x}" cy="${y}" r="3.5" fill="var(--rail)"/>`).join('')).join('')}
    <g font-size="12" font-weight="650">
      <path d="M148 119V65m-6 6 6-7 6 7" fill="none" stroke="var(--act)" stroke-width="3" stroke-linejoin="round"/>
      <circle cx="148" cy="127" r="6" fill="var(--panel)" stroke="var(--act)" stroke-width="2.5"/>
      <circle cx="148" cy="47" r="14" fill="var(--act)" opacity=".14"/>
      <circle cx="148" cy="47" r="7" fill="var(--act)"/>
      <rect x="165" y="34" rx="5" width="66" height="25" fill="var(--act)"/>
      <text x="198" y="51" text-anchor="middle" fill="var(--on)">R007</text>
      <text x="165" y="132" fill="var(--ink)">R006</text>
      <path d="M39 40l6-15 6 15-6-3z" fill="var(--ink)"/><text x="45" y="54" text-anchor="middle" fill="var(--ink)">北</text>
      <path d="M260 78l8 8-8 8-8-8z" fill="var(--tx)"/><text x="274" y="90" fill="var(--tx)">Tx</text>
      <circle cx="65" cy="127" r="6" fill="var(--pass)"/><text x="78" y="132" fill="var(--pass)">A</text>
    </g></svg>`
}
function liveStep(step,story){
  const index=['ready','record','drain','save'].indexOf(step)
  const [name,sub,label]=[
    ['静置 3 秒','保持场地稳定，等待两路接收机就绪。','静置结束'],
    ['正在录制','目标 100 对。缓存回传后判定正式配对数。','结束录制'],
    ['正在回传','录制已结束，请保持板卡供电和位置不变。','回传完成'],
    ['正在封存','两路末批已确认，等待 Hub 写入档案。','封存并演示剩余组']
  ][index]
  const bars=step==='drain'?[[103,128],[78,126]]:step==='save'?[[128,128],[126,126]]:null
  const paused=state.paused&&!story
  return `<div class="lead">${badge('第 4 / 6 组')}<h2>${name}</h2><p>${sub}</p></div>
    <div class="block"><div class="split"><h3>CH6 · HT20</h3><small>10 ms · 双缓存</small></div>
    <div class="steps">${['静置','录制','回传','封存'].map((s,i)=>`<span class="${i<=index?'active':''}">${s}</span>`).join('')}</div>
    ${bars?bars.map(([n,m],i)=>`<div class="split"><b>${i?'B':'A'} 路</b><span>${n} / ${m} 帧</span></div>${bar(n,m,'已校验帧数')}`).join('')+
      `<div class="split"><small>${index===2?'已校验 181 / 254 帧':'Hub 正在核对摘要'}</small><b>${index===2?'约剩 1.2 秒':'等待写入'}</b></div>`:
      `<div class="notice">${step==='ready'?'A 路已准备，等待 B 路确认。':'A、B 路正在板端缓存。'}</div>`}</div>
    <div class="split"><small>已封存 3 / 6 组</small><small>${index===2?'当前 61 帧 / 秒':'已通过设备自检'}</small></div>
      <div class="bottom">${b('pause',paused?'取消暂停计划':'本组完成后暂停','wide')}${story?'':b('advance',`演示 · ${paused&&step==='save'?'封存后暂停':label} ${icon('next')}`,'primary wide')}</div>`
}
function review(story){
  const answers=story?['ok','ok','ok','','','']:state.decisions
  const n=answers.filter(Boolean).length
  if(!story&&state.detail!==-1){
    const c=state.detail
    return `<div class="lead">${badge('Package · 双路')}<h2>${config[c]}</h2><p>正式选取 100 / 100 对 · 未配对 A 0、B 2</p></div>
      <div class="block"><h3>整组复核</h3><p>拒收保留两路实录，并添加一次原位复采。</p>
      <label>拒收原因<input id="why" maxlength="60" placeholder="例如，移动探头被碰到" value="${safe(state.reason[c])}"></label>
      ${b('reject','标记整组拒收','wide danger')}${b('approve','标记通过','wide primary')}</div>
      <div class="bottom">${b('closeDetail',icon('back')+' 返回复核','wide')}</div>`
  }
  return `<div class="lead">${badge('已封存 6 / 6','good')}<h2>确认本站结果</h2><p>每组包含 A、B 两路。点配置查看或拒收。</p></div>
    <div class="reviews"><div class="split"><small>配置</small><small>正式 / 目标</small><small>整组决定</small></div>
    ${config.map((x,i)=>`<div>${b('detail:'+i,x,'text')}<span>100 / 100</span>${b('decide:'+i,answers[i]==='retry'?'拒收':answers[i]==='ok'?icon('check')+'通过':'待确认',answers[i]==='retry'?'danger':answers[i]==='ok'?'accept':'',`aria-label="${x} ${answers[i]||'待确认'}"`)}</div>`).join('')}</div>
    <div class="bottom"><div class="split"><small>已确认 ${n} / 6 组</small>${b('all','其余标记通过','text')}</div>
    ${b('submit','提交本站审核','primary wide',n!==6?'disabled':'')}</div>`
}
function phone(step,story=false){
  let body=''
  if(step==='move')body=`<div class="lead">${badge(icon('pin')+' B · '+safe(state.alias))}
    <h2>向北移动 <em>1.00 m</em></h2><p>保持高度 1.20 m 和朝向，Tx 与 A 不动。</p></div>
    ${mapPreview()}<div class="split"><span><b>R007</b> · 目标坐标</span><small>北 / 东 / 上</small></div>
    <b class="xyz">4.925　/　3.287　/　1.200 m</b>
    <div class="bottom"><div class="split"><small>3 个信道 × 2 种制式</small>${link('devices','设备自检','text')}</div>
    ${b('start',`已到位并离场，开始 6 组 ${icon('next')}`,'primary wide')}</div>`
  else if(step==='review')body=review(story)
  else if(step==='error')body=`<div class="lead">${badge(icon('alert')+' 调度暂停','bad')}<h2>移动接收机 B 离线</h2><p>第 4 组 · CH6 · HT20 尚未录制</p></div>
    <div class="notice bad"><b>${safe(state.alias)} · C5 B</b><p>请检查供电和连接。重连后需重新自检并确认天线位置。</p></div>
    <div class="block"><h3>已封存 3 组</h3><p>CH1 两种制式和 CH6 HE20 已保留。后续三组暂停。</p></div>
    <div class="bottom">${link('devices','查看连接路径','wide')}${b('recover','演示重连、自检与原位确认','wide primary')}</div>`
  else if(step==='done'){
    const redo=state.cells[5].filter(s=>s==='retry').length
    body=`<div class="lead">${badge(redo?'有待复采组':'本站已完成',redo?'warn':'good')}<h2>${6-redo} / 6 组通过</h2>
      <p>${redo?'保留全部实录，仅补采拒收配置。':'可安全移动设备。下一站仍需确认到位。'}</p></div>
      <div class="block"><h3>${redo?'R007 · 原位补采':'R008 · 下一站'}</h3><p>${redo?config.filter((_,i)=>state.cells[5][i]==='retry').join('，'):'CH6 · HT20 待复采，另有 1 组已跳过。'}</p></div>
      <div class="bottom">${link('coverage','查看覆盖变化','wide')}${b('gaps','预览补采队列','primary wide')}</div>`
  }else if(step==='hold')body=`<div class="lead">${badge('调度已暂停','warn')}<h2>已封存 4 / 6 组</h2><p>剩余 CH11 两组。原位确认后可继续。</p></div><div class="bottom">${b('resume','演示原位确认和剩余两组','primary wide')}</div>`
  else body=liveStep(step,story)
  if(!story&&state.pro){
    body=`<div class="lead">${badge('专业视图 · 信息摘要')}<h2>R007 · 设备与计划</h2><p>S31　T001 固定发射<br>C5 A　R001 固定参考<br>C5 B　R007 移动目标</p></div><div class="block">${config.map((x,i)=>`<div class="split"><b>${x}</b><small>${task(i)} · 100 对</small></div>`).join('')}</div><p>完整波形和质检沿用现有系统。本稿仅示意视图切换。</p><div class="bottom">${b('pro','返回现场简洁模式','primary wide')}</div>`
  }
    const broken=step==='error'||(!story&&state.mode===4)
    if(!story&&step!=='error'&&step!=='review'&&step!=='done'&&(broken||state.mode!==2||mismatch()&&!state.ack)){
      body=`<div class="lead">${badge('等待检查',broken?'bad':'warn')}<h2>${broken?'移动接收机 B 离线':'请先核对连接'}</h2></div>
        <div class="notice ${broken?'bad':'warn'}"><b>现场演示使用 S31 网口 + 双缓存</b><p>当前接法为${routes[state.mode]}。${broken?'请恢复供电。':state.mode===2?'请确认期望接法差异。':'请在设备页切回双缓存示例。'}</p></div>
        <div class="bottom">${link('devices','检查设备与接法','primary wide')}</div>`
    }
  return `<article class="phone" ${story?'inert':''}>
    <div class="phead"><div class="split"><b>${icon('wave')} CSI Lab</b><span>教四 115 / Job 03</span></div>
    <div class="split"><strong>R007</strong><span>布置 06 / 17</span></div><div class="segments">${Array.from({length:17},(_,i)=>`<i class="${i<5?'past':i===5?'here':''}"></i>`).join('')}</div></div>
    <div class="pbody"><div class="split">${badge(icon(broken?'alert':'radio')+(broken?'2 / 3 在线':'3 台在线'),broken?'bad':'good')}${b('pro',state.pro&&!story?'简洁视图':'专业视图','text')}</div>${body}</div></article>`
}
function field(){
  return `<div class="studio"><div>${phone(state.stage)}</div><aside class="stack">
    <div><small>移动端　/　流程评审</small><h1>现场简洁模式</h1><p>用 R007 演示一次摆位完成六组配置。中间阶段聚焦第 4 组，手动推进，不实际发射。</p></div>
    <section class="box stack"><h3>切换演示阶段</h3><div class="stagegrid">${Object.entries(stages).map(([k,v])=>b('stage:'+k,v,'',`aria-pressed="${k===state.stage}" ${k==='done'&&state.cells[5].includes('todo')?'disabled':''}`)).join('')}</div>
    <div class="split">${link('story','三屏对照 '+icon('next'),'text')}${b('reset','重置本站','text')}</div></section>
    <section class="box stack"><h3>${icon('gear')} 现场设置</h3>
    ${['声音','振动','屏幕常亮'].map((s,i)=>toggle('setting:'+i,s,state.settings[i])).join('')}
    <details><summary>按事件设置提醒</summary>${['静置结束','录制开始','录制完成','回传完成','设备异常','本站全部完成'].map((s,i)=>toggle('setting:'+(i+3),s,state.settings[i+3])).join('')}</details>
    <small>仅演示开关，不播放、不振动、不请求系统权限。</small></section>
    </aside></div>`
}
function story(){
  return `<div class="split sheet"><h1>现场简洁模式</h1>${link('field','交互演示 '+icon('next'),'text')}</div><div class="trio">${['move','drain','review'].map((k,i)=>`<section><h3><em>0${i+1}</em>${['按指引摆位','等待缓存回传','逐组人工复核'][i]}</h3>${phone(k,true)}</section>`).join('')}</div>`
}
