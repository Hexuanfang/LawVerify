(async () => {
  const audit = [];
  const pause = ms => new Promise(resolve => setTimeout(resolve,ms));
  const $ = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  const check = (value,message) => { if (!value) throw Error(message); };
  async function until(predicate, message) {
    for (let attempt = 0; attempt < 200; attempt++) {
      const result = predicate();
      if (result) return result;
      await pause(60);
    }
    throw Error(message + ' ' + ($('[role=alert]')?.textContent || '') + ' ' + ($('.toast')?.textContent || ''));
  }
  async function click(selector, text = '') {
    const node = await until(() => all(selector).find(el => el.getClientRects().length && el.textContent.includes(text)), selector+' '+text);
    check(!node.disabled, 'disabled: '+text);
    node.click();
    await pause(50);
  }
  function set(selector,value) {
    const el=typeof selector==='string' ? $(selector) : selector;
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el,value);
    el.dispatchEvent(new Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
  }
  function files(selector, data) {
    const transfer = new DataTransfer();
    for (const [name, content, type] of data) transfer.items.add(new File([content], name, { type }));
    const input = $(selector);
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
  await click('button','新建案件');
  check($('.case-form button[type=submit]')?.disabled || $('.case-form .btn-pri').disabled,'空表单可提交');
  const fields = all('.case-form-body input:not([type])');
  for (const [index,value] of ['张某诉赵某 合成验收','张某','赵某'].entries()) { set(fields[index],value); await pause(40); }
  $('[value=plaintiff]').click();
  await pause(40);
  files('.case-form input[aria-label="选择文件"]', [
    ['合成上诉状.txt','张某向赵某转账 5000 元，银行流水。\n\n赵某已签收通知。','text/plain'],
    ['合成图片.png','stub','image/png'],
  ]);
  await until(() => !$('.case-form .btn-pri').disabled, '有效建案表单仍不能提交');
  await click('.case-form button','创建案件并解析');
  await until(() => $('#pg-progress'), '文书类文件名应直接进入解析');
  check($('.p0-case-progress-list').textContent.includes('合成上诉状.txt'), '文书类文件名被排除');
  await until(() => $('.empty-doc'),'没有回到无文书工作台');
  audit.push('建案、材料进度、部分失败、自动回到工作台');
  await click('.source-manage-mat','证据源');
  await click('.source-supplement-trigger','补充解析');
  await until(() => $('#pg-materials textarea'),'材料失败补录未打开');
  set('#pg-materials textarea','图片原文补录：双方签名。');
  await click('button','保存并重新解析');
  await click('.material-return');
  await click('.empty-doc button','上传文书');
  files('.ingest-upload-box input[aria-label="选择文件"]', [
    ['合成起诉状.txt','民事起诉状\n\n原告：张某。\n\n诉讼请求：偿还借款。\n\n事实与理由\n\n张某向赵某转账 5000 元。\n\n赵某已签收通知。','text/plain'],
    ['空文件.txt',' ','text/plain'],
  ]);
  await until(() => all('.ingest-docs select').length===2, '上传列表');
  check($('.ingest-upload-box .btn-pri').disabled,'上传类型缺失仍可提交');
  for (const select of all('.ingest-docs select')) { set(select,'民事起诉状'); await pause(30); }
  await click('.ingest-upload-box button','开始核验');
  await until(() => $('.mvp-paper[data-editor-ready="true"]'),'SuperDoc 未加载');
  check(all('.document-tabs nav button').length===1,'空白文书被登记');
  await click('.review-result-trigger','需要补充');
  await click('.result-actions button','添加出处');
  const select=$('[aria-label="选择来源"]');
  set(select,all('[aria-label="选择来源"] option')[1].value);
  await until(() => $('.source-select-region input'), '未加载原文区域');
  $('.source-select-region input').click();
  await click('.source-panel-footer button','确认关联');
  await until(() => $('.result-source-row'),'出处未关联');
  check($('.result-status').textContent.includes('不通过'),'关联出处导致自动改判');
  await click('.review-pane-head button','查看报告');
  check(all('.report-download-options button').every(button=>button.disabled),'红灯未阻断两种导出');
  await click('.report-download-help button','查看首处红灯');
  await click('.result-actions button','手写批注');
  set('.ui-dialog textarea','已对照合成材料确认。');
  await click('.ui-dialog .btn-pri','保存批注');
  await click('.result-actions button','手动清除预警');
  await until(() => $('.result-status')?.textContent === '通过' && !$('.ui-dialog'), '清除预警没有一步通过');
  check($('.result-note')?.textContent.includes('已对照合成材料确认。'),'清除预警覆盖原批注');
  check($('.review-document-checks') && !$('.review-document-checks').open,'文书级核验未默认折叠');
  await click('.review-document-checks summary','文书级核验');
  await click('.review-document-checks .review-result-trigger','证据及证据来源');
  await click('.result-actions button','补写缺失要素');
  set('.ui-dialog textarea','证据来源：已上传转账凭证。');
  await click('.ui-dialog .btn-pri','保存并重核');
  await until(() => !$('.ui-dialog') && $('.result-status')?.textContent === '通过' && !$('.review-document-checks'),'补写未更新正文核验项');
  audit.push('文书导入部分失败、区域关联、红灯阻断、首红灯回跳、一步清除预警及文书级补写重核');
  await until(() => !$('.ui-dialog') && $('.mvp-paper[data-editor-ready="true"]'), '确认后的文书未恢复');
  check(!/框选|段落操作|拆分|合并/.test($('.doc-head-ops').textContent), '文书工具栏仍有已移除的操作');
  const paragraphPoint = (text = '已签收通知') => until(() => {
    const runs = all('.superdoc-content .superdoc-text-run').filter(run => run.textContent.includes(text));
    for (const run of runs) {
      const rect = run.getBoundingClientRect();
      const clientX = rect.left + rect.width / 2;
      const clientY = rect.top + rect.height / 2;
      const target = document.elementFromPoint(clientX,clientY);
      if (target && run.contains(target)) return { target, point:{ bubbles:true, cancelable:true, clientX, clientY } };
    }
    return null;
  }, '第二段正文未显示');
  const menuPoint = await paragraphPoint();
  menuPoint.target.dispatchEvent(new MouseEvent('contextmenu', { ...menuPoint.point, button:2 }));
  await pause(80);
  check(!$('.document-context-menu'), '右键无选区仍打开文书操作');
  const blankPage = menuPoint.target.closest('.superdoc-page');
  const blankRect = blankPage.getBoundingClientRect();
  blankPage.dispatchEvent(new MouseEvent('dblclick', { bubbles:true, clientX:blankRect.right - 12, clientY:blankRect.bottom - 12 }));
  await until(() => $('.document-context-input h2')?.textContent === '新增内容', '双击正文空白未打开新增内容');
  await click('.document-context-input button','取消');
  await until(() => !$('.document-context-input'), '取消后新增内容未关闭');
  const plainPoint = await paragraphPoint('事实与理由');
  plainPoint.target.dispatchEvent(new MouseEvent('dblclick', { ...plainPoint.point, detail:2 }));
  const plainMenu = await until(() => $('.document-review-popover[aria-label="正文操作"]'), '未框选正文双击未打开编辑菜单');
  check([...plainMenu.querySelectorAll('footer button')].map(button => button.textContent).join('') === '编辑原文',
    '未框选正文显示了额外的核验块操作');
  await click('.document-review-popover button','关闭');
  const selectPoint = await paragraphPoint('事实与理由');
  const pointer = { ...selectPoint.point, pointerId:1, pointerType:'mouse', button:0 };
  selectPoint.target.dispatchEvent(new PointerEvent('pointerdown', { ...pointer, clientX:pointer.clientX - 20, buttons:1 }));
  selectPoint.target.dispatchEvent(new PointerEvent('pointerup', pointer));
  const reviewPopover = await until(() => $('.document-review-popover[aria-label="新增核验块"]'), '拖选未打开核验块浮层');
  check(!reviewPopover.querySelector('blockquote'), '新增浮层重复预览选区');
  const highlight = await until(() => $('.document-review-selection'), '拖选高亮未渲染');
  const field = reviewPopover.querySelector('textarea');
  field.focus();
  set(field,'回归批注');
  await pause(80);
  check(document.activeElement === field && highlight.isConnected && highlight.getBoundingClientRect().width > 0,
    '批注框聚焦后正文选区消失');
  await click('.document-review-popover button','关闭');
  await until(() => !$('.document-review-selection'), '关闭浮层后高亮残留');
  await click('.doc-head-ops button','编辑正文');
  const editPoint = await paragraphPoint();
  editPoint.target.dispatchEvent(new PointerEvent('pointerdown',{ ...editPoint.point, pointerId:1, pointerType:'mouse' }));
  editPoint.target.dispatchEvent(new MouseEvent('click',editPoint.point));
  await until(() => $('.document-context-input textarea')?.value.includes('已签收通知'), '正文改文弹窗未打开');
  set('.document-context-input textarea','赵某已签收书面通知。');
  await click('.document-context-input .btn-pri','确认');
  await until(() => $('.doc-head-ops button.btn-pri'),'改文未进入待启动');
  await click('.review-pane-head button','查看报告');
  check(all('.report-download-options button').every(button=>button.disabled),'待启动未阻断导出');
  await click('#pg-report .topbar button','返回工作台');
  await click('.doc-head-ops button','AI 核验');
  await until(() => !$('.review-current-stage') && !$('.p0-doc-status'),'手动核验未完成');
  await click('.review-pane-head button','查看报告');
  await click('.report-download-options button','导出带批注 Word');
  await until(() => $('.toast')?.textContent.includes('带批注-'),'带批注 Word 未成功');
  await click('.report-download-options button','导出清洁版 Word');
  await until(() => $('.toast')?.textContent.includes('清洁版与核验报告-'),'清洁版 Word 未成功');
  audit.push('正文拖选及聚焦批注时保留高亮、改文待启动门禁、AI 核验和两种真实 DOCX 导出');
  return audit;
})().then(audit => window.__flowResult={audit}, error => window.__flowResult={error:String(error)});
'started'
