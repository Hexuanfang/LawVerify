const COMPANION_SIZE_LIMIT=8*1024*1024;

function fitsCompanion(entry){
  const bytes=entry.file?.size??entry.bytes;
  return Number.isFinite(bytes)&&bytes>0&&bytes<=COMPANION_SIZE_LIMIT;
}

export async function parseMaterialQueue(entries,{parse,commit,active=()=>true}){
  for(let index=0;index<entries.length&&active();){
    const second=entries[index+1];
    const companion=second&&fitsCompanion(second)?1:second&&fitsCompanion(entries[index])?0:-1;
    const batch=entries.slice(index,index+(companion<0?1:2));
    const requests=batch.map((entry,position)=>Promise.resolve().then(()=>parse(entry,index+position,position===companion))
      .then(value=>({value}),error=>({error,failed:true})));
    try{
      // 原件各自解析，案卷快照始终按原有材料顺序写入。
      for(const [position,entry] of batch.entries()){
        const result=await requests[position];
        if(result.failed)throw result.error;
        await commit(entry,result.value,index+position);
      }
    }finally{
      // 暂停或写入失败后等待已派发工作退出，再允许后续任务启动。
      await Promise.all(requests);
    }
    index+=batch.length;
  }
}
