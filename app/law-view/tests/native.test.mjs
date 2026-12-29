import test from 'node:test';
import assert from 'node:assert/strict';
import {saveWord,fromSnapshot,toSnapshot,runReview,runPreparation,preparationStatus,currentReview,parseMaterial,pickImportFiles,nativeImportPickerAvailable,loadCases,workspace,storeBlob,deleteWorkspaceCase} from '../src/lib/native.js';

test('准备任务等待网络和结算确认后再续办，暂停后停止探测',async t=>{
  t.mock.method(globalThis,'setTimeout',callback=>queueMicrotask(callback));
  for(const cancel of [false,true]){
    let starts=0,checks=0,active=true,identity;
    globalThis.__TAURI__={core:{invoke:async (_,args)=>{
      const {op,review,caseId,revision}=JSON.parse(args.payload);
      const reply=result=>JSON.stringify({result});
      if(op==='startEvidencePreparation'){
        starts++;
        identity={...review,caseId,revision,kind:'preparation',runId:'run-'+starts,retryDecomposition:false};
        return reply({jobId:'job-'+starts,identity});
      }
      if(op==='readEvidenceReview')return reply(starts===1?{done:true,identity,error:'暂未响应',recoverable:true}:
        {done:true,identity,result:{ready:true,revision,documentId:'doc'}});
      if(op==='getEvidenceTaskAudit'){
        assert.equal(review.runId,'run-1');
        assert.equal(review.checkRecovery,true);
        checks++;
        if(cancel)active=false;
        return reply({state:checks===1?'waiting':'ready'});
      }
      return reply(true);
    }}};
    try{
      const task=runPreparation('case-1',1,{id:'doc',file:{hash:'a'.repeat(64)}},'first_instance',{allowOnline:true,active:()=>active});
      if(cancel)await assert.rejects(task,/已取消/);
      else assert.equal((await task).ready,true);
      assert.equal(starts,cancel?1:2);
      assert.equal(checks,cancel?1:2);
    }finally{delete globalThis.__TAURI__;}
  }
});

test('删除案件必须携带当前版本并收到明确的成功回执',async()=>{
  const requests=[];
  let response={result:true};
  globalThis.__TAURI__={core:{invoke:async (_,args)=>{
    requests.push(JSON.parse(args.payload));
    return JSON.stringify(response);
  }}};
  try{
    await assert.rejects(deleteWorkspaceCase('case-1',undefined),/版本不可用/);
    assert.equal(requests.length,0);
    await deleteWorkspaceCase('case-1',4);
    assert.deepEqual(requests,[{protocolVersion:1,op:'deleteWorkspaceCase',caseId:'case-1',revision:4}]);
    response={error:'VERSION_CONFLICT'};
    await assert.rejects(deleteWorkspaceCase('case-1',4),/版本已变化/);
    response={result:false};
    await assert.rejects(deleteWorkspaceCase('case-1',4),/未能确认删除结果/);
  }finally{delete globalThis.__TAURI__;}
});

test('one unreadable case leaves the other cases available and reports the failed ID',async()=>{
  const invalid=[];
  globalThis.__TAURI__={core:{invoke:async (_,args)=>{
    const {op,caseId}=JSON.parse(args.payload);
    if(op==='listWorkspaceCases')return JSON.stringify({result:['good','broken','other']});
    if(caseId==='broken')return JSON.stringify({error:'案卷快照损坏'});
    return JSON.stringify({result:{revision:1,snapshot:{id:caseId,name:caseId,schemaVersion:1,documents:[],materials:[]}}});
  }}};
  try{
    const cases=await loadCases(id=>invalid.push(id));
    assert.deepEqual(cases.map(row=>row.record.id),['good','other']);
    assert.deepEqual(invalid,['broken']);
  }finally{delete globalThis.__TAURI__;}
});

