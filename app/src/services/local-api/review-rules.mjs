import { hasLinkedLegalReferences } from './legal-references.mjs';

const identity = ['E-SUBJ','当事人身份',/(?:反诉原告|反诉被告|原告|被告|答辩人|上诉人|被上诉人)[：:\s]|任职|法定代表人/];
const claim = ['E-CLAIM','诉讼请求',/(?:诉讼请求|请求事项)[：:]\s*[^\s。]|判令|请求法院|请求贵院|请求依法/];
const facts = ['E-FACT','事实与理由',/事实[与和及]理由|双方于|签订|转账|交付|发生|履行|事实经过/];
const evidence = ['E-EVID','证据及证据来源',/证据(?:及|与|来源|目录|清单|材料|[一二三四五六七八九十0-9])|所附材料|附[：:]|来源[：:]/];
const response = ['E-CROSS','答辩意见',/答辩(?:意见|请求|理由)\s*[：:]?\s*\S|无异议|不认可|驳回|维持原判|不同意|予以认可|予以反驳/];
const purpose = ['E-PURP','证明对象',/(?:证明(?:目的|事项|对象|内容)|拟证明)\s*[：:]?\s*\S/];
const focus = ['E-FOCUS','争点或代理意见',/争[议点]|关于|焦点|代理意见/];
const appealError = ['E-ERR','上诉理由或对原审的异议',/上诉理由\s*[：:]?\s*\S|原[审判].{0,30}(?:错误|不当|认定|遗漏)|事实[与和及]理由/];
const date = /\d{4}\s*(?:年|[-./])\s*\d{1,2}\s*(?:月|[-./])\s*\d{1,2}/;

const required = {
  民事起诉状:[identity,claim,facts,evidence],
  '民事答辩状（一审）':[identity,response],
  民事反诉状:[identity,['E-CLAIM','独立反诉请求',/反诉请求\s*[：:]?\s*\S|判令|请求法院|请求贵院|请求依法/],facts,evidence],
  证据清单:[
    ['E-EVID','证据编号或逐件描述',/证据(?:编号|名称|[一二三四五六七八九十0-9])|序号|编号/],
    ['E-EVID','证据来源及内容',/来源[\s：:]|原件|出具|形成|提供|证据内容/],
    purpose,['E-PROC','提交日期',date],
  ],
  质证意见:[
    ['E-EVID','质证对象',/被质证|证据(?:编号|名称|[一二三四五六七八九十0-9])/],
    ['E-CROSS','逐证表态',/认可|异议|采信|真实性|关联性|合法性|证明力/],
  ],
  民事代理词:[
    ['E-SUBJ','代理身份',/受.{1,35}委托|代理人|代理律师|代表.{1,25}(?:原告|被告)/],
    focus,['E-CLAIM','请求法院作出的处理',/请求|支持|驳回|改判/],
  ],
  民事上诉状:[
    identity,['E-PROC','原审法院和案号',/法院.{0,50}(?:[（(]\d{4}[）)]|民初.{0,10}号)|(?:[（(]\d{4}[）)]|民初.{0,10}号).{0,50}法院/s],
    ['E-CLAIM','上诉请求',/上诉请求\s*[：:]?\s*\S|撤销原[判审]|改判|发回重审/],appealError,
  ],
  二审答辩状:[identity,response],
};

const caseNumber = /[（(]\d{4}[）)]\s*[\p{Script=Han}A-Za-z0-9*＊]{2,24}号/u;
const lawArticle = /《[^》]+》\s*第[^，。；\s]+条/;
const numeric = /(?<date>\d{4}\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}\s*日?)|(?<amount>\d[\d,]*(?:\.\d+)?\s*(?:万|亿)?元)|(?<rate>\d+(?:\.\d+)?\s*%)/g;
const compact = text => text.normalize('NFKC').replace(/[\s，,。；;！？!?]/g, '');
export const sameReviewText = (left,right) => Boolean(compact(left)) && compact(left) === compact(right);

