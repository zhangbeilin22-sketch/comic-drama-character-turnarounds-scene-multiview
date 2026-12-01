function studioButton(label, action){
  const button=document.createElement('button');
  button.className='btn btn-sm';button.type='button';button.textContent=label;
  button.onclick=action;
  return button;
}

function studioField(label, control){
  const wrapper=document.createElement('label');
  const title=document.createElement('span');
  title.textContent=label;
  wrapper.append(title,control);
  return wrapper;
}

function renderPlanReferences(fields,c,body){
  const heading=document.createElement('strong');
  heading.textContent='参考图用途';
  fields.append(heading);
  const list=document.createElement('ul');
  if(body.revisionOf){
    const item=document.createElement('li');
    const previous=revisionTarget(c);
    item.textContent='上一版成品'+(previous?.name?' · '+previous.name:'')+'（修改底图）';
    list.append(item);
  }
  body.references.forEach((value,index)=>{
    const item=document.createElement('li');
    const name=c.refs.find(ref=>(ref.id||ref.path)===value)?.name||('参考图 '+(index+1));
    let usage;
    if(body.mode==='scene')usage=index===0&&!body.revisionOf?'场景参考':'结构补充';
    else if(body.mode==='free'){
      const number=index+(body.revisionOf?2:1);
      usage='图 '+number+(body.minimax_h3&&number===1?' · 编辑底图':' · 参考图');
    }else usage=body.revisionOf?'修改参考':index===0?'身份参考':'画风 / 版式参考';
    item.textContent=name+'（'+usage+'）';
    list.append(item);
  });
  if(!list.childElementCount){
    const item=document.createElement('li');item.textContent='未选参考图';list.append(item);
  }
  fields.append(list);
}

