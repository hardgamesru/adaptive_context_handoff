"""Only new integration seams; scripted peer is not a model experiment."""
from contextlib import contextmanager
from dataclasses import asdict
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ach import pilot
from ach.checkpoint import freeze,Stopped
from ach.pilot_state import save,load
from ach_v03 import controller as c
from ach_v03 import runtime as r
from ach_v03.qualification import classify
from tests import test_workspace as fixtures


class Peer:
    def __init__(self,n,quota=0):
        self.events=[];self.thread='thread-'+str(n);self.turn='turn-'+str(n);self.quota=quota;self.initial=None
    def add(self,method,**params):self.events.append((0,{'method':method,'params':{'threadId':self.thread,'turnId':self.turn,**params}}))
    def request(self,method,params=None,**kwargs):
        if method=='model/list':return {'data':[{'model':'gpt-6.2-sol'}]}
        if method=='thread/start':return {'model':'gpt-6.2-sol','thread':{'id':self.thread,'turns':[]}}
        if method=='account/read':return {'account':{'type':'chatgpt','planType':'plus'}}
        if method=='account/rateLimits/read':return {'ordinaryUsageAllowed':True,'windows':[{'usedPercent':self.quota,'windowDurationMins':300}]}
        if method=='turn/start':
            self.initial=copy.deepcopy(params['input'])
            self.add('item/completed',item={'id':'user','type':'userMessage','content':params['input']})
            self.add('item/tool/call',callId='read',tool='poc_read_file',arguments={'path':'src/pkg/a.py','start_line':1,'end_line':2})
            self.events[-1][1]['id']=99
            return {'turn':{'id':self.turn}}
        raise AssertionError('Unscripted RPC '+method)
    def respond(self,rid,response):
        self.add('item/completed',item={'id':'read','type':'dynamicToolCall','tool':'poc_read_file','status':'completed','contentItems':copy.deepcopy(response['contentItems'])})
        self.add('turn/completed',turn={'id':self.turn,'status':'completed'})
    def wait_event(self,predicate,after,timeout):
        if after>=len(self.events):raise AssertionError('Script exhausted; bounded offline failure')
        stamp,message=self.events[after];return after,stamp,message


class FinalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.WorkspaceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.directory=Path(self.f.temp.name)/'run';self.directory.mkdir();self.peers=[]
        self.config={**c.SETTINGS,'profile':'main01','instance':'fixture','checkpointId':'cp','maxTurnStarts':4,
            'branchOrder':list(c.METHODS),'localizedEditing':True,'commonConstraints':['Scoped tools only'],
            'memory':dict(c.MEMORY),'candidate':{'sourceDirectory':str(self.f.root),'sourcePaths':self.f.repo.paths,
            'writableRoots':self.f.repo.writable_roots,'protectedExtra':[],'runtime':asdict(self.f.repo.runtime),
            'sourceState':asdict(self.f.repo.state()),'issue':'Investigate and fix the fixture.'}}
        self.state={'status':'PREPARED','turnStarts':0,'acceptedTurnStarts':0,'configHash':c.digest(self.config),
            'stages':{s:{'status':'pending','turnAttempted':False} for s in ('predecessor',*c.METHODS)}}
        save(self.directory/'config.json',self.config);save(self.directory/'state.json',self.state)
    def patches(self,quota=0):
        @contextmanager
        def server(*args):
            peer=Peer(len(self.peers),quota);self.peers.append(peer);yield peer
        def checkpoint(session,directory,checkpoint_id,terminal,**kwargs):
            return freeze(session.broker,directory,Stopped(terminal,True,0,0,0,'offline_replay'),checkpoint_id,**kwargs)
        contexts=[patch.object(pilot,'server_for',server),patch.object(pilot,'FixedDockerRunner',lambda *a:fixtures.Runner()),
            patch('ach.session.Session.checkpoint',checkpoint),patch.object(pilot,'quiescent_snapshot',return_value={'serverExited':True}),
            patch.object(c,'local_gate'),patch.object(c,'evaluate',return_value={'resolved':False,'infraFailure':False,'executionQualification':{'status':'PASS'}})]
        from contextlib import ExitStack
        stack=ExitStack()
        for context in contexts:stack.enter_context(context)
        return stack
    def test_shared_predecessor_three_successors_and_resume(self):
        with self.patches():
            c.run_task(self.directory,self.config,self.state,live=True,max_new_turns=1)
            self.assertEqual(self.state['status'],'PENDING_TURN_BUDGET');self.assertTrue(self.state['stages']['predecessor']['checkpointEligible'])
            config,state=load(self.directory)
            c.run_task(self.directory,config,state,live=True,max_new_turns=3)
        self.assertEqual(state['status'],'COMPLETE');self.assertEqual(state['turnStarts'],4);self.assertEqual(len(self.peers),4)
        self.assertEqual(len({p.thread for p in self.peers}),4)
        self.assertEqual(self.peers[1].initial,self.peers[2].initial);self.assertEqual(self.peers[2].initial,self.peers[3].initial)
        self.assertIn('shared canonical legacy inventory',self.peers[1].initial[0]['text'])
        views=r.load_checkpoint(self.directory,config,state)
        self.assertNotEqual(views.views.legacy.address,views.views.semantic.address)
        for method in c.METHODS:
            path=self.directory/state['stages'][method]['lastAttempt'];result=c.read(path/'result.json')
            self.assertTrue(c.read(path/'observations.json')['sources']);self.assertTrue((path/'proofs.json').exists())
            self.assertTrue(all(v is None for v in result['tokenMetrics'].values()))
            self.assertEqual(result['autoRetrievalEvents'],0 if method=='B4-v02' else 1)
        with self.patches(),patch.object(c,'turn') as turn:
            c.run_task(self.directory,config,state,live=True,max_new_turns=4);turn.assert_not_called()
    def test_quota_preflight_does_not_consume_attempt(self):
        with self.patches(quota=95):c.run_task(self.directory,self.config,self.state,live=True,max_new_turns=4)
        self.assertEqual(self.state['status'],'QUOTA_STOP');self.assertEqual(self.state['turnStarts'],0)
        self.assertTrue(all(p.initial is None for p in self.peers))
    def test_consumed_incomplete_stage_is_never_retried(self):
        self.state['stages']['predecessor'].update(turnAttempted=True,status='started');self.state['turnStarts']=1
        with self.patches(),patch.object(c,'turn') as turn:
            c.run_task(self.directory,self.config,self.state,live=True,max_new_turns=4);turn.assert_not_called()
        self.assertEqual(self.state['status'],'INCOMPLETE_ATTEMPT')
    def test_offline_mode_never_enters_runtime(self):
        with patch.object(c,'turn') as turn,patch.object(c,'local_gate') as gate:
            c.run_task(self.directory,self.config,self.state);turn.assert_not_called();gate.assert_not_called()
    def test_template_is_balanced_and_cannot_freeze_missing_sample(self):
        template=c.read(c.ROOT/'final_study/FINAL_SERIES_TEMPLATE.json');c.validate_template(template)
        with self.assertRaises(ValueError):c.freeze(template,self.directory/'frozen.json')
    def test_qualification_collection_and_missing_targets_are_separate(self):
        expected={'FAIL_TO_PASS':['test_fix'],'PASS_TO_PASS':['test_old']}
        report={'resolved':False,'infra_failure':False,'tests_status':{'FAIL_TO_PASS':{'success':[],'failure':['test_fix']},'PASS_TO_PASS':{'success':['test_old'],'failure':[]}}}
        data={'officialResult':['fixture',{'fixture':report}]}
        good=classify(data,'2 tests executed','fixture',expected,{'test_fix':'FAILED','test_old':'PASSED'})
        self.assertEqual(good['status'],'PASS')
        bad=classify(data,'ERROR collecting tests/lint.py\nModuleNotFoundError: appdirs','fixture',expected,{})
        self.assertEqual(bad['status'],'BLOCKED');self.assertFalse(bad['officialInfraFailure']);self.assertEqual(bad['officialResult'],data['officialResult'])
        self.assertIn('target_not_observed:FAIL_TO_PASS',bad['reasons'])
    def test_passive_v02_instrumentation_preserves_exact_response_and_rank(self):
        from memory import Policy,Config,Query
        from ach.capture import Capture
        from ach.broker import IntegratedBroker
        from ach.workspace import PythonWorkspaceBroker
        from ach_v03.adapters import Capture03,Broker03
        with self.patches():c.run_task(self.directory,self.config,self.state,live=True,max_new_turns=1)
        cp=r.load_checkpoint(self.directory,self.config,self.state);repo=cp.clone(self.directory/'comparison')
        legacy=Policy('M1',cp.views.legacy,cp.views.l1,repo.state(),Config(**c.MEMORY),task_id='fixture',checkpoint_id='cp')
        instrumented=cp.policy('M1-v02',repo,Config(**c.MEMORY));brokers=[]
        for name,cls,capture_cls,policy in [('plain',IntegratedBroker,Capture,legacy),('instrumented',Broker03,Capture03,instrumented)]:
            cap=capture_cls('fixture',repo,self.directory/name);cap.coverage_metadata=True
            brokers.append(cls(PythonWorkspaceBroker(repo,fixtures.Runner(),localized=True),repo,cap,policy));policy.request('initial','initial',Query())
        args={'path':'src/pkg/a.py','start_line':2,'end_line':2}
        self.assertEqual(brokers[0].dispatch('read','poc_read_file',args),brokers[1].dispatch('read','poc_read_file',args))
        self.assertEqual(legacy.audit,instrumented.audit);self.assertEqual(legacy.ledger.remaining,instrumented.ledger.remaining)
    def test_batch_quota_stop_preserves_all_pending_rows(self):
        entries=[{'runDirectory':'one'},{'runDirectory':'two'}];states=[copy.deepcopy(self.state),copy.deepcopy(self.state)]
        def prepare(entry,plan):
            index=0 if entry['runDirectory']=='one' else 1
            return self.directory,self.config,states[index]
        def stop(directory,config,state,**kwargs):state['status']='QUOTA_STOP';return state
        with patch.object(c,'verify'),patch.object(c,'prepare_task',side_effect=prepare),patch.object(c,'run_task',side_effect=stop) as run:
            rows=c.batch({'entries':entries},self.directory/'batch',live=True,max_new_turns=4)
        self.assertEqual(len(rows),2);self.assertEqual(rows[0]['status'],'QUOTA_STOP');self.assertEqual(rows[1]['status'],'PREPARED');self.assertEqual(run.call_count,1)
    def test_base_gold_gate_uses_collection_evidence_not_gold_alone(self):
        from ach_v03.qualification import qualify
        private=self.directory/'private.json';save(private,[{'FAIL_TO_PASS':['test_fix'],'PASS_TO_PASS':['test_old']}])
        candidate={'instance':'fixture','evaluatorImage':'sha256:'+'0'*64,'evaluatorCommit':'pinned','privateInstancePath':str(private),'privateInstanceHash':c.digest(private.read_bytes()),'runtime':{}}
        receipt={'environment':{k:candidate[k] for k in ('evaluatorImage','evaluatorCommit','privateInstanceHash')}};receipt['environment'].update(codingRuntimeHash=c.digest({}),packagingLockHash=None)
        for mode in ('base','gold'):
            report={'resolved':mode=='gold','infra_failure':False,'tests_status':{'FAIL_TO_PASS':{'success':['test_fix'] if mode=='gold' else [],'failure':[] if mode=='gold' else ['test_fix']},'PASS_TO_PASS':{'success':['test_old'],'failure':[]}}}
            raw=self.directory/(mode+'.json');output=self.directory/(mode+'.txt')
            save(raw,{'mode':mode,'officialResult':['fixture',{'fixture':report}],'containerSafety':[{'network':'none','mounts':[],'capAdd':[]}]});output.write_text('Tests executed',encoding='utf8')
            receipt[mode]={name:{'path':path.name,'sha256':c.digest(path.read_bytes())} for name,path in [('result',raw),('output',output)]}
        with patch('ach_v03.qualification.parsed_execution',return_value={'test_fix':'FAILED','test_old':'PASSED'}):
            self.assertEqual(qualify(candidate,receipt,self.directory)['status'],'PASS')
            output=self.directory/'base.txt';output.write_text('ERROR collecting\nModuleNotFoundError: appdirs',encoding='utf8');receipt['base']['output']['sha256']=c.digest(output.read_bytes())
        # A nested collection warning alone is not proof of missing outer tests.
        def parsed(candidate, output_path):
            return {} if output_path.name == 'base.txt' else {'test_fix':'PASSED','test_old':'PASSED'}
        with patch('ach_v03.qualification.parsed_execution',side_effect=parsed):
            blocked=qualify(candidate,receipt,self.directory)
        self.assertEqual(blocked['status'],'BLOCKED')
        self.assertTrue(blocked['checks']['gold']['officialResolved'])


if __name__=='__main__':unittest.main()
