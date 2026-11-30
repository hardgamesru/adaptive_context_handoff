from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tests import test_workspace as fixtures
from ach.checkpoint import freeze,Stopped
from ach.capture import Capture
from ach.broker import IntegratedBroker
from ach.workspace import PythonWorkspaceBroker
from memory import digest


class LocalizedTests(unittest.TestCase):
    git=fixtures.WorkspaceTests.git
    call=fixtures.WorkspaceTests.call
    data=fixtures.WorkspaceTests.data
    write=fixtures.WorkspaceTests.write

    def setUp(self):
        fixtures.WorkspaceTests.setUp(self);self.base.localized=True
    def replace(self,old,new,hash_=None,path='src/pkg/a.py'):
        return self.call('replace_text',{'path':path,'old_text':old,'new_text':new,'expected_sha256':hash_ or digest((self.root/path).read_bytes())})
    def test_unique_edit_and_exact_bytes(self):
        p=self.root/'src/pkg/a.py';p.write_bytes(b'# header\r\ndef old():\r\n    return 1\r\n# tail\r\n')
        before=p.read_bytes();r=self.replace('return 1','return 2');self.assertTrue(r['success'])
        self.assertEqual(p.read_bytes(),before.replace(b'return 1',b'return 2'))
        self.assertIn('-    return 1',self.capture.events[-1].text)
        self.assertEqual(self.capture.events[-1].after_hash,digest(p.read_bytes()))
    def test_absent_ambiguous_overlapping_empty_and_stale(self):
        p=self.root/'src/pkg/a.py';p.write_text('aaa\n')
        for old in ('aa','absent',''):
            self.assertFalse(self.replace(old,'x')['success'])
        self.assertFalse(self.replace('aaa','x','sha256:'+'0'*64)['success']);self.assertEqual(p.read_text(),'aaa\n')
    def test_fragment_cannot_destroy_compat_module(self):
        p=self.root/'src/pkg/a.py';original='import sys\n\ndef num_mock_patch_args():\n    return 1\n\ndef getfslineno():\n    return 2\n'
        p.write_text(original,encoding='utf-8',newline='\n')
        self.assertFalse(self.write('src/pkg/a.py','def num_mock_patch_args(): return 0\n',digest(p.read_bytes()))['success'])
        self.assertEqual(p.read_text(),original)
        self.assertTrue(self.replace('return 1','return 0')['success']);self.assertIn('def getfslineno',p.read_text())
    def test_atomic_failure_and_scope(self):
        p=self.root/'src/pkg/a.py';before=p.read_bytes()
        with patch('ach.workspace.os.replace',side_effect=PermissionError('fixture')):
            self.assertFalse(self.replace('return 1','return 2')['success'])
        self.assertEqual(p.read_bytes(),before);self.assertFalse(list(p.parent.glob('ach-edit-*')))
        self.assertFalse(self.replace('protected','changed',path='tests/test_a.py')['success'])
    def test_create_and_checkpoint_reload(self):
        self.assertTrue(self.write('src/pkg/new.py','x=1\n',None)['success'])
        self.assertTrue(self.replace('return 1','return 2')['success'])
        cp=freeze(self.broker,Path(self.temp.name)/'cp',Stopped('interrupted',True,0,0,0,'offline_replay'),'localized',constraints=())
        clone=cp.clone(Path(self.temp.name)/'clone');self.assertEqual(clone.state(),self.repo.state())
        self.assertTrue(any(r.kind=='modification' for r in cp.store.records))
        from memory import Store
        restored=Store.from_jsonl((cp.directory/'memory.jsonl').read_text(encoding='utf-8'),task_id='workspace',checkpoint_id='localized',expected_address=cp.store.address)
        self.assertEqual(restored,cp.store)
        self.assertEqual(len(PythonWorkspaceBroker(clone,self.runner,localized=True).schemas()),7)
    def test_equal_schemas_across_policies(self):
        from types import SimpleNamespace
        base=self.base.schemas()
        for name in ('B4','M1','B3','B5','A1'):
            self.broker.policy=SimpleNamespace(name=name)
            self.assertEqual(self.broker.tools()[:len(base)],base)
        self.assertIn('replace_text',[s['name'] for s in base])