export function elementType(text, title) {
  const value = text.trim();
  const originalCase = /本案|原审|原判|一审裁判/.test(value) || ['民事上诉状','二审答辩状'].includes(title);
  if (caseNumber.test(value) && (!originalCase || /类案|他案|案例|参考判决/.test(value))) return 'E-CASE';
  if (lawArticle.test(value)) return 'E-LAW';
  if (/^(?:反诉原告|反诉被告|原告|被告|答辩人|上诉人|被上诉人)[：:]/.test(value)) return 'E-SUBJ';
  if (/^(?:[一二三四五六七八九十\d]+[、.．]\s*)?(?:请求|判令|撤销|改判|驳回)/.test(value)) return 'E-CLAIM';
  if (title === '证据清单') return 'E-EVID';
  if (title === '质证意见') return 'E-CROSS';
  if (/^(?:此致|具状人|签名|盖章|\d{4}年\d{1,2}月\d{1,2}日$)/.test(value)) return 'E-PROC';
  return 'E-FACT';
}

export function requiredReviewSources(type, text) {
  if (type === 'E-CASE') return /可比|类似本案|与本案相同|参照适用/.test(text) ? ['l1','l2','l3'] : ['l3'];
  if (type === 'E-LAW') return /据此|本案.*(?:违反|适用|构成)|适用于本案/.test(text) ? ['l1','l2'] : ['l2'];
  if (['E-CLAIM','E-SUBJ','E-PROC'].includes(type) && !/送达之日|届满|应当.{0,10}日|期限自/.test(text)) return [];
  return ['l1'];
}

export function originalElementFinding(type, text) {
  const present = type === 'E-SUBJ' ? /(?:原告|被告|答辩人|上诉人|被上诉人|代理人|代理律师)[：:]\s*[^\s。；:：]/.test(text)
    : type === 'E-CLAIM' ? claim[2].test(text) || /^(?:(?:反诉请求|上诉请求)[：:]|(?:[一二三四五六七八九十\d]+[、.．]\s*)?(?:请求|判令|撤销|改判|驳回))\s*[^\s。；]/.test(text)
    : /此致|法院|签[名字章]|具状人|盖章|管辖/.test(text) || date.test(text);
  return present ? { status:'pass', reason:'当前段落已载明相关原文要素。' }
    : { status:'fail', issue:'原文要素', reason:'当前段落未识别到可核对的原文要素。' };
}

export function omissionFinding(document, issue, text) {
  const rule = required[document.title]?.[issue.ruleIndex] ?? required[document.title]?.find(([, label]) => label === issue.field);
  if (rule?.[2].test(text)) return { status:'pass', issue:undefined, reason:'已补充并核对原文记载。' };
  return { status:'fail', issue:'要素缺失', reason:`补充内容仍未识别到「${issue.field || issue.label || '缺失要素'}」。` };
}

