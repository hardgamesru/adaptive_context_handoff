"""Bounded OCI/Docker manifest resolution; no layer downloads or credentials saved."""
import argparse
import hashlib
import json
import re
import urllib.request
from urllib.parse import urlencode

ACCEPT=','.join(('application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json','application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'))


def resolve(fetch, reference, *, expected=None):
    chain=[]
    for _ in range(4):
        raw=fetch(reference)
        if len(raw)>2_000_000:raise ValueError('Manifest size cap')
        sha='sha256:'+hashlib.sha256(raw).hexdigest()
        if reference.startswith('sha256:') and sha!=reference:raise ValueError('Manifest digest mismatch')
        if expected and len(raw)!=expected['size']:raise ValueError('Manifest descriptor size mismatch')
        m=json.loads(raw);chain.append(sha)
        if m.get('schemaVersion')!=2:raise ValueError('Unsupported manifest schema')
        if 'manifests' in m:
            choices=[d for d in m['manifests'] if d.get('platform',{}).get('os')=='linux' and d.get('platform',{}).get('architecture')=='amd64' and not d.get('platform',{}).get('variant')]
            if len(choices)!=1:raise ValueError('Missing/ambiguous linux amd64 manifest')
            expected=choices[0];reference=expected['digest']
            if not re.fullmatch('sha256:[a-f0-9]{64}',reference):raise ValueError('Unsupported digest')
            continue
        if not isinstance(m.get('layers'),list) or not isinstance(m.get('config'),dict):raise ValueError('Invalid image manifest')
        for d in [m['config'],*m['layers']]:
            if not re.fullmatch('sha256:[a-f0-9]{64}',d.get('digest','')) or type(d.get('size')) is not int or d['size']<0 or d.get('urls'):raise ValueError('Unsafe blob descriptor')
        return m,chain
    raise ValueError('Manifest index depth cap')


def metadata(image):
    repo,reference=image.split('@') if '@' in image else image.rsplit(':',1)
    if not re.fullmatch(r'[a-z0-9._-]+/[a-z0-9._-]+',repo):raise ValueError('Registry repository')
    op=urllib.request.build_opener(urllib.request.ProxyHandler({'https':'http://127.0.0.1:3065','http':'http://127.0.0.1:3065'}))
    q=urlencode({'service':'registry.docker.io','scope':'repository:'+repo+':pull'})
    with op.open('https://auth.docker.io/token?'+q,timeout=20) as r:token=json.load(r)['token']
    def fetch(ref):
        req=urllib.request.Request('https://registry-1.docker.io/v2/'+repo+'/manifests/'+ref,headers={'Authorization':'Bearer '+token,'Accept':ACCEPT})
        with op.open(req,timeout=30) as r:return r.read(2_000_001)
    m,chain=resolve(fetch,reference)
    return {'image':repo+'@'+chain[-1],'manifestChain':chain,'downloadBytes':sum(d['size'] for d in [m['config'],*m['layers']]),'platform':'linux/amd64'}


def main():
    from pathlib import Path
    p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    a.output.write_text(json.dumps(metadata(a.image),indent=2)+'\n',encoding='utf8')

if __name__=='__main__':main()
