"""Summarize Task 12 evidence, without network or models. Fresh output only."""
import hashlib
import json
from pathlib import Path


def main():
    root=Path('study_preparation');dest=root/'preparation-status.json'
    if dest.exists():raise FileExistsError(dest)
    rows=[json.loads(x) for x in (root/'dataset/candidates.jsonl').read_text().splitlines()]
    summaries=[]
    for r in rows:
        target=root/'dataset'/r['instance_id'];d=dict(order=r['order'],instance=r['instance_id'],status='NOT TESTED')
        source=target/('source.json' if (target/'source.json').exists() else 'source-recovered.json')
        if source.exists():
            s=json.loads(source.read_text());m=s['manifest']
            package={'pytest-dev/pytest':'src/_pytest','sympy/sympy':'sympy','sphinx-doc/sphinx':'sphinx'}[r['repo']]
            d.update(sourceTree='PASS',tree=s['treeSha'],files=len(m),bytes=sum(x['bytes'] for x in m),
                pythonSourceFiles=sum(x['path'].startswith(package+'/') and x['path'].endswith('.py') for x in m),
                textFiles=sum(x['utf8Text'] for x in m),largestFileBytes=max(x['bytes'] for x in m),proposedWritableRoot=package,
                localHistory='verified base export only; pytest coding copy additionally has protected build asset',
                status='BLOCKED_IMAGE_ACQUISITION')
        if (target/'evaluator-gate.json').exists():
            d['evaluator']=json.loads((target/'evaluator-gate.json').read_text())['evaluations']
            d['publicBroker']=json.loads((target/'public-prepared.json').read_text())['event']['outcome']
            d['status']='TECHNICAL_GATE_PASS_CONTROLLER_NOT_GENERALIZED'
        summaries.append(d)
    cfg=json.loads(Path('pilot_artifacts/pilot04-v04/config.json').read_text())
    comparison={p:'sha256:'+hashlib.sha256(Path(p).read_bytes()).hexdigest()==sha for p,sha in cfg['codeHashes'].items()}
    replay=(root/'retrieval/audit.json').read_bytes()==(root/'retrieval-reproduced/audit.json').read_bytes()
    selection=all((root/'dataset'/p).read_bytes()==(root/'dataset-reproduced'/p).read_bytes() for p in ('candidates.jsonl','selection.json'))
    result=dict(experimentalModelTurns=0,mainStudyReadiness='NO-GO',candidates=summaries,
        pilot04CodeHashMatches=comparison,allFrozenCodeUnchanged=all(comparison.values()),replayByteReproducible=replay,
        selectionByteReproducible=selection,algorithmsChanged=False,
        blockers=['Initial receipt remains uncertain','Diagnostic-stage automatic treatment coverage is limited',
        'First-three runtime gates incomplete after bounded image acquisition failures',
        'Existing pilot controller has task-specific source/evaluator paths','Main protocol/model/budget/analysis not frozen or approved'])
    dest.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('candidates','pilot04CodeHashMatches')}))


if __name__=='__main__':main()
