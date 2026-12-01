const dialog = $('settingsDialog');
const drafts = new Map();
let editing = null, saving = false, listRequest = 0;
let probeController = null;

function clearConnectionResult(){
  probeController?.abort();
  probeController=null;
  $('connectionResult').textContent='';
  $('testConnection').disabled=false;
  $('testConnection').textContent='测试连接';
}

async function testConnection(){
  clearConnectionResult();
  const controller=new AbortController();
  probeController=controller;
  const result=$('connectionResult'), button=$('testConnection');
  button.disabled=true;
  button.textContent='正在测试…';
  const body=editing.kind==='comfyui'?{provider:editing.id}:fields();
  try{
    const reply=await postProfile('/api/provider-test',body,controller.signal);
    if(controller.signal.aborted)return;
    if(!reply.message)throw new Error('服务未返回检测结果，请刷新页面后重试。');
    result.dataset.status=reply.status;
    result.textContent=reply.message;
  }catch(err){
    if(controller.signal.aborted)return;
    result.dataset.status='error';
    result.textContent=err.message==='Failed to fetch'?'无法连接本地 Agent，请确认服务仍在运行。':err.message;
  }finally{
    if(probeController===controller){
      probeController=null;
      button.disabled=false;
      button.textContent='测试连接';
    }
  }
}
$('testConnection').onclick=testConnection;

