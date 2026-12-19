const pleading=/(?:民事|刑事|行政|仲裁|二审|一审)?(?:起诉状|答辩状|反诉状|上诉状|代理词|代理意见|仲裁申请书|仲裁答辩书|仲裁反请求申请书)/;
const attachment=/证据|附件|清单|回执|判决书|裁定书|调解书|裁决书/;

export function documentHint(name){
  const title=name.replace(/\.[^.]+$/,'');
  return pleading.test(title)&&!attachment.test(title);
}

export function intakeRole(file,role,path=file.name){
  if(role==='document'&&path.includes('/')&&(!/\.docx$/i.test(file.name)||!documentHint(file.name)))return 'evidence';
  return role==='evidence'&&/\.docx$/i.test(file.name)&&documentHint(file.name)?'document':role;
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
