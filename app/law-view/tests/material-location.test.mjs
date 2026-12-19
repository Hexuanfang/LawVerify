import assert from 'node:assert/strict';
import test from 'node:test';
import { findTextRange, matchingItems, pageRegions, parsedRange, regionAtPoint, regionBoxes, selectionFromParsed } from '../src/lib/material-location.js';

test('parsed text matches a complete source across layout spaces and keeps UTF-16 offsets',()=>{
  const value='标题😀\n第 一 条\n金额： 100 元';
  const range=findTextRange(value,'第一条金额:100元');
  assert.equal(value.slice(range.start,range.end),'第 一 条\n金额： 100 元');
  assert.deepEqual(matchingItems(['签收日期','2025 年 3 月 18 日'],'签收日期2025年3月18日'),[0,1]);
  assert.equal(findTextRange('重复\n重复','重复'),null);
});

test('duplicate parsed regions preserve their position and scan geometry',()=>{
  const regions=[
    {id:'first',text:'重复',locator:{page:1,box:[.1,.2,.4,.3]}},
    {id:'second',text:'重复',locator:{page:1,boxes:[[.1,.5,.4,.6],[.1,.6,.3,.7]]}},
  ];
  const value='重复\n重复';
  assert.deepEqual(selectionFromParsed(value,4,4,regions),{text:'重复',regionId:'second'});
  assert.deepEqual(parsedRange(value,{text:'重复',regionId:'second'},regions),{start:3,end:5});
  assert.equal(regionAtPoint(regions,.2,.65)?.id,'second');
  assert.equal(regionAtPoint(regions,.9,.65),undefined);
  assert.equal(regionBoxes(regions[1]).length,2);
  assert.deepEqual(regionBoxes({locator:{box:[0,0,2,1]}}),[]);
  assert.deepEqual(pageRegions({regions:[{id:'manual-1',text:'修正',locator:{page:1}}],previousRegions:regions},1),regions);
});
