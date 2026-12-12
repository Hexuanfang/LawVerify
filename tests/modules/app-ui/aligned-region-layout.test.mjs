import assert from 'node:assert/strict';
import test from 'node:test';
import { alignedRegionLayout, mapAlignedOffset } from '../../../app/src/features/materials/aligned-region-layout.mjs';

test('密集 OCR 行按实际高度避让，后续有空间的行回到原位', () => {
  const regions = [0.1,0.103,0.104,0.6,0.99].map(top => ({ box:[0,top,1,1] }));
  const { points, height } = alignedRegionLayout(regions,1000,[20,42,25,17,31],4);
  assert.deepEqual(points.map(row => row.text), [100,124,170,600,990]);
  assert.equal(height,1021);
  assert.equal(mapAlignedOffset(points,103,'source','text'),124);
  assert.equal(mapAlignedOffset(points,124,'text','source'),103);
});

test('同高区域映射单调，点选时仍可分别定位', () => {
  const points = [{ source:100,text:100 },{ source:100,text:132 },{ source:200,text:200 }];
  assert.equal(mapAlignedOffset(points,100,'source','text'),100);
  assert.equal(mapAlignedOffset(points,116,'text','source'),100);
  assert.equal(mapAlignedOffset(points,160,'source','text'),160);
});
