import { SuperDoc } from 'superdoc';
import { loadFile, saveWorkingFile } from './files.js';
import { referenceMark } from './review.js';
import { displayDate, displayMessageDates } from './date-input.js';
import { businessLabel } from './harness.js';

const user = { name:'LawVerify', email:'review@example.invalid' };
export const editorOptions = { user, telemetry:{enabled:false}, ui:{toolbar:false,ruler:false,comments:false,loading:false,contextMenu:false} };

export async function locateText(api,text) {
  if (!text?.trim()) return null;
  try {
    const result=await api.query.match({select:{type:'text',pattern:text},require:'exactlyOne'});
    const match=result.items?.[0];
    return match?.matchKind==='text' ? match.target : null;
  } catch { return null; }
}

// Harness 表格行以制表符保留各单元格的边界。先分别唯一定位，再核对属于同一表格行。
export async function locateAnchors(api,text) {
  const direct=await locateText(api,text);
  if(direct)return [direct];
  if(!text.includes('\t'))return [];
  const parts=text.split('\t');
  if(parts.some(value=>!value.trim()))return [];
  const targets=await Promise.all(parts.map(value=>locateText(api,value)));
  return targets.every(Boolean)?targets:[];
}

export function anchorBlockId(target) {
  return target?.blockId||target?.end?.blockId||target?.start?.blockId||'';
}

export function tableRowFor(root,targets,expectedRow) {
  if(targets.length<2)return null;
  const blocks=targets.map(target=>[...root.querySelectorAll(`[data-block-id="${CSS.escape(anchorBlockId(target))}"]`)].map(node=>{
    const cell=node.closest('[data-row-index]'),table=cell?.closest('[data-table-id]');
    return cell&&table?{cell,table,index:cell.dataset.rowIndex}:null;
  }).filter(Boolean));
  for(const first of blocks[0]){
    if(expectedRow&&Number(first.index)+1!==Number(expectedRow))continue;
    if(blocks.every(nodes=>nodes.some(row=>row.table===first.table&&row.index===first.index)))return first;
  }
  return null;
}

export async function withWord(file,work) {
  const host=document.createElement('div');
  host.className='word-job-host';
  document.body.append(host);
  let editor, timer;
  try {
    await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(new Error('文书引擎准备超时。')),30000);
      editor=new SuperDoc({...editorOptions,selector:host,document:file,documentMode:'editing',role:'editor',
        onReady:()=>resolve(),onContentError:({error})=>reject(error||new Error('文书加载失败。')),
        onException:({error})=>reject(error||new Error('文书处理失败。'))});
    });
    return await work(editor,host);
  } finally {
    clearTimeout(timer);editor?.destroy();host.remove();
  }
}

export async function reviseWord(entry,changes,caseId='') {
  const original=await loadFile(entry,true);
  const output=await withWord(original,async (editor,host)=>{
    const api=editor.activeEditor.doc;
    // 操作前验证所有旧文本唯一，避免把修改写入重复段落。
    for(const change of changes){
      const targets=await locateAnchors(api,change.before);
      if(!targets.length||targets.length>1&&(!tableRowFor(host,targets)||change.after.split('\t').length!==targets.length))throw new Error('无法唯一定位正文或对应的表格单元格：'+change.before.slice(0,24));
    }
    for(const change of changes){
      if(change.before===change.after)continue;
      const targets=await locateAnchors(api,change.before);
      if(!targets.length)throw new Error('正文位置发生变化，请重新复核。');
      const before=targets.length>1?change.before.split('\t'):[change.before],after=targets.length>1?change.after.split('\t'):[change.after];
      if(before.length!==after.length)throw new Error('请保留原表格的单元格结构。');
      for(let index=0;index<targets.length;index++){
        if(before[index]===after[index])continue;
        const target=await locateText(api,before[index]);
        if(!target)throw new Error('表格单元格位置发生变化，请重新复核。');
        const result=await api.replace({target,text:after[index]});
        if(result.success===false)throw new Error(result.failure?.message||'文书修改失败。');
      }
    }
    // 此处操作的是隔离的工作稿，所有定位及写入成功后才发布新的版本。
    return editor.export({triggerDownload:false});
  });
  return saveWorkingFile(output,entry.name,caseId);
}

