// Run with Node's test runner and Playwright installed: node --test tests/test_web_ui.cjs
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');
const root = path.resolve(__dirname, '..');
const origin = 'http://127.0.0.1:18766';
const preset = [{id:'realistic',label:'写实',description:''}];
const defaults = {provider:'comfyui',character_local_model:'qwen',scene_local_model:'qwen',
  free_local_model:'qwen',minimax_h3:{aspect_ratio:'square',megapixels:1,multiple:32,expand_prompt:false}};
const state = {studioVersion:3,maxReferences:16,providers:[{id:'comfyui',kind:'comfyui',label:'ComfyUI',models:[]},
  {id:'cloud',kind:'openai',model:'fake-image',models:['fake-image'],label:'测试接口',baseUrl:'',keySet:true,supportsTransparency:false}],
  defaults,comfyui:{},skill:{loaded:true},styles:preset,sceneStyles:preset,freeStyles:preset,
  minimaxH3:{defaultModel:'qwen',id:'h3',models:{CLIP:'text-clip'},editModels:{CLIP:'edit-clip',扩写:'edit-enhancer'},sampling:{},
    multiples:[32,64],aspectRatios:{square:[1,1],wide:[16,9]},megapixels:{min:0.1,max:16,step:0.01}}};
let browser;
before(async()=>{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});});
after(async()=>{await browser?.close();});

async function workspace(t, responder){
  const context=await browser.newContext();
  t.after(()=>context.close());
  const requests=[];
  await context.route('**/*',async route=>{
    const url=new URL(route.request().url());
    const file=url.pathname;
    if(url.origin!==origin)return route.abort();
    if(file==='/api/window')return route.fulfill({contentType:'text/event-stream',body:': connected\n\n'});
    if(file==='/api/state')return route.fulfill({json:state});
    if(file==='/api/comfy-status')return route.fulfill({json:{running:false}});
    if(file.startsWith('/api/')){
      const body=route.request().method()==='POST'&&file!=='/api/upload'?route.request().postDataJSON():null;
      requests.push({file,body,search:url.searchParams});
      const reply=await responder?.(file,body,url);
      if(!reply&&file==='/api/plan')return route.fulfill({json:{mode:'character',count:1,requestCount:1,provider:body.provider,cloud:body.provider==='cloud',
        layout:body.layout,looks:false,sheets:[{name:body.name||'人物',character:body.message,outfit:body.outfit||''}]}});
      return route.fulfill(reply||{status:404,json:{error:'missing fixture'}});
    }
    if(file==='/'||file.startsWith('/web/')){
      const filename=path.join(root,file==='/'?'index.html':file.slice(1));
      return route.fulfill({path:filename});
    }
    return route.fulfill({status:404,body:''});
  });
  async function open(){
    const page=await context.newPage();await page.goto(origin);
    await page.waitForFunction(()=>!document.querySelector('#modeSel').disabled);
    return page;
  }
  return {context,requests,open};
}

async function generate(page){
  await page.locator('#sendBtn').click();
  if(await page.locator('#planDialog').isVisible())await page.locator('#confirmPlan').click();
  await page.waitForFunction(()=>!planning.has(current.id));
}

test('migrates v1, merges stale edits and prevents deleted conversations from reappearing',async t=>{
  const app=await workspace(t);
  const old={id:'legacy',mode:'character',title:'旧聊天',draft:{},refs:[],messages:[{role:'user',text:'旧消息'}]};
  await app.context.addInitScript(({old})=>{
    if(!localStorage.getItem('seeded')){
      localStorage.setItem('threeviews.chats.v1',JSON.stringify({active:old.id,chats:[old]}));
      localStorage.setItem('seeded','yes');
    }
  },{old});
  const a=await app.open(),b=await app.open();
  assert.equal(await a.locator('#chatTitle').textContent(),'旧聊天');
  assert.equal(await a.evaluate(()=>localStorage.getItem('threeviews.chats.v1')),null);
  // Disable live refresh so the two editors really do save stale snapshots.
  for(const page of [a,b])await page.evaluate(()=>{chatUpdates.onmessage=null;});
  await Promise.all([a.locator('#messageInput').fill('我的草稿'),b.locator('#outfitInput').fill('皮靴')]);
  await a.locator('#newChat').click();await a.locator('#messageInput').fill('第二个聊天');
  await Promise.all([a.evaluate(()=>repository.queue),b.evaluate(()=>repository.queue)]);
  const merged=await b.evaluate(()=>repository.list());
  assert.equal(merged.length,2);
  const legacy=merged.find(c=>c.id==='legacy');
  assert.equal(legacy.draft.messageInput,'我的草稿');
  assert.equal(legacy.draft.outfitInput,'皮靴');
  assert.equal(legacy.messages[0].text,'旧消息');
  await a.evaluate(()=>selectChat(chats.find(c=>c.id==='legacy')));
  await Promise.all([a,b].map((page,index)=>page.evaluate(async index=>{
    current.messages.push({messageId:crypto.randomUUID(),role:'user',text:'并发'+index});await persist(current);
  },index)));
  const concurrent=await b.evaluate(async()=>(await repository.list()).find(c=>c.id==='legacy'));
  assert.deepEqual(concurrent.messages.map(m=>m.text).sort(),['并发0','并发1','旧消息'].sort());
  await b.locator('#messageInput').fill('另一页刚写的新内容');await b.evaluate(()=>repository.queue);
  await a.evaluate(async()=>{
    acknowledgeDraft(current,{submitted:{input:current.draft.messageInput,refs:[],settings:{...current.draft}}});
    await persist(current);
  });
  assert.equal(await a.evaluate(async()=>(await repository.list()).find(c=>c.id==='legacy').draft.messageInput),'另一页刚写的新内容');
  await a.evaluate(()=>repository.remove('legacy'));
  await b.locator('#messageInput').fill('过期草稿');await b.evaluate(()=>repository.queue);
  assert.equal((await b.evaluate(()=>repository.list())).length,1);
});

