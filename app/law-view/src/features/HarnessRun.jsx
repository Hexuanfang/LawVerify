import {useLayoutEffect,useRef} from 'react';
import {Button,Icon} from '../components/ui.jsx';
import {claimExecutionSummary,pendingReviewDocuments,reviewDisplayMessage} from '../lib/harness.js';
import {caseDocuments,workingDocumentLabel} from '../lib/case-documents.js';
import {savedApprovalProgress} from '../lib/claim-approval.js';
import {TaskHeading} from '../components/TaskHeading.jsx';
import {ReviewFindings} from './ReviewFindings.jsx';
import {reviewFindings} from '../lib/review-findings.js';
import {preparationPhaseName,preparationPhaseAmount} from '../components/TaskProgress.jsx';
import {preparationGroups} from '../lib/preparation-progress.js';
import {VerificationDocument,VerificationDocumentProvider} from './VerificationDocument.jsx';

const labels={
  staging:'准备案卷',load_prepared:'加载准备产物',harness_start:'启动智能核验',verification:'逐段核验',
  accepted:'提交核验',fragment:'段落核验',model_split:'拆分待证事实',model_initial:'初次证据核验',
  recall:'补充证据召回',model_reassess:'证据再核验',legal_sources:'法源核验',
};
const states={started:'进行中',completed:'已完成',failed:'失败',invalid:'输入无效'};
const runStates={running:'正在核验',recovering:'等待服务恢复',cancelling:'正在暂停',saving:'保存核验回执',complete:'本份回执已保存',partial:'部分核验未完成',cancelled:'任务已暂停',failed:'核验待重试'};
const resumeLabels={complete:'核验下一份文书',partial:'重试未完成项',cancelled:'从检查点继续',failed:'重试核验'};

export function VerificationRunPage({record,document,verifying,preparingClaims,children}){
  const main=useRef(null);
  useLayoutEffect(()=>{main.current?.scrollTo({top:0});},[verifying,preparingClaims,record.id,document?.id]);
  const preview=!verifying&&preparingClaims&&document;
  const screen=<div className={'harness-screen'+(preview?' running-with-document':'')}>
    {preview&&<VerificationDocument/>}
    <main ref={main} className={verifying?'harness-main':'harness-main preparing'}>{children}</main>
  </div>;
  if(verifying)return screen;
  return <VerificationDocumentProvider key={document?.id} document={document}>{screen}</VerificationDocumentProvider>;
}

