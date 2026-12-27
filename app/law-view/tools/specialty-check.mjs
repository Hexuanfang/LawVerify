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
const contentTypes={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.json':'application/json','.wasm':'application/wasm','.svg':'image/svg+xml'};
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
    const hash='a'.repeat(64),materialId='contract';let revision=Number(sessionStorage.getItem('synthetic-revision')||1);
    const wrap=result=>JSON.stringify({result});
    let snapshot=JSON.parse(sessionStorage.getItem('synthetic-snapshot')||'null')||{schemaVersion:1,id:'dynamic-case',name:'合成专项核验案卷',title:'合成专项核验案卷',type:'待识别',side:'待确认',stage:'民事一审',demo:false,
      documents:[{id:'draft',title:'民事起诉状.docx',file:{name:'民事起诉状.docx',hash,size:bytes.length,type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'},items:[]},{id:'second',title:'代理意见.docx',file:{name:'代理意见.docx',hash,size:bytes.length,type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'},items:[]}],
      materials:[{id:materialId,name:'买卖合同.docx',title:'买卖合同',type:'evidence',pages:[],parsedText:'合成合同',requiresManualInput:true}],history:[]};
    const lines=[['number','供货验收单记载，被告实收工业循环泵两台。','subject','被告'],['buyer','买方：合成甲','subject','合成甲'],['cutoff','核算截止日：2025-03-01','date','2025-03-01'],['balance','货款余额：70元','amount','70元']];
    const checks=lines.map(([id,statement,field,value],index)=>({candidate_id:id,kind:'原文核验',issue:'货款争点',statement,anchors:[{start:index*60,end:index*60+statement.length,quote:statement}],suggested_kinds:['买卖合同'],amounts:[],dates:[],identifiers:[],currencies:[],rates:[],factCandidates:{[field]:[value]},sources:[]}));
    const upstream={sourceKey:'dynamic-source',case:{type:'待识别',side:'待确认'},suggestedCase:{type:'买卖合同纠纷',plaintiff:'合成甲',defendant:'合成乙'},stage:'first_instance',suggestedStage:'first_instance',documentType:'民事起诉状',suggestedTemplate:'sale',dates:[],caseNumbers:[],
      caseDetailsCandidates:{caseNumber:[{blockId:'head',value:'（2025）京0101民初1号',quote:'案号：（2025）京0101民初1号'}],parties:[{role:'原告',name:'合成甲',quote:'原告：合成甲'}]},
      materials:[{id:materialId,name:'买卖合同',kind:'买卖合同',fields:{matter:'S1'},quote:'买卖合同编号：S1',numbers:[],metadataCandidates:{evidenceNo:[{value:'3',quote:'证据编号：3',materialId}],proofPurpose:[{value:'合同关系',quote:'证明目的：合同关系',materialId}]}}],
      materialTypes:['未分类','买卖合同','银行回单'], checks,procedureSources:[],specialtyOptions:[{kind:'sale_balance',label:'货款余额复算',template:'sale',fields:['number','buyer','cutoff']},{kind:'loan_interest',label:'借款利息复算',template:'loan',fields:['number','borrower','cutoff']},{kind:'appeal_comparison',label:'原审判项对照',stage:'second_instance'},{kind:'rule_applicability',label:'法条适用'}],
      specialtyCandidates:[{id:'sale-balance',kind:'sale_balance',checkId:'balance',label:'货款余额复算',quote:'货款余额：70元'}]};
    window.savedSpecialty=()=>snapshot.documents[0].reviewContext;
    const savedList=key=>JSON.parse(sessionStorage.getItem(key)||'[]');
    const append=(key,list,value)=>{list.push(value);sessionStorage.setItem(key,JSON.stringify(list));};
    window.preparedDocuments=savedList('synthetic-prepared');window.reviewedDocuments=savedList('synthetic-reviewed');window.reviewStarts=savedList('synthetic-review-starts');window.startedReview=window.reviewedDocuments.length;
    const bindingReady=new Set(savedList('synthetic-binding-ready'));let secondBindingFailure=!sessionStorage.getItem('synthetic-second-failed'),job=null,initialPlanAttempts=Number(sessionStorage.getItem('synthetic-initial-attempts')||0),initialPlanReady=Boolean(sessionStorage.getItem('synthetic-initial-ready'));const blobs=new Map([[hash,bytes]]);window.parsedMaterials=0;window.exportedWords=[];
    const drafts=JSON.parse(sessionStorage.getItem('synthetic-approval-drafts')||'{}');window.savedApprovalDrafts=()=>drafts;
    function startJob(kind,request){const number=Number(sessionStorage.getItem('synthetic-job-number')||0)+1;sessionStorage.setItem('synthetic-job-number',number);const identity={caseId:request.caseId,revision:request.revision,documentId:request.review.documentId,hash:request.review.hash,kind:kind==='review'?'review':'preparation',stage:request.review.stage,allowOnline:request.review.allowOnline,forceFull:request.review.forceFull,claimSelection:request.review.claimSelection??null,retryDecomposition:request.review.retryDecomposition??false,runId:`run-${number}`};job={kind,request,polls:0,identity,jobId:`job-${number}`};return wrap({jobId:job.jobId,identity});}
    const planBinding={documentVersion:hash,indexGeneration:'index-1',planDigest:'plan-1'};
    const preparationResult=request=>{const confirmed=snapshot.documents.find(doc=>doc.id===request.review.documentId)?.reviewContext;return {ready:true,indexReady:true,revision:request.revision,documentId:request.review.documentId,index:{files:1,fragments:2},document:{blocks:4,units:4,candidates:4,details:[],upstream:{...upstream,...(request.review.documentId==='draft'&&confirmed?.confirmed?{decomposition:{planBinding,stages:{D5:'PARTIAL'},unresolvedCount:3,mappedCount:3}}:{}),approvedChecks:Object.keys(confirmed?.checks||{})}}};};
    window.__TAURI__={core:{invoke:async(command,input)=>{
      if(command==='prepare_model_assets')return;
      if(command==='save_word'){window.exportedWords.push({name:input.fileName,size:input.buffer.length});return '合成验收输出/'+input.fileName;}
      if(command==='read_workspace_blob')return blobs.get(input.hash)||bytes;
      if(command==='store_workspace_blob'){const data=Array.from(input);const key=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new Uint8Array(data))),value=>value.toString(16).padStart(2,'0')).join('');blobs.set(key,data);return wrap(key);}
      if(command==='process_docling_file'){await new Promise(resolve=>setTimeout(resolve,800));window.parsedMaterials++;return wrap({segments:[{id:'parsed',text:'合成证据文本',locator:{page:1}}],coverage:{pageCount:1},unparsedRegions:[],requiresManualInput:false});}
      const request=JSON.parse(input.payload);
      switch(request.op){
        case 'listWorkspaceCases':return wrap([snapshot.id]);
        case 'getEvidenceTaskAudit':return wrap({runId:request.review.runId,state:'completed'});
        case 'getEvidenceReview':return wrap({decisions:[],decisionConflicts:[],receipt:{}});
        case 'loadWorkspaceCase':return wrap({revision,snapshot});
        case 'saveDocumentProjection':snapshot=request.snapshot;revision++;sessionStorage.setItem('synthetic-snapshot',JSON.stringify(snapshot));sessionStorage.setItem('synthetic-revision',String(revision));return wrap(revision);
        case 'loadClaimApprovalDraft':return wrap(drafts[request.documentId]||null);
        case 'saveClaimApprovalDraft':drafts[request.documentId]=request.draft;sessionStorage.setItem('synthetic-approval-drafts',JSON.stringify(drafts));return wrap(true);
        case 'getClaimDecompositionPage':{
          if(request.claimPage.kind==='unresolved')return wrap({planBinding,offset:0,total:3,rows:[],unresolvedRangeCount:1});
          const rows=checks.map((row,index)=>({check_id:row.candidate_id,statement:row.statement,binding:'b'.repeat(64),element_type:'E-FACT',anchors:row.anchors.map(anchor=>({...anchor,origin:'WORKING_DOCUMENT',block_id:`b${index+1}`})),state:index===0?'UNRESOLVED':'VERIFIED',originalScope:index===0,fragmentId:index===0?null:`b${index+1}`,candidate:index===0?null:{...row,claim:{binding:'b'.repeat(64)}}}));
          const first=rows[0],punctuation={...first,check_id:'number-punct',element_type:'E-EVID',statement:first.statement.slice(0,-1),anchors:first.anchors.map(anchor=>({...anchor,end:anchor.end-1,quote:anchor.quote.slice(0,-1)}))};
          rows.splice(1,0,punctuation);
          return wrap({planBinding,offset:request.claimPage.offset,total:rows.length,rows:rows.slice(request.claimPage.offset,request.claimPage.offset+request.claimPage.limit),unresolvedRangeCount:1});}
        case 'getEvidencePreparation':{
          const confirmed=snapshot.documents.find(doc=>doc.id===request.review.documentId)?.reviewContext;
          const result=preparationResult(request);
          if(request.review.documentId==='draft'&&!confirmed?.confirmed&&!initialPlanReady)return wrap({...result,ready:false});
          return wrap(confirmed?.confirmed&&confirmed.claimConfirmationPending===false&&!bindingReady.has(request.review.documentId)?{...result,ready:false}:result);}
        case 'startEvidencePreparation':{
          const confirmed=snapshot.documents.find(doc=>doc.id===request.review.documentId)?.reviewContext;
          if(request.review.documentId==='draft'&&!confirmed?.confirmed&&!initialPlanReady){initialPlanAttempts++;sessionStorage.setItem('synthetic-initial-attempts',String(initialPlanAttempts));return startJob('initial',request);}
          append('synthetic-prepared',window.preparedDocuments,request.review.documentId);return startJob('preparation',request);}
        case 'startEvidenceReview':{
          window.startedReview++;append('synthetic-reviewed',window.reviewedDocuments,request.review.documentId);
          const response=startJob('review',request);append('synthetic-review-starts',window.reviewStarts,{runId:job.identity.runId,resumeRunId:request.review.resumeRunId||null,documentId:request.review.documentId});return response;}
        case 'readEvidenceReview':{
          if(!job||job.jobId!==request.review.jobId)return JSON.stringify({error:'本机核验任务已失效，请重新核验。'});
          const jobReply=value=>wrap({...value,identity:job.identity});
          job.polls++;
          if(job.kind==='initial'){
            if(job.polls===1)return jobReply({done:false,progress:{version:1,phase:{stage:'paragraph_screening',done:0,total:75}}});
            if(initialPlanAttempts===1)return jobReply({done:true,error:'云端段落筛选连接中断，请继续核验重试未完成批次。'});
            initialPlanReady=true;sessionStorage.setItem('synthetic-initial-ready','1');return jobReply({done:true,result:preparationResult(job.request)});
          }
          if(job.kind==='preparation'){
            if(job.request.review.documentId==='second'&&secondBindingFailure&&job.polls===2){secondBindingFailure=false;sessionStorage.setItem('synthetic-second-failed','1');return jobReply({done:true,error:'合成测试：绑定任务已中断'});}
            if(job.polls<6)return jobReply({done:false,progress:{version:job.polls,phase:{stage:'decomposition_extract',done:job.polls,total:4}}});
            bindingReady.add(job.request.review.documentId);sessionStorage.setItem('synthetic-binding-ready',JSON.stringify([...bindingReady]));return jobReply({done:true,result:preparationResult(job.request)});
          }
          const draftAttempts=window.reviewedDocuments.filter(id=>id==='draft').length;
          if(job.request.review.documentId==='draft'&&draftAttempts===1&&job.polls===2)return jobReply({done:true,error:'合成测试：智能核验网络连接中断'});
          if(job.polls<(job.request.review.documentId==='draft'&&draftAttempts===2?20:3))return jobReply({done:false,progress:{version:job.polls,total:1,fragments:[],phase:{stage:'verification',done:0,total:1},activity:[]}});
          return jobReply({done:true,result:{document:{sha256:job.request.review.hash},scope:{case_id:snapshot.id,snapshot_id:`app-${job.request.revision}`,index_generation:'index-1'},summary:{complete:true},history_run_id:'synthetic-receipt',items:[{fragment_id:'balance',text:'供货验收单记载，被告实收工业循环泵两台。',result:{conclusion:{status:'REVIEW_REQUIRED'},evidence:{claims:[]}}}]}});}
        case 'cancelEvidenceReview':if(job?.jobId===request.review.jobId)job=null;return wrap(true);
        default:throw Error('Unexpected workspace request '+request.op);
      }
    }}};
  },bytes);
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  await page.locator('.case-open').filter({hasText:'合成专项核验案卷'}).click();
  await page.locator('.workbench-action .btn').first().click();
  await page.getByRole('heading',{name:'核验方案',exact:true}).waitFor();
  await page.getByText('处理未完成',{exact:true}).waitFor();
  for(const [width,height] of [[1920,1009],[1440,900],[760,900],[390,844]]){
    await page.setViewportSize({width,height});
    const heading=await page.locator('.settings-heading').boundingBox(),card=await page.locator('.settings-main .plan-card').boundingBox(),footer=await page.locator('.settings-actions').boundingBox();
    assert.ok(heading&&heading.y<250&&card&&card.width>(width>=1440?600:200),`异常方案页与正常方案采用相同页面布局 ${width}×${height}`);
    assert.ok(footer&&footer.y+footer.height<=height+1);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
    await page.screenshot({path:join(output,`plan-error-${width}.png`)});
  }
  await page.setViewportSize({width:1280,height:900});
  await page.getByRole('button',{name:'继续办理'}).click();
  await page.getByLabel('案由',{exact:true}).waitFor();
  assert.equal(await page.getByLabel('案由',{exact:true}).inputValue(),'买卖合同纠纷');
  assert.equal(await page.getByLabel('己方诉讼地位').inputValue(),'待确认');
  await page.getByLabel('案由',{exact:true}).selectOption('民间借贷纠纷');
  await page.getByLabel('案由',{exact:true}).selectOption('买卖合同纠纷');
  await page.getByLabel('程序阶段').selectOption('second_instance');
  await page.getByLabel('程序阶段').selectOption('first_instance');
  assert.deepEqual(await page.locator('.plan-summary .list-row b').allTextContents(),['当前工作稿','证据范围']);
  assert.match(await page.locator('.plan-summary').innerText(),/民事起诉状.docx · v1/);
  assert.match(await page.locator('.plan-summary').innerText(),/1 份 · 1 份待补录/);
  await page.locator('.plan-advanced > summary').click();
  const labels=['事实与证据','金额与期限','法条与案例'];
  assert.deepEqual(await page.locator('.plan-advanced .checkline').allTextContents(),labels);
  assert.equal(await page.locator('.plan-advanced input:checked').count(),3);
  await page.setViewportSize({width:1920,height:1009});
  await page.screenshot({path:join(output,'plan-default-1920.png')});
  const confirm=page.getByRole('button',{name:'确认方案，核对主张'});
  for(const label of labels)await page.getByLabel(label,{exact:true}).uncheck();
  assert.equal(await confirm.isDisabled(),true);
  await page.getByLabel('事实与证据',{exact:true}).check();
  await page.getByLabel('金额与期限',{exact:true}).check();
  assert.equal(await confirm.isEnabled(),true);
  assert.match(await page.locator('.plan-advanced summary').innerText(),/已选 2 项/);
  for(const [width,height] of [[1920,1009],[1440,900],[760,900],[390,844]]){
    await page.setViewportSize({width,height});
    const footer=await page.locator('.settings-actions').boundingBox(),button=await confirm.boundingBox();
    assert.ok(footer&&button&&footer.y+footer.height<=height+1&&button.y+button.height<=height+1,`方案页确认按钮完整可见 ${width}×${height}`);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
    await page.screenshot({path:join(output,`plan-${width}.png`)});
  }
  await page.setViewportSize({width:1440,height:900});
  await confirm.click();
  await page.waitForFunction(()=>window.savedSpecialty()?.confirmed===true);
  const saved=await page.evaluate(()=>window.savedSpecialty());
  assert.equal(saved.template,'sale');
  assert.equal(saved.case.side,'待确认');
  assert.deepEqual(saved.checkCategories,['facts','amounts']);
  assert.equal(saved.claimConfirmationPending,true);
  assert.equal(saved.caseDetails.caseNumber,'（2025）京0101民初1号');
  assert.equal(saved.materials.contract.evidenceNo,'3');
  await page.getByRole('heading',{name:'核对主张',exact:true}).waitFor();
  assert.equal(await page.getByText('本轮专项规则与参数',{exact:true}).count(),0);
  assert.equal(await page.getByText('专项检查配置',{exact:true}).count(),0);
  await page.getByRole('button',{name:'返回核验方案'}).click();
  await page.getByRole('button',{name:'继续核对主张'}).click();
  await page.getByRole('heading',{name:'核对主张',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.startedReview),0);
  const approveOne=async()=>{const decision=page.locator('.approval-footer .btn.primary');await decision.waitFor({state:'visible'});await page.waitForFunction(()=>!document.querySelector('.approval-footer .btn.primary')?.disabled);await decision.click();};
  await page.getByRole('button',{name:'批准并继续',exact:true}).waitFor();
  await page.getByText('独立复核尚未完成，批准后按原文及必要来源进行核验。',{exact:true}).waitFor();
  await page.getByText('4 项独立主张',{exact:true}).waitFor();
  await page.getByText(/1 处待解析范围/).waitFor();
  await page.screenshot({path:join(output,'unresolved-original-approval.png')});
  await approveOne();
  await page.waitForFunction(()=>Object.values(window.savedApprovalDrafts().draft?.entries||{}).filter(row=>row.decision==='approved').length===2);
  await page.evaluate(()=>{for(const key of Object.keys(localStorage))if(key.startsWith('lawverify.claim-approval.'))localStorage.removeItem(key);});
  await page.reload();
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  await page.locator('.case-open').filter({hasText:'合成专项核验案卷'}).click();
  await page.getByRole('button',{name:'继续批准主张'}).click();
  await page.getByRole('heading',{name:'核对主张',exact:true}).waitFor();
  await page.waitForFunction(()=>document.querySelector('.claim-directory-heading progress')?.value===1);
  await page.getByText('正在加载文书原件…',{exact:true}).waitFor({state:'hidden'});
  await page.screenshot({path:join(output,'approval-restored-after-restart.png')});
  const start=page.getByRole('button',{name:'开始智能核验'});
  for(let i=0;i<3;i++)await approveOne();
  await page.waitForFunction(()=>!Array.from(document.querySelectorAll('button')).find(button=>button.textContent.includes('开始智能核验'))?.disabled);
  assert.ok(await start.isEnabled());
  await page.evaluate(()=>{window.verifiedStages=[];new MutationObserver(()=>{const active=document.querySelector('.workflow-steps [aria-current="step"] strong')?.textContent;if(active&&window.verifiedStages.at(-1)!==active)window.verifiedStages.push(active);}).observe(document.getElementById('root'),{subtree:true,childList:true,attributes:true});});
  await start.click();
  await page.getByRole('heading',{name:'智能核验',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.savedSpecialty().claimConfirmationPending),false);
  assert.equal(await page.evaluate(()=>Object.keys(window.savedSpecialty().originalApproval).length),2);
  assert.equal(await page.evaluate(()=>Object.keys(window.savedSpecialty().claimApproval).length),3);
  assert.equal(await page.evaluate(()=>window.savedSpecialty().claimApprovalSummary.total),4);
  await page.getByText('主张抽取',{exact:true}).waitFor();
  assert.equal(await page.getByRole('heading',{name:'更新核验依据'}).count(),0);
  await page.screenshot({path:join(output,'verification-binding.png')});
  await page.getByRole('button',{name:'暂停',exact:true}).click();
  await page.getByRole('button',{name:'从检查点继续',exact:true}).waitFor();
  assert.ok(await page.getByRole('heading',{name:'智能核验',exact:true}).isVisible());
  await page.reload();
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  await page.locator('.case-open').filter({hasText:'合成专项核验案卷'}).click();
  await page.getByRole('button',{name:'继续核验任务'}).click();
  await page.getByRole('heading',{name:'智能核验',exact:true}).waitFor();
  await page.getByRole('button',{name:'从检查点继续',exact:true}).click();
  await page.getByRole('button',{name:'重试核验',exact:true}).waitFor();
  assert.ok(await page.getByRole('heading',{name:'智能核验',exact:true}).isVisible());
  await page.screenshot({path:join(output,'verification-network-interrupted.png')});
  await page.getByRole('button',{name:'重试核验',exact:true}).click();
  await page.waitForFunction(()=>window.reviewStarts.length===2);
  assert.equal(await page.evaluate(()=>window.reviewStarts[1].resumeRunId),await page.evaluate(()=>window.reviewStarts[0].runId));
  await page.reload();
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  await page.locator('.case-open').filter({hasText:'合成专项核验案卷'}).click();
  await page.getByRole('button',{name:'继续核验任务'}).click();
  await page.getByRole('heading',{name:'智能核验',exact:true}).waitFor();
  await page.getByRole('button',{name:'从检查点继续',exact:true}).click();
  await page.locator('.workflow-steps [aria-current="step"]').filter({hasText:'律师复核'}).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.preparedDocuments),['draft','draft']);
  assert.deepEqual(await page.evaluate(()=>window.reviewedDocuments),['draft','draft','draft']);
  assert.equal(await page.evaluate(()=>window.reviewStarts[2].resumeRunId),await page.evaluate(()=>window.reviewStarts[1].runId));
  await page.screenshot({path:join(output,'verification-review.png')});
  await page.getByRole('button',{name:'确认并继续',exact:true}).click();
  assert.ok(await page.getByLabel('律师复核理由').isVisible());
  await page.getByLabel('选择常用理由').selectOption({index:1});
  await page.getByRole('button',{name:'确认并继续',exact:true}).click();
  await page.getByRole('button',{name:'继续下一份文书',exact:true}).waitFor();
  await page.getByRole('button',{name:'继续下一份文书',exact:true}).click();
  await page.getByRole('heading',{name:'核验方案',exact:true}).waitFor();
  assert.equal(await page.getByLabel('切换待核文书').inputValue(),'second');
  assert.deepEqual(await page.evaluate(()=>window.reviewedDocuments),['draft','draft','draft']);
  await page.getByRole('button',{name:'核验报告',exact:true}).click();
  assert.ok(await page.getByText('当前案卷仍有正式导出阻断项',{exact:true}).isVisible());
  assert.equal(await page.getByRole('button',{name:'导出 Word',exact:true}).count(),0);
  await page.getByRole('button',{name:'方案与主张',exact:true}).click();
  await page.getByRole('button',{name:'确认方案，核对主张'}).click();
  await page.getByRole('heading',{name:'核对主张',exact:true}).waitFor();
  for(let i=0;i<4;i++){
    const decision=page.locator('.approval-footer .btn.primary');await decision.waitFor({state:'visible'});await page.waitForFunction(()=>!document.querySelector('.approval-footer .btn.primary')?.disabled);await decision.click();
  }
  await page.getByRole('button',{name:'开始智能核验',exact:true}).click();
  await page.getByRole('heading',{name:'智能核验',exact:true}).waitFor();
  await page.getByRole('button',{name:'重试核验',exact:true}).waitFor();
  assert.ok(await page.getByRole('heading',{name:'智能核验',exact:true}).isVisible());
  await page.getByRole('button',{name:/^任务中心/}).click();
  await page.locator('.prototype-task-modal .list-row').filter({hasText:'代理意见.docx'}).getByRole('button',{name:'打开',exact:true}).click();
  await page.getByRole('heading',{name:'智能核验',exact:true}).waitFor();
  await page.locator('.workflow-steps [aria-current="step"]').filter({hasText:'律师复核'}).waitFor();
  await page.getByLabel('选择常用理由').selectOption({index:1});
  await page.getByRole('button',{name:'确认并继续',exact:true}).click();
  await page.getByRole('button',{name:'查看核验报告',exact:true}).click();
  await page.getByRole('button',{name:'导出 Word',exact:true}).click();
  await page.getByRole('heading',{name:'选择 Word 导出格式'}).waitFor();
  await page.getByText('清洁版 Word',{exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'导出 Word',exact:true}).click();
  await page.waitForFunction(()=>window.exportedWords.length===1);
  assert.ok(await page.evaluate(()=>window.exportedWords[0].size>100));
  await page.getByRole('button',{name:'导出 Word',exact:true}).click();
  await page.getByText('带批注 Word',{exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'导出 Word',exact:true}).click();
  await page.waitForFunction(()=>window.exportedWords.length===2);
  assert.ok(await page.evaluate(()=>window.exportedWords.every(row=>row.size>100)));
  assert.deepEqual(await page.evaluate(()=>window.reviewedDocuments),['draft','draft','draft','second']);
  await page.screenshot({path:join(output,'report-complete.png')});

  await page.getByRole('button',{name:'案件工作台',exact:true}).click();
  await page.getByRole('button',{name:'案件库',exact:true}).click();
  await page.getByRole('button',{name:'新建案件',exact:true}).click();
  await page.getByPlaceholder('输入案件名称').fill('新案完整流程验收');
  await page.getByLabel('选择待入卷文件',{exact:true}).setInputFiles([{name:'起诉状.docx',mimeType:'application/vnd.openxmlformats-officedocument.wordprocessingml.document',buffer:Buffer.from(bytes)},{name:'证据.txt',mimeType:'text/plain',buffer:Buffer.from('合成测试证据')}]);
  await page.getByRole('button',{name:'创建并整理材料',exact:true}).click();
  await page.getByRole('heading',{name:'材料与案卷',exact:true}).waitFor();
  await page.getByRole('heading',{name:'核验方案',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.parsedMaterials),1);
  assert.deepEqual(await page.evaluate(()=>window.reviewedDocuments),['draft','draft','draft','second']);
  await page.screenshot({path:join(output,'intake-plan.png')});


  await writeFile(join(output,'review-context.json'),JSON.stringify(saved,null,2));
  assert.deepEqual(errors,[]);
  console.log('PASS 案件入口、方案摘要、逐项批准持久化与重启恢复、批准记录正式保存、绑定暂停后重启、智能核验网络中断及运行中重启、同任务检查点身份续跑、律师复核、双文书与两种 Word、材料自动解析、多窗口尺寸');
}finally{await browser?.close().catch(()=>{});if(edge.exitCode===null)edge.kill();server.close();}
