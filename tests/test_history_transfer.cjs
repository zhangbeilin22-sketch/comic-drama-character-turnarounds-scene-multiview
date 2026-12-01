const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {test} = require('node:test');
const {chromium} = require('playwright');

test('exports drafts and imports them across browser ports without overwriting local chats', {timeout:15000}, async t => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
  t.after(() => browser.close());
  const context = await browser.newContext({acceptDownloads:true});
  const root = path.resolve(__dirname, '..');
  const style = [{id:'realistic', label:'写实', description:''}];
  await context.route('**/*', async route => {
    const {pathname} = new URL(route.request().url());
    if (pathname === '/api/state') return route.fulfill({json:{
      studioVersion:3, maxReferences:16, styles:style, sceneStyles:style, freeStyles:style,
      providers:[{id:'comfyui',kind:'comfyui',label:'ComfyUI',models:[]}], skill:{loaded:true},
      defaults:{provider:'comfyui',character_local_model:'qwen',scene_local_model:'qwen',free_local_model:'qwen',
        minimax_h3:{aspect_ratio:'square',megapixels:1,multiple:32,expand_prompt:false}},
      minimaxH3:{defaultModel:'qwen',id:'h3',models:{},editModels:{},sampling:{},multiples:[32],
        aspectRatios:{square:[1,1]},megapixels:{min:.1,max:16,step:.01}}
    }});
    if (pathname === '/api/comfy-status') return route.fulfill({json:{running:false}});
    if (pathname === '/api/window') return route.fulfill({contentType:'text/event-stream',body:': open\n\n'});
    if (pathname === '/' || pathname.startsWith('/web/')) return route.fulfill({
      path:path.join(root, pathname === '/' ? 'index.html' : pathname.slice(1))
    });
    return route.fulfill({status:404,body:''});
  });
  const open = async port => {
    const page = await context.newPage();
    await page.goto('http://127.0.0.1:'+port);
    await page.waitForFunction(() => !document.querySelector('#modeSel').disabled);
    await page.locator('.parameters summary').first().click();
    return page;
  };
  const oldWindow = await open(18766);
  await oldWindow.locator('#messageInput').fill('原端口的人物草稿');
  await oldWindow.evaluate(() => repository.queue);
  const downloadPromise = oldWindow.waitForEvent('download');
  await oldWindow.locator('#exportChats').click();
  const download = await downloadPromise;
  const buffer = await fs.readFile(await download.path());
  const backup = JSON.parse(buffer);
  const source = backup.chats.find(chat => chat.draft.messageInput === '原端口的人物草稿');
  assert.ok(source);
  const next = await open(8766);
  await next.locator('#messageInput').fill('新端口的草稿');
  await next.evaluate(() => repository.queue);
  const upload = next.locator('#importChats+input');
  const transfer = async () => {
    await upload.setInputFiles({name:'backup.json',mimeType:'application/json',buffer});
    await next.waitForFunction(async id => (await repository.list()).filter(row => row.id === id).length === 1, source.id);
  };
  await transfer();
  await transfer();
  const chats = await next.evaluate(() => repository.list());
  assert.equal(chats.length, 2);
  assert.ok(chats.some(chat => chat.draft.messageInput === '新端口的草稿'));
  assert.equal(chats.find(chat => chat.id === source.id).draft.messageInput, '原端口的人物草稿');
});
