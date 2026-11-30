"""Three-method integration around ach.pilot; no model activity without --live."""
import argparse
import copy
import json
from pathlib import Path
from memory import digest,Config
from ach import pilot
from ach.pilot_state import read,save,load,exclusive
from ach.workspace import PythonWorkspaceBroker
from .runtime import turn,load_checkpoint
from .qualification import qualify,classify,expected_tests,parsed_execution
from .diagnostics import record_exception

ROOT=pilot.ROOT
METHODS=('B4-v02','M1-v02','M1-v03')
MEMORY={'total_memory_bytes':12000,'max_event_memory_bytes':3500,'max_record_bytes':2400,
        'max_records_per_event':3,'record_scale_bytes':1024,'reference_cap_bytes':12000,
        'query_char_cap':1024,'k1':1.2,'b':.75,'auto_threshold':.20,'version':'ach-v0.2'}
SETTINGS={'model':'gpt-6.2-sol','effort':'medium','serviceTier':'default','wallSeconds':900,
          'successorCodingCalls':50,'successorRetrievalCalls':5,'predecessorBarrier':8,
          'predecessorTotalCallGuard':25,'reservePercent':20,'reserveWindowDurationMins':300}


def hashes():
    return pilot.code_hashes()|{p.relative_to(ROOT).as_posix():digest(p.read_bytes()) for p in [*sorted((ROOT/'ach_v03').glob('*.py')),*sorted((ROOT/'memory_v03').glob('*.py'))]}


def within(path):
    path=(ROOT/path).resolve()
    if not path.is_relative_to(ROOT):raise ValueError('Host path outside project')
    return path


def validate_template(plan):
    version=plan['version']
    included_only=version=='final-included-usage-v3'
    settings={**SETTINGS,'reservePercent':0} if included_only else SETTINGS
    if version not in ('final-three-methods-v1','final-partial-batch-v2','final-included-usage-v3') or plan['settings']!=settings or plan['memory']!=MEMORY:raise ValueError('Frozen profile differs from approved design')
    methods=tuple(plan.get('methods',METHODS))
    if included_only and methods!=METHODS:raise ValueError('All three methods required')
    if len(set(methods))!=len(methods) or not methods or not set(methods)<=set(METHODS):raise ValueError('Invalid method set')
    if plan['version']=='final-three-methods-v1' and (len(plan['entries'])!=6 or methods!=METHODS):raise ValueError('Historical six-method-permutation profile required')
    if not 1<=len(plan['entries'])<=6:raise ValueError('One to six prepared tasks required')
    orders=[tuple(e['order']) for e in plan['entries']]
    if len(set(orders))!=len(orders) or any(set(o)!=set(methods) or len(o)!=len(methods) for o in orders):raise ValueError('Predeclared unique method order required')


def freeze(template,target):
    validate_template(template)
    if target.exists():raise FileExistsError('Frozen plan already exists')
    from ach_v03.replay import INSTANCES
    excluded=set(INSTANCES)|{'django__django-11276','pydata__xarray-3305','astropy__astropy-13398','scikit-learn__scikit-learn-25747','matplotlib__matplotlib-22719','mwaskom__seaborn-3187','pytest-dev__pytest-5631','psf__requests-2931','psf__requests-6028','pytest-dev__pytest-5787'}
    files={};instances=set();destinations=set()
    for e in template['entries']:
        if not e.get('descriptor') or not e.get('qualification'):raise ValueError('Pending descriptors/qualification; template is not executable')
        descriptor=within(e['descriptor']);candidate=read(descriptor);instance=candidate['instance']
        if instance in excluded or instance in instances:raise ValueError('Development/duplicate candidate is not eligible for independent sample')
        instances.add(instance);destination=within(e['runDirectory'])
        if not destination.is_relative_to(ROOT/'pilot_artifacts/final03') or destination in destinations:raise ValueError('Fresh distinct final03 run directories required')
        if destination.exists():raise FileExistsError('Fresh task directory required')
        destinations.add(destination)
        qualification=within(e['qualification']);receipt=read(qualification)
        result=qualify(candidate,receipt,ROOT)
        if result['status']!='PASS':raise ValueError('Evaluator qualification blocked: '+instance)
        files.update(result['evidenceHashes'])
        for p in (descriptor,qualification,Path(candidate['privateInstancePath'])):
            files[p.relative_to(ROOT).as_posix()]=digest(p.read_bytes())
        for p,h in candidate.get('protocolFiles',{}).items():
            if digest(within(p).read_bytes())!=h:raise ValueError('Descriptor protocol changed')
            files[p]=h
    files['ACH_V03_DESIGN.md']=digest((ROOT/'ACH_V03_DESIGN.md').read_bytes())
    plan=copy.deepcopy(template);plan.update(codeHashes=hashes(),files=files)
    target.parent.mkdir(parents=True,exist_ok=True)
    with exclusive(target.parent):
        if target.exists():raise FileExistsError('Frozen plan already exists')
        save(target,{'plan':plan,'planHash':digest(plan)})
    return plan


