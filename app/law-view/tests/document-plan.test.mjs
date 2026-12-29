import test from 'node:test';
import assert from 'node:assert/strict';
import {planDocumentType,planCaseNumber} from '../src/lib/document-plan.js';

test('证据类文书优先使用已确认类型，缺失时兼容旧版准备结果',()=>{
  const doc={title:'被告证据清单.docx',documentType:'待识别'};
  assert.equal(planDocumentType(doc,{}),'证据清单');
  assert.equal(planDocumentType({title:'被告质证意见.docx'},{}),'质证意见');
  assert.equal(planDocumentType(doc,{documentType:'答辩状'}),'答辩状');
  assert.equal(planDocumentType(doc,{}, {documentType:'代理词'}),'代理词');
  assert.equal(planDocumentType({title:'证据目录与质证意见.docx'},{}),'');
});

test('旧方案中的案号截断到字段边界，保留并列案号',()=>{
  const n='（2026）京0101民初42号';
  assert.equal(planCaseNumber(n+'  案由：买卖合同纠纷'),n);
  assert.equal(planCaseNumber(n+'、'+n),n+'、'+n);
  assert.equal(planCaseNumber(undefined),undefined);
});
