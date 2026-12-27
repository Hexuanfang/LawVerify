import test from 'node:test';
import assert from 'node:assert/strict';
import {applyMaterialDraft,materialBlocksPlan,materialProgress,materialStatus} from '../src/lib/material-scope.js';
import {defaultServicePermissions,migrateServicePermissions,sessionAllowsOnline} from '../src/lib/service-permissions.js';
import {previewRegion} from '../src/lib/material-location.js';
import {parseImportedMaterial} from '../src/lib/files.js';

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
