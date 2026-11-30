"""Trusted pinned-image acquisition through a process-local VPN proxy.

Never extracts layer tar members on host. Verifies compressed and uncompressed
hashes, creates Docker archive, imports locally. No credential/token logging.
"""
import gzip
import argparse
import hashlib
import io
import json
import re
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request
import time
from main_study.oci_manifest import resolve, ACCEPT
from urllib.parse import urlencode,urlsplit


def verify_loaded_config(tag,expected):
    # Docker's containerd image store may expose the converted transport manifest
    # as image Id. Verify actual config bytes instead of assuming Id is config SHA.
    proc=subprocess.Popen(['docker','image','save',tag],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    found=False
    try:
        with tarfile.open(fileobj=proc.stdout,mode='r|') as archive:
            for member in archive:
                if member.isfile() and (member.name.endswith(expected[7:]) or member.name.endswith(expected[7:]+'.json')):
                    data=archive.extractfile(member).read()
                    if 'sha256:'+hashlib.sha256(data).hexdigest()!=expected:raise ValueError('Loaded config mismatch')
                    found=True;break
    finally:
        proc.stdout.close()
        if proc.poll() is None:proc.terminate()
        proc.wait(timeout=10)
    if not found:raise ValueError('Pinned config absent from Docker export')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metadata',type=Path)
    parser.add_argument('--out',type=Path,default=Path('main_study/task14/sphinx-doc__sphinx-9461'))
    parser.add_argument('--tag',default='ach-task14-sphinx-pinned:imported')
    parser.add_argument('--compressed-limit',type=int,default=2_000_000_000)
    args=parser.parse_args()
    if not 1<=args.compressed_limit<=4_000_000_000:raise ValueError('Compressed cap must be within 4 GB trusted maximum')
    root=Path.cwd();out=args.out.resolve()
    if not out.is_relative_to(root/'main_study'):raise ValueError('Owner preparation directory required')
    if not re.fullmatch(r'ach-[a-z0-9-]+:[a-z0-9-]+',args.tag):raise ValueError('Explicit local acquisition tag required')
    private=out/'private';private.mkdir(parents=True,exist_ok=True);work=private/'verified-import'
    work.mkdir(exist_ok=False)
    if shutil.disk_usage(work).free<20_000_000_000:raise RuntimeError('Require 20 GB free acquisition space')
    expected=json.loads(args.metadata.read_text()) if args.metadata else next(x for x in json.loads((root/'study_preparation/dataset/first-three-images.json').read_text()) if x['instance']=='sphinx-doc__sphinx-9461')
    repo=expected['image'].split('@')[0];sha=expected['image'].split('@')[1]
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            r=super().redirect_request(req,fp,code,msg,headers,newurl)
            if r and urlsplit(req.full_url).hostname!=urlsplit(newurl).hostname:r.remove_header('Authorization')
            return r
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({'http':'http://127.0.0.1:3065','https':'http://127.0.0.1:3065'}),Redirect())
    authurl='https://auth.docker.io/token?'+urlencode({'service':'registry.docker.io','scope':'repository:'+repo+':pull'})
    with opener.open(authurl,timeout=30) as r:auth=json.load(r)
    token=auth.get('token',auth.get('access_token'));del auth
    deadline=time.monotonic()+300
    def get(kind,name,destination,limit):
        req=urllib.request.Request('https://registry-1.docker.io/v2/'+repo+'/'+kind+'/'+name,headers={'Authorization':'Bearer '+token,'Accept':ACCEPT})
        h=hashlib.sha256();size=0
        with opener.open(req,timeout=60) as r,destination.open('wb') as f:
            while True:
                if time.monotonic()>deadline:raise TimeoutError('Bounded image acquisition wall limit')
                chunk=r.read1(1024*1024)
                if not chunk:break
                size+=len(chunk)
                if size>limit:raise ValueError('Acquisition size cap')
                h.update(chunk);f.write(chunk)
        if 'sha256:'+h.hexdigest()!=name:raise ValueError('Pinned blob digest mismatch')
        return size
    def fetch_manifest(ref):
        target=work/(ref[7:]+'.manifest.json')
        get('manifests',ref,target,2_000_000)
        return target.read_bytes()
    manifest,chain=resolve(fetch_manifest,sha)
    if sum(d['size'] for d in manifest['layers'])>args.compressed_limit:raise ValueError('Total compressed cap (pre-download)')
    (work/'manifest-chain.json').write_text(json.dumps(chain),encoding='utf8')
    configsha=manifest['config']['digest'];assert re.fullmatch('sha256:[0-9a-f]{64}',configsha)
    config_path=work/(configsha[7:]+'.json')
    if get('blobs',configsha,config_path,10_000_000)!=manifest['config']['size']:raise ValueError('Config size mismatch')
    config=json.loads(config_path.read_text());diffs=config['rootfs']['diff_ids'];assert len(diffs)==len(manifest['layers'])
    if config.get('os')!='linux' or config.get('architecture')!='amd64':raise ValueError('Wrong image platform')
    layers=[];expanded=0;downloaded=0
    for i,(descriptor,diff) in enumerate(zip(manifest['layers'],diffs)):
        digest=descriptor['digest'];assert re.fullmatch('sha256:[0-9a-f]{64}',digest)
        blob=work/(digest[7:]+'.blob');received=get('blobs',digest,blob,min(descriptor['size']+1,args.compressed_limit))
        if received!=descriptor['size']:raise ValueError('Layer descriptor size mismatch')
        downloaded+=received
        if downloaded>args.compressed_limit:raise ValueError('Total compressed cap')
        layer=work/(str(i)+'.tar');h=hashlib.sha256()
        opener_layer=gzip.open if 'gzip' in descriptor['mediaType'] else open
        with opener_layer(blob,'rb') as inp,layer.open('wb') as target:
            while chunk:=inp.read(1024*1024):
                expanded+=len(chunk)
                if expanded>8_000_000_000:raise ValueError('Expanded size cap')
                h.update(chunk);target.write(chunk)
        if 'sha256:'+h.hexdigest()!=diff:raise ValueError('Uncompressed layer digest mismatch')
        layers.append(layer);blob.unlink();print('Verified layer',i+1,'/',len(diffs),flush=True)
    tag=args.tag;archive=work/'docker-image.tar'
    metadata=json.dumps([{'Config':config_path.name,'RepoTags':[tag],'Layers':[p.name for p in layers]}]).encode()
    with tarfile.open(archive,'w') as tar:
        tar.add(config_path,arcname=config_path.name)
        for layer in layers:tar.add(layer,arcname=layer.name)
        item=tarfile.TarInfo('manifest.json');item.size=len(metadata);tar.addfile(item,io.BytesIO(metadata))
    with (private/'docker-load.log').open('wb') as log:subprocess.run(['docker','load','--input',str(archive)],check=True,stdout=log,stderr=subprocess.STDOUT,timeout=240)
    info=json.loads(subprocess.run(['docker','image','inspect',tag],check=True,capture_output=True,text=True).stdout)[0]
    assert info['RootFS']['Layers']==diffs
    verify_loaded_config(tag,configsha)
    receipt={'requestedOriginal':expected['image'],'manifestDigest':sha,'manifestChain':chain,'platform':'linux/amd64','configDigest':configsha,'loadedConfigDigest':configsha,'imageReference':tag,'localImageId':info['Id'],'allCompressedAndExpandedHashesVerified':True,'loadedConfigByteIdentical':True,'rootfsDiffIdsIdentical':True,'transportManifestConvertedByDockerLoad':True,'downloadedBytes':downloaded,'expandedBytes':expanded,'proxyProcessLocal':True,'globalSettingsChanged':False}
    (out/'verified-import.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf-8');print('Verified pinned import complete',flush=True)


if __name__=='__main__':main()