def verify(plan):
    validate_template(plan)
    if hashes()!=plan['codeHashes']:raise ValueError('Frozen controller changed')
    for name,value in plan['files'].items():
        if digest(within(name).read_bytes())!=value:raise ValueError('Frozen evidence changed: '+name)


def prepare_task(entry,plan):
    directory=within(entry['runDirectory']);candidate=read(within(entry['descriptor']))
    schemas=PythonWorkspaceBroker.__new__(PythonWorkspaceBroker);schemas.localized=True
    config={'version':plan['version'],'profile':'main01','checkpointId':'final03-'+candidate['instance'],
            'instance':candidate['instance'],'localizedEditing':True,'maxTurnStarts':1+len(entry['order']),'candidate':candidate,
            'branchOrder':entry['order'],'memory':plan['memory'],'codeHashes':plan['codeHashes'],
            'toolSchemas':schemas.schemas(),'commonConstraints':['Use only assigned scoped tools','Preserve protected tests/config/build assets','No external network, other workspaces, background agents or shell tools'],
            'planHash':digest(plan),**plan['settings']}
    if (directory/'config.json').exists():
        saved,state=load(directory)
        if saved!=config:raise ValueError('Immutable task configuration mismatch')
        return directory,config,state
    directory.mkdir(parents=True,exist_ok=True)
    if any(directory.iterdir()):raise FileExistsError('Fresh run directory required')
    state={'configHash':digest(config),'status':'PREPARED','turnStarts':0,'acceptedTurnStarts':0,
           'stages':{s:{'status':'pending','turnAttempted':False} for s in ('predecessor',*entry['order'])}}
    save(directory/'config.json',config);save(directory/'state.json',state)
    return directory,config,state


def evaluate(directory,config,stage,result):
    official=pilot.evaluate(directory,config,stage,result)
    raw_path=directory/'evaluation'/stage/'result.json';raw=read(raw_path)
    output=ROOT/'logs/evaluation'/('pilot01-'+directory.name+'-'+stage)/'trusted-patch'/config['instance']/'test_output.txt'
    candidate=config['candidate']
    qualification=classify(raw,output.read_text(encoding='utf8',errors='replace'),config['instance'],expected_tests(candidate),parsed_execution(candidate,output))
    save(directory/'evaluation'/stage/'qualification.json',qualification)
    return {**official,'executionQualification':qualification,'analysisResolved':official['resolved'] if qualification['status']=='PASS' else None}


def eligible(result,evaluation,checkpoint):
    return (result.get('quiescent') is True and (result.get('terminalStatus')=='completed' or result.get('stopReason')=='predecessor_barrier')
            and pilot.substantive_typed(checkpoint.store) and evaluation.get('resolved') is False
            and evaluation.get('infraFailure') is False and not result['infrastructureFailures']
            and evaluation['executionQualification']['status']=='PASS')


def local_gate(config):
    import importlib.metadata
    from lifecycle_broker import docker
    pin=json.loads(importlib.metadata.distribution('swebench').read_text('direct_url.json'))
    if pin['vcs_info']['commit_id']!=config['candidate']['evaluatorCommit']:raise ValueError('Evaluator pin changed')
    for image in (config['candidate']['runtime']['image_id'],config['candidate']['evaluatorImage']):docker('image','inspect',image)