export function SavedVerificationPage({record,row,onContinue,onGo,onDocument,action}){
  const receipt=record.harnessReceipts?.[row?.document.id];
  const saved=Boolean(receipt&&!row.stale);
  const items=row?.items||[];
  const available=Boolean(items.length&&!row?.stale);
  const findings=row?reviewFindings(record,[row]):[];
  const documentLabel=row?workingDocumentLabel(row.document):record.title;
  const approvals=savedApprovalProgress(row?.document.reviewContext);
  const legalPending=findings.some(finding=>finding.category==='legal');
  const pendingClaims=saved&&claimExecutionSummary(receipt.claimReview);
  const checkpoint=saved&&!row.partial&&!pendingClaims?100:saved?null:0;
  const stages=[
    ['材料投影和版本化建库',Boolean(saved&&receipt.scope?.index_generation)],
    ['文书主张拆解与复核',Boolean(row?.document.reviewContext?.confirmed)],
    ['证据关联与反证重排',Boolean(saved&&items.some(item=>item.refs?.some(ref=>ref.kind==='evidence')))],
    ['深度核验与法源查询',Boolean(saved&&!row.partial)],
    ['保存当前版本回执',saved],
  ];
  return <div className="page saved-verification-page">
    <TaskHeading title="智能核验" status={pendingClaims?'主张核验未完成':saved?'当前回执已保存':action?.label||'等待核验'} tone={pendingClaims?'amber':saved?'green':'blue'}
      documentName={documentLabel} progress={saved&&(checkpoint==null?'已保存部分进度':`已保存 ${checkpoint}%`)}>
      {action&&<Button primary icon="arrow" onClick={onContinue}>{action.button}</Button>}
    </TaskHeading>
    <div className="cols saved-verification-columns">
      <div className="stack">
        {pendingClaims&&<p className="workflow-risk-banner">{pendingClaims}</p>}
        {(approvals||saved&&receipt.claimReview)&&<p className="muted">{approvals&&<>已批准 {approvals.done} {approvals.grouped?'组主张':'项核验'}{approvals.grouped&&<>（{approvals.approvedChecks} 项核验）</>}</>}{saved&&receipt.claimReview&&<>{approvals?' · ':''}回执 {receipt.claimReview.checks.length} 项核验</>}</p>}
        {(!record.demo||!available||saved)&&<section className="panel"><div className="pad saved-verification-summary">
          <div className="between"><div><h2>{saved?'本份回执已保存':available?'当前核验事项':'等待核验'}</h2><p className="muted">{saved?'当前回执可用于律师复核，未核事项单独保留。':available?'查看当前工作稿的有效结果和待复核事项。':'等待当前文书的有效核验回执。'}</p></div><strong className="verification-percentage">{checkpoint==null?'部分':`${checkpoint}%`}</strong></div>
          <progress className="prototype-native-progress" aria-label="已保存核验检查点" max={100} value={checkpoint??undefined}/><p className="small-text checkpoint-label">已保存检查点 {checkpoint==null?'部分完成':`${checkpoint}%`} · 当前文书版本 {documentLabel.split(' · ').at(-1)}</p>
        </div>{stages.map(([label,complete],index)=><div className={'run-step '+(complete?'done':'')} key={label}><span className="node">{complete?<Icon name="check"/>:index+1}</span><div><b>{label}</b></div><span className={'status '+(complete?'green':'')}>{complete?'已保存':'等待'}</span></div>)}</section>}
        <ReviewFindings findings={findings} limit={3} title="当前有效回执中的风险" description="只显示当前工作稿已保存且可复核的结果。" onGo={onGo} onDocument={onDocument}/>
      </div>
      <aside className="stack"><section className="panel"><header className="panel-head"><h2>执行记录</h2></header><div className="pad"><div className="event-log">{saved?<><div><Icon name="clock" size={14}/> 当前工作稿的有效核验回执已保存</div>{legalPending&&<div><Icon name="clock" size={14}/> 法源查询仍有待核范围</div>}{row?.partial&&<div><Icon name="clock" size={14}/> 部分事项尚未执行或返回</div>}</>:<p>当前任务未启动。</p>}</div></div></section>
        <section className="panel"><header className="panel-head"><h2>结果与用量</h2></header><div className="pad"><div className="service-row"><span>本地检索资源</span><span className="status green">{record.demo?'示例可用':'可用'}</span></div>{legalPending&&<div className="service-row"><span>法源查询结果</span><span className="status amber">部分待核</span></div>}<div className="service-row"><span>实际扣费</span><b>{record.demo?'0（演示）':'以账户积分记录为准'}</b></div></div></section></aside>
    </div>
  </div>;
}

