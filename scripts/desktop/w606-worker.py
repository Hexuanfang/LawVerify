"""同一份合成案卷的本地准备、核验及兼容读回。"""
from pathlib import Path
from threading import Event, Barrier, Lock
from time import perf_counter,sleep
from hashlib import sha256
import json,os,sys,uuid,sqlite3
from contextlib import closing

here=Path(__file__).resolve().parent
runtime=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(runtime))
from desktop_backend.workspace import Workspace
from desktop_backend.review import Reviews
from desktop_backend import preparation
from desktop_backend.task_audit import TaskAudit
from desktop_backend.task_cost import account_identity, paid_request
from desktop_backend.files import RequestError
from document_review.claim_batches import ClaimBatchCache,gateway_request_id
from document_review.task_flow import bind,digest
import socket
def local(fn):
    def guarded(sock,address):
        assert address[0] in ('127.0.0.1','::1')
        return fn(sock,address)
    return guarded
socket.socket.connect=local(socket.socket.connect)
socket.socket.connect_ex=local(socket.socket.connect_ex)
os.environ.update(LAWVERIFY_CLOUD_TOKEN='local-only',LAWVERIFY_DESKTOP_GATEWAY='1',
                  LAWVERIFY_CLOUD_URL=os.environ['TEST_URL'],LAWVERIFY_EVIDENCE_POLICY_DIR='',
                  LAWVERIFY_MODEL_ROOT=os.environ["VERIFIED_MODEL_ROOT"],LAWVERIFY_EVIDENCE_HARNESS_PYTHON=str(Path(sys.argv[2]).resolve(strict=True)),
                  LAWVERIFY_REVIEW_EXECUTION='candidate',NO_PROXY='127.0.0.1,localhost',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')

def inputs(count):
    folder=here
    frozen={}
    for i in range(count):
        case=folder/f'case-{i:02d}'
        texts=[f'甲公司于2025年7月{j}日支付编号TX-{1000+i*10+j}的货款人民币{7300+i*10+j}元。' for j in range(1,9)]
        assert (case/'draft.docx').is_file()
        frozen[case.name]=(case,texts)
    return frozen

def stage(workspace,case,texts):
    cid=case.name
    def blob(path,n):
        filename=f'input-{int(cid.split("-")[1])*10+n}.bin'
        raw=path.read_bytes()
        (workspace.staging/filename).write_bytes(raw)
        digest=workspace.handle({'op':'storeWorkspaceBlob','file':filename,'caseId':cid})
        assert digest==sha256(raw).hexdigest()
        return {'name':path.name,'hash':digest}
    document={'id':'draft','file':blob(case/'draft.docx',0),'items':[],'documentType':'民事起诉状'}
    materials=[{'id':f'mat-{i}','file':blob(case/f'bank-{i}.docx',i),'parseRevision':1} for i in range(1,9)]
    snapshot={'id':cid,'name':'跨案压力测试 '+cid,'schemaVersion':1,'documents':[document],'materials':materials}
    request={'caseId':cid,'revision':0,'review':{'documentId':'draft','hash':document['file']['hash'],
                                              'stage':'first_instance','allowOnline':True}}
    def save():
        request['revision']=workspace.handle({'op':'saveDocumentProjection','caseId':cid,'revision':request['revision'],'snapshot':snapshot})
    save()
    source=preparation.inputs(workspace,request,Event())[-1]
    context={'sourceKey':source['sourceKey'],'confirmed':True,'documentType':'民事起诉状','stage':'first_instance',
             'scope':'full','modelTransfer':True,'claimConfirmationPending':True,
             'materials':{r['id']:{'kind':'银行流水'} for r in materials}}
    document['reviewContext']=context
    save()
    return request,context,save,texts,materials


base=Path(sys.argv[3])
case_id='case-00'
workspace=Workspace(base/'w',base/'stage')
directory=base/'w/cases'/case_id
def save(name,data):
    (base/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf8')
def load(name):return json.loads((base/(name+'.json')).read_text('utf8'))

if sys.argv[4]=='seed':
    from docx import Document
    fixture=here/'case-00'
    fixture.mkdir(exist_ok=True)
    draft=Document()
    draft.add_paragraph("民事起诉状")
    draft.add_paragraph("事实与理由")
    for i in range(1,9):
        text=f"甲公司于2025年7月{i}日支付编号TX-{1000+i}的货款人民币{7300+i}元。"
        draft.add_paragraph(text)
        item=Document()
        item.add_paragraph(text)
        item.save(fixture/f"bank-{i}.docx")
    draft.save(fixture/"draft.docx")
    request,context,save_revision,texts,materials=stage(workspace,*next(iter(inputs(1).values())))
    request['review']['maxPoints']=4
    save('request',request)
    audit=TaskAudit(directory/'task-audit-v1.sqlite','old-d3','candidate')
    audit.start('case',max_points=4,account=account_identity())
    folder=directory/'prepared/claim-batches'/digest('old-binding')
    folder.mkdir(parents=True)
    cache=ClaimBatchCache(folder,{'gateway':True})
    def send():
        from urllib.request import urlopen,Request
        with paid_request('evidence_summary',gateway_request_id.get()):
            req=Request(os.environ['TEST_URL']+'/api/ai/chat/completions',data=b'{}',headers={'X-Ai-Request-Id':gateway_request_id.get()})
            with urlopen(req,timeout=4) as result:return result.read()
    with bind(audit.flow()):
        try:cache.evaluate('D3',{},send,int,True)
        except OSError:pass
        else:raise AssertionError('expected connection closed')
    audit.finish('failed')
    marker,=folder.glob('*.pending')
    row=json.loads(marker.read_text('utf8'))
    assert audit.replay()['budget']['unknownRequests']==[row['request_id']]
    save('old',audit.replay())
    save('marker',row)
    print('PASS W532 pending',flush=True)
else:
    req=load('request')
    row=load('marker')
    marker=directory/'prepared/claim-batches'/digest('old-binding')/(row['key']+'.pending')
    reviews=Reviews(workspace)
    op={'op':'reconcileEvidenceTaskCharge','caseId':case_id,'review':{'runId':'old-d3','requestId':row['request_id']}}
    def attempt():
        job=reviews.handle({**req,'op':'startEvidencePreparation'})
        return reviews.jobs[job['jobId']]['future'].result(timeout=50)
    def blocked(fn):
        try:fn()
        except RequestError as error:
            print('rejected',str(error),flush=True)
            return str(error)
        raise AssertionError('expected refusal')
    def budget():
        return reviews.handle({**op,'op':'getEvidenceTaskAudit'})['budget']
    try:
        assert marker.exists() and budget()['reservedPoints']==2
        blocked(attempt)
        assert marker.exists()
        for idx in range(5):
            reason=blocked(lambda:reviews.handle(op))
            assert budget()['reservedPoints']==2
            assert marker.exists()
        settled=reviews.handle(op)
        assert reviews.handle(op)==settled
        assert budget()['reservedPoints']==0
        if settled['state']=='refunded':
            os.environ['LAWVERIFY_CLOUD_TOKEN']='another-synthetic-account'
            blocked(attempt)
            assert marker.exists()
            os.environ['LAWVERIFY_CLOUD_TOKEN']='local-only'
            result=attempt()
            assert result['ready'] and not marker.exists()
            print('PASS refunded, resumed',result['index'],flush=True)
        else:
            blocked(attempt)
            assert marker.exists()
            print('PASS charged without result, blocked',flush=True)
        save('final',reviews.handle({**op,'op':'getEvidenceTaskAudit'}))
    finally:reviews.close()
