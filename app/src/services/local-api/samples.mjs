import { regionList } from './mock.mjs';
import wechatImage from './sample-assets/wechat.png?url';
import wechatRows from './sample-assets/wechat-regions.json';

const wechatRegions = wechatRows.map(([key, label, text, x, y, width, height]) => ({
  id: key.startsWith('example:') ? 'r1' : key, label, text, page: 1,
  locator: { page: 1, box: [x / 560, y / 1420, (x + width) / 560, (y + height) / 1420] },
}));


const rows = [
  ['原告：王某，男，住北京市朝阳区。'],
  ['被告：李某，男，住北京市海淀区。'],
  ['诉讼请求', 'heading'],
  ['一、判令被告偿还借款本金500,000元；', 'indent'],
  ['二、判令被告支付利息（以500,000元为基数，按年利率12%，自2023年3月15日起计算至实际清偿之日）；', 'indent'],
  ['三、本案诉讼费用由被告承担。', 'indent'],
  ['事实与理由', 'heading'],
  ['2023年3月15日，被告以经营周转为由向原告借款500,000元，并出具借条一张，约定借期一年，年利率12%。同日，原告通过招商银行向被告转账500,000元。', 'indent'],
  ['借款到期后，原告多次通过微信催收。2024年3月20日，被告在微信中回复“钱我认，再宽限两个月”。宽限期届满后，被告仍未偿还剩余借款。', 'indent'],
  ['被告于2023年4月1日向原告支付利息30,000元，此后再未支付任何款项。', 'indent'],
  ['被告名下另有房产两套，具备偿还能力。', 'indent'],
  ['依据《中华人民共和国民法典》第六百七十五条、第五百七十七条，被告应当偿还本金并支付利息。', 'indent'],
  ['类案参考：（2021）京01民终1234号民事判决认定，出借人通过银行转账交付借款并持有借条的，借贷关系成立。', 'indent'],
  ['综上，请求法院支持原告全部诉讼请求。', 'indent'],
  ['此致'], ['北京市朝阳区人民法院'], ['具状人：王某'], ['2024年6月15日'],
];

const materials = [
  ['借条原件.jpg', '借条正文：今向王某借款人民币500,000元，借款期限一年，年利率为12%。\n\n借款人：李某。借款日期：2023年3月15日。'],
  ['招商银行流水.png', '2023-03-15　王某向李某转账 500,000 元，摘要：借款。\n\n2023-04-11　李某向王某转账 35,000 元，摘要：利息。'],
  ['微信聊天截图.png', '2024年3月20日，李某：钱我认，再宽限两个月。'],
  ['原告身份证.jpg', '王某，男，住北京市朝阳区。'],
  ['被告户籍信息.pdf', '李某，男，住北京市海淀区。'],
  ['一审判决书.pdf', '演示材料 · 民间借贷纠纷，法院确认借款交付。'],
].map(([name, text], index) => ({ id: `material-${index}`, name, regions: index === 2 ? wechatRegions : regionList(text), status: 'ready' }));

const items = [
  [9, 'fail', '事实陈述', '文书日期金额与流水矛盾，且“此后未再付”与该笔付款冲突。', 1],
  [10, 'miss', '事实陈述', '本案原材料缺少不动产登记信息。'],
  [4, 'warn', '数额计算', '基数与利率有据，但未展示利息算式，立案与质证时难复核。', 0],
  [0, 'note', '主体身份', '已定位演示身份材料，核对提交版本时需检查脱敏情况。', 3],
  [7, 'pass', '事实陈述', '借条原件与流水同日同额，借贷合意与交付互证。', 0],
  [8, 'note', '事实陈述', '消息原文命中；截图为传来证据，已标“未经公证”。', 2],
  [11, 'pass', '法条引用', '民法典 675 / 577 现行有效，引文与库内逐字一致，要件匹配。'],
  [12, 'pass', '案例引用', '案号命中，要旨与判决书一致，严格命中（民间借贷+借条+转账）。'],
].map(([block, status, label, reason, material], index) => ({
  id: `review-${index}`, block, status, label, reason, text: rows[block][0],
  source: material === undefined ? undefined : {
    material: materials[material].id, region: index === 0 ? 'r2' : 'r1',
    name: materials[material].name,
    text: materials[material].regions.find(region => region.id === (index === 0 ? 'r2' : 'r1')).text,
    location: index === 0 ? '第5页 · 2023-04-11 行' : '整页',
  },
}));