def run_task(directory,config,state,*,live=False,max_new_turns=0):
    if not live:return state
    if state['status'] in ('COMPLETE','INELIGIBLE_CHECKPOINT','FAILED','EVALUATION_BLOCKED','INCOMPLETE_ATTEMPT'):return state
    before=state['turnStarts']
    with exclusive(directory):
        local_gate(config)
        for stage in ('predecessor',*config['branchOrder']):
            entry=state['stages'][stage]
            if entry['status']=='evaluated':continue
            if entry['turnAttempted']:
                state['status']='INCOMPLETE_ATTEMPT';break
            if state['turnStarts']-before>=max_new_turns:
                state['status']='PENDING_TURN_BUDGET';break
            if stage!='predecessor' and state['stages']['predecessor'].get('checkpointEligible') is not True:
                state['status']='FAILED';break
            checkpoint=load_checkpoint(directory,config,state) if stage!='predecessor' else None
            try:result,frozen=turn(directory,config,state,stage,checkpoint)
            except KeyboardInterrupt:
                state['status']='INCOMPLETE_ATTEMPT' if entry['turnAttempted'] else 'PREPARED'
                save(directory/'state.json',state);raise
            if result['status']!='stopped_and_quiescent':
                state['status']='QUOTA_STOP' if result['status']=='resource_stop' or not entry['turnAttempted'] and not any(p.get('status')=='PASS' for p in result.get('preflights',[])) else 'FAILED';break
            try:evaluation=evaluate(directory,config,stage,result)
            except Exception as exc:
                record_exception(directory,'evaluation',exc)
                entry['evaluationError']=type(exc).__name__;state['status']='FAILED';break
            entry.update(status='evaluated',evaluation=evaluation,resultPath=result['attemptDirectory']+'/result.json')
            if stage=='predecessor':
                entry['checkpointEligible']=eligible(result,evaluation,frozen)
                entry['checkpointStoreAddress']=frozen.store.address
                entry['eligibilityReasons']=[r for r,bad in (('resolved_checkpoint',evaluation['resolved']),('unqualified_evaluation',evaluation['executionQualification']['status']!='PASS'),('uninformative_trace',not pilot.substantive_typed(frozen.store)),('invalid_stop',result.get('terminalStatus')!='completed' and result.get('stopReason')!='predecessor_barrier')) if bad]
                if not entry['checkpointEligible']:state['status']='INELIGIBLE_CHECKPOINT';break
            if evaluation['executionQualification']['status']!='PASS':state['status']='EVALUATION_BLOCKED';break
            save(directory/'state.json',state)
        else:state['status']='COMPLETE'
        save(directory/'state.json',state)
    pilot.summarize(directory,state)
    return state


def batch(plan,directory,*,live=False,max_new_turns=0):
    verify(plan);remaining=max_new_turns;rows=[]
    directory.mkdir(parents=True,exist_ok=True)
    # All tasks are represented, including an unstarted tail after quota stop.
    for entry in plan['entries']:
        target,config,state=prepare_task(entry,plan)
        rows.append({'instance':config['instance'],'runDirectory':entry['runDirectory'],'status':state['status'],'turnStarts':state['turnStarts']})
    with exclusive(directory):
        for row,entry in zip(rows,plan['entries']):
            target,config,state=prepare_task(entry,plan);before=state['turnStarts']
            try:
                state=run_task(target,config,state,live=live,max_new_turns=remaining)
            except KeyboardInterrupt:
                state=read(target/'state.json');row.update(status='OPERATOR_STOP',turnStarts=state['turnStarts'])
                save(directory/'results.json',{'entries':rows,'remainingInvocationTurns':remaining-(state['turnStarts']-before),'operatorStopped':True});raise
            except Exception as exc:
                record_exception(target,'controller',exc)
                state=read(target/'state.json');state['status']='FAILED';state['failureType']=type(exc).__name__;save(target/'state.json',state)
            used=state['turnStarts']-before;remaining-=used
            row.update(status=state['status'],turnStarts=state['turnStarts'],acceptedTurnStarts=state.get('acceptedTurnStarts',0),newConsumedAttempts=used,stages=state['stages'])
            save(directory/('results.json' if live else 'inspection.json'),{'planHash':digest(plan),'live':live,'entries':rows,'remainingInvocationTurns':remaining})
            if live and (state['status']=='QUOTA_STOP' or remaining<=0):break
            if live and plan['version']=='final-included-usage-v3':
                predecessor=state['stages']['predecessor']
                if state['status'] in ('FAILED','EVALUATION_BLOCKED','INCOMPLETE_ATTEMPT') or (
                    state['status']=='INELIGIBLE_CHECKPOINT' and
                    'unqualified_evaluation' in predecessor.get('eligibilityReasons',[])
                ):break
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,default=Path('final_study/FINAL_SERIES_TEMPLATE.json'))
    parser.add_argument('--freeze-to',type=Path);parser.add_argument('--live',action='store_true')
    parser.add_argument('--max-new-turns',type=int,default=0);args=parser.parse_args()
    if args.live and (args.freeze_to or not 1<=args.max_new_turns<=24):parser.error('Separate frozen plan and explicit turn cap 1..24 required')
    data=read(args.plan)
    if args.freeze_to:
        freeze(data,within(args.freeze_to));print('FROZEN; no model turns');return
    if 'plan' not in data:
        validate_template(data);print('TEMPLATE_ONLY: descriptors and qualification evidence pending; no model turns');return
    if digest(data['plan'])!=data['planHash']:raise ValueError('Frozen plan checksum mismatch')
    rows=batch(data['plan'],args.plan.resolve().parent,live=args.live,max_new_turns=args.max_new_turns)
    print(json.dumps([{'instance':r['instance'],'status':r['status']} for r in rows]))


if __name__=='__main__':main()