function showGenerationPlan(c, body){
  const dialog=$('planDialog'), fields=$('planFields'), summary=$('planSummary'), confirm=$('confirmPlan');
  const controller=new AbortController();
  fields.replaceChildren();summary.textContent='正在整理生成计划…';confirm.disabled=true;
  dialog.showModal();
  return new Promise(resolve=>{
    let answer=null;
    dialog.onclose=()=>{
      controller.abort();
      $('planForm').onsubmit=null;
      resolve(answer);
    };
    const request=body.mode==='character'?postProfile('/api/plan',{...body,chatId:c.id},controller.signal):Promise.resolve({
      mode:body.mode,requestCount:body.mode==='scene'?Number(body.scene_views||4)+1:1,
      provider:body.provider,cloud:body.provider!=='comfyui'
    });
    request.then(plan=>{
      if(controller.signal.aborted)return;
      const provider=state.providers.find(item=>item.id===plan.provider)?.label;
      const dimensions=body.minimax_h3?h3Dimensions(body.minimax_h3):[body.width,body.height];
      const updateSummary=count=>{
        summary.textContent=`${provider||'当前接口'} · 成品 ${dimensions.join('×')} px · 预计 ${count} 次生图`+
          (plan.cloud?' · 费用以厂商账单为准。':'');
      };
      updateSummary(Number(plan.requestCount||0));
      renderPlanReferences(fields,c,body);
      if(body.mode==='character'){
        if(plan.mode!=='character'||!Array.isArray(plan.sheets)||!plan.sheets.length)throw new Error('未收到有效的人物生成计划。');
        const layout=document.createElement('select');
        layout.replaceChildren(...Array.from($('layoutSel').options,option=>option.cloneNode(true)));
        layout.value=plan.layout;
        const looks=document.createElement('input');looks.type='checkbox';looks.checked=!!plan.looks;
        fields.append(studioField('成品版式',layout));
        const looksField=studioField('同一个人的不同穿搭',looks);
        const rows=document.createElement('div');
        const sheets=[];
        const refresh=()=>{
          updateSummary(sheets.length);
          looksField.hidden=sheets.length===1;
          add.disabled=sheets.length>=99;
          sheets.forEach((row,index)=>{
            row.heading.textContent='第 '+(index+1)+' 张';
            row.remove.disabled=sheets.length===1;
            row.remove.setAttribute('aria-label','移除第 '+(index+1)+' 张');
          });
        };
        const appendSheet=sheet=>{
          const card=document.createElement('fieldset'), heading=document.createElement('legend');
          card.append(heading);
          const name=document.createElement('input');name.type='text';name.value=sheet.name||'';name.maxLength=80;name.required=true;
          const character=document.createElement('textarea');character.value=sheet.character||'';character.required=true;character.rows=3;
          const outfit=document.createElement('textarea');outfit.value=sheet.outfit||'';outfit.rows=2;
          card.append(studioField('短名',name),studioField('人物设定',character),studioField('服装要求',outfit));
          const remove=studioButton('移除此张',()=>{
            if(sheets.length===1)return;
            sheets.splice(sheets.indexOf(row),1);card.remove();refresh();
            add.focus();
          });
          const row={name,character,outfit,heading,remove};
          if(!body.revisionOf)card.append(remove);
          sheets.push(row);rows.append(card);
          return row;
        };
        const add=studioButton('添加一张设定',()=>{
          if(sheets.length>=99)return;
          const row=appendSheet({name:'人物 '+(sheets.length+1),character:looks.checked?sheets[0].character.value:''});
          refresh();row.character.focus();
        });
        for(const sheet of plan.sheets)appendSheet(sheet);
        fields.append(looksField,rows);
        if(!body.revisionOf)fields.append(add);
        refresh();
        $('planForm').onsubmit=e=>{
          e.preventDefault();
          const edited=sheets.map(({name,character,outfit})=>({name:name.value.trim(),character:character.value.trim(),outfit:outfit.value.trim()}));
          if(edited.some(row=>!row.name||!row.character)){summary.textContent='请填写每张的短名和人物设定。';return;}
          answer={characterPlan:{looks:looks.checked&&edited.length>1,sheets:edited,layout:layout.value}};
          dialog.close();
        };
      }else{
        const paragraph=document.createElement('p');
        paragraph.textContent=body.message||'使用参考图生成';
        fields.append(paragraph);
        $('planForm').onsubmit=e=>{e.preventDefault();answer={};dialog.close();};
      }
      confirm.disabled=deletionPending(c);
    }).catch(e=>{
      if(!controller.signal.aborted)summary.textContent='无法预览生成计划。'+e.message;
    });
  });
}
$('closePlan').onclick=$('cancelPlan').onclick=()=>$('planDialog').close();

const activeStatuses=new Set(['queued','running','saving','cancelling']);
const failedStatuses=new Set(['error','cancelled']);
let jobRows=[];
let jobsLoading=false;

function renderJobs(){
  const list=$('jobsList'), filter=$('jobFilter').value;
  list.replaceChildren();
  const matches=jobRows.filter(job=>filter==='all'||(filter==='active'&&activeStatuses.has(job.status))||
    (filter==='failed'&&failedStatuses.has(job.status))||(filter==='done'&&job.status==='done'));
  if(!matches.length){$('jobsStatus').textContent='当前筛选下没有任务。';return;}
  $('jobsStatus').textContent='';
  for(const job of matches){
    const card=document.createElement('article');card.className='studio-card';
    const title=document.createElement('strong'), progress=document.createElement('p');
    title.textContent=job.name||job.message||'生成任务';
    progress.textContent=[job.progress,job.error,job.continuedBy?'已有后续任务':null].filter(Boolean).join(' · ')||job.status;
    const actions=document.createElement('div');actions.className='actions';
    const chat=chats.find(row=>row.id===job.chatId);
    const message=chat?.messages.find(row=>row.jobId===job.id);
    if(chat)actions.append(studioButton('查看聊天',()=>{$('jobsDialog').close();selectChat(chat);}));
    if(['queued','running'].includes(job.status))actions.append(studioButton('停止',async e=>{
      e.currentTarget.disabled=true;
      try{await post('/api/cancel',{jobId:job.id});await refreshJobs();}
      catch(error){renderJobs();$('jobsStatus').textContent=error.message;}
    }));
    if(chat&&failedStatuses.has(job.status)&&job.retryable&&!job.continuedBy)actions.append(studioButton(
      job.retryMode==='character'?'继续人物批次':'继续场景机位',()=>{
        if(chat.messages.some(row=>row.pending)||deletionPending(chat)){
          $('jobsStatus').textContent='该聊天已有正在处理的任务。';return;
        }
        $('jobsDialog').close();selectChat(chat);
        const retry=message||{jobId:job.id,request:job.request||{mode:job.mode},retryable:true,retryMode:job.retryMode};
        retry.retryable=true;
        retryRequest(chat,retry);
      }));
    for(const result of job.results||[]){
      if(!result.imageUrl)continue;
      const link=document.createElement('a');link.textContent=result.name||'打开成品';link.href=result.imageUrl;
      link.target='_blank';link.rel='noopener';link.className='btn btn-sm';actions.append(link);
    }
    card.append(title,progress,actions);list.append(card);
  }
}

