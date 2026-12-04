;(async () => {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
  const now = () => new Date().toISOString()
  const account = 'webview-probe@test.invalid'
  const report = { startedAt: now(), userAgent: navigator.userAgent, documents: [], saves: [], batches: [], composition: [], errors: [] }
  const $ = selector => document.querySelector(selector)
  const $$ = selector => Array.from(document.querySelectorAll(selector))
  const fail = message => { throw new Error(message) }
  const assert = (value, message) => { if (!value) fail(message); return value }
  async function wait(label, condition, timeout = 30000) {
    const deadline = performance.now() + timeout
    do {
      const value = condition()
      if (value) return value
      await sleep(50)
    } while (performance.now() < deadline)
    fail('Timeout: ' + label + ' | ' + ($('.document-editor-status')?.textContent ?? document.body.innerText.slice(0, 400)))
  }
  async function api(url, init = {}) {
    const response = await fetch(url, { ...init, headers: { 'x-workspace-account': account, ...init.headers } })
    if (!response.ok) fail(url + ': ' + response.status + ' ' + (await response.text()).slice(0, 500))
    return response.json()
  }
  const bridge = window.__qaHost ?? window.chrome?.webview
  let sequence = 0
  const pending = new Map()
  bridge?.addEventListener('message', e => {
    const reply = e.data
    const callback = pending.get(reply.id)
    if (callback) {
      pending.delete(reply.id)
      reply.ok ? callback.resolve() : callback.reject(new Error(reply.error))
    }
  })
  function host(method, params = {}) {
    if (!bridge) return Promise.reject(new Error('WebView2 test host bridge missing'))
    const id = ++sequence
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject })
      bridge.postMessage({ id, method, params })
      setTimeout(() => {
        if (pending.delete(id)) reject(new Error('Host timeout: ' + method))
      }, 10000)
    })
  }
  for (const type of ['compositionstart', 'compositionupdate', 'compositionend']) {
    document.addEventListener(type, event => report.composition.push({ type, data: event.data, trusted: event.isTrusted }), true)
  }
  window.addEventListener('error', event => {
    if (event.message) report.errors.push(event.message)
  })
  window.addEventListener('unhandledrejection', event => report.errors.push(String(event.reason)))
  const pauseLayout = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
  const buttonText = (selector, text) => $$(selector).find(button => button.textContent.trim() === text)
  async function enter(item) {
    await wait('workbench ready', () => $('#pg-home') || $('#pg-ws'))
    if (!$('#pg-home')) {
      const home = $('.topbar button.brand-home')
      assert(home, 'Missing Home button')
      home.click()
    }
    const card = await wait('case ' + item.name, () => $$('.case-card').find(el => el.textContent.includes(item.name)))
    card.click()
    await wait('editable DOCX', () => $('.whole-document-content[data-editable=true] .superdoc-page'))
    await wait('document loaded', () => $$('.whole-document-content .superdoc-page').some(el => el.textContent.includes('文末定位标记')))
    await document.fonts.ready
    await pauseLayout()
  }
  function pageSnapshot() {
    return $$('.whole-document-content .superdoc-page').map((page, i) => {
      const bounds = page.getBoundingClientRect()
      const text = page.textContent
      return { number: i + 1, width: Math.round(bounds.width), height: Math.round(bounds.height), characters: text.length,
        head: text.trim().slice(0, 34), tail: text.trim().slice(-34),
        input: text.includes('输入定位标记'), appendix: text.includes('分页定位标记'), end: text.includes('文末定位标记'),
        table: text.includes('对账金额') }
    })
  }
  async function placeCaret(marker = '输入定位标记') {
    const paragraph = await wait('input marker', () => $$('.whole-document-content [data-para-id][data-layout-story="body"]').find(el => el.textContent.includes(marker)))
    paragraph.scrollIntoView({ block: 'center', inline: 'nearest' })
    await pauseLayout()
    const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT)
    const nodes = []
    let item
    while ((item = walker.nextNode())) nodes.push(item)
    const text = nodes.map(node => node.textContent).join('')
    const position = text.indexOf(marker)
    assert(position >= 0, 'Missing visible text marker')
    let offset = marker === '输入定位标记' ? position + marker.length + 1 : Math.max(position, text.length - 2)
    const node = nodes.find(candidate => {
      if (offset <= candidate.length) return true
      offset -= candidate.length
      return false
    })
    assert(node, 'Missing visible text node')
    const range = document.createRange()
    range.setStart(node, offset)
    range.collapse(true)
    const bounds = range.getBoundingClientRect()
    const params = { x: Math.round(bounds.x), y: Math.round(bounds.y + bounds.height / 2), button: 'left', clickCount: 1 }
    await host('Input.dispatchMouseEvent', { ...params, type: 'mousePressed' })
    await host('Input.dispatchMouseEvent', { ...params, type: 'mouseReleased' })
  }
  const saveRequests = []
  const fetchOriginal = window.fetch.bind(window)
  window.fetch = async (request, options = {}) => {
    const target = typeof request === 'string' ? request : request.url
    const save = options.method === 'PUT' && /\/api\/documents\/[^/]+\/edit-source$/.test(target)
    const response = await fetchOriginal(request, options)
    if (save) saveRequests.push({ completed: performance.now(), status: response.status })
    return response
  }
  async function save(marker, phase, startBatch) {
    const button = await wait('enabled save button', () => {
      const candidate = $('.document-save-button')
      return candidate && !candidate.disabled && candidate
    })
    const batches = startBatch?.()
    batches?.catch(() => {})
    const requestIndex = saveRequests.length
    const start = performance.now()
    const startedAt = now()
    button.click()
    const acknowledgment = await wait('new PUT save response', () => saveRequests[requestIndex])
    assert(acknowledgment.status === 200, 'Save HTTP ' + acknowledgment.status)
    await wait('acknowledgment in UI', () => $('.document-editor-status')?.textContent.includes('整篇文书已保存') && $('.document-save-button')?.disabled)
    report.saves.push({ marker, phase, startedAt, finishedAt: now(), status: acknowledgment.status,
      ms: Math.round(performance.now() - start), apiMs: Math.round(acknowledgment.completed - start) })
    await batches
  }
  async function checkPersisted(item, marker) {
    const { workspace } = await api('/api/workspace')
    const saved = workspace.certificates.find(doc => doc.id === item.certificateId)
    assert(saved?.paragraphs.some(block => block.text.includes(marker)), 'Missing persisted edit: ' + marker)
  }
  async function batchImport(item, batch) {
      const form = new FormData()
      const manifest = []
      for (let i = 0; i < 8; i++) {
        const fileName = `合成-材料-${batch + 1}-${i + 1}.txt`
        const part = `合成证据 ${batch + 1}/${i + 1}：案卷附件，仅用于压力测试。\n`
        const content = part.repeat(22000)
        form.append('files', new Blob([content], { type: 'text/plain' }), fileName)
        manifest.push({ fileName, relativePath: '验证目录/' + fileName, sourceMimeType: 'text/plain' })
      }
      form.set('manifest', JSON.stringify(manifest))
      form.set('caseId', item.id)
      const startedAt = now()
      const { assets } = await api('/api/evidences/assets/upload', { method: 'POST', body: form })
      const result = await api('/api/evidences/import?response=compact', { method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ caseId: item.id, processInBackground: true, deferUnderstanding: true,
          files: assets.map(asset => ({ ...asset, directoryId: 'fixture', name: asset.fileName })) }) })
      assert(result.imported === assets.length, 'Import count mismatch')
      report.batches.push({ startedAt, finishedAt: now(), files: result.imported })
  }
  try {
    const status = await api('/qa/status')
    report.fixtures = status.fixtures
    for (const [index, item] of status.cases.entries()) {
      report.stage = 'open ' + item.name
      await enter(item)
      const layoutBefore = pageSnapshot()
      const entry = { name: item.name, layoutBefore }
      report.documents.push(entry)
      assert(layoutBefore.length >= 2 && layoutBefore.some(p => p.appendix) && layoutBefore.some(p => p.table) && layoutBefore.some(p => p.end), 'Missing pagination markers')
      await host('capture', 'doc-' + (index + 1) + '-before').catch(error => report.errors.push(error.message))
      report.stage = 'composition ' + item.name
      await placeCaret()
      const marker = '中文合成验收'
      const firstEvent = report.composition.length
      try {
        await host('Input.imeSetComposition', { text: 'zhongwen', selectionStart: 8, selectionEnd: 8 })
        await host('Input.imeSetComposition', { text: marker, selectionStart: marker.length, selectionEnd: marker.length })
      } catch (error) { report.errors.push(error.message) }
      await host('Input.insertText', { text: marker })
      await save(marker, 'idle')
      await checkPersisted(item, marker)
      entry.compositionEvents = report.composition.slice(firstEvent)
      if (index === 0) {
        report.stage = 'batch import / save'
        report.loadStart = now()
        for (const [i, suffix] of [...'甲乙丙丁戊己庚辛壬癸'].entries()) {
          const token = '并发保存' + suffix
          await placeCaret(`第 ${i + 1} 条`)
          await host('Input.insertText', { text: token })
          await save(token, 'batch', () => batchImport(item, i))
          await checkPersisted(item, token)
          const loaded = report.batches.at(-1)
          const saved = report.saves.at(-1)
          saved.overlapsImport = saved.startedAt <= loaded.finishedAt && saved.finishedAt >= loaded.startedAt
          assert(saved.overlapsImport, 'Save did not overlap with batch import')
        }
        report.loadEnd = now()
      }
      entry.layoutAfter = pageSnapshot()
      entry.samePageCount = entry.layoutAfter.length === entry.layoutBefore.length
      report.stage = 'download ' + item.name
      await api('/qa/export-ready?id=' + encodeURIComponent(item.certificateId), { method: 'POST' })
      const exportButton = await wait('reviewed original DOCX export enabled', () => {
        const element = buttonText('.document-editor-tools button', '导出原格式')
        return element && !element.disabled && element
      })
      exportButton.click()
      await sleep(1500)
      entry.downloadTriggered = true
    }
    report.stage = 'completed'
  } catch (error) { report.failure = String(error.stack ?? error) }
  report.finishedAt = now()
  await fetch('/qa/result', { method: 'POST', body: JSON.stringify(report) })
  bridge?.postMessage({ id: ++sequence, method: 'done', params: {} })
})()
