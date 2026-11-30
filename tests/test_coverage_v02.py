import json
import unittest
from dataclasses import replace
from memory import ToolEvent,Query,MemoryRecord,digest
from memory.policies import covered_read
from memory.extract import Event,extract
from memory import Store,State,EssentialState,Config,Policy
from ach.pilot import substantive_typed
from ach.pilot_state import prepare,load
from pathlib import Path
import tempfile


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.deps=(('a.py',digest(b'file')),)
        self.r=MemoryRecord('m000001','file_observation',json.dumps({'start_line':2,'end_line':3,'excerpt':'b\nc\n'}),(1,),'broker_output',('a.py',),dependencies=self.deps,raw_ref='trace:1')
        self.e=ToolEvent('read_file','success',Query(files=('a.py',)),'a\nb\nc\nd\n',self.deps,1,4)
    def test_contained_exact_bytes(self):self.assertTrue(covered_read(self.r,self.e))
    def test_partial_overlap(self):self.assertFalse(covered_read(self.r,replace(self.e,payload='b\n',start_line=2,end_line=2)))
    def test_disjoint_same_hash(self):self.assertFalse(covered_read(self.r,replace(self.e,payload='d\n',start_line=4,end_line=4)))
    def test_missing_metadata(self):
        self.assertFalse(covered_read(self.r,replace(self.e,start_line=None)))
        self.assertFalse(covered_read(replace(self.r,content='b\nc\n'),self.e))
    def test_different_bytes_or_revision(self):
        self.assertFalse(covered_read(self.r,replace(self.e,payload='a\nb\nx\nd\n')))
        self.assertFalse(covered_read(self.r,replace(self.e,dependencies=(('a.py',digest(b'changed')),))))
    def test_chunk_ranges(self):
        e=Event(1,'t','read_file','success','a\nb\nc\n','a.py',after_hash=self.deps[0][1],start_line=20,end_line=22)
        s=extract([e],task_id='t',checkpoint_id='c',barrier=1,allowed_paths=['a.py'],chunk_bytes=4)
        b=json.loads(s.records[0].content)
        self.assertEqual((b['start_line'],b['end_line'],b['excerpt']),(20,21,'a\nb\n'))
    def test_actual_policy_v01_and_v02(self):
        from memory.demo import fixture
        store,l1,state=fixture()
        config=Config(12000,3500,2400,3,1024,12000)
        r=replace(store.records[0],kind='file_observation',files=('auth.py',),dependencies=(('auth.py',dict(state.manifest)['auth.py']),))
        store=Store(store.task_id,store.checkpoint_id,(r,))
        event=ToolEvent('read_file','success',Query('needle',files=('auth.py',)),dependencies=r.dependencies)
        for version,expected in [('ach-v0.2',False),('ach-v0.1-demo',True)]:
            policy=Policy('M1',store,l1,state,replace(config,version=version),task_id=store.task_id,checkpoint_id=store.checkpoint_id)
            policy._rank(event.query,'auto',event)
            self.assertEqual(policy.audit[0]['reason']=='current_output_duplicate',expected)
    def test_main_profile_frozen_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            c,s=prepare(Path(tmp),{'instance':'new-task','branchOrder':['M1','B4']},{},profile='main01',seed=1)
            self.assertEqual(c['predecessorBarrier'],8)
            self.assertEqual(c['memory']['version'],'ach-v0.2')
            self.assertTrue(c['localizedEditing'])
            self.assertFalse(c.get('diagnosticPredecessor',False))
            self.assertEqual(load(Path(tmp)),(c,s))
    def test_empty_typed_not_informative(self):
        class S:records=()
        self.assertFalse(substantive_typed(S()))

if __name__=='__main__':unittest.main()