async function refreshJobs(){
  if(jobsLoading)return;
  jobsLoading=true;$('refreshJobs').disabled=true;
  try{
    const reply=await api('/api/jobs',{cache:'no-store'});
    jobRows=Array.isArray(reply.jobs)?reply.jobs:[];
    if($('jobsDialog').open)renderJobs();
  }catch(e){$('jobsStatus').textContent=e.message;}
  finally{jobsLoading=false;$('refreshJobs').disabled=false;}
}
let jobsTimer;
$('jobsBtn').onclick=()=>{
  if(!current)return;
  $('jobsStatus').textContent='正在读取任务…';
  $('jobsDialog').showModal();refreshJobs();
  jobsTimer=setInterval(refreshJobs,2500);
};
$('jobsDialog').onclose=()=>clearInterval(jobsTimer);
$('closeJobs').onclick=()=>$('jobsDialog').close();
$('refreshJobs').onclick=refreshJobs;
$('jobFilter').onchange=renderJobs;

let archiveSource=null;
function openRoles(record, item){
  if(!current)return;
  archiveSource=record&&item?{...record,item}:null;
  const dialog=$('rolesDialog');
  $('saveRoleForm').hidden=!archiveSource;
  $('roleName').value=item?.name||'';
  $('rolesList').replaceChildren();$('rolesStatus').textContent='正在读取角色档案…';
  dialog.showModal();refreshRoles();
}

async function refreshRoles(){
  try{
    const {roles}=await api('/api/roles',{cache:'no-store'});
    if(!$('rolesDialog').open)return;
    const choice=$('roleChoice'), list=$('rolesList');
    choice.replaceChildren(new Option('新角色',''),...roles.map(role=>new Option(role.name,role.id)));
    $('roleName').required=true;$('roleName').disabled=false;
    list.replaceChildren();
    $('rolesStatus').textContent=roles.length?'':'通过人物成品下方的「存入角色档案」添加角色。';
    for(const role of roles){
      const card=document.createElement('details');card.className='studio-card';
      const title=document.createElement('summary');title.textContent=role.name+' · '+role.versions.length+' 个版本';card.append(title);
      for(const version of role.versions){
        const row=document.createElement('div');row.className='archive-version';
        const thumb=document.createElement('img');thumb.src=version.imageUrl;thumb.alt=role.name;thumb.loading='lazy';
        const name=document.createElement('span');
        name.textContent=`版本 ${version.number} · ${new Date(version.created).toLocaleDateString('zh-CN')}`;
        const button=studioButton('用作身份参考',()=>useRole(role,version));
        row.append(thumb,name,button);card.append(row);
      }
      list.append(card);
    }
  }catch(e){$('rolesStatus').textContent=e.message;}
}

