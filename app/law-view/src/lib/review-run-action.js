export function reviewRunAction({ready,hasHistory,resume}) {
  const label=!ready?'查看核验准备':resume?'继续核验':hasHistory?'增量核验':'启动智能深度核验';
  return {label,forceFull:false,allowFull:Boolean(ready&&(hasHistory||resume))};
}
