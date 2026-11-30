"""Run five base-public Requests tests with no external network fixture.

Selected from base Makefile/test_requests.py, independently of private F2P/P2P.
Owner preparation only; this is not yet an ACH agent tool adapter.
"""
import argparse
import json
from pathlib import Path
import time
from .evaluate_reference import IMAGE

TESTS=('test_basic_building','test_invalid_url','test_params_are_added_before_fragment',
       'test_params_original_order_is_preserved_by_default','test_params_bytes_are_encoded')
ARGV=('/opt/miniconda3/envs/testbed/bin/python','-m','pytest','-rA','-p','no:cacheprovider',
      *('test_requests.py::TestRequests::'+t for t in TESTS))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if args.output.exists():raise FileExistsError(args.output)
    import docker
    client=docker.from_env();client.images.get(IMAGE)
    c=client.containers.create(IMAGE,command=list(ARGV),working_dir='/testbed',
        volumes={str(args.workspace.resolve()):{'bind':'/testbed','mode':'ro'}},
        user='65534:65534',read_only=True,network_mode='none',cap_drop=['ALL'],
        security_opt=['no-new-privileges'],mem_limit='1g',pids_limit=64,nano_cpus=1_000_000_000,
        tmpfs={'/tmp':'rw,noexec,nosuid,nodev,size=64m'},
        environment={'HOME':'/tmp','PYTHONDONTWRITEBYTECODE':'1','PYTHONPATH':'/testbed'})
    start=time.monotonic()
    try:
        c.start()
        try: status=c.wait(timeout=60);timeout=False
        except Exception:
            c.kill();status={'StatusCode':None};timeout=True
        output=c.logs().decode('utf-8','replace')
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps({'argv':ARGV,'exitCode':status['StatusCode'],
            'timedOut':timeout,'output':output[:65536],'truncated':len(output)>65536,
            'wallSeconds':round(time.monotonic()-start,3),'image':IMAGE,
            'hostConfig':{k:c.attrs['HostConfig'][k] for k in ('NetworkMode','CapDrop','SecurityOpt','ReadonlyRootfs','Memory')},
            'mounts':[{'destination':m['Destination'],'readOnly':not m['RW']} for m in c.attrs['Mounts']]},indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'exitCode':status['StatusCode'],'timedOut':timeout}))
    finally:c.remove(force=True)


if __name__=='__main__':main()
