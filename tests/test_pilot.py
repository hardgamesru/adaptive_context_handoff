from contextlib import contextmanager
import copy
import io
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from ach.pilot_guard import rate_snapshot, ResourceStop, initial_diagnostic
from ach.pilot_state import prepare,load,consume,save,read,exclusive
from ach import pilot
from ach.checkpoint import freeze,Stopped
from ach.state import Runtime
from ach.workspace import ScopedRepository
from memory import Config,Event,extract,essential_state,Policy,digest
from memory.schema import safe_record_content,canonical
from ach.capture import Capture
from ach.broker import IntegratedBroker
from ach.transport import Transport


class PilotGuardTests(unittest.TestCase):
    def test_json_escaped_code_is_not_a_drive_path(self):
        body=canonical({'excerpt':'if not patchings:\n    return 0\npattern = "\\d"\n'})
        self.assertEqual(safe_record_content(body),body)
        for value in ('/private/evaluator.json','C:\\private\\file','sk-'+'a'*24):
            with self.subTest(value=value),self.assertRaises(ValueError):safe_record_content(canonical({'nested':[value]}))
    def test_reserve_and_mirrors(self):
        window={'usedPercent':80,'windowDurationMins':300}
        rate={'ordinaryUsageAllowed':True,'a':window,'mirror':window}
        self.assertEqual(len(rate_snapshot(rate)['windows']),1)
        with self.assertRaises(ResourceStop):rate_snapshot({'ordinaryUsageAllowed':True,'a':{'usedPercent':81,'windowDurationMins':300}})
    def test_unknown_paid_and_invalid(self):
        for rate in ({},{'ordinaryUsageAllowed':False},{'ordinaryUsageAllowed':True},
                     {'ordinaryUsageAllowed':True,'window':{'usedPercent':True,'windowDurationMins':300}},
                     {'ordinaryUsageAllowed':True,'window':{'usedPercent':float('nan'),'windowDurationMins':300}},
                     {'ordinaryUsageAllowed':True,'window':{'usedPercent':2}}):
            with self.subTest(rate=rate),self.assertRaises(ResourceStop):rate_snapshot(rate)
    def test_initial_diagnostic_keeps_uncertainty_and_no_text(self):
        expected=[{'type':'text','text':'public input'}]
        d=initial_diagnostic(expected,[{**expected[0],'text_elements':[]}])
        self.assertFalse(d['exact']);self.assertTrue(d['sameOrderedTypeAndText'])
        self.assertNotIn('public input',str(d));self.assertFalse(d['matcherChanged'])
    def test_plan_resume_and_consumption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'plan';cfg,state=prepare(root,{}, {},seed=7)
            order=cfg['branchOrder'];consume(root,cfg,state,'predecessor')
            cfg2,state2=load(root);self.assertEqual(order,cfg2['branchOrder'])
            with self.assertRaises(RuntimeError):consume(root,cfg2,state2,'predecessor')
            state2['stages']['predecessor'].update(status='evaluated',checkpointEligible=True)
            for name in order:consume(root,cfg2,state2,name)
            self.assertEqual(load(root)[1]['turnStarts'],3)
    def test_successor_cannot_start_without_eligibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'plan';cfg,state=prepare(root,{}, {},seed=7)
            with self.assertRaises(RuntimeError):consume(root,cfg,state,'M1')
            self.assertEqual(load(root)[1]['turnStarts'],0)
    def test_failed_cli_exit_code(self):
        cfg={'branchOrder':['M1','B4']};state={'status':'FAILED','turnStarts':1}
        with patch.object(pilot,'run',return_value=(cfg,state)),patch.object(pilot,'summarize'),redirect_stdout(io.StringIO()):
            self.assertEqual(pilot.main(['--run-dir',str(pilot.ROOT/'pilot_artifacts/unit-cli-only'),'--live']),1)
    def test_tamper_and_concurrent_controller(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'plan';cfg,state=prepare(root,{}, {},seed=0)
            with exclusive(root):
                with self.assertRaises(FileExistsError):
                    with exclusive(root):pass
            cfg['wallSeconds']=301;save(root/'config.json',cfg)
            with self.assertRaises(RuntimeError):load(root)


class FakeServer:
    def __init__(self, paths):self.events=[];self.paths=paths;self.interrupts=0
    def emit(self,method,params):self.events.append((time.monotonic(),{'method':method,'params':params}))
    def request(self,method,params=None,**kw):
        if method=='model/list':return {'data':[{'model':'gpt-6-luna'}]}
        if method=='thread/start':return {'thread':{'id':'t','turns':[]},'model':'gpt-6-luna'}
        if method=='account/read':return {'account':{'type':'chatgpt','planType':'plus'}}
        if method=='account/rateLimits/read':return {'ordinaryUsageAllowed':True,'window':{'usedPercent':20,'windowDurationMins':300}}
        if method=='turn/start':
            self.emit('item/completed',{'threadId':'t','turnId':'u','item':{'id':'user','type':'userMessage','content':[{**i,'text_elements':[]} for i in params['input']]}})
            for i in range(10):
                self.events.append((time.monotonic(),{'id':i+100,'method':'item/tool/call','params':{'threadId':'t','turnId':'u','callId':str(i),'tool':'poc_read_file','arguments':{'path':self.paths[i%2]}}}))
            return {'turn':{'id':'u'}}
        if method=='turn/interrupt':
            self.interrupts+=1
            self.emit('turn/completed',{'threadId':'t','turn':{'id':'u','status':'interrupted'}})
            return {}
        raise AssertionError(method)
    def respond(self,rpc_id,response):pass
    def wait_event(self,predicate,after=0,timeout=2):
        if after>=len(self.events):raise TimeoutError()
        stamp,msg=self.events[after];return after,stamp,msg
    def close(self):pass


class FakeRunner:
    def __init__(self,*args,**kw):self.active=set()
    def assert_stopped(self):pass


class PilotExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.source=self.root/'source';self.source.mkdir()
        (self.source/'a.py').write_text('a=1\n');(self.source/'b.py').write_text('b=2\n')
        for args in [('init',),('add','.'),('-c','user.name=test','-c','user.email=test@invalid','commit','-m','base')]:
            subprocess.run(['git','-C',str(self.source),*args],capture_output=True,check=True)
        repo=ScopedRepository(self.source,('a.py','b.py'),('a.py','b.py'),Runtime('sha256:'+'0'*64,'offline','pytest',('python',)))
        candidate={'sourcePaths':['a.py','b.py'],'writableRoots':['a.py','b.py'],'protectedExtra':[],
            'runtime':{'image_id':repo.runtime.image_id,'version':'offline','command_id':'pytest','argv':['python']},
            'sourceState':__import__('dataclasses').asdict(repo.state()),'issue':'Original issue\n/usr/local/trace.py\n'+('text '*400)}
        self.dir=self.root/'run';self.cfg,self.state=prepare(self.dir,candidate,{},seed=1)
    def test_default_run_is_offline(self):
        with patch.object(pilot,'candidate_input',return_value=self.cfg['candidate']),patch.object(pilot,'code_hashes',return_value={}),patch.object(pilot,'server_for',side_effect=AssertionError('Must stay offline')):
            cfg,state=pilot.run(self.dir)
        self.assertEqual(state['turnStarts'],0)
    def test_ten_actions_terminal_schema_and_checkpoint_reload(self):
        fake=FakeServer(['a.py','b.py'])
        @contextmanager
        def runtime(*args):yield fake
        def checkpoint(session,directory,checkpoint_id,terminal_status,**kw):
            return freeze(session.broker,directory,Stopped(terminal_status,True,0,0,0,'offline_replay'),checkpoint_id,constraints=kw['constraints'])
        with patch.object(pilot,'SOURCE',self.source),patch.object(pilot,'server_for',runtime),patch.object(pilot,'FixedDockerRunner',FakeRunner),patch.object(pilot.Session,'checkpoint',checkpoint):
            result,cp=pilot.execute_turn(self.dir,self.cfg,self.state,'predecessor')
        self.assertEqual(result['status'],'stopped_and_quiescent');self.assertEqual(result['functionalCodingActions'],10)
        self.assertEqual(fake.interrupts,1);self.assertEqual(self.state['turnStarts'],1)
        self.assertTrue(all(v is None for v in result['tokenMetrics'].values()))
        restored=pilot.checkpoint_load(self.dir,self.cfg,self.state)
        self.assertEqual(restored.store.address,cp.store.address)
        self.assertEqual(restored.repository.state(),cp.repository.state())
    def test_raw_issue_retained_query_bounded_and_common(self):
        from ach.workspace import PythonWorkspaceBroker
        repo=pilot.repository(self.source,self.cfg);state=repo.state()
        event=Event(1,'task','read_file','success','a=1\n',file='a.py',after_hash=dict(state.manifest)['a.py'])
        store=extract((event,),task_id='task',checkpoint_id='cp',barrier=1,allowed_paths=repo.paths)
        l1=essential_state(store,state,unfinished=True)
        inputs=[]
        for name in ('B4','M1'):
            policy=Policy(name,store,l1,state,Config(**self.cfg['memory']),task_id='task',checkpoint_id='cp')
            broker=IntegratedBroker(PythonWorkspaceBroker(repo,FakeRunner()),repo,Capture('task',repo,self.root/name),policy)
            inputs.append(Transport(broker).initial('initial',self.cfg['candidate']['issue'],'t'))
        self.assertEqual(inputs[0],inputs[1]);self.assertEqual(inputs[0][0]['text'],self.cfg['candidate']['issue'])
