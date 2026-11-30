"""Clean coding copy plus protected setuptools-scm build metadata, no gold assets."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess


def prepare(base, source, output, evidence, *, expected_base='cb828ebe70b4fa35cd5f9a7ee024272237eab351', build_version='5.0.0'):
    if output.exists() or evidence.exists():raise FileExistsError('Fresh coding copy required')
    manifest=json.loads(source.read_text(encoding='utf-8'))
    if not re.fullmatch('[0-9a-f]{40}',expected_base) or manifest['base_commit']!=expected_base:raise ValueError('Wrong base')
    if manifest['repo']!='pytest-dev/pytest' or not re.fullmatch(r'\d+\.\d+\.\d+',build_version):raise ValueError('Explicit pytest public build version required')
    for e in manifest['manifest']:
        if hashlib.sha256((base/e['path']).read_bytes()).hexdigest()!=e['sha256']:
            raise ValueError('Base byte mismatch')
    shutil.copytree(base,output)
    # This is the build-time module normally emitted by setuptools-scm, absent
    # from Git. Pin its value from the task's public 5.0 version descriptor.
    # No upstream history/tag lookup, gold or evaluator data is used.
    relative='src/_pytest/_version.py'
    asset=output/relative
    if asset.exists():raise ValueError('Unexpected build asset already present')
    asset.write_bytes(f"version = '{build_version}'\n".encode())
    def git(*args):return subprocess.run(['git','-C',str(output),*args],check=True,capture_output=True).stdout.decode().strip()
    git('add','-f','--',relative)
    git('-c','user.name=ACH build','-c','user.email=build@invalid','commit','-m','Pinned public build version metadata')
    data={'base_commit':manifest['base_commit'],'codingBaseCommit':git('rev-parse','HEAD'),
        'upstreamTrackedBytesPreserved':True,'buildAsset':relative,'buildAssetSha256':hashlib.sha256(asset.read_bytes()).hexdigest(),
        'buildVersion':build_version,'provenance':'Public dataset major/minor version; setuptools-scm-style build metadata, not an algorithm or test edit',
        'localCommitCount':int(git('rev-list','--count','--all')),
        'paths':[e['path'] for e in manifest['manifest']]+[relative],'protected_extra':[relative]}
    evidence.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    return data


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('base','source','output','evidence'):p.add_argument('--'+key,type=Path,required=True)
    p.add_argument('--expected-base',default='cb828ebe70b4fa35cd5f9a7ee024272237eab351')
    p.add_argument('--build-version',default='5.0.0')
    a=p.parse_args();data=prepare(a.base,a.source,a.output,a.evidence,expected_base=a.expected_base,build_version=a.build_version)
    print(json.dumps({k:v for k,v in data.items() if k!='paths'}))
