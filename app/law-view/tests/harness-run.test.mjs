import test from 'node:test';
import assert from 'node:assert/strict';
import { batchExecutionProgress, finishHarnessProgress, mergeHarnessProgress } from '../src/lib/harness-run.js';

test('concurrent batches stay active until their own result scopes complete',()=>{
  const started={kind:'progress',stage:'model_split',state:'started',fragment_count:2};
  const first={kind:'result',id:'f1',status:'ALL_CHECKED_SUPPORTED'};
  const second={kind:'result',id:'f2',status:'INCOMPLETE'};
  assert.deepEqual(batchExecutionProgress([started],'running'),{expected:2,returned:0,settled:false,state:'active'});
  assert.equal(batchExecutionProgress([started,first],'running').state,'active');
  assert.equal(batchExecutionProgress([started,first,second],'running').state,'partial');
  assert.equal(batchExecutionProgress([started],'cancelled').state,'stopped');
  assert.equal(batchExecutionProgress([started],'partial').state,'partial');
});

test('progress retains action order and merges model content by call and Unicode offset', () => {
  const model = {kind: 'model_output', callId: 'a', model: 'model', stage: 'model_initial', id: null};
  const first = mergeHarnessProgress(null, {version: 3, events: [
    {kind: 'batch', seq: 1, number: 1},
    {...model, seq: 2, state: 'streaming', offset: 0, text: '甲𠀀'},
    {kind: 'progress', seq: 3, stage: 'recall', state: 'started', round: 1},
  ]});
  const second = mergeHarnessProgress(first, {version: 6, events: [
    {...model, seq: 2, state: 'streaming', offset: 0, text: '甲𠀀'},
    {...model, seq: 4, state: 'streaming', offset: 2, text: '乙'},
    {...model, seq: 5, state: 'completed', offset: 3, text: ''},
    {...model, seq: 6, callId: 'b', state: 'streaming', offset: 2, text: '丙'},
  ]});
  assert.deepEqual(second.activity.map(row => row.kind), ['batch', 'model_output', 'progress', 'model_output']);
  assert.equal(second.activity[1].text, '甲𠀀乙');
  assert.equal(second.activity[1].state, 'completed');
  assert.equal(second.activity[1].gap, false);
  assert.equal(second.activity[3].gap, true);
  assert.equal(second.activity[3].missingPrefix, true);
  assert.equal(first.activity[1].text, '甲𠀀');
});

test('final checkpoint receipt reconciles fragment states even when progress stopped early', () => {
  const previous = {total: 2, activity: [{kind: 'batch'}], fragments: [{id:'f1',number:1,text:'甲',status:'ALL_CHECKED_SUPPORTED'}, {id:'f2',number:2,text:'乙'}]};
  const receipt = {items: [{fragment_id:'f1',text:'甲',result:{conclusion:{status:'ALL_CHECKED_SUPPORTED'}}},
    {fragment_id:'f2',text:'乙',result:{conclusion:{status:'INCOMPLETE'},error:'DOCUMENT_REVIEW_INTERRUPTED'}}]};
  const final = finishHarnessProgress(previous,receipt);
  assert.equal(final.fragments[1].status,'INCOMPLETE');
  assert.equal(final.fragments[1].error,'DOCUMENT_REVIEW_INTERRUPTED');
  assert.deepEqual(final.activity,previous.activity);
  assert.equal(previous.fragments[1].status,undefined);
});

test('result table shows the final receipt reason even when the claim is supported', () => {
  const previous = {fragments:[{id:'f1',number:1,text:'甲',status:'INCOMPLETE',error:'旧错误'}]};
  const receipt = {items:[{fragment_id:'f1',text:'甲',result:{conclusion:{status:'ALL_CHECKED_SUPPORTED'},
    evidence:{claims:[{verdict:'SUPPORTED',reason:'材料原文与主张一致。'}]}}}]};
  const result = finishHarnessProgress(previous,receipt);
  assert.equal(result.fragments[0].reason,'材料原文与主张一致。');
  assert.equal(result.fragments[0].error,undefined);
});
