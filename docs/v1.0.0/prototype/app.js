"use strict";

const topbar=document.getElementById('top'), page=document.getElementById('page')
const screens={field,story,queue,home,coverage,devices,data:records,calibration}
const route=()=>Object.hasOwn(screens,location.hash.slice(1))?location.hash.slice(1):'field'
function render(){
    const current=route()
  topbar.innerHTML=`<div class="mast"><a class="brand" href="#home">${icon('wave')}CSI Lab</a>
    <nav aria-label="原型页面">${Object.entries(pages).map(([k,name])=>`<a href="#${k}" ${k===current?'aria-current="page"':''}>${name}</a>`).join('')}</nav>
    <div class="row"><span>v1.0.0 · 离线原型</span>${b('theme',icon('moon'),'','aria-label="切换明暗主题"')}</div></div>`
  page.className=current
  page.innerHTML=screens[current]()
  document.title='CSI Lab · '+(pages[current]||'三屏对照')+' · 评审稿'
}
function go(id){
  if(route()!==id)location.hash=id
  else render()
}
function stage(key){
  state.stage=key
  state.detail=-1
  state.pro=false
  if(key==='move')state.paused=false
}
document.addEventListener('click',ev=>{
  const el=ev.target.closest('[data-go]')
  if(!el||el.disabled||el.closest('[inert]'))return
  const [action,x,y]=el.dataset.go.split(':'),i=+x,j=+y,s=state
  const pos=window.scrollY
  switch(action){
    case 'theme':
      document.documentElement.style.colorScheme=getComputedStyle(document.documentElement).colorScheme==='dark'||(getComputedStyle(document.documentElement).colorScheme!=='light'&&matchMedia('(prefers-color-scheme:dark)').matches)?'light':'dark'
      return
    case 'stage':stage(x);break
    case 'start':stage('ready');break
    case 'advance':stage(({ready:'record',record:'drain',drain:'save',save:s.paused?'hold':'review'})[s.stage]);break
    case 'pause':s.paused=!s.paused;break
    case 'resume':s.paused=false;stage('review');break
    case 'recover':stage('ready');break
    case 'pro':s.pro=!s.pro;break
    case 'reset':s.cells[5]=fixture()[5];s.decisions.fill('');s.reason.fill('');stage('move');break
    case 'detail':s.detail=i;break
    case 'closeDetail':s.detail=-1;break
    case 'decide':s.decisions[i]=s.decisions[i]==='ok'?'':'ok';break
    case 'approve':s.decisions[s.detail]='ok';s.detail=-1;break
    case 'reject':{
      const input=document.getElementById('why')
      if(!input.value.trim()){
        input.setCustomValidity('请填写本组拒收原因')
        input.reportValidity()
        input.oninput=()=>input.setCustomValidity('')
        return
      }
      s.reason[s.detail]=input.value.trim();s.decisions[s.detail]='retry';s.detail=-1;break
    }
    case 'all':s.decisions=s.decisions.map(v=>v||'ok');break
    case 'submit':
      if(!s.decisions.every(Boolean))return
      s.cells[5]=s.decisions.slice();s.selected=[5,Math.max(0,s.decisions.indexOf('retry'))];s.column=-1;s.filter=0;stage('done');break
    case 'single':s.single=s.selected.slice();s.gaps=true;return go('queue')
    case 'gaps':s.single=null;s.gaps=true;return go('queue')
    case 'up':
    case 'down':{
      const list=queueRows(),a=s.custom.indexOf(list[i].r),other=list[i+(action==='up'?-1:1)]
      if(!other)return
      const d=s.custom.indexOf(other.r)
      ;[s.custom[a],s.custom[d]]=[s.custom[d],s.custom[a]]
      break
    }
    case 'job':s.column=-1;s.filter=0;break
    case 'column':s.column=i;s.filter=0;s.selected=[s.selected[0],i];break
    case 'cell':
      s.selected=[i,j]
      if(route()!=='coverage'){s.column=-1;s.filter=0;return go('coverage')}
      break
    case 'ack':s.ack=true;break
    case 'test':s.check=1;break
    case 'trial':if(s.mode!==4&&(!mismatch()||s.ack)&&s.check===1)s.check=2;break
    case 'name':{
      const input=document.getElementById('alias')
      input.value=input.value.trim()
      if(!input.reportValidity())return
      s.alias=input.value;break
    }
    case 'records':s.phy=j+1;s.dataRow=i;s.dataCol=j;s.view=1;return go('data')
    case 'view':s.view=i;break
    case 'pick':s.dataRow=i;s.dataCol=j;break
    case 'point':s.dataRow=i;break
    case 'restore':s.bin=false;break
    case 'cal':s.cal=i;s.compensate=false;return go('calibration')
  }
  render()
  window.scrollTo(0,pos)
    if(innerWidth<=900&&['point','pick','cell'].includes(action))page.querySelector('aside')?.scrollIntoView()
    if(innerWidth<=700&&['stage','reset'].includes(action))page.querySelector('.phone')?.scrollIntoView()
})
document.addEventListener('change',ev=>{
  const el=ev.target
  if(!el.dataset.change)return
  const [key,n]=el.dataset.change.split(':')
  if(key==='setting'){state.settings[n]=el.checked;return}
  state[key]=el.type==='checkbox'?el.checked:+el.value
  if(['mode','preset'].includes(key)){state.check=0;state.ack=false}
  if(key==='cal')state.compensate=false
  render()
})
window.addEventListener('hashchange',()=>{render();window.scrollTo(0,0)})
render()
