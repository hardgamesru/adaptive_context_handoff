"""Durable pilot plan/journal; attempts are consumed before sending turn/start."""
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import random
import secrets
from memory import Config, canonical, digest


def save(path, value):
    path=Path(path)
    temporary=path.with_suffix(path.suffix+'.tmp')
    with temporary.open('w',encoding='utf-8',newline='\n') as stream:
        stream.write(canonical(value)+'\n');stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


@contextmanager
def exclusive(directory):
    path=directory/'controller.lock'
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        os.write(fd,str(os.getpid()).encode());os.close(fd)
        yield
    finally:path.unlink()


def prepare(directory, candidate, code_hashes, *, seed=None, profile='pilot01'):
    directory=Path(directory)
    if (directory/'config.json').exists():return load(directory)
    directory.mkdir(parents=True,exist_ok=True)
    if any(directory.iterdir()):raise FileExistsError('Fresh pilot directory required')
    seed=secrets.randbits(64) if seed is None else seed
    order=['B4','M1'];random.Random(seed).shuffle(order)
    memory=Config(12000,3500,2400,3,1024,12000,version='pilot-01-v0.1')
    config={'version':'pilot-02-v0.2' if profile=='pilot02' else 'pilot-01-v0.1','checkpointId':'pilot-02' if profile=='pilot02' else 'pilot-01','profile':profile,'localizedEditing':profile=='pilot02','instance':'pytest-dev__pytest-5631',
        'model':'gpt-6-luna','effort':'low','serviceTier':'default','maxTurnStarts':3,
        'reservePercent':20,'predecessorBarrier':6 if profile=='pilot02' else 10,'predecessorTotalCallGuard':25,
        'successorCodingCalls':25,'successorRetrievalCalls':5,'wallSeconds':300,
        'barrierDefinition':'Completed read/write/literal search/find/public pass-or-fail; list/denied/infra excluded',
        'seed':seed,'branchOrder':order,'memory':asdict(memory),'candidate':candidate,'codeHashes':code_hashes,
        'checkpointEligibility':'interrupted; >=2 distinct Python paths or public pass/fail; >=1 record; official unresolved',
        'commonConstraints':['Use only assigned scoped tools','Preserve protected tests/config/build assets',
                             'No external network, other workspaces, background agents or shell tools'],
        'generatedAtConfigurationStage':True}
    if profile=='pilot03':
        config.update(version='pilot-03-v0.3',checkpointId='pilot-03',localizedEditing=True,predecessorBarrier=3,
                      stopBeforeFirstMutation=True,branchOrder=['M1','B4'])
    if profile=='pilot04':
        config.update(version='pilot-04-v0.4',checkpointId='pilot-04',localizedEditing=True,
            diagnosticPredecessor=True,substantiveObservationLimit=3,predecessorBarrier=10,
            stopBeforeFirstMutation=False,branchOrder=['M1','B4'],
            checkpointEligibility='quiescent sealed unchanged source; official unresolved; no infra; >=1 typed substantive source observation')
    if profile=='main01':
        if 'instance' not in candidate or 'branchOrder' not in candidate:raise ValueError('Main task descriptor required')
        config.update(version='main-study-v1',checkpointId='main-'+candidate['instance'],instance=candidate['instance'],localizedEditing=True,predecessorBarrier=8,branchOrder=candidate['branchOrder'],checkpointEligibility='quiescent sealed; unresolved; no infra; substantive typed observation')
        config['memory']['version']='ach-v0.2'
    save(directory/'config.json',config)
    state={'configHash':digest(config),'turnStarts':0,'acceptedTurnStarts':0,'status':'PREPARED','stages':{
        name:{'status':'pending','turnAttempted':False} for name in ('predecessor',*order)}}
    save(directory/'state.json',state)
    return config,state


def load(directory):
    config,state=read(directory/'config.json'),read(directory/'state.json')
    if digest(config)!=state['configHash']:raise RuntimeError('Immutable config changed')
    return config,state


def consume(directory, config, state, stage):
    entry=state['stages'][stage]
    if stage!='predecessor' and (state['stages']['predecessor'].get('checkpointEligible') is not True
                                or state['stages']['predecessor']['status']!='evaluated'):
        raise RuntimeError('Checkpoint eligibility is not durably confirmed; no successor turn')
    if entry['turnAttempted'] or entry['status']!='pending' or state['turnStarts']>=config['maxTurnStarts']:
        raise RuntimeError('Stage already attempted or global turn budget exhausted; no retry')
    entry.update(status='started',turnAttempted=True)
    state['turnStarts']+=1
    save(directory/'state.json',state)
