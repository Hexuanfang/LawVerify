import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BrandWordmark, Button, Icon } from '../components/ui.jsx';
import { ProgressGroup, ProgressStep } from '../components/TaskProgress.jsx';
import { modelClaimLabel, readableModelOutput, resolveModelFragment } from '../lib/harness-model-output.js';
import { businessLabel, pendingReviewDocuments, reviewDisplayMessage } from '../lib/harness.js';
import { batchExecutionProgress } from '../lib/harness-run.js';
import './harness-run.css';

const phaseLabels = {
  staging: '准备案卷', load_prepared: '加载已保存的准备产物', harness_start: '启动智能深度核验', verification: '逐段核验',
};
const stageLabels = {
  accepted: '提交核验', fragment: '段落核验', model_split: '拆分待证事实',
  model_initial: '初次证据核验', recall: '补充证据召回', model_reassess: '证据再核验', legal_sources: '法源核验',
};
const stageStates = {started: '进行中', completed: '已完成', failed: '失败', invalid: '输入无效'};
const conclusions = {
  ALL_CHECKED_SUPPORTED: '系统核验支持', REVIEW_REQUIRED: '需人工复核', INCOMPLETE: '核验未完成',
  INVALID_INPUT: '输入无效', NO_VERIFIABLE_CONTENT: '无可核验事项',
};
const runStates = {
  running: '核验中', cancelling: '正在暂停', saving: '保存核验回执', complete: '本份文书核验完成',
  partial: '部分核验未完成', cancelled: '核验已暂停', failed: '核验中断',
};
const resumeLabels = {complete:'核验下一份文书',partial:'重试未完成项',cancelled:'恢复核验',failed:'重试核验'};
const metrics = {round: '轮次', query_count: '检索词', new_evidence_count: '新增证据',
  affected_claim_count: '受影响事实', reference_count: '明确引证', fragment_count: '片段', claim_count: '事实'};
const narrativeLeads = {'核对事实': '正在核对的事实', '原文表述': '正在核对的原文', '支持材料': '支持该主张的材料',
  '反向材料': '存在的反向材料', '背景材料': '相关背景材料', '证据说明': '证据关联说明',
  '待补材料': '还需补充', '暂不纳入事实核对': '暂不纳入事实核对的表述', '排除理由': '原因'};

