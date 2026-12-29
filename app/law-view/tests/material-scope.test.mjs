import test from 'node:test';
import assert from 'node:assert/strict';
import { documentHint, intakeRole, invalidateExcludedEvidence, staleEvidenceReview } from '../src/lib/material-scope.js';
import { fromSnapshot, toSnapshot } from '../src/lib/native.js';

test('mixed folder suggests pleading roles and preserves ordinary evidence',()=>{
  assert.equal(intakeRole({name:'民事起诉状（修改稿）.docx'},'evidence'),'document');
  assert.equal(intakeRole({name:'民事起诉状附件.docx'},'evidence'),'evidence');
  assert.equal(intakeRole({name:'租赁合同.pdf'},'document','folder/租赁合同.pdf'),'evidence');
  assert.equal(intakeRole({name:'租赁合同.docx'},'document','folder/租赁合同.docx'),'evidence');
  assert.equal(documentHint('民事判决书.docx'),false);
});

test('scope settings survive snapshot roundtrip; stale results require fresh review',()=>{
  const snapshot={id:'case',name:'测试',schemaVersion:1,materials:[{id:'mat',name:'文书.pdf',evidenceScope:'include',evidenceScopeMatch:'a'.repeat(64),evidenceExcludedPages:[2],parseRevision:3}],
    documents:[{id:'doc',phase:'complete',items:[{id:'i',status:'pass'}]}]};
  const record={...fromSnapshot(snapshot),harnessReceipts:{doc:{scope:{index_generation:'old'}}}};
  const result={documentId:'doc',indexGeneration:'new',materialScope:[{materialId:'mat',excluded:false,pages:[2]}]};
  const stale=invalidateExcludedEvidence(record,[{result}]);
  assert.equal(stale.documents[0].phase,'awaiting');
  assert.equal(stale.documents[0].evidenceScopeStale,true);
  assert.equal(stale.items[0].status,'pass');
  assert.equal(invalidateExcludedEvidence(record,[{result:{...result,indexGeneration:'old'}}]),record);
  assert.equal(staleEvidenceReview(record).documents[0].evidenceScopeStale,true);
  assert.equal(toSnapshot(stale).materials[0].parseRevision,3);
  assert.deepEqual(toSnapshot(stale).materials[0].evidenceExcludedPages,[2]);
  assert.equal(toSnapshot(stale).materials[0].evidenceScopeMatch,'a'.repeat(64));
});
