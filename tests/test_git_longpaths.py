import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from ach.workspace import ScopedRepository
from ach.state import Runtime


class LongPathTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows path regression')
    def test_cumulative_patch_with_long_protected_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/('r'*80);root.mkdir()
            source='src/a.py'
            protected='tests/'+('nested/'*20)+'test_protected.py'
            self.assertGreater(len(str(root/protected)),260)
            for name,data in [(source,b'x=1\n'),(protected,b'# protected\n')]:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
            def git(*args):
                return subprocess.run(['git','-c','core.longpaths=true','-C',str(root),*args],capture_output=True,check=True).stdout
            git('init');git('config','core.autocrlf','false');git('add','.')
            git('-c','user.name=test','-c','user.email=test@invalid','commit','-m','base')
            repo=ScopedRepository(root,(source,protected),('src',),Runtime(None,'test','test',('python',)))
            index=(root/'.git/index').read_bytes()
            config=(root/'.git/config').read_bytes()
            (root/source).write_bytes(b'x=2\n')
            patch=repo.cumulative_patch()
            self.assertIn('+x=2',patch);self.assertNotIn('test_protected',patch)
            self.assertEqual((root/protected).read_bytes(),b'# protected\n')
            self.assertEqual(index,(root/'.git/index').read_bytes())
            self.assertEqual(config,(root/'.git/config').read_bytes())
