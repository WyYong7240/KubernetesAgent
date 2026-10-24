// Real backend authentication; launch through pr7_process_smoke.py --browser.
const {chromium}=require('playwright');
const http=require('node:http'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
 const server=http.createServer((req,res)=>{
  const url=new URL(req.url,'http://local');
  if(url.pathname.startsWith('/api/')){
   const port=url.pathname==='/api/chat'?process.env.PR7_AGENT_PORT:process.env.PR7_CONTROL_PORT;
   const upstream=http.request({hostname:'127.0.0.1',port,path:req.url,method:req.method,headers:req.headers},response=>{
    res.writeHead(response.statusCode,response.headers);response.pipe(res);
   });upstream.on('error',()=>res.writeHead(502).end());req.pipe(upstream);return;
  }
  const file=path.join(root,'k8sAgentUI/dist',url.pathname==='/'?'index.html':url.pathname);
  res.setHeader('Content-Type',file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html');
  try{res.end(fs.readFileSync(file));}catch{res.writeHead(404).end();}
 });
 await new Promise(resolve=>server.listen(Number(process.env.PR7_UI_PORT),'127.0.0.1',resolve));
 let browser;
 try{
  browser=await chromium.launch({channel:'chrome',headless:true});
  const context=await browser.newContext({viewport:{width:1440,height:1000}});
  const page=await context.newPage(),errors=[];
  page.on('pageerror',e=>errors.push(String(e)));
  await page.goto(`http://127.0.0.1:${process.env.PR7_UI_PORT}/`);
  await page.getByRole('heading',{name:'登录工作空间'}).waitFor();
  await page.getByLabel('密码',{exact:true}).fill('incorrect');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  await page.getByText('账号或密码不正确。',{exact:true}).waitFor();
  assert.equal(await page.getByLabel('密码',{exact:true}).inputValue(),'');
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.screenshot({path:path.join(root,'docs/images/pr7-login-mobile.png')});
  await page.setViewportSize({width:1440,height:1000});
  await page.getByLabel('密码',{exact:true}).fill(process.env.PR7_PASSWORD);
  await page.getByRole('button',{name:'登录',exact:true}).click();
  await page.locator('.console-shell').waitFor();
  await page.reload();await page.locator('.console-shell').waitFor();
  const peer=await page.context().newPage();
  await peer.goto(`http://127.0.0.1:${process.env.PR7_UI_PORT}/`);
  await peer.locator('.console-shell').waitFor();
  await page.getByRole('link',{name:'Agent 对话'}).click();
  await page.getByPlaceholder('描述你的问题，或粘贴日志片段…').fill('PR7 测试消息');
  await page.getByRole('button',{name:'发送消息',exact:true}).click();
  await page.getByText('PR7 浏览器测试回复：真实认证，Chat 使用明确测试替身。',{exact:true}).waitFor();
  await page.screenshot({path:path.join(root,'docs/images/pr7-session.png')});
  const storage=await page.evaluate(()=>JSON.stringify({...localStorage}));
  assert(!storage.includes(process.env.PR7_PASSWORD));
  assert(!storage.includes('csrf_token'));
  await page.evaluate(()=>localStorage.setItem('k8s_agent_chat_history',JSON.stringify({'legacy-private':[{role:'user',content:'归属确认后导入的旧会话'}]})));
  await page.getByRole('button',{name:'打开对话设置',exact:true}).click();
  page.once('dialog',dialog=>dialog.accept());
  await page.getByRole('button',{name:'导入此浏览器的旧会话',exact:true}).click();
  await page.getByText('已导入 1 个旧会话；未覆盖现有记录。',{exact:true}).waitFor();
  await page.waitForFunction(()=>JSON.parse(localStorage.getItem('k8s_agent_chat_history:local-owner')||'{}')['legacy-private']);
  assert(await page.evaluate(()=>!!JSON.parse(localStorage.getItem('k8s_agent_chat_history'))['legacy-private']));
  await page.getByRole('button',{name:'关闭对话设置',exact:true}).click();
  await page.getByRole('button',{name:'退出登录',exact:true}).click();
  await page.getByRole('heading',{name:'登录工作空间'}).waitFor();
  assert.equal(await page.locator('.console-shell').count(),0);
  await peer.getByRole('heading',{name:'登录工作空间'}).waitFor();
  assert.equal(await peer.locator('.console-shell').count(),0);
  // Reload keeps the logged-out state; the browser no longer shows local Chat.
  await page.reload();await page.getByRole('heading',{name:'登录工作空间'}).waitFor();
  await page.screenshot({path:path.join(root,'docs/images/pr7-login.png')});
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({result:'ok',real_login:true,reload:true,real_chat_auth:true,logout:true,cross_tab_logout:true,legacy_import:true,desktop:true,mobile:true,page_errors:errors}));
 }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