// 1207 原型的演示判据只用于原有示例声明，不参与真实案件判定。
const demoReview = {
  0:{ checks:{ A1:'通过' }, location:'正面 · 姓名栏', excerpt:'王某（演示材料）' },
  4:{ location:'利率约定行', excerpt:'年利率12%，到期还本付息',
    advice:'建议写明算式：500,000 × 12% × 实际天数 ÷ 365，并列出截至起诉日的金额。' },
  7:{ checks:{ A1:'通过', A2:'通过' }, location:'整页 · 借条正文',
    excerpt:'今借到王某人民币伍拾万元整（¥500,000），借期一年，年利率12%。借款人：李某 2023.3.15',
    additional:{ name:'招商银行流水.png', material:'material-1', region:'r1', location:'第3页 · 2023-03-15 行', excerpt:'20230315 王某→李某 500,000.00 借款' } },
  8:{ location:'2024-03-20 21:47', excerpt:'李某：“钱我认，再宽限两个月，这段时间确实周转不开。”',
    advice:'当庭出示手机原始记录，或补办公证保全。不影响主干事实。' },
  9:{ checks:{ A1:'通过', A2:'不通过', A5:'预警' }, excerpt:'20230411 李某→王某 35,000.00 利息',
    diff:{ head:['核对项','文书','原材料'], rows:[['日期','2023-04-01','2023-04-11'],['金额','30,000 元','35,000 元']] },
    advice:'改为 4 月 11 日、35,000 元；删去“此后未再支付”，或补 4 月 1 日 3 万元凭证。改声明后可局部重核。' },
  10:{ checks:{ A1:'不通过' }, advice:'删除该句，或补充不动产登记查询结果后再核验。' },
  11:{ checks:{ B1:'通过', B2:'通过', B4:'通过' },
    additional:{ kind:'statute', name:'中华人民共和国民法典', location:'第六百七十五条 / 第五百七十七条', editable:true,
      excerpt:'借款人应当按照约定的期限返还借款。……违约责任。',
      articles:[
        { location:'第五百七十七条', level:'现行有效', date:'2021-01-01', publication:'主席令第六十三号',
          text:'当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。' },
        { location:'第六百七十五条', level:'现行有效', date:'2021-01-01', publication:'主席令第六十三号',
          text:'借款人应当按照约定的期限返还借款。对借款期限没有约定或者约定不明确，依据本法第五百一十条的规定仍不能确定的，借款人可以随时返还；贷款人可以催告借款人在合理期限内返还。' },
      ] } },
  12:{ checks:{ C1:'通过', C3:'通过', C4:'通过', C5:'通过' },
    additional:{ kind:'case', name:'（2021）京01民终1234号', location:'北京一中院 · 2021-08-12 · 本院认为 第8页', editable:true,
      caseNumber:'（2021）京01民终1234号', title:'王某诉李某民间借贷纠纷', documentType:'民事判决书',
      court:'北京市第一中级人民法院', date:'2021-08-12', level:'普通案例 · 参考',
      excerpt:'借条原件+银行转账凭证，借贷关系成立。',
      text:'本院认为：出借人提交借条原件并出具银行转账凭证，被上诉人对签名真实性无异议，双方借贷关系成立。上诉人主张已部分偿还，但未提交相应凭证，本院不予采信。',
      highlights:['借条原件','银行转账凭证','成立'],
      match:{ label:'严格命中', reason:'案由相同 + 争点相同 + 关键事实匹配' } } },
};

export function sampleReviewDetails(doc, item) {
  if (doc.id !== 'sample-doc-0') return null;
  const original = items.find(row => row.id === item.id);
  if (!original || item.text !== original.text || ['name','material','region','location','text']
    .some(key => item.source?.[key] !== original.source?.[key])) return null;
  const detail = demoReview[original.block];
  if (!detail) return null;
  const sources = item.source ? [{ ...item.source, location:detail.location || item.source.location, excerpt:detail.excerpt, editable:true }] : [];
  if (detail.additional) sources.push(detail.additional);
  return item.status === original.status ? { ...detail, sources } : { sources };
}

const names = ['民事起诉状','民事答辩状（一审）','证据清单','质证意见','民事代理词','民事上诉状'];
const documents = names.map((title, index) => ({
  id: `sample-doc-${index}`, title,
  paragraphs: index === 0 ? rows.map(row => row[0]) : ['王某诉李某民间借贷纠纷', '本件用于核对原材料与证据引文。'],
  format: index === 0 ? rows.map(row => row[1]) : [],
  previewPageBreak: index === 0 ? 14 : undefined,
  items: index === 0 ? items : [{ ...items[0], block: 1, text: '本件用于核对原材料与证据引文。' }],
  phase: 'ready',
}));
export function sampleCases() {
  const samples = structuredClone([
    { id: 'loan', sample: true, name: '王某诉李某 民间借贷纠纷', plaintiff: '王某', defendant: '李某', court: '北京市朝阳区人民法院', side: 'plaintiff', materials, documents },
    { id: 'sale', sample: true, name: '星辰科技诉远大商贸 买卖合同', plaintiff: '星辰科技', defendant: '远大商贸', court: '', side: 'plaintiff',
      materials: materials.slice(0,4), documents: [{ ...documents[1], title: '民事起诉状', phase: 'ready', items: [], paragraphs: ['请求支付合同款。','原被告签署了买卖合同，原告按约履行。'] }] },
  ]);
  for (const sample of samples) {
    const chat = sample.materials.find(row => row.id === 'material-2');
    if (!chat) continue;
    chat.file = {
      name: chat.name, type: 'image/png',
      async toBrowserFile() {
        const response = await fetch(wechatImage);
        if (!response.ok) throw Error('无法读取演示聊天截图。');
        return new File([await response.blob()], chat.name, { type:'image/png' });
      },
    };
    chat.summary = { title:'沟通记录', dates:['2024-03-16','2024-03-20','2024-03-21'] };
  }
  return samples;
}
export const statutes = ['《中华人民共和国民法典》第六百七十五条', '《中华人民共和国民法典》第五百七十七条', '《中华人民共和国民法典》第六百七十四条', '《中华人民共和国民法典》第六百七十六条', '《中华人民共和国民法典》第六百八十条', '《中华人民共和国民事诉讼法》第六十七条'];
export const cases = ['（2021）京01民终1234号'];
