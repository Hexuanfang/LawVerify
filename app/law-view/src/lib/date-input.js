export const validDate=value=>/^\d{4}-\d{2}-\d{2}$/.test(value)&&Number.isFinite(Date.parse(value))&&new Date(value).toISOString().slice(0,10)===value;

const twoDigits=value=>String(value).padStart(2,'0');
const calendarDay=(year,month,day)=>[year,twoDigits(month),twoDigits(day)].join('/');

export function displayDate(value){
  if(value==null)return '';
  const text=String(value);
  const parts=text.match(/^(\d{4})[./-](\d{1,2})[./-](\d{1,2})$/)||
    text.match(/^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$/);
  return parts?calendarDay(...parts.slice(1)):text;
}

// 只用于系统提示中的完整日期，原文和来源摘录按原样展示。
export function displayMessageDates(value){
  if(typeof value!=='string')return value;
  return value.replace(/(?<![\d/])(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)(?![\d/])/g,displayDate);
}
export const inputDate=value=>value.replaceAll('/','-');

// 历史记录含已按本地时间保存的日期和带时区的时间戳。
export function displayDateTime(value){
  if(value==null||value==='')return '';
  const local=typeof value==='string'&&value.match(/^(\d{4})[/-](\d{1,2})[/-](\d{1,2})(\s.*)?$/);
  if(local)return calendarDay(local[1],local[2],local[3])+(local[4]||'');
  const date=new Date(value);
  if(!Number.isFinite(date.getTime()))return String(value);
  const day=calendarDay(String(date.getFullYear()).padStart(4,'0'),date.getMonth()+1,date.getDate());
  return day+' '+[date.getHours(),date.getMinutes(),date.getSeconds()].map(twoDigits).join(':');
}
