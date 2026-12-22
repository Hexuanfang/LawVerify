export function mergeHarnessProgress(previous, snapshot) {
  const activity = [...(previous?.activity || [])];
  for (const event of snapshot.events || []) {
    if (event.seq <= (previous?.version || 0)) continue;
    if (event.kind !== 'model_output') {
      activity.push(event);
      continue;
    }
    const index = activity.findIndex(row => row.kind === 'model_output' && row.callId === event.callId);
    const prior = index < 0 ? {kind: 'model_output', seq: event.seq, callId: event.callId,
      stage: event.stage, id: event.id, batch: event.batch, elapsedMs: event.elapsedMs, model: event.model,
      text: '', offset: 0, gap: false, missingPrefix: false} : activity[index];
    const gap = event.offset > prior.offset;
    const chars = Array.from(event.text || '');
    const overlap = Math.max(0, prior.offset - event.offset);
    const text = chars.slice(overlap).join('');
    const row = {...prior, state: event.state, gap: prior.gap || gap, missingPrefix: prior.missingPrefix || (gap && !prior.text),
      offset: Math.max(prior.offset, event.offset + chars.length),
      text: prior.text + (gap && text && prior.text ? '\n[部分输出未接收]\n' : '') + text};
    if (index < 0) activity.push(row);
    else activity[index] = row;
  }
  return {...snapshot, activity, eventsDropped: Boolean(previous?.eventsDropped || snapshot.eventsDropped)};
}

export function finishHarnessProgress(previous, receipt) {
  const fragments = new Map((previous.fragments || []).map(row => [row.id, row]));
  return {...previous, total: receipt.items.length, fragments: receipt.items.map((item, index) => {
    const prior = fragments.get(item.fragment_id);
    const result = item.result, status = result.conclusion.status;
    const claims = result.evidence?.claims;
    const claim = Array.isArray(claims) ? claims.find(row => row.verdict !== 'SUPPORTED' && row.reason) || claims.find(row => row.reason) : null;
    const issues = result.evidence?.issues;
    const issue = Array.isArray(issues) ? issues.find(row => row.code) : null;
    return {...prior, id: item.fragment_id, number: prior?.number ?? index + 1,
      text: prior?.text ?? item.text, status,
      reason: claim?.reason || (prior?.status === status ? prior?.reason || '' : ''),
      error: result.error || issue?.code || (prior?.status === status ? prior?.error : undefined)};
  })};
}

export function batchExecutionProgress(rows, state){
  const returned=new Set(rows.filter(row=>row.kind==='result').map(row=>row.id)).size;
  const reported=Math.max(0,...rows.filter(row=>row.kind==='progress'&&!row.id&&row.fragment_count>0).map(row=>row.fragment_count));
  const expected=reported?Math.max(reported,returned):0;
  const terminal=['complete','partial','saving'].includes(state);
  const settled=terminal||returned>0&&(!expected||returned>=expected);
  const partial=rows.some(row=>row.kind==='result'&&['INCOMPLETE','INVALID_INPUT'].includes(row.status))||state==='partial'&&(!returned||expected>returned);
  const running=['running','cancelling','saving'].includes(state);
  return {returned,expected,settled,state:settled?(partial?'partial':'done'):running?'active':'stopped'};
}
