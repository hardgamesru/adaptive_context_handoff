"""Owner-only first candidate compatibility check through the existing broker.

No model calls, source changes, pulls, or hidden evaluator assets. Fixed base
public utility tests were chosen without consulting gold patch/test paths.
"""
from dataclasses import asdict
import argparse
import json
from pathlib import Path
import subprocess
from ach.state import Runtime
from ach.workspace import ScopedRepository, PythonWorkspaceBroker
from ach.docker_runner import FixedDockerRunner
from ach.broker import IntegratedBroker
from ach.capture import Capture


def main():
    p=argparse.ArgumentParser();p.add_argument('--prepared',action='store_true');args=p.parse_args()
    target=Path('study_preparation/dataset/pytest-dev__pytest-6197');name='public-prepared' if args.prepared else 'public-broker';out=target/(name+'.json')
    if out.exists():raise FileExistsError(out)
    source=json.loads((target/'source.json').read_text());ws=target/('coding' if args.prepared else 'base')
    extra=json.loads((target/'coding-source.json').read_text()) if args.prepared else {'protected_extra':[]}
    image=json.loads(subprocess.run(['docker','image','inspect','ach-pytest6197-coding:task12'],check=True,capture_output=True,text=True).stdout)[0]
    argv=('python','-m','pytest','-rA','-p','no:cacheprovider','testing/test_compat.py')
    repo=ScopedRepository(ws,[x['path'] for x in source['manifest']]+extra['protected_extra'],('src/_pytest','src/pytest.py'),Runtime(image['Id'],'dependency-only candidate image','base-public-compat',argv),protected_paths=extra['protected_extra'])
    runner=FixedDockerRunner(ws,image['Id'],argv)
    broker=IntegratedBroker(PythonWorkspaceBroker(repo,runner),repo,Capture('task12-public',repo,target/(name+'-capture')))
    before=repo.state()
    read=broker.dispatch('read','poc_read_file',{'path':'src/_pytest/compat.py','start_line':1,'end_line':8})
    denied=broker.dispatch('outside','poc_read_file',{'path':'../private/instance.json'})
    response=broker.dispatch('public','poc_run_public_tests',{})
    runner.assert_stopped()
    audit_code="import os,json; found=[]\nfor root,ds,fs in os.walk('/'):\n ds[:]=[d for d in ds if os.path.join(root,d) not in ('/proc','/sys','/dev')]\n for n in ds+fs:\n  if n in ('.git','eval.sh','test.patch','gold.patch') or n.endswith('.egg-link'):found.append(os.path.join(root,n))\nprint(json.dumps({'found':found,'testbed_exists':os.path.exists('/testbed')}))"
    audit=FixedDockerRunner(ws,image['Id'],('python','-c',audit_code)).run(('python','-c',audit_code))
    result=dict(modelTurns=0,imageId=image['Id'],imageSizeBytes=image['Size'],imageAudit=audit,
        publicCommand=argv,response=response,event=asdict(broker.capture.events[-1]),runnerEvidence=runner.evidence,
        sourceUnchanged=before==repo.state(),emptyPatch=repo.cumulative_patch()=='',readSuccess=read['success'],
        outsideReadDenied=not denied['success'],publicSelection='Existing base testing/test_compat.py; no hidden path selection')
    out.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('readSuccess','outsideReadDenied','sourceUnchanged','emptyPatch')}))
    print('public classification',result['event']['outcome'])


if __name__=='__main__':main()
