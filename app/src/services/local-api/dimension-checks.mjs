import { validCandidate } from './docling.mjs';

const currency = String.raw`(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?`;
const totalLoss = new RegExp(String.raw`(?:本案|本次合作)(?:全部|最终|实际|累计|总){0,3}(?:亏损|损失)(?:总?(?:金额|额))?(?:为|是|:)?(${currency})元`, 'g');
const division = new RegExp(String.raw`(?<![0-9.,+\-负])(${currency})元\((${currency})(?:元)?÷([1-9][0-9]*)\)`, 'g');
const dayRange = /(\d{4})年(\d{1,2})月(\d{1,2})日(?:至|到)(\d{4})年(\d{1,2})月(\d{1,2})日,?共(?:计)?(\d+)天/g;
const quoteIntroducer = /(?:提出|表示|告知|确认|回复|写道|称)(?:[^:：—。！？；，\n"“”]{1,24}(?:[:：]|——))?[:：—\s]*(?=["“])/gu;
const quotedText = /^\s*["“]([^"”\n]+)["”]/u;

const compact = text => text.normalize('NFKC').replace(/\s+/gu, '');
const quoteKey = text => compact(text).replace(/[。.!！?？]+$/u, '');
const cents = text => {
  const [whole, fraction = ''] = text.replaceAll(',', '').split('.');
  return BigInt(whole) * 100n + BigInt(fraction.padEnd(2,'0'));
};
const money = value => `${value / 100n}.${String(value % 100n).padStart(2,'0')} 元`;

function sourceRef(material, region) {
  return {
    material:material.id, name:material.name, region:region.id, text:region.text,
    parseRevision:material.parseRevision || 1,
    location:region.locator?.page ? `第 ${region.locator.page} 页` :
      region.locator?.paragraph ? `第 ${region.locator.paragraph} 段` : '原文摘录',
  };
}

function uniqueTotal(text) {
  const values = new Map(Array.from(compact(text).matchAll(totalLoss), match => [cents(match[1]), match[0]]));
  if (values.size !== 1) return null;
  const [[value, excerpt]] = values;
  return { value, excerpt };
}

function compareExternal(text, sources) {
  const rows = [];
  const documentLoss = uniqueTotal(text);
  let warning = false;
  for (const source of sources) {
    const loss = uniqueTotal(source.text);
    if (documentLoss && loss) {
      const equal = loss.value === documentLoss.value;
      warning ||= !equal;
      rows.push({ field:'总亏损金额', claim:documentLoss.excerpt, compared:source.text, source, equal });
    }
    if (source.differences?.length) {
      warning = true;
      rows.push({ field:source.differences.join('、'), claim:text, compared:source.text, source });
    }
  }
  if (!rows.length) return undefined;
  return {
    status:warning ? '预警' : '通过',
    reason:warning ? '以下记载存在待核对的差异。' : '定位到的两处总亏损金额记载相同。',
    rows,
  };
}

function checkQuoteCoverage(text, getRegions) {
  const quotes = new Set();
  let incomplete = /^\s*[^"“]*["”]\s*[,，]/u.test(text);
  for (const intro of text.matchAll(quoteIntroducer)) {
    let rest = text.slice(intro.index + intro[0].length);
    while (/^\s*["“]/u.test(rest)) {
      const match = rest.match(quotedText);
      if (!match) {
        incomplete = true;
        break;
      }
      quotes.add(match[1]);
      rest = rest.slice(match[0].length);
    }
  }
  if (!quotes.size) return undefined;
  const regions = getRegions();
  const rows = Array.from(quotes, claim => {
    const key = quoteKey(claim);
    const match = key.length >= 3 && !/(?:…|\.{3,})/u.test(claim) && regions.find(region => region.text.includes(key));
    return match ? { field:'直接引文', claim, compared:match.region.text, source:sourceRef(match.material, match.region) }
      : { field:'直接引文', claim, compared:'未找到可定位的连续全文。' };
  });
  const found = rows.filter(row => row.source).length;
  const complete = !incomplete && found === rows.length;
  return {
    status:complete ? '通过' : '未核实',
    reason:`已回查 ${found}/${rows.length} 条可识别直接引文的完整字面摘录。${incomplete ? '块边缘另有未闭合引语。' : ''}`,
    rows,
  };
}

function checkScope(text, consistency, completeness) {
  const allocation = text.match(/[^。！？\n]*(?:应当(?:严格)?按照[^。！？\n]*(?:分担|承担)|应承担|由[^。！？\n]+承担|诉讼请求)[^。！？\n]*/u);
  const onlyAmount = allocation && consistency?.rows.find(row => row.field === '总亏损金额' && row.source.basis === '仅金额对应');
  if (onlyAmount) return {
    status:'预警', reason:'该出处仅能对照总亏损金额。分担比例、责任和法律依据需另行核对。',
    rows:[{ field:'分担主张', claim:allocation[0], compared:onlyAmount.compared, source:onlyAmount.source }],
  };
  const inference = text.match(/(?:该(?:言论|陈述|表述|原话)|上述(?:引文|言论|陈述))(?:足以|充分)?(?:证明|表明)[^。！？\n]*/u);
  const quote = inference && completeness?.rows.find(row => row.source);
  if (quote && text.indexOf(quote.claim) < inference.index) return {
    status:'预警', reason:'该摘录只能回查引语本身，仍需独立证据支持引语之后的推断。',
    rows:[{ ...quote, claim:inference[0] }],
  };
}

function calendarDay(year, month, day) {
  const stamp = `${year}-${month.padStart(2,'0')}-${day.padStart(2,'0')}`;
  const date = new Date(`${stamp}T00:00:00Z`);
  return Number.isFinite(+date) && date.toISOString().startsWith(stamp) ? +date / 86400000 : null;
}

function checkDocumentLogic(text) {
  const input = compact(text);
  const rows = Array.from(input.matchAll(division), ([claim, result, dividend, divisor]) => {
    const count = BigInt(divisor);
    const calculated = (2n * cents(dividend) + count) / (2n * count);
    return { field:'金额除法', claim, compared:`按分四舍五入为 ${money(calculated)}`, equal:calculated === cents(result) };
  });
  for (const [claim, a, b, c, d, e, f, days] of input.matchAll(dayRange)) {
    const from = calendarDay(a,b,c);
    const to = calendarDay(d,e,f);
    if (from === null || to === null || to < from) continue;
    const elapsed = to - from;
    rows.push({ field:'持有或起止期间', claim, compared:`相隔 ${elapsed} 天，计入起止日共 ${elapsed + 1} 天。`,
      equal:Number(days) === elapsed || Number(days) === elapsed + 1 });
  }
  if (!rows.length) return undefined;
  const warning = rows.some(row => !row.equal);
  return {
    status:warning ? '预警' : '通过',
    reason:warning ? '文书所列结果与原文给出的计算条件存在差异。' : '已复算文书明确写出的算式或日期区间。',
    rows,
  };
}

export function createDimensionVerifier(materials) {
  const ready = materials.filter(material => material.status === 'ready');
  let searchable;
  const getRegions = () => searchable ??= ready.flatMap(material => material.regions.map(region => ({
    material, region, text:compact(region.text),
  })));
  return item => {
    const sources = (item.candidates ?? []).filter(candidate => validCandidate(candidate, ready));
    for (const linked of item.sources ?? (item.source ? [item.source] : [])) {
      if (linked.material && validCandidate(linked,ready) &&
          !sources.some(source => source.material === linked.material && source.region === linked.region)) sources.push(linked);
    }
    const localized = sources.map(source => {
      const material = ready.find(row => row.id === source.material);
      const region = material.regions.find(row => row.id === source.region);
      return { ...source, ...sourceRef(material, region) };
    });
    const a2 = compareExternal(item.text, localized);
    const a3 = checkQuoteCoverage(item.text, getRegions);
    return { A2:a2, A3:a3, A4:checkScope(item.text, a2, a3), A5:checkDocumentLogic(item.text) };
  };
}

export function verifyBlockDimensions(item, materials) {
  return createDimensionVerifier(materials)(item);
}