test('malformed bridge output and stale material callbacks cannot be accepted',async()=>{
  let response;
  globalThis.__TAURI__={core:{invoke:async()=>JSON.stringify(response)}};
  try{
    for(response of [null,[],{},{error:1},{error:'错误',result:true}])
      await assert.rejects(workspace('listWorkspaceCases'),/回执无效/);
    const file=new File(['fixture'],'sample.pdf');
    response={result:'not-a-digest'};
    await assert.rejects(storeBlob(file,'case-1'),/原件保存回执/);
    for(const fields of [{materialId:'other'},{parseRevision:5},{coverage:{pageCount:501}}]){
      response={result:{segments:[],...fields}};
      await assert.rejects(parseMaterial(file,{id:'mat',parseRevision:1},'case-1'),/材料解析回执/);
    }
  }finally{delete globalThis.__TAURI__;}
});

test('a failed start callback releases the started task before allowing retries',async()=>{
  const requests=[];
  globalThis.__TAURI__={core:{invoke:async (_,args)=>{
    const {op}=JSON.parse(args.payload);
    requests.push(op);
    return JSON.stringify({result:op==='startEvidenceReview'?{jobId:'job-1'}:true});
  }}};
  try{
    await assert.rejects(runReview('case-1',1,{id:'doc',file:{hash:'a'.repeat(64)}},'first_instance',
      {onJob:()=>{throw new Error('记录失败');}}),/记录失败/);
    assert.deepEqual(requests,['startEvidenceReview','cancelEvidenceReview']);
  }finally{delete globalThis.__TAURI__;}
});

test('Word export checks current revision and conflicting reviews after serialization',async()=>{
  const decisions=[{decision_id:'one'}],calls=[];
  let revision=2,history={decisions};
  globalThis.__TAURI__={core:{invoke:async(command,args)=>{
    if(command==='save_word'){calls.push(args);return args.fileName;}
    const {op}=JSON.parse(args.payload);
    return JSON.stringify({result:op==='getEvidenceReview'?history:{revision}});
  }}};
  const guard={caseId:'case-1',revision,decisions:new Map([['run-1',JSON.stringify(decisions)]]),hasPending:()=>false};
  const file=change=>({arrayBuffer:async()=>{change();return new ArrayBuffer(4);}});
  try{
    await assert.rejects(saveWord(file(()=>{revision=3;}),'清洁版.docx',guard),/案卷在导出期间已更新/);
    revision=2;
    await assert.rejects(saveWord(file(()=>{history={decisions,decisionConflicts:[{}]};}),'带批注.docx',guard),/存在冲突/);
    await assert.rejects(saveWord(file(()=>{history={decisions:[...decisions,{decision_id:'two'}]};}),'清洁版.docx',guard),/复核记录已变化/);
    assert.deepEqual(calls,[]);
    history={decisions};
    await saveWord(file(()=>{}),'清洁版.docx',guard);
    assert.deepEqual(calls,[{fileName:'清洁版.docx',buffer:[0,0,0,0],
      guard:{caseId:'case-1',revision:2,reviews:{'run-1':decisions}}}]);
  }finally{delete globalThis.__TAURI__;}
});

