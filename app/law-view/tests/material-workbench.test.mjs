import test from 'node:test';
import assert from 'node:assert/strict';
import {applyMaterialDraft,materialBlocksPlan,materialProgress,materialStatus} from '../src/lib/material-scope.js';
import {defaultServicePermissions,migrateServicePermissions,sessionAllowsOnline} from '../src/lib/service-permissions.js';
import {previewRegion} from '../src/lib/material-location.js';
import {parseImportedMaterial} from '../src/lib/files.js';
import {materialIssues} from '../src/lib/material-issues.js';
import {fromSnapshot,toSnapshot} from '../src/lib/native.js';

test('material directory and detail use real reasons after reopening, with one link per area or uncovered page',()=>{
  const material={id:'a',name:'原件.pdf',parseRevision:1,status:'ready',regions:[{text:'已识别'}],
    requiresManualInput:true,unparsedRegions:[
      {id:'a1',locator:{page:2},reason:'云端解析未完成（rejected）'},
      {id:'a2',locator:{page:2},reason:'云端页面布局或坐标无法核验'}],
    coverage:{pageCount:3,gaps:[{page:2,reason:'未定位到可检索文字'},{page:3,reason:'页面内容为空'}]},
    warnings:['GLM-OCR 存在待补录区域，已识别内容可检索，可自行选择补录。','请核查表格','请核查表格']};
  const record=fromSnapshot({documents:[],materials:[material]});
  const result=materialIssues(record.materials[0]);
  assert.match(result.summary,/第 2 页.*拒绝/);
  assert.deepEqual(result.notes,['请核查表格']);
  assert.deepEqual(result.locations.map(row=>[row.regionId,row.page,row.reason]),[
    ['a1',2,'云端拒绝了识别请求。'],['a2',2,'云端页面布局或坐标无法核验'],[undefined,3,'页面内容为空']]);
  assert.equal(materialBlocksPlan(record.materials[0]),false);
  assert.deepEqual(toSnapshot(record).materials[0],material);
  const gapsOnly={...material,requiresManualInput:false,unparsedRegions:[],warnings:[]};
  assert.equal(materialStatus(gapsOnly).tone,'warn');
  assert.match(materialIssues(gapsOnly).summary,/第 2 页.*未定位/);
  assert.equal(materialIssues({...gapsOnly,parsedByPage:{2:'补录',3:'补录'}}).summary,'');
});

test('failed files prefer concrete diagnostics and distinguish absent text, queued and restored states',()=>{
  const failed={status:'error',parseRevision:1,error:'材料需要补充识别或补录。'};
  assert.match(materialIssues(failed).summary,/未提取到可检索文字/);
  assert.match(materialIssues({...failed,unparsedRegions:[{id:'r',locator:{page:4},reason:'识别结果冲突'}]}).summary,/第 4 页.*冲突/);
  assert.equal(materialIssues({...failed,warnings:['文件缺少正文']}).summary,'文件缺少正文');
  assert.match(materialIssues({...failed,error:'POINTS_INSUFFICIENT'}).summary,/积分不足/);
  assert.match(materialIssues({status:'ready',parseRevision:2}).summary,/缺少原文/);
  assert.equal(materialIssues({status:'queued',parseRevision:0}).summary,'');
  const ready={status:'ready',parsedText:'已识别'};
  assert.match(materialIssues({...ready,warnings:['部分内容解析失败，请核对原件。']}).summary,/部分内容解析失败/);
  assert.equal(materialIssues(ready,'未能读取原件').summary,'未能读取原件');
  assert.equal(materialIssues(ready).summary,'');
});

