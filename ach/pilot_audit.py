"""Offline review of the interrupted controller pipeline, never a live checkpoint.

Preserves original FAILED run/capture. Builds memory from actual captured events
using the corrected JSON validator; does not import hidden evaluator results.
No model/RPC/Docker requests and no repair of the agent's source patch.
"""
import argparse
from dataclasses import asdict
from pathlib import Path
from lifecycle_poc import hashes
from memory import Event,extract,essential_state,digest
from .pilot import repository
from .pilot_state import read,save


def audit(run,output=None):
    output=output or run/'offline-memory-review'
    if output.exists():raise FileExistsError('Preserve offline audit outputs')
    output.mkdir()
    config,state=read(run/'config.json'),read(run/'state.json')
    if digest(config)!=state['configHash']:raise ValueError('Original config hash mismatch')
    attempt=run/state['stages']['predecessor']['lastAttempt']
    capture=attempt/'capture/capture.jsonl'
    events=tuple(Event(**__import__('json').loads(l)) for l in capture.read_text(encoding='utf-8').splitlines())
    snapshot=run/'checkpoint/snapshot'
    copies=[attempt/'workspace',run/'checkpoint-poc-quiescence',snapshot]
    manifests=[hashes(p) for p in copies]
    same=manifests[0]==manifests[1]==manifests[2]
    if not same:raise ValueError('Post-run copies differ')
    paths=set(config['candidate']['sourcePaths'])|{e.file for e in events if e.tool=='write_file' and e.file}
    repo=repository(snapshot,config,tuple(sorted(paths)))
    store=extract(events,task_id=config['instance'],checkpoint_id='pilot-01',barrier=events[-1].event_id,allowed_paths=repo.paths,chunk_bytes=240)
    l1=essential_state(store,repo.state(),unfinished=False,constraints=config['commonConstraints'])
    (output/'memory.jsonl').write_text(store.jsonl(),encoding='utf-8',newline='\n')
    save(output/'essential_state.json',l1)
    result={'kind':'POST_RUN_OFFLINE_REVIEW_NOT_LIVE_CHECKPOINT','originalStatus':state['status'],
        'additionalModelTurns':0,'rawCaptureHash':digest(capture.read_bytes()),'storeAddress':store.address,
        'eventCount':len(events),'recordCount':len(store.records),'snapshotCopiesByteIdentical':same,
        'snapshotFileCount':len(manifests[0]),'snapshotHash':digest(manifests[0]),'sourceState':asdict(repo.state()),
        'validatorHash':digest((Path(__file__).parent.parent/'memory/schema.py').read_bytes()),
        'hiddenEvaluatorDataImported':False,'originalConfigChanged':False,'successorEligible':False,
        'originalQuiescenceEvidencePersisted':False,'liveCheckpointSealPresent':(run/'checkpoint-seal.json').exists()}
    save(output/'verification.json',result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--run-dir',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args();result=audit(args.run_dir,args.output)
    print(__import__('json').dumps({k:v for k,v in result.items() if k!='sourceState'}))
