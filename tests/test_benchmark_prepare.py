import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from benchmark.prepare_source import unpack
from benchmark.prepare_source import main as prepare_main
from benchmark.evaluate_reference import WirePath


def fixture(name='requests/a.py', content=b'x=1\r\n', kind=tarfile.REGTYPE):
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as tar:
        item=tarfile.TarInfo('base/'+name)
        item.type=kind
        item.size=len(content) if kind==tarfile.REGTYPE else 0
        tar.addfile(item, io.BytesIO(content) if item.size else None)
    blob=hashlib.sha1(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()
    return stream.getvalue(), {'tree':[{'path':name,'type':'blob','mode':'100644','sha':blob}]}


class SourcePreparationTests(unittest.TestCase):
    def test_tracked_files_matching_gitignore_survive_export(self):
        # Real Git staging/commit; only trusted acquisition bytes are substituted.
        contents={'.gitignore':b'*.egg\n','sample.egg':b'tracked upstream asset\n'}
        entries=[];body=io.BytesIO()
        with tarfile.open(fileobj=body,mode='w:gz') as archive:
            for name,data in contents.items():
                item=tarfile.TarInfo('base/'+name);item.size=len(data)
                archive.addfile(item,io.BytesIO(data))
                entries.append(dict(path=name,type='blob',mode='100644',sha=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()))
        raw=b''.join(b'100644 '+e['path'].encode()+b'\0'+bytes.fromhex(e['sha']) for e in entries)
        tree_sha=hashlib.sha1(b'tree '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            dest=Path(temp)/'base';receipt=Path(temp)/'source.json'
            responses=[json.dumps({'tree':{'sha':tree_sha}}).encode(),json.dumps({'sha':tree_sha,'tree':entries}).encode(),body.getvalue()]
            with patch('benchmark.prepare_source.fetch',side_effect=responses),patch.object(sys,'argv',[
                'prepare_source','--output',str(dest),'--evidence',str(receipt)]):
                prepare_main()
            result=json.loads(receipt.read_text())
            self.assertEqual(result['treeSha'],tree_sha)
            self.assertEqual((dest/'sample.egg').read_bytes(),contents['sample.egg'])
            self.assertEqual(subprocess.run(['git','-C',str(dest),'ls-files'],capture_output=True,text=True,check=True).stdout.splitlines(),list(contents))

    def test_linux_bound_artifact_encoding(self):
        with tempfile.TemporaryDirectory() as temp:
            p=WirePath(temp)/'eval.sh'
            p.write_text('echo "маркер"\ntrue\n')
            self.assertEqual(p.read_bytes(),'echo "маркер"\ntrue\n'.encode('utf-8'))

    def attempt(self, data, tree):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'workspace'
            manifest=unpack(data,root,tree)
            return manifest,(root/'requests/a.py').read_bytes()

    def test_exact_bytes(self):
        manifest,content=self.attempt(*fixture())
        self.assertEqual(content,b'x=1\r\n')
        self.assertEqual(manifest[0]['bytes'],5)

    def test_unsafe_paths(self):
        for name in ('../foreign.py','.git/config','requests/CON.py','requests/a:stream','requests/a\\b.py'):
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.attempt(*fixture(name))

    def test_links_rejected(self):
        with self.assertRaises(ValueError):self.attempt(*fixture(kind=tarfile.SYMTYPE))

    def test_digest_rejected(self):
        data,tree=fixture()
        tree['tree'][0]['sha']='0'*40
        with self.assertRaises(ValueError):self.attempt(data,tree)

    def test_missing_file_rejected(self):
        data,tree=fixture()
        tree['tree'].append({'path':'missing.py','type':'blob','mode':'100644','sha':'0'*40})
        with self.assertRaises(ValueError):self.attempt(data,tree)

    def test_existing_destination_rejected(self):
        with tempfile.TemporaryDirectory() as temp,self.assertRaises(FileExistsError):
            unpack(*fixture()[:1], Path(temp), fixture()[1])
