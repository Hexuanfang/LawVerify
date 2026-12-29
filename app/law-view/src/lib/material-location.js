function compact(text) {
  return text.replace(/\s/g,'').replaceAll('：',':');
}

// 解析排版可能插入换行或空格，匹配时忽略这些差异，返回编辑框中的真实字符区间。
export function findTextRange(value,text) {
  const needle=compact(text||'');
  if(!needle)return null;
  const offsets=[];
  let normalized='';
  for(let index=0;index<value.length;index++){
    const character=compact(value[index]);
    if(character){normalized+=character;offsets.push(index);}
  }
  const start=normalized.indexOf(needle);
  if(start<0||normalized.indexOf(needle,start+1)>=0)return null;
  return {start:offsets[start],end:offsets[start+needle.length-1]+1};
}

export function itemRange(items,index) {
  if(index<0||index>=items.length)return null;
  const start=items.slice(0,index).reduce((sum,text)=>sum+text.length+1,0);
  return {start,end:start+items[index].length};
}

export function matchingItems(items,text) {
  const range=findTextRange(items.join('\n'),text);
  if(!range)return [];
  let offset=0;
  return items.flatMap((item,index)=>{
    const start=offset;
    offset+=item.length+1;
    return start<range.end&&start+item.length>range.start?[index]:[];
  });
}

export function pageRegions(material,page) {
  const onPage=regions=>(regions||[]).filter(region=>Number(region.locator?.page||1)===page&&region.text?.trim());
  const current=onPage(material?.regions);
  // 整页人工补录没有位置，原解析区域仍可用于匹配未改动的原文。
  if(current.length===1&&current[0].id===`manual-${page}`)return onPage(material?.previousRegions);
  return current;
}

export function regionBoxes(region) {
  const valid=box=>Array.isArray(box)&&box.length===4&&box.every(Number.isFinite)&&box[0]>=0&&box[1]>=0&&box[2]<=1&&box[3]<=1&&box[0]<box[2]&&box[1]<box[3];
  const location=region?.locator;
  const lines=Array.isArray(location?.boxes)?location.boxes.filter(valid):[];
  return lines.length?lines:valid(location?.box)?[location.box]:[];
}

export function regionsInBox(regions,area,box){
  const left=(box.left-area.left)/area.width,top=(box.top-area.top)/area.height;
  const right=(box.right-area.left)/area.width,bottom=(box.bottom-area.top)/area.height;
  return regions.filter(region=>regionBoxes(region).some(([x,y,x2,y2])=>x<right&&x2>left&&y<bottom&&y2>top));
}

export function regionSelection(regions){
  if(!regions.length)return null;
  if(regions.length===1)return {text:regions[0].text,regionId:regions[0].id};
  return {text:regions.map(region=>region.text).join('\n'),regionIds:regions.map(region=>region.id)};
}

export function selectedRegions(regions,selection){
  if(selection?.regionIds){
    const ids=new Set(selection.regionIds);
    return regions.filter(region=>ids.has(region.id));
  }
  const region=regionForSelection(regions,selection);
  return region?[region]:[];
}

export function regionAtPoint(regions,x,y) {
  let match,smallest=Infinity;
  for(const region of regions){
    for(const [left,top,right,bottom] of regionBoxes(region)){
      const area=(right-left)*(bottom-top);
      if(x>=left&&x<=right&&y>=top&&y<=bottom&&area<smallest){match=region;smallest=area;}
    }
  }
  return match;
}

export function regionForSelection(regions,selection) {
  if(!selection)return null;
  if(selection.regionId)return regions.find(region=>region.id===selection.regionId)||null;
  const needle=compact(selection.text||'');
  if(!needle)return null;
  const matches=regions.filter(region=>compact(region.text).includes(needle));
  return matches.length===1?matches[0]:null;
}

export function previewRegion(material,page,selection){
  if(selection?.unparsedRegionId)return (material?.unparsedRegions||[]).find(region=>region.id===selection.unparsedRegionId&&region.locator?.page===page)||null;
  return regionForSelection(pageRegions(material,page),selection);
}

export function previewBoxes(material,page,selection){
  if(selection?.unparsedRegionId)return regionBoxes(previewRegion(material,page,selection));
  return selectedRegions(pageRegions(material,page),selection).flatMap(regionBoxes);
}

export function selectionFromParsed(value,start,end,regions) {
  const texts=regions.map(region=>region.text);
  if(texts.length&&texts.join('\n')===value){
    let offset=0;
    const hits=[];
    for(const region of regions){
      const limit=offset+region.text.length;
      if(start===end?start>=offset&&start<=limit:start<limit&&end>offset)hits.push(region);
      offset+=region.text.length+1;
    }
    if(hits.length)return regionSelection(hits);
  }
  if(start!==end){
    const text=value.slice(start,end).trim();
    if(!text)return null;
    const region=regionForSelection(regions,{text});
    return region?regionSelection([region]):{text};
  }
  const left=start===0?0:value.lastIndexOf('\n',start-1)+1;
  const right=value.indexOf('\n',Math.max(start,end-1));
  const text=value.slice(left,right<0?value.length:right).trim();
  if(!text)return null;
  const region=regionForSelection(regions,{text});
  return region?{text:region.text,regionId:region.id}:{text};
}

export function parsedRange(value,selection,regions) {
  if(!selection)return null;
  const texts=regions.map(region=>region.text);
  if(selection.regionIds&&texts.join('\n')===value){
    const hits=selectedRegions(regions,selection);
    if(hits.length===selection.regionIds.length){
      const first=itemRange(texts,regions.indexOf(hits[0]));
      const last=itemRange(texts,regions.indexOf(hits.at(-1)));
      return {start:first.start,end:last.end};
    }
  }
  const regionIndex=selection.regionId?regions.findIndex(region=>region.id===selection.regionId):-1;
  if(regionIndex>=0&&texts.join('\n')===value)return itemRange(texts,regionIndex);
  const lines=value.split('\n');
  if(selection.lineIndices?.length&&selection.lineIndices.map(index=>lines[index]).join('\n')===selection.text){
    const first=itemRange(lines,selection.lineIndices[0]);
    const last=itemRange(lines,selection.lineIndices.at(-1));
    if(first&&last)return {start:first.start,end:last.end};
  }
  if(Number.isInteger(selection.lineIndex)&&compact(lines[selection.lineIndex]||'')===compact(selection.text))return itemRange(lines,selection.lineIndex);
  return findTextRange(value,selection.text);
}
