import test from 'node:test';
import assert from 'node:assert/strict';
import {parseMaterialQueue} from '../src/lib/material-parse-queue.js';
import {parseMaterial} from '../src/lib/native.js';

const material=(id,size=1024)=>({id,file:{size}});
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};};

test('材料解析占用两条通道，完成顺序不同也按原顺序写入',async()=>{
  const slow=deferred(),smallFinished=deferred(),started=[],saved=[];
  const entries=[material('a',12*1024*1024),material('b'),material('c')];
  const queue=parseMaterialQueue(entries,{
    parse:async(entry,index,companion)=>{
      started.push([entry.id,companion]);
      if(index===0)await slow.promise;
      if(index===1)smallFinished.resolve();
      return `projection-${entry.id}`;
    },
    commit:async(entry,projection,index)=>saved.push([entry.id,projection,index]),
  });
  await smallFinished.promise;
  assert.deepEqual(started,[['a',false],['b',true]]);
  assert.deepEqual(saved,[]);
  slow.resolve();
  await queue;
  assert.deepEqual(started,[['a',false],['b',true],['c',false]]);
  assert.deepEqual(saved,[['a','projection-a',0],['b','projection-b',1],['c','projection-c',2]]);
});

test('暂停后仍保存已经完成的两份材料，下批保持待续跑',async()=>{
  const ready=deferred(),release=deferred(),started=[],saved=[];
  let active=true;
  const queue=parseMaterialQueue([material('a'),material('b'),material('c')],{
    active:()=>active,
    parse:async(entry)=>{started.push(entry.id);if(started.length===2)ready.resolve();await release.promise;return entry;},
    commit:async(entry)=>saved.push(entry.id),
  });
  await ready.promise;
  active=false;release.resolve();
  await queue;
  assert.deepEqual(started,['a','b']);
  assert.deepEqual(saved,['a','b']);
});

test('大型原件不同时占用解析通道，保存失败不提交后续材料',async()=>{
  const entries=['a','b','c'].map(id=>material(id,20*1024*1024)),started=[],saved=[];
  await assert.rejects(parseMaterialQueue(entries,{
    parse:async(entry,_,companion)=>{started.push([entry.id,companion]);return entry;},
    commit:async(entry)=>{saved.push(entry.id);if(entry.id==='b')throw new Error('版本冲突');},
  }),/版本冲突/);
  assert.deepEqual(started,[['a',false],['b',false]]);
  assert.deepEqual(saved,['a','b']);
});

test('主通道和小文件通道使用同一解析请求及投影规则',async context=>{
  const headers=[];
  const previous=globalThis.__TAURI__;
  globalThis.__TAURI__={core:{invoke:async(command,bytes,options)=>{
    assert.equal(command,'process_docling_file');
    assert.deepEqual(Array.from(bytes),[1,2,3]);
    headers.push(options.headers);
    return JSON.stringify({result:{segments:[{text:'合成原文',locator:{page:1}}],coverage:{pageCount:1},parserVersion:'fixture'}});
  }}};
  context.after(()=>{if(previous===undefined)delete globalThis.__TAURI__;else globalThis.__TAURI__=previous;});
  const file=new File([new Uint8Array([1,2,3])],'synthetic.pdf');
  const entry={id:'material-a',parseRevision:1};
  const serial=await parseMaterial(file,entry,'case',false,()=>{},true);
  const companion=await parseMaterial(file,entry,'case',false,()=>{},true,true);
  assert.deepEqual(companion,serial);
  assert.deepEqual(headers[1],{...headers[0],'x-lawverify-import-lane':'small'});
});
