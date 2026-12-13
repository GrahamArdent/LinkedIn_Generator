from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import uuid
import pytest
from src.app.dedication_review import ReviewAdapter
from src.app.operational import Application
from src.app.operational_store import Store
OWNER = '64815437-0364-43a1-b312-85c614c3d273'
OTHER = '11d29321-720f-469e-bd96-ce51aacf9239'


def test_auth_current_selection_recovery_feedback_and_unknown(tmp_path):
    store=Store.initialize(tmp_path/'store'); app=Application(store,None)
    app.save_idea('review','Fixture')
    app.edit('review','First.',expected_brief=1,expected_text=None)
    app.edit('review','Revised.',expected_brief=1,expected_text=1)
    preview=app.review_preview('review',expected_brief=1,expected_text=2)
    rows={}; calls=[]
    class Backend(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,value,status=200):
            raw=json.dumps(value).encode();self.send_response(status)
            self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def do_GET(self):
            calls.append(('GET',self.path))
            if self.path=='/auth/v1/user':
                return self.reply({'id':OWNER if self.headers.get('Authorization')=='Bearer fixture' else OTHER})
            key=self.path.rsplit('/',1)[-1]
            return self.reply(rows.get(key,{}),200 if key in rows else 404)
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(('POST',self.path));key=data['command_id']
            rows.setdefault(key,{'result':{'receipt_id':key,'preview':data['payload']['preview']}})
            self.reply(rows[key])
    server=HTTPServer(('127.0.0.1',0),Backend)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def fresh():return ReviewAdapter(Application(Store(store.root),None),'http://127.0.0.1:'+str(server.server_port),OWNER,'key',allow_loopback=True)
    digest=preview['preview_sha256']
    assert fresh().link('review',expected_brief=1,expected_text=2)['review_link']=='dedication://linkedin-preview/'+OWNER+'/'+digest
    try:
        with pytest.raises(ValueError,match='ACCOUNT_MISMATCH'):fresh().open('wrong',OWNER,digest)
        assert not rows
        original=fresh().open('fixture',OWNER,digest)
        assert original['preview']==preview and original['account_id']==OWNER
        assert fresh().open('fixture',OWNER,digest)==original
        assert len(rows)==1 and sum(c[0]=='POST' for c in calls)==1
        data={'note':'Fixture: use the concrete decision.','submission_id':str(uuid.uuid4()),'test_only':True}
        saved=fresh().feedback('fixture',OWNER,digest,data)
        assert fresh().feedback('fixture',OWNER,digest,data)==saved
        assert fresh().open('fixture',OWNER,digest)['feedback']==[saved]
        assert saved['reviewer_account']==OWNER and saved['text_version']==2
        later=Application(Store(store.root),None)
        later.save_idea('later','A later independent brief')
        assert later.feedback_recommendations()==[]  # fixture observations never leak to ordinary use
        suggestion=later.feedback_recommendations(include_test=True)[0]
        assert suggestion['optional'] and suggestion['source']['item_id']=='review'
        assert suggestion['source']['submission_id']==data['submission_id']
        assert later.show('later')['brief']['notes']==''
        with pytest.raises(ValueError,match='FEEDBACK_ID_CONFLICT'):
            fresh().feedback('fixture',OWNER,digest,dict(data,note='Changed'))
        app.edit('review','Later.',expected_brief=1,expected_text=2)
        with pytest.raises(ValueError,match='STALE_WRITING_VERSION'):fresh().link('review',expected_brief=1,expected_text=2)
        before=len(calls)
        with pytest.raises(ValueError,match='STALE_REVIEW_SELECTION'):fresh().open('fixture',OWNER,digest)
        assert len(calls)==before+1
        with pytest.raises(ValueError,match='STALE_REVIEW_SELECTION'):fresh().feedback('fixture',OWNER,digest,data)
        assert len(app.show('review')['text_history'])==3
    finally:server.shutdown();server.server_close()
    # Simulate acceptance followed by an acknowledgement loss, then read original.
    current=app.review_preview('review',expected_brief=1,expected_text=3)
    adapter=ReviewAdapter(app,'https://example.invalid',OWNER,'key');rows={};calls=[]
    def remote(path,token,payload=None):
        calls.append(path)
        if path=='/auth/v1/user':return 200,{'id':OWNER}
        key=adapter.receipt_id(current['preview_sha256'])
        if payload is None:return (200,rows[key]) if key in rows else (404,None)
        rows[key]={'result':{'receipt_id':key,'preview':current}}
        raise ValueError('REVIEW_RESULT_UNCERTAIN_REOPEN_ORIGINAL')
    adapter.remote=remote
    with pytest.raises(ValueError,match='UNCERTAIN'):adapter.open('fixture',OWNER,current['preview_sha256'])
    assert adapter.open('fixture',OWNER,current['preview_sha256'])['preview']==current
    assert sum(p.endswith('/commands/linkedin-preview') for p in calls)==1