test('shows partial results and preserves the selected transparent background on an incompatible provider',async t=>{
  const app=await workspace(t,(file)=>{
    if(file==='/api/generate')return {json:{jobId:'partial'}};
    if(file==='/api/job')return {json:{status:'error',progress:'第三张失败',error:'生成中断',
      results:[{name:'已完成的人物',imageUrl:'/output/one.png',prompt:'第一张提示词',width:1024,height:1024}]}};
  });
  const page=await app.open();
  await page.locator('.parameters summary').first().click();
  await page.locator('#backgroundSel').selectOption('transparent');
  await page.locator('#providerSel').selectOption('cloud');
  assert.equal(await page.locator('#backgroundSel').inputValue(),'transparent');
  await page.locator('#messageInput').fill('三个人物');
  await generate(page);
  assert.equal(app.requests.filter(r=>r.file==='/api/generate').length,0);
  await page.locator('#backgroundSel').selectOption('white');await generate(page);
  await page.getByText('第一张提示词',{exact:true}).waitFor();
  assert.equal(await page.getByRole('link',{name:'下载 PNG'}).count(),1);
  assert.equal(await page.locator('#messageInput').inputValue(),'');
  await page.getByRole('button',{name:'按原设置重新生成整批'}).waitFor();
});

test('keeps failed drafts and attachments, displays a batch and revises a chosen image',async t=>{
  let attempts=0;
  const result=i=>({name:'人物'+i,prompt:'prompt'+i,imageUrl:'/output/'+i+'.png',width:1024,height:1024,
    provider:'comfyui',settings:{layout:'three_only',background:'white',width:1024,height:1024,character:'身份'+i}});
  const app=await workspace(t,(file,body)=>{
    if(file==='/api/upload')return {json:{files:[{name:'face.png',id:'upload-token',url:'/uploads/face.png'}]}};
    if(file==='/api/generate'){
      attempts++;
      return attempts===1?{status:503,json:{error:'暂时离线'}}:{json:{jobId:'job'+attempts}};
    }
    if(file==='/api/job')return {json:{status:'done',results:[result(1),result(2)]}};
  });
  const page=await app.open();
  await page.locator('#fileInput').setInputFiles({name:'face.png',mimeType:'image/png',buffer:Buffer.from([1])});
  await page.waitForFunction(()=>document.querySelector('#refChips img'));
  await generate(page);
  await page.getByText('提交失败：暂时离线',{exact:true}).waitFor();
  assert.equal(await page.locator('#refChips img').count(),1);
  assert.deepEqual(app.requests.find(r=>r.file==='/api/generate').body.references,['upload-token']);
  await page.locator('#messageInput').fill('两个人物');
  await generate(page);
  const edit=page.getByRole('button',{name:'基于此图修改'});
  await edit.nth(1).click();
  assert.equal(await page.locator('#layoutSel').inputValue(),'three_only');
  assert.equal(await page.locator('#sizeSel').inputValue(),'1024x1024');
  await page.locator('#newChat').click();
  await page.evaluate(()=>{$('layoutSel').value='two_closeups';$('layoutSel').dispatchEvent(new Event('input'));});
  await page.locator('#chatList button').filter({hasText:'依照上传'}).first().click();
  assert.equal(await page.locator('#layoutSel').inputValue(),'three_only');
  await page.locator('#messageInput').fill('只改袖口');
  await generate(page);
  await page.waitForFunction(()=>current.messages.at(-1).result);
  const revision=app.requests.filter(r=>r.file==='/api/generate').at(-1).body;
  assert.equal(revision.revisionImage,'/output/2.png');
  assert.equal(revision.revisionCharacter,'身份2');
  assert.equal(app.requests.find(r=>r.file==='/api/upload').search.get('chatId'),revision.chatId);
  assert.equal(app.requests.find(r=>r.file==='/api/job').search.get('chatId'),revision.chatId);
});

