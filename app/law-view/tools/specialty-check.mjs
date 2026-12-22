import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';
import {readFile, writeFile, mkdir, mkdtemp} from 'node:fs/promises';
import {resolve, join, sep, extname} from 'node:path';
import {spawn} from 'node:child_process';
import {setTimeout as delay} from 'node:timers/promises';

// 使用与现有浏览器验收相同的本机 Playwright Core / Edge，模拟桌面工作区 IPC。
const root=resolve(process.argv[2]||'.'),dist=join(root,'dist');
const {chromium}=createRequire(resolve(process.argv[3]||join(root,'package.json')))('playwright-core');
const output=resolve(process.argv[4]||join(root,'../../.work/app/dynamic-review-browser'));
await mkdir(output,{recursive:true});
const profile=await mkdtemp(join(output,'edge-'));
const contentTypes={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.json':'application/json','.wasm':'application/wasm'};
const server=createServer(async(req,res)=>{
  const path=resolve(dist,'.'+new URL(req.url,'http://localhost').pathname.replace(/^\/$/,'/index.html'));
  if(!path.startsWith(dist+sep))return res.writeHead(403).end();
  try{const bytes=await readFile(path);res.writeHead(200,{'Content-Type':contentTypes[extname(path)]||'application/octet-stream'});res.end(bytes);}
  catch{res.writeHead(404).end();}
});
await new Promise(done=>server.listen(0,'127.0.0.1',done));
const edge=spawn(process.env.BROWSER_EXECUTABLE||'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  ['--headless=new','--disable-gpu','--disable-breakpad','--disable-crashpad','--no-first-run','--disable-background-networking','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{windowsHide:true,stdio:'ignore'});
let browser;
try{
  let port;for(let i=0;i<100&&!port;i++){port=await readFile(join(profile,'DevToolsActivePort'),'utf8').then(v=>Number(v.split('\n')[0]),()=>null);if(!port)await delay(100);}
  assert.ok(port,'Edge 调试端口');browser=await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  const page=browser.contexts()[0].pages()[0],errors=[];
  page.on('pageerror',error=>errors.push(error.message));await page.setViewportSize({width:1280,height:900});
  const bytes=Array.from(await readFile(join(root,'public/fixtures/claim.docx')));
  await page.addInitScript(bytes=>{
    sessionStorage.setItem('hengye.react.session.v1',JSON.stringify({mode:'offline'}));
    const hash='a'.repeat(64),materialId='contract';let revision=1;
    const wrap=result=>JSON.stringify({result});
    let snapshot={schemaVersion:1,id:'dynamic-case',name:'合成专项核验案卷',title:'合成专项核验案卷',type:'待识别',side:'原告',stage:'民事一审',demo:false,
      documents:[{id:'draft',title:'民事起诉状.docx',file:{name:'民事起诉状.docx',hash,size:bytes.length,type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'},items:[]}],
      materials:[{id:materialId,name:'买卖合同.docx',title:'买卖合同',type:'evidence',pages:[]}],history:[]};
    const lines=[['number','买卖合同编号：S1','identifier','S1'],['buyer','买方：合成甲','subject','合成甲'],['cutoff','核算截止日：2025-03-01','date','2025-03-01'],['balance','货款余额：70元','amount','70元']];
    const checks=lines.map(([id,statement,field,value],index)=>({candidate_id:id,kind:'原文核验',issue:'货款争点',statement,anchors:[{start:index*60,end:index*60+statement.length,quote:statement}],suggested_kinds:['买卖合同'],amounts:[],dates:[],identifiers:[],currencies:[],rates:[],factCandidates:{[field]:[value]},sources:[]}));
    const upstream={sourceKey:'dynamic-source',case:{type:'待识别',side:'原告'},suggestedCase:{type:'买卖合同纠纷',plaintiff:'合成甲',defendant:'合成乙'},stage:'first_instance',suggestedStage:'first_instance',documentType:'民事起诉状',suggestedTemplate:'sale',dates:[],caseNumbers:[],
      caseDetailsCandidates:{caseNumber:[{blockId:'head',value:'（2025）京0101民初1号',quote:'案号：（2025）京0101民初1号'}],parties:[{role:'原告',name:'合成甲',quote:'原告：合成甲'}]},
      materials:[{id:materialId,name:'买卖合同',kind:'买卖合同',fields:{matter:'S1'},quote:'买卖合同编号：S1',numbers:[],metadataCandidates:{evidenceNo:[{value:'3',quote:'证据编号：3',materialId}],proofPurpose:[{value:'合同关系',quote:'证明目的：合同关系',materialId}]}}],
      materialTypes:['未分类','买卖合同','银行回单'], checks,procedureSources:[],specialtyOptions:[{kind:'sale_balance',label:'货款余额复算',template:'sale',fields:['number','buyer','cutoff']},{kind:'loan_interest',label:'借款利息复算',template:'loan',fields:['number','borrower','cutoff']},{kind:'appeal_comparison',label:'原审判项对照',stage:'second_instance'},{kind:'rule_applicability',label:'法条适用'}],
      specialtyCandidates:[{id:'sale-balance',kind:'sale_balance',checkId:'balance',label:'货款余额复算',quote:'货款余额：70元'}]};
    window.savedSpecialty=()=>snapshot.documents[0].reviewContext;
    window.startedReview=0;
    window.__TAURI__={core:{invoke:async(command,input)=>{
      if(command==='prepare_model_assets')return;
      if(command==='read_workspace_blob')return bytes;
      const request=JSON.parse(input.payload);
      switch(request.op){
        case 'listWorkspaceCases':return wrap([snapshot.id]);
        case 'loadWorkspaceCase':return wrap({revision,snapshot});
        case 'saveDocumentProjection':snapshot=request.snapshot;revision++;return wrap(revision);
        case 'getEvidencePreparation':{
          const confirmed=snapshot.documents[0].reviewContext;
          const specialtyStatus=Object.entries(confirmed?.specialties||{}).map(([id,row])=>({id,kind:row.kind,label:'货款余额复算',checkId:row.checkId,state:row.approved?'BOUND':'NEEDS_APPROVAL'}));
          return wrap({ready:true,indexReady:true,revision:request.revision,documentId:request.review.documentId,index:{files:1,fragments:2},document:{blocks:4,units:4,candidates:4,details:[],upstream:{...upstream,specialtyStatus,approvedChecks:Object.keys(confirmed?.checks||{})}}});}
        case 'startEvidenceReview':window.startedReview++;return wrap({jobId:'job-1'});
        case 'readEvidenceReview':{
          const [id,configuration]=Object.entries(snapshot.documents[0].reviewContext.specialties)[0];
          return wrap({done:true,result:{document:{sha256:hash},scope:{case_id:snapshot.id,snapshot_id:`app-${revision}`},summary:{complete:true},history_run_id:'synthetic-receipt',
            specialty_configuration:[{id,kind:configuration.kind,checkId:configuration.checkId,state:'BOUND',label:'货款余额复算'}],
            case_review:{calculations:[{calculation_id:id,kind:'sale_balance',status:'CONTRADICTED',calculated:'60.00',asserted:'70.00'}]},
            items:[{fragment_id:'balance',text:'货款余额：70元',result:{conclusion:{status:'REVIEW_REQUIRED'},evidence:{claims:[]}}}]}});}
        case 'cancelEvidenceReview':return wrap(true);
        default:throw Error('Unexpected workspace request '+request.op);
      }
    }}};
  },bytes);
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  await page.getByRole('button',{name:'新建案件',exact:true}).click();
  const create=page.locator('.case-form');await create.getByLabel('案件名称',{exact:true}).fill('合成建案验收');
  assert.equal(await create.getByLabel('案由（选填）').inputValue(),'');
  assert.deepEqual(await create.getByRole('group',{name:'材料分类'}).getByRole('button').allTextContents(),['待核文书','证据材料']);
  assert.equal(await create.getByRole('button',{name:'创建案件',exact:true}).isEnabled(),true);
  await create.getByRole('button',{name:'取消'}).click();
  await page.locator('.case-row').filter({hasText:'合成专项核验案卷'}).click();
  await page.locator('.review-setup').getByRole('heading',{name:'核验信息确认'}).waitFor();
  assert.equal(await page.getByLabel('案由',{exact:true}).inputValue(),'买卖合同纠纷');
  assert.equal(await page.getByLabel('本案案号',{exact:true}).inputValue(),'（2025）京0101民初1号');
  const specialty=page.getByLabel('选择专项',{exact:true});
  assert.ok(await specialty.locator('option[value="sale_balance"]').count());
  await page.getByLabel('案由专项模板').selectOption('loan');
  assert.equal(await specialty.locator('option[value="sale_balance"]').count(),0);
  assert.equal(await specialty.locator('option[value="loan_interest"]').count(),1);
  await page.getByLabel('核验阶段').selectOption('second_instance');
  assert.equal(await specialty.locator('option[value="appeal_comparison"]').count(),1);
  await page.getByLabel('核验阶段').selectOption('first_instance');await page.getByLabel('案由专项模板').selectOption('sale');
  await page.getByText('确认材料类型及来源范围（1）',{exact:true}).click();
  const material=page.locator('.review-setup-row').filter({hasText:'买卖合同 · 买卖合同'});await material.locator(':scope > summary').click();
  assert.equal(await material.getByLabel('证据编号（选填）').inputValue(),'3');
  assert.equal(await material.getByLabel('证明目的（选填）').inputValue(),'合同关系');
  await page.getByText('评审专项检查项（0 项已选，4 项候选）',{exact:true}).click();
  for(const text of ['买卖合同编号：S1','买方：合成甲','核算截止日：2025-03-01','货款余额：70元']){
    const row=page.locator('.review-setup-row').filter({has:page.locator('blockquote').filter({hasText:text})});
    await row.locator(':scope > summary').click();await row.getByLabel('批准此检查项及必要来源要求').check();
    const field={'买卖合同编号：S1':['交易或合同编号','S1'],'买方：合成甲':['事实主体','合成甲'],'核算截止日：2025-03-01':['事实日期','2025-03-01'],'货款余额：70元':['金额','70元']}[text];
    await row.getByLabel(field[0],{exact:true}).fill(field[1]);
  }
  await specialty.selectOption('sale_balance');await page.getByRole('button',{name:'添加专项'}).click();
  const card=page.locator('.specialty-card');assert.equal(await card.getByLabel('专项目标检查项').inputValue(),'balance');
  for(const [label,checkId,field] of [['合同或借款编号','number','identifier'],['买方','buyer','subject'],['核算或计息截止日','cutoff','date']]){
    await card.getByLabel(label,{exact:true}).selectOption(JSON.stringify({checkId,field}));
  }
  await card.getByLabel('参与复算的必要检查项').selectOption(['number','buyer','cutoff']);
  await card.getByLabel('确认该计算方法和人民币币种').check();
  await page.screenshot({path:join(output,'dynamic-specialty-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});await card.scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));await page.screenshot({path:join(output,'dynamic-specialty-narrow.png')});
  await page.setViewportSize({width:1280,height:900});await card.getByLabel('确认提交该专项，缺失条件仍待补充').check();await page.getByRole('button',{name:/确认并继续核验|保存核验信息并更新准备/}).click();
  await page.waitForFunction(()=>window.savedSpecialty()?.confirmed===true);
  const saved=await page.evaluate(()=>window.savedSpecialty());
  assert.equal(saved.template,'sale');assert.equal(saved.caseDetails.caseNumber,'（2025）京0101民初1号');assert.equal(saved.materials.contract.evidenceNo,'3');
  const config=Object.values(saved.specialties)[0];assert.equal(config.approved,true);assert.deepEqual(config.factRefs.buyer,{checkId:'buyer',field:'subject'});assert.equal(config.rule.currency,'CNY');
  await writeFile(join(output,'review-context.json'),JSON.stringify(saved,null,2));
  await page.waitForFunction(()=>window.startedReview>0||document.body.innerText.includes('核验信息已确认'));
  if(!await page.evaluate(()=>window.startedReview)){
    await page.getByRole('button',{name:'核验信息',exact:true}).click();
    await page.getByText('货款余额复算 · 配置已绑定，等待实际核验',{exact:true}).waitFor();
    await page.getByRole('button',{name:'继续核验',exact:true}).click();
    await page.waitForFunction(()=>window.startedReview===1);
  }
  assert.ok(await page.evaluate(()=>window.startedReview<=1));
  await page.getByRole('button',{name:'进入核验工作台'}).click();
  await page.getByRole('button',{name:'查看报告'}).click();
  const report=page.locator('.scope-report').filter({has:page.getByRole('heading',{name:'专项配置及实际核验结果'})});
  await report.getByText('当前配置已绑定',{exact:true}).waitFor();
  await report.getByText('实际核验结果 · 存在矛盾',{exact:true}).waitFor();
  await report.getByText('复算结果 60.00 · 文书填写 70.00',{exact:true}).waitFor();
  await page.locator('.report-heading').getByText(/买卖合同纠纷/).waitFor();
  await page.locator('.scope-grid > div').filter({has:page.getByText('金额复算',{exact:true})}).getByText('1 项存在矛盾',{exact:true}).waitFor();
  await page.screenshot({path:join(output,'dynamic-specialty-report.png'),fullPage:true});
  assert.deepEqual(errors,[]);console.log('PASS 案件入口、动态模板、候选预填、审批字段保存、准备、回执报告及窄屏');
}finally{await browser?.close().catch(()=>{});if(edge.exitCode===null)edge.kill();server.close();}
