"""Check JSON and SSE through packaged professional command line entries."""
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy
from hashlib import sha256
import socket,sys,os,json,unittest
here=Path(os.environ["PROBE_OUTPUT"]).resolve()
app=Path(os.environ['W388_RUNTIME'])
sys.path[:0]=[str(app),str(app/'harness'),str(app/'harness/runtime/Lib/site-packages'),str(Path.cwd()/'app/document_review/tests')]
def local(fn):
    def guard(sock,address):
        assert address[0] in ('127.0.0.1','::1')
        return fn(sock,address)
    return guard
socket.socket.connect=local(socket.socket.connect)
socket.socket.connect_ex=local(socket.socket.connect_ex)

sys.path.insert(0,str(Path.cwd()/'app/harness/tests'))
os.environ['TEMP']=os.environ['TMP']=str(here)


import test_harness_skills as skills
import test_fragment_anchor as anchors
import subprocess
from dataclasses import replace
from test_service import listen,call,Verification,Model,Retrieval
from test_verify_direction_context import base
from evidence_harness.service import VERIFY_PATH
assert Path(sys.modules["evidence_harness"].__file__).is_relative_to(app)
fixture=anchors.FragmentAnchorTests()
fixture.setUp()
model=Model()
search=Retrieval()
verifier=Verification(fixture.fixture.settings,model,search)
first=fixture.item("first",fixture.first)
second=fixture.item("second",fixture.second)
invalid=fixture.item("second",fixture.first)|{'fragment_id':'wrong'}
batch=base(fixture.fixture,items=[first,second,invalid])
legacy=base(fixture.fixture,**{k:v for k,v in first.items() if k not in ('fragment_anchor','fragment_id')})
valid=base(fixture.fixture,**{k:v for k,v in first.items() if k!='fragment_id'})
config=here/'config.toml'
config.write_text('[service]'+chr(10)+'api_key_env = "HARNESS_SKILL_TEST_TOKEN"'+chr(10),'utf8')
def save(name,body):
    path=here/(name+'.json')
    path.write_text(json.dumps(body,ensure_ascii=False,indent=2),'utf8')
    return path
all_skills=skills.preload_skills()
assert len(all_skills)==8
with listen(verifier,fixture.authority,fixture.fixture.token,review_profile=fixture.profile) as port:
    for name,body in [('batch',batch),('valid',valid),('legacy',legacy)]:
        path=save(name+'-request',body)
        count=len(model.calls)
        status,baseline=call(port,'POST',VERIFY_PATH,payload=body,token=fixture.fixture.token)
        save(name+'-http',baseline)
        if name=='legacy':
            assert status==400 and baseline['error']=='AMBIGUOUS_SNAPSHOT_FRAGMENT' and len(model.calls)==count
        else:
            assert status==200
            if name=='batch':
                assert baseline['items'][2]['error']=='REVIEW_ANCHOR_OUTSIDE_FRAGMENT'
        for skill in all_skills:
            if name!='batch' and skill.skill_id!='S1':continue
            entry=app/'harness/evidence_harness/skills'/skill.name/'scripts/run.pyc'
            for mode in ('json','sse'):
                key=name+'-'+skill.skill_id+'-'+mode
                command=[sys.executable,'-B',str(entry),str(path),'--config',str(config),'--url',f'http://127.0.0.1:{port}{VERIFY_PATH}']
                if mode=='sse':command.append('--stream')
                run=subprocess.run(command,cwd=here,capture_output=True,timeout=12,env=os.environ|{'HARNESS_SKILL_TEST_TOKEN':fixture.fixture.token})
                (here/(key+'.out')).write_bytes(run.stdout)
                assert run.returncode==(1 if name=='legacy' else 0),run.stderr
                if mode=='sse' and status==200:
                    frames=run.stdout.decode('utf8').strip().split(chr(10)*2)
                    final,=[json.loads(frame.split(chr(10),1)[1].removeprefix('data: ')) for frame in frames if frame.startswith('event: result'+chr(10))]
                    output=final['result']
                else:output=json.loads(run.stdout)
                assert skills.without_run_ids(output)==skills.without_run_ids(baseline),key
                print(key,run.returncode,'PASS',flush=True)
        if name=='legacy':assert len(model.calls)==count

for name in ('batch','valid','legacy'):
    response=json.loads((here/(name+'-http.json')).read_text('utf8'))
    canonical=json.dumps(skills.without_run_ids(response),sort_keys=True,ensure_ascii=False,separators=(',',':'))
    print('normalized',name,sha256(canonical.encode()).hexdigest(),flush=True)
