"""Collect saved main results only. No models, auth, Docker or network calls."""
import json
from pathlib import Path
from memory import digest
from ach.pilot import code_hashes


def load(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def counts(evaluation):
    result={}
    for kind in ('FAIL_TO_PASS','PASS_TO_PASS'):
        t=(evaluation.get('tests') or {}).get(kind)
        result[kind]=None if t is None else {'passed':len(t.get('success',[])),'failed':len(t.get('failure',[])),'total':len(t.get('success',[]))+len(t.get('failure',[]))}
    return result


def main():
    root=Path.cwd();global_config=load('MAIN_STUDY_CONFIG.json');freeze=load('main_study/freeze.json')
    assert all(digest(Path(p).read_bytes())==h for p,h in freeze['files'].items())
    directories=['main01-pytest6197','main02-sympy__sympy-18199-encoding-fix','main03-sphinx-doc__sphinx-9461-encoding-fix']
    entries=[];reports=[];overruns=[]
    for i,candidate in enumerate(global_config['candidates']):
        entry={'order':i+1,'instance':candidate['instance_id'],'branchOrder':candidate['branchOrder'],'status':'NOT RUN','actualAcceptedTurns':0,'completeEligiblePair':False,'pairedResolvedDifference':None,'stages':{}}
        if i<3:
            directory=Path('pilot_artifacts')/directories[i];cfg=load(directory/'config.json');state=load(directory/'state.json')
            if i>0:assert cfg['codeHashes']==code_hashes()
            assert all(digest(Path(p).read_bytes())==h for p,h in cfg['candidate']['protocolFiles'].items())
            entry.update(status=state['status'],actualAcceptedTurns=state['acceptedTurnStarts'],consumedAttempts=state['turnStarts'],runDirectory=directory.as_posix(),configHash=digest(cfg),checkpointEligible=state['stages']['predecessor'].get('checkpointEligible'))
            for name,e in state['stages'].items():
                path=directory/e['lastAttempt']/'result.json' if e.get('lastAttempt') else None
                result=load(path) if path and path.exists() else None;evaluation=e.get('evaluation') or {}
                fields=('terminalStatus','stopReason','quiescent','usageCompleteness','tokenMetrics','wallSeconds','completedCodingActions','functionalCodingActions','retrievalCalls','autoRetrievalEvents','autoDeliveries','repeatedReads','repeatedTestStates','memoryBytes','initialMemoryReceipt','staleEvidenceRecordsAttempted','staleEvidenceRecordsConfirmed','controllerLatencySeconds','toolExecutionSeconds','infrastructureFailures','preflights')
                metrics={f:result.get(f) for f in fields} if result else None
                exceeded=bool(result and result.get('wallSeconds') is not None and result['wallSeconds']>cfg['wallSeconds'])
                if exceeded:overruns.append({'instance':entry['instance'],'stage':name,'nominalSeconds':cfg['wallSeconds'],'observedSeconds':result['wallSeconds']})
                entry['stages'][name]={'status':e['status'],'turnAttempted':e['turnAttempted'],'resultPath':path.as_posix() if path else None,'resolved':evaluation.get('resolved'),'officialInfraFailure':evaluation.get('infraFailure'),'grading':counts(evaluation),'metrics':metrics,'wallOverrunObserved':exceeded}
            pair=entry['checkpointEligible'] is True and all(entry['stages'][p]['status']=='evaluated' and entry['stages'][p]['officialInfraFailure'] is False and not entry['stages'][p]['metrics']['infrastructureFailures'] for p in ('B4','M1'))
            entry['completeEligiblePair']=pair
            if pair:entry['pairedResolvedDifference']=int(entry['stages']['M1']['resolved'])-int(entry['stages']['B4']['resolved'])
            if i>0:reports.append(entry)
        entries.append(entry)
    pairs=[e for e in entries if e['completeEligiblePair']];new_turns=sum(e['actualAcceptedTurns'] for e in entries[1:3]);assert new_turns<=6
    artifact={'protocol':'MAIN_STUDY_PROTOCOL.md','config':'MAIN_STUDY_CONFIG.json','algorithm':'ach-v0.2','model':'gpt-6-luna','effort':'low','serviceTier':'default','selectedCandidates':10,'completedEligiblePairs':len(pairs),'actualAcceptedTurns':sum(e['actualAcceptedTurns'] for e in entries),'task14AcceptedTurns':new_turns,'meanPairedResolvedDifference':sum(e['pairedResolvedDifference'] for e in pairs)/len(pairs) if pairs else None,'zeroDeliveryPairsIncluded':True,'wallLimitObservations':overruns,'entries':entries,'scientificConclusion':None}
    Path('MAIN_RESULTS.json').write_text(json.dumps(artifact,indent=2)+'\n',encoding='utf-8')
    for entry in reports:
        n=entry['order'];lines=[f'# Main experiment {n:02}: {entry["instance"]}','',f'Status: **{entry["status"]}**. Accepted/consumed turns: **{entry["actualAcceptedTurns"]}/{entry["consumedAttempts"]}**. Eligible checkpoint: {entry["checkpointEligible"]}. Branch order: '+ ' → '.join(entry['branchOrder'])+'.','',
            'Original frozen ACH v0.2 / gpt-6-luna low/default / eight-action predecessor / budgets / evaluation rules retained. The Windows whoami bytes/SID fix was recorded as an encoding-only runtime hash amendment before any model turn. Old configs, failed zero-turn preflights and migration receipts remain intact. Execution was launched by the owner; this report only reads saved artifacts.','',
            '| Stage | Resolved | F2P | P2P | Official infra | Stop | Wall s | Functional actions |','|---|---|---|---|---|---|---:|---:|']
        for name in ('predecessor',*entry['branchOrder']):
            s=entry['stages'][name];m=s['metrics'] or {};g=s['grading']
            def fmt(k):return f"{g[k]['passed']}/{g[k]['total']}" if g[k] is not None else 'unknown'
            lines.append(f"| {name} | {s['resolved']} | {fmt('FAIL_TO_PASS')} | {fmt('PASS_TO_PASS')} | {s['officialInfraFailure']} | {m.get('stopReason')} | {m.get('wallSeconds')} | {m.get('functionalCodingActions')} |")
        lines+=['','| Method | Total/input/cached/output/reasoning tokens | Usage coverage | Auto events/deliveries | Memory attempted/confirmed/uncertain bytes | Initial receipt |','|---|---|---|---|---|---|']
        for name in entry['branchOrder']:
            m=entry['stages'][name]['metrics'];t=m.get('tokenMetrics') or {};b=m.get('memoryBytes') or {}
            token='/'.join(str(t[k]) if t.get(k) is not None else 'unknown' for k in ('totalTokens','inputTokens','cachedInputTokens','outputTokens','reasoningOutputTokens'))
            lines.append(f"| {name} | {token} | {m['usageCompleteness']} | {m['autoRetrievalEvents']}/{m['autoDeliveries']} | {b.get('attempted')}/{b.get('confirmed')}/{b.get('uncertain')} | {m['initialMemoryReceipt']} |")
        lines+=['',f'Paired resolved difference: **{entry["pairedResolvedDifference"]}**. Zero-delivery pairs remain included; missing outcomes are not zero. This single task is not evidence of policy superiority.','',
            '**Timing limitation:** nominal wall limit is 300 seconds; recorded wall times can exceed it. The saved stop reason is wall_limit where reported; the artifacts do not establish that all excess time is merely receipt latency. This observed overrun is retained as a protocol/measurement limitation, not relabelled as official infrastructure failure or used for post-hoc exclusion. No controller/algorithm changes were made after outcomes.','',
            'Interrupted-turn usage is partial; missing usage stays unknown. Cached tokens are included in input, reasoning in output. Initial uncertainty/reservations remain; confirmed memory delivery does not establish model utilization. Predecessor costs are separate. Repeated reads are not inherently waste.','',
            'Fresh Plus/included-usage preflights are retained in each stage result and MAIN_RESULTS.json; no post-run quota reread was performed for this report. All future model turns require separate authorization.','',
            f'Artifacts: [{entry["runDirectory"]}/summary.json]({entry["runDirectory"]}/summary.json), [state]({entry["runDirectory"]}/state.json), [encoding receipt]({entry["runDirectory"]}/encoding-fix-receipt.json), [aggregate](MAIN_RESULTS.json). Stage result paths, token/byte metrics, controller overhead, repeated actions, preflights and independent grading counts are in the aggregate. Original captures, seals, cumulative patches and private independent evaluation remain in the run directory.','',
            'Compatibility preparation evidence: '+f'[base/gold gate](main_study/task14/{entry["instance"]}/gate.json), [coding audit](main_study/task14/{entry["instance"]}/coding-audit.json). Official tests/gold/grading and agent sandbox boundaries were preserved during preparation. No main experiment was repeated.','']
        Path(f'MAIN_EXPERIMENT_{n:02}_REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'completedPairs':len(pairs),'task14Turns':new_turns,'primaryDifference':artifact['meanPairedResolvedDifference'],'wallOverruns':len(overruns),'reportsWritten':len(reports)}))


if __name__=='__main__':main()
