"use strict";

function home(){
  const n=counts()
  return `${title('实验总览',link('devices','设备自检')+link('queue','编排队列','primary'),'PC-A　/　CSI Lab')}
    <div class="twocol"><div class="box stack"><div class="split"><h3>${icon('pin')} 上次任务提醒</h3>${badge('联合队列')}</div>
    <h2>教四 115　/　Job 03</h2><p>已完成 ${n.done} / 17 个布置 · 通过 ${n.ok} / 102 个配置</p>
    ${bar(n.ok,102,'通过配置')}<div class="split"><small>打开时核对当前进度，不自动启动。</small>${link(state.stage==='done'?'coverage':'field','查看上次任务 '+icon('next'),'primary')}</div></div>
    <div class="box stack"><div class="split"><h3>${icon('radio')} 设备概况</h3>${link('devices','查看拓扑','text')}</div>
    <h2>${state.mode===4?2:3} / 3 台板卡在线</h2><p>${routes[state.mode]}　·　2 台上位机</p>
    <div class="row">${badge('PC-A · Hub','good')}${badge('MiniHost · Agent','good')}${state.mode===4?badge('B 离线','bad'):''}</div></div></div>
    ${stats([['本次实验 · 已通过',n.ok+' 组'],['待复采',n.retry+' 组'],['今日封存',n.ok+n.retry+' 组'],['原始数据 / 已发布','3.2 GB · 2 H5']])}
    <div class="box stack"><div class="split"><h3>需要处理</h3>${link('coverage','查看完整覆盖','text')}</div><div class="split"><span>R008　·　CH6 HT20　·　移动探头被碰到</span>${b('cell:6:3','定位待复采项')}</div>
    <div class="split"><span>R008　·　CH11 HT20　·　已跳过</span>${b('cell:6:5','查看原计划')}</div></div>`
}
// 布置原序采用规则网格。仅在演示路线比较中使用相对坐标，北为第一维。
const xy=i=>[i%6,Math.floor(i/6)]
const dist=(a,b)=>Math.hypot(xy(a)[0]-xy(b)[0],xy(a)[1]-xy(b)[1])
const lengthOf=ids=>ids.reduce((s,r,i)=>s+dist(i?ids[i-1]:4,r),0)
function orderRows(ids){
  if(state.order===4)return state.custom.filter(r=>ids.includes(r))
  if(state.order!==3)return ids
  const left=ids.slice(),near=[]
  while(left.length){
    const start=near.at(-1)??4
    left.sort((a,b)=>dist(start,a)-dist(start,b)||a-b)
    near.push(left.shift())
  }
  const snake=ids.slice().sort((a,b)=>xy(a)[1]-xy(b)[1]||(xy(a)[1]%2?b-a:a-b))
  return [ids,snake,near].sort((a,b)=>lengthOf(a)-lengthOf(b))[0]
}
function queueRows(){
  const rows=state.cells.map((row,r)=>({r,cols:row.flatMap((s,c)=>
    state.single?(r===state.single[0]&&c===state.single[1]&&eligible(s)?[c]:[]):(!state.gaps||eligible(s)?[c]:[]))}))
  if(state.order===0)return config.flatMap((x,c)=>rows.filter(row=>row.cols.includes(c)).map(row=>({r:row.r,cols:[c]})))
  return orderRows(rows.filter(row=>row.cols.length).map(row=>row.r)).map(r=>rows[r])
}
function queue(){
  const rows=queueRows(),total=rows.reduce((a,r)=>a+r.cols.length,0)
  return `${title('联合采集队列',link('coverage','查看覆盖')+link('field','演示 R007 六组 '+icon('next'),'primary'))}
    <section class="box stack"><div class="split"><div><h3>布置与执行顺序</h3><p>发射 S31 · T001　/　参考 A · R001　/　移动 B · R002 – R018</p></div>
    <label>排序 <select aria-label="执行顺序" data-change="order">${opts(['按 Task','接收位置优先','发射位置优先','最短移动距离 · 估算','自定义'],state.order)}</select></label></div>
    <div class="split">${state.single?b('gaps','清除单格范围，查看全部缺口'):toggle('gaps','仅缺失及待复采',state.gaps)}
    <small>${state.single?'当前从覆盖矩阵选中 1 格':state.gaps?'已有通过、已跳过及待审核的配置不入队':'全计划预览，包含已完成和跳过项'}</small></div></section>
    ${stats([['计划配置',total+' / 102'],['到访次数',rows.length+' 次'],['合并减少的确认',total-rows.length+' 次'],['估算移动距离',lengthOf(rows.map(x=>x.r)).toFixed(1)+' m']])}
    <section class="box stack"><div class="split"><h3>队列预览</h3><small>单 Tx 示例 · 直线估算，未考虑障碍物</small></div>
    ${rows.map(({r,cols},i)=>`<div class="qrow"><small>${String(i+1).padStart(2,'0')}</small><b>${point(r)}</b><div class="row">${cols.map(c=>badge(config[c],state.cells[r][c]==='retry'?'bad':'blue')).join('')}</div>
    ${state.order===4?`<div class="row">${b('up:'+i,icon('move'),'','aria-label="上移" '+(!i?'disabled':''))}${b('down:'+i,icon('down'),'','aria-label="下移" '+(i===rows.length-1?'disabled':''))}</div>`:`<small>${cols.length} 组</small>`}</div>`).join('')||'<p>当前选择已无可补采的配置。</p>'}</section>`
}
function coverage(){
  const n=counts(), [r,c]=state.selected, s=state.cells[r][c], col=state.column
  const keys=Object.keys(statusName),subset=state.cells.map((row,i)=>[row,i]).filter(([row])=>!state.filter||(col<0?row:[row[col]]).includes(keys[state.filter-1]))
    return `${title(col<0?'Job 采集覆盖':`${task(col)} · ${config[col]}`,(col>=0?b('job',icon('back')+' 返回 Job'):'')+b('gaps','预览全 Job 补采 · '+n.left+' 组','primary'))}
    ${stats([['配置覆盖',n.ok+' / 102',bar(n.ok,102,'配置覆盖')],['布置完成',n.done+' / 17',bar(n.done,17,'布置完成')],['未到访 / 待复采',n.todo+' / '+n.retry],['已跳过 / 待审核',n.skip+' / '+n.wait]])}
    <div class="layout"><section class="box stack"><div class="split"><h3>${col<0?'布置 × 配置':`已通过 ${state.cells.filter(row=>row[col]==='ok').length} / 17 站`}</h3>
    <select aria-label="筛选状态" data-change="filter">${opts(['全部状态',...Object.values(statusName)],state.filter)}</select></div>
    <div class="scroll"><table class="matrix"><thead><tr><th>移动 B</th>${col<0?config.map((x,i)=>`<th>${b('column:'+i,x.replace(' · ','<br>'),'text')}</th>`).join(''):'<th>原站号</th><th>进度</th><th>正式选取</th>'}</tr></thead><tbody>
    ${subset.map(([row,i])=>`<tr><th>${point(i)}</th>${col>=0?`<td>#${i+1}</td>`:''}${row.map((v,j)=>col<0||j===col?`<td>${b(`cell:${i}:${j}`,col<0?({ok:'✓',skip:'跳',todo:'·',retry:'重',wait:'审'})[v]:statusName[v],statusColor[v],`aria-pressed="${i===r&&j===c}" aria-label="${point(i)} ${config[j]} ${statusName[v]}"`)}</td>`:'').join('')}${col>=0?`<td>${['ok','retry'].includes(row[col])?'100 对':'—'}</td>`:''}</tr>`).join('')}
    </tbody></table></div>${!subset.length?'<p>没有符合条件的布置。</p>':''}<small>✓ 已通过　· 未到访　重 待复采　跳 已跳过　审 待审核</small></section>
    <aside class="box stack"><div class="split"><h3>选中格</h3>${badge(statusName[s],statusColor[s])}</div>
    <h2>${point(r)}　/　${task(c)}</h2><p>${config[c]}　·　目标 100 对<br>Tx T001　/　A R001　/　B ${point(r)}</p>
    <div class="notice ${statusColor[s]}">${s==='retry'?'整组已拒收 · '+safe(r===5?state.reason[c]:'移动探头被碰到'):s==='skip'?'已跳过。恢复站次后可加入补采。':s==='ok'?'已通过，正式选取 100 对。':'当前站次尚无通过记录。'}</div>
    ${eligible(s)?b('single','只补这一格 '+icon('next'),'primary'):''}${col<0?b('column:'+c,'进入该 Task'):''}
    ${s==='ok'||s==='retry'?b('records:'+r+':'+c,'查看归档记录'):''}<small>点列头查看 Task，点格子查看原站次。</small></aside></div>`
}
