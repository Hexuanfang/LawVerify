from pathlib import Path
import json,os,sys,subprocess
here=Path(__file__).resolve().parent
runtime,new,model_root=map(Path,sys.argv[1:4])
env={k:os.environ[k] for k in ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','LOCALAPPDATA','USERPROFILE','APPDATA','COMSPEC','PATHEXT') if k in os.environ}
env.update(PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',LAWVERIFY_REVIEW_EXECUTION='candidate')

import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
env['VERIFIED_MODEL_ROOT']=str(model_root)
class Gateway(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,data):
        raw=json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path=='/api/account/points/quote':
            assert data['actionType']=='evidence_summary'
            self.reply({'success':True,'data':{'units':1,'policy':data,'pointsBalance':100,'requiredPoints':2}})
        else:
            assert self.path=='/api/ai/chat/completions'
            self.server.posts.append(self.headers['X-Ai-Request-Id'])
            self.close_connection=True
    def do_GET(self):
        assert self.headers['Authorization']=='Bearer local-only'
        rid,=self.server.posts
        assert self.path=='/api/ai/requests/'+rid+'/charge'
        self.server.gets+=1
        if self.server.gets<=3:
            self.send_error([401,404,503][self.server.gets-1])
            return
        status='running' if self.server.gets==4 else self.server.status
        self.reply({'requestId':rid if self.server.gets!=5 else 'another','status':status,'actionType':'evidence_summary','points':2})

for terminal in ('refunded','succeeded'):
    base=here/terminal
    (base/'stage').mkdir(parents=True)
    with ThreadingHTTPServer(('127.0.0.1',0),Gateway) as server:
        server.posts=[]
        server.gets=0
        server.status=terminal
        env['TEST_URL']=f'http://127.0.0.1:{server.server_port}'
        env['NO_PROXY']='127.0.0.1,localhost'
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            with (here/(terminal+'.log')).open('xb') as log:
                for engine,mode in [(runtime,'seed'),(new,'upgrade')]:
                    bindir='bin' if os.name!='nt' else ''
                    python='python3' if os.name!='nt' else 'python.exe'
                    cmd=[engine/'parsing/docling-cpu/runtime'/bindir/python,'-B','-X','utf8',here/'worker.py',engine,engine/'harness/runtime'/bindir/python,base,mode]
                    r=subprocess.run(cmd,cwd=here,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=100)
                    print(terminal,mode,r.returncode,flush=True)
                    r.check_returncode()
            assert len(server.posts)==1 and server.gets==6
            (base/'calls.json').write_text(json.dumps({'posts':server.posts,'gets':server.gets},indent=2),'utf8')
        finally:
            server.shutdown()
            worker.join()

print('PASS recovery in two settlement states', flush=True)