test('H3 character uploads and revisions show the edit workflow without locking the model',async t=>{
  let jobs=0;
  const app=await workspace(t,file=>{
    if(file==='/api/upload')return {json:{files:[{id:'face-token',name:'face.png',url:'/uploads/face.png'}]}};
    if(file==='/api/generate')return {json:{jobId:'character'+(++jobs)}};
    if(file==='/api/job')return {json:{status:'done',imageUrl:'/output/character.png',width:1672,height:941}};
  });
  const page=await app.open();
  await page.locator('#messageInput').fill('餐厅服务员');
  await generate(page);
  const chooseImage=page.getByRole('button',{name:'基于此图修改'});
  await chooseImage.waitFor();
  await page.locator('.parameters summary').first().click();
  const model=page.locator('#localModelSel'), workflow=page.locator('#h3Workflow dd').first();
  await model.selectOption('h3');
  assert.equal(await workflow.textContent(),'text-clip');
  await page.locator('#fileInput').setInputFiles({name:'face.png',mimeType:'image/png',buffer:Buffer.from([1])});
  await page.getByText('MiniMax H3 图片编辑 · 1 张输入图',{exact:true}).waitFor();
  assert.equal(await workflow.textContent(),'edit-clip');
  assert.equal(await page.locator('#h3Workflow').getByText('edit-enhancer').count(),1);
  assert.equal(await model.isEnabled(),true);
  await page.locator('#reviseCheck').check();
  await page.getByText('MiniMax H3 图片编辑 · 2 张输入图（图 1 为上张成品）',{exact:true}).waitFor();
  await page.getByRole('button',{name:'移除 face.png'}).click();
  assert.equal(await model.inputValue(),'h3');
  assert.equal(await model.isEnabled(),true);
  assert.equal(await workflow.textContent(),'edit-clip');
  await model.selectOption('qwen');
  assert.equal(await page.locator('#h3EditHint').isVisible(),false);
  await page.locator('#reviseCheck').uncheck();
  await model.selectOption('h3');
  await chooseImage.click();
  assert.equal(await model.inputValue(),'h3');
  assert.equal(await workflow.textContent(),'edit-clip');
  await page.locator('#reviseCheck').uncheck();
  assert.equal(await workflow.textContent(),'text-clip');
  await page.locator('#reviseCheck').check();
  await page.locator('#messageInput').fill('换成制服裙');
  await generate(page);
  await page.waitForFunction(()=>current.messages.filter(m=>m.result).length===2);
  const revision=app.requests.filter(r=>r.file==='/api/generate').at(-1).body;
  assert.equal(revision.revisionImage,'/output/character.png');
  assert.equal(revision.local_model,'h3');
});

test('H3 scene main images follow the inputs and subsequent views always use the edit model',async t=>{
  const app=await workspace(t,file=>{
    if(file==='/api/upload')return {json:{files:[{name:'room.png',id:'room',url:'/uploads/room.png'}]}};
    if(file==='/api/generate')return {json:{jobId:'scene-test'}};
    if(file==='/api/job')return {json:{status:'done',imageUrl:'/output/scene.png',width:1672,height:941}};
  });
  const page=await app.open();
  await page.locator('#modeSel').selectOption('scene');
  await page.locator('#messageInput').fill('山间候车室');
  await generate(page);
  await page.getByRole('button',{name:'基于此图修改'}).waitFor();
  await page.locator('.parameters summary').first().click();
  const model=page.locator('#localModelSel'),hint=page.locator('#h3EditHint'),workflow=page.locator('#h3Workflow');
  await model.selectOption('h3');
  assert.match(await hint.innerText(),/主图按文字生成.*机位.*主图为图 1/);
  assert.match(await workflow.textContent(),/主图 CLIPtext-clip机位 CLIPedit-clip/);
  assert.match(await workflow.textContent(),/机位扩写edit-enhancer/);
  await page.locator('#fileInput').setInputFiles({name:'room.png',mimeType:'image/png',buffer:Buffer.from([1])});
  await page.getByRole('button',{name:'移除 room.png'}).waitFor();
  assert.match(await hint.innerText(),/主图用 1 张输入图编辑/);
  assert.equal(await workflow.getByText('text-clip',{exact:true}).count(),0);
  assert.equal(await workflow.getByText('edit-clip',{exact:true}).count(),1);
  await page.locator('#reviseCheck').check();
  assert.equal(await model.inputValue(),'h3');
  assert.equal(await model.isEnabled(),true);
  assert.match(await hint.innerText(),/主图用 2 张输入图编辑/);
  await page.getByRole('button',{name:'移除 room.png'}).click();
  assert.match(await hint.innerText(),/主图用 1 张输入图编辑/);
  await page.locator('#reviseCheck').uncheck();
  assert.match(await hint.innerText(),/主图按文字生成/);
  await model.selectOption('qwen');
  assert.equal(await hint.isVisible(),false);
});

