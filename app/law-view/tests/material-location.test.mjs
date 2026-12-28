import assert from 'node:assert/strict';
import test from 'node:test';
import { findTextRange, matchingItems, pageRegions, parsedRange, regionAtPoint, regionBoxes, selectionFromParsed, regionsInBox, regionSelection, previewBoxes } from '../src/lib/material-location.js';

test('box selection follows scaled page coordinates, skips gaps and preserves repeated region IDs',()=>{
  const regions=[
    {id:'one',text:'重复',locator:{page:1,box:[.1,.1,.5,.2]}},
    {id:'two',text:'重复',locator:{page:1,box:[.1,.3,.5,.6],boxes:[[.1,.3,.5,.4],[.1,.5,.5,.6]]}},
    {id:'three',text:'其他',locator:{page:1,box:[.6,.2,.9,.4]}},
  ];
  const area={left:120,top:80,width:400,height:600};
  const hit=regionsInBox(regions,area,{left:175,top:170,right:230,bottom:300});
  const selection=regionSelection(hit);
  assert.deepEqual(selection.regionIds,['one','two']);
  assert.deepEqual(previewBoxes({regions},1,selection),[regions[0].locator.box,...regions[1].locator.boxes]);
  assert.deepEqual(regionsInBox(regions,area,{left:175,top:330,right:230,bottom:360}),[]);
  assert.deepEqual(previewBoxes({regions},2,selection),[]);
  const value='重复\n重复\n其他';
  assert.deepEqual(selectionFromParsed(value,1,4,regions),selection);
  assert.deepEqual(parsedRange(value,selection,regions),{start:0,end:5});
});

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
