import test from 'node:test';
import assert from 'node:assert/strict';
import {reviewRunAction} from '../src/lib/review-run-action.js';

test('ordinary verification explicitly selects safe incremental execution and retains full review',()=>{
  assert.deepEqual(reviewRunAction({ready:true,hasHistory:true,resume:false}),
    {label:'增量核验',forceFull:false,allowFull:true});
  assert.deepEqual(reviewRunAction({ready:true,hasHistory:true,resume:true}),
    {label:'继续核验',forceFull:false,allowFull:true});
  assert.deepEqual(reviewRunAction({ready:true,hasHistory:false,resume:false}),
    {label:'启动智能深度核验',forceFull:false,allowFull:false});
  assert.deepEqual(reviewRunAction({ready:false,hasHistory:true,resume:true}),
    {label:'查看核验准备',forceFull:false,allowFull:false});
});