test('routes local free uploads to H3 edit, preserving order, settings and the text model',async t=>{
  let uploads=0,jobs=0;
  const app=await workspace(t,file=>{
    if(file==='/api/upload'){
      const name='ref_'+(++uploads)+'.png';return {json:{files:[{name,id:name,url:'/uploads/'+name}]}};
    }
    if(file==='/api/generate')return {json:{jobId:'free'+(++jobs)}};
    if(file==='/api/settings')return {json:{defaults}};
    if(file==='/api/job')return {json:{status:'done',prompt:'完成',imageUrl:'/output/image.png',width:1664,height:960}};
  });
  const page=await app.open();
  await page.locator('#modeSel').selectOption('free');
  await page.locator('.parameters summary').first().click();
  assert.equal(await page.locator('#localModelSel').inputValue(),'qwen');
  const files=['a.png','b.png'].map(name=>({name,mimeType:'image/png',buffer:Buffer.from([1])}));
  await page.locator('#fileInput').setInputFiles(files);
  await page.getByText('MiniMax H3 图片编辑 · 2 张输入图').waitFor();
  assert.equal(await page.locator('#localModelSel').inputValue(),'h3');
  assert.equal(await page.locator('#h3Workflow dd').first().textContent(),'edit-clip');
  await page.locator('#h3AspectRatio').selectOption('wide');
  await page.locator('#h3Megapixels').fill('1.5');
  await page.locator('#h3Multiple').selectOption('64');
  await page.locator('#h3ExpandPrompt').check();
  await page.locator('#saveDefaultsBtn').click();
  await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('已设为默认'));
  assert.equal(app.requests.find(r=>r.file==='/api/settings').body.free_local_model,'qwen');
  await page.evaluate(()=>repository.queue);
  await page.reload();
  await page.getByText('MiniMax H3 图片编辑 · 2 张输入图').waitFor();
  await page.locator('#sendBtn').click();
  await page.getByText(/成品 1664×960 px · 预计 1 次生图/).waitFor();
  await page.getByText('ref_1.png（图 1 · 编辑底图）',{exact:true}).waitFor();
  await page.getByText('ref_2.png（图 2 · 参考图）',{exact:true}).waitFor();
  await page.locator('#confirmPlan').click();
  await page.getByRole('button',{name:'基于此图修改'}).waitFor();
  const body=app.requests.find(r=>r.file==='/api/generate').body;
  assert.equal(body.local_model,'h3');assert.equal(body.message,'');
  assert.deepEqual(body.references,['ref_1.png','ref_2.png']);
  assert.deepEqual(body.minimax_h3,{aspect_ratio:'wide',megapixels:1.5,multiple:64,expand_prompt:true});
  assert.equal(await page.locator('#localModelSel').inputValue(),'qwen');
  await page.getByRole('button',{name:'基于此图修改'}).click();
  await page.getByText('MiniMax H3 图片编辑 · 1 张输入图').waitFor();
  await page.locator('#fileInput').setInputFiles(files[0]);
  await page.getByText('图 2 · ref_3.png').waitFor();
  await page.locator('#reviseCheck').uncheck();
  await page.getByRole('button',{name:'移除 ref_3.png'}).click();
  assert.equal(await page.locator('#h3EditHint').isVisible(),false);
  assert.equal(await page.locator('#localModelSel').inputValue(),'qwen');
  await page.locator('#messageInput').fill('蓝色天空');
  await generate(page);
  await page.waitForFunction(()=>current.messages.filter(m=>m.result).length===2);
  const plain=app.requests.filter(r=>r.file==='/api/generate')[1].body;
  assert.equal(plain.local_model,'qwen');assert.deepEqual(plain.references,[]);assert.equal(plain.minimax_h3,undefined);
  assert.deepEqual([plain.width,plain.height],[1672,941]);
});

test('clears only the accepted message and attachments while the job is running',async t=>{
  let accept,finish,uploads=0,attempts=0;
  const app=await workspace(t,async file=>{
    if(file==='/api/upload'){
      const id='ref_'+(++uploads)+'.png';return {json:{files:[{id,url:'/uploads/'+id,name:id}]}};
    }
    if(file==='/api/generate'){
      attempts++;
      if(attempts===1)await new Promise(resolve=>{accept=resolve;});
      return {json:{jobId:'running'+attempts}};
    }
    if(file==='/api/job'){
      await new Promise(resolve=>{finish=resolve;});
      return {json:{status:'done',prompt:'完成'}};
    }
  });
  const page=await app.open();
  async function attach(name){
    await page.locator('#fileInput').setInputFiles({name,mimeType:'image/png',buffer:Buffer.from([1])});
    await page.waitForFunction(()=>!referenceUploads.has(current));
  }
  await attach('first.png');await page.locator('#messageInput').fill('第一条');await generate(page);
  await page.locator('#messageInput').fill('我的下一条');await attach('next.png');accept();
  await page.waitForFunction(()=>current.messages.at(-1).jobId);
  assert.equal(await page.locator('#messageInput').inputValue(),'我的下一条');
  assert.equal(await page.locator('#refChips img').count(),1);
  assert.equal(await page.locator('#refChips img').getAttribute('src'),'/uploads/ref_2.png');
  finish();await page.getByText('完成',{exact:true}).waitFor();
  await generate(page);await page.waitForFunction(()=>current.messages.at(-1).jobId);
  assert.equal(await page.locator('#messageInput').inputValue(),'');
  assert.equal(await page.locator('#refChips img').count(),0);
  assert.equal(await page.locator('#stopBtn').isVisible(),true);finish();
});

