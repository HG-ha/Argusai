'use strict';
const $=id=>document.getElementById(id);
let sid='',run='',offset=0,polling=false,sending=false,loading=false,stopped=false,live=null,lastRefresh=0,loadToken=0,pending=false,isZh=true;
const drafts=new Map();let viewMode='chat',tickTimer=null,hasVisibilityCall=false;
function L(zhText,enText){return isZh?zhText:enText}
function applyPetTheme(theme){
 const next=theme==='light'?'light':'dark';
 if(document.documentElement.getAttribute('data-theme')!==next){
  document.documentElement.setAttribute('data-theme',next);
 }
}
function applyPetI18n(locale){
 isZh=String(locale||'zh').toLowerCase().startsWith('zh');
 document.documentElement.lang=isZh?'zh-CN':'en';
 for(const [id,z,en] of [['menu-chat','聊天','Chat'],['menu-workbench','打开工作台','Open workbench'],['menu-snap','贴边吸附','Snap to edges'],['menu-recover','桌宠归位','Bring back'],['menu-hide','隐藏桌宠','Hide companion'],['snap-label','贴边吸附','Snap to edges'],['recover','桌宠归位','Bring back'],['approval','需要确认 · 打开工作台 ↗','Confirmation needed · Open workbench ↗']]){if($(id))$(id).textContent=isZh?z:en}
 for(const [id,z,en] of [['action-chat','聊天','Chat'],['action-workbench','打开工作台','Open workbench'],['action-more','更多','More'],['workbench','打开工作台','Open workbench'],['tasks-toggle','任务与会话','Tasks & sessions'],['send','发送','Send'],['close','收起','Collapse']]){const el=$(id);if(el){el.title=isZh?z:en;el.setAttribute('aria-label',isZh?z:en)}}
 $('input').placeholder=L('交给 ArgusAI…','Ask ArgusAI…');
 $('input').setAttribute('aria-label',L('消息','Message'));
 $('session').setAttribute('aria-label',L('选择对话','Choose conversation'));
 $('session-menu').setAttribute('aria-label',L('对话列表','Conversation list'));
 $('tasks').setAttribute('aria-label',L('当前任务','Active tasks'));
 $('pet-actions').setAttribute('aria-label',L('桌宠操作','Companion actions'));
}
function queueTick(delay){clearTimeout(tickTimer);if(!stopped)tickTimer=setTimeout(tick,delay)}
const api=()=>window.pywebview.api;
function status(text,error=false,deferLayout=false){
 const indicator=$('status'),style=error?'error':'';
 if(indicator.textContent===text&&indicator.className===style)return false;
 indicator.textContent=text;
 indicator.title=text;
 indicator.className=style;
 if(!deferLayout)layout();
 return true;
}
// Escape model output before adding a small, local Markdown subset. Never accept HTML.
function escapeMarkdown(text){return String(text).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function inlineMarkdown(text){
 const saved=[];const stash=html=>'\u0000'+(saved.push(html)-1)+'\u0000';
 let value=String(text).replace(/\u0000/g,'').replace(/`([^`\n]+)`/g,(_,code)=>stash('<code>'+escapeMarkdown(code)+'</code>'));
 value=value.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/gi,(_,label,url)=>stash('<a href="'+escapeMarkdown(url)+'" target="_blank" rel="noopener noreferrer">'+escapeMarkdown(label)+'</a>'));
 value=escapeMarkdown(value).replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/__([^_\n]+)__/g,'<strong>$1</strong>').replace(/\*([^*\n]+)\*/g,'<em>$1</em>').replace(/~~([^~\n]+)~~/g,'<del>$1</del>');
 return value.replace(/\u0000(\d+)\u0000/g,(_,i)=>saved[Number(i)]||'');
}
function renderMarkdown(text){
 const lines=String(text||'').replace(/\r\n?/g,'\n').split('\n');let html='',paragraph=[],list='',fence='',code=[];
 const flush=()=>{if(paragraph.length){html+='<p>'+paragraph.map(inlineMarkdown).join('<br>')+'</p>';paragraph=[]}if(list){html+='</'+list+'>';list=''}};
 for(const line of lines){
  const marker=line.match(/^\s*(`{3,}|~{3,})(.*)$/);
  if(fence){if(marker&&marker[1][0]===fence[0]&&marker[1].length>=fence.length){html+='<pre><code>'+escapeMarkdown(code.join('\n'))+'</code></pre>';fence='';code=[]}else code.push(line);continue}
  if(marker){flush();fence=marker[1];continue}
  if(!line.trim()){flush();continue}
  const heading=line.match(/^#{1,6}\s+(.+)$/);if(heading){flush();html+='<h4>'+inlineMarkdown(heading[1])+'</h4>';continue}
  const item=line.match(/^\s*(?:([-+*])|\d+[.)])\s+(.+)$/);
  if(item){const kind=item[1]?'ul':'ol';if(paragraph.length||list&&list!==kind)flush();if(!list){list=kind;html+='<'+kind+'>'}html+='<li>'+inlineMarkdown(item[2])+'</li>';continue}
  if(/^>\s?/.test(line)){flush();html+='<blockquote>'+inlineMarkdown(line.replace(/^>\s?/,''))+'</blockquote>';continue}
  if(list)flush();paragraph.push(line);
 }
 flush();if(fence)html+='<pre><code>'+escapeMarkdown(code.join('\n'))+'</code></pre>';return html;
}
function renderReply(element,text){element.dataset.source=text;element.innerHTML=renderMarkdown(text)}
function message(role,text){
 const element=document.createElement('div');
 element.className=role==='user'?'message user':'message assistant';
 if(role==='user')element.textContent=text;
 else renderReply(element,text);
 const messages=$('messages');
 messages.append(element);
 if(messages.childElementCount>12)messages.firstElementChild.remove();
 return element;
}
function scrollMessages(){const messages=$('messages');messages.scrollTop=messages.scrollHeight;}
function updatePending(value,deferLayout=false){
 const wasPending=pending;
 pending=Boolean(value);
 $('approval').hidden=!pending;
 if(pending)return status(L('等待你的确认，请在工作台处理','Waiting for your confirmation in workbench'),false,deferLayout);
 if(wasPending)return status('',false,deferLayout);
 return false;
}
function layout(){
 if(viewMode!=='chat'||stopped)return;
 const context=$('context');context.style.maxHeight='160px';
 const height=Math.ceil(document.body.getBoundingClientRect().height);
 api().chat_layout(Math.min(420,Math.max(52,height)),280,viewMode).catch(()=>{});
}
function resizeInput(deferLayout=false){
 const input=$('input');
 input.style.height='34px';
 input.style.height=Math.min(70,input.scrollHeight)+'px';
 if(!deferLayout)layout();
}
function buttons(){
 const busy=sending||loading;
 $('send').disabled=busy||!!run;
 $('input').disabled=busy;
 $('session').disabled=busy;
 $('new').disabled=busy;
}
function showMode(mode){
 viewMode=mode;
 $('pet-menu').hidden=mode!=='menu';
 $('chat-shell').hidden=mode!=='chat';
 $('pet-actions').hidden=mode!=='toolbar';
 document.body.classList.toggle('toolbar-view',mode==='toolbar');
 document.body.classList.toggle('menu-view',mode==='menu');
}
async function load(target=''){
 if(sid)drafts.set(sid,$('input').value);
 const token=++loadToken;
 loading=true;
 buttons();
 try{
  const r=await api().chat_snapshot(target);
  if(token!==loadToken)return false;
  if(!r.ok)throw Error(r.error);
  showMode(r.mode||'chat');
  applyPetTheme(r.theme);
  applyPetI18n(r.locale);
  $('menu-snap').setAttribute('aria-checked',String(!!r.snap));
  if(viewMode!=='chat'){if(viewMode==='menu')$('menu-chat')?.focus({preventScroll:true});return true;}
  sid=r.session_id;run=r.active_run||'';offset=0;live=null;
  $('input').value=drafts.get(sid)||'';
  resizeInput(true);
  $('snap').checked=!!r.snap;
  renderSessions(r.sessions);
  $('messages').replaceChildren();
  for(const entry of (r.messages||[]).slice(-12))message(entry.role,entry.text);
  $('title').textContent='ArgusAI';
  renderTasks(r.sessions);
  status(run?L('Agent 正在处理…','Agent is working…'):'',false,true);
  updatePending(r.pending,true);
  lastRefresh=Date.now();
  layout();
  scrollMessages();
  return true;
 }finally{
  if(token===loadToken){loading=false;buttons();}
 }
}
function renderTasks(sessions){$('tasks').replaceChildren();for(const s of sessions.filter(s=>s.running||s.pending)){const b=document.createElement('button');b.type='button';b.className='task';b.textContent=(s.pending?L('◉ 待确认 · ','◉ Needs confirm · '):L('● 进行中 · ','● Running · '))+s.name;b.onclick=()=>{if(!sending&&!loading)load(s.id).catch(e=>status(e.message,true))};$('tasks').append(b)}}
async function tick(){
 if(stopped||polling||viewMode!=='chat')return;
 if(loading||sending){queueTick(400);return;}
 polling=true;
 let nextDelay=run?400:5000;
 const token=loadToken, selected=sid;
 try{
  if(run){
   const expected=run;
   const r=await api().chat_events(selected,expected,offset);
   if(token!==loadToken||stopped||run!==expected)return;
   if(!r.ok){run='';nextDelay=5000;status(r.error,true);buttons();return;}
   offset=r.next;
   let dirtyLayout=updatePending(r.pending,true);
   const messages=$('messages');
   const follow=messages.scrollHeight-messages.clientHeight-messages.scrollTop<24;
   let failed=false;
   for(const event of r.events){
    if(event.kind==='text'||event.kind==='reply'){
     if(!live)live=message('assistant','');
     const text=event.kind==='reply'?event.text:(live.dataset.source||'')+event.text;
     renderReply(live,text);
     dirtyLayout=true;
    }else{
     failed ||= event.kind==='error';
     dirtyLayout=status(event.text,event.kind==='error',true)||dirtyLayout;
    }
   }
   if(r.done){run='';nextDelay=5000;if(!failed&&!pending)dirtyLayout=status('',false,true)||dirtyLayout;buttons();}
   if(r.pending&&!failed)dirtyLayout=status(L('等待你的确认，请在工作台处理','Waiting for your confirmation in workbench'),false,true)||dirtyLayout;
   if(dirtyLayout)layout();
   if(follow)scrollMessages();
  }else if(Date.now()-lastRefresh>=4900){
   const r=await api().chat_snapshot(selected,false);
   if(token!==loadToken||stopped||sending)return;
   lastRefresh=Date.now();
   if(!r.ok){nextDelay=5000;status(r.error||L('刷新失败','Refresh failed'),true);return;}
   applyPetTheme(r.theme);
   if(r.active_run||r.session_id!==selected){const loaded=await load();nextDelay=loaded&&run?400:5000;return;}
   renderTasks(r.sessions);
   if(updatePending(r.pending,true))layout();
  }
 }catch(e){
  nextDelay=run?400:5000;
  if(token===loadToken&&!stopped)status(e.message,true);
 }finally{polling=false;if(viewMode==='chat')queueTick(nextDelay);}
}
function closeSessions(){ $('session-menu').hidden=true;$('session').setAttribute('aria-expanded','false');layout() }
function renderSessions(sessions){
 const rows=[...sessions];if(sid&&!rows.some(s=>s.id===sid))rows.unshift({id:sid,name:L('新对话','New chat')});
 $('session-name').textContent=rows.find(s=>s.id===sid)?.name||L('选择对话','Choose chat');$('session-menu').replaceChildren();
 for(const row of rows){const button=document.createElement('button');button.type='button';button.className='session-option';button.setAttribute('role','option');button.setAttribute('aria-selected',String(row.id===sid));button.textContent=row.name;button.onclick=()=>{closeSessions();load(row.id).catch(e=>status(e.message,true))};$('session-menu').append(button)}
 $('session-menu').hidden=true;$('session').setAttribute('aria-expanded','false');
}
$('session').onclick=()=>{const menu=$('session-menu');menu.hidden=!menu.hidden;$('session').setAttribute('aria-expanded',String(!menu.hidden));layout();if(!menu.hidden)(menu.querySelector('[aria-selected=true]')||menu.firstElementChild)?.focus()};
$('session-menu').onkeydown=e=>{const rows=[...$('session-menu').children],index=rows.indexOf(document.activeElement);if(e.key==='Escape'){closeSessions();$('session').focus();e.stopPropagation()}else if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();rows[(index+(e.key==='ArrowDown'?1:-1)+rows.length)%rows.length]?.focus()}};
document.addEventListener('click',e=>{if(!e.target.closest('#session-picker')&&!$('session-menu').hidden)closeSessions()});
$('recover').onclick=()=>api().reset_position().catch(e=>status(e.message,true));
$('new').onclick=async()=>{try{const r=await api().chat_new();if(!r.ok)throw Error(r.error);await load(r.session_id)}catch(e){status(e.message,true)}};
$('workbench').onclick=$('approval').onclick=()=>api().open_assistant().catch(e=>status(e.message,true));
$('close').onclick=()=>api().chat_hide().catch(()=>{});
$('tasks-toggle').onclick=()=>{$('context').hidden=!$('context').hidden;if($('context').hidden)closeSessions();layout()};
$('snap').onchange=async()=>{const value=$('snap').checked;try{const r=await api().snap_enabled(value);if(!r?.ok)throw Error(r?.error||L('保存失败','Save failed'))}catch(e){$('snap').checked=!value;status(e.message,true)}};
$('input').oninput=()=>resizeInput(false);
let imeComposing=false,imeEndedAt=-Infinity;
$('input').addEventListener('compositionstart',()=>{imeComposing=true;imeEndedAt=-Infinity});
$('input').addEventListener('compositionend',()=>{imeComposing=false;imeEndedAt=performance.now()});
$('input').addEventListener('keyup',e=>{if(e.key===' '||e.code==='Space'||/^[0-9]$/.test(e.key||'')||e.key==='Enter'||e.key==='Escape')imeEndedAt=-Infinity});
$('input').addEventListener('blur',()=>{imeComposing=false;imeEndedAt=-Infinity});
function isPetImeKeydown(e){const postEnd=imeEndedAt>-Infinity&&performance.now()-imeEndedAt<40;imeEndedAt=-Infinity;return Boolean(imeComposing||e.isComposing||e.keyCode===229||e.which===229||e.key==='Process'||(postEnd&&(e.key==='Enter'||e.key==='Escape')))}
$('input').onkeydown=e=>{if(isPetImeKeydown(e))return;if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();document.querySelector('form').requestSubmit()}};
document.querySelector('form').onsubmit=async e=>{
 e.preventDefault();
 if(sending||loading||run)return;
 const input=$('input'),text=input.value.trim(),draftSession=sid;
 if(!text)return;
 sending=true;
 buttons();
 try{
  if(!sid){
   const created=await api().chat_new();
   if(!created.ok)throw Error(created.error);
   sid=created.session_id;
  }
  const r=await api().chat_send(sid,text);
  if(!r.ok)throw Error(r.error||L('发送失败','Send failed'));
  drafts.delete(draftSession);
  drafts.delete(sid);
  input.value='';
  input.style.height='34px';
  message('user',text);
  run=r.run_id;offset=0;live=null;
  status(L('Agent 正在处理…','Agent is working…'),false,true);
  layout();
  scrollMessages();
  queueTick(400);
 }catch(error){status(error.message,true)}
 finally{sending=false;buttons();if(!stopped&&viewMode==='chat')input.focus();}
};
window.addEventListener('pywebviewready',()=>{
 setTimeout(()=>{
  if(hasVisibilityCall||stopped||loading)return;
  load().then(()=>tick()).catch(e=>status(e.message,true));
 },200);
},{once:true});
window.addEventListener('beforeunload',()=>{stopped=true;clearTimeout(tickTimer)});
window.petChatVisibility=(value,mode)=>{
 hasVisibilityCall=true;
 clearTimeout(tickTimer);
 stopped=!value;
 if(!value){loadToken+=1;loading=false;return;}
 if(mode)showMode(mode);
 load().then(loaded=>{
  if(loaded&&!stopped&&mode==='chat'&&viewMode==='chat')$('input').focus({preventScroll:true});
  queueTick(run?400:5000);
 }).catch(e=>status(e.message,true));
};

