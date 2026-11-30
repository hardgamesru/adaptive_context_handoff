"""Private, trusted base/gold preflight using pinned official grading.

No model calls. Never use this owner-only wrapper as an agent tool. Container
creation tightens upstream defaults; official patches, test scripts and grading
remain untouched. Refuses image pulls and historical run-directory reuse.
"""
import argparse
import json
from pathlib import Path
import time

IMAGE='swebench/sweb.eval.x86_64.psf_1776_requests-2931@sha256:852d3d1ddb3c859675e5bb7d9269cb27c1bf8a6e95965108ad8a38b3495fc1d0'


class WirePath(type(Path())):
    """Linux-bound patch/script transport: explicit UTF-8/LF on Windows."""
    def write_text(self, data, encoding='utf-8', errors=None, newline='\n'):
        return super().write_text(data, encoding=encoding, errors=errors, newline=newline)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance',type=Path,required=True)
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--mode',choices=('base','gold','patch'),required=True)
    parser.add_argument('--patch',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--image',default=IMAGE)
    args=parser.parse_args()
    if (args.mode=='patch') != (args.patch is not None):raise ValueError('Explicit cumulative patch required for patch evaluation only')
    if args.output.exists() or (Path('logs/evaluation')/args.run_id).exists():
        raise FileExistsError('No evaluator result reuse/overwrite')
    import docker
    from swebench.harness.utils import make_test_spec
    from swebench.harness.run_evaluation import run_instance
    import swebench.harness.run_evaluation as official
    row,=json.loads(args.instance.read_text(encoding='utf-8'))
    image=args.image
    import re
    if not (re.fullmatch(r'swebench/[a-zA-Z0-9_.-]+@sha256:[0-9a-f]{64}',image) or re.fullmatch(r'sha256:[0-9a-f]{64}',image)):
        raise ValueError('Explicit official image digest required')
    real=docker.from_env()
    real.images.get(image)  # Fail closed: explicit prior acquisition required.
    evidence=[]
    class Containers:
        def get(self,*a,**kw):return real.containers.get(*a,**kw)
        def create(self,*a,**kw):
            if kw.get('image')!=image:raise ValueError('Image substitution')
            kw.update(cap_add=[],cap_drop=['ALL'],security_opt=['no-new-privileges'],
                      network_mode='none',mem_limit='4g',pids_limit=128,nano_cpus=2_000_000_000)
            c=real.containers.create(*a,**kw)
            h=c.attrs['HostConfig']
            if c.attrs['Mounts'] or h['Privileged'] or h['NetworkMode']!='none' or h['CapAdd']:
                c.remove(force=True);raise ValueError('Unsafe evaluator topology')
            evidence.append({'network':h['NetworkMode'],'capDrop':h['CapDrop'],
                'capAdd':h['CapAdd'],'mounts':c.attrs['Mounts'],'memoryBytes':h['Memory'],
                'pidsLimit':h['PidsLimit'],'readOnlyRootfs':h['ReadonlyRootfs']})
            return c
    class Images:
        def get(self,*a,**kw):return real.images.get(*a,**kw)
        def pull(self,*a,**kw):raise PermissionError('Automatic pull denied')
    class Client:
        containers=Containers()
        images=Images()
    spec=make_test_spec(row)
    spec.image=image
    patch=args.patch.read_text(encoding='utf-8') if args.mode=='patch' else row['patch'] if args.mode=='gold' else ''
    pred={'instance_id':row['instance_id'],'model_name_or_path':'trusted-'+args.mode,'model_patch':patch}
    start=time.monotonic()
    # Only the two Linux-bound artifacts constructed through this module's Path
    # use explicit encoding/newlines. No patch/test/grading semantics are changed.
    original=official.Path
    official.Path=WirePath
    try:
        result=run_instance(spec,pred,Client(),args.run_id,timeout=120,skip_patch=not patch)
    finally:
        official.Path=original
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({'mode':args.mode,'wallSeconds':round(time.monotonic()-start,3),
        'officialResult':result,'containerSafety':evidence,'modelTurns':0,
        'deviations':['pinned image digest','network none','SYS_ADMIN removed; cap drop ALL',
                      'no-new-privileges','4GiB RAM/2 CPU/128 pids','base uses official skip_patch entrypoint',
                      'Windows transport: UTF-8/LF for official patch.diff and eval.sh']},indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'mode':args.mode,'resultAvailable':result is not None}))


if __name__=='__main__':main()
