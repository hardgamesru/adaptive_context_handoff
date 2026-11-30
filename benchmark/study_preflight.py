"""One selected candidate's trusted offline evaluator gate; no model calls.

Uses existing pinned evaluator and wheelhouse. No selection using gold outcomes,
no automatic pull/retry. Outputs must be fresh, descriptors remain private.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import pyarrow.parquet as pq


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--instance',required=True);a=p.parse_args()
    root=Path('study_preparation/dataset');meta=next(x for x in json.loads((root/'first-three-images.json').read_text()) if x['instance']==a.instance)
    target=root/a.instance;private=target/'private';private.mkdir(exist_ok=True)
    if (private/'instance.json').exists():raise FileExistsError('No preflight overwrite')
    row=next(r for r in pq.read_table('benchmark/preflight/psf__requests-2931/private/pinned.parquet').to_pylist() if r['instance_id']==a.instance)
    (private/'instance.json').write_text(json.dumps([row],indent=2),encoding='utf-8')
    subprocess.run(['docker','image','inspect',meta['image']],check=True,stdout=subprocess.DEVNULL)
    build=target/'build';build.mkdir();shutil.copytree('stabilization/task09/wheelhouse',build/'wheelhouse')
    (build/'Dockerfile').write_text('FROM '+meta['image']+'\nCOPY wheelhouse /opt/ach-wheelhouse\nENV PIP_NO_INDEX=1 PIP_FIND_LINKS=/opt/ach-wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_RETRIES=0\n',encoding='utf-8')
    tag='ach-study-'+a.instance.replace('__','-').lower()+':offline'
    with (target/'build.log').open('wb') as stream:subprocess.run(['docker','build','--network=none','--pull=false','-t',tag,str(build)],check=True,stdout=stream,stderr=subprocess.STDOUT,timeout=120)
    image=subprocess.run(['docker','image','inspect',tag,'--format','{{.Id}}'],check=True,capture_output=True,text=True).stdout.strip()
    results={'instance':a.instance,'baseImage':meta['image'],'evaluatorImage':image,'modelTurns':0,'evaluations':{}}
    for mode in ('base','gold'):
        out=private/(mode+'-result.json')
        cmd=['benchmark/.venv/Scripts/python.exe','-X','utf8','-m','benchmark.evaluate_reference','--instance',str(private/'instance.json'),
            '--image',image,'--mode',mode,'--run-id','task12-'+a.instance+'-'+mode,'--output',str(out)]
        with (private/(mode+'-controller.log')).open('wb') as stream:subprocess.run(cmd,check=True,stdout=stream,stderr=subprocess.STDOUT,timeout=180)
        d=json.loads(out.read_text());report=d['officialResult'][1][a.instance] if d.get('officialResult') else None
        results['evaluations'][mode]={'official':report,'wallSeconds':d['wallSeconds']}
        (target/'evaluator-gate.json').write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8')
        print(a.instance,mode,'resolved',report.get('resolved') if report else None,flush=True)


if __name__=='__main__':main()
