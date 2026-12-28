import { useRef, useState } from 'react';

export function intersects(node,box){
  const rect=node.getBoundingClientRect();
  return rect.left<box.right&&rect.right>box.left&&rect.top<box.bottom&&rect.bottom>box.top;
}

// 选框和命中检测使用同一套视口坐标，缩放及滚动后由各预览按当前尺寸换算。
export function useBoxSelection(onBox){
  const start=useRef(null),dragged=useRef(false);
  const [frame,setFrame]=useState(null);
  function onPointerDown(event){
    if(!onBox||event.button!==0||event.pointerType==='touch')return;
    dragged.current=false;
    start.current={x:event.clientX,y:event.clientY,target:event.target,id:event.pointerId};
  }
  function onPointerMove(event){
    const point=start.current;
    if(!point||point.id!==event.pointerId||!event.buttons)return;
    const root=event.currentTarget;
    const width=Math.abs(point.x-event.clientX),height=Math.abs(point.y-event.clientY);
    if(!dragged.current&&Math.max(width,height)<5)return;
    if(!dragged.current)root.setPointerCapture(event.pointerId);
    dragged.current=true;
    const rect=root.getBoundingClientRect();
    setFrame({left:Math.min(point.x,event.clientX)-rect.left+root.scrollLeft,
      top:Math.min(point.y,event.clientY)-rect.top+root.scrollTop,width,height});
  }
  function cancel(){start.current=null;setFrame(null);}
  function onPointerUp(event){
    const point=start.current;
    if(!point||point.id!==event.pointerId)return;
    cancel();
    if(!dragged.current)return;
    onBox({left:Math.min(point.x,event.clientX),top:Math.min(point.y,event.clientY),
      right:Math.max(point.x,event.clientX)+1,bottom:Math.max(point.y,event.clientY)+1},point.target);
  }
  function onClickCapture(event){
    if(dragged.current&&event.detail){event.stopPropagation();dragged.current=false;}
  }
  return {
    events:onBox?{onPointerDown,onPointerMove,onPointerUp,onPointerCancel:cancel,onLostPointerCapture:cancel,onClickCapture}: {},
    overlay:frame&&<div aria-hidden="true" className="material-drag-box" style={frame}/>,
  };
}
