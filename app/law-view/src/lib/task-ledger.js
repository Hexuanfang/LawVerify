export const taskStorageKey='lawverify.tasks.v1';
export const taskKey=(caseId,documentId,kind)=>JSON.stringify([caseId,documentId||null,kind]);
export const taskStatusLabels={running:'进行中',restoring:'检查后台任务',paused:'已暂停',failed:'待重试',partial:'部分完成',complete:'已完成',confirmation:'待确认',stale:'输入已变化'};

export function restoreTasks(storage){
  try{return Object.fromEntries(Object.entries(JSON.parse(storage.getItem(taskStorageKey)||'{}')).map(([key,row])=>[key,{...row,state:row.state==='running'?'restoring':row.state}]));}catch{return {};}
}

export function persistTasks(storage,rows){try{storage.setItem(taskStorageKey,JSON.stringify(rows));}catch{/* 当前任务仍可从工作台继续。 */}}

export function updateTask(rows,identity,patch){
  const key=taskKey(identity.caseId,identity.documentId,identity.kind);
  return {...rows,[key]:{...rows[key],...patch,identity,key,updatedAt:new Date().toISOString()}};
}

export function preparationFailure(active,issue){
  const message=issue?.message||String(issue);
  return {
    task:{state:active?'failed':'paused',message},
    preparation:{state:active?'error':'paused',
      error:active?message:'已保存的材料和准备产物会在继续时复用。',cancellable:false}
  };
}

function currentTaskInput(task,revision,document,online){
  const identity=task?.identity;
  const hash=document?.workingFile?.hash||document?.workingFileId||document?.file?.hash||null;
  return identity?.runId&&identity.revision===revision&&identity.documentId===(document?.id||null)&&identity.hash===hash&&identity.allowOnline===online;
}

export function reusableJob(task,revision,document,online){
  return task?.jobId&&['restoring','running'].includes(task.state)&&currentTaskInput(task,revision,document,online)?task:null;
}

export function resumableReviewTask(task,revision,document,online){
  return task?.identity?.kind==='review'&&['restoring','running','paused','failed','partial'].includes(task.state)&&currentTaskInput(task,revision,document,online)?task:null;
}
