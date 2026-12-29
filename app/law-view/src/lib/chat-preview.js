import { regionBoxes } from './material-location.js';

const chatLabel=/ · 聊天(左|右)侧第 ([1-9]\d*) 条消息区域(（头像位置，身份以原件为准）)?$/;
const chatTime=/^(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|今天|昨天|前天|星期[一二三四五六日天])?\s*(?:上午|下午|晚上|凌晨)?\s*\d{1,2}:\d{2}(?::\d{2})?$/;

function messageStyle(item,avatar){
  const text=item.region.text.trim();
  if(/^引用[：:]/.test(text))return 'quote';
  if(/^(?:微信)?转账(?:\s*[：:]?\s*[¥￥]?\s*\d[\d,.]*\s*元?|$)/.test(text))return 'transfer';
  // 头像上方的短行单独排版，保留原文，不以此认定发送人。
  const box=regionBoxes(item.region)[0];
  if(avatar&&box&&box[3]<=avatar[1]&&avatar[1]-box[3]<.045&&text.length<=24&&!text.includes('\n'))return 'caption';
  return 'text';
}

// 分组来自解析器记录的位置和消息序号，不能通过头像内容推断发送人。
export function chatPreviewRows(regions) {
  const rows=[];
  let hasMessages=false;
  for(const region of regions){
    const match=chatLabel.exec(region.label||'');
    const group=match?`${match[1]}-${match[2]}`:null;
    const boxes=regionBoxes(region);
    const avatar=Boolean(match?.[3]&&region.text==='[头像]'&&boxes.length===1);
    hasMessages ||= avatar||Boolean(group&&region.text!=='[头像]');
    const item={region,avatar,box:avatar?boxes[0]:null};
    const last=rows.at(-1);
    if(group&&last?.group===group)last.items.push(item);
    else rows.push({group,side:match?.[1],sequence:match?.[2],items:[item]});
  }
  if(!hasMessages)return null;
  for(const row of rows){
    const avatar=row.items.find(item=>item.avatar)?.box;
    for(const item of row.items){
      if(item.avatar)continue;
      item.style=row.group?messageStyle(item,avatar):chatTime.test(item.region.text.trim())?'time':'context';
    }
  }
  return rows;
}

// 按源图尺寸转换归一化原件框，保留框内的所有像素。
export function cropPixels(box,width,height) {
  if(!box||!Number.isInteger(width)||!Number.isInteger(height)||width<=0||height<=0)return null;
  if(regionBoxes({locator:{box}}).length!==1)return null;
  const [left,top,right,bottom]=box;
  const x=Math.floor(left*width),y=Math.floor(top*height);
  return {x,y,width:Math.min(width,Math.ceil(right*width))-x,height:Math.min(height,Math.ceil(bottom*height))-y};
}