function note(text='', error=false){
  $('profileMessage').textContent=text;
  $('profileMessage').classList.toggle('error',error);
}
function postProfile(path, body, signal){
  return api(path,{method:'POST',signal,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
}
function draftOf(p){
  if(!drafts.has(p.id)) drafts.set(p.id,{
    choice:p.model, manual:p.model, url:p.baseUrl,
    key:'', original:'', loaded:false, touched:false, clear:false, remote:[]
  });
  return drafts.get(p.id);
}
function dirty(p){
  const d=drafts.get(p.id);
  return p.kind!=='comfyui' && d && ((d.choice||d.manual)!==p.model ||
    d.url!==p.baseUrl || d.key!==d.original || d.clear);
}
function renderNav(){
  const list=$('providerList'), mobile=$('mobileProvider');
  list.replaceChildren(); mobile.replaceChildren();
  for(const p of state.providers){
    const name=p.kind==='comfyui'?'本地 ComfyUI':p.label;
    const label=name+(dirty(p)?' *':'');
    const button=document.createElement('button');
    button.type='button'; button.className='nav-item'; button.textContent=label;
    button.classList.toggle('configured',p.keySet||p.kind==='comfyui'&&state.comfyui?.running);
    button.setAttribute('aria-current',String(editing===p));
    button.title=name+' · '+(p.kind==='comfyui'?'本地工作流':p.keySet?'Key 已配置':'未配置 Key');
    button.onclick=()=>{selectProfile(p.id);list.querySelector('[aria-current=true]').focus();};
    list.append(button); mobile.add(new Option(label,p.id));
  }
  mobile.value=editing.id;
}
function renderModels(){
  const p=editing, d=draftOf(p), select=$('modelChoice');
  select.replaceChildren();
  const group=(label,ids)=>{
    if(!ids.length)return;
    const g=document.createElement('optgroup');g.label=label;
    for(const id of ids) g.append(new Option(id,id));
    select.append(g);
  };
  group('接口返回',d.remote);
  group('预设模型',p.models.filter(id=>!d.remote.includes(id)));
  if(p.model && !p.models.includes(p.model) && !d.remote.includes(p.model))group('已保存',[p.model]);
  if(d.choice && ![...select.options].some(o=>o.value===d.choice)) group('当前选择',[d.choice]);
  select.add(new Option('手动输入…',''));
  select.value=d.choice;
  $('manualModel').hidden=!!d.choice;
  $('manualModel').value=d.manual;
}
function updateLocalStatus(){
  const running=state.comfyui?.running;
  $('localStatus').textContent=running==null?'正在检测…':running?'在线':'未启动，生成时自动启动';
}
let keyRequest=0;
function maskKey(){
  ++keyRequest;
  $('profileKey').type='password';
  $('revealKey').textContent='显示 Key';
  $('revealKey').setAttribute('aria-pressed','false');
}
$('revealKey').onclick=async()=>{
  const p=editing,d=draftOf(p),input=$('profileKey'),button=$('revealKey');
  if(button.getAttribute('aria-pressed')==='true'){maskKey();return;}
  const request=++keyRequest;
  button.textContent='隐藏 Key';button.setAttribute('aria-pressed','true');
  try{
    if(p.keySet&&!d.touched&&!d.loaded&&!d.clear){
      const reply=await postProfile('/api/provider-key',{provider:p.id});
      if(request!==keyRequest||editing!==p||drafts.get(p.id)!==d)return;
      d.original=reply.key;d.loaded=true;
      if(!d.touched)d.key=d.original;
    }
    input.value=d.clear?'':d.key;input.type='text';
  }catch(e){
    if(request!==keyRequest)return;
    maskKey();note('读取 Key 失败：'+e.message,true);
  }
};
function selectProfile(id){
  if(saving)return;
  clearConnectionResult();
  maskKey();
  editing=state.providers.find(p=>p.id===id);
  const p=editing, local=p.kind==='comfyui', d=draftOf(p);
  ++listRequest;
  renderNav(); note();
  $('profileKind').textContent=local?'本地工作流':'云端接口';
  $('profileTitle').textContent=local?'ComfyUI':p.label;
  $('cloudFields').hidden=local; $('localFields').hidden=!local;
  $('saveProfile').textContent=local?'使用本地接口':'保存并使用';
  $('saveNote').textContent=local?'无需 API Key':'保存到本机，供下一次生成使用';
  if(local){
    $('localModelChoice').value=localModels[document.body.dataset.mode||'character'];
    updateLocalModel();
    updateLocalStatus(); $('profileKey').value='';
  }else{
    $('keyStatus').textContent=p.keySet?'已配置':'未配置';
    $('keyStatus').classList.toggle('configured',p.keySet);
    $('profileKey').placeholder=p.keySet?'留空保留现有 Key':'输入此厂商的 API Key';
    $('clearGroup').hidden=!p.keySet; $('clearKey').checked=d.clear;
    $('profileKey').value=d.clear?'':d.key;$('profileKey').disabled=d.clear;
    $('revealKey').disabled=d.clear;
    $('urlGroup').hidden=!p.editUrl; $('profileUrl').value=d.url;
    $('modelLabel').textContent=p.id==='azure_openai'?'部署名称':'生图模型';
    $('modelHint').textContent=p.id==='azure_openai'?'使用 Azure 资源中创建的部署名称。':
      p.id==='custom_openai'?'选择网关支持的图像模型，或手动输入模型 ID。':
      '预设模型的使用权限以厂商账号为准。';
    $('listModels').hidden=!p.canList; $('listModels').disabled=false;
    $('listModels').textContent='获取模型列表'; renderModels();
  }
}
function updateLocalModel(){
  const h3=$('localModelChoice').value===state.minimaxH3.id;
  $('localModel').textContent=h3?state.minimaxH3.models.UNet:editing.model;
}
$('localModelChoice').addEventListener('change',updateLocalModel);
function openProfiles(){
  if(!state.providers.length){toast('接口信息尚未加载，请稍后再试');return;}
  drafts.clear(); selectProfile($('providerSel').value);
  dialog.showModal();
  if(matchMedia('(max-width:660px)').matches) $('mobileProvider').focus();
  else document.querySelector('.nav-item[aria-current=true]').focus();
}
function closeProfiles(){
  if(saving)return;
  if(state.providers.some(dirty) && !window.confirm('放弃未保存的接口修改？'))return;
  dialog.close();
}
dialog.addEventListener('cancel',e=>{e.preventDefault();closeProfiles();});
dialog.addEventListener('close',()=>{
  clearConnectionResult();
  maskKey();
  ++listRequest; drafts.clear(); editing=null; $('profileKey').value='';
  $('settingsBtn').focus();
});
$('closeSettings').onclick=closeProfiles;
$('mobileProvider').onchange=e=>selectProfile(e.target.value);
function capture(e){
  if(!editing || editing.kind==='comfyui') return;
  clearConnectionResult();
  const d=draftOf(editing), control=e.target;
  if(control===$('clearKey')){
    maskKey();$('revealKey').disabled=control.checked;
    $('profileKey').disabled=control.checked;
    $('profileKey').value=control.checked?'':d.key;
  }
  if(control===$('profileKey')){d.key=control.value;d.touched=true;} d.url=$('profileUrl').value;
  d.clear=$('clearKey').checked; d.choice=$('modelChoice').value; d.manual=$('manualModel').value;
  if([$('profileKey'),$('profileUrl'),$('clearKey')].includes(control)){
    ++listRequest; $('listModels').disabled=false; $('listModels').textContent='获取模型列表';
    if(d.remote.length){ d.remote=[]; renderModels(); }
  }
  if(control===$('modelChoice')){
    $('manualModel').hidden=!!d.choice;
    if(!d.choice) $('manualModel').focus();
  }
  renderNav(); note();
}
$('profileForm').addEventListener('input',capture);
function fields(){
  const d=draftOf(editing);
  const body={provider:editing.id,model:(d.choice||d.manual).trim(),apiKey:d.clear||!d.touched?'':d.key.trim(),clearKey:d.clear};
  if(editing.editUrl) body.baseUrl=d.url.trim();
  return body;
}
$('listModels').onclick=async()=>{
  const request=++listRequest, d=draftOf(editing);
  const b=$('listModels'); b.disabled=true; b.textContent='正在获取…'; note();
  try{
    const result=await postProfile('/api/provider-models',fields());
    if(request!==listRequest)return;
    d.remote=result.models; renderModels();
    note(d.remote.length?'已获取 '+d.remote.length+' 个模型，请从列表选择。':'未找到可用的图像模型，可以继续使用预设或手动输入。');
  }catch(e){if(request===listRequest)note(e.message,true);}
  finally{if(request===listRequest){b.disabled=false;b.textContent='获取模型列表';}}
};
$('profileForm').onsubmit=async e=>{
  e.preventDefault(); if(saving)return;
  clearConnectionResult();
  const p=editing, local=p.kind==='comfyui', body=local?null:fields();
  if(!local && !body.model){note('请选择模型或输入模型 ID',true);$('manualModel').focus();return;}
  ++listRequest; saving=true; $('profileForm').inert=true; $('saveProfile').textContent='正在保存…';
  try{
    if(!local){
      const result=await postProfile('/api/provider',body);
      state.providers[state.providers.indexOf(p)]=result.provider;
    }else{
      selectLocalModel($('localModelChoice').value);
    }
    drafts.delete(p.id); renderProviders(p.id);
    if(current){
      current.draft.providerSel=p.id;
      if(local)current.draft.localModelSel=localModels[current.mode||'character'];
      persist(current);
    }
    saving=false; selectProfile(p.id);
    toast(local?'已切换到本地 ComfyUI':'已保存：'+p.label+' · '+body.model);
    if(!state.providers.some(dirty))dialog.close();
    else note('当前接口已保存，其他带 * 的接口仍有未保存修改。');
  }catch(err){ note(err.message,true); $('saveProfile').textContent='保存并使用'; }
  finally{saving=false; $('profileForm').inert=false; $('listModels').disabled=false; $('listModels').textContent='获取模型列表';}
};
