"""Filesystem-only broker probe on disposable copies of the prepared real repo.

No model calls and no execution of modified source. Includes actual Git patch
application to a second clean copy, without private evaluator assets.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from ach.workspace import ScopedRepository, PythonWorkspaceBroker
from ach.state import Runtime
from ach.capture import Capture
from ach.broker import IntegratedBroker
from memory import digest


class NoExecution:
    def run(self, argv):raise AssertionError('No code execution in IO probe')
    def assert_stopped(self):pass


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace',type=Path,required=True)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():raise FileExistsError(args.output)
    source=json.loads((args.evidence/'coding-source.json').read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory(prefix='ach-real-io-') as temp:
        root=Path(temp);ws=root/'probe';fresh=root/'fresh'
        shutil.copytree(args.workspace,ws);shutil.copytree(args.workspace,fresh)
        repo=ScopedRepository(ws,source['paths'],('src/_pytest','src/pytest.py'),
            Runtime(None,'not executed','none',()),protected_paths=source['protected_extra'])
        broker=IntegratedBroker(PythonWorkspaceBroker(repo,NoExecution()),repo,Capture('io-only',repo,root/'capture'))
        steps=[]
        def call(tool,arguments):
            result=broker.dispatch(str(len(steps)),tool,arguments)
            steps.append({'tool':tool,'success':result['success']})
            return result
        call('poc_list_files',{'limit':3});call('poc_find_files',{'pattern':'src/_pytest/*.py','limit':3})
        call('poc_search_text',{'query':'__version__','limit':3})
        p='src/_pytest/__init__.py';old=(ws/p).read_bytes()
        read=call('poc_read_file',{'path':p,'start_line':1,'end_line':3})
        assert read['success']
        before=repo.state()
        assert call('poc_write_file',{'path':p,'content':old.decode()+'\n# trusted IO preflight only\n','expected_sha256':digest(old)})['success']
        assert call('poc_write_file',{'path':'src/_pytest/ach_io_probe.py','content':'# trusted IO probe; never executed\n','expected_sha256':None})['success']
        for p in ('testing/test_compat.py','src/_pytest/_version.py','../private/instance.json','.git/config'):
            assert not call('poc_write_file',{'path':p,'content':'denied','expected_sha256':None})['success']
        assert not call('poc_read_file',{'path':'../private/instance.json'})['success']
        patch=repo.cumulative_patch()
        subprocess.run(['git','-C',str(fresh),'apply','-'],input=patch.encode(),check=True,capture_output=True)
        for p in repo.paths:
            if (ws/p).exists():assert (ws/p).read_bytes()==(fresh/p).read_bytes()
        result={'steps':steps,'stateChanged':before!=repo.state(),'patchAppliesExactly':True,
            'cumulativePatchSha256':digest(patch.encode()),'patchBytes':len(patch.encode()),
            'captureEvents':len(broker.capture.events),'newFileIncluded':'new file mode' in patch,
            'modelTurns':0,'modifiedCodeExecuted':False}
        args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
        args.output.with_suffix('.patch').write_text(patch,encoding='utf-8',newline='\n')
        print(json.dumps(result))


if __name__=='__main__':main()
