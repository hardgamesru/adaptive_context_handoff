import hashlib,io,tarfile,tempfile,unittest,subprocess
from pathlib import Path
from benchmark.prepare_source import unpack,index_verified_files


def archive(target='original.png',mode='100644',kind=tarfile.SYMTYPE):
    body=io.BytesIO();data=b'PNG fixture';link='docs/icon.png';dest='docs/original.png'
    sha=lambda b:hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()
    with tarfile.open(fileobj=body,mode='w:gz') as tar:
        item=tarfile.TarInfo('base/'+link);item.type=kind;item.linkname=target;tar.addfile(item)
        item=tarfile.TarInfo('base/'+dest);item.size=len(data);tar.addfile(item,io.BytesIO(data))
    tree={'tree':[{'path':link,'type':'blob','mode':'120000','sha':sha(target.encode())},{'path':dest,'type':'blob','mode':mode,'sha':sha(data)}]}
    return body.getvalue(),tree


class DocLinks(unittest.TestCase):
    def test_real_git_preserves_link_mode_without_native_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'base';data,tree=archive();m=unpack(data,root,tree,symlink_placeholders=True)
            def git(*a):return subprocess.run(['git','-C',str(root),*a],check=True,capture_output=True,timeout=20).stdout
            git('init','--template=');git('config','core.symlinks','false');index_verified_files(root,m)
            before=git('write-tree');git('add','-f','--','docs/icon.png','docs/original.png')
            self.assertEqual(git('write-tree'),before)
            self.assertTrue(git('ls-files','--stage','docs/icon.png').startswith(b'120000 '))
            self.assertFalse((root/'docs/icon.png').is_symlink())
    def test_regular_placeholder_and_verified_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'base';data,tree=archive();m=unpack(data,root,tree,symlink_placeholders=True)
            self.assertFalse((root/'docs/icon.png').is_symlink());self.assertEqual((root/'docs/icon.png').read_bytes(),b'original.png')
            self.assertEqual(m[0]['gitMode'],'120000');self.assertTrue(m[0]['symlinkPlaceholder'])
    def test_default_remains_denial(self):
        data,tree=archive()
        with tempfile.TemporaryDirectory() as tmp,self.assertRaises(ValueError):unpack(data,Path(tmp)/'base',tree)
    def test_escape_chain_absolute_and_hardlinks_denied(self):
        for args in ({'target':'../../outside.png'},{'target':'/outside.png'},{'target':'C:\\outside.png'},{'target':'.git/config'},{'mode':'120000'},{'kind':tarfile.LNKTYPE}):
            data,tree=archive(**args)
            with self.subTest(args=args),tempfile.TemporaryDirectory() as tmp,self.assertRaises(ValueError):unpack(data,Path(tmp)/'base',tree,symlink_placeholders=True)
    def test_digest_mismatch_denied_before_writing(self):
        data,tree=archive();tree['tree'][0]['sha']='0'*40
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'base'
            with self.assertRaises(ValueError):unpack(data,root,tree,symlink_placeholders=True)
            self.assertFalse(root.exists())
