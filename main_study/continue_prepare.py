"""Task14 owner-only compatibility preparation; no model calls or algorithm edits."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
import pyarrow.parquet as pq
from memory import digest
from ach.state import Runtime
from ach.workspace import ScopedRepository,PythonWorkspaceBroker
from ach.broker import IntegratedBroker
from ach.capture import Capture
from ach.docker_runner import FixedDockerRunner
from ach.pilot import run,code_hashes
from ach.pilot_state import save


def command(args,log,timeout=180):
    with log.open('wb') as stream:subprocess.run(args,check=True,stdout=stream,stderr=subprocess.STDOUT,timeout=timeout)


def main():
    p=argparse.ArgumentParser();p.add_argument('--instance',required=True);p.add_argument('--image',required=True);p.add_argument('--task',type=int,choices=(14,15),default=14);p.add_argument('--gate',type=Path);a=p.parse_args()
    root=Path.cwd();cfg=json.loads((root/'MAIN_STUDY_CONFIG.json').read_text());rows=cfg['candidates'][1:3] if a.task==14 else cfg['candidates'][3:5];row=next(x for x in rows if x['instance_id']==a.instance)
    out=root/('main_study/task'+str(a.task))/a.instance;private=out/'private';private.mkdir(parents=True,exist_ok=True)
    if (out/'descriptor.json').exists():raise FileExistsError('Already prepared')
    freeze=json.loads((root/'main_study/freeze.json').read_text());expected_code=json.loads((root/'pilot_artifacts/main03-sphinx-doc__sphinx-9461-encoding-fix/config.json').read_text())['codeHashes'];assert code_hashes()==expected_code;assert all(digest((root/k).read_bytes())==v for k,v in freeze['files'].items())
    if a.gate is None:
        info=json.loads(subprocess.run(['docker','image','inspect',a.image],check=True,capture_output=True,text=True).stdout)[0]
        expected=json.loads((out/'image-metadata.json').read_text()) if a.task==15 else next(x for x in json.loads((root/'study_preparation/dataset/first-three-images.json').read_text()) if x['instance']==a.instance)
        if not a.image.endswith('@'+expected['image'].split('@')[1]):
            receipt=json.loads((out/'verified-import.json').read_text())
            assert receipt['manifestDigest']==expected['image'].split('@')[1] and receipt['imageReference']==a.image
            assert receipt['allCompressedAndExpandedHashesVerified'] and receipt['localImageId']==info['Id']
        save(out/'image.json',{'requestedOriginal':expected['image'],'acquiredReference':a.image,'localId':info['Id'],'repoDigests':info['RepoDigests'],'size':info['Size']})
        build=out/'build';build.mkdir(exist_ok=False);shutil.copytree(root/'stabilization/task09/wheelhouse',build/'wheelhouse')
        if a.task==15 and row['repo']=='django/django':
            for wheel in (root/'main_study/task15/python36-wheelhouse').glob('*.whl'):shutil.copy2(wheel,build/'wheelhouse'/wheel.name)
        (build/'Dockerfile.evaluator').write_text('FROM '+a.image+'\nCOPY wheelhouse /opt/ach-wheelhouse\nENV PIP_NO_INDEX=1 PIP_FIND_LINKS=/opt/ach-wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_RETRIES=0\n',encoding='utf-8')
        tag='ach-task'+str(a.task)+'-'+a.instance.replace('__','-')
        command(['docker','build','--network=none','--pull=false','-f',str(build/'Dockerfile.evaluator'),'-t',tag+'-eval',str(build)],out/'build-eval.log')
        eid=subprocess.run(['docker','image','inspect',tag+'-eval','--format','{{.Id}}'],check=True,capture_output=True,text=True).stdout.strip()
        row_private=next(x for x in pq.read_table(root/'benchmark/preflight/psf__requests-2931/private/pinned.parquet').to_pylist() if x['instance_id']==a.instance)
        save(private/'instance.json',[row_private]);gate={'instance':a.instance,'evaluatorImage':eid,'evaluations':{},'modelTurns':0}
        for mode in ('base','gold'):
            result=private/(mode+'-result.json')
            command([str(root/'benchmark/.venv/Scripts/python.exe'),'-X','utf8','-m','benchmark.evaluate_reference','--instance',str(private/'instance.json'),'--image',eid,'--mode',mode,'--run-id','task'+str(a.task)+'-'+a.instance+'-'+mode,'--output',str(result)],private/(mode+'-console.log'))
            d=json.loads(result.read_text());r=d.get('officialResult');official=r[1][a.instance] if r else None
            gate['evaluations'][mode]={'official':official,'wallSeconds':d['wallSeconds']};save(out/'gate.json',gate)
            print(a.instance,mode,{'resolved':official.get('resolved') if official else None,'infra':official.get('infra_failure') if official else None},flush=True)
            if not official or official.get('infra_failure') is not False:raise RuntimeError('Independent evaluator infrastructure gate')
        assert gate['evaluations']['base']['official']['resolved'] is False and gate['evaluations']['gold']['official']['resolved'] is True
    else:
        if not a.gate.resolve().is_relative_to(out):raise ValueError('Candidate-local gate required')
        gate=json.loads(a.gate.read_text());assert gate['instance']==a.instance
        assert gate['evaluations']['base']['official']['resolved'] is False and gate['evaluations']['gold']['official']['resolved'] is True
        assert all(v['official']['infra_failure'] is False for v in gate['evaluations'].values())
        eid=gate['evaluatorImage'];build=out/'build';tag='ach-task'+str(a.task)+'-'+a.instance.replace('__','-')
    package=row['repo'].split('/')[-1]
    # Reuse clean dependency-only Dockerfile, additionally strip installed project
    # copies so no packaged/future project code survives in the coding image.
    dockerfile=(root/'benchmark/compatibility/pytest-dev__pytest-5631/Dockerfile.coding').read_text()
    dockerfile=dockerfile.replace('FROM scratch',"RUN rm -rf /opt/miniconda3/envs/testbed/lib/python*/site-packages/"+package+" /opt/miniconda3/envs/testbed/lib/python*/site-packages/"+package+"-*.egg-info /opt/miniconda3/envs/testbed/lib/python*/site-packages/"+package+"-*.dist-info\nFROM scratch")
    (build/'Dockerfile.coding').write_text(dockerfile,encoding='utf-8')
    if a.task==15:
        public_wheels=root/('main_study/task15/python36-wheelhouse' if package=='django' else 'main_study/task14/public-wheelhouse')
        shutil.copytree(public_wheels,build/'public-wheelhouse')
        dockerfile+='\nUSER 0:0\nCOPY public-wheelhouse /opt/ach-public-wheels\nRUN python -m pip install --no-index --no-deps /opt/ach-public-wheels/*.whl\nUSER 65534:65534\n'
        (build/'Dockerfile.coding').write_text(dockerfile,encoding='utf-8')
    command(['docker','build','--network=none','--pull=false','--build-arg','EVAL_IMAGE='+a.image,'-f',str(build/'Dockerfile.coding'),'-t',tag+'-coding',str(build)],out/'build-coding.log')
    cid=subprocess.run(['docker','image','inspect',tag+'-coding','--format','{{.Id}}'],check=True,capture_output=True,text=True).stdout.strip()
    source_root=out if a.task==15 else root/'study_preparation/dataset'/a.instance;source=json.loads((source_root/('source.json' if a.task==15 else 'source-recovered.json')).read_text());base=Path(source.get('sourceDirectory',str(source_root/'base')));ws=out/'coding'
    assert source['base_commit']==row['base_commit']
    assert all(digest((base/e['path']).read_bytes())=='sha256:'+e['sha256'] for e in source['manifest'])
    shutil.copytree(base,ws)
    argv=('python','-m','pytest','-rA','-p','no:cacheprovider','sympy/core/tests/test_basic.py' if package=='sympy' else 'tests/test_util.py')
    if package=='django':
        argv=('python','-c',"import os,sys;sys.path.insert(0,'tests');os.environ['DJANGO_SETTINGS_MODULE']='test_sqlite';import django;django.setup();import pytest;sys.exit(pytest.main(['-rA','-p','no:cacheprovider','tests/utils_tests/test_html.py']))")
    if package=='pylint':argv=('python','-m','pytest','-rA','-p','no:cacheprovider','tests/utils/unittest_utils.py')
    runtime=Runtime(cid,'Pinned dependency-only '+a.instance,'base-public-utilities',argv)
    repo=ScopedRepository(ws,[e['path'] for e in source['manifest']],(package,),runtime)
    broker=IntegratedBroker(PythonWorkspaceBroker(repo,FixedDockerRunner(ws,cid,argv),localized=True),repo,Capture(a.instance,repo,out/'public-capture'))
    before=repo.state();response=broker.dispatch('public','poc_run_public_tests',{});broker.base.runner.assert_stopped()
    save(out/'public.json',{'response':response,'event':asdict(broker.capture.events[-1]),'sourceUnchanged':before==repo.state(),'command':argv,'selection':'base public utility suite fixed before reading private test patches'})
    assert broker.capture.events[-1].outcome=='pass' and before==repo.state() and not repo.cumulative_patch()
    script="import os,json,sys,"+package+"; found=[]\nfor r,ds,fs in os.walk('/'):\n ds[:]=[d for d in ds if os.path.join(r,d) not in ('/proc','/sys','/dev','/workspace')]\n for n in ds+fs:\n  if n in ('.git','eval.sh','test.patch','gold.patch') or n.endswith('.egg-link'):found.append(os.path.join(r,n))\nprint(json.dumps({'found':found,'testbed':os.path.exists('/testbed'),'module':"+package+".__file__,'python':sys.version}))"
    audit=FixedDockerRunner(ws,cid,('python','-c',script)).run(('python','-c',script));save(out/'coding-audit.json',audit)
    parsed=json.loads(audit['output']);assert audit['exitCode']==0 and not parsed['found'] and not parsed['testbed'] and parsed['module'].startswith('/workspace/'+package+'/')
    files={k:v for k,v in freeze['files'].items() if k in ('MAIN_STUDY_PROTOCOL.md','MAIN_STUDY_CONFIG.json','ACH_CHANGELOG.md','study_preparation/dataset/candidates.jsonl')}
    authorization='main_study/task'+str(a.task)+'/authorization.json';files[authorization]=digest((root/authorization).read_bytes())
    descriptor={'instance':a.instance,'issue':row['problem_statement'],'baseCommit':row['base_commit'],'branchOrder':row['branchOrder'],'runtime':asdict(runtime),'sourcePaths':list(repo.paths),'writableRoots':[package],'protectedExtra':[],'patchBaseCommit':repo.base_commit,'sourceState':asdict(repo.state()),'sourceDirectory':str(ws),'privateInstancePath':str(private/'instance.json'),'privateInstanceHash':digest((private/'instance.json').read_bytes()),'datasetRevision':row['dataset_revision'],'evaluatorCommit':'02e7a74ffd0b707aab73d203fe87bdc7c76afc8e','evaluatorImage':eid,'packagingLockHash':digest((root/'stabilization/task09/wheels.json').read_bytes()),'protocolFiles':files}
    save(out/'descriptor.json',descriptor)
    number=row['order'];run_dir=root/('pilot_artifacts/main0'+str(number)+'-'+a.instance)
    c,s=run(run_dir,profile='main01',task_descriptor=out/'descriptor.json');assert c['memory']==cfg['memory'] and s['turnStarts']==0
    save(out/'freeze.json',{'codeHashes':code_hashes(),'configHash':digest(c),'descriptorHash':digest(descriptor),'runDirectory':str(run_dir),'frozenBeforeTurns':0})
    print('Compatibility PASS; prepared, zero turns',flush=True)


if __name__=='__main__':main()
