"use strict";

function records(){
  const s=state
  const all=s.cells.flatMap((row,r)=>row.flatMap((v,c)=>['ok','retry'].includes(v)?[{r,c,v}]:[]))
  const group=all.filter(o=>!s.phy||o.c===s.phy-1),selected=group.find(o=>o.r===s.dataRow&&o.c===s.dataCol)??group.find(o=>o.r===s.dataRow)??group[0]
  function recordButton({r,c,v}){
    return b(`pick:${r}:${c}`,`<b>${point(r)} · ${config[c]}</b> ${badge(statusName[v],statusColor[v])}`,'split record',`aria-pressed="${r===selected?.r&&c===selected?.c}"`)
  }
  const modes=['层级','表格','空间','回收站']
  let content=''
  if(s.view===0)content=`<h3>教四 115　/　Job 03</h3>`+config.map((x,i)=>{
    const rows=group.filter(o=>o.c===i)
    return rows.length?`<details ${i===selected?.c?'open':''}><summary>${task(i)}　${x}　·　${rows.length} Package</summary><div class="stack">${rows.map(recordButton).join('')}</div></details>`:''
  }).join('')
  if(s.view===1)content=`<div class="split"><h3>跨任务归档</h3><small>${group.length} 组 · ${group.length*2} Item</small></div>${group.map(recordButton).join('')}`
  if(s.view===2)content=`<h3>移动 B　/　1.20 m</h3><p>平面示意 · 北朝上。数字为通过组数 / 当前计划数。</p>
    <div class="space">${s.cells.map((row,r)=>{
      const hits=group.filter(o=>o.r===r), k=hits.filter(o=>o.v==='ok').length
      return b('point:'+r,`${point(r)}<br>${k} / ${s.phy?1:6}`,k?'accept':'',`${hits.length?'':'disabled'} aria-pressed="${selected?.r===r}" style="grid-area:${6-xy(r)[0]}/${1+xy(r)[1]}"`)
    }).join('')}</div>`
    if(s.view===3)content=`<h3>回收与恢复 · 历史演示档案</h3>
    <div class="block"><h3>Job 01 · 设备试测</h3><p>1 Package，2 Item · 逻辑回收，仍占用 128 KB</p>
    ${s.bin?b('restore','恢复整组'):'<div role="status" class="notice good">已恢复至 Job 01，保留两个 Item。</div>'}</div>
    <div class="block"><h3>Job 02 · 已发布样本</h3><p>H5 版本仍在引用，禁止永久清理。</p>${b('locked','受保护','wide','disabled')}</div>`
  return `${title('数据管理中心',link('coverage','返回覆盖'),'教四 115　/　数据')}
    <div class="split toolbar"><div class="row">${modes.map((t,i)=>b('view:'+i,t,'',`aria-pressed="${s.view===i}"`)).join('')}</div>
    ${s.view===3?'':`<label>Job 03 <select aria-label="筛选配置" data-change="phy">${opts(['所有配置',...config],s.phy)}</select></label>`}</div>
    <div class="layout"><section class="box stack">${content}</section><aside class="box stack">
    ${s.view===3?'<h3>整组保护</h3><p>拒收和回收分别记录。此处用其他 Job 演示整组恢复，不影响采集覆盖。</p>':
    !selected?'<p>暂无对应档案。</p>':`<h3>Package　/　${point(selected.r)}</h3><p>${task(selected.c)} · ${config[selected.c]}<br>正式选取 100 / 100 对</p>
    <div>${badge(statusName[selected.v],statusColor[selected.v])}</div>
    <div class="block"><b>Item A · R001</b><p>固定参考　/　C5 A</p></div>
    <div class="block"><b>Item B · ${point(selected.r)}</b><p>移动目标　/　C5 B</p></div>
    ${b('cell:'+selected.r+':'+selected.c,'定位原站次 '+icon('next'),'primary')}${b('cal:'+selected.c,'检查模板适用性')}`}</aside></div>`
}
function calibration(){
  const ok=state.cal%2===0
  return `${title('相位校准',link('data','返回数据'),'管理　/　内置模板')}
    <div class="layout"><section class="box stack"><div class="split"><h2>COM13 固定相位模板</h2>${badge('内置 · 默认')}</div>
    <p>he20_com13.csv　·　采集来源标记 COM13</p>
    ${[['发射机','S31 · 固件 ID 2'],['信道','CH1 / CH6 / CH11'],['制式','HE SU · 20 MHz · 自动 LTF'],['有效子载波','242 个 · −122 至 −2 和 +2 至 +122'],['处理范围','预览和指定的派生数据，原始 CSI 不变']].map(([a,c])=>`<div class="split line"><small>${a}</small><b>${c}</b></div>`).join('')}
    <div class="notice">模板来自实测。补偿后相位变平不能证明已经分离硬件响应。</div></section>
    <aside class="box stack"><h3>当前配置</h3><small>固定 S31 发射 · 自动 LTF</small>
    <select aria-label="核对配置" data-change="cal">${opts(config,state.cal)}</select>
    <div class="notice ${ok?'good':'warn'}">${ok?'频点与制式匹配，可选用 COM13。':'HT20 不适用此模板。请保留原始预览或改用 HE20。'}</div>
    <label class="toggle"><input type="checkbox" data-change="compensate" ${ok&&state.compensate?'checked':''} ${ok?'':'disabled'}>预览时应用模板补偿</label>
    <small>${ok&&state.compensate?'已选择 COM13 · 两路共用':'当前为原始预览'}。本稿仅核对配置。</small></aside></div>`
}