function elapsed(value = 0) {
  const seconds = Math.floor(value / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}.${Math.floor(value / 100) % 10}`;
}

function scopeLabel(row, fragmentNumbers) {
  if (row.id && fragmentNumbers.has(row.id)) return `第 ${fragmentNumbers.get(row.id)} 段`;
  return row.batch ? `第 ${row.batch} 批` : '';
}

function modelState(row, running) {
  if (row.state === 'completed') return {label: '输出完成', tone: 'ok'};
  if (row.state === 'failed' || !running) return {label: '输出中断', tone: 'warn'};
  return {label: row.state === 'started' ? '等待输出' : '正在输出', tone: 'active'};
}

function StageList({stages, settled = false}) {
  const entries = Object.entries(stages || {});
  if (!entries.length) return null;
  return <div className="review-stage-list">{entries.map(([stage, state]) =>
    <span key={stage} className={'review-stage ' + (settled && state === 'started' ? '' : state)}>
      {stageLabels[stage] || '核验事项'} · {settled && state === 'started' ? '未收到最终结果' : stageStates[state] || businessLabel(state)}
    </span>)}</div>;
}

function ModelOutput({row, fragments, fragmentNumbers, activity, eventsDropped, running}) {
  const blocks = useMemo(() => readableModelOutput(row?.text || '', {gap: row?.gap, missingPrefix: row?.missingPrefix}),
    [row?.text, row?.gap, row?.missingPrefix]);
  if (!row) return <div className="harness-model-empty"><span className="harness-empty-icon"><Icon name="book" size={25}/></span>
    <b>{running ? '等待模型输出' : '本轮未返回模型内容'}</b>
    <p>{running ? '收到事实、证据判断和核验依据后，将在这里逐步呈现。' : '可在执行记录和逐段核验结果中查看本轮状态。'}</p></div>;
  const {label, tone} = modelState(row, running);
  const scope = scopeLabel(row, fragmentNumbers);
  return <article className="harness-model">
    <header className="harness-model-heading">
      <div className="harness-model-identity"><span className="harness-model-icon"><Icon name="book" size={17}/></span>
        <div><b>{stageLabels[row.stage] || '核验事项'}</b><small>{[scope].filter(Boolean).join(' · ')}</small></div></div>
      <span className={'harness-model-state ' + tone}><i/>{label}</span>
    </header>
    {row.gap && <p className="harness-output-gap warn">部分模型内容未接收，以下仅展示已收到的部分。</p>}
    <div className="harness-model-prose">
        {blocks.map((block, index) => {
          const {id, label} = resolveModelFragment(row, block.fragmentId, activity, eventsDropped);
          const fragment = fragments.find(item => item.id === id);
          const firstForFragment = index === 0 || blocks[index - 1].fragmentId !== block.fragmentId;
          const location = firstForFragment || block.claimId ? (fragment ? `第 ${fragment.number} 段` : label.startsWith('模型片段')?'当前待核片段':label) : '';
          const heading = [location, block.claimId&&(/^c[1-9]\d*$/.test(block.claimId)?modelClaimLabel(block.claimId):'待核要点')].filter(Boolean).join(' · ');
          return <div className="harness-narrative" key={index}>
            {heading && <h3>{heading}</h3>}
            {fragment && firstForFragment && !block.lines.some(line => line.tone === 'fact') && <p className="harness-narrative-line fact"><b>文书原文片段</b><span>{fragment.text}</span></p>}
            {block.lines.map((line, lineIndex) => <p key={lineIndex} className={'harness-narrative-line ' + line.tone}>
              {narrativeLeads[line.label] && <b>{narrativeLeads[line.label]}</b>}<span>{line.text}</span>
            </p>)}
          </div>;
        })}
        {!blocks.length && <p className="harness-empty-text">{row.missingPrefix ? '模型输出开头未接收，暂无法整理核验内容。' : running && row.state !== 'completed' && row.state !== 'failed' ?
          '正在接收模型内容，等待可读的核验信息…' : '本次输出尚无可整理的核验内容，请查看执行记录和逐段核验结果。'}</p>}
      </div>
  </article>;
}

function Action({row, fragmentNumbers, running, selectedCallId, onSelectModel}) {
  if (row.kind === 'gap') return <p className="harness-output-gap warn">进度流丢失 {row.count} 条事件。</p>;
  const scope = scopeLabel(row, fragmentNumbers);
  if (row.kind === 'model_output') {
    const {label, tone} = modelState(row, running);
    return <button type="button" className={'harness-action harness-model-action ' + (row.callId === selectedCallId ? 'selected' : '')}
      aria-pressed={row.callId === selectedCallId} onClick={() => onSelectModel(row.callId)}>
      <span className={'harness-action-icon ' + tone}><Icon name="book" size={14}/></span><time>{elapsed(row.elapsedMs)}</time>
      <span><b>{stageLabels[row.stage] || '核验事项'} · 模型输出</b><small>{[scope, label].filter(Boolean).join(' · ')}</small></span>
    </button>;
  }
  const label = row.kind === 'batch' ? `开始第 ${row.number} 批核验` : row.kind === 'phase' ? phaseLabels[row.stage] || '核验准备' :
    row.kind === 'result' ? conclusions[row.status] || businessLabel(row.status) : stageLabels[row.stage] || '核验事项';
  const detail = Object.entries(metrics).filter(([key]) => row[key] !== undefined).map(([key, name]) => `${name} ${row[key]}`);
  if (row.duration_ms !== undefined) detail.push(`耗时 ${(row.duration_ms / 1000).toFixed(2)} 秒`);
  if (row.scope) detail.push(row.scope === 'facts' ? '事实补检' : '复核补检');
  const tone = row.state === 'completed' || row.status === 'ALL_CHECKED_SUPPORTED' ? 'ok' :
    row.state === 'failed' || row.state === 'invalid' || row.kind === 'result' ? 'warn' : row.state === 'started' ? 'active' : '';
  const icon = tone === 'ok' ? 'check' : tone === 'warn' ? 'issue' : row.kind === 'phase' ? 'shield' : row.kind === 'batch' ? 'clipboard' : row.stage === 'recall' ? 'search' : 'pending';
  return <article className="harness-action">
    <span className={'harness-action-icon ' + tone}><Icon name={icon} size={14}/></span><time>{elapsed(row.elapsedMs)}</time>
    <div><b>{label}</b>{row.state && <span className={'harness-action-state ' + tone}>{row.state === 'started' ? '已开始' : stageStates[row.state]}</span>}
      {(scope || detail.length > 0) && <small>{[row.kind !== 'batch' && scope, ...detail].filter(Boolean).join(' · ')}</small>}</div>
  </article>;
}

const verificationSteps=['accepted','model_split','model_initial','recall','model_reassess','legal_sources','fragment'];
function BatchExecutionSteps({rows,settled,running}){
  const states=new Map();
  for(const row of rows)if(row.kind==='progress'){
    if(!states.has(row.stage))states.set(row.stage,new Map());
    states.get(row.stage).set(row.id||'batch',row.state);
  }
  const stages=[...new Set([...verificationSteps,...states.keys()])];
  return stages.map(stage=>{
    const known=[...(states.get(stage)?.values()||[])];
    const ended=known.filter(value=>value==='completed'||value==='failed'||value==='invalid').length;
    const failed=known.some(value=>value==='failed'||value==='invalid');
    const state=!known.length?settled?'skipped':'waiting':ended<known.length?settled?'partial':running?'active':'stopped':failed?'failed':'done';
    return <ProgressStep key={stage} name={stageLabels[stage]||stage} state={state} amount={known.length>1?{done:ended,total:known.length,label:'项已发起'}:null}
      detail={state==='waiting'?'等待本批调度':state==='skipped'?'本批无此执行记录':state==='active'?'等待本步骤回包':state==='failed'?'本步骤返回失败或无效输入':'按本批实际回执记录'}/>;
  });
}

function ExecutionProgress({activity,progress,state,running,fragmentNumbers,selectedCallId,onSelectModel}){
  const batches=new Map();
  const unscoped=[];
  for(const row of activity){
    const number=row.kind==='batch'?row.number:row.batch;
    if(number!=null){if(!batches.has(number))batches.set(number,[]);batches.get(number).push(row);}
    else unscoped.push(row);
  }
  const latest=progress?.batch?.number??Math.max(0,...batches.keys());
  const terminal=state==='complete'||state==='partial'||state==='saving';
  const started=latest>0||progress?.phase?.stage==='verification'||terminal;
  const startupRows=['load_prepared','harness_start'];
  const startupState=started?'done':running?'active':'stopped';
  const renderAction=row=><Action key={row.seq} row={row} fragmentNumbers={fragmentNumbers} running={running} selectedCallId={selectedCallId} onSelectModel={onSelectModel}/>;
  return <div className="harness-execution-groups">
    <ProgressGroup title="启动与加载" state={startupState}>
      {startupRows.map(stage=><ProgressStep key={stage} name={phaseLabels[stage]} state={started?'done':progress?.phase?.stage===stage?running?'active':'stopped':(progress?.phases||[]).some(row=>row.stage===stage)?'done':'waiting'} detail={stage==='load_prepared'?'加载当前文书及材料索引':'启动核验服务并准备批次'}/>)}
      {!!unscoped.length&&<details className="execution-event-details"><summary>查看执行记录（{unscoped.length} 条）</summary>{unscoped.map(renderAction)}</details>}
    </ProgressGroup>
    {[...batches].map(([number,rows])=>{
      const {returned,expected,settled,state:groupState}=batchExecutionProgress(rows,state);
      const resultState=settled?(groupState==='partial'?'partial':'done'):returned>0?'active':'waiting';
      return <ProgressGroup key={number} title={`第 ${number} 批 · 智能核验`} state={groupState} count={expected?`${returned} / ${expected} 段`:returned?`${returned} 段`:null}>
        <BatchExecutionSteps rows={rows} settled={settled} running={running}/>
        <ProgressStep name="返回逐段结论" state={resultState} amount={expected?{done:returned,total:expected,label:'段'}:null} detail={returned?`已返回 ${returned} 段结论`:'等待本批结果'}/>
        <details className="execution-event-details"><summary>查看执行记录（{rows.length} 条）</summary>{rows.map(renderAction)}</details>
      </ProgressGroup>;
    })}
    {!batches.size&&<ProgressGroup title="逐批智能核验" state="waiting"><BatchExecutionSteps rows={[]} running={running}/></ProgressGroup>}
    <ProgressGroup title="核验回执保存" state={state==='saving'?'active':terminal?'done':'waiting'}><ProgressStep name="汇总并保存核验结果" state={state==='saving'?'active':terminal?'done':'waiting'} detail="生成逐段核验结果及独立主张回执"/></ProgressGroup>
  </div>;
}

function FragmentResult({row, running}) {
  const settled = Boolean(row.status) || !running;
  let label = '待核验';
  if (row.status) label = conclusions[row.status] || row.status;
  else if (!running) label = '未返回核验结果';
  else if (Object.keys(row.stages || {}).length) label = '核验中';
  const tone = row.status === 'ALL_CHECKED_SUPPORTED' ? 'supported' : settled ? 'attention' : label === '核验中' ? 'active' : 'waiting';
  return <tr className="harness-fragment">
    <td data-label="片段"><span className="harness-fragment-number">第 {row.number} 段</span></td>
    <td data-label="原文表述"><p>{row.text}</p></td>
    <td data-label="核验状态"><span className={'harness-fragment-status ' + tone}><i/>{label}</span></td>
    <td data-label="核验说明"><div className="harness-fragment-detail">
      <p className={tone === 'attention' ? 'warn' : 'muted'}>{reviewDisplayMessage(row.reason || (row.error && String(row.error))) ||
        (row.status ? '—' : running ? '等待本段核验结果' : '本轮未返回结论')}</p>
      <StageList stages={row.stages} settled={settled}/></div>
    </td>
  </tr>;
}

function ProgressSummary({fragments, total, completed, state, running, message}) {
  const supported = fragments.filter(row => row.status === 'ALL_CHECKED_SUPPORTED').length;
  const review = fragments.filter(row => row.status === 'REVIEW_REQUIRED').length;
  const incomplete = fragments.filter(row => ['INCOMPLETE', 'INVALID_INPUT'].includes(row.status)).length;
  const unfinished = Math.max(0, total - completed) + incomplete;
  const other = completed - supported - review - incomplete;
  return <section className="harness-progress" aria-label="整体核验进度">
    <div className="harness-progress-line">
      <div className="harness-progress-count"><span>已返回核验结果</span>{total ? <b>{completed} / {total} <small>段</small></b> : <b className="harness-pending-count">{running ? '等待片段清单' : '无片段返回'}</b>}</div>
      {total > 0 && <strong className="harness-return-rate" aria-label="片段结果返回比例">{Math.min(100, Math.round(completed/total*100))}%</strong>}
      <div className="harness-progress-track">{total ? <progress aria-label="文书核验进度" value={completed} max={total}/> : running && <progress aria-label="正在启动核验"/>}</div>
      {total > 0 && <div className="harness-progress-categories"><span><i className="supported"/><b>{supported}</b> 支持</span><span><i className="attention"/><b>{review}</b> 待复核</span><span><i className="active"/><b>{unfinished}</b> 未完成</span>{other > 0 && <span><i/><b>{other}</b> 其他结果</span>}</div>}
    </div>
    {message && <p className={'harness-run-message ' + (state === 'failed' ? 'error' : '')} role={state === 'failed' ? 'alert' : 'status'}>{reviewDisplayMessage(message)}</p>}
  </section>;
}

function followExecution(element){
  if(!element)return;
  const active=[...element.querySelectorAll('.progress-group.active .preparation-phase.active')].filter(row=>row.getClientRects().length).at(-1);
  const target=active||[...element.querySelectorAll('.progress-group.active > .progress-group-toggle')].at(-1);
  if(!target){element.scrollTop=element.scrollHeight;return;}
  const box=element.getBoundingClientRect(),row=target.getBoundingClientRect();
  if(row.top<box.top||row.bottom>box.bottom)element.scrollTop+=row.top-box.top-12;
}

export function VerificationRunPage({record, verifying, busy, onBack, children}) {
  const main = useRef(null);
  useLayoutEffect(() => {
    main.current?.scrollTo({top:0});
    window.scrollTo(0,0);
  }, [verifying, record.id]);
  return <div className="harness-screen">
    <header className="harness-topbar">
      <div className="harness-brand"><BrandWordmark width={108}/><b>智能深度核验</b></div>
      <nav className="harness-run-phases" aria-label="运行阶段">
        <span className={verifying?'done':'current'} aria-current={verifying?undefined:'step'}>{verifying&&<Icon name="check" size={14}/>}材料解析与关联</span>
        <Icon name="right" size={13}/><span className={verifying?'current':''} aria-current={verifying?'step':undefined}>智能核验</span>
      </nav>
      <div className="harness-top-actions"><div className="harness-case" title={record.title}><Icon name="file" size={16}/><span>{record.title}</span></div><Button icon="left" disabled={busy} onClick={onBack}>案件详情</Button></div>
    </header>
    <main ref={main} className={'harness-main '+(verifying?'':'preparing')}>{children}</main>
    <footer className="harness-footer">{verifying?'模型内容为核验过程中的判断，正式结论以核验回执为准。':'材料与解析结果保存在本机案卷中。'}</footer>
  </div>;
}

export function HarnessRunContent({record, task, onCancel, onResume, onContinue}) {
  const {state, progress, documentTitle, message} = task;
  const fragments = progress?.fragments || [];
  const completed = fragments.filter(row => row.status).length;
  const total = progress?.total || 0;
  const running = ['running', 'cancelling', 'saving'].includes(state);
  const batch = progress?.batch;
  const activity = progress?.activity || [];
  const fragmentNumbers = new Map(fragments.map(row => [row.id, row.number]));
  const modelCalls = activity.filter(row => row.kind === 'model_output');
  const latestModel = modelCalls.at(-1);
  const modelScroll = useRef(null), actionScroll = useRef(null);
  const [follow, setFollow] = useState(true);
  const [selectedCallId, setSelectedCallId] = useState('');
  const selectedModel = follow ? latestModel : modelCalls.find(row => row.callId === selectedCallId) || latestModel;
  const phase = phaseLabels[progress?.phase?.stage] || phaseLabels.harness_start;
  const currentAction = [...activity].reverse().find(row => row.kind === 'progress' && row.stage !== 'accepted');
  const currentStage = stageLabels[currentAction?.stage] || phase;
  const remaining = pendingReviewDocuments(record).length;
  const canReview = state === 'complete' || state === 'partial';

  function changeFollow(next) {
    setSelectedCallId(next ? '' : selectedModel?.callId || '');
    setFollow(next);
  }
  function selectModel(id) {
    setSelectedCallId(id);
    setFollow(false);
  }
  function pauseFollowing() {if (follow) changeFollow(false);}
  const scrollControls = {
    onWheel: event => {if (event.deltaY < 0) pauseFollowing();},
    onTouchStart: pauseFollowing,
    onPointerDown: event => {if (event.target === event.currentTarget) pauseFollowing();},
    onKeyDown: event => {if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) pauseFollowing();},
  };
  useEffect(() => {
    window.scrollTo(0,0);
  }, [task.documentId]);
  useEffect(() => {
    if (modelScroll.current) modelScroll.current.scrollTop = 0;
  }, [selectedModel?.callId]);
  useEffect(() => {
    if(follow){if(modelScroll.current)modelScroll.current.scrollTop=modelScroll.current.scrollHeight;followExecution(actionScroll.current);}
  }, [progress?.version, follow, selectedModel?.callId]);
  useEffect(() => {
    if (!follow) return;
    const resize = new ResizeObserver(entries => {for (const {target} of entries)if(target===actionScroll.current)followExecution(target);else target.scrollTop=target.scrollHeight;});
    for (const element of [modelScroll.current, actionScroll.current]) if (element) resize.observe(element);
    return () => resize.disconnect();
  }, [follow]);

  return <>
      <header className="harness-heading">
        <div className="harness-document"><div><h1>智能核验</h1><p>{[documentTitle,currentStage, batch && `第 ${batch.number} 批`].filter(Boolean).join(' · ')}</p></div></div>
        <div className="harness-heading-actions"><div className="harness-run-state" role="status"><span className={'harness-indicator ' + state}/>{runStates[state]}</div>
          {running ? <Button disabled={state !== 'running'} onClick={onCancel}>暂停核验</Button> : <>
            {(state!=='complete'||remaining>0)&&<Button icon={state==='partial'||state==='failed'?'refresh':'right'} onClick={onResume}>{resumeLabels[state]||'重试核验'}</Button>}
            <Button primary icon="right" onClick={onContinue}>{canReview?'进入核验工作台':'返回核验工作台'}</Button>
          </>}</div>
      </header>
      <ProgressSummary fragments={fragments} total={total} completed={completed} state={state} running={running} message={message}/>

      <div className="harness-layout">
        <div className="harness-upper">
          <section className="harness-section harness-model-pane" aria-label="模型输出">
            <header className="harness-section-heading"><div><h2>{selectedModel && selectedModel !== latestModel ? '历史模型输出' : '当前模型输出'}</h2><p>{selectedModel ? '模型返回的核验内容' : '随模型返回逐步更新'}</p></div>
              <div className="harness-model-controls">{modelCalls.length > 1 && <select aria-label="查看模型调用" value={selectedModel?.callId || ''} onChange={event => selectModel(event.target.value)}>
                {modelCalls.map(row => <option key={row.callId} value={row.callId}>{[scopeLabel(row, fragmentNumbers).replaceAll(' ', ''), stageLabels[row.stage] || '核验事项', elapsed(row.elapsedMs)].filter(Boolean).join(' · ')}</option>)}
              </select>}
                <Button aria-pressed={follow} onClick={() => changeFollow(!follow)}>{follow ? '暂停跟随' : '跟随最新'}</Button></div></header>
            <div className="harness-model-scroll" ref={modelScroll} tabIndex={0} aria-label="模型核验内容" {...scrollControls}>
              <ModelOutput row={selectedModel} fragments={fragments} fragmentNumbers={fragmentNumbers} activity={activity}
                eventsDropped={progress?.eventsDropped} running={running}/>
            </div>
          </section>
          <section className="harness-section harness-actions-pane" aria-label="执行记录">
            <header className="harness-section-heading"><div><h2>执行记录</h2><p>{batch ? `第 ${batch.number} 批 · ${stageLabels[currentAction?.stage] || phase}` : phase}</p></div><span className={'harness-update ' + (running ? 'active' : '')}><i/>{running ? '实时更新' : '本轮记录'}</span></header>
            {progress?.eventsDropped && <p className="harness-output-gap warn">部分历史动作未接收，核验结果以正式回执为准。</p>}
            <div className="harness-activity" ref={actionScroll} tabIndex={0} aria-label="实时执行记录" {...scrollControls}>
              <ExecutionProgress activity={activity} progress={progress} state={state} running={running} fragmentNumbers={fragmentNumbers}
                selectedCallId={selectedModel?.callId} onSelectModel={selectModel}/>
            </div>
          </section>
        </div>

        <section className="harness-results harness-section" aria-label="逐段核验结果">
          <header className="harness-section-heading"><div><h2>逐段核验结果</h2><p>按文书原文顺序呈现</p></div><span className="harness-result-count">{total ? `${completed} / ${total} 段已返回` : '等待结果'}</span></header>
          <div className="harness-fragments" tabIndex={0} aria-label="文书逐段核验结果">
            {fragments.length ? <table><colgroup><col className="harness-col-number"/><col className="harness-col-text"/><col className="harness-col-status"/><col/></colgroup>
              <thead><tr><th scope="col">片段</th><th scope="col">原文表述</th><th scope="col">核验状态</th><th scope="col">核验说明</th></tr></thead>
              <tbody>{fragments.map(row => <FragmentResult key={row.id} row={row} running={running}/>)}</tbody></table> :
              <p className="harness-empty-text">{running ? '智能深度核验开始处理文书片段后，将在这里显示原文与核验结论。' : '本轮没有返回可展示的文书片段。'}</p>}
          </div>
        </section>
      </div>
  </>;
}