test('reuses submission id after a lost reply and assigns a new one to retry a confirmed failure',async t=>{
  let attempts=0;
  const app=await workspace(t,(file)=>{
    if(file==='/api/generate'){
      ++attempts;
      return attempts===1?{status:503,json:{error:'连接中断'}}:{json:{jobId:'job'+attempts}};
    }
    if(file==='/api/job')return {json:attempts===2?{status:'error',error:'算力不足'}:{status:'done',prompt:'已重新生成'}};
  });
  const page=await app.open();await page.locator('#messageInput').fill('蓝衣青年');
  await generate(page);await page.getByRole('button',{name:'重新确认提交'}).waitFor();
  assert.equal(await page.locator('#messageInput').inputValue(),'蓝衣青年');
  await generate(page);await page.getByRole('button',{name:'按原设置重新生成'}).waitFor();
  assert.equal(await page.locator('#messageInput').inputValue(),'');
  await page.locator('#messageInput').fill('下一个人物');
  await page.getByRole('button',{name:'按原设置重新生成'}).click();
  await page.getByText('已重新生成',{exact:true}).waitFor();
  const [lost,resumed,retried]=app.requests.filter(r=>r.file==='/api/generate').map(r=>r.body);
  assert.ok(lost.submissionId&&lost.chatId);
  assert.deepEqual(resumed,lost);assert.notEqual(retried.submissionId,resumed.submissionId);
  assert.equal(retried.message,'蓝衣青年');assert.equal(await page.locator('#messageInput').inputValue(),'下一个人物');
});

test('reloads an acknowledged running job without clearing the next draft a second time',async t=>{
  let complete=false;
  const app=await workspace(t,(file)=>{
    if(file==='/api/generate')return {json:{jobId:'resumable-job'}};
    if(file==='/api/job')return {json:complete?{status:'done',prompt:'恢复完成'}:{status:'running',progress:'生成中'}};
  });
  const page=await app.open();await page.locator('#messageInput').fill('首次提交');
  await generate(page);
  await page.waitForFunction(()=>current.messages.at(-1).acknowledged);
  await page.locator('#messageInput').fill('待发送的新草稿');await page.evaluate(()=>repository.queue);
  await page.reload();await page.waitForFunction(()=>!document.querySelector('#modeSel').disabled);
  assert.equal(await page.locator('#messageInput').inputValue(),'待发送的新草稿');
  complete=true;await page.getByText('恢复完成',{exact:true}).waitFor();
  assert.equal(await page.locator('#messageInput').inputValue(),'待发送的新草稿');
  assert.equal(app.requests.filter(r=>r.file==='/api/generate').length,1);
});

test('deletes backend files before the chat, includes shared legacy files, and retries incomplete cleanup',async t=>{
  let attempts=0,allowFinish;
  const app=await workspace(t,async file=>{
    if(file==='/api/chat/delete'){
      ++attempts;
      if(attempts===1)return {status:500,json:{error:'文件被占用'}};
      if(attempts===2)return {status:202,json:{pending:true,progress:'停止中'}};
      await new Promise(resolve=>{allowFinish=resolve;});return {json:{ok:true,removed:{deleted:2,retained:1,shared:1}}};
    }
  });
  const page=await app.open();
  const target=await page.evaluate(async()=>{
    const shared='/uploads/ref_shared_1.png',image='/output/imagegen/topic/result.png';
    current.title='待删除';current.refs=[{url:shared,name:'共享图'}];current.lastImage={id:'last-job',url:image};
    current.messages.push({messageId:'abc',role:'assistant',text:'部分结果',jobId:'partial-job',
      submitted:{refs:['C:/agent/uploads/ref_old_2.jpg']},request:{revisionImage:'/output/imagegen/old/base.png',revisionOf:'base-job'},
      result:{results:[{imageUrl:image,prompt:'完成的一张'}]}});
    const other=makeChat();other.refs=[{id:'ref_shared_1.png',url:shared,name:'共享图'}];
    await repository.write(other);await persist(current);navigation();return current.id;
  });
  page.on('dialog',dialog=>dialog.accept());
  const del=page.getByRole('button',{name:'删除聊天：待删除'});await del.click();
  await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('文件被占用'));
  assert.equal(await page.evaluate(async id=>(await repository.list()).some(c=>c.id===id),target),true);
  const first=app.requests.find(r=>r.file==='/api/chat/delete').body;
  const mine=first.chats.find(c=>c.chatId===target),other=first.chats.find(c=>c.chatId!==target);
  assert.deepEqual([...mine.uploads].sort(),['ref_old_2.jpg','ref_shared_1.png']);
  assert.deepEqual([...mine.jobs].sort(),['base-job','last-job','partial-job']);
  assert.deepEqual([...mine.images].sort(),['/output/imagegen/old/base.png','/output/imagegen/topic/result.png']);
  assert.deepEqual(other.uploads,['ref_shared_1.png']);
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'重试删除',exact:true}).click();
  for(let i=0;!allowFinish&&i<100;i++)await new Promise(resolve=>setTimeout(resolve,30));
  assert.equal(typeof allowFinish,'function');
  assert.equal(await page.locator('#sendBtn').isDisabled(),true);
  assert.equal(await page.evaluate(async id=>(await repository.list()).some(c=>c.id===id),target),true);
  assert.deepEqual(app.requests.filter(r=>r.file==='/api/chat/delete').at(-1).body,{chatId:target});
  allowFinish();
  await page.waitForFunction(id=>current.id!==id,target);
  await page.getByText('聊天已删除。因文件归属无法确认或内容已变更，已保留 1 个文件。',{exact:true}).waitFor();
  assert.equal(await page.evaluate(async id=>(await repository.list()).some(c=>c.id===id),target),false);
});