export function HarnessRunContent({record,task,onCancel,onResume,onContinue,onGo,onDocument}){
  const {state,progress,documentTitle,message}=task;
  const fragments=progress?.fragments||[],restored=!progress?.total&&!task.bindingPreparation?task.savedProgress:null;
  const completed=restored?.done||fragments.filter(row=>row.status).length,total=progress?.total||restored?.total||0;
  const running=['running','recovering','cancelling','saving'].includes(state);
  const events=(progress?.activity||[]).filter(row=>row.kind!=='model_output'&&Object.hasOwn(labels,row.stage));
  const row=caseDocuments(record,true).find(row=>row.document.id===task.documentId);
  const saved=Boolean(record.harnessReceipts?.[task.documentId]&&row&&!row.stale);
  const findings=saved?reviewFindings(record,[row]):[];
  const phase=progress?.phase?.stage;
  const started=Boolean(phase&&phase!=='staging'||events.length);
  const returned=total>0&&completed===total;
  const evidenceStarted=events.some(event=>['model_initial','recall','model_reassess'].includes(event.stage));
  const researching=phase==='legal_research'&&progress.phase.done===0&&running;
  const completing=phase==='claim_completion'&&running;
  const legalStarted=events.some(event=>event.stage==='legal_sources');
  const stages=[
    ['材料投影和版本化建库',started?'done':'active'],
    ['文书主张拆解与复核',row?.document.reviewContext?.confirmed?'done':started?'active':'waiting'],
    ['证据关联与反证重排',returned?'done':evidenceStarted?'active':'waiting'],
    completing?['正在比对主张与已有核验结果','active']:researching?['正在检索法源并分析争点','active']:['深度核验与法源查询',returned&&!['partial','failed','recovering'].includes(state)?'done':legalStarted?'active':'waiting'],
    ['保存当前版本回执',saved?'done':state==='saving'?'active':'waiting'],
  ];
  const binding=task.bindingPreparation;
  const prepPhase=task.preparationProgress?.phase||(binding?task.savedProgress:null);
  const prepAmount=preparationPhaseAmount(prepPhase);
  if(binding){
    const current=preparationGroups.findIndex(group=>group.stages.includes(prepPhase?.stage));
    for(let i=0;i<3;i++)stages[i][1]=i<current?'done':i===current||i===0&&current<0?'active':'waiting';
    if(current>=3)stages[2][1]='done';
    stages[3][1]='waiting';stages[4][1]='waiting';
  }
  const bindingGroup=preparationGroups.findIndex(group=>group.stages.includes(prepPhase?.stage));
  const bindingPercent=Math.min(60,Math.max(bindingGroup,0)*20+(prepAmount?.total?Math.round(20*prepAmount.done/prepAmount.total):0));
  const displayed=binding?bindingPercent:state==='complete'?100:Math.min(99,60+(total?Math.round(completed/total*40):0));
  const highest=useRef(0);highest.current=Math.max(highest.current,displayed);
  const percent=highest.current;
  const canReview=state==='complete'||state==='partial';
  return <div className="page live-verification-page">
    <TaskHeading title="智能核验" status={runStates[state]} tone={state==='complete'?'green':running&&state!=='recovering'?'blue':'amber'}
      documentName={documentTitle} progress={binding?'绑定当前版本':`${completed} / ${total||'—'} 段已返回`}>
      {running?<Button disabled={state!=='running'} onClick={onCancel}>暂停</Button>:<>{(state!=='complete'||pendingReviewDocuments(record).length>0)&&<Button onClick={onResume}>{resumeLabels[state]||'重试核验'}</Button>}<Button primary icon="right" onClick={onContinue}>{canReview?'进入律师复核':'返回核验工作台'}</Button></>}
    </TaskHeading>
    <div className="cols">
      <div className="stack">
        <section className="panel">
          <div className="pad"><div className="between"><h2>{binding&&prepPhase?preparationPhaseName(prepPhase.stage):'核验进度'}</h2><strong className="verification-percentage">{percent}%</strong></div>
            <progress className="prototype-native-progress" aria-label="文书核验进度" max={100} value={percent}/>
            {binding&&<p className="small-text">{prepAmount?`${prepAmount.done} / ${prepAmount.total} ${prepAmount.label}`:'正在绑定当前文书与已批准主张'}</p>}
            {message&&<p role={state==='failed'?'alert':'status'} className={state==='failed'?'error':'muted'}>{reviewDisplayMessage(message)}</p>}
          </div>
          {stages.map(([title,step],index)=><div className={'run-step '+step} key={title}><span className="node">{step==='done'?<Icon name="check"/>:index+1}</span><div><b>{title}</b></div><span className={'status '+(step==='done'?'green':step==='active'?'blue':'')}>{step==='done'?'已完成':step==='active'?running?'进行中':runStates[state]:'等待'}</span></div>)}
        </section>
        {findings.length>0&&<ReviewFindings title="当前有效回执中的风险" description="只显示当前工作稿已保存且可复核的结果。" findings={findings} limit={3} onGo={onGo} onDocument={onDocument}/>}
      </div>
      <aside className="stack">
        <section className="panel"><header className="panel-head"><h2>结果与用量</h2></header><div className="pad"><div className="list-row"><span>核验结果</span><b>{completed} / {total||'—'} 段</b></div><div className="list-row"><span>法源待核</span><b>{findings.filter(row=>row.category==='legal').length} 项</b></div><div className="list-row"><span>实际扣费</span><b>以账户积分记录为准</b></div></div></section>
        {events.length>0&&<section className="panel">
          <header className="panel-head"><h2>执行记录</h2></header>
          <div className="event-log">{events.slice().reverse().map((event,index)=><div key={event.seq??index}>
            <span>{labels[event.stage]}{event.batch&&` · 第 ${event.batch} 批`}</span>
            {Object.hasOwn(states,event.state)&&<span className={'event-'+event.state}>{states[event.state]}</span>}
          </div>)}</div>
        </section>}
      </aside>
    </div>
  </div>;
}
