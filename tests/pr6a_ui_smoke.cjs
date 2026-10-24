// Deterministic UI acceptance; explicit fixtures, no live model or cluster.
const {chromium}=require('playwright');
const http=require('http'), fs=require('fs'), path=require('path'), assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const id='566d0df5-9433-403e-bf9d-522b87708834', sessionId='70d0a663-958b-4967-a438-c4c81b1fad48';
let state='CONTEXT_READY', generation=1, revision=1, turns=0, mode='manual', payloads=[];
let messages=[];
function order(){return {id,status:state,automation_mode:'auto_triage',control_mode:mode,control_revision:revision,mode_source:'event',
priority:100,attempt_count:0,auto_retry_count:0,analysis_generation:generation,created_at:'2026-10-24T00:00:00Z',updated_at:'2026-10-24T00:00:00Z',
allowed_actions:state==='CONTEXT_READY'?['analyze','refresh-context','cancel']:['reanalyze','refresh-context','cancel'],
context:{version:1,payload:{},evidence:[],errors:[]},analysis_request:turns?{status:'CONFIRMED',agent_session_id:sessionId}:null,root_cause_events:[],audit_events:[],command_plans:[]};}
(async()=>{
const server=http.createServer((req,res)=>{const relative=new URL(req.url,'http://local').pathname;const file=path.join(root,'k8sAgentUI/dist',relative==='/'?'index.html':relative);res.setHeader('Content-Type',file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html');try{res.end(fs.readFileSync(file));}catch{res.writeHead(404).end();}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));let browser;
try{
 browser=await chromium.launch({channel:'chrome',headless:true});
 const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];
 page.on('pageerror',e=>errors.push(String(e)));
 await page.route('**/api/**',async route=>{const req=route.request(),url=new URL(req.url());let result;
  if(url.pathname.endsWith('/auth/me'))result={user_id:'ui-test',roles:['viewer','operator','admin'],mode:'development',csrf_token:''};
  else if(url.pathname.endsWith('/control')){const data=req.postDataJSON();mode=data.control_mode;revision++;result=order();}
  else if(url.pathname.endsWith('/analyze')||url.pathname.endsWith('/session/messages')){
   const data=req.postDataJSON();payloads.push(data);turns++;state='DIAGNOSED';
   if(data.kind==='plan')generation++;
   messages.push({role:'user',content:data.message,sequence:messages.length+1,created_at:'2026-10-24T00:00:00Z'},
    {role:'assistant',content:turns===1?'首轮分析：证据已注入。这是 UI 测试回复，不是真实模型。':'补充分析：等待人工选择草案。<script>window.injected=true</script>',sequence:messages.length+2,created_at:'2026-10-24T00:00:00Z'});
   result={run_id:data.request_id,task_type:data.kind==='plan'?'diagnose_and_plan':'discussion',status:'PENDING'};
  }else if(url.pathname.endsWith('/work-order-sessions'))result={items:[order()],total:1};
  else if(url.pathname.endsWith('/search'))result={items:[order()],total:1,page:1,page_size:12};
  else if(url.pathname.endsWith('/session'))result={work_order_id:id,agent_session_id:sessionId,messages,runs:[],command_plans:[]};
  else result=order();
  await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(result)});
 });
 await page.goto(`http://127.0.0.1:${server.address().port}/#/chat/work-orders/${id}`);
 await page.getByRole('button',{name:'开始分析并生成首版草案',exact:true}).click();
 await page.getByText('首轮分析：证据已注入。这是 UI 测试回复，不是真实模型。',{exact:true}).waitFor();
 const input=page.locator('.order-conversation textarea');
 await input.fill('请解释证据');await page.getByRole('button',{name:'发送',exact:true}).click();
 await page.getByText(/补充分析：等待人工选择草案/).first().waitFor();
 assert.equal(payloads[1].kind,'auto');assert.notEqual(payloads[0].request_id,payloads[1].request_id);
 await input.fill('增加副本的方案');await page.getByRole('button',{name:'按当前要求生成新版草案',exact:true}).click();
 await page.waitForFunction(()=>!document.querySelector('.order-conversation textarea')?.value);
 assert.equal(payloads[2].kind,'plan');assert.equal(await page.evaluate(()=>window.injected),undefined);
 await page.getByRole('button',{name:'模式与接管',exact:true}).click();
 await page.getByLabel('当前控制权').selectOption('automatic');
 await page.getByLabel('原因',{exact:true}).fill('恢复自动');
 await page.getByRole('button',{name:'保存模式',exact:true}).click();
 await page.getByText('自动处理',{exact:true}).waitFor();
 const desktopButton=await page.getByRole('button',{name:'发送',exact:true}).boundingBox();assert(desktopButton.y+desktopButton.height<=1000,'desktop composer clipped');
 await page.screenshot({path:path.join(root,'docs/images/pr6a-session.png')});
 await page.reload();await page.getByText('首轮分析：证据已注入。这是 UI 测试回复，不是真实模型。',{exact:true}).waitFor();
 await page.setViewportSize({width:390,height:844});
 const size=await page.evaluate(()=>[document.documentElement.scrollWidth,innerWidth]);assert(size[0]<=size[1]+1,`overflow ${size}`);
 const mobileButton=await page.getByRole('button',{name:'发送',exact:true}).boundingBox();assert(mobileButton.y+mobileButton.height<=844,'mobile composer clipped');
 await page.screenshot({path:path.join(root,'docs/images/pr6a-session-mobile.png')});
 assert.deepEqual(errors,[]);console.log(JSON.stringify({result:'ok',turns:payloads.length,desktop:true,mobile:true,persisted_reload:true,errors}));
}finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