for(const phase of ['before first request','while waiting for cleanup']){
  test('resumes confirmed deletion after reload '+phase,async t=>{
    let complete=false,confirms=0;
    const app=await workspace(t,file=>{
      if(file==='/api/chat/delete')return complete?{json:{ok:true}}:{status:202,json:{pending:true,progress:'停止中'}};
    });
    const page=await app.open();
    const target=await page.evaluate(async hold=>{
      current.title='清理测试';current.refs=[{name:'旧参考图',url:'/uploads/ref_legacy_1.png'}];
      const shared=makeChat();shared.title='共用聊天';shared.refs=[...current.refs];
      await repository.write(shared);await persist(current);navigation();
      if(hold)acknowledgements.set(current.id,new Promise(()=>{}));
      return current.id;
    },phase==='before first request');
    page.on('dialog',d=>{confirms++;return d.accept();});
    await page.getByRole('button',{name:'删除聊天：清理测试'}).click();
    await page.waitForFunction(async id=>(await repository.list()).some(row=>row.id===id&&row.deleteRequested),target);
    if(phase==='before first request')assert.equal(app.requests.filter(r=>r.file==='/api/chat/delete').length,0);
    else await page.getByText('停止中',{exact:true}).waitFor();
    complete=true;await page.reload();
    await page.waitForFunction(id=>current&&current.id!==id&&!chats.some(c=>c.id===id),target);
    const requests=app.requests.filter(r=>r.file==='/api/chat/delete');
    assert.equal(confirms,1);
    assert.equal(requests.at(-1).body.chatId,target);
    assert.equal(requests.at(-1).body.chats.filter(c=>c.uploads.includes('ref_legacy_1.png')).length,2);
    assert.equal(await page.evaluate(async id=>(await repository.list()).some(c=>c.id===id),target),false);
  });
}

test('another open tab continues a confirmed deletion when the polling window closes',async t=>{
  let complete=false,confirmations=0;
  const app=await workspace(t,file=>{
    if(file==='/api/chat/delete')return complete?{json:{ok:true}}:{status:202,json:{pending:true,progress:'正在清理'}};
  });
  const first=await app.open();const target=await first.evaluate(async()=>{
    current.title='待清理';await persist(current);navigation();return current.id;
  });
  const second=await app.open();
  for(const page of [first,second])page.on('dialog',d=>{confirmations++;return d.accept();});
  await first.getByRole('button',{name:'删除聊天：待清理'}).click();
  await first.getByText('正在清理',{exact:true}).waitFor();
  await second.waitForFunction(id=>chats.some(c=>c.id===id&&c.deleteRequested),target);
  assert.equal(await second.locator('#sendBtn').isDisabled(),true);
  complete=true;await first.close();
  await second.waitForFunction(id=>current&&current.id!==id&&!chats.some(c=>c.id===id),target);
  assert.equal(await second.evaluate(async id=>(await repository.list()).some(row=>row.id===id),target),false);
  assert.equal(confirmations,1);
});

test('guides an old service through restart when it cannot serve the chat store',async t=>{
  const app=await workspace(t);
  await app.context.route('**/api/state',route=>route.fulfill({json:{...state,studioVersion:undefined}}));
  await app.context.route('**/web/chat-store.js',route=>route.fulfill({status:404,body:''}));
  const page=await app.context.newPage(),errors=[];
  page.on('pageerror',e=>errors.push(e.message));await page.goto(origin);
  await page.locator('#startupNotice').waitFor();
  assert.match(await page.locator('#startupNotice').textContent(),/重新运行「启动Web Agent.bat」/);
  assert.deepEqual(errors,[]);
});

test('requests a configured key only on reveal and resumes a failed scene from its job id',async t=>{
  let submits=0;
  const app=await workspace(t,(file,body)=>{
    if(file==='/api/provider-key')return {json:{key:'FAKE-TEST-KEY'}};
    if(file==='/api/generate')return {json:{jobId:'scene'+(++submits)}};
    if(file==='/api/job')return {json:submits===1?{status:'error',error:'中断',retryable:true}:{status:'done',prompt:'已恢复'}};
  });
  const page=await app.open();await page.locator('#settingsBtn').click();
  await page.getByRole('button',{name:'测试接口'}).click();
  assert.equal(await page.locator('#profileKey').getAttribute('type'),'password');
  assert.equal(app.requests.filter(r=>r.file==='/api/provider-key').length,0);
  await page.locator('#revealKey').click();
  await page.waitForFunction(()=>document.querySelector('#profileKey').value==='FAKE-TEST-KEY');
  await page.locator('#revealKey').click();
  assert.equal(await page.locator('#profileKey').getAttribute('type'),'password');
  await page.locator('#closeSettings').click();
  await page.locator('#modeSel').selectOption('scene');
  await page.locator('#messageInput').fill('旧车站');
  await generate(page);
  await page.getByRole('button',{name:'从已完成机位继续'}).click();
  await page.getByText('已恢复',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'从已完成机位继续'}).count(),0);
  const request=app.requests.filter(r=>r.file==='/api/generate').at(-1).body;
  assert.equal(request.retryOf,'scene1');
  assert.equal(request.message,'旧车站');
});

