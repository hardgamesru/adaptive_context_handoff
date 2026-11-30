"""Owner-only first main descriptor/freeze preparation. No network/model calls."""
from dataclasses import asdict
import json
from pathlib import Path
from memory import digest
from ach.state import Runtime
from ach.workspace import ScopedRepository
from ach.pilot import run,code_hashes
from ach.pilot_state import save


def main():
    root=Path.cwd();out=root/'main_study';target=root/'study_preparation/dataset/pytest-dev__pytest-6197'
    if (out/'freeze.json').exists():raise FileExistsError('Main freeze already exists')
    rows=[json.loads(x) for x in (root/'study_preparation/dataset/candidates.jsonl').read_text().splitlines()]
    public=json.loads((target/'public-prepared.json').read_text());source=json.loads((target/'coding-source.json').read_text());gate=json.loads((target/'evaluator-gate.json').read_text())
    assert public['event']['outcome']=='pass' and not gate['evaluations']['base']['official']['resolved'] and gate['evaluations']['gold']['official']['resolved']
    runtime=Runtime(public['imageId'],'Python 3.9.20; protected public build version 5.2.0','pytest6197-public-compat',tuple(public['publicCommand']))
    repo=ScopedRepository(target/'coding',source['paths'],('src/_pytest','src/pytest.py'),runtime,protected_paths=source['protected_extra'])
    config={'version':'main-study-v1','algorithm':'ach-v0.2','model':'gpt-6-luna','effort':'low','serviceTier':'default',
        'repetitions':1,'methods':['B4','M1'],'predecessorFunctionalBarrier':8,'predecessorDiagnostic':False,
        'successorCodingCalls':25,'successorRetrievalCalls':5,'wallSeconds':300,'reservePercent':20,
        'primaryOutcome':'paired mean resolved(M1)-resolved(B4) among completed eligible pairs; zero deliveries included',
        'maxAuthorizedTurns':3,'authorizedInstance':rows[0]['instance_id'],
        'candidates':[{**r,'branchOrder':['M1','B4'] if i%2==0 else ['B4','M1'],'executionAuthorized':i==0} for i,r in enumerate(rows)],
        'memory':json.loads((root/'pilot_artifacts/pilot04-v04/config.json').read_text())['memory']}
    config['memory']['version']='ach-v0.2'
    save(root/'MAIN_STUDY_CONFIG.json',config)
    files=['MAIN_STUDY_PROTOCOL.md','ACH_CHANGELOG.md','MAIN_STUDY_CONFIG.json','study_preparation/dataset/candidates.jsonl','main_study/offline-tests-verified.txt']
    descriptor={'instance':rows[0]['instance_id'],'issue':rows[0]['problem_statement'],'baseCommit':rows[0]['base_commit'],
        'branchOrder':['M1','B4'],'runtime':asdict(runtime),'sourcePaths':source['paths'],'writableRoots':['src/_pytest','src/pytest.py'],
        'protectedExtra':source['protected_extra'],'patchBaseCommit':source['codingBaseCommit'],'sourceState':asdict(repo.state()),
        'sourceDirectory':str(repo.root),'privateInstancePath':str(target/'private/instance.json'),
        'privateInstanceHash':digest((target/'private/instance.json').read_bytes()),'datasetRevision':rows[0]['dataset_revision'],
        'evaluatorCommit':'02e7a74ffd0b707aab73d203fe87bdc7c76afc8e','evaluatorImage':gate['evaluatorImage'],
        'packagingLockHash':digest((root/'stabilization/task09/wheels.json').read_bytes()),
        'protocolFiles':{p:digest((root/p).read_bytes()) for p in files}}
    save(out/'pytest6197.json',descriptor)
    c,s=run(root/'pilot_artifacts/main01-pytest6197',profile='main01',task_descriptor=out/'pytest6197.json')
    assert c['memory']==config['memory'] and c['predecessorBarrier']==8 and s['turnStarts']==0
    save(out/'freeze.json',{'frozenBeforeTurnStarts':0,'files':{p:digest((root/p).read_bytes()) for p in files+['main_study/pytest6197.json','main_study/freeze_main.py']},'codeHashes':code_hashes(),'runConfigHash':digest(c)})
    print('Frozen; zero model turns; only first candidate authorized')


if __name__=='__main__':main()
