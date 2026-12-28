const pleading=/(?:民事|刑事|行政|仲裁|二审|一审)?(?:起诉状|答辩状|反诉状|上诉状|代理词|代理意见|仲裁申请书|仲裁答辩书|仲裁反请求申请书)/;
const attachment=/证据|附件|清单|回执|判决书|裁定书|调解书|裁决书/;

// 入卷可保存原件的格式包括可直接解析和可人工补录的文书、表格、图片及文本。
export const intakeFileAccept='.docx,.doc,.pdf,.png,.jpg,.jpeg,.webp,.gif,.bmp,.svg,.tif,.tiff,.xlsx,.xls,.csv,.txt,.md,.json,.log';
export const acceptsIntakeFile=file=>Boolean(file?.size&&intakeFileAccept.split(',').includes('.'+file.name.split('.').at(-1).toLowerCase())&&file.name.includes('.'));

export function documentHint(name){
  const title=name.replace(/\.[^.]+$/,'');
  return pleading.test(title)&&!attachment.test(title);
}

export function intakeRole(file,role,path=file.name){
  if(role==='document'&&path.includes('/')&&(!/\.docx$/i.test(file.name)||!documentHint(file.name)))return 'evidence';
  return role==='evidence'&&/\.docx$/i.test(file.name)&&documentHint(file.name)?'document':role;
}

export const hasUsableMaterial=material=>Boolean(material.parsedText?.trim()||material.regions?.some(row=>row.text?.trim())||Object.values(material.parsedByPage||{}).some(Boolean)||material.pages?.some(page=>page?.length));
export const needsMaterialParsing=material=>material.evidenceScope!=='exclude'&&material.parseRevision===0&&['queued','error'].includes(material.status)&&!hasUsableMaterial(material);

function missingParsedText(material){
  return material.status==='ready'&&material.parseRevision>0&&!hasUsableMaterial(material);
}

export function materialProgress(materials){
  return {
    available:materials.filter(hasUsableMaterial).length,
    missing:materials.filter(missingParsedText).length
  };
}

export function materialStatus(material){
  const usable=hasUsableMaterial(material);
  if(usable){
    if(material.status==='error'||material.requiresManualInput||material.unparsedRegions?.length||
      material.warnings?.includes('部分内容解析失败，请核对原件。')||
      material.coverage?.gaps?.some(gap=>!material.parsedByPage?.[gap.page]?.trim()))return {label:'可用 · 待补录',tone:'warn'};
    return {label:'完整',tone:'ok'};
  }
  if(material.status==='error'&&material.parseRevision>0)return {label:'解析失败',tone:'error'};
  if(missingParsedText(material))return {label:'原文待恢复',tone:'idle'};
  return {label:'待解析',tone:'idle'};
}

// 原型允许部分解析的材料继续核验，完全没有可用内容的已选材料须先处理。
export const materialBlocksPlan=material=>material.evidenceScope!=='exclude'&&['idle','error'].includes(materialStatus(material).tone);

const normalizedPages=pages=>[...new Set(pages||[])].sort((a,b)=>a-b);
const samePages=(left,right)=>JSON.stringify(normalizedPages(left))===JSON.stringify(normalizedPages(right));

// 目录修改一次提交；材料身份和原件格式保持原快照字段。
export function applyMaterialDraft(record,changes,restrictions=[]){
  let invalidates=false;
  const materials=record.materials.map(material=>{
    const patch=changes[material.id];if(!patch)return material;
    const restriction=restrictions.find(row=>row.materialId===material.id);
    const next={...material};
    if(patch.type!==undefined)next.type=patch.type;
    if(patch.group!==undefined)next.group=patch.group;
    const scopeEdited=patch.evidenceScope!==undefined||patch.evidenceExcludedPages!==undefined;
    if(scopeEdited&&!restriction?.locked){
      const mode=patch.evidenceScope??material.evidenceScope??'auto';
      const pages=normalizedPages(patch.evidenceExcludedPages??material.evidenceExcludedPages);
      const previousMode=material.evidenceScope??'auto';
      const match=mode==='include'&&(mode!==previousMode||restriction?.excluded||!samePages(pages,material.evidenceExcludedPages))?
        restriction?.matchKey??material.evidenceScopeMatch:mode==='include'?material.evidenceScopeMatch:undefined;
      if(mode!==previousMode||!samePages(pages,material.evidenceExcludedPages)||match!==material.evidenceScopeMatch){
        next.evidenceScope=mode;next.evidenceExcludedPages=pages;next.evidenceScopeMatch=match;
        invalidates=true;
      }
    }
    if(next.type!==material.type)invalidates=true;
    return next.type!==material.type||next.group!==material.group||next.evidenceScope!==material.evidenceScope||
      next.evidenceScopeMatch!==material.evidenceScopeMatch||!samePages(next.evidenceExcludedPages,material.evidenceExcludedPages)?next:material;
  });
  if(materials.every((row,index)=>row===record.materials[index]))return {record,invalidates:false};
  const next={...record,materials};
  return {record:invalidates?staleEvidenceReview(next):next,invalidates};
}

export function staleEvidenceReview(record){
  return {...record,documents:record.documents.map(doc=>record.items.some(item=>item.docId===doc.id)?
    {...doc,phase:'awaiting',evidenceScopeStale:true}:doc)};
}

export function invalidateExcludedEvidence(record,results){
  const affected=new Set(results.filter(({result})=>result.indexGeneration&&
    result.materialScope?.some(row=>row.excluded||row.pages?.length)&&
    record.harnessReceipts?.[result.documentId]?.scope?.index_generation!==result.indexGeneration)
    .map(({result})=>result.documentId));
  const documents=record.documents.map(doc=>affected.has(doc.id)&&record.items.some(item=>item.docId===doc.id)&&!doc.evidenceScopeStale?
    {...doc,phase:'awaiting',evidenceScopeStale:true}:doc);
  return documents.some((doc,index)=>doc!==record.documents[index])?{...record,documents}:record;
}
