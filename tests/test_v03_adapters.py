import copy
import unittest
from pathlib import Path
from dataclasses import replace
from memory import Event,Config,EssentialState,digest,ToolEvent,Query
from memory_v03 import extract03,Policy03,Switches
from ach_v03 import Capture03,Broker03,Transport03,Session03
from tests import test_workspace as fixtures
from ach_v03.factory import assemble

CFG=Config(12000,3500,2400,3,1024,12000,version='ach-v0.3')

class Server:
    def __init__(self):self.responses=[]
    def respond(self,rid,response):self.responses.append((rid,copy.deepcopy(response)))

class Adapter03Tests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.WorkspaceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        text=self.f.repo.file('src/pkg/a.py').read_text(encoding='utf8');self.event=Event(1,'workspace','read_file','success',text,file='src/pkg/a.py',after_hash=digest(text.encode()),start_line=1,end_line=2)
        self.meta={1:{'truncated_or_sanitized':False,'observed_payload_hash':digest(text.encode())}}
        self.store=extract03([self.event],task_id='workspace',checkpoint_id='cp',barrier=1,allowed_paths=self.f.repo.paths,metadata=self.meta)
        self.l1=EssentialState((),(),True,('scoped only',),1,self.f.repo.state().revision)
    def broker(self,name='B4'):
        self.f.base.localized=True
        p=Policy03(name,self.store,self.l1,self.f.repo.state(),CFG,task_id='workspace',checkpoint_id='cp')
        cap=Capture03('workspace',self.f.repo,Path(self.f.temp.name)/'v03-capture')
        return Broker03(self.f.base,self.f.repo,cap,p)
    def request(self,tool='poc_read_file',args=None):
        return {'id':1,'params':{'threadId':'thread','turnId':'turn','callId':'call','tool':tool,'arguments':args if args is not None else {'path':'src/pkg/a.py'}}}
    def receipt(self,request,response,**overrides):
        p=request['params'];msg={'method':'item/completed','params':{'threadId':p['threadId'],'turnId':p['turnId'],'item':{'id':p['callId'],'tool':p['tool'],'type':'dynamicToolCall','status':'completed','contentItems':response['contentItems']}}};msg['params'].update(overrides);return msg
    def test_normal_read_registered_without_any_retrieval(self):
        broker=self.broker();t=Transport03(broker);server=Server();req=self.request();normal=self.f.base.dispatch('poc_read_file',req['params']['arguments']);response=t.send_tool(server,req)
        self.assertEqual(response,normal);self.assertEqual(broker.retrieval_log,[]);self.assertEqual(broker.policy.observations.sources,[])
        t.observe(self.receipt(req,response));self.assertEqual(len(broker.policy.observations.sources),1);self.assertTrue(broker.policy.observations.facts)
        t.observe(self.receipt(req,response));self.assertEqual(len(broker.policy.observations.sources),1)
    def test_mismatch_scope_and_content_do_not_confirm(self):
        broker=self.broker();t=Transport03(broker);req=self.request();response=t.send_tool(Server(),req)
        t.observe(self.receipt(req,response,threadId='foreign'));bad=copy.deepcopy(response);bad['contentItems'][0]['text']='different';t.observe(self.receipt(req,bad));self.assertFalse(broker.policy.observations.sources)
    def test_passing_tests_and_listing_also_recorded(self):
        broker=self.broker();t=Transport03(broker)
        for i,tool in enumerate(('poc_list_files','poc_run_public_tests')):
            req=self.request(tool,{});req['params']['callId']=str(i);req['id']=i
            response=t.send_tool(Server(),req);t.observe(self.receipt(req,response))
        self.assertEqual(len(t.observation_receipts),2);self.assertGreaterEqual(len(broker.policy.observations.facts),2);self.assertEqual(broker.retrieval_log,[])
    def test_late_receipt_and_epoch(self):
        broker=self.broker();t=Transport03(broker);req=self.request();response=t.send_tool(Server(),req);self.assertFalse(broker.policy.observations.sources);t.observe(self.receipt(req,response));self.assertTrue(broker.policy.observations.sources);t.reset_context_epoch();self.assertFalse(broker.policy.observations.sources)
    def test_capture_checked_patch_certificate(self):
        broker=self.broker('M1');data=self.f.repo.file('src/pkg/a.py').read_bytes();response=broker.dispatch('edit','replace_text',{'path':'src/pkg/a.py','old_text':'return 1','new_text':'return 2','expected_sha256':digest(data)})
        self.assertTrue(response['success']);cert=broker.capture.metadata[1]['patch_certificate'];self.assertTrue(cert['verified_apply']);self.assertEqual(cert['before_hash'],digest(data));self.assertEqual(cert['after_hash'],digest(self.f.repo.file('src/pkg/a.py').read_bytes()))
    def test_session_live_opt_in_unchanged(self):
        broker=self.broker();session=Session03(Server(),'thread',broker)
        with self.assertRaises(PermissionError):session.start('task')
    def test_factory_keeps_legacy_classes_and_common_tools(self):
        from memory import extract
        legacy=extract([self.event],task_id='workspace',checkpoint_id='cp',barrier=1,allowed_paths=self.f.repo.paths)
        tools=[]
        for method in ('B4-v02','M1-v02','M1-v03'):
            b,session=assemble(method,repository=self.f.repo,runner=self.f.runner,capture_directory=Path(self.f.temp.name)/method,task_id='workspace',checkpoint_id='cp',legacy_store=legacy,l1=self.l1,config=replace(CFG,version='ach-v0.2'),events=[self.event],metadata=self.meta,barrier=1)
            tools.append(b.tools());self.assertEqual(session is Session03,method=='M1-v03')
        self.assertEqual(tools[0],tools[1]);self.assertEqual(tools[1],tools[2])