const xmlEscape=value=>String(value).replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'})[char]);
const paragraph=(value,title=false)=>`<w:p>${title?'<w:pPr><w:pageBreakBefore/></w:pPr>':''}<w:r>${title?'<w:rPr><w:b/><w:sz w:val="32"/></w:rPr>':''}<w:t xml:space="preserve">${xmlEscape(value)}</w:t></w:r></w:p>`;

function conclusion(item) {
  const parts=[item.status==='pass'?'整句通过':'确认保留',displayMessageDates(item.reason)||'已确认当前表述'];
  if(item.dateChecks)parts.push(`付款到期日 ${displayDate(item.dateChecks.due)}；损失起算日 ${displayDate(item.dateChecks.loss)}`);
  if(item.linkedDate)parts.push('关联起算日 '+displayDate(item.linkedDate));
  if(item.supplement)parts.push('补充依据 '+item.supplement.title+' · '+item.supplement.detail);
  for(const ref of item.refs||[]){
    const candidate=ref.source?.status==='CANDIDATE_ONLY';
    const mark=referenceMark(item,ref);
    const role=candidate?'检索候选':ref.source?.relation==='SUPPORT'?'支持依据':'引用材料';
    const decision=mark||(candidate?'未单独标记':ref.source?.relation==='SUPPORT'?'系统支持':'待核对');
    const page=ref.page?`第 ${ref.page} 页`:'页码未提供';
    parts.push(`${role} · ${ref.title||'引用材料'} · ${ref.position||''} · ${page} · ${decision}`);
  }
  if(item.note)parts.push('核验备注 '+item.note);
  if(item.harnessResult)parts.push('系统初核 '+businessLabel(item.harnessResult.conclusion?.status));
  return parts.join('；');
}

export async function exportReviewedWord(entry,items,format,coverage=[],specialties=[]) {
  const file=await loadFile(entry,true);
  return withWord(file,async (editor,host)=>{
    const api=editor.activeEditor.doc;
    const report=paragraph('文书核验报告',true)+items.map(item=>paragraph(`${item.title} · ${conclusion(item)}`)).join('')+
      specialties.map(line=>paragraph(line)).join('')+
      paragraph('核验范围与限制')+coverage.map(row=>paragraph(row.join(' · '))).join('');
    if(format==='annotated'){
      for(const item of items){
        const targets=await locateAnchors(api,item.text);
        if(!targets.length||targets.length>1&&!tableRowFor(host,targets,item.locator?.row))throw new Error('未找到唯一批注目标，请先复核该段正文：'+item.title);
        const target=targets.at(-1);
        let result;
        const scope=item===items[0]?'；'+[...specialties,'核验范围与限制 '+coverage.map(row=>row.join(' · ')).join('；')].join('；'):'';
        try{result=await api.comments.create({target,text:conclusion(item)+scope,author:user.name,authorEmail:user.email});}
        catch(error){throw new Error('无法写入「'+item.title+'」批注，'+error.message);}
        if(result.success===false)throw new Error('无法写入核验批注。');
      }
    }else{
      // 文末是表格时，直接插入 OOXML 会落在最后一个单元格内。先在正文末尾建立独立段落。
      const boundary=await api.create.paragraph({at:{kind:'documentEnd'}});
      if(!boundary.success)throw new Error('无法在正文末尾添加核验报告。');
      const receipt=await api.insert({type:'ooxml',value:report,namespaces:{w:'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}});
      if(receipt.success===false)throw new Error(receipt.failure?.message||'无法附加核验报告。');
    }
    return editor.export({triggerDownload:false,policies:{comments:format==='annotated'?'preserve':'remove'}});
  });
}
