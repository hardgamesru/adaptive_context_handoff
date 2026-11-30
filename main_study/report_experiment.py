"""Report only saved first-main artifacts; never executes models/evaluators."""
import json
from pathlib import Path
from memory import digest
from ach.pilot import code_hashes


def main():
    root=Path.cwd();run=root/'pilot_artifacts/main01-pytest6197'
    state=json.loads((run/'state.json').read_text());cfg=json.loads((run/'config.json').read_text());freeze=json.loads((root/'main_study/freeze.json').read_text())
    assert code_hashes()==freeze['codeHashes']
    assert all(digest((root/p).read_bytes())==h for p,h in freeze['files'].items())
    stages={}
    for name,e in state['stages'].items():
        result=json.loads((run/e['lastAttempt']/'result.json').read_text()) if e.get('lastAttempt') else None
        stages[name]={'journal':e,'metrics':result}
    pair=state['stages']['predecessor'].get('checkpointEligible') is True and all(
        state['stages'][p]['status']=='evaluated' and state['stages'][p].get('evaluation',{}).get('infraFailure') is False
        and not (stages[p]['metrics'] or {}).get('infrastructureFailures') for p in ('M1','B4'))
    diff=int(state['stages']['M1']['evaluation']['resolved'])-int(state['stages']['B4']['evaluation']['resolved']) if pair else None
    artifact={'status':state['status'],'actualAcceptedTurns':state['acceptedTurnStarts'],'attemptedTurns':state['turnStarts'],
        'instance':cfg['instance'],'model':cfg['model'],'algorithm':'ach-v0.2','freezeVerified':True,'pairedResolvedDifference':diff,
        'completePair':pair,'stages':stages,'additionalTasksRun':False,'scientificConclusion':None}
    (root/'main_study/experiment01-results.json').write_text(json.dumps(artifact,indent=2)+'\n',encoding='utf-8')
    lines=['# Main experiment 01 — actual results','',
        '2026-11-26. Instance pytest-dev__pytest-6197; gpt-6-luna / low / default; ACH v0.2, M1 then B4. One repetition. No other candidate executed.',
        '',f"**Terminal state: {state['status']}.** Accepted model turns: {state['acceptedTurnStarts']}; consumed attempts: {state['turnStarts']} (maximum 3).",'',
        '## Implementation and freeze','',
        'Single algorithm amendment: range/content coverage proof replaces full-file-hash-only duplication. Legacy v0.1 is preserved; all other triggers/ranking/freshness/budgets retained. Actual ranges are captured and propagated through the existing broker. Main controller minimally accepts task descriptors, ordinary coding predecessors, eight-action/natural-completion eligibility and frozen balanced branch order.',
        '', 'Offline final discovery: **116 tests, 115 PASS / 1 SKIPPED**, exit 0; [log](main_study/offline-tests-verified.txt). Earlier failed offline runs were corrected before freeze and retained. Full final suite includes coverage cases, legacy policy behavior and main-profile reload. No mock results substitute for actual execution below.',
        '', 'Protocol/config/code/schema freeze preceded all main turns. Final hash verification PASS; no algorithm/code/protocol changes after viewing outcomes. [Protocol](MAIN_STUDY_PROTOCOL.md), [configuration](MAIN_STUDY_CONFIG.json), [freeze](main_study/freeze.json), [run config](pilot_artifacts/main01-pytest6197/config.json), [changelog](ACH_CHANGELOG.md).',
        '', '## Execution','',
        'The first CLI invocation stopped before authentication/model turns because Docker Desktop Linux daemon was unavailable. Starting the installed daemon restored the existing images, without downloads. The same pending journal was continued; this was not a predecessor/model retry. Original startup log and continuation log are retained in main_study/.',
        '', '| Stage | Journal status | Stop / terminal | Official resolved | Functional actions | Wall seconds | Initial receipt |',
        '|---|---|---|---|---:|---:|---|']
    for name in ('predecessor','M1','B4'):
        e=stages[name]['journal'];m=stages[name]['metrics'] or {};v=e.get('evaluation',{})
        lines.append(f"| {name} | {e['status']} | {m.get('stopReason','NOT TESTED')} / {m.get('terminalStatus','unknown')} | {v.get('resolved','NOT TESTED')} | {m.get('functionalCodingActions','unknown')} | {m.get('wallSeconds','unknown')} | {m.get('initialMemoryReceipt','NOT TESTED')} |")
    lines+=['','| Stage | F2P passed/total | P2P passed/total | Official infra failure | Total/input/cached/output/reasoning tokens | Usage coverage |','|---|---|---|---|---|---|']
    for name in ('predecessor','M1','B4'):
        e=stages[name]['journal'];m=stages[name]['metrics'] or {};v=e.get('evaluation',{});tests=v.get('tests') or {}
        def counts(key):
            x=tests.get(key)
            return str(len(x.get('success',[])))+'/'+str(len(x.get('success',[]))+len(x.get('failure',[]))) if x is not None else 'unknown'
        tokens='/'.join(str((m.get('tokenMetrics') or {}).get(k)) if (m.get('tokenMetrics') or {}).get(k) is not None else 'unknown' for k in ('totalTokens','inputTokens','cachedInputTokens','outputTokens','reasoningOutputTokens'))
        lines.append(f"| {name} | {counts('FAIL_TO_PASS')} | {counts('PASS_TO_PASS')} | {v.get('infraFailure','NOT TESTED')} | {tokens} | {m.get('usageCompleteness','unknown')} |")
    lines+=['','| Stage | Auto events/deliveries | Explicit calls | Memory attempted/confirmed/uncertain bytes | Controller overhead s | Quota preflight |','|---|---|---|---|---:|---|']
    for name in ('predecessor','M1','B4'):
        m=stages[name]['metrics'] or {};b=m.get('memoryBytes') or {}
        quota='; '.join(p.get('status','unknown')+': '+','.join(str(w.get('remainingPercent'))+'%/'+str(w.get('windowDurationMins'))+'min' for w in p.get('windows',[])) for p in m.get('preflights',[])) or 'NOT TESTED'
        latency=round(m['controllerLatencySeconds'],3) if 'controllerLatencySeconds' in m else 'unknown'
        lines.append(f"| {name} | {m.get('autoRetrievalEvents','N/A')}/{m.get('autoDeliveries','N/A')} | {m.get('retrievalCalls','unknown')} | {b.get('attempted','N/A')}/{b.get('confirmed','N/A')}/{b.get('uncertain','N/A')} | {latency} | {quota} |")
    lines+=['','Eligibility reasons: '+json.dumps(state['stages']['predecessor'].get('eligibilityReasons'),ensure_ascii=False)+'.',
        '',f'Complete eligible pair: {pair}; paired resolved difference: {diff if diff is not None else "NOT TESTED / unknown"}. Zero-delivery pairs are included if completed. Missing branches are not scored zero. A single pair cannot establish ACH superiority.',
        '', '## Metrics and evidence','',
        '[Machine results](main_study/experiment01-results.json) preserve per-stage preflights, token metrics/coverage, wall/actions, repeated-read/test proxies, auto/explicit retrieval, memory byte statuses, stale exposure, controller latency, terminal and infrastructure failures. [Controller summary](pilot_artifacts/main01-pytest6197/summary.json) and journal retain exact result/capture/evaluation paths. Gold/labels/hidden evaluation outputs remain outside agent scopes and MemoryStore.',
        '', 'Unknown usage remains null/unknown, not zero. Initial matcher is unchanged: uncertain receipt keeps its reservation and does not prove memory use. Cached input is a subset of input; reasoning output a subset of output. Repeated reads are not automatically waste. Official infra failure is distinct from a failed solution.',
        '', '## Limits and continuation','',
        'Only included ChatGPT Plus usage is permitted. Fresh auth/known-window reserve >=20% is enforced before each turn; actual preflight evidence is in stage metrics. Current remaining quota after the final turn was not separately reread. No paid API/credit purchase, automatic model retries, threshold tuning or development-pilot inclusion.',
        '', 'Pending stages, if any, are retained. Resume only unattempted stages with the same frozen files/config after resolving the recorded blocker; never automatically rerun a consumed predecessor. Other nine candidates remain unexecuted and require separate authorization/compatibility gates.',
        '', 'Command used (same pending plan):','', '```powershell',
        'benchmark/.venv/Scripts/python.exe -X utf8 -m ach.pilot --profile main01 --task-descriptor main_study/pytest6197.json --run-dir pilot_artifacts/main01-pytest6197 --live','```','']
    (root/'MAIN_EXPERIMENT_01_REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({k:v for k,v in artifact.items() if k!='stages'}))


if __name__=='__main__':main()
