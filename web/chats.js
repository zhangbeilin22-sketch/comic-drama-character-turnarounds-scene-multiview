let repository;
let chats=[], current=null;
const draftFields=['messageInput','outfitInput','nameInput','promptOnly','reviseCheck','sceneViews','styleSel','customStyleInput'];
const canvasFields=['layoutSel','backgroundSel','sizeSel','providerSel','localModelSel','stepsInput','cfgInput'];
const h3Fields={h3AspectRatio:'aspect_ratio',h3Megapixels:'megapixels',h3Multiple:'multiple',h3ExpandPrompt:'expand_prompt'};
let changeNumber=0;
let syncTimer;
const chatUpdates=typeof BroadcastChannel==='function'?new BroadcastChannel('threeviews.changes'):null;
const referenceUploads=new WeakMap();
const observing=new WeakSet();
const submitting=new WeakSet();
const planning=new Set();
const acknowledgements=new Map();
const deletingChats=new Set();
const attemptedDeletes=new Set();
function deletionPending(c){return c.deleteRequested||deletingChats.has(c.id);}
function revisionTarget(c){return c?.draft.revisionSelection||c?.lastImage;}
function resumeDeletes(){
  for(const c of chats)if(c.deleteRequested&&!attemptedDeletes.has(c.id))deleteChat(c);
}
const modeCopy={
  character:{
    heading:'角色设计 / 工作台', welcome:'welcome', inputLabel:'人物描述或修改要求',
    placeholder:'写下人物描述或修改要求，也可拖入或粘贴参考图（Ctrl+Enter 发送）',
    name:'短名，例如：程序员02', empty:'请描述人物或上传身份参考图',
    example:'24 岁青年，深棕色短碎发，眉骨分明，身形偏瘦。米白衬衫卷至手肘，苔绿色帆布围裙交叉系在背后，深灰长裤、棕色工装靴。'
  },
  scene:{
    heading:'场景设计 / 工作台', welcome:'sceneWelcome', inputLabel:'场景描述或修改要求',
    placeholder:'描述场景，或上传参考图直接生成（Ctrl+Enter 发送）',
    name:'场景短名，例如：山间候车室', empty:'请描述场景或上传参考图',
    example:'山间旧车站的候车室，墨绿色木长椅位于中央。西墙有三扇高拱窗，北端红砖墙上挂着一面白底圆钟。午后阳光从西窗洒在浅灰石砖上。'
  },
  free:{
    heading:'自由生图 / 工作台', welcome:'freeWelcome', inputLabel:'生图提示词',
    placeholder:'输入生图提示词，也可拖入或粘贴参考图（Ctrl+Enter 发送）',
    name:'作品短名，例如：雨夜唱片店', empty:'请先写下生图提示词',
    example:'雨夜街角的一家唱片店，落地窗透出暖黄灯光，玻璃上有雨滴。低机位拍摄，前景水洼倒映招牌，画面右侧留出街道的纵深。'
  }
};
function persist(c=current){
  ++changeNumber;
  if(!repository.db)return Promise.resolve();
  return repository.write(c).then(()=>chatUpdates?.postMessage({id:c.id})).catch(()=>{
    toast('聊天记录无法保存到浏览器，关闭页面前请保留需要的结果。');
  });
}
function makeChat(mode=current?.mode||'character'){
  return {mode,id:crypto.randomUUID(),created:Date.now(),title:'新聊天',draft:{},refs:[],messages:[],lastImage:null};
}
async function initializeChats(){
  repository=new ChatStore();
  let activeId;
  try{chats=await repository.open();activeId=sessionStorage.getItem('threeviews.active');}
  catch{repository.db=null;toast('浏览器存储不可用。本次聊天可继续使用，关闭页面前请保存结果。',6500);}
  current=chats.find(c=>c.id===activeId)||chats[0];
  if(!current){current=makeChat();chats.push(current);await persist(current);}
  for(const c of chats)if(!c.deleteRequested)for(const m of c.messages){
    if(m.pending && !m.jobId){
      m.pending=false;m.failed=true;
      m.text=m.request?.submissionId?'未收到任务编号，可重新确认提交。':'未收到任务编号，无法恢复进度。';
    }else if(m.pending){
      if(m.submitted&&!m.acknowledged)acknowledgeDraft(c,m);
      observe(c,m);
    }
  }
  selectChat(current);
  $('modeSel').disabled=false;
  resumeDeletes();
}
async function syncChats(){
  if(!current||!repository?.db)return;
  const before=changeNumber;
  try{
    const saved=await repository.list();
    if(before!==changeNumber){
      clearTimeout(syncTimer);syncTimer=setTimeout(syncChats,100);return;
    }
    const byId=new Map(saved.map(c=>[c.id,c]));
    const active=current, selected=active.id;
    let activeChanged=false;
    for(const c of chats){
      const row=byId.get(c.id);
      if(row?.deleteRequested&&!c.deleteRequested){c.deleteRequested=true;if(c===active)activeChanged=true;}
      // Keep live object references used by upload and progress handlers.
      if(!row||planning.has(c.id)||referenceUploads.has(c)||c.messages.some(m=>submitting.has(m)||observing.has(m)))continue;
      if(JSON.stringify(c)!==JSON.stringify(row)){
        Object.assign(c,row);
        if(c===active)activeChanged=true;
        repository.saved.set(c.id,structuredClone(row));
      }
      byId.delete(c.id);
    }
    chats=chats.filter(c=>saved.some(row=>row.id===c.id));
    for(const row of byId.values())if(!chats.some(c=>c.id===row.id)){
      chats.push(row);repository.saved.set(row.id,structuredClone(row));
    }
    chats.sort((a,b)=>b.created-a.created);
    current=chats.find(c=>c.id===selected)||chats[0];
    if(!current){current=makeChat(active.mode);chats.push(current);persist(current);}
    if(activeChanged||current!==active)selectChat(current);
    else navigation();
    resumeDeletes();
    for(const c of chats)if(!c.deleteRequested)for(const m of c.messages)if(m.pending&&m.jobId)observe(c,m);
  }catch{toast('无法同步其他窗口的聊天。');}
}
if(chatUpdates)chatUpdates.onmessage=syncChats;
document.addEventListener('visibilitychange',()=>{if(!document.hidden)syncChats();});
window.addEventListener('online',()=>{for(const c of chats)if(c.deleteRequested)deleteChat(c);});
function navigation(){
  const nav=$('chatList'), mobile=$('mobileChats');nav.replaceChildren();mobile.replaceChildren();
  for(const c of chats.filter(c=>(c.mode||'character')===(current.mode||'character'))){
    const label=c.title+(c.messages.some(m=>m.pending)?' · 进行中':'');
    const row=document.createElement('div');row.className='chat-row';
    const button=document.createElement('button');button.textContent=label;button.title=label;
    button.setAttribute('aria-current',String(c===current));button.onclick=()=>selectChat(c);
    const del=document.createElement('button');del.className='chat-delete';
    del.disabled=deletingChats.has(c.id);del.textContent=del.disabled?'删除中…':c.deleteRequested?'重试删除':'删除';
    del.setAttribute('aria-label','删除聊天：'+c.title);del.onclick=()=>deleteChat(c);
    row.append(button,del);nav.append(row);mobile.add(new Option(label,c.id));
  }
  mobile.value=current.id;$('chatTitle').textContent=current.title;
  $('deleteActiveChat').disabled=deletingChats.has(current.id);
  $('deleteActiveChat').textContent=current.deleteRequested?'重试删除':'删除聊天';
}
// Include both the database and live snapshots. A stale tab must still protect
// files referenced by a different tab's newer version of the same conversation.
function chatResourceManifest(records){
  const owners=new Map();
  for(const chat of records){
    if(!chat?.id)continue;
    if(!owners.has(chat.id))owners.set(chat.id,{uploads:new Set(),images:new Set(),jobs:new Set()});
    const {uploads,images,jobs}=owners.get(chat.id);
    function collectPath(value){
      if(typeof value!=='string'||!value)return;
      const path=value.replaceAll('\\','/');
      if(/^\/output\/imagegen\/.+\.png$/i.test(path)){images.add(path);return;}
      const image=path.match(/\/output\/imagegen\/(.+\.png)$/i);
      if(image){images.add('/output/imagegen/'+image[1].split('/').map(encodeURIComponent).join('/'));return;}
      const attachment=path.match(/(?:^|\/uploads\/)(ref_[a-z\d_]+\.[a-z\d]+)$/i);
      if(attachment)uploads.add(attachment[1]);
    }
    function collectRef(ref){
      if(typeof ref==='string'){collectPath(ref);return;}
      if(ref){collectPath(ref.id);collectPath(ref.url);collectPath(ref.path);}
    }
    function collectRequest(request){
      if(!request)return;
      for(const ref of request.references||[])collectRef(ref);
      collectPath(request.revisionImage);collectPath(request.revisionUrl);
      if(request.revisionOf)jobs.add(request.revisionOf);
      if(request.retryOf)jobs.add(request.retryOf);
      if(request.replayOf)jobs.add(request.replayOf);
      if(request.rerenderOf)jobs.add(request.rerenderOf);
    }
    function collectResult(result){
      if(!result)return;
      collectPath(result.imageUrl);collectPath(result.image_path);
      collectRequest(result.settings);
      for(const item of result.results||[])collectResult(item);
    }
    for(const ref of chat.refs||[])collectRef(ref);
    collectPath(chat.lastImage?.url);
    if(chat.lastImage?.id)jobs.add(chat.lastImage.id);
    collectPath(chat.draft?.revisionSelection?.url);
    if(chat.draft?.revisionSelection?.id)jobs.add(chat.draft.revisionSelection.id);
    collectRequest(chat.lastImage?.settings);collectRequest(chat.draft);
    for(const m of chat.messages||[]){
      if(m.jobId)jobs.add(m.jobId);
      for(const ref of m.refs||[])collectRef(ref);
      for(const ref of m.submitted?.refs||[])collectRef(ref);
      collectRequest(m.submitted?.settings);collectRequest(m.request);
      collectResult(m.result);
      for(const item of m.partialResults||[])collectResult(item);
    }
  }
  return [...owners].map(([chatId,r])=>({chatId,uploads:[...r.uploads],images:[...r.images],jobs:[...r.jobs]}));
}
async function deleteChat(c){
  if(!c||deletingChats.has(c.id))return;
  if(!c.deleteRequested&&!window.confirm('删除「'+c.title+'」？将停止此聊天的本地任务，并删除专属参考图、成品及任务文件。其他聊天共用的文件会保留。此操作无法撤销。'))return;
  attemptedDeletes.add(c.id);
  deletingChats.add(c.id);navigation();if(c===current)controls();
  try{
    if(!c.deleteRequested||(repository.db&&!repository.saved.get(c.id)?.deleteRequested)){
      c.deleteRequested=true;
      if(repository.db)await repository.write(c);
      chatUpdates?.postMessage({id:c.id});
    }
    // A queued window takes over automatically when the one polling closes.
    if(navigator.locks)await navigator.locks.request('threeviews.delete.'+c.id,()=>finishChatDeletion(c));
    else await finishChatDeletion(c);
  }catch(e){
    toast('删除失败：'+e.message+'。可在此聊天重试。',5000);
  }finally{
    deletingChats.delete(c.id);navigation();if(c===current)controls();
  }
}
async function finishChatDeletion(c){
  await Promise.allSettled([referenceUploads.get(c),acknowledgements.get(c.id)]);
  const saved=repository.db?await repository.list():[];
  if(repository.db&&!saved.some(row=>row.id===c.id)){await syncChats();return;}
  // Always rebuild the first request: a window can close after persisting the
  // intent but before the backend has received any legacy file associations.
  const manifest=chatResourceManifest([...saved,...chats,c]);
  let result=await post('/api/chat/delete',{chatId:c.id,chats:manifest});
  let progress;
  while(result.pending){
    if(result.progress&&result.progress!==progress){progress=result.progress;toast(progress);}
    await new Promise(resolve=>setTimeout(resolve,1000));
    result=await post('/api/chat/delete',{chatId:c.id});
  }
  if(result.ok!==true)throw new Error('服务未确认清理完成');
  const retained=result.removed?.retained||0;
  if(repository.db)await repository.remove(c.id);
  ++changeNumber;
  chats=chats.filter(chat=>chat!==c);
  if(c===current){
    let next=chats.find(chat=>(chat.mode||'character')===(c.mode||'character'));
    if(!next){next=makeChat(c.mode);chats.unshift(next);await persist(next);}
    selectChat(next);
  }else navigation();
  chatUpdates?.postMessage({id:c.id});
  $('chatList').querySelector('[aria-current=true]')?.focus();
  if(retained>0)toast('聊天已删除。因文件归属无法确认或内容已变更，已保留 '+retained+' 个文件。',6500);
}
function selectChat(c){
  current=c;
  const mode=c.mode||'character', scene=mode==='scene', free=mode==='free';
  const copy=modeCopy[mode];
  document.body.dataset.mode=mode;
  $('modeSel').value=mode;
  document.querySelector('.heading small').textContent=copy.heading;
  for(const id of ['layoutSel','backgroundSel']) $(id).closest('.field').hidden=mode!=='character';
  $('sceneViews').hidden=!scene;
  document.querySelector('label[for=sceneViews]').hidden=!scene;
  $('messageInput').placeholder=copy.placeholder;
  $('messageInput').ariaLabel=copy.inputLabel;
  $('outfitInput').hidden=free;
  $('outfitInput').placeholder=scene?'场景补充，例如地标位置、天气与光向':'服装补充描述（可留空）';
  $('nameInput').placeholder=copy.name;
  $('styleSel').replaceChildren(...stylesForMode(mode).map(s=>new Option(s.label,s.id)));
  const prefix=scene?'scene_':free?'free_':'';
  const defaultStyle=state.defaults[prefix+'style_preset']||(free?'none':'realistic');
  for(const id of draftFields){
    const el=$(id);
    if(el.type==='checkbox')el.checked=!!c.draft[id];
    else if(id==='styleSel')el.value=c.draft[id]||defaultStyle;
    else if(id==='customStyleInput')el.value=c.draft[id]??state.defaults[prefix+'style']??'';
    else if(id==='sceneViews')el.value=c.draft[id]||state.defaults.scene_views||4;
    else el.value=c.draft[id]||'';
  }
  const d=state.defaults;
  $('providerSel').value=c.draft.providerSel||d.provider||state.providers[0].id;
  if(!$('providerSel').value)$('providerSel').selectedIndex=0;
  localModels[mode]=c.draft.localModelSel||d[mode+'_local_model']||state.minimaxH3.defaultModel;
  if(free){
    for(const [id,option] of Object.entries(h3Fields)){
      const value=c.draft[id]??d.minimax_h3[option];
      if($(id).type==='checkbox')$(id).checked=value;
      else $(id).value=value;
    }
    updateH3Size();
  }
  $('stepsInput').value=c.draft.stepsInput??d.steps??25;
  $('cfgInput').value=c.draft.cfgInput??d.cfg??1;
  $('layoutSel').value=c.draft.layoutSel||d.layout||'default';
  $('backgroundSel').value=c.draft.backgroundSel||d.background||'white';
  const size=c.draft.sizeSel||`${d.width||1672}x${d.height||941}`;
  if(![...$('sizeSel').options].some(option=>option.value===size))$('sizeSel').add(new Option(size.replace('x','×'),size));
  $('sizeSel').value=size;
  if(!$('sizeSel').value)$('sizeSel').value='1672x941';
  if(!$('styleSel').value)$('styleSel').selectedIndex=0;
  const target=revisionTarget(c);
  if(c.draft.reviseCheck&&target?.settings&&c.draft.revisionUrl!==target.url)
    restoreRevisionSettings(target);
  updateStylePicker();
  updateStatus();
  $('reviseCheck').disabled=!target;
  renderRefs();renderConversation();navigation();
  if(repository.db)try{sessionStorage.setItem('threeviews.active',c.id);}catch{}
}
function updateSceneSample(){
  const img=$('chat').querySelector('.specimen img');
  if(current?.mode!=='scene'||!img)return;
  const nine=$('sceneViews').value==='9';
  img.src=nine?'./web/scene-nine.webp':'./web/scene-sample.webp';
  img.alt=nine?'山间候车室的主图与九个机位':'山间候车室的主图与四个机位';
  $('chat').querySelector('.sheet-caption span').textContent=nine?'主图 + 九宫格':'主图 + 四宫格';
}
$('sceneViews').addEventListener('change',updateSceneSample);
function renderConversation(){
  $('chat').replaceChildren();
  if(!current.messages.length){
    const copy=modeCopy[current.mode||'character'];
    $('chat').append($(copy.welcome).content.cloneNode(true));
    updateSceneSample();
    $('samplePrompt').onclick=()=>{
      $('messageInput').value=copy.example;
      $('messageInput').dispatchEvent(new Event('input'));$('messageInput').focus();
    };
  }
  for(const m of current.messages){
    const node=addMessage(m.role,m.text||'',m.refs);
    if(m.result||m.partialResults?.length){
      const images=m.result?(m.result.results?.length?m.result.results:[m.result]):m.partialResults;
      if(m.result&&!m.failed&&!m.pending)node.bubble.textContent='';
      images.forEach((item,i)=>{
        renderDone(node,item,images.length>1?`第 ${i+1} 张 · ${item.name||'角色设定'}`:'',{chat:current,message:m});
      });
    }
    if((m.failed||m.retryable)&&m.request&&!current.messages.some(item=>item.pending)&&!m.replaced){
      const retry=document.createElement('button');retry.className='btn btn-sm';
      if(!m.jobId&&m.request.submissionId)retry.textContent='重新确认提交';
      else if(m.retryable)retry.textContent=m.retryMode==='character'?'从未完成人物继续':'从已完成机位继续';
      else retry.textContent=m.result?.results?.length?'按原设置重新生成整批':'按原设置重新生成';
      retry.disabled=deletionPending(current);
      retry.onclick=()=>retryRequest(current,m);
      node.div.append(retry);
    }
    if(m.result?.replayFingerprint&&m.request&&!current.messages.some(item=>item.pending)&&!deletionPending(current)){
      const actions=document.createElement('div');
      actions.className='actions';
      if(m.result.replaySupported&&m.result.replaySeed!=null)actions.append(studioButton('使用原种子复现',()=>retryRequest(current,m,'exact')));
      actions.append(studioButton('生成随机变体',()=>retryRequest(current,m,'variant')));
      node.div.append(actions);
    }
    if(m.pending){const spin=document.createElement('span');spin.className='spin';node.bubble.prepend(spin);}
  }
  controls();
}
function controls(){
  const m=current.messages.find(m=>m.pending);
  const uploading=referenceUploads.has(current);
  const deleting=deletionPending(current);
  const previewing=planning.has(current.id);
  $('fileInput').disabled=deleting;
  $('referenceControl').disabled=deleting;
  $('sendBtn').disabled=!!m||uploading||deleting||previewing;$('sendBtn').hidden=!!m;
  $('sendBtn').textContent=uploading?'正在添加图片…':previewing?'正在准备预览…':'生成 ↑';
  $('stopBtn').hidden=!m;$('stopBtn').disabled=!m?.jobId||m.stopping||m.saving||deleting;
  $('stopBtn').textContent=m?.saving?'正在保存…':m?.stopping?'正在停止…':'■ 停止生成';
  const target=revisionTarget(current);
  $('reviseCheck').disabled=!target;
  $('revisionLabel').textContent=$('reviseCheck').checked&&target?.name?'修改：'+target.name:'基于上张修改';
}
function changed(c){
  if(!chats.includes(c))return;
  persist(c);navigation();
  if(c===current)renderConversation();
}
function renderRefs(){
  updateModelControls();
  const box=$('refChips');box.replaceChildren();
  box.hidden=!current.refs.length;
  current.refs.forEach((r,i)=>{
    const chip=document.createElement('div');chip.className='chip';
    const img=document.createElement('img');img.src=r.url;img.alt='';
    let usage='参考';
    if(current.mode==='scene')usage=i===0?'场景':'补充';
    else if(current.mode==='free')usage='图 '+(i+1+Number($('reviseCheck').checked&&!!revisionTarget(current)));
    else if((current.mode||'character')==='character')usage=$('reviseCheck').checked?'修改参考':i===0?'身份':'画风 / 版式';
    const label=document.createElement('span');label.textContent=usage+' · '+r.name.slice(0,14);
    const del=document.createElement('button');del.textContent='×';del.ariaLabel='移除 '+r.name;
    del.onclick=()=>{current.refs.splice(i,1);renderRefs();persist();};
    chip.append(img,label,del);box.append(chip);
  });
}
async function upload(c,files){
  if(c.refs.length+files.length+Number(!!(c.draft.reviseCheck&&revisionTarget(c)))>state.maxReferences){
    toast('输入图最多 '+state.maxReferences+' 张（含用于修改的上张图）');return;
  }
  for(const file of files){
    if(!chats.includes(c)||deletionPending(c))return;
    try{
      const fd=new FormData();fd.append('files',file,file.name);
      const result=await api('/api/upload?chatId='+encodeURIComponent(c.id),{method:'POST',body:fd});
      if(!chats.includes(c))return;
      c.refs.push(...result.files);persist(c);if(current===c)renderRefs();
    }catch(e){
      if(!chats.includes(c))return;
      toast('上传失败：'+file.name+'。'+e.message);
      return;
    }
  }
}
function isReferenceImage(file){
  if(/^image\/(avif|bmp|x-(?:ms-)?bmp|gif|vnd\.microsoft\.icon|x-icon|jpeg|pjpeg|png|x-png|tiff|webp)$/i.test(file.type))return true;
  const unknownType=!file.type||file.type==='application/octet-stream';
  return unknownType&&/\.(avif|bmp|gif|ico|jfif|jpe?g|png|tiff?|webp)$/i.test(file.name);
}
function addReferenceFiles(files){
  const c=current;
  if(!c||!files.length||deletionPending(c))return;
  const images=files.filter(isReferenceImage);
  if(images.length!==files.length){
    toast(images.length?'已跳过不支持的文件':'请选择 PNG、JPEG、WebP 等位图作为参考图');
  }
  if(!images.length)return;

  const pending=(referenceUploads.get(c)||Promise.resolve()).then(()=>upload(c,images));
  referenceUploads.set(c,pending);
  controls();
  pending.finally(()=>{
    if(referenceUploads.get(c)!==pending)return;
    referenceUploads.delete(c);
    if(current===c)controls();
  });
}
function post(path,body){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});}
function revisionSource(m,item){
  const settings={...m.request,...item.settings};
  if(!settings.character&&settings.mode==='character')settings.character=settings.revisionCharacter||settings.message;
  // Legacy results may predate stored settings. Their pixel size remains usable.
  settings.width=item.width||settings.width;
  settings.height=item.height||settings.height;
  delete settings.references;
  return {id:m.jobId,url:item.imageUrl,name:item.name||settings.name||'',settings};
}
function restoreRevisionSettings(source,draftAtSend){
  const s=source?.settings;if(!s)return;
  current.draft.revisionUrl=source.url;
  const values={layoutSel:s.layout,backgroundSel:s.background,styleSel:s.style_preset,
    customStyleInput:s.style,outfitInput:s.outfit,sceneViews:s.scene_views,nameInput:source.name,
    stepsInput:s.steps,cfgInput:s.cfg};
  const sourceProvider=state.providers.find(p=>p.id===s.provider);
  if(sourceProvider){
    const keepLocalModel=current.mode!=='free'&&sourceProvider.kind==='comfyui'&&
      $('providerSel').value===sourceProvider.id;
    values.providerSel=s.provider;
    // Free image edits choose their local workflow from the references at submission.
    if(s.mode!=='free'&&!keepLocalModel)values.localModelSel=s.local_model;
  }
  if(s.mode==='free'&&s.minimax_h3){
    for(const [id,option] of Object.entries(h3Fields))values[id]=s.minimax_h3[option];
  }
  if(s.width&&s.height&&!(s.mode==='free'&&s.local_model===state.minimaxH3.id))values.sizeSel=`${s.width}x${s.height}`;
  for(const [id,value] of Object.entries(values))if(value!=null){
    if(draftAtSend&&current.draft[id]!==draftAtSend[id])continue;
    const el=$(id);
    if(id==='sizeSel'&&![...el.options].some(option=>option.value===value))el.add(new Option(value.replace('x','×'),value));
    if(el.type==='checkbox'){el.checked=value;current.draft[id]=el.checked;}
    else{el.value=value;current.draft[id]=el.value;}
    if(id==='localModelSel')localModels[current.mode||'character']=el.value;
  }
  updateH3Size();updateStatus();updateStylePicker();updateSceneSample();renderRefs();
}
function chooseRevision(c,m,item){
  c.draft.revisionSelection=revisionSource(m,item);
  c.draft.reviseCheck=true;$('reviseCheck').checked=true;
  restoreRevisionSettings(c.draft.revisionSelection);controls();persist(c);$('messageInput').focus();
  toast('已选作修改参考'+(c.draft.revisionSelection.name?' · '+c.draft.revisionSelection.name:''));
}
function acknowledgeDraft(c,m){
  if(!m.submitted||m.acknowledged)return;
  m.acknowledged=true;
  if((c.draft.messageInput||'')===m.submitted.input&&c.draft.messageEdit===m.submitted.settings?.messageEdit)
    c.draft.messageInput='';
  const used=new Set(m.submitted.refs);
  c.refs=c.refs.filter(ref=>!used.has(ref.id||ref.path));
  if(c===current){$('messageInput').value=c.draft.messageInput||'';renderRefs();}
}
async function observe(c,m){
  if(observing.has(m))return;
  observing.add(m);
  try{
    await pollJob(c,m);
  }finally{observing.delete(m);}
}
async function pollJob(c,m){
  while(m.pending&&chats.includes(c)){
    try{
      const job=await api('/api/job?id='+encodeURIComponent(m.jobId)+'&chatId='+encodeURIComponent(c.id));
      const before=m.text;
      const hasNewImages=job.results?.length>(m.partialResults?.length||0);
      if(hasNewImages)m.partialResults=job.results;
      if(job.replayFingerprint)m.replayFingerprint=job.replayFingerprint;
      m.text=job.progress||'排队中…';m.stopping=job.status==='cancelling';m.saving=job.status==='saving';
      if(job.status==='done'){
        m.pending=false;m.result=job;
        const image=job.results?.find(item=>item.imageUrl)||job;
        if(image.imageUrl){
          c.lastImage=revisionSource(m,image);
          if(c===current&&c.draft.reviseCheck&&!c.draft.revisionSelection)restoreRevisionSettings(c.lastImage,m.submitted?.settings);
        }
        let parentId=m.retriedJob||m.request?.retryOf;
        while(parentId){
          const parent=c.messages.find(item=>item.jobId===parentId);
          if(!parent||parent.replaced)break;
          parent.replaced=true;parent.retryable=false;parentId=parent.retriedJob||parent.request?.retryOf;
        }
      }else if(job.status==='error'||job.status==='cancelled'){
        m.pending=false;
        m.failed=true;m.retryable=!!job.retryable;m.retryMode=job.retryMode;
        if(job.results?.length)m.result=job;
        else if(m.partialResults?.length)m.result={results:m.partialResults};
        if(job.error)m.text+='：'+job.error;
        else if(m.cloud)m.text='本机已停止请求；云端已接收的任务可能仍会执行并计费。';
      }
      if(!m.pending)delete m.partialResults;
      if(!m.pending||m.text!==before||hasNewImages)changed(c);
    }catch(e){
      if(e.status===404){
        m.pending=false;m.failed=true;m.text='服务已重启，无法恢复进度。';m.retryable=m.request?.mode==='scene'&&!m.request?.promptOnly;
        if(m.partialResults?.length)m.result={results:m.partialResults};
      }
      else m.text='连接中断，正在重试…';
      changed(c);
    }
    if(m.pending)await new Promise(resolve=>setTimeout(resolve,950));
  }
}
async function submitJob(c,m,body){
  if(deletionPending(c)||submitting.has(m))return;
  body.chatId=c.id;body.submissionId=m.messageId;
  m.request=body;m.failed=false;m.pending=true;
  submitting.add(m);
  let accepted;
  try{
    accepted=post('/api/generate',body);acknowledgements.set(c.id,accepted);
    const r=await accepted;
    if(!r.jobId)throw new Error('未收到任务编号');
    m.jobId=r.jobId;acknowledgeDraft(c,m);changed(c);await observe(c,m);
  }catch(e){m.pending=false;m.failed=true;m.text='提交失败：'+e.message;changed(c);}
  finally{
    submitting.delete(m);
    if(acknowledgements.get(c.id)===accepted)acknowledgements.delete(c.id);
  }
}
async function retryRequest(c,previous,replay){
  if(c.messages.some(m=>m.pending)||deletionPending(c)||previous.replaced)return;
  if(!previous.jobId&&previous.request.submissionId){
    previous.pending=true;previous.text='正在确认提交…';changed(c);
    await submitJob(c,previous,previous.request);return;
  }
  const messageId=crypto.randomUUID();
  const {draftId,replayOf,replayExact,retryOf,...request}=previous.request;
  const body={...request,chatId:c.id,submissionId:messageId};
  if(previous.retryable&&!replay)body.retryOf=previous.jobId;
  else if(previous.jobId&&(replay||previous.replayFingerprint||previous.result?.replayFingerprint)){
    body.replayOf=previous.jobId;
    if(replay==='exact')body.replayExact=true;
  }
  const m={messageId,role:'assistant',text:previous.retryable?'正在恢复生成进度…':'正在重新提交…',pending:true,
    request:body,acknowledged:true,retriedJob:replay?null:previous.jobId,submitted:previous.submitted,cloud:previous.cloud};
  c.messages.push(m);changed(c);await submitJob(c,m,body);
}
async function send(){
  const c=current;if(!c||planning.has(c.id)||deletionPending(c)||c.messages.some(m=>m.pending))return;
  if(referenceUploads.has(c)){toast('参考图正在上传，请稍候再发送');return;}
  const mode=c.mode||'character';
  const input=$('messageInput').value;
  const promptOnly=$('promptOnly').checked;
  const imageOnly=usesFreeH3Edit()&&!promptOnly&&!input.trim();
  const refDescription=mode==='scene'?'依照上传的场景参考图生成多机位设定':'依照上传的身份参考图生成人物三视图';
  const message=mode==='free'?input:input.trim()||(c.refs.length?refDescription:'');
  if(!message.trim()&&!imageOnly){toast(modeCopy[mode].empty);return;}
  if($('styleSel').value==='custom'&&!$('customStyleInput').value.trim()){toast('请填写自定义画风描述');$('customStyleInput').focus();return;}
  const [width,height]=$('sizeSel').value.split('x').map(Number);
  const h3Free=usesMinimaxH3Free();
  if(mode==='character'&&!promptOnly&&$('backgroundSel').value==='transparent'&&$('backgroundSel').selectedOptions[0]?.disabled){
    document.querySelector('.parameters').open=true;$('backgroundSel').focus();
    toast('已选择透明背景，请切换支持透明输出的接口，或手动选择纯白背景。');return;
  }
  if(!validSampling())return;
  const previous=$('reviseCheck').checked?revisionTarget(c):null;
  const refs=c.refs;
  if(refs.length+Number(!!previous)>state.maxReferences){
    toast('输入图最多 '+state.maxReferences+' 张（含用于修改的上张图）');return;
  }
  if(h3Free){
    if(!$('h3Megapixels').validity.valid){
      document.querySelector('.parameters').open=true;
      $('h3Megapixels').reportValidity();return;
    }
  }
  const body={mode,message,width,height,style_preset:$('styleSel').value,style:$('styleSel').value==='custom'?$('customStyleInput').value.trim():'',provider:$('providerSel').value,
    name:$('nameInput').value.trim(),
    steps:Number($('stepsInput').value),cfg:Number($('cfgInput').value),references:refs.map(r=>r.id||r.path),
    promptOnly,revisionOf:previous?.id,revisionImage:previous?.url,revisionCharacter:previous?.settings?.character};
  if(!$('localModelField').hidden)body.local_model=$('localModelSel').value;
  if(h3Free)body.minimax_h3=h3Options();
  if(mode!=='free')body.outfit=$('outfitInput').value.trim();
  if(mode==='scene')body.scene_views=Number($('sceneViews').value);
  if(mode==='character')Object.assign(body,{layout:$('layoutSel').value,background:$('backgroundSel').value});
  const visibleMessage=imageOnly?'使用参考图生成':message;
  // Clicking Generate after a lost response should confirm the original operation.
  const unconfirmed=c.messages.findLast(m=>{
    if(m.jobId||!m.failed||!m.request?.submissionId)return false;
    const {chatId,submissionId,draftId,characterPlan,...original}=m.request;
    return JSON.stringify(original)===JSON.stringify(body);
  });
  if(unconfirmed){await retryRequest(c,unconfirmed);return;}
  const submitted={input,refs:body.references,settings:{...c.draft}};
  let messageId;
  planning.add(c.id);controls();
  try{
    if(!promptOnly){
      const plan=await showGenerationPlan(c,body);
      if(!plan)return;
      if(plan.characterPlan)body.characterPlan=plan.characterPlan;
    }
    const draftKey=JSON.stringify([submitted.settings.messageEdit,body]);
    const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(draftKey));
    const identity=Array.from(new Uint8Array(digest),byte=>byte.toString(16).padStart(2,'0')).join('');
    messageId='generation_'+identity;
    body.draftId=identity;
  }catch(e){toast(e.message);return;}
  finally{planning.delete(c.id);if(current===c)controls();}
  if(!chats.includes(c)||deletionPending(c)||c.messages.some(m=>m.pending))return;
  if(!c.messages.length)c.title=(body.name||visibleMessage.trim()).slice(0,24);
  if(c.messages.some(m=>m.messageId===messageId))messageId=crypto.randomUUID();
  if(c.messages.some(m=>m.request?.draftId===body.draftId))delete body.draftId;
  body.chatId=c.id;body.submissionId=messageId;
  const m={messageId,role:'assistant',text:'正在提交…',pending:true,request:body,
    submitted,cloud:body.provider!=='comfyui'&&!body.promptOnly};
  if(c.draft.messageEdit===submitted.settings.messageEdit)c.draft.messageInput=input;
  c.messages.push({messageId:'user_'+messageId,role:'user',text:visibleMessage,refs:[...refs]},m);
  changed(c);await submitJob(c,m,body);
}
$('stopBtn').onclick=async()=>{
  const c=current,m=c.messages.find(m=>m.pending);if(!m?.jobId)return;
  m.stopping=true;controls();
  try{await post('/api/cancel',{jobId:m.jobId});}
  catch(e){m.stopping=false;if(c===current)controls();toast('停止失败：'+e.message);}
};
$('sendBtn').onclick=send;
$('deleteActiveChat').onclick=()=>deleteChat(current);
$('messageInput').onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();send();}};
const lastModeChat={};
$('modeSel').onchange=e=>{
  const mode=e.target.value;
  lastModeChat[current.mode||'character']=current.id;
  let next=chats.find(c=>c.id===lastModeChat[mode])||chats.find(c=>(c.mode||'character')===mode);
  if(!next){next=makeChat(mode);chats.unshift(next);persist(next);}
  selectChat(next);
};
$('newChat').onclick=()=>{if(!current)return;const c=makeChat();chats.unshift(c);selectChat(c);persist(c);$('messageInput').focus();};
$('mobileChats').onchange=e=>selectChat(chats.find(c=>c.id===e.target.value));
$('fileInput').onchange=e=>{addReferenceFiles([...e.target.files]);e.target.value='';};
$('referenceControl').onclick=()=>$('fileInput').click();
$('messageInput').addEventListener('paste',e=>{
  if(!current||!e.clipboardData)return;
  const {files,items}=e.clipboardData;
  const pastedFiles=files.length?[...files]:[...items]
    .filter(item=>item.kind==='file')
    .map(item=>item.getAsFile())
    .filter(Boolean);
  if(!pastedFiles.some(isReferenceImage))return;
  e.preventDefault();
  addReferenceFiles(pastedFiles);
});
const messageArea=$('messageArea');
messageArea.addEventListener('dragover',e=>{
  if(!current||!e.dataTransfer?.types.includes('Files'))return;
  e.preventDefault();
  e.dataTransfer.dropEffect='copy';
  messageArea.classList.add('dragging');
});
messageArea.addEventListener('dragleave',e=>{
  if(!messageArea.contains(e.relatedTarget))messageArea.classList.remove('dragging');
});
messageArea.addEventListener('drop',e=>{
  messageArea.classList.remove('dragging');
  if(!current||!e.dataTransfer?.types.includes('Files'))return;
  e.preventDefault();
  addReferenceFiles([...e.dataTransfer.files]);
  $('messageInput').focus();
});
for(const id of [...draftFields,...canvasFields,...Object.keys(h3Fields)])$(id).addEventListener('input',()=>{
  if(!current)return;const el=$(id);current.draft[id]=el.type==='checkbox'?el.checked:el.value;
  if(id==='messageInput')current.draft.messageEdit=crypto.randomUUID();
  if(id==='reviseCheck'){
    if(el.checked)restoreRevisionSettings(revisionTarget(current));
    else if(current.draft.revisionSelection)current.draft.revisionSelection=null;
    renderRefs();controls();
  }
  persist(current);
});
