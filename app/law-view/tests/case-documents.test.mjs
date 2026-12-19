import test from 'node:test';
import assert from 'node:assert/strict';
import { caseDocuments } from '../src/lib/case-documents.js';

test('multi-document list reflects each document, current versions and reference purpose',()=>{
  const record={documents:[{id:'new',sha256:'new'},{id:'partial',sha256:'p',phase:'awaiting'},{id:'review',sha256:'r'},{id:'done',sha256:'d'},{id:'reference',reviewContext:{confirmed:true,caseDetails:{documentPurpose:'historical'}}}],
    items:[{docId:'partial',status:'pass'},{docId:'review',status:'review'},{docId:'done',status:'pass'}],
    harnessReceipts:{partial:{document:{sha256:'p'}},review:{document:{sha256:'r'}},done:{document:{sha256:'d'}}}};
  assert.deepEqual(caseDocuments(record,true).map(row=>row.state),['machine','machine','review','complete','reference']);
  assert.equal(caseDocuments(record,true)[1].stale,true);
  assert.equal(caseDocuments(record,false)[3].counts.done,1);
});

test('closed fragments do not imply claim completion and a changed version hides old confirmations',()=>{
  const claim={check_id:'c',binding:'binding',status:'SUPPORTED',fragment_id:'f',anchors:[{quote:'原文'}]};
  const record={documents:[{id:'doc',sha256:'v'}],items:[{docId:'doc',fragmentId:'f',text:'原文',status:'pass'}],
    harnessReceipts:{doc:{document:{sha256:'v'},scope:{index_generation:'g'},coverage:{status:'COMPLETE'},historyRunId:'run',
      claimReview:{schema_version:1,status:'COMPLETE',binding:{document_version:'v',index_generation:'g'},checks:[claim]},claimDecisions:{}}}};
  assert.equal(caseDocuments(record,true)[0].state,'review');
  record.harnessReceipts.doc.claimDecisions.c={decision:'CONFIRMED',runId:'run',claimBinding:'binding',decisionId:'decision'};
  assert.equal(caseDocuments(record,true)[0].state,'complete');
  record.documents[0].workingFileId='changed';
  const stale=caseDocuments(record,true)[0];
  assert.equal(stale.state,'machine');assert.equal(stale.confirmed,0);
});