const headingText = /^[\s#]*(?:[一二三四五六七八九十\d]+[、.．]\s*)?(?:诉讼请求|反诉请求|上诉请求|事实[与和及]理由|答辩意见|答辩理由|上诉理由|质证意见|代理意见|证据说明)[：:]?$/;
const titleText = /^[\s#]*(?:民事)?(?:起诉状|答辩状|反诉状|证据清单|证据目录|质证意见|代理词|书面代理意见|上诉状|二审答辩状)(?:[（(](?:一审|二审)[）)])?\s*$/;
const sentenceEnd = /[。！？；!?;\n]/u;
const pairs = new Map([['（','）'],['(',')'],['《','》'],['【','】'],['[',']'],['“','”'],['‘','’'],['「','」'],['『','』']]);
const ordinal = /^\s*(?:\d+|[一二三四五六七八九十a-z])\.$/i;
const abbreviation = /\b(?:Mr|Mrs|Ms|Dr|Prof|No|Art|Sec|Fig|St|vs|Inc|Ltd|Co)\.$/i;

function sentences(text) {
  const stack = [];
  const result = [];
  let start = 0;
  for (let index = 0; index < text.length; index++) {
    const value = text[index];
    if (value === stack.at(-1)) { stack.pop(); continue; }
    if (pairs.has(value)) stack.push(pairs.get(value));
    if (stack.length) continue;
    const period = value === '.' && (index === text.length - 1 || /\s/u.test(text[index + 1]));
    if (!sentenceEnd.test(value) && (!period || ordinal.test(text.slice(start,index + 1)) || abbreviation.test(text.slice(start,index + 1)))) continue;
    while (index + 1 < text.length && sentenceEnd.test(text[index + 1])) index++;
    const quote = text.slice(start,index + 1).trim();
    if (quote) result.push(quote);
    start = index + 1;
  }
  const rest = text.slice(start).trim();
  if (rest) result.push(rest);
  return result;
}

export function reviewBody(document, rows = document.paragraphs) {
  return (rows ?? []).map((row,index) => {
    const unit = typeof row === 'string' ? { text:row, block:index } : row;
    const heading = unit.heading || (!unit.position && headingText.test(unit.text.trim()));
    return { ...unit, heading:heading || (index === 0 && !unit.position && titleText.test(unit.text)),
      location:unit.position || `第 ${index + (document.file ? 1 : 2)} 段` };
  }).filter(unit => unit.text.trim());
}

export function materialRegionLocation(region, index) {
  const page = region.locator?.page ?? region.page;
  const paragraph = region.locator?.paragraph ?? (region.sourceLine != null ? region.sourceLine + 1 : undefined);
  return region.label || (paragraph ? `第 ${paragraph} 段` : region.locator?.page ? `第 ${page} 页` : `第 ${index + 1} 段`);
}

export function matchingMaterialSources(materials, text) {
  const needle = compact(text);
  if (!needle) return [];
  for (const material of materials) {
    const normalized = material.regions.map(region => compact(region.text)).join('');
    const start = normalized.indexOf(needle);
    if (start < 0) continue;
    let cursor = 0;
    const parts = material.regions.flatMap((region,index) => {
      const offsets = [];
      let offset = 0;
      for (const character of region.text) {
        for (let i = 0; i < compact(character).length; i++) offsets.push({ start:offset, end:offset + character.length });
        offset += character.length;
      }
      const first = Math.max(0,start - cursor);
      const end = Math.min(offsets.length,start + needle.length - cursor);
      cursor += offsets.length;
      if (first >= end) return [];
      const excerpt = region.text.slice(first ? offsets[first].start : 0,
        end === offsets.length ? region.text.length : offsets[end - 1].end);
      return [{ region, excerpt, location:materialRegionLocation(region,index) }];
    });
    if (!parts.length || !sameReviewText(parts.map(part => part.excerpt).join(''),text)) continue;
    const first = parts[0];
    const last = parts.at(-1);
    return [{ material:material.id, name:material.name, region:first.region.id, materialRegionIds:parts.map(part => part.region.id),
      parseRevision:material.parseRevision, text:parts.map(part => part.region.text).join('\n'), excerpt:parts.map(part => part.excerpt).join('\n'),
      location:first.location === last.location ? first.location : first.location + ' 至 ' + last.location }];
  }
  return [];
}

const sourceNames = { l1:'案件材料', l2:'权威法条全文及适用版本', l3:'可回查的案例原文' };
export const legalReviewIssue = '法源待复核';

export function passageFinding(type, text, sources, prior, retrievedStatutes = []) {
  const requiredSources = requiredReviewSources(type,text);
  if (prior?.clearedWarning || prior?.status === 'note') {
    return { requiredSources, sources:prior.sources ?? (prior.source ? [prior.source] : []),
      status:prior.status, reason:prior.reason, issue:prior.issue };
  }
  const manual = (prior?.sources ?? (prior?.source ? [prior.source] : [])).filter(source => source.manual);
  const material = manual.some(source => source.material && compact(source.excerpt || source.text || '').includes(compact(text)))
    ? [] : sources;
  const linked = [...manual, ...material];
  const missing = requiredSources.filter(source => source === 'l1'
    ? !linked.some(entry => entry.material && compact(entry.excerpt || entry.text || '').includes(compact(text)))
    : !hasLinkedLegalReferences(source,text,manual,retrievedStatutes));
  const linkedLegal = requiredSources.some(source => source !== 'l1');
  const retrievedLaw = !missing.length && requiredSources.includes('l2') && retrievedStatutes.length > 0 &&
    !hasLinkedLegalReferences('l2',text,manual);
  const finding = !requiredSources.length ? originalElementFinding(type,text)
    : missing.length ? { status:'miss', reason:`当前可回查来源不足。待核对${missing.map(source => sourceNames[source]).join('、')}。` }
    : linkedLegal ? { status:'miss', issue:legalReviewIssue, reason:retrievedLaw
      ? '已检索到对应法条，待复核原文、版本及适用性。' : '已关联对应法源，待复核原文、版本及适用性。' }
    : { status:'pass', reason:'在卷内来源定位到当前段落的相同表述。' };
  return { requiredSources, sources:linked, ...finding };
}

function checkPassage(type, text, materials, prior) {
  const automatic = requiredReviewSources(type,text).includes('l1') ? matchingMaterialSources(materials,text) : [];
  return passageFinding(type,text,automatic,prior);
}

const severity = { fail:5, miss:4, pending:3, warn:2, note:1, pass:0 };

function summarizeElements(elements) {
  const score = item => severity[item.status] - (item.issue === legalReviewIssue ? 0.5 : 0);
  const worst = elements.reduce((left,right) => score(right) > score(left) ? right : left);
  const failures = elements.filter(({ status }) => status === 'fail' || status === 'miss').length;
  return { status:worst.status, issue:worst.issue,
    reason:failures ? `${elements.length} 项块内核验中有 ${failures} 项待处理。${worst.reason}`
      : worst.status === 'warn' || worst.status === 'pending' ? worst.reason : `此块的 ${elements.length} 项检查已分别完成。` };
}

export function refreshLinkedLegalReview(item) {
  if (item.clearedWarning || item.rechecking || item.awaitingRecheck) return item;
  const linked = item.sources ?? (item.source ? [item.source] : []);
  if (!linked.some(source => source.manual && ['statute','case'].includes(source.kind)) &&
      item.issue !== legalReviewIssue && !item.elementChecks?.some(row => row.issue === legalReviewIssue)) return item;
  function refresh(row) {
    if (row.status !== 'miss' || !row.text || row.issue && row.issue !== '缺源' && row.issue !== legalReviewIssue ||
        !requiredReviewSources(row.type,row.text).some(source => source !== 'l1')) return row;
    const evidence = (row.sources ?? linked).filter(source => source.material && !source.manual);
    const { issue, reason } = passageFinding(row.type,row.text,evidence,item);
    return issue === row.issue && reason === row.reason ? row : { ...row, issue, reason };
  }
  if (!item.elementChecks?.length) return refresh(item);
  const elementChecks = item.elementChecks.map(refresh);
  if (elementChecks.every((row,index) => row === item.elementChecks[index])) return item;
  const { issue, reason } = summarizeElements(elementChecks);
  return { ...item, elementChecks, ...(item.status === 'miss' ? { issue, reason } : {}) };
}

export function verifySelectedPassage(item, title, materials) {
  const type = item.type || elementType(item.text,title);
  const quotes = sentences(item.text);
  const elements = quotes.length > 1 && !item.clearedWarning && item.status !== 'note' ? quotes.map(text => {
    const element = elementType(text,title);
    return { type:element, text, ...checkPassage(element,text,materials,item) };
  }) : [];
  let finding = checkPassage(type,item.text,materials,item);
  if (elements.length) {
    const sources = new Map(elements.flatMap(row => row.sources.map(source =>
      [JSON.stringify([source.material,source.region,source.kind,source.name,source.location,source.excerpt]),source])));
    finding = { ...summarizeElements(elements),
      sources:[...sources.values()], requiredSources:[...new Set(elements.flatMap(row => row.requiredSources))],
      elementChecks:elements };
  }
  return { ...item, type, issue:undefined, ...finding, source:finding.sources[0],
    awaitingRecheck:false, rechecking:false };
}

export function bodyReviewItems(document, materials, body = reviewBody(document), waiting = false) {
  const used = new Set();
  const previous = document.items.filter(item => !item.kind && !item.box);
  const reserved = new Set(document.items.map(item => item.id));
  const inserted = new Set();
  for (const item of document.items.filter(row => row.kind === 'omission' && row.inserted && row.text)) {
    const lines = item.text.split('\n');
    const matches = (_,index) => lines.every((line,offset) => body[index+offset]?.text.trim() === line.trim());
    const block = body.findIndex((unit,index) => item.block != null && unit.block === item.block && matches(unit,index));
    const start = block >= 0 ? block : body.findLastIndex(matches);
    if (start >= 0) lines.forEach((_,offset) => inserted.add(start+offset));
  }
  return body.flatMap(({ text, block, position, heading },index) => heading || inserted.has(index) ? [] : sentences(text).map((quote,segment) => {
    const positionId = `${document.id}/body/${index}/${segment}`;
    const prior = previous.find(item => !used.has(item.id) && item.text === quote &&
      (item.id === positionId || (position ? item.position === position && item.block === block : item.block === block && !item.position)))
      ?? previous.find(item => !used.has(item.id) && item.text === quote);
    let id = prior?.id ?? positionId;
    if (!prior) while (reserved.has(id)) id += '/new';
    used.add(id);
    const type = elementType(quote,document.title);
    const finding = waiting && !prior?.clearedWarning && prior?.status !== 'note'
      ? { requiredSources:requiredReviewSources(type,quote), status:'pending', reason:'等待拆解复核与出处核验。' }
      : checkPassage(type,quote,materials,prior);
    return { ...prior, id, block, position, type, label:undefined, text:quote, ...finding,
      source:waiting ? prior?.source : finding.sources[0] };
  }));
}

export function documentChecks(document, blockItems, paragraphs = document.file ? null : document.paragraphs) {
  const prior = new Map(document.items.filter(item => item.kind).map(item => [item.id, item]));
  const explicit = [...prior.values()].filter(item => item.inserted || item.clearedWarning ||
    !item.id.startsWith(document.id + '/check/')).map(item => item.inserted && item.status === 'pending' && item.text
      ? { ...item, ...omissionFinding(document,item,item.text) } : item);
  const gaps = document.coverage?.gaps ?? [];
  const gapPages = [...new Set(gaps.map(gap => gap.page).filter(Boolean))];
  const generated = [];
  for (const [index, gap] of gaps.entries()) {
    const id = `${document.id}/check/coverage/${gap.page ?? index}`;
    if (explicit.some(item => item.id === id)) continue;
    generated.push({ ...prior.get(id), id, kind:'coverage', type:'E-FACT', status:'fail', issue:'覆盖缺口',
      position:gap.page ? `第 ${gap.page} 页` : '文书级', reason:gap.reason || '部分页面没有可读文本。' });
  }

  const units = reviewBody(document,paragraphs);
  const body = units.filter(unit => !unit.heading);
  if (!body?.length) return { items:[...blockItems, ...explicit, ...generated], consistency:document.consistency };
  if (!gaps.length) {
    const fullText = units.filter(unit => unit.text.trim() !== document.title).map(unit => unit.text).join('\n');
    for (const [ruleIndex, [type, field, pattern]] of (required[document.title] ?? []).entries()) {
      const id = `${document.id}/check/omission/${ruleIndex}`;
      if (pattern.test(fullText) || explicit.some(item => item.id === id)) continue;
      generated.push({ ...prior.get(id), id, kind:'omission', status:'fail', issue:'要素缺失',
        type, field, ruleIndex, reason:`文书原文未识别到「${field}」。` });
    }
  }

  const issues = [];
  const groups = new Map();
  const displayed = [...blockItems,...explicit.filter(item => item.inserted)];
  body.forEach(unit => {
    for (const quote of sentences(unit.text)) {
      const values = [];
      const pattern = compact(quote.normalize('NFKC').replace(numeric, (raw, ...args) => {
        const named = args.at(-1);
        const name = Object.keys(named).find(key => named[key]);
        values.push(name === 'date' ? raw.match(/\d+/g).map(Number).join('-') : compact(raw));
        return `<${name}>`;
      }));
      if (!values.length) continue;
      const matches = groups.get(pattern) ?? new Map();
      const value = values.join('|');
      const compatibleChunks = displayed.filter(row => row.chunk && row.text.includes(quote));
      const item = displayed.find(row => (unit.position ? row.position === unit.position : row.block === unit.block) &&
        row.text?.includes(quote)) ?? displayed.find(row => row.text === quote) ??
        (compatibleChunks.length === 1 ? compatibleChunks[0] : undefined);
      if (!matches.has(value)) matches.set(value, { id:item?.id, location:unit.location, quote });
      groups.set(pattern,matches);
    }
  });
  for (const matches of groups.values()) if (matches.size > 1) {
    issues.push({ id:`numeric-${issues.length}`, title:'相同表述的数值不同',
      reason:'请核对金额、日期或比例是否描述同一事项，并确认正确记载。', refs:[...matches.values()].slice(0,6) });
  }

  const detached = blockItems.filter(item => item.box && !item.box.current?.length);
  if (detached.length) issues.unshift({ id:'anchor-coverage', title:'原文或依赖位置待修复',
    reason:'发现核验块位置与当前原文不一致，请复核切块后重新核验。',
    refs:detached.map(item => ({ id:item.id, location:'核验块', quote:item.text })) });
  return { items:[...blockItems, ...explicit, ...generated], consistency:{
    status:detached.length ? 'blocked' : issues.length ? 'review' : gaps.length ? 'limited' : 'clear',
    issues, checkedUnits:body.length, checkedBlocks:displayed.length, gapPages,
  } };
}