test('native parsing keeps account denial meaningful and clears it after a successful retry',async()=>{
  const previous=globalThis.__TAURI__;
  const file=new File(['pdf bytes'],'原件.pdf');
  let reply={error:'FORBIDDEN'};
  globalThis.__TAURI__={core:{invoke:async()=>JSON.stringify(reply)}};
  try{
    const failed=await parseImportedMaterial(file,{id:'a'},'case',false,()=>{},true);
    assert.match(materialIssues(failed).summary,/没有在线核验权限/);
    reply={result:{segments:[{text:'成功',locator:{page:1}}],coverage:{pageCount:1}}};
    const next=await parseImportedMaterial(file,failed,'case',true,()=>{},true);
    assert.equal(materialIssues(next).summary,'');
  }finally{if(previous===undefined)delete globalThis.__TAURI__;else globalThis.__TAURI__=previous;}
});

test('scope drafts preserve original material and only actual changes invalidate existing results',()=>{
  const record={documents:[{id:'draft',phase:'complete'}],items:[{docId:'draft'}],materials:[{id:'a',type:'evidence',group:'案件证据',file:{hash:'abc'},evidenceScope:'include',evidenceExcludedPages:[2]}, {id:'b',type:'evidence'}]};
  assert.equal(applyMaterialDraft(record,{a:{evidenceScope:'include',evidenceExcludedPages:[2,2]}}).record,record);
  const classified=applyMaterialDraft(record,{a:{group:'合同'}});
  assert.equal(classified.invalidates,false);assert.equal(classified.record.documents[0],record.documents[0]);
  const changed=applyMaterialDraft(record,{a:{evidenceScope:'exclude'},b:{type:'law'}});
  assert.equal(changed.invalidates,true);assert.equal(changed.record.documents[0].evidenceScopeStale,true);assert.equal(changed.record.materials[0].file,record.materials[0].file);
  assert.equal(record.materials[0].evidenceScope,'include');assert.equal(record.documents[0].phase,'complete');
});

test('locked original cannot be included; a changed similarity match requires genuine confirmation',()=>{
  const record={documents:[],items:[],materials:[{id:'a',evidenceScope:'exclude'},{id:'near',evidenceScope:'include',evidenceScopeMatch:'old'}]};
  assert.equal(applyMaterialDraft(record,{a:{evidenceScope:'include'}},[{materialId:'a',locked:true}]).record,record);
  const match={materialId:'near',excluded:true,matchKey:'current'};
  const updated=applyMaterialDraft(record,{near:{evidenceScope:'include'}},[match]);
  assert.equal(updated.record.materials[1].evidenceScopeMatch,'current');assert.equal(updated.invalidates,true);
  assert.equal(applyMaterialDraft(updated.record,{near:{evidenceScope:'include'}},[match]).record,updated.record);
});

test('historical parsing without text remains visible but cannot satisfy the material gate',()=>{
  const historical={status:'ready',parseRevision:1,regions:[]};
  const current={...historical,regions:[{text:'付款原文'}]};
  assert.deepEqual(materialProgress([historical,current,{status:'queued',parseRevision:0}]),{available:1,missing:1});
  assert.equal(materialStatus(historical).label,'原文待恢复');
  assert.equal(materialBlocksPlan(historical),true);
  assert.equal(materialBlocksPlan({...historical,evidenceScope:'exclude'}),false);
  assert.equal(materialBlocksPlan(current),false);
  assert.deepEqual(materialProgress([current]),{available:1,missing:0});
});

test('only actual recognized content is complete and pending regions retain real preview anchors',()=>{
  assert.equal(materialStatus({status:'queued',parseRevision:0}).label,'待解析');
  assert.equal(materialStatus({status:'error',parseRevision:1}).label,'解析失败');
  assert.equal(materialStatus({status:'ready',parsedText:'已识别',requiresManualInput:true}).label,'可用 · 待补录');
  assert.equal(materialStatus({pages:[['合成原文']]}).label,'完整');
  const region={id:'gap',locator:{page:2,boxes:[[0.1,0.2,0.4,0.5]]},text:null};
  const material={unparsedRegions:[region]};
  assert.equal(previewRegion(material,2,{unparsedRegionId:'gap'}),region);
  assert.equal(previewRegion(material,1,{unparsedRegionId:'gap'}),null);
});

