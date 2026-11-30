"""Resume only coding compatibility after saved official base/gold gates."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
from memory import digest
from ach.state import Runtime
from ach.workspace import ScopedRepository,PythonWorkspaceBroker
from ach.broker import IntegratedBroker
from ach.capture import Capture
from ach.docker_runner import FixedDockerRunner
from ach.pilot import run,code_hashes
from ach.pilot_state import save
from main_study.continue_prepare import command


def main():
    p=argparse.ArgumentParser();p.add_argument('--instance',required=True);p.add_argument('--task',type=int,choices=(14,15),default=14);a=p.parse_args();root=Path.cwd()
    out=root/('main_study/task'+str(a.task))/a.instance;gate=json.loads((out/'gate.json').read_text());assert gate['evaluations']['gold']['official']['resolved'] and not gate['evaluations']['base']['official']['resolved']
    assert all(v['official']['infra_failure'] is False for v in gate['evaluations'].values())
    if (out/'descriptor.json').exists():raise FileExistsError('Already prepared')
    cfg=json.loads((root/'MAIN_STUDY_CONFIG.json').read_text());rows=cfg['candidates'][1:3] if a.task==14 else cfg['candidates'][3:5];row=next(x for x in rows if x['instance_id']==a.instance);package=row['repo'].split('/')[-1]
    tag='ach-task'+str(a.task)+'-'+a.instance.replace('__','-');build=out/'build'
    if a.task==14:
        wheels=root/'main_study/task14/public-wheelhouse';shutil.copytree(wheels,build/'public-wheelhouse')
        save(out/'public-wheel-lock.json',{p.name:digest(p.read_bytes()) for p in sorted(wheels.glob('*.whl'))})
        (build/'Dockerfile.public').write_text('FROM '+tag+'-coding\nUSER 0:0\nCOPY public-wheelhouse /opt/ach-public-wheels\nRUN python -m pip install --no-index --no-deps /opt/ach-public-wheels/*.whl\nUSER 65534:65534\n',encoding='utf-8')
    else:
        (build/'Dockerfile.public').write_text('FROM '+tag+'-coding\nENV LANG=C.UTF-8 LC_ALL=C.UTF-8\n',encoding='utf-8')
    command(['docker','build','--network=none','--pull=false','-f',str(build/'Dockerfile.public'),'-t',tag+'-public',str(build)],out/'build-public.log')
    cid=subprocess.run(['docker','image','inspect',tag+'-public','--format','{{.Id}}'],check=True,capture_output=True,text=True).stdout.strip()
    source=json.loads(((root/'study_preparation/dataset'/a.instance/'source-recovered.json') if a.task==14 else out/'source.json').read_text());ws=out/'coding'
    argv=('python','-m','pytest','-rA','-p','no:cacheprovider','sympy/core/tests/test_basic.py' if package=='sympy' else 'tests/test_util.py')
    if a.task==15:argv=tuple(json.loads((out/'public.json').read_text())['command'])
    runtime=Runtime(cid,'Pinned dependency-only '+a.instance+'; UTF-8 locale','base-public-utilities',argv)
    repo=ScopedRepository(ws,[e['path'] for e in source['manifest']],(package,),runtime)
    broker=IntegratedBroker(PythonWorkspaceBroker(repo,FixedDockerRunner(ws,cid,argv),localized=True),repo,Capture(a.instance,repo,out/'public-ready-capture'))
    before=repo.state();response=broker.dispatch('public','poc_run_public_tests',{});broker.base.runner.assert_stopped()
    save(out/'public-ready.json',{'response':response,'event':asdict(broker.capture.events[-1]),'sourceUnchanged':before==repo.state(),'command':argv})
    assert broker.capture.events[-1].outcome=='pass' and before==repo.state() and not repo.cumulative_patch()
    script="import os,json,sys,"+package+"; found=[]\nfor r,ds,fs in os.walk('/'):\n ds[:]=[d for d in ds if os.path.join(r,d) not in ('/proc','/sys','/dev','/workspace')]\n for n in ds+fs:\n  if n in ('.git','eval.sh','test.patch','gold.patch') or n.endswith('.egg-link'):found.append(os.path.join(r,n))\nprint(json.dumps({'found':found,'testbed':os.path.exists('/testbed'),'module':"+package+".__file__,'python':sys.version}))"
    audit=FixedDockerRunner(ws,cid,('python','-c',script)).run(('python','-c',script));save(out/'coding-audit.json',audit);parsed=json.loads(audit['output'])
    assert audit['exitCode']==0 and not parsed['found'] and not parsed['testbed'] and parsed['module'].startswith('/workspace/'+package+'/')
    freeze=json.loads((root/'main_study/freeze.json').read_text());assert code_hashes()==json.loads((root/'pilot_artifacts/main03-sphinx-doc__sphinx-9461-encoding-fix/config.json').read_text())['codeHashes']
    files={k:v for k,v in freeze['files'].items() if k in ('MAIN_STUDY_PROTOCOL.md','MAIN_STUDY_CONFIG.json','ACH_CHANGELOG.md','study_preparation/dataset/candidates.jsonl')};authorization='main_study/task'+str(a.task)+'/authorization.json';files[authorization]=digest((root/authorization).read_bytes())
    descriptor={'instance':a.instance,'issue':row['problem_statement'],'baseCommit':row['base_commit'],'branchOrder':row['branchOrder'],'runtime':asdict(runtime),'sourcePaths':list(repo.paths),'writableRoots':[package],'protectedExtra':[],'patchBaseCommit':repo.base_commit,'sourceState':asdict(repo.state()),'sourceDirectory':str(ws),'privateInstancePath':str(out/'private/instance.json'),'privateInstanceHash':digest((out/'private/instance.json').read_bytes()),'datasetRevision':row['dataset_revision'],'evaluatorCommit':'02e7a74ffd0b707aab73d203fe87bdc7c76afc8e','evaluatorImage':gate['evaluatorImage'],'packagingLockHash':digest((root/'stabilization/task09/wheels.json').read_bytes()),'protocolFiles':files}
    save(out/'descriptor.json',descriptor);number=row['order'];run_dir=root/('pilot_artifacts/main0'+str(number)+'-'+a.instance)
    c,s=run(run_dir,profile='main01',task_descriptor=out/'descriptor.json');assert c['memory']==cfg['memory'] and s['turnStarts']==0
    save(out/'freeze.json',{'codeHashes':code_hashes(),'configHash':digest(c),'descriptorHash':digest(descriptor),'runDirectory':str(run_dir),'frozenBeforeTurns':0})
    print('Compatibility PASS; prepared, zero turns',flush=True)


if __name__=='__main__':main()
