import {reviewDisplayMessage} from './harness.js';
import {materialStatus} from './material-scope.js';

const messages={
  UNAUTHORIZED:'请重新登录后解析此材料。',INVALID_TOKEN:'登录已失效，请重新登录。',
  FORBIDDEN:'当前账号没有在线核验权限。',POINTS_INSUFFICIENT:'当前积分不足，请充值后重试。',
  TIMEOUT:'材料解析超时，请稍后重试。',NETWORK_ERROR:'未收到完整的云端识别结果，请检查网络。',
  '云端解析未完成（not_sent）':'识别请求未发出，请检查账号权限和网络连接。',
  '云端解析未完成（rejected）':'云端拒绝了识别请求。',
  '云端解析未完成（unknown）':'未收到完整回执，云端识别结果尚无法确认。',
  '云端解析未完成（missing_api_key）':'缺少云端识别凭据，请重新登录。',
};

export function materialMessage(value){
  const text=typeof value==='string'?value.trim():'';
  if(Object.hasOwn(messages,text))return messages[text];
  return reviewDisplayMessage(text);
}

// 同一页优先展示可定位的区域原因，避免又列出整页缺少文字的通用提示。
export function materialIssues(material,attemptError=''){
  const state=materialStatus(material);
  const notes=attemptError?[attemptError]:[],locations=[];
  let summary=attemptError;
  if(state.tone!=='ok'){
    const error=materialMessage(material.error);
    if(error&&error!=='材料需要补充识别或补录。'){
      notes.push(error);
      summary||=error;
    }
    const gaps=new Map((material.coverage?.gaps||[]).map(gap=>[gap.page,materialMessage(gap.reason)]));
    for(const [index,region] of (material.unparsedRegions||[]).entries()){
      const page=region.locator?.page;
      const reason=materialMessage(region.reason)||gaps.get(page)||'此处未能识别，请对照原件补录。';
      locations.push({page,regionId:region.id,label:`${page?'第 '+page+' 页 · ':''}区域 ${index+1}`,reason});
    }
    for(const {page} of locations)gaps.delete(page);
    for(const [page,reason] of gaps){
      if(!material.parsedByPage?.[page]?.trim())locations.push({page,label:`第 ${page} 页`,reason:reason||'未定位到可检索文字'});
    }
    for(const warning of Array.isArray(material.warnings)?material.warnings:[]){
      const text=materialMessage(warning);
      if(!text||locations.some(item=>item.reason===text))continue;
      if(locations.length&&/^(GLM-OCR 存在待补录区域|材料没有可检索文字|部分内容解析失败，请核对原件)/.test(text))continue;
      notes.push(text);
    }
    if(!notes.length&&!locations.length){
      if(state.tone==='warn')notes.push('已有部分可用原文，解析记录未注明待补录位置，请对照原件核实。');
      else if(state.tone==='error'||material.requiresManualInput)notes.push('未提取到可检索文字，请重新解析或对照原件补录。');
      else if(material.status==='ready')notes.push('案卷中有解析记录，但缺少原文，请重新解析或补录。');
    }
  }
  const first=locations[0];
  summary||=first?`${first.page?'第 '+first.page+' 页 · ':''}${first.reason}`:notes[0]||'';
  return {summary,notes:[...new Set(notes)],locations};
}
