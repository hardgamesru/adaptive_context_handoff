"""Host-only qualification. Preserve official grading; fail closed on collection."""
import json
from pathlib import Path
from memory import digest


def expected_tests(candidate):
    path=Path(candidate['privateInstancePath'])
    if digest(path.read_bytes())!=candidate['privateInstanceHash']:raise ValueError('Private descriptor changed')
    row,=json.loads(path.read_text(encoding='utf8'))
    return {key:json.loads(row[key]) if isinstance(row[key],str) else row[key] for key in ('FAIL_TO_PASS','PASS_TO_PASS')}


def parsed_execution(candidate,output_path):
    import importlib.metadata
    pin=json.loads(importlib.metadata.distribution('swebench').read_text('direct_url.json'))
    if pin['vcs_info']['commit_id']!=candidate['evaluatorCommit']:raise ValueError('Evaluator pin changed')
    from swebench.harness.utils import make_test_spec
    from swebench.harness.grading import get_logs_eval,_resolve_case
    row,=json.loads(Path(candidate['privateInstancePath']).read_text(encoding='utf8'))
    status,found=get_logs_eval(make_test_spec(row),str(output_path))
    return {case:status[_resolve_case(case,status)] for ids in expected_tests(candidate).values() for case in ids if found and _resolve_case(case,status) is not None}


def classify(data,output,instance,expected,observed_tests=None):
    official=data.get('officialResult')
    if not official:return {'status':'BLOCKED','classification':'official_infrastructure_failure','officialResult':official}
    report=official[1][instance]
    problems=[]
    if not any(expected.values()):problems.append('expected_targets_unknown')
    if observed_tests is None:problems.append('parser_evidence_unknown')
    if report.get('infra_failure') is not False:problems.append('official_infrastructure_failure_or_unknown')
    tests=report.get('tests_status') or {}
    for group,ids in expected.items():
        observed=tests.get(group,{})
        if not set(ids)<=set(observed.get('success',[]))|set(observed.get('failure',[])):problems.append('target_execution_unknown:'+group)
        if observed_tests is not None and not set(ids)<=set(observed_tests):problems.append('target_not_observed:'+group)
    return {'status':'PASS' if not problems else 'BLOCKED','classification':'qualified_test_execution' if not problems else 'unqualified_execution',
            'reasons':problems,'officialResult':official,'officialResolved':report.get('resolved'),'officialInfraFailure':report.get('infra_failure')}


def qualify(candidate,receipt,root):
    """Receipt is host evidence pinned with the descriptor before any model turn."""
    environment=receipt['environment']
    for key in ('evaluatorImage','evaluatorCommit','privateInstanceHash'):
        if environment.get(key)!=candidate[key]:raise ValueError('Qualification environment mismatch: '+key)
    if environment.get('codingRuntimeHash')!=digest(candidate['runtime']):raise ValueError('Coding environment mismatch')
    if environment.get('packagingLockHash')!=candidate.get('packagingLockHash'):raise ValueError('Packaging lock mismatch')
    expected=expected_tests(candidate);results={};hashes={}
    for mode in ('base','gold'):
        values=[]
        for name in ('result','output'):
            item=receipt[mode][name];path=(root/item['path']).resolve()
            if not path.is_relative_to(root.resolve()) or digest(path.read_bytes())!=item['sha256']:raise ValueError('Qualification evidence changed')
            hashes[path.relative_to(root.resolve()).as_posix()]=item['sha256']
            values.append(path)
        data=json.loads(values[0].read_text(encoding='utf8'))
        if data.get('mode')!=mode:raise ValueError('Wrong evaluator mode')
        safety=data.get('containerSafety') or []
        if not safety or any(s.get('network')!='none' or s.get('mounts') or s.get('capAdd') for s in safety):raise ValueError('Missing isolation evidence')
        results[mode]=classify(data,values[1].read_text(encoding='utf8',errors='replace'),candidate['instance'],expected,parsed_execution(candidate,values[1]))
    if results['gold'].get('officialResolved') is not True:results['gold']['status']='BLOCKED'
    if results['base'].get('officialResolved') is not False:results['base']['status']='BLOCKED'
    p2p=(results['base'].get('officialResult') or [None,{}])[1].get(candidate['instance'],{}).get('tests_status',{}).get('PASS_TO_PASS',{})
    if set(p2p.get('success',[]))!=set(expected['PASS_TO_PASS']):results['base']['status']='BLOCKED'
    return {'status':'PASS' if all(v['status']=='PASS' for v in results.values()) else 'BLOCKED','checks':results,'evidenceHashes':hashes}
