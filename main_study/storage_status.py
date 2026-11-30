"""Quick read-only disk status. No pruning, recursive scan, shutdown or compaction."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess


def inspect(paths,*,docker=False):
    rows=[]
    for path in paths:
        try:
            u=shutil.disk_usage(path);rows.append({'path':str(path),'freeGiB':round(u.free/2**30,2),'totalGiB':round(u.total/2**30,2)})
        except OSError:rows.append({'path':str(path),'freeGiB':None,'totalGiB':None})
    local=os.environ.get('LOCALAPPDATA');vhd=Path(local)/'Docker/wsl/disk/docker_data.vhdx' if local else None
    try:length=vhd.stat().st_size if vhd else None
    except OSError:length=None
    result={'disks':rows,'dockerVhdxFileLengthGiB':round(length/2**30,2) if length is not None else None,
        'vhdxNote':'File length is not a measurement of physically allocated sparse blocks; nothing deleted',
        'dockerSystemDf':None,'dockerProbeStatus':'NOT REQUESTED'}
    if docker:
        try:
            p=subprocess.run(['docker','system','df'],capture_output=True,timeout=10)
            result['dockerProbeStatus']='PASS' if p.returncode==0 else 'FAILED'
            if not p.returncode:result['dockerSystemDf']=p.stdout.decode('utf-8',errors='replace')
        except (OSError,subprocess.TimeoutExpired):result['dockerProbeStatus']='UNAVAILABLE OR TIMEOUT'
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--docker',action='store_true');p.add_argument('--json',action='store_true');p.add_argument('--path',action='append');a=p.parse_args()
    result=inspect(a.path or ['C:/','D:/'],docker=a.docker)
    if a.json:print(json.dumps(result,indent=2));return
    for d in result['disks']:print(d['path'],'free GiB:',d['freeGiB'],'/',d['totalGiB'])
    print('Docker VHDX file length GiB:',result['dockerVhdxFileLengthGiB'])
    if result['dockerSystemDf']:print(result['dockerSystemDf'])
    print('Read-only. No cleanup or recursive Temp scan performed.')


if __name__=='__main__':main()
