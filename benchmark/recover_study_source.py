"""Verify already exported first-three source bytes after an interrupted export.

Fetches only pinned Git metadata, never executes repository code. Failed export
logs remain intact. No archive hash is claimed for the recovered export.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from benchmark.prepare_source import fetch


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--instance',required=True);a=p.parse_args()
    root=Path('study_preparation/dataset')
    rows=[json.loads(x) for x in (root/'candidates.jsonl').read_text().splitlines()]
    row=next(x for x in rows[:3] if x['instance_id']==a.instance)
    target=root/a.instance;ws=target/'base';out=target/'source-recovered.json'
    if out.exists():raise FileExistsError(out)
    commit=json.loads(fetch(f'https://api.github.com/repos/{row["repo"]}/git/commits/{row["base_commit"]}'))
    tree=json.loads(fetch(f'https://api.github.com/repos/{row["repo"]}/git/trees/{commit["tree"]["sha"]}?recursive=1'))
    if tree.get('truncated'):raise ValueError('Incomplete tree')
    expected={x['path']:x for x in tree['tree'] if x['type']=='blob'}
    files={x.relative_to(ws).as_posix():x for x in ws.rglob('*') if x.is_file() and '.git' not in x.relative_to(ws).parts}
    if set(files)!=set(expected):raise ValueError('Incomplete export')
    manifest=[]
    for name,path in sorted(files.items()):
        data=path.read_bytes();entry=expected[name]
        if entry['mode'] not in ('100644','100755') or hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()!=entry['sha']:
            raise ValueError('Byte/mode mismatch: '+name)
        try:data.decode('utf-8');text=b'\0' not in data
        except UnicodeDecodeError:text=False
        manifest.append(dict(path=name,bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),gitMode=entry['mode'],utf8Text=text))
    def git(*args):return subprocess.run(['git','-C',str(ws),*args],check=True,capture_output=True,text=True).stdout.strip()
    git('add','-f','--','.')
    for e in manifest:
        if e['gitMode']=='100755':git('update-index','--chmod=+x','--',e['path'])
    # Rebuild the export's single local commit without importing upstream history.
    git('-c','user.name=ACH fixture','-c','user.email=fixture@invalid','commit','--amend','--no-edit')
    if git('rev-parse','HEAD^{tree}')!=tree['sha']:raise ValueError('Tree identity mismatch')
    if git('remote') or git('rev-list','--count','--all')!='1':raise ValueError('Unexpected history/remotes')
    out.write_text(json.dumps(dict(repo=row['repo'],base_commit=row['base_commit'],treeSha=tree['sha'],
        localBaseCommit=git('rev-parse','HEAD'),upstreamHistory=False,remotes='',archiveSha256=None,
        provenance='Recovered existing export; every blob reverified against pinned upstream tree',manifest=manifest),indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(instance=a.instance,files=len(manifest),treeVerified=True)))


if __name__=='__main__':main()
