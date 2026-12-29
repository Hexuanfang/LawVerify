import assert from 'node:assert/strict';
import test from 'node:test';
import { chatPreviewRows, cropPixels } from '../src/lib/chat-preview.js';

const item=(id,text,side,group,avatar=false,box=[.1,.2,.3,.4])=>({
  id,text,locator:{page:1,boxes:[box]},
  label:`第 1 页 · #/texts/${id}${side?` · 聊天${side}侧第 ${group} 条消息区域${avatar?'（头像位置，身份以原件为准）':''}`:''}`,
});

test('avatar source crop keeps named authors, message order, quote and transfer in their original groups',()=>{
  const regions=[item('0','09:10'),item('1','甲某','左',1),item('2','[头像]','左',1,true),
    item('3','合同款','左',1),item('4','[头像]','右',2,true,[.8,.4,.9,.5]),
    item('5','已支付','右',2),item('6','甲某：合同款','右',2),item('7','转账100元','右',2)];
  const rows=chatPreviewRows(regions);
  assert.deepEqual(rows.map(row=>row.items.map(entry=>entry.region.id)),[['0'],['1','2','3'],['4','5','6','7']]);
  assert.deepEqual(rows.slice(1).map(row=>row.side),['左','右']);
  assert.deepEqual(rows.flatMap(row=>row.items.filter(entry=>entry.avatar).map(entry=>entry.region.id)),['2','4']);
  assert.deepEqual(rows[2].items[0].box,[.8,.4,.9,.5]);
  assert.equal(rows[2].items[3].region.text,'转账100元');
});

test('a literal avatar string or missing source coordinates cannot be presented as an original avatar',()=>{
  assert.equal(chatPreviewRows([item('0','[头像]'),item('1','[头像]','左',1)]),null);
  assert.equal(chatPreviewRows([item('2','[头像]','左',1,true,[0,0,2,1])]),null);
  const rows=chatPreviewRows([item('0','[头像]','左',1,true),item('1','[头像]','左',1)]);
  assert.equal(rows[0].items[0].avatar,true);
  assert.equal(rows[0].items[1].avatar,false);
});

test('chat styling follows message labels, source geometry and explicit text without inventing avatars',()=>{
  const regions=[item('0','09:10'),item('1','甲某','左',1,false,[.2,.16,.3,.19]),
    item('2','[头像]','左',1,true),item('3','请付款100元','左',1),
    item('4','已支付100元','右',2),item('5','引用：请付款100元','右',2),item('6','转账100元','右',2)];
  const rows=chatPreviewRows(regions);
  assert.deepEqual(rows.map(row=>row.items.map(entry=>entry.style)),[
    ['time'],['caption',undefined,'text'],['text','quote','transfer'],
  ]);
  assert.equal(rows[2].items.some(entry=>entry.avatar),false);
  assert.deepEqual(chatPreviewRows(regions.slice(4))[0].items.map(entry=>entry.region),regions.slice(4));
  assert.equal(chatPreviewRows([item('7','转账100元')]),null);
});

test('crop is bounded to the source pixel dimensions and preserves partial boundary pixels',()=>{
  assert.deepEqual(cropPixels([.11,.22,.31,.42],101,203),{x:11,y:44,width:21,height:42});
  assert.deepEqual(cropPixels([.8,.8,1,1],101,203),{x:80,y:162,width:21,height:41});
  assert.equal(cropPixels([0,0,2,1],101,203),null);
  assert.equal(cropPixels([0,0,1,1],0,203),null);
});
