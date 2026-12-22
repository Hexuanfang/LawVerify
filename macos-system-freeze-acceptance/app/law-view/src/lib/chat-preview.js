import { regionBoxes } from './material-location.js';

const chatLabel=/ · 聊天(左|右)侧第 ([1-9]\d*) 条消息区域(（头像位置，身份以原件为准）)?$/;

// 分组来自解析器记录的位置和消息序号，不能通过头像内容推断发送人。
export function chatPreviewRows(regions) {
  const rows=[];
  let hasAvatar=false;
  for(const region of regions){
    const match=chatLabel.exec(region.label||'');
    const group=match?`${match[1]}-${match[2]}`:null;
    const boxes=regionBoxes(region);
    const avatar=Boolean(match?.[3]&&region.text==='[头像]'&&boxes.length===1);
    hasAvatar ||= avatar;
    const item={region,avatar,box:avatar?boxes[0]:null};
    const last=rows.at(-1);
    if(group&&last?.group===group)last.items.push(item);
    else rows.push({group,side:match?.[1],sequence:match?.[2],items:[item]});
  }
  return hasAvatar?rows:null;
}

// 按源图尺寸转换归一化原件框，保留框内的所有像素。
export function cropPixels(box,width,height) {
  if(!box||!Number.isInteger(width)||!Number.isInteger(height)||width<=0||height<=0)return null;
  if(regionBoxes({locator:{box}}).length!==1)return null;
  const [left,top,right,bottom]=box;
  const x=Math.floor(left*width),y=Math.floor(top*height);
  return {x,y,width:Math.min(width,Math.ceil(right*width))-x,height:Math.min(height,Math.ceil(bottom*height))-y};
}