$('menu-chat').onclick=()=>api().chat_open().catch(e=>status(e.message,true));
$('menu-workbench').onclick=$('workbench').onclick;
$('menu-snap').onclick=async()=>{try{const value=$('menu-snap').getAttribute('aria-checked')!=='true';const r=await api().snap_enabled(value);if(r?.ok){$('menu-snap').setAttribute('aria-checked',String(value));$('snap').checked=value}}catch(e){status(e.message,true)}};
$('menu-recover').onclick=()=>api().reset_position().catch(e=>status(e.message,true));
$('menu-hide').onclick=()=>api().hide().catch(e=>status(e.message,true));
$('pet-menu').onkeydown=e=>{if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();const items=[...$('pet-menu').querySelectorAll('button')];const idx=items.indexOf(document.activeElement);items[(idx+(e.key==='ArrowDown'?1:-1)+items.length)%items.length]?.focus()}};
document.addEventListener('keydown',e=>{if(isPetImeKeydown(e))return;if(e.key==='Escape'){if(viewMode==='chat'&&!$('session-menu').hidden){closeSessions();$('session').focus();e.stopPropagation();return;}api().chat_hide().catch(()=>{})}});

$('action-chat').onclick=()=>api().chat_open().catch(()=>{});
$('action-workbench').onclick=$('menu-workbench').onclick;
$('action-more').onclick=()=>api().menu().catch(()=>{});
window.addEventListener('blur',()=>{if(!stopped&&viewMode!=='chat')api().dismiss_actions(viewMode).catch(()=>{})});