test('automatic preparation preserves explicit denials and only fills missing permissions',()=>{
  const context={confirmed:true,sourceKey:'source',modelTransfer:false,legal:{statutes:false,guidingCases:false,externalCases:['selected']},checks:{a:{approved:true,claimBinding:'binding',caseSearch:true,caseSearchAuthorized:false},b:{caseSearch:false,caseSearchAuthorized:false}}};
  const record={documents:[{id:'a',reviewContext:context},{id:'b',reviewContext:context}]};
  assert.equal(migrateServicePermissions(record,['a']),record);
  assert.equal(defaultServicePermissions(context),context);
  const legacy={...context,modelTransfer:undefined,legal:{...context.legal,statutes:undefined},
    checks:{...context.checks,a:{...context.checks.a,caseSearchAuthorized:undefined}}};
  const mixed={documents:[{id:'a',reviewContext:legacy},record.documents[1]]};
  const next=migrateServicePermissions(mixed,['a']);const updated=next.documents[0].reviewContext;
  assert.equal(updated.modelTransfer,true);assert.equal(updated.legal.statutes,true);assert.equal(updated.legal.guidingCases,false);assert.deepEqual(updated.legal.externalCases,['selected']);
  assert.equal(updated.checks.a.caseSearchAuthorized,true);assert.equal(updated.checks.a.claimBinding,'binding');assert.equal(updated.checks.a.approved,true);assert.equal(updated.checks.b.caseSearchAuthorized,false);
  assert.equal(next.documents[1],record.documents[1]);assert.equal(mixed.documents[0].reviewContext,legacy);
  assert.equal(defaultServicePermissions(updated),updated);assert.equal(migrateServicePermissions(next,['a']),next);
});

test('cloud work requires an unexpired account session',()=>{
  const token=exp=>`header.${Buffer.from(JSON.stringify({exp})).toString('base64url')}.sig`;
  const now=100000;
  assert.equal(sessionAllowsOnline({mode:'online',token:token(101)},now),true);
  assert.equal(sessionAllowsOnline({mode:'online',token:token(100)},now),false);
  assert.equal(sessionAllowsOnline({mode:'offline',token:token(101)},now),false);
  assert.equal(sessionAllowsOnline({mode:'online',token:'invalid'},now),false);
});

test('visual parsing uses default caller permission, while offline intake never invokes cloud processing',async()=>{
  const calls=[];const previous=globalThis.__TAURI__;
  globalThis.__TAURI__={core:{invoke:async(command,_,options)=>{
    calls.push({command,headers:options.headers});return JSON.stringify({result:{segments:[{id:'r',text:'实际解析',locator:{page:1}}],coverage:{pageCount:1},unparsedRegions:[],requiresManualInput:false}});
  }}};
  try{
    const file=new File(['pdf bytes'],'材料.pdf',{type:'application/pdf'}),entry={id:'a',name:file.name,parseRevision:0};
    const offline=await parseImportedMaterial(file,entry,'case',false,()=>{},false);
    assert.equal(offline.status,'error');assert.equal(offline.parseRevision,0);assert.equal(calls.length,0);
    const online=await parseImportedMaterial(file,entry,'case',false,()=>{},true);assert.equal(online.status,'ready');assert.equal(calls[0].headers['x-lawverify-ocr-authorized'],'true');
    await parseImportedMaterial(file,online,'case',true,()=>{},true);assert.equal(calls[1].headers['x-lawverify-mode'],'supplement');assert.equal(calls[1].headers['x-lawverify-ocr-authorized'],'true');
    await parseImportedMaterial(new File(['text'],'材料.txt'),entry,'case',false,()=>{},true);assert.equal(calls[2].headers['x-lawverify-ocr-authorized'],'false');
  }finally{if(previous===undefined)delete globalThis.__TAURI__;else globalThis.__TAURI__=previous;}
});
