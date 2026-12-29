import { useEffect, useRef } from 'react';
import { regionSelection, selectedRegions, parsedRange } from '../lib/material-location.js';
import { useBoxSelection, intersects } from './useBoxSelection.jsx';

export function ParsedBlocks({value,regions,selection,onPick}){
  const root=useRef(null);
  const segmented=regions.length>0&&regions.map(region=>region.text).join('\n')===value;
  const lines=segmented?regions.map(region=>region.text):value.split('\n');
  const selected=segmented?new Set(selectedRegions(regions,selection)):new Set();
  const sourceLines=new Set(selection?.parsedLines);
  const range=selected.size||sourceLines.size?null:parsedRange(value,selection,regions);
  let offset=0;
  function pick(indices){
    if(!indices.length){onPick(null);return;}
    if(segmented)onPick(regionSelection(indices.map(index=>regions[index])));
    else onPick({text:indices.map(index=>lines[index]).join('\n'),lineIndices:indices});
  }
  const drag=useBoxSelection(box=>{
    const nodes=[...root.current.querySelectorAll('button')];
    pick(nodes.flatMap((node,index)=>lines[index].trim()&&intersects(node,box)?[index]:[]));
  });
  useEffect(()=>{
    if(selection?.origin!=='parsed')root.current.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'});
  },[selection,value]);
  return <div className="parsed-blocks" ref={root} aria-label="解析文本" {...drag.events}>
    {lines.map((line,index)=>{
      const start=offset;
      offset+=line.length+1;
      const active=selected.has(regions[index])||sourceLines.has(index)||Boolean(range&&start<range.end&&start+line.length>range.start);
      return <button type="button" key={segmented?regions[index].id:index} aria-pressed={active}
        onClick={()=>pick(line.trim()?[index]:[])}>{line||' '}</button>;
    })}
    {drag.overlay}
  </div>;
}
