const ordinal = '[0-9零〇一二三四五六七八九十百千]{1,12}';
const ordinalToken = new RegExp(ordinal, 'gu');
const standaloneOrdinal = new RegExp(`^${ordinal}$`, 'u');
const article = new RegExp(`^\\s*第\\s*(${ordinal}(?:\\s*[、,，]\\s*第?${ordinal})*)\\s*条(?:之(${ordinal}))?(?:\\s*第[（(]?${ordinal}[）)]?[款项目])*`, 'u');
const lawTitle = /《([^《》\n\r]+)》|(?:^|[\s，。；、：:,;(]|依据|根据|依照|按照|适用|参照)((?:中华人民共和国)?(?:民法典|生态环境法典))/gu;
const articleSeparator = /^\s*(?:[、,，]|以及|和|及|与|或|至)/u;
const caseNumber = /\(\d{4}\)\s*[\p{Script=Han}A-Za-z0-9*]{2,24}号/gu;
const digits = '零一二三四五六七八九';
const units = { 十:10, 百:100, 千:1000 };

function articleNumber(value) {
  const decimal = value.replace(/[零〇一二三四五六七八九]/gu, char => char === '〇' ? 0 : digits.indexOf(char));
  if (/^\d+$/u.test(decimal)) return String(Number(decimal));
  let number = 0, digit = 0, lastUnit = 10000;
  for (const [index, char] of [...decimal].entries()) {
    const unit = units[char];
    if (!unit) {
      if (digit) return value;
      digit = Number(char);
      continue;
    }
    if (index === 0 && unit === 10) digit = 1;
    if (!digit || unit >= lastUnit) return value;
    number += digit * unit;
    digit = 0;
    lastUnit = unit;
  }
  return String(number + digit);
}

function articleNumbers(text) {
  const result = [];
  let rest = text.normalize('NFKC').trim();
  if (standaloneOrdinal.test(rest)) return [articleNumber(rest)];
  while (rest) {
    const match = article.exec(rest);
    if (!match) break;
    const suffix = match[2] ? '之' + articleNumber(match[2]) : '';
    for (const ordinal of match[1].matchAll(ordinalToken)) result.push(articleNumber(ordinal[0]) + suffix);
    const tail = rest.slice(match[0].length);
    const separator = articleSeparator.exec(tail);
    if (!separator) break;
    rest = tail.slice(separator[0].length);
  }
  return result;
}

function regulation(name) {
  return (name.match(/《([^》]+)》/u)?.[1] ?? name).replace(/\s/gu,'').replace(/^中华人民共和国/u,'');
}

function statutes(text) {
  const normalized = text.normalize('NFKC');
  return [...normalized.matchAll(lawTitle)].flatMap(match => {
    const name = regulation(match[1] ?? match[2]);
    return articleNumbers(normalized.slice(match.index + match[0].length)).map(number => name + '\0' + number);
  });
}

function cases(text) {
  return [...text.normalize('NFKC').matchAll(caseNumber)].map(match => match[0].replace(/\s/gu,''));
}

export function hasLinkedLegalReferences(type, text, sources, retrieved = []) {
  const required = type === 'l2' ? statutes(text) : cases(text);
  if (!required.length) return false;
  const statuteKeys = source => {
    const name = source.name.normalize('NFKC').trim().replace(/\s*\((?:19|20)\d{2}年?\s*(?:修订|修正|修改|版)\)\s*$/u,'');
    const location = (source.location || source.loc || '').replace(/\s/gu,'');
    return articleNumbers(location).map(number => regulation(name) + '\0' + number);
  };
  const linked = new Set(sources.flatMap(source => {
    if (source.material || !(source.excerpt || source.text || '').trim()) return [];
    if (type === 'l2' && source.kind === 'statute' && source.name) {
      return statuteKeys(source);
    }
    if (type === 'l3' && source.kind === 'case') {
      return [source.caseNumber, source.location, source.loc, source.name].filter(Boolean).flatMap(cases)
        .filter(number => /\d号$/u.test(number) && !number.includes('*'));
    }
    return [];
  }));
  if (type === 'l2') {
    for (const source of retrieved) {
      if (source.material || source.kind !== 'statute' || !source.id || !source.name) continue;
      for (const key of statuteKeys(source)) linked.add(key);
    }
  }
  return required.every(reference => linked.has(reference));
}
