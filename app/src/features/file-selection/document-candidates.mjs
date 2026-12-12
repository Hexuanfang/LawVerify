const documentKinds = [
  [/二审.*答辩状|上诉答辩状|答辩状.*二审/, '二审答辩状'],
  [/答辩状/, '民事答辩状（一审）'],
  [/起诉状/, '民事起诉状'],
  [/反诉状/, '民事反诉状'],
  [/上诉状/, '民事上诉状'],
  [/证据(?:清单|目录)/, '证据清单'],
  [/质证意见/, '质证意见'],
  [/代理词/, '民事代理词'],
];

export function documentCandidate(file) {
  const name = file.name.normalize('NFKC');
  const kinds = documentKinds.filter(([pattern]) => pattern.test(name)).map(([, type]) => type);
  if (kinds[0] === '二审答辩状') kinds.splice(1, 1);
  if (!kinds.length) return null;
  return { file, type: kinds.length === 1 ? kinds[0] : '' };
}