test('edits a billable character plan and renders completed images while the batch runs',async t=>{
  const app=await workspace(t,(file,body)=>{
    if(file==='/api/upload')return {json:{files:[{name:'身份底图.png',id:'face-sample',url:'/uploads/face-sample.png'}]}};
    if(file==='/api/plan')return {json:{mode:'character',count:2,requestCount:2,provider:'cloud',cloud:true,
      layout:'default',looks:false,sheets:[{name:'甲',character:'身份甲',outfit:''},{name:'乙',character:'身份乙',outfit:''}]}};
    if(file==='/api/generate')return {json:{jobId:'batch'}};
    if(file==='/api/job')return {json:{status:'running',progress:'已完成 1/2 张',results:[
      {name:'已完成的人物',imageUrl:'/output/imagegen/a.png',provider:'cloud',width:1024,height:1024}]}};
  });
  const page=await app.open();
  await page.locator('.parameters summary').first().click();
  await page.locator('#providerSel').selectOption('cloud');
  await page.locator('#fileInput').setInputFiles({name:'face.png',mimeType:'image/png',buffer:Buffer.from([1])});
  await page.locator('#refChips img').waitFor();
  await page.locator('#messageInput').fill('两个人物');
  await page.locator('#sendBtn').click();
  await page.getByText(/预计 2 次生图/).waitFor();
  await page.getByText(/成品 1672×941 px/).waitFor();
  await page.getByText('身份底图.png（身份参考）',{exact:true}).waitFor();
  assert.equal(app.requests.filter(r=>r.file==='/api/generate').length,0);
  await page.getByRole('button',{name:'移除第 2 张'}).click();
  await page.getByText(/预计 1 次生图/).waitFor();
  assert.equal(await page.getByRole('button',{name:'移除第 1 张'}).isDisabled(),true);
  await page.getByRole('button',{name:'添加一张设定'}).click();
  await page.getByText(/预计 2 次生图/).waitFor();
  await page.getByLabel('人物设定').nth(1).fill('修改过的身份');
  await page.getByLabel('成品版式').selectOption('three_only');
  await page.locator('#confirmPlan').click();
  await page.getByRole('link',{name:'下载 PNG'}).waitFor();
  assert.equal(await page.locator('#stopBtn').isVisible(),true);
  const request=app.requests.find(row=>row.file==='/api/generate').body;
  assert.equal(request.characterPlan.sheets[1].character,'修改过的身份');
  assert.equal(request.characterPlan.layout,'three_only');
});

test('keeps the explicit revision target even when another result finishes',async t=>{
  let sequence=0, secondDone=false;
  const app=await workspace(t,(file,body,url)=>{
    if(file==='/api/generate')return {json:{jobId:String(++sequence)}};
    if(file==='/api/job'){
      const id=url.searchParams.get('id');
      if(id==='2'&&!secondDone)return {json:{status:'running',progress:'生成第二张'}};
      return {json:{status:'done',imageUrl:'/output/imagegen/'+id+'.png',name:'成品'+id,width:1024,height:1024}};
    }
  });
  const page=await app.open();
  await page.locator('#messageInput').fill('第一张');await generate(page);
  await page.getByRole('button',{name:'基于此图修改'}).first().waitFor();
  await page.locator('#messageInput').fill('第二张');await generate(page);
  await page.getByText('生成第二张',{exact:true}).waitFor();
  await page.getByRole('button',{name:'基于此图修改'}).first().click();
  await page.locator('#messageInput').fill('修改第一张');
  secondDone=true;
  await page.locator('#sendBtn').waitFor();
  await generate(page);
  await page.waitForFunction(()=>current.messages.at(-1)?.jobId==='3');
  assert.equal(app.requests.filter(row=>row.file==='/api/generate').at(-1).body.revisionImage,'/output/imagegen/1.png');
});

