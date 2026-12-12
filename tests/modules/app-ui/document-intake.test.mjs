import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import { documentCandidate } from '../../../app/src/features/file-selection/document-candidates.mjs';
import { droppedFiles } from '../../../app/src/features/file-selection/dropped-files.mjs';
import { fileKey, uniqueFiles } from '../../../app/src/services/local-api/mock.mjs';

test('从文件名识别文书，避免把目录名或多种名称误认为明确类型', () => {
  const examples = [
    ['民事答辩状（定稿）.DOCX', '民事答辩状（一审）'],
    ['二审答辩状.pdf', '二审答辩状'],
    ['上诉答辩状.docx', '二审答辩状'],
    ['被告反诉状.docx', '民事反诉状'],
    ['案件起诉状-最终稿.txt', '民事起诉状'],
    ['公司民事上诉状.txt', '民事上诉状'],
    ['证据目录.md', '证据清单'],
    ['起诉状及答辩状.docx', ''],
  ];
  for (const [name, type] of examples) {
    const file = new File(['样本'], name);
    assert.deepEqual(documentCandidate(file), { file, type });
  }
  const evidence = new File(['样本'], '转账凭证.pdf');
  Object.defineProperty(evidence, 'webkitRelativePath', { value: '答辩状材料/转账凭证.pdf' });
  assert.equal(documentCandidate(evidence), null);
});

test('递归读取拖入目录，处理多批条目并保留同名文件的目录层级', async () => {
  function fileEntry(path) {
    return { isFile: true, fullPath: path, file: resolve => resolve(new File(['样本'], '起诉状.txt', { lastModified: 1 })) };
  }
  function folder(batches) {
    return { isDirectory: true, createReader: () => ({ readEntries: resolve => resolve(batches.shift() || []) }) };
  }
  const entry = folder([
    [folder([[fileEntry('/案卷/初稿/起诉状.txt')]])],
    [folder([[fileEntry('/案卷/终稿/起诉状.txt')]])],
  ]);
  const dataTransfer = { items: [{ kind: 'file', webkitGetAsEntry: () => entry }] };
  const files = await droppedFiles(dataTransfer);
  assert.deepEqual(files.map(file => file.webkitRelativePath), ['案卷/初稿/起诉状.txt', '案卷/终稿/起诉状.txt']);
  assert.notEqual(fileKey(files[0]), fileKey(files[1]));
  assert.equal(uniqueFiles([files[0], ...files]).length, 2);
});
