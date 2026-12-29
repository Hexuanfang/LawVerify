// 旧准备记录可能没有清单或质证类型。仅在没有明确类型时采用文件名提示。
export function evidenceDocumentType(document){
  const name=(document.title||document.name||document.file?.name||'').replace(/\s/g,'');
  const list=/证据(?:清单|目录)|举证清单/.test(name);
  const cross=/质证(?:意见|词)/.test(name);
  if(list&&cross)return '';
  return list?'证据清单':cross?'质证意见':'';
}

export function planDocumentType(document,upstream,prior){
  const known=type=>type&&type!=='待识别'?type:'';
  return known(prior?.documentType)||known(document.documentType)||known(upstream?.documentType)||
    known(document.reviewContext?.documentType)||evidenceDocumentType(document);
}

export function planCaseNumber(value){
  if(typeof value!=='string')return value;
  return value.replace(/号\s*(?:案由|承办法官|审判长|法院|原告|被告)\s*[:：].*$/u,'号');
}
