import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import { createCase, duplicateCaseNameMessage, nextMaterial, createDocument, canExport, reviewItem } from '../../../app/src/services/local-api/mock.mjs';

test('建案去掉首尾空格，阻止我的案件重名，示例名称可用', () => {
  const form = { name:'　合成案件 ', plaintiff:'甲', defendant:'乙', side:'plaintiff' };
  const files = [new File(['合成材料'], '材料.txt')];
  const created = createCase(form, files, [{ name:'合成案件', sample:true }]);
  assert.equal(created.name, '合成案件');
  assert.throws(() => createCase(form, files, [created]), { message:duplicateCaseNameMessage });
});

test('建案拒绝缺失当事人，解析逐件计数且保留失败件', async () => {
  const form = { name: '模拟案卷', plaintiff: '甲', defendant: '乙', side: 'plaintiff', court: '' };
  const files = [new File(['甲向乙转账。'], '借款.txt'), new File(['image'], '图像.png')];
  assert.throws(() => createCase({ ...form, defendant: '' }, files));
  const created = createCase(form, [...files, files[0]]);
  assert.equal(created.materials.length, 2);
  assert.equal(created.materials[0].status, 'queued');
  const parsed = await nextMaterial(created.materials[0]);
  assert.equal(parsed.status, 'ready');
  assert.match(parsed.regions[0].text, /甲向乙/);
  assert.equal((await nextMaterial(created.materials[1])).status, 'error');
});

test('原位阅读使用完整 Markdown 和同一份原件快照', async () => {
  const source = '# 材料\r\n\r\n- 甲\r\n- 乙\r\n\r\n| 金额 |\r\n| --- |\r\n| 100 |\r\n';
  const snapshot = new File([source], '证据.markdown');
  const material = {
    file: {
      name: snapshot.name,
      async toBrowserFile() { return snapshot; },
    },
  };
  const parsed = await nextMaterial(material);
  assert.equal(parsed.file, snapshot);
  assert.equal(parsed.readingMarkdown, source);
  assert.equal(parsed.readingFromSource, true);
  assert.deepEqual(parsed.regions.map(region => region.sourceLine), [0, 2, 3, 5, 6, 7]);
});

test('红灯及待启动任务阻断两种导出，逐项复核后放行', async () => {
  const doc = await createDocument(new File(['民事起诉状\n\n甲向乙转账。'], '诉状.txt'), '民事起诉状');
  assert.equal(canExport(doc), false);
  assert.equal(canExport({ ...doc, phase: 'ready' }), false);
  const passed = { ...doc, phase: 'ready', items: doc.items.map(item => reviewItem({ ...item, note:'原手写批注' }, { kind:'clear-warning', verdict:'不通过·缺源', actor:'测试律师', t:'2026-12-10' })) };
  assert.equal(canExport(passed), true);
  assert.equal(passed.items[0].note, '原手写批注');
  assert.equal(passed.items[0].clearedWarning,true);
  assert.match(passed.items[0].audit.at(-1).msg,/原判定 不通过·缺源/);
  assert.equal(canExport({ ...passed, consistency:{ status:'blocked' } }), false);
  assert.equal(canExport({ ...passed, phase: 'awaiting' }), false);
  assert.equal(canExport({ ...passed, items: [{ ...passed.items[0], status: 'pending' }] }), true);
});
