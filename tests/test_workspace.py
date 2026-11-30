import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import shutil
from ach.state import Runtime
from ach.workspace import ScopedRepository, PythonWorkspaceBroker
from ach.capture import Capture, failures
from ach.broker import IntegratedBroker
from ach.checkpoint import freeze, Stopped
from memory import digest
from memory import Event, extract, essential_state, Policy, Config


class Runner:
    def __init__(self):self.active=set();self.calls=0
    def run(self,argv):
        self.calls+=1
        return {'exitCode':1,'output':'E   AssertionError: observed\n====== short test summary info ======\nFAILED tests/test_a.py::test_a - AssertionError\n================ 1 failed in 0.01s ================\n'}
    def assert_stopped(self):assert not self.active


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'repo';self.root.mkdir()
        for p,text in {'src/pkg/a.py':'def old():\n    return 1\n','tests/test_a.py':'# protected\n','config.ini':'# readonly\n'}.items():
            f=self.root/p;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(text,encoding='utf-8',newline='\n')
        self.git('init');self.git('config','core.autocrlf','false');self.git('add','.')
        self.git('-c','user.name=test','-c','user.email=test@invalid','commit','-m','base')
        self.repo=ScopedRepository(self.root,('src/pkg/a.py','tests/test_a.py','config.ini'),('src/pkg',),Runtime(None,'offline','pytest',('python','-m','pytest')))
        self.runner=Runner();self.base=PythonWorkspaceBroker(self.repo,self.runner)
        self.capture=Capture('workspace',self.repo,Path(self.temp.name)/'capture')
        self.broker=IntegratedBroker(self.base,self.repo,self.capture)
    def git(self,*args):return subprocess.run(['git','-C',str(self.root),*args],check=True,capture_output=True).stdout
    def call(self,tool,args=None,rid=None):
        return self.broker.dispatch(rid or str(len(self.broker.cache)),tool,args or {})
    def data(self,response):
        self.assertTrue(response['success']);return json.loads(response['contentItems'][0]['text'])
    def write(self,p,text,old):return self.call('poc_write_file',{'path':p,'content':text,'expected_sha256':old})

    def test_schema_and_paging(self):
        self.assertEqual(len(self.broker.tools()),6)
        a=self.data(self.call('poc_list_files',{'limit':1}));b=self.data(self.call('poc_list_files',{'offset':a['next_offset'],'limit':1}))
        self.assertNotEqual(a['items'],b['items'])
        self.assertFalse(self.call('poc_list_files',{'limit':1000})['success'])

    def test_search_discovery_no_trigger(self):
        a=self.data(self.call('poc_find_files',{'pattern':'src/*.py'}));self.assertEqual(a['items'],['src/pkg/a.py'])
        s=self.data(self.call('poc_search_text',{'query':'return'}));self.assertEqual(s['items'][0]['line'],2)
        self.assertTrue(all(e.tool=='list_files' for e in self.capture.events))

    def test_partial_actual_read_and_capture(self):
        r=self.data(self.call('poc_read_file',{'path':'src/pkg/a.py','start_line':2,'end_line':2}))
        self.assertEqual(r['content'],'    return 1\n');self.assertTrue(r['partial'])
        self.assertEqual(r['returned_sha256'],digest(r['content'].encode()))
        self.assertTrue(self.capture.events[-1].truncated)
        self.assertEqual(self.capture.events[-1].after_hash,dict(self.repo.state().manifest)['src/pkg/a.py'])

    def test_bounds_and_literal_search(self):
        self.assertFalse(self.call('poc_read_file',{'path':'src/pkg/a.py','start_line':1,'end_line':999})['success'])
        self.assertEqual(self.data(self.call('poc_search_text',{'query':'.*'}))['items'],[])

    def test_serialized_response_cap(self):
        self.data(self.write('src/pkg/a.py',('"\\'*200+'\n')*100,dict(self.repo.state().manifest)['src/pkg/a.py']))
        response=self.call('poc_read_file',{'path':'src/pkg/a.py'})
        self.assertLessEqual(len(response['contentItems'][0]['text'].encode()),self.base.response_cap)
        self.assertTrue(self.data(response)['partial'])

    def test_write_state_hash_diff_and_new_file(self):
        pristine=Path(self.temp.name)/'pristine'
        shutil.copytree(self.root,pristine)
        before=self.repo.state()
        self.data(self.write('src/pkg/a.py','x=2\n',dict(before.manifest)['src/pkg/a.py']))
        self.assertNotEqual(before,self.repo.state());self.assertEqual(self.capture.events[-1].tool,'write_file')
        self.data(self.write('src/pkg/new.py','new=3\n',None))
        self.assertIn('src/pkg/new.py',self.repo.paths)
        self.assertIsNone(self.capture.events[-1].before_hash)
        patch=self.repo.cumulative_patch()
        self.assertIn('+x=2',patch);self.assertIn('new file mode',patch);self.assertIn('+new=3',patch)
        self.assertEqual(self.git('diff','--cached'),b'')
        subprocess.run(['git','-C',str(pristine),'apply','-'],input=patch.encode(),check=True,capture_output=True)
        self.assertEqual((pristine/'src/pkg/a.py').read_bytes(),b'x=2\n')
        self.assertEqual((pristine/'src/pkg/new.py').read_bytes(),b'new=3\n')

    def test_stale_write_and_protected_creation_denied(self):
        self.assertFalse(self.write('src/pkg/a.py','x=5\n',None)['success'])
        for p in ('tests/new.py','src/pkg/test_new.py','src/pkg/conftest.py','src/pkg/CON.py','src/pkg/../bad.py','.git/config','../foreign.py','src/pkg/A.py'):
            with self.subTest(p=p):self.assertFalse(self.write(p,'x=1\n',None)['success'])

    def test_foreign_paths_and_arguments_denied(self):
        for p in ('../private.json','private.json','C:/secret','src/pkg/../../private.json'):
            self.assertFalse(self.call('poc_read_file',{'path':p})['success'])
        self.assertFalse(self.call('poc_run_public_tests',{'command':'anything'})['success'])
        self.assertFalse(self.call('shell',{'command':'anything'})['success'])

    def test_link_escape_denied(self):
        outside=Path(self.temp.name)/'foreign.py';outside.write_text('private')
        try:os.link(outside,self.root/'src/pkg/alias.py')
        except OSError:self.skipTest('Hard links unavailable')
        self.assertFalse(self.write('src/pkg/alias.py','changed',None)['success'])
        self.assertEqual(outside.read_text(),'private')

    def test_test_result_capture_and_duplicate(self):
        r=self.call('poc_run_public_tests',rid='same');self.assertTrue(r['success'])
        self.assertEqual(self.capture.events[-1].outcome,'fail')
        self.assertEqual(self.capture.events[-1].test_ids,('tests/test_a.py::test_a',))
        self.assertEqual(self.call('poc_run_public_tests',rid='same'),r);self.assertEqual(self.runner.calls,1)

    def test_integrity_failure_closed(self):
        (self.root/'tests/test_a.py').write_text('changed')
        with self.assertRaises(RuntimeError):self.call('poc_run_public_tests')
        with self.assertRaises(RuntimeError):self.repo.cumulative_patch()

    def test_unmanifested_file_rejects_patch(self):
        (self.root/'foreign.txt').write_text('unexpected')
        with self.assertRaises(PermissionError):self.repo.cumulative_patch()

    def test_build_metadata_protected(self):
        repo=ScopedRepository(self.root,self.repo.paths,('src/pkg',),self.repo.runtime,protected_paths=('src/pkg/a.py',))
        self.assertFalse(PythonWorkspaceBroker(repo,self.runner).dispatch('poc_write_file',{'path':'src/pkg/a.py','content':'bad','expected_sha256':dict(repo.state().manifest)['src/pkg/a.py']})['success'])

    def test_m1_normal_preserved_and_new_file_with_policy(self):
        state=self.repo.state();h=dict(state.manifest)['src/pkg/a.py']
        event=Event(1,'workspace','write_file','success','Previous implementation of old',file='src/pkg/a.py',before_hash=h,after_hash=h)
        store=extract((event,),task_id='workspace',checkpoint_id='cp',barrier=1,allowed_paths=self.repo.paths)
        l1=essential_state(store,state,unfinished=True,constraints=())
        cfg=Config(12000,3500,2400,3,1024,12000)
        policy=Policy('M1',store,l1,state,cfg,task_id='workspace',checkpoint_id='cp')
        broker=IntegratedBroker(self.base,self.repo,self.capture,policy)
        args={'path':'src/pkg/a.py','start_line':2,'end_line':2}
        normal=self.base.dispatch('poc_read_file',args)
        adapted=broker.dispatch('m1-read','poc_read_file',args)
        self.assertEqual(adapted['contentItems'][0],normal['contentItems'][0])
        self.assertEqual(len(adapted['contentItems']),2)
        broker.dispatch('m1-search','poc_search_text',{'query':'return'})
        self.assertEqual(len(broker.retrieval_log),1)
        r=broker.dispatch('m1-new','poc_write_file',{'path':'src/pkg/new.py','content':'new=1\n','expected_sha256':None})
        self.assertTrue(r['success']);self.assertEqual(policy.state,self.repo.state())

    def test_dangling_symlink_denied(self):
        target=self.root/'tests/never.py'
        try:(self.root/'src/pkg/dangling.py').symlink_to(target)
        except OSError:self.skipTest('Symlink creation unavailable')
        self.assertFalse(self.write('src/pkg/dangling.py','x=1',None)['success'])
        self.assertFalse(target.exists())

    def test_pytest_classification(self):
        def classify(code,output,**extra):return failures({'framework':'pytest','exitCode':code,'output':output,**extra})[0]
        self.assertEqual(classify(0,'===== 2 passed in 0.1s =====\n'),'pass')
        failed='===== short test summary info =====\nFAILED tests/a.py::test_a - AssertionError\n===== 1 failed in 0.1s =====\n'
        self.assertEqual(classify(1,failed),'fail')
        for code,text,extra in [(1,failed,{'truncated':True}),(1,failed,{'timedOut':True}),(1,failed+'ERROR at setup of test_x',{}),(2,'ERROR collecting a.py',{}),(0,'',{}),(5,'no tests ran',{}),(1,'===== 1 error in 0.1s =====',{})]:
            self.assertEqual(classify(code,text,**extra),'infra_error')

    def test_pytest_nested_session_tags_not_reused(self):
        output='===== short test summary info =====\nFAILED child.py::test_child - ValueError\n===== 1 failed in 0.1s =====\n===== short test summary info =====\nFAILED outer.py::test_outer - AssertionError\n===== 1 failed in 0.2s =====\n'
        result=failures({'framework':'pytest','exitCode':1,'output':output})
        self.assertEqual(result,('fail',('outer.py::test_outer',),('AssertionError',)))

    def test_scoped_checkpoint_clone_preserves_full_patch_origin(self):
        self.data(self.write('src/pkg/a.py','predecessor=2\n',dict(self.repo.state().manifest)['src/pkg/a.py']))
        self.data(self.write('src/pkg/new.py','new=1\n',None))
        checkpoint=freeze(self.broker,Path(self.temp.name)/'checkpoint',
            Stopped('interrupted',True,0,0,0,'offline_replay'),'cp',constraints=())
        clone=checkpoint.clone(Path(self.temp.name)/'successor')
        self.assertIsInstance(clone,ScopedRepository)
        self.assertEqual(clone.writable_roots,self.repo.writable_roots)
        self.assertEqual(clone.base_commit,self.repo.base_commit)
        branch=IntegratedBroker(PythonWorkspaceBroker(clone,self.runner),clone,
            Capture('workspace',clone,Path(self.temp.name)/'branch-capture'),checkpoint.policy('B4',clone,Config(12000,3500,2400,3,1024,12000)))
        response=branch.dispatch('continuation','poc_write_file',{'path':'src/pkg/new.py','content':'new=3\n','expected_sha256':dict(clone.state().manifest)['src/pkg/new.py']})
        self.assertTrue(response['success'])
        patch=clone.cumulative_patch()
        self.assertIn('+predecessor=2',patch);self.assertIn('+new=3',patch)