test('Windows native picker preserves selected file bytes and relative paths and skips unsupported files',async()=>{
  const calls=[];
  const originalNavigator=Object.getOwnPropertyDescriptor(globalThis,'navigator');
  Object.defineProperty(globalThis,'navigator',{configurable:true,value:{platform:'Win32'}});
  globalThis.__TAURI__={core:{invoke:async(command,input)=>{
    calls.push([command,input]);
    if(command==='pick_import_files')return [[[1,'起诉状.docx','文件夹/起诉状.docx',3,123],[2,'证据.pdf','文件夹/证据.pdf',2,456],[3,'空文件.txt','文件夹/空文件.txt',0,789],[4,'程序.exe','文件夹/程序.exe',5,789]],true];
    return input.id===1?new Uint8Array([1,2,3]).buffer:[4,5];
  }}};
  try{
    assert.equal(nativeImportPickerAvailable(),true);
    const {files,rejected}=await pickImportFiles('.docx,.pdf,.txt');
    assert.deepEqual(calls,[['pick_import_files',{documentsOnly:false}],['read_import_file',{id:1}],['read_import_file',{id:2}]]);
    assert.deepEqual(rejected,['空文件.txt','程序.exe']);
    assert.deepEqual(files.map(file=>[file.name,file.webkitRelativePath,file.size,file.lastModified,file.type]),[
      ['起诉状.docx','文件夹/起诉状.docx',3,123,'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
      ['证据.pdf','文件夹/证据.pdf',2,456,'application/pdf'],
    ]);
    assert.deepEqual([...new Uint8Array(await files[0].arrayBuffer())],[1,2,3]);
    assert.deepEqual([...new Uint8Array(await files[1].arrayBuffer())],[4,5]);
    Object.defineProperty(globalThis,'navigator',{configurable:true,value:{platform:'MacIntel'}});
    assert.equal(nativeImportPickerAvailable(),false);
  }finally{
    Object.defineProperty(globalThis,'navigator',originalNavigator);
    delete globalThis.__TAURI__;
  }
});

test('native picker handles cancellation, unexpected directories, multiple files, and changed file size',async()=>{
  let selection=[[],false],reads=0;
  globalThis.__TAURI__={core:{invoke:async command=>{
    if(command==='pick_import_files')return selection;
    reads++;return [1];
  }}};
  try{
    assert.deepEqual(await pickImportFiles('.pdf'),{files:[],rejected:[]});
    const entry=[1,'证据.pdf','',2,123];
    selection=[[entry],true];
    await assert.rejects(pickImportFiles('.pdf',{allowDirectory:false}),/请选择材料文件/);
    selection=[[entry,entry],false];
    await assert.rejects(pickImportFiles('.pdf',{multiple:false}),/请选择一份材料文件/);
    assert.equal(reads,0);
    selection=[[entry],false];
    await assert.rejects(pickImportFiles('.pdf'),/所选文件已发生变化/);
    assert.equal(reads,1);
  }finally{delete globalThis.__TAURI__;}
});

test('pending claim confirmation prevents treating a prior receipt as current',()=>{
  const hash='a'.repeat(64);
  const document={id:'doc',phase:'complete',file:{hash},reviewContext:{confirmed:true,claimConfirmationPending:true}};
  const record={documents:[document],harnessReceipts:{doc:{document:{sha256:hash}}}};
  assert.equal(currentReview(record),false);
  assert.equal(currentReview({...record,documents:[{...document,reviewContext:{confirmed:true}}]}),true);
});

test('material parser exposes live events only for the active material and revision',async()=>{
  const bus=new EventTarget(),events=[];
  globalThis.addEventListener=bus.addEventListener.bind(bus);
  globalThis.removeEventListener=bus.removeEventListener.bind(bus);
  const emit=(...detail)=>{const event=new Event('lawverify:parse-progress');Object.defineProperty(event,'detail',{value:detail});bus.dispatchEvent(event);};
  globalThis.__TAURI__={core:{invoke:async ()=>{
    emit('other',2,1,3,'local'); emit('mat',1,1,3,'local');
    emit('mat',2,1,3,'local');emit('mat',2,2,3,'local');emit('mat',2,0,0,'regions');
    assert.deepEqual(events.map(event=>event.done),[0,1,2,0]);
    return JSON.stringify({result:{segments:[],coverage:{pageCount:3}}});
  }}};
  try{await parseMaterial(new File(['fixture'],'test.pdf'),{id:'mat',parseRevision:1},'case',false,event=>events.push(event));
    emit('mat',2,3,3,'local');assert.equal(events.length,4);
  }finally{delete globalThis.__TAURI__;delete globalThis.addEventListener;delete globalThis.removeEventListener;}
});

test('native case roundtrip uses existing workspace file references and document items',()=>{
  const ref={hash:'a'.repeat(64),name:'draft.docx',type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document',size:15};
  const snapshot={schemaVersion:1,id:'case-1',name:'测试案卷',materials:[],
    documents:[{id:'doc-1',file:ref,items:[{id:'item-1',text:'测试原文',status:'review',refs:[]}]}]};
  const record=fromSnapshot(snapshot);
  assert.equal(record.title,'测试案卷');
  assert.equal(record.items[0].docId,'doc-1');
  assert.equal(record.documents[0].fileId,ref.hash);
  const saved=toSnapshot(record);
  assert.deepEqual(saved.documents[0].file,ref);
  assert.equal(saved.documents[0].items[0].text,'测试原文');
  assert.equal(saved.schemaVersion,1);
});

test('optional lawyer-confirmed review context survives the native snapshot roundtrip',()=>{
  const context={sourceKey:'material-and-draft-version',confirmed:true,stage:'second_instance',documentType:'上诉状',
    scope:'full',eventDate:'2026-01-02',modelTransfer:false,legal:{statutes:true},checks:{}};
  const snapshot={schemaVersion:1,id:'case-1',name:'案卷',materials:[],documents:[{id:'doc-1',reviewContext:context,items:[]}]};
  assert.deepEqual(toSnapshot(fromSnapshot(snapshot)).documents[0].reviewContext,context);
});

test('legacy material display normalization does not change an unchanged persisted review input',()=>{
  const material={id:'legacy-material',file:{hash:'a'.repeat(64),name:'payment.txt'},regions:[{id:'r1',text:'实际原文'}],status:'ready'};
  const snapshot={schemaVersion:1,id:'case',name:'旧案',documents:[],materials:[material]};
  const record=fromSnapshot(snapshot);
  assert.equal(record.materials[0].parsedText,'实际原文');
  assert.equal(record.materials[0].group,'案件证据');
  assert.deepEqual(toSnapshot(record).materials,[material]);
  const modified={...record,materials:[{...record.materials[0],group:'付款凭证'}]};
  assert.equal(toSnapshot(modified).materials[0].group,'付款凭证');
  assert.notDeepEqual(toSnapshot(modified).materials,[material]);
});

test('a different task identity cannot publish progress or cancel another case',async()=>{
  const hash='d'.repeat(64),requests=[],progress=[];
  globalThis.__TAURI__={core:{invoke:async (command,{payload})=>{
    const request=JSON.parse(payload);
    requests.push(request.op);
    const identity={caseId:'case-1',revision:2,documentId:'draft',hash,kind:'review',stage:'first_instance',
      allowOnline:false,forceFull:true,claimSelection:null,retryDecomposition:false,runId:'run-1'};
    if(request.op==='startEvidenceReview')return JSON.stringify({result:{jobId:'job',identity}});
    return JSON.stringify({result:{done:true,identity:{...identity,caseId:'case-2'},progress:{version:1}}});
  }}};
  try{
    await assert.rejects(runReview('case-1',2,{id:'draft',file:{hash}},'first_instance',
      {update:value=>progress.push(value)}),/案卷或输入版本不符/);
    assert.deepEqual(progress,[]);
    assert.deepEqual(requests,['startEvidenceReview','readEvidenceReview']);
  }finally{delete globalThis.__TAURI__;}
});

test('native task uses current snapshot, exposes progress, and rejects mismatched receipts',async()=>{
  const hash='b'.repeat(64),requests=[],progress=[];
  let generation=0,reads=0;
  globalThis.__TAURI__={core:{invoke:async (command,{payload})=>{
    assert.equal(command,'workspace_snapshot');
    const request=JSON.parse(payload);requests.push(request);
    const op=request.op;
    if(op==='startEvidenceReview'){reads=0;return JSON.stringify({result:{jobId:'job-1'}});}
    if(op==='cancelEvidenceReview')return JSON.stringify({result:true});
    if(++reads===1)return JSON.stringify({result:{done:false,progress:{version:1,total:0,fragments:[],phase:{stage:'harness_start',done:0,total:0}}}});
    if(reads===2)return JSON.stringify({result:{done:false,progress:{version:2,total:1,phase:{stage:'verification',done:0,total:0},fragments:[{id:'f1',status:'REVIEW_REQUIRED'}]}}});
    return JSON.stringify({result:{done:true,result:{
      scope:{case_id:'case-1',snapshot_id:generation?'app-2':'app-1'},
      document:{sha256:hash},items:[],
    }}});
  }}};
  try{
    const result=await runReview('case-1',1,{id:'doc-1',file:{hash}},'first_instance',
      {allowOnline:true,maxPoints:12,update:value=>progress.push(value)});
    assert.equal(requests[0].review.maxPoints,undefined);
    assert.equal(result.scope.snapshot_id,'app-1');
    assert.equal(requests[0].review.allowOnline,true);
    assert.equal(requests[0].review.forceFull,true);
    assert.equal(requests[0].review.hash,hash);
    assert.equal(progress[0].version,1);
    assert.equal(progress[0].phase.stage,'harness_start');
    assert.equal(progress[1].fragments[0].status,'REVIEW_REQUIRED');
    assert.deepEqual(requests.filter(row=>row.op==='readEvidenceReview').map(row=>row.review.after),[0,1,2]);
    assert.equal(requests.at(-1).op,'cancelEvidenceReview');
    assert.ok(requests.every(row=>row.caseId==='case-1'&&row.revision===1));
    await runReview('case-1',1,{id:'doc-1',file:{hash}},'first_instance',{forceFull:false});
    assert.equal(requests.filter(row=>row.op==='startEvidenceReview').at(-1).review.forceFull,false);
    generation=1;
    await assert.rejects(runReview('case-1',1,{id:'doc-1',file:{hash}},'first_instance'),/回执已过期/);
  }finally{delete globalThis.__TAURI__;}
});

test('preparation tasks use separate entry point and reject stale document or revision',async()=>{
  const hash='c'.repeat(64),requests=[],progress=[];
  const doc={id:'doc-1',file:{hash}};
  let revision=3;
  globalThis.__TAURI__={core:{invoke:async (command,{payload})=>{
    assert.equal(command,'workspace_snapshot');
    const request=JSON.parse(payload);requests.push(request);
    if(request.op==='getEvidencePreparation')return JSON.stringify({result:{ready:false,indexReady:true,revision:3,documentId:doc.id}});
    if(request.op==='startEvidencePreparation')return JSON.stringify({result:{jobId:'prep-1'}});
    if(request.op==='cancelEvidenceReview')return JSON.stringify({result:true});
    return JSON.stringify({result:{done:true,result:{ready:true,revision,documentId:doc.id,indexReady:true},
      progress:{version:1,phase:{stage:'prepared',done:1,total:1}}}});
  }}};
  try{
    assert.equal((await preparationStatus('case-1',3,doc,'first_instance',true)).ready,false);
    const ready=await runPreparation('case-1',3,doc,'first_instance',{allowOnline:true,maxPoints:0,update:value=>progress.push(value)});
    assert.equal(requests[1].review.maxPoints,undefined);
    assert.equal(ready.ready,true);
    assert.equal(requests[1].review.allowOnline,true);
    assert.equal(requests[1].review.hash,hash);
    assert.equal(progress[0].phase.stage,'prepared');
    assert.ok(!requests.some(row=>row.op==='startEvidenceReview'));
    revision=2;
    await assert.rejects(runPreparation('case-1',3,doc,'first_instance'),/准备产物已过期/);
  }finally{delete globalThis.__TAURI__;}
});

test('native export requires a receipt for the current draft and material revision',()=>{
  const hash='a'.repeat(64),doc={id:'doc',file:{hash},phase:'complete'};
  const record={documents:[doc],harnessReceipts:{doc:{document:{sha256:hash}}}};
  assert.equal(currentReview(record),true);
  assert.equal(currentReview({...record,documents:[{...doc,phase:'awaiting'}]}),false);
  assert.equal(currentReview({...record,documents:[{...doc,workingFile:{hash:'b'.repeat(64)}}]}),false);
});
