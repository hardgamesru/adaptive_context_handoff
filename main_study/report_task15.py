"""Task15 blocked-preparation report: existing artifacts only, no live calls."""
import json
from pathlib import Path
from memory import digest
from ach.pilot import code_hashes


def main():
    out=Path('main_study/task15');authorization=json.loads((out/'authorization.json').read_text())
    assert code_hashes()==authorization['codeHashes']
    assert digest(Path('MAIN_STUDY_PROTOCOL.md').read_bytes())==authorization['protocolHash']
    assert digest(Path('MAIN_STUDY_CONFIG.json').read_bytes())==authorization['configHash']
    previous=Path('MAIN_RESULTS.json').read_bytes();backup=out/'MAIN_RESULTS.before.json'
    if backup.exists():raise FileExistsError('Task15 reporting already performed')
    backup.write_bytes(previous);results=json.loads(previous)
    record={'task':'Task15','status':'BLOCKED_PREPARATION','actualAcceptedTurns':0,'consumedAttempts':0,
        'maximumNewTurns':6,'stopReason':'Django safe source export rejected unsupported archive link/type/size',
        'quotaChecked':False,'largeImageLayersDownloaded':False,'frozenCodeAndProtocolVerified':True}
    (out/'stop.json').write_text(json.dumps(record,indent=2)+'\n')
    cfg=json.loads(Path('MAIN_STUDY_CONFIG.json').read_text())
    for index,status in ((3,'BLOCKED_SOURCE_EXPORT'),(4,'NOT TESTED — STOPPED AT PRIOR BLOCKER')):
        e=results['entries'][index];row=cfg['candidates'][index]
        assert e['actualAcceptedTurns']==0 and not e['stages']
        e.update(status=status,preparationStatus=status,executionStatus='NOT STARTED',
            modelTurns=0,consumedAttempts=0,completeEligiblePair=False,pairedResolvedDifference=None,
            controllerTimeFraction=None,sourceExport='FAIL' if index==3 else 'NOT TESTED',
            officialBaseGate='NOT TESTED',officialGoldGate='NOT TESTED',publicBrokerGate='NOT TESTED')
        e['preparationEvidence']='main_study/task15/'+row['instance_id']+'/image-metadata.json'
        e['blocker']='Safe exporter: Unsupported link/type/size' if index==3 else 'Not attempted after preceding compatibility blocker, as instructed'
    shares=[]
    for e in results['entries']:
        for name,stage in e.get('stages',{}).items():
            m=stage.get('metrics') or {};wall=m.get('wallSeconds');overhead=m.get('controllerLatencySeconds')
            fraction=overhead/wall if isinstance(wall,(int,float)) and wall>0 and isinstance(overhead,(int,float)) else None
            stage['controllerHandleOverheadFractionOfWall']=fraction
            shares.append({'instance':e['instance'],'stage':name,'controllerOverheadSeconds':overhead,'wallSeconds':wall,'fraction':fraction})
    results['task15']=record;results['task15AcceptedTurns']=0
    results['controllerShareDefinition']='Recorded controllerLatencySeconds / recorded wallSeconds; handle/transport overhead, not CPU share; missing values null'
    results['controllerTimeObservations']=shares
    Path('MAIN_RESULTS.json').write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8')
    for index in (3,4):
        row=cfg['candidates'][index];number=index+1;e=results['entries'][index]
        lines=[f'# Main experiment {number:02}: {row["instance_id"]}','',
            f'2026-11-26. **{e["status"]}**. Actual model turns: **0**; consumed attempts: **0**. No predecessor, checkpoint or successors exist; outcomes/usage/time are unknown, not zero.',
            '', 'Frozen setup: ACH v0.2, gpt-6-luna low/default, predecessor eight functional actions or natural completion, original successor/memory/time limits and grading. Windows whoami fix retained; no core/runtime/broker/tool/protocol changes in Task15.',
            '', 'Preassigned branch order: '+' → '.join(row['branchOrder'])+'.',
            '', '## Actual preparation', '',
            'Pinned linux/amd64 Docker manifest and compressed layer sizes were obtained from original registry via the previously verified process-local VPN proxy. No image layers were downloaded. Manifest metadata is saved before any model outcomes.',
            '', e['blocker']+'.',
            '', 'Django source exporter failed with `ValueError: Unsupported link/type/size` during archive validation, before creating the output tree. This error covers unsupported entry types/links or entries over the existing 5 MB cap. The specific member is not emitted by the current exporter; no more precise cause is claimed. No limits were relaxed and no prolonged diagnosis or automatic retry was performed.' if index==3 else 'Only image metadata was acquired. Source, coding image, base/gold evaluator and public tests were not attempted after the Django blocker. Pylint is not declared incompatible or excluded.',
            '', 'Official base/gold gates: **NOT TESTED**. Coding/public-broker isolation gates: **NOT TESTED**. Authentication/quota preflight: **NOT TESTED** because no turn was eligible to start. No claims of compatibility, model failure or scientific efficacy are made.',
            '', '## Accounting and limitations','',
            'The candidate remains in the frozen ordered list with blocked/pending status; no replacement task or outcome-based selection. Task15 stops here under the owner instruction to stop at a blocker. Neither missing branch is scored unresolved or zero-cost; no pair enters the primary denominator.',
            '', 'Prior observations are preserved in MAIN_RESULTS.json: actual wall times exceeded nominal 300 s in three completed successor stages. No timing changes were made. Controller fraction is defined as recorded controllerLatencySeconds / wallSeconds, not CPU utilization; missing measurements remain null. Current unrun task has no wall-limit or controller-time measurement.',
            '', '[Aggregate](MAIN_RESULTS.json). [Stop receipt](main_study/task15/stop.json). '+f'[Image metadata](main_study/task15/{row["instance_id"]}/image-metadata.json).',
            '', 'Completed experiments 01–03 and their original reports/journals were not rerun or modified. Seven candidate tasks remain without actual model outcomes. Further preparation/execution requires resolving this recorded compatibility blocker in a separately authorized step.','']
        Path(f'MAIN_EXPERIMENT_{number:02}_REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'status':record['status'],'newTurns':0,'completedPairs':results['completedEligiblePairs'],'reports':[4,5],'controllerSharesAdded':len(shares)}))


if __name__=='__main__':main()
