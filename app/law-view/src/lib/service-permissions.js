// 权限标识仍由原生桥接和后端鉴权校验；这里仅统一已确认的默认业务许可。
export function sessionAllowsOnline(session,now=Date.now()){
  if(session?.mode!=='online'||typeof session.token!=='string')return false;
  // 服务使用带有效期的 JWT。本机只提前识别明显失效的会话，签名和账户状态仍由网关校验。
  try{
    const parts=session.token.split('.');
    if(parts.length!==3||parts.some(part=>!part))return false;
    const payload=JSON.parse(atob(parts[1].replace(/-/g,'+').replace(/_/g,'/')));
    return Number.isFinite(payload.exp)&&payload.exp*1000>now;
  }catch{return false;}
}

export const cloudAccessDenied=message=>/\b(?:UNAUTHORIZED|INVALID_TOKEN|FORBIDDEN|POINTS_INSUFFICIENT)\b|HTTP (?:401|403)\b|登录已失效|请重新登录|当前积分不足|账号没有在线核验权限/.test(message||'');

export function defaultServicePermissions(context){
  if(!context)return context;
  const legal=context.legal||{};
  const checks=context.checks||{};
  // 只补齐旧案卷缺少的字段。登录、准备和确认主张不能恢复已撤回的许可。
  const searchMissing=check=>check?.caseSearch===true&&check.caseSearchAuthorized===undefined;
  const searchChanged=Object.values(checks).some(searchMissing);
  if(context.modelTransfer!==undefined&&legal.statutes!==undefined&&legal.guidingCases!==undefined&&!searchChanged)return context;
  return {...context,modelTransfer:context.modelTransfer===undefined?true:context.modelTransfer,
    legal:{...legal,statutes:legal.statutes===undefined?true:legal.statutes,
      guidingCases:legal.guidingCases===undefined?true:legal.guidingCases},
    ...(searchChanged?{checks:Object.fromEntries(Object.entries(checks).map(([id,check])=>
      [id,searchMissing(check)?{...check,caseSearchAuthorized:true}:check]))}:{})};
}

export function migrateServicePermissions(record,documentIds){
  const ids=new Set(documentIds);
  const documents=record.documents.map(document=>{
    if(!ids.has(document.id)||!document.reviewContext)return document;
    const context=defaultServicePermissions(document.reviewContext);
    return context===document.reviewContext?document:{...document,reviewContext:context};
  });
  return documents.some((document,index)=>document!==record.documents[index])?{...record,documents}:record;
}
