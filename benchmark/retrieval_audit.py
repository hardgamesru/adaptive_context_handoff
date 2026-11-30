"""Offline observational/shadow retrieval replay. No models or algorithm changes."""
from collections import Counter
import json
from pathlib import Path
from memory import Store,State,EssentialState,Config,Policy,Query,ToolEvent,digest
from memory.index import tokens


def run(root=Path('pilot_artifacts/pilot04-v04'), output=Path('study_preparation/retrieval')):
    output.mkdir(parents=True,exist_ok=False)
    read=lambda p:json.loads(p.read_text(encoding='utf-8'))
    cfg,state=read(root/'config.json'),read(root/'state.json');line=read(root/'checkpoint/lineage.json')
    store=Store.from_jsonl((root/'checkpoint/memory.jsonl').read_text(encoding='utf-8'),task_id=cfg['instance'],checkpoint_id=cfg['checkpointId'],expected_address=line['store_address'])
    l1=EssentialState(**read(root/'checkpoint/essential_state.json'));initial=State(**line['state'])
    actual_rank=read(root/state['stages']['M1']['lastAttempt']/'rank.json')
    enriched=[{**row,'kind':next(r.kind for r in store.records if r.id==row['id']),
               'files':next(r.files for r in store.records if r.id==row['id'])} for row in actual_rank if row.get('id')]
    result={'storeAddress':store.address,'recordKinds':dict(Counter(r.kind for r in store.records)),
            'actualRank':enriched,'reads':{},'modelTurns':0,'scope':'Observed read trajectories only, not counterfactual model outcomes'}
    for branch in ('M1','B4'):
        current=initial;policy=Policy('M1',store,l1,current,Config(**cfg['memory']),task_id=store.task_id,checkpoint_id=store.checkpoint_id)
        # B4/M1 initial structured packing contains only the identical L1. No
        # rank query is executed at startup; query text cannot affect this envelope.
        delivery=policy.request('initial','initial',Query(''))
        policy.ledger.acknowledge('initial','uncertain')
        events=[json.loads(l) for l in (root/state['stages'][branch]['lastAttempt']/'capture/capture.jsonl').read_text().splitlines()]
        reads=[]
        for e in events:
            if e['tool']=='write_file' and e['outcome']=='success':
                data=dict(current.manifest);data[e['file']]=e['after_hash'];current=State(tuple(data.items()),current.environment_id,current.test_command_id)
            if e['tool']=='public_tests':assert e['workspace_digest']==current.revision
            if e['tool']!='read_file' or e['outcome']!='success':continue
            assert dict(current.manifest)[e['file']]==e['after_hash']
            policy.state=current
            query=Query(' '.join(tokens(e['text'])[:64])[:policy.config.query_char_cap],files=(e['file'],))
            event=ToolEvent('read_file','success',query,dependencies=((e['file'],e['after_hash']),))
            start=len(policy.audit);d=policy.on_tool_completed('read-'+str(e['event_id']),event)
            audit=policy.audit[start:]
            reads.append({'event':e['event_id'],'path':e['file'],'state':current.revision,'query':query.text,
                'selected':list(d.record_ids),'bytes':d.memory_bytes,'reasons':dict(Counter(r.get('reason','') for r in audit)),
                'audit':audit,'actualPolicy':branch,'actualAutoAllowed':branch=='M1'})
            if d.payload:policy.ledger.acknowledge('read-'+str(e['event_id']),'uncertain')
        result['reads'][branch]=reads
        if branch=='M1':assert [r for x in reads for r in x['audit']]==actual_rank
    result['m1RecordedRankExactlyReproduced']=True
    (output/'audit.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'kinds':result['recordKinds'],'actualReasons':dict(Counter(r['reason'] for r in enriched)),
        'reads':{k:[{'event':x['event'],'path':x['path'],'selected':x['selected'],'reasons':x['reasons']} for x in v] for k,v in result['reads'].items()}}))


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir',type=Path,default=Path('pilot_artifacts/pilot04-v04'))
    parser.add_argument('--output',type=Path,default=Path('study_preparation/retrieval'))
    args=parser.parse_args();run(args.run_dir,args.output)
