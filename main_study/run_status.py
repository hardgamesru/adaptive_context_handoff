"""Read-only operator status. No models, auth, quota, Docker or journal writes."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import time
from memory import digest

ROOT=Path(__file__).resolve().parents[1]


def read(path):return json.loads(path.read_text(encoding='utf-8'))


def pid_exists(pid):
    if os.name!='nt':return None
    try:
        result=subprocess.run(['tasklist','/FI',f'PID eq {pid}','/FO','CSV','/NH'],capture_output=True,timeout=3)
        if result.returncode:return None
        rows=csv.reader(io.StringIO(result.stdout.decode('ascii',errors='surrogateescape')))
        return True if any(len(r)>1 and r[1]==str(pid) for r in rows) else None
    except (OSError,subprocess.TimeoutExpired):return None


def checks(mapping,root):
    bad=[]
    for name,expected in mapping.items():
        path=(root/name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or digest(path.read_bytes())!=expected:bad.append(name)
    return bad


def status(directory,*,root=ROOT,now=None,probe=pid_exists):
    root=root.resolve();directory=directory.resolve();now=time.time() if now is None else now
    if not directory.is_relative_to(root/'pilot_artifacts'):raise ValueError('Run must be under project pilot_artifacts')
    config=read(directory/'config.json');state=read(directory/'state.json');warnings=[]
    config_ok=digest(config)==state.get('configHash')
    code_bad=checks(config.get('codeHashes',{}),root)
    protocol_bad=checks(config.get('candidate',{}).get('protocolFiles',{}),root)
    lock=directory/'controller.lock';pid=None;exists=None
    if lock.exists():
        try:pid=int(lock.read_text().strip());exists=probe(pid)
        except (ValueError,OSError):warnings.append('Lock unreadable; do not delete automatically')
        if exists is False:warnings.append('Lock PID not found; stale lock requires manual review')
    stages={};next_stage=None;active=[]
    for name in ('predecessor',*config['branchOrder']):
        e=state['stages'][name];inherited=bool(e.get('inheritedFromRun'))
        row={'status':e['status'],'inherited':inherited,'turnAttempted':e.get('turnAttempted'),
             'resolved':(e.get('evaluation') or {}).get('resolved'),'officialInfraFailure':(e.get('evaluation') or {}).get('infraFailure')}
        if e['status']!='evaluated' and next_stage is None:next_stage=name
        if e['status']=='started':active.append(name)
        if e.get('lastAttempt'):
            attempt=(directory/e['lastAttempt']).resolve()
            if not attempt.is_relative_to(root/'pilot_artifacts'):
                warnings.append(f'{name}: artifact path outside pilot_artifacts; not read')
            else:
                result=attempt/'result.json'
                if result.exists():
                    r=read(result);row.update(stopReason=r.get('stopReason'),rpcCode=r.get('rpcCode'),
                        failures=r.get('infrastructureFailures'),usageCompleteness=r.get('usageCompleteness'),
                        wallSeconds=r.get('wallSeconds'),functionalActions=r.get('functionalCodingActions'))
                    preflights=r.get('preflights') or []
                    row['lastSavedQuota']=preflights[-1] if preflights else None
                capture=attempt/'capture/capture.jsonl'
                if capture.exists():row['captureAgeSeconds']=round(now-capture.stat().st_mtime,1)
        stages[name]=row
    consumed=state.get('turnStarts');accepted=state.get('acceptedTurnStarts');cap=config.get('maxTurnStarts')
    counters_ok=all(type(v) is int and v>=0 for v in (consumed,accepted,cap)) and accepted<=consumed<=cap
    eligible=next_stage=='predecessor' or (state['stages']['predecessor'].get('checkpointEligible') is True and state['stages']['predecessor']['status']=='evaluated')
    unattempted=next_stage is not None and state['stages'][next_stage].get('turnAttempted') is False and state['stages'][next_stage]['status']=='pending'
    manifests=bool(config.get('codeHashes')) and bool(config.get('candidate',{}).get('protocolFiles'))
    possible=(manifests and state['status'] in ('PREPARED','QUOTA_STOP') and not lock.exists() and config_ok
        and not code_bad and not protocol_bad and counters_ok and consumed<cap and eligible and unattempted)
    if state['status']=='FAILED':warnings.append('FAILED is not resumable automatically; preserve journal and consumed attempts')
    if code_bad:warnings.append('Frozen code differs; no blind hash update')
    if active and not lock.exists():warnings.append('Started stage without lock; state requires manual review')
    if lock.exists():warnings.append('PID presence does not prove controller identity; lock is not removed')
    return {'run':directory.name,'status':state['status'],'consumedNewTurns':consumed,'acceptedNewTurns':accepted,
        'maximumNewTurns':cap,'countersValid':counters_ok,'lockPresent':lock.exists(),'lockPid':pid,'lockPidExists':exists,
        'activeStages':active,'nextStage':next_stage,'configHashValid':config_ok,'codeHashMismatches':code_bad,
        'protocolHashMismatches':protocol_bad,'frozenManifestsPresent':manifests,'structuralContinuationPossible':possible,
        'liveQuota':'NOT CHECKED; saved quota is historical, fresh runtime gate remains mandatory',
        'snapshotIntegrity':'NOT CHECKED; controller verifies full checkpoint before a successor',
        'stages':stages,'warnings':warnings}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path);p.add_argument('--all',action='store_true');p.add_argument('--json',action='store_true');a=p.parse_args()
    if bool(a.run_dir)==a.all:p.error('Choose --run-dir or --all')
    paths=sorted(d.parent for d in (ROOT/'pilot_artifacts').glob('*/config.json')) if a.all else [a.run_dir]
    rows=[]
    for path in paths:
        try:rows.append(status(path))
        except (OSError,ValueError,KeyError,TypeError) as e:rows.append({'run':path.name,'status':'UNREADABLE','errorType':type(e).__name__})
    if a.json:print(json.dumps(rows if a.all else rows[0],ensure_ascii=True,indent=2));return
    for r in rows:
        print(f"{r['run']}: {r['status']} | accepted/consumed {r.get('acceptedNewTurns','?')}/{r.get('consumedNewTurns','?')} | next {r.get('nextStage')}")
        for name,s in r.get('stages',{}).items():
            print(f"  {name}: {s['status']} {'[inherited]' if s['inherited'] else ''}; resolved={s['resolved']}; capture age={s.get('captureAgeSeconds','unknown')}s")
        print('  Structural continuation:',r.get('structuralContinuationPossible','unknown'),'; fresh quota and full snapshot NOT checked')
        for warning in r.get('warnings',[]):print('  !',warning)


if __name__=='__main__':main()
