"""Series-2 orchestration around ach.pilot. Default: offline inspection only."""
import argparse
from pathlib import Path
from ach.pilot import run,summarize,code_hashes
from ach.pilot_state import read,save,exclusive
from memory import digest

ROOT=Path(__file__).resolve().parents[1]


def validate(plan):
    if code_hashes()!=plan['codeHashes']:raise ValueError('Frozen controller changed')
    for name,expected in plan['files'].items():
        p=(ROOT/name).resolve()
        if not p.is_relative_to(ROOT) or digest(p.read_bytes())!=expected:raise ValueError('Frozen artifact changed: '+name)
    for e in plan['entries']:
        p=(ROOT/e['runDirectory']).resolve()
        if not p.is_relative_to(ROOT/'pilot_artifacts/series02'):raise ValueError('Series-2 directory required')


def execute(plan,directory,*,live=False,max_new_turns=0):
    validate(plan)
    if live and not plan['modelAvailable']:raise ValueError('Frozen model unavailable; explicit series model decision required')
    if live and any(not e.get('descriptor') for e in plan['entries']):
        raise ValueError('Full Series-2 sample not ready; finish compatibility gates and refreeze before first live turn')
    results=[];remaining=max_new_turns
    for e in plan['entries']:
        row={'instance':e['instance'],'status':'BLOCKED_PREPARATION','reason':e.get('blocker'),'newConsumedAttempts':0}
        results.append(row)
        if e.get('descriptor'):
            target=ROOT/e['runDirectory'];descriptor=ROOT/e['descriptor']
            config,state=run(target,live=False,profile='main01',task_descriptor=descriptor)
            before=state['turnStarts'];row['status']=state['status']
            pending=sum(not x.get('turnAttempted',False) and x['status']=='pending' for x in state['stages'].values())
            if live and state['status'] in ('PREPARED','QUOTA_STOP'):
                if pending>remaining:
                    row['status']='PENDING_BATCH_BUDGET'
                else:
                    try:
                        config,state=run(target,live=True,profile='main01',task_descriptor=descriptor)
                    except Exception as exc:
                        row['failureType']=type(exc).__name__
                        # Never repeat an uncertain/consumed attempt automatically.
                        state=read(target/'state.json');row['status']='BATCH_STAGE_ERROR'
                    else:row['status']=state['status']
                    row['newConsumedAttempts']=state['turnStarts']-before
                    remaining-=row['newConsumedAttempts']
            summarize(target,state)
            row['consumedAttempts']=state['turnStarts'];row['acceptedTurns']=state['acceptedTurnStarts']
            row['stages']=state['stages']
        save(directory/('results.json' if live else 'inspection.json'),{'series':2,'primarySeries1Modified':False,'live':live,'entries':results,'remainingInvocationTurnBudget':remaining})
        if live and row['status'] in ('QUOTA_STOP','BATCH_STAGE_ERROR'):break
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--plan',type=Path,default=Path('series02/batch-plan.json'));p.add_argument('--live',action='store_true');p.add_argument('--max-new-turns',type=int,default=0);a=p.parse_args()
    if a.live and not 1<=a.max_new_turns<=30:p.error('Explicit live turn cap 1..30 required')
    envelope=read(a.plan)
    if digest(envelope['plan'])!=envelope['planHash']:raise ValueError('Plan checksum mismatch')
    with exclusive(a.plan.resolve().parent):
        rows=execute(envelope['plan'],a.plan.resolve().parent,live=a.live,max_new_turns=a.max_new_turns)
    print([(r['instance'],r['status']) for r in rows])

if __name__=='__main__':main()
