"""Collect Task15 saved execution artifacts; never runs models or evaluators."""
import json
from pathlib import Path
from memory import digest
from ach.pilot import code_hashes
from main_study.collect_results import counts


def load(p):return json.loads(Path(p).read_text())


def main():
    cfg=load('MAIN_STUDY_CONFIG.json');results=load('MAIN_RESULTS.json');a=load('main_study/task15/authorization.json')
    assert code_hashes()==a['codeHashes'] and digest(Path('MAIN_STUDY_PROTOCOL.md').read_bytes())==a['protocolHash']
    for i in (3,4):
        row=cfg['candidates'][i];number=i+1;directory=Path('pilot_artifacts')/f'main{number:02}-{row["instance_id"]}';out=Path('main_study/task15')/row['instance_id']
        entry={'order':number,'instance':row['instance_id'],'branchOrder':row['branchOrder'],'status':'NOT STARTED','actualAcceptedTurns':0,'consumedAttempts':0,'completeEligiblePair':False,'pairedResolvedDifference':None,'stages':{}}
        state=load(directory/'state.json') if (directory/'state.json').exists() else None
        if state:
            c=load(directory/'config.json');assert c['codeHashes']==code_hashes() and c['memory']==cfg['memory']
            entry.update(status=state['status'],actualAcceptedTurns=state['acceptedTurnStarts'],consumedAttempts=state['turnStarts'],runDirectory=directory.as_posix(),configHash=digest(c),checkpointEligible=state['stages']['predecessor'].get('checkpointEligible'),eligibilityReasons=state['stages']['predecessor'].get('eligibilityReasons'))
            for name,e in state['stages'].items():
                p=directory/e['lastAttempt']/'result.json' if e.get('lastAttempt') else None;m=load(p) if p and p.exists() else None;ev=e.get('evaluation') or {}
                metrics={k:m.get(k) for k in ('terminalStatus','stopReason','quiescent','wallSeconds','completedCodingActions','functionalCodingActions','retrievalCalls','autoRetrievalEvents','autoDeliveries','memoryBytes','initialMemoryReceipt','tokenMetrics','usageCompleteness','repeatedReads','repeatedTestStates','controllerLatencySeconds','toolExecutionSeconds','staleEvidenceRecordsAttempted','staleEvidenceRecordsConfirmed','infrastructureFailures','preflights','reason','rpcCode')} if m else None
                w=m.get('wallSeconds') if m else None;h=m.get('controllerLatencySeconds') if m else None;fraction=h/w if w and h is not None else None
                entry['stages'][name]={'status':e['status'],'turnAttempted':e['turnAttempted'],'resolved':ev.get('resolved'),'officialInfraFailure':ev.get('infraFailure'),'grading':counts(ev),'metrics':metrics,'resultPath':p.as_posix() if p else None,'controllerHandleOverheadFractionOfWall':fraction,'wallOverrunObserved':bool(w and w>c['wallSeconds'])}
            pair=entry['checkpointEligible'] is True and all(entry['stages'][p]['status']=='evaluated' and entry['stages'][p]['officialInfraFailure'] is False and not (entry['stages'][p]['metrics'] or {}).get('infrastructureFailures') for p in ('B4','M1'))
            entry['completeEligiblePair']=pair
            if pair:entry['pairedResolvedDifference']=int(entry['stages']['M1']['resolved'])-int(entry['stages']['B4']['resolved'])
        gate=out/('gate-reference-deps.json' if (out/'gate-reference-deps.json').exists() else 'gate.json')
        entry['compatibilityGatePath']=gate.as_posix();entry['descriptorPath']=(out/'descriptor.json').as_posix()
        results['entries'][i]=entry
        lines=[f'# Main experiment {number:02}: {entry["instance"]}','',f'Actual status: **{entry["status"]}**; accepted/consumed turns: **{entry["actualAcceptedTurns"]}/{entry["consumedAttempts"]}**. Preassigned order: '+ ' → '.join(entry['branchOrder'])+'.','',
            'ACH v0.2, model gpt-6-luna low/default, checkpoint rule, limits, tools, ranking and evaluation semantics unchanged. Main code hashes match Task15 authorization. No earlier experiment repeated. Historical blocked preparation reports are retained under main_study/task15/source-fix/.','',
            'Preparation repairs were owner-only: verified docs-image symlink placeholders instead of native links (Django), exact Git blob/tree construction for Windows export, Python3.6-compatible coding wheels and UTF-8 locale. Pylint reference-declared appdirs wheel was supplied only to the independent evaluator offline resolver; not preinstalled in the coding image or revealed to the agent. Original unsuccessful gates remain preserved.','',
            f'[Official base/gold gate]({gate.as_posix()}); base unresolved, gold resolved in the final recorded gate. Tests and gold patches unchanged; separate coding/evaluation images, readonly/nonroot/no-network public runner retained.','',
            '| Stage | Status / stop | Resolved | F2P | P2P | Official infra | Wall s | Controller fraction |','|---|---|---|---|---|---|---:|---:|']
        for name in ('predecessor',*entry['branchOrder']):
            s=entry['stages'].get(name,{});m=s.get('metrics') or {};g=s.get('grading',{})
            def f(k):
                v=g.get(k);return f"{v['passed']}/{v['total']}" if v else 'unknown'
            fraction=s.get('controllerHandleOverheadFractionOfWall');share=f'{fraction:.3%}' if fraction is not None else 'unknown'
            lines.append(f"| {name} | {s.get('status','pending')} / {m.get('stopReason','unknown')} | {s.get('resolved','unknown')} | {f('FAIL_TO_PASS')} | {f('PASS_TO_PASS')} | {s.get('officialInfraFailure','unknown')} | {m.get('wallSeconds','unknown')} | {share} |")
        lines+=['',f'Checkpoint eligible: {entry.get("checkpointEligible")}; reasons: {entry.get("eligibilityReasons")}. Complete eligible pair: {entry["completeEligiblePair"]}; paired resolved difference: {entry["pairedResolvedDifference"]}. Unknown outcomes are not zeros; ineligible/resolved checkpoints and incomplete pairs are separate. Zero-delivery pairs remain included.','',
            '| Method | Total/input/cached/output/reasoning | Usage | Auto events/deliveries | Memory attempted/confirmed/uncertain | Receipt |','|---|---|---|---|---|---|']
        for name in entry['branchOrder']:
            m=entry['stages'].get(name,{}).get('metrics') or {};t=m.get('tokenMetrics') or {};b=m.get('memoryBytes') or {}
            tokens='/'.join(str(t.get(k)) if t.get(k) is not None else 'unknown' for k in ('totalTokens','inputTokens','cachedInputTokens','outputTokens','reasoningOutputTokens'))
            lines.append(f"| {name} | {tokens} | {m.get('usageCompleteness','unknown')} | {m.get('autoRetrievalEvents','unknown')}/{m.get('autoDeliveries','unknown')} | {b.get('attempted','unknown')}/{b.get('confirmed','unknown')}/{b.get('uncertain','unknown')} | {m.get('initialMemoryReceipt','unknown')} |")
        lines+=['','Controller fraction = recorded controllerLatencySeconds / wallSeconds; it measures handle/transport overhead, not CPU utilization. All observed excesses above nominal 300 seconds are retained, not corrected or silently reclassified as official infrastructure failures. Excess time is not assumed to be only terminal-receipt latency.','',
            'Interrupted usage is partial; missing usage remains unknown. Cached is included in input, reasoning in output. Initial receipt uncertainty/reservations are preserved; receipt does not prove memory use. Fresh Plus/included-quota preflights are stored in each result; no post-run auth/quota reread was performed for reporting.','',
            f'[Aggregate](MAIN_RESULTS.json); [journal]({directory.as_posix()}/state.json); controller summary (when generated by a live CLI run). Raw metrics, functional/completed actions, repeated read/test proxies, stale exposure, quota preflights and result paths are in MAIN_RESULTS.json. No scientific superiority claim follows from this small sample.','']
        Path(f'MAIN_EXPERIMENT_{number:02}_REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    pairs=[e for e in results['entries'] if e.get('completeEligiblePair')];turns=sum(e['actualAcceptedTurns'] for e in results['entries'][3:5]);assert turns<=6
    results.update(task15AcceptedTurns=turns,actualAcceptedTurns=sum(e['actualAcceptedTurns'] for e in results['entries']),completedEligiblePairs=len(pairs),meanPairedResolvedDifference=sum(e['pairedResolvedDifference'] for e in pairs)/len(pairs) if pairs else None)
    results['task15']={'status':'COLLECTED_SAVED_EXECUTION','maximumNewTurns':6,'actualAcceptedTurns':turns,'sourceFixAuthorized':True,'algorithmAndControllerUnchanged':True}
    results['wallLimitObservations']=[{'instance':e['instance'],'stage':role,'nominalSeconds':300,'observedSeconds':(s.get('metrics') or {}).get('wallSeconds')} for e in results['entries'] for role,s in e.get('stages',{}).items() if s.get('wallOverrunObserved')]
    results['controllerTimeObservations']=[{'instance':e['instance'],'stage':role,'controllerOverheadSeconds':(s.get('metrics') or {}).get('controllerLatencySeconds'),'wallSeconds':(s.get('metrics') or {}).get('wallSeconds'),'fraction':s.get('controllerHandleOverheadFractionOfWall')} for e in results['entries'] for role,s in e.get('stages',{}).items()]
    Path('MAIN_RESULTS.json').write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8');print(json.dumps({'task15Turns':turns,'completePairs':len(pairs)}))


if __name__=='__main__':main()
