import assert from 'node:assert/strict';
import {test} from 'node:test';
import {preparationProgressGroups} from '../src/lib/preparation-progress.js';
import {preparationFailure} from '../src/lib/task-ledger.js';

test('all planned stages are shown and groups settle from actual phase transitions',()=>{
  const stage=(stage,done=0,total=0)=>({stage,done,total});
  const initial=preparationProgressGroups(null);
  assert.equal(initial.length,4);
  assert.ok(initial.every(group=>group.state==='waiting'));
  const rows=[stage('staging'),stage('index_reused',1,1),stage('document_read'),stage('paragraph_screening',8,8),stage('decomposition_extract',2,4)];
  const current=rows.at(-1);
  const groups=preparationProgressGroups({phase:current,phases:rows});
  assert.equal(groups[0].state,'done');
  assert.equal(groups[1].state,'active');
  assert.equal(groups[1].steps.find(step=>step.stage==='decomposition_extract').state,'active');
  assert.equal(groups[1].steps.find(step=>step.stage==='decomposition_repair_2').state,'waiting');
  assert.equal(groups[2].state,'waiting');
  const next=stage('recall_candidates',2,12);
  const subsequent=preparationProgressGroups({phase:next,phases:[...rows,next]});
  assert.equal(subsequent[1].state,'partial');
  assert.equal(subsequent[1].steps.find(step=>step.stage==='decomposition_extract').state,'partial');
  assert.equal(subsequent[1].steps.find(step=>step.stage==='decomposition_repair_2').state,'skipped');
  assert.equal(subsequent[2].state,'active');
});

test('material pages and material counts can be active together; stopped and reused are explicit',()=>{
  const materials={stage:'index_materials',done:1,total:3};
  const pages={stage:'index_material_pages',done:3,total:8};
  const snapshot={phase:pages,phases:[materials,pages]};
  const active=preparationProgressGroups(snapshot)[0];
  assert.equal(active.steps.find(step=>step.stage===materials.stage).state,'active');
  assert.equal(active.steps.find(step=>step.stage===pages.stage).state,'active');
  assert.equal(preparationProgressGroups(snapshot,{stopped:true})[0].state,'stopped');
  const cached=preparationProgressGroups(null,{reused:true,indexOnly:true});
  assert.deepEqual(cached.map(group=>group.id),['index','save']);
  assert.ok(cached.every(group=>group.state==='reused'));
});

test('preparation failure keeps the original error after the active ref is cleared',()=>{
  const active={current:true};
  const failure=preparationFailure(active.current,new Error('本机文书关联任务异常退出（退出码 2）。'));
  const apply=value=>({...value,...failure.preparation});
  active.current=false; // React may apply the queued update after the finally block.
  assert.deepEqual(failure.task,{state:'failed',message:'本机文书关联任务异常退出（退出码 2）。'});
  assert.deepEqual(apply({state:'running',cancellable:true}),{
    state:'error',error:failure.task.message,cancellable:false
  });
  const paused=preparationFailure(active.current,new Error('当前任务已取消。'));
  assert.equal(paused.task.state,'paused');
  assert.equal(paused.preparation.state,'paused');
  assert.match(paused.preparation.error,/已保存/);
});

test('failed preparation progress remains distinct from a user pause',()=>{
  const reused={stage:'index_reused',done:1,total:1};
  const screening={stage:'paragraph_screening',done:1,total:8};
  const snapshot={phase:screening,phases:[reused,screening]};
  const failed=preparationProgressGroups(snapshot,{failed:true});
  assert.equal(failed[0].state,'done');
  assert.equal(failed[1].state,'failed');
  assert.equal(failed[1].steps.find(step=>step.stage==='paragraph_screening').state,'failed');
  assert.equal(preparationProgressGroups(snapshot,{stopped:true})[1].state,'stopped');
  const earlyFailure=preparationProgressGroups({phase:reused,phases:[reused]},{failed:true});
  assert.equal(earlyFailure[0].state,'done');
  assert.ok(earlyFailure.every(group=>group.state!=='stopped'));
});
