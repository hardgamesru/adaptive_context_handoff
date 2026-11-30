"""Export a pinned Requests base tree without upstream Git history.

Network acquisition is explicit. No repository code is executed on the host.
"""
import argparse
import hashlib
import io
import json
import posixpath
import zlib
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import urllib.request
import tempfile
import base64
import gzip
import time
from contextlib import contextmanager

COMMIT = '5f7a3a74aab1625c2bb65f643197ee885e3da576'
REPO = 'psf/requests'


def index_verified_files(destination,manifest):
    """Index exact verified bytes, never run working-tree clean filters."""
    destination=Path(destination)
    objects=destination/'.git/objects'
    def write_object(kind,data):
        body=kind.encode()+b' '+str(len(data)).encode()+b'\0'+data
        sha=hashlib.sha1(body).hexdigest();target=objects/sha[:2]/sha[2:]
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if zlib.decompress(target.read_bytes())!=body:raise ValueError('Existing Git object mismatch')
        else:
            temporary=target.with_name(target.name+'.export.tmp')
            temporary.write_bytes(zlib.compress(body));os.replace(temporary,target)
        return sha
    root={}
    for entry in manifest:
        data=(destination/entry['path']).read_bytes()
        if hashlib.sha256(data).hexdigest()!=entry['sha256']:raise ValueError('Export bytes changed')
        sha=write_object('blob',data);parts=entry['path'].split('/');node=root
        for part in parts[:-1]:
            node=node.setdefault(part,{})
            if not isinstance(node,dict):raise ValueError('File/directory collision')
        if parts[-1] in node:raise ValueError('Duplicate manifest path')
        node[parts[-1]]=(entry['gitMode'],sha)
    def make_tree(node):
        ordered=sorted(node,key=lambda name:(name+('/' if isinstance(node[name],dict) else '')).encode('utf-8'))
        body=b''
        for name in ordered:
            item=node[name];mode,sha=('40000',make_tree(item)) if isinstance(item,dict) else item
            body+=mode.lstrip('0').encode()+b' '+name.encode('utf-8')+b'\0'+bytes.fromhex(sha)
        return write_object('tree',body)
    tree=make_tree(root)
    subprocess.run(['git','-C',str(destination),'read-tree','--reset',tree],capture_output=True,check=True,timeout=60)



def fetch(url, limit=20_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'ACH-preflight'}), timeout=45) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Acquisition size cap exceeded')
    return data


@contextmanager
def streamed_archive(url, limit=100_000_000):
    if not 1<=limit<=250_000_000:raise ValueError('Archive cap outside trusted bounds')
    with tempfile.TemporaryDirectory(prefix='ach-source-') as temp:
        target=Path(temp)/'source.tar.gz';sha=hashlib.sha256();count=0
        deadline=time.monotonic()+180
        with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'ACH-preflight'}),timeout=45) as response,target.open('wb') as out:
            while True:
                if time.monotonic()>deadline:raise TimeoutError('Source acquisition wall cap')
                chunk=response.read1(1024*1024)
                if not chunk:break
                count+=len(chunk)
                if count>limit:raise ValueError('Streaming archive size cap')
                sha.update(chunk);out.write(chunk)
            length=response.headers.get('Content-Length')
            if length is not None and int(length)!=count:raise ValueError('Truncated archive')
        # Consume gzip through EOF so CRC/truncation is checked independently
        # of tar iteration stopping at its end-of-archive markers.
        expanded=0
        with gzip.open(target,'rb') as inp:
            while chunk:=inp.read(1024*1024):
                expanded+=len(chunk)
                if expanded>100_000_000:raise ValueError('Archive stream expanded cap')
        yield target,{'archiveSha256':sha.hexdigest(),'archiveBytes':count}


