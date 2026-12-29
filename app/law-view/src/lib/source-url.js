export function sourceUrl(value){
  if(typeof value!=='string'||!/^https:\/\//i.test(value)||/[\s\\\u0000-\u001f\u007f]/.test(value))return null;
  const url=URL.canParse(value)?new URL(value):null;
  if(!url||url.username||url.password||url.port||!url.hostname.includes('.')||
    /^(?:\d+\.){3}\d+$|\.localhost\.?$/i.test(url.hostname))return null;
  return url.href;
}

export function sourceUrls(text){
  return (text?.match(/https:\/\/[^\s<>"“”‘’。，、；：！？（）【】《》]+/gi)||[])
    .map(value=>value.replace(/[.,;!?]+$/,''))
    .filter(sourceUrl);
}
