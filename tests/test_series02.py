import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from main_study.oci_manifest import resolve
from benchmark.prepare_source import unpack,streamed_archive
from tests.test_benchmark_prepare import fixture
from ach.state import Repository,Runtime
from memory import digest
from main_study.series_batch import execute

def sha(raw):return 'sha256:'+hashlib.sha256(raw).hexdigest()

class SeriesTests(unittest.TestCase):
    def test_batch_rejects_live_when_model_missing(self):
        with patch('main_study.series_batch.validate'),patch('main_study.series_batch.run') as run:
            with self.assertRaises(ValueError):execute({'modelAvailable':False},Path('.'),live=True,max_new_turns=30)
            run.assert_not_called()
    def test_batch_inspection_never_calls_live(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main_study.series_batch.validate'),patch('main_study.series_batch.run') as run:
            rows=execute({'entries':[{'instance':'blocked','descriptor':None,'blocker':'gate missing'}]},Path(tmp))
            self.assertEqual(rows[0]['status'],'BLOCKED_PREPARATION');run.assert_not_called()
    def test_batch_quota_stop_preserves_unstarted_tail(self):
        state={'status':'PREPARED','turnStarts':0,'acceptedTurnStarts':0,'stages':{'predecessor':{'status':'pending','turnAttempted':False}}}
        stopped={**state,'status':'QUOTA_STOP'}
        with tempfile.TemporaryDirectory() as tmp,patch('main_study.series_batch.validate'),patch('main_study.series_batch.summarize'),patch('main_study.series_batch.run',side_effect=[({},state),({},stopped)]) as run:
            plan={'modelAvailable':True,'entries':[{'instance':str(i),'runDirectory':'pilot_artifacts/series02/'+str(i),'descriptor':'descriptor.json'} for i in range(2)]}
            rows=execute(plan,Path(tmp),live=True,max_new_turns=3)
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['status'],'QUOTA_STOP');self.assertEqual(run.call_count,2)
    def test_batch_live_refuses_incomplete_sample(self):
        with patch('main_study.series_batch.validate'),patch('main_study.series_batch.run') as run:
            with self.assertRaises(ValueError):execute({'modelAvailable':True,'entries':[{'descriptor':None}]},Path('.'),live=True,max_new_turns=30)
            run.assert_not_called()
    def test_index_resolution_and_digest(self):
        desc={'digest':'sha256:'+'0'*64,'size':0}
        leaf=json.dumps({'schemaVersion':2,'config':desc,'layers':[]}).encode()
        index=json.dumps({'schemaVersion':2,'manifests':[{'digest':sha(leaf),'size':len(leaf),'platform':{'os':'linux','architecture':'amd64'}}]}).encode()
        docs={sha(index):index,sha(leaf):leaf}
        m,chain=resolve(docs.__getitem__,sha(index));self.assertEqual(len(chain),2)
        with self.assertRaises(ValueError):resolve(lambda _:leaf,'sha256:'+'1'*64)
        with self.assertRaises(ValueError):resolve(lambda _:json.dumps({'schemaVersion':2,'manifests':[]}).encode(),'latest')
    def test_canonical_restoration_is_verified(self):
        data,tree=fixture(content=b'archive substituted')
        original=b'original $Format:%H$';tree['tree'][0]['sha']=hashlib.sha1(b'blob '+str(len(original)).encode()+b'\0'+original).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with self.assertRaises(ValueError):unpack(data,root/'bad',tree,blob_loader=lambda _:b'wrong')
            manifest=unpack(data,root/'ok',tree,blob_loader=lambda _:original)
            self.assertTrue(manifest[0]['canonicalBlobRestored']);self.assertEqual((root/'ok/requests/a.py').read_bytes(),original)
    def test_stream_limits_length_crc(self):
        data,_=fixture()
        def response(raw,length=None):
            r=io.BytesIO(raw);r.headers={} if length is None else {'Content-Length':str(length)};return r
        with patch('benchmark.prepare_source.urllib.request.urlopen',return_value=response(data,len(data))):
            with streamed_archive('https://fixture') as (p,info):self.assertEqual(info['archiveSha256'],hashlib.sha256(p.read_bytes()).hexdigest())
        for raw,length,cap in [(data,len(data)+1,100000),(data,None,1),(data[:-8],None,100000)]:
            with patch('benchmark.prepare_source.urllib.request.urlopen',return_value=response(raw,length)):
                with self.assertRaises((ValueError,EOFError,OSError)):
                    with streamed_archive('https://fixture',cap):pass
    def test_state_same_size_edit_and_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'a.py').write_bytes(b'one');(p/'test.py').write_bytes(b'test')
            r=Repository(p,['a.py','test.py'],['test.py'],Runtime(None,'test','test',('python',)))
            s=r.state();(p/'a.py').write_bytes(b'two');self.assertNotEqual(s,r.state())
            (p/'test.py').write_bytes(b'evil')
            with self.assertRaises(RuntimeError):r.state()