async function useRole(role, version){
  let chat=current;
  if(!chat||deletionPending(chat))return;
  if(referenceUploads.has(chat)){$('rolesStatus').textContent='正在添加图片，请稍候。';return;}
  if(chat.mode!=='character'||chat.messages.some(message=>message.pending)){
    chat=makeChat('character');chats.unshift(chat);selectChat(chat);
    persist(chat);
  }
  if(chat.refs.length>=state.maxReferences){
    $('rolesStatus').textContent='参考图已经达到上限，请先移除一张。';return;
  }
  const reply=post('/api/roles/use',{chatId:chat.id,roleId:role.id,versionId:version.id});
  referenceUploads.set(chat,reply);controls();
  try{
    const {files}=await reply;
    if(deletionPending(chat)||!chats.includes(chat))return;
    chat.refs.unshift(...files);
    chat.draft.reviseCheck=false;chat.draft.revisionSelection=null;
    chat.draft.nameInput=role.name;
    if(!chat.draft.messageInput&&version.settings?.character)chat.draft.messageInput=version.settings.character;
    if(!chat.draft.outfitInput&&version.settings?.outfit)chat.draft.outfitInput=version.settings.outfit;
    if(version.settings?.style_preset)chat.draft.styleSel=version.settings.style_preset;
    if(version.settings?.style)chat.draft.customStyleInput=version.settings.style;
    if(version.settings?.layout)chat.draft.layoutSel=version.settings.layout;
    persist(chat);
    if(current===chat)selectChat(chat);
    $('rolesDialog').close();$('messageInput').focus();
    toast('已添加 '+role.name+' 的身份参考');
  }catch(e){$('rolesStatus').textContent=e.message;}
  finally{
    if(referenceUploads.get(chat)===reply)referenceUploads.delete(chat);
    if(current===chat)controls();
  }
}
$('rolesBtn').onclick=()=>openRoles();
$('closeRoles').onclick=()=>$('rolesDialog').close();
$('roleChoice').onchange=()=>{
  $('roleName').disabled=!!$('roleChoice').value;
  $('roleName').required=!$('roleChoice').value;
};
$('saveRoleForm').onsubmit=async event=>{
  event.preventDefault();
  const source=archiveSource;if(!source)return;
  const button=$('saveRoleForm').querySelector('[type=submit]');
  button.disabled=true;
  try{
    const {role}=await post('/api/roles',{
      name:$('roleName').value.trim(),roleId:$('roleChoice').value||null,chatId:source.chat.id,
      jobId:source.message.jobId,imageUrl:source.item.imageUrl
    });
    $('saveRoleForm').hidden=true;
    await refreshRoles();
    if($('rolesDialog').open)$('rolesStatus').textContent='已保存 '+role.name+' 的新版本。';
  }catch(e){$('rolesStatus').textContent=e.message;}
  finally{button.disabled=false;}
};

function renderSceneFrames(section, job, record){
  const group=document.createElement('details');group.className='scene-frames';
  const title=document.createElement('summary');title.textContent='查看独立机位';group.append(title);
  const params=new URLSearchParams({id:record.message.jobId,chatId:record.chat.id});
  const exportLink=document.createElement('a');
  exportLink.href='/api/scene-export?'+params;exportLink.download='';exportLink.textContent='下载场景 ZIP';
  exportLink.className='btn btn-sm';group.append(exportLink);
  const panel=document.createElement('div');panel.className='frame-grid';
  for(const frame of job.sceneFrames){
    const card=document.createElement('figure');
    const link=document.createElement('a');link.href=frame.imageUrl;link.target='_blank';link.rel='noopener';
    const image=document.createElement('img');image.src=frame.imageUrl;image.alt=frame.index?'机位 '+frame.index:'主图';image.loading='lazy';
    const caption=document.createElement('figcaption');caption.textContent=image.alt;
    link.append(image);card.append(link,caption);
    if(frame.index>0)card.append(studioButton('重拍机位 '+frame.index,()=>rerenderFrame(record,frame.index)));
    panel.append(card);
  }
  group.append(panel);section.append(group);
}

function rerenderFrame(record,index){
  const {chat,message}=record;
  if(deletionPending(chat)||chat.messages.some(item=>item.pending))return;
  const messageId=crypto.randomUUID();
  const body={mode:'scene',rerenderOf:message.jobId,sceneFrame:index};
  const entry={messageId,role:'assistant',text:'正在重拍机位 '+index+'…',pending:true,request:body,acknowledged:true};
  chat.messages.push(entry);changed(chat);submitJob(chat,entry,body);
}