test('uses one draft identity across tabs and keeps the composer reachable on a narrow screen',async t=>{
  const app=await workspace(t,file=>{
    if(file==='/api/generate')return {json:{jobId:'same-job'}};
    if(file==='/api/job')return {json:{status:'running',progress:'生成中'}};
  });
  const first=await app.open();
  await first.locator('#messageInput').fill('同步草稿');await first.evaluate(()=>repository.queue);
  const second=await app.open();
  for(const page of [first,second])await page.locator('#sendBtn').click();
  await Promise.all([first,second].map(page=>page.locator('#confirmPlan').click()));
  await first.waitForFunction(()=>current.messages.at(-1)?.jobId);
  const requests=app.requests.filter(row=>row.file==='/api/generate');
  assert.ok(requests.length);
  assert.equal(new Set(requests.map(row=>row.body.draftId)).size,1);
  assert.equal(new Set(requests.map(row=>row.body.submissionId)).size,1);
  await first.setViewportSize({width:320,height:580});
  await first.locator('#modeSel').selectOption('free');
  await first.evaluate(()=>{
    current.refs=Array.from({length:16},(_,i)=>({id:'ref_'+i,name:'reference-frame-'+i+'.png',url:'/uploads/mock.png'}));
    renderRefs();
  });
  for(const selector of ['#messageInput','#referenceControl','#sendBtn']){
    assert.ok((await first.locator(selector).boundingBox()).y<580,selector+' must be reachable');
  }
});

test('archives a result version, reuses it as identity and lists tasks separately',async t=>{
  const version={id:'version',number:1,created:'2026-12-01T00:00:00Z',imageUrl:'/api/role-image',settings:{character:'人物档案内容',outfit:'围裙'}};
  const role={id:'role',name:'主角',versions:[version]};
  let saved=false;
  const app=await workspace(t,(file,body)=>{
    if(file==='/api/generate')return {json:{jobId:'archive-job'}};
    if(file==='/api/job')return {json:{status:'done',imageUrl:'/output/imagegen/role.png',name:'主角',width:1024,height:1024,
      settings:{mode:'character'},replaySupported:true,replayFingerprint:'fingerprint',replaySeed:1}};
    if(file==='/api/roles'){
      if(body){saved=true;return {json:{role}};}
      return {json:{roles:saved?[role]:[]}};
    }
    if(file==='/api/roles/use')return {json:{files:[{id:'archive-attachment',name:'主角.png',url:'/uploads/role.png'}]}};
    if(file==='/api/jobs'){
      const generate=app.requests.find(row=>row.file==='/api/generate').body;
      return {json:{jobs:[{id:'archive-job',chatId:generate.chatId,name:'归档任务',status:'done',progress:'生成完成'}]}};
    }
  });
  const page=await app.open();
  await page.locator('#messageInput').fill('人物');await generate(page);
  await page.getByRole('button',{name:'存入角色档案'}).click();
  await page.getByRole('button',{name:'保存版本'}).click();
  await page.getByText('主角 · 1 个版本',{exact:true}).click();
  await page.getByRole('button',{name:'用作身份参考'}).click();
  await page.locator('#rolesDialog').waitFor({state:'hidden'});
  assert.equal(await page.locator('#messageInput').inputValue(),'人物档案内容');
  await page.getByRole('button',{name:'任务中心'}).click();
  await page.getByText('归档任务',{exact:true}).waitFor();
  await page.locator('#jobFilter').selectOption('active');
  await page.getByText('当前筛选下没有任务。').waitFor();
  await page.locator('#closeJobs').click();
  await page.getByRole('button',{name:'使用原种子复现'}).click();
  await page.waitForFunction(()=>current.messages.filter(row=>row.jobId).length>=2);
  const replay=app.requests.filter(row=>row.file==='/api/generate').at(-1).body;
  assert.equal(replay.replayOf,'archive-job');
  assert.equal(replay.replayExact,true);
});

test('opens scene ZIP and submits a single camera redo without resending references',async t=>{
  const app=await workspace(t,(file,body)=>{
    if(file==='/api/upload')return {json:{files:[{name:'场景底图.png',id:'place-sample',url:'/uploads/place-sample.png'}]}};
    if(file==='/api/generate')return {json:{jobId:body.rerenderOf?'scene-redo':'scene-original'}};
    if(file==='/api/job')return {json:{status:'done',imageUrl:'/output/imagegen/scene.png',width:1024,height:1024,sceneFrames:[
      {index:0,imageUrl:'/api/scene-frame?index=0'},{index:1,imageUrl:'/api/scene-frame?index=1'}
    ]}};
  });
  const page=await app.open();
  await page.locator('#modeSel').selectOption('scene');
  await page.locator('#fileInput').setInputFiles({name:'place.png',mimeType:'image/png',buffer:Buffer.from([1])});
  await page.locator('#refChips img').waitFor();
  await page.locator('#messageInput').fill('候车室');
  await page.locator('#sendBtn').click();
  await page.getByText(/成品 1672×941 px · 预计 5 次生图/).waitFor();
  await page.getByText('场景底图.png（场景参考）',{exact:true}).waitFor();
  await page.locator('#confirmPlan').click();
  await page.getByText('查看独立机位',{exact:true}).click();
  assert.match(await page.getByRole('link',{name:'下载场景 ZIP'}).getAttribute('href'),/\/api\/scene-export\?id=scene-original&chatId=/);
  await page.getByRole('button',{name:'重拍机位 1'}).click();
  await page.waitForFunction(()=>current.messages.at(-1)?.jobId==='scene-redo');
  const request=app.requests.filter(row=>row.file==='/api/generate').at(-1).body;
  assert.equal(request.rerenderOf,'scene-original');
  assert.equal(request.sceneFrame,1);
  assert.equal(request.references,undefined);
});