def unpack(data, destination, tree, *, symlink_placeholders=False, blob_loader=None):
    """Validate every path/type/blob before creating any output tree."""
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    expected = {x['path']: x for x in tree['tree'] if x['type'] == 'blob'}
    files, names, total, links = [], set(), 0, {}
    restored=set()
    with (tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') if isinstance(data,bytes) else tarfile.open(data,mode='r:gz')) as archive:
        for member in archive:
            parts = member.name.split('/')
            if len(parts) < 2 or parts[1:] == ['']:
                continue
            name = '/'.join(parts[1:]).rstrip('/')
            p = PurePosixPath(name)
            if (not name or p.is_absolute() or any(x in ('', '.', '..', '.git') for x in name.split('/'))
                    or any(c in name for c in ('\\', ':'))
                    or any(x.rstrip(' .') != x or x.split('.')[0].upper() in
                           {'CON', 'PRN', 'AUX', 'NUL', *('COM'+str(i) for i in range(1,10)), *('LPT'+str(i) for i in range(1,10))}
                           for x in p.parts)):
                raise ValueError('Unsafe archive path')
            if member.isdir():
                continue
            placeholder=symlink_placeholders and member.issym()
            if (not member.isfile() and not placeholder) or member.size > 5_000_000:
                raise ValueError(f'Unsupported link/type/size: {name} type={member.type!r} bytes={member.size}')
            if name.casefold() in names:
                raise ValueError('Case collision')
            names.add(name.casefold())
            total += member.size
            if total > 50_000_000:
                raise ValueError('Expanded size cap')
            if placeholder:
                target=member.linkname
                resolved=posixpath.normpath(posixpath.join(posixpath.dirname(name),target))
                if (not name.startswith('docs/') or not resolved.startswith('docs/')
                    or not target or len(target)>512 or target.startswith('/') or '\\' in target or ':' in target
                    or any(p in ('.git','.codex') for p in resolved.split('/'))
                    or PurePosixPath(name).suffix.lower() not in ('.png','.jpg','.gif','.svg')
                    or expected.get(resolved,{}).get('mode') not in ('100644','100755')):
                    raise ValueError('Unsafe or unsupported documentation link')
                content=target.encode('utf-8');links[name]={'linkTarget':target,'resolvedLinkTarget':resolved}
            else:content = archive.extractfile(member).read()
            blob = hashlib.sha1(b'blob ' + str(len(content)).encode() + b'\0' + content).hexdigest()
            if name in expected and expected[name]['sha']!=blob and blob_loader is not None and expected[name]['mode'] in ('100644','100755') and member.isfile():
                content=blob_loader(expected[name]['sha'])
                if len(content)>5_000_000:raise ValueError('Canonical blob size cap')
                total+=len(content)-member.size
                if total>50_000_000:raise ValueError('Expanded size cap')
                blob=hashlib.sha1(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()
                restored.add(name)
            if name not in expected or expected[name]['sha'] != blob or expected[name]['mode'] not in (('120000',) if placeholder else ('100644','100755')):
                raise ValueError('Git blob or mode mismatch: '+name)
            files.append((name, content))
    if {name for name, _ in files} != set(expected):
        raise ValueError('Incomplete base tree')
    destination.mkdir(parents=True)
    manifest = []
    for name, content in files:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        try:
            content.decode('utf-8')
            text = '\0' not in content.decode('utf-8')
        except UnicodeDecodeError:
            text = False
        manifest.append({'path': name, 'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest(),
                         'gitMode': expected[name]['mode'], 'utf8Text': text,
                         **({'canonicalBlobRestored':True} if name in restored else {}),
                         **({'symlinkPlaceholder':True,'gitBlob':expected[name]['sha'],**links[name]} if name in links else {})})
    return sorted(manifest, key=lambda x:x['path'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('--repo', default=REPO)
    parser.add_argument('--commit', default=COMMIT)
    parser.add_argument('--symlink-placeholders',action='store_true',help='Opt in to verified docs image links as ordinary Windows Git placeholder files')
    parser.add_argument('--stream-archive',action='store_true')
    parser.add_argument('--canonical-blobs',action='store_true',help='Restore archive-transformed bytes from individually SHA-verified pinned Git blobs')
    args = parser.parse_args()
    repo, revision = args.repo, args.commit
    import re
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Explicit repository and full commit required')
    if args.evidence.exists():
        raise FileExistsError(args.evidence)
    commit = json.loads(fetch(f'https://api.github.com/repos/{repo}/git/commits/{revision}'))
    tree_data = fetch(f'https://api.github.com/repos/{repo}/git/trees/{commit["tree"]["sha"]}?recursive=1')
    tree = json.loads(tree_data)
    if tree.get('truncated'):
        raise ValueError('Incomplete upstream tree')
    url=f'https://codeload.github.com/{repo}/tar.gz/{revision}'
    def blob_loader(sha):
        response=json.loads(fetch(f'https://api.github.com/repos/{repo}/git/blobs/{sha}',8_000_000))
        if response.get('sha')!=sha or response.get('encoding')!='base64':raise ValueError('Invalid Git blob response')
        return base64.b64decode(response['content'].replace('\n',''),validate=True)
    options={'symlink_placeholders':args.symlink_placeholders}
    if args.canonical_blobs:options['blob_loader']=blob_loader
    if args.stream_archive:
        with streamed_archive(url) as (archive,archive_info):
            manifest=unpack(archive,args.output,tree,**options)
    else:
        archive=fetch(url);archive_info={'archiveSha256':hashlib.sha256(archive).hexdigest(),'archiveBytes':len(archive)}
        manifest=unpack(archive,args.output,tree,**options)
    # A new local commit contains only the verified base, never future objects/remotes.
    def git(*command):
        return subprocess.run(['git', '-C', str(args.output), *command], check=True,
                              capture_output=True, text=True).stdout.strip()
    git('init')
    git('config', 'core.autocrlf', 'false')
    if args.symlink_placeholders:git('config','core.symlinks','false')
    # Upstream tracked files may intentionally match its own .gitignore.
    # All output bytes were already checked against the complete upstream tree.
    index_verified_files(args.output,manifest)
    indexed_tree=git('write-tree')
    if indexed_tree!=commit['tree']['sha']:
        raise ValueError('Local tree identity mismatch')
    local_commit=git('-c','user.name=ACH fixture','-c','user.email=fixture@invalid',
        'commit-tree','--no-gpg-sign',indexed_tree,'-m','Verified upstream base export')
    git('update-ref','HEAD',local_commit)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps({'repo': repo, 'base_commit': revision,
          **archive_info,
        'treeSha': tree['sha'], 'localBaseCommit': git('rev-parse', 'HEAD'),
        'upstreamHistory': False, 'remotes': git('remote'), 'manifest': manifest}, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({'files':len(manifest),'archiveBytes':archive_info['archiveBytes'],'trackedBytes':sum(x['bytes'] for x in manifest)}))


if __name__ == '__main__':
    main()
