"""Fixed-command Docker executor for real repositories, retaining POC controls."""
import subprocess
import threading
import time
import secrets
from lifecycle_broker import docker


class FixedDockerRunner:
    def __init__(self, workspace, image, argv, *, timeout=60, output_bytes=65536):
        if not (image.startswith('sha256:') and len(image)==71) or not argv or timeout<=0 or output_bytes<1024:
            raise ValueError('Pinned local image/fixed argv and positive limits required')
        self.workspace=workspace.resolve()
        self.image,self.argv=image,tuple(argv)
        self.timeout,self.cap=timeout,output_bytes
        self.active=set()
        self.evidence=[]

    def run(self, argv):
        if tuple(argv)!=self.argv:raise PermissionError('Command substitution')
        name='ach-public-'+secrets.token_hex(8)
        args=['create','--pull=never','--name',name,'--network','none','--ipc','none','--read-only',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','128',
            '--memory','1g','--cpus','1','--user','65534:65534','--workdir','/workspace',
            '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=128m','--env','HOME=/tmp',
            '--env','PYTHONDONTWRITEBYTECODE=1','--env','PYTHONPATH=/workspace/src',
            '--mount',f'type=bind,source={self.workspace},target=/workspace,readonly',
            self.image,*self.argv]
        started=time.monotonic();process=None;reader=None
        data=bytearray();total=[0];read_error=[]
        created=False
        try:
            docker(*args);created=True;self.active.add(name)
            import json
            info=json.loads(docker('inspect',name).stdout)[0]
            host=info['HostConfig'];mounts=info['Mounts']
            if not (host['ReadonlyRootfs'] and host['NetworkMode']=='none' and not host['Privileged']
                    and host['CapDrop']==['ALL'] and not host['CapAdd'] and info['Config']['User']=='65534:65534'
                    and 'no-new-privileges' in host['SecurityOpt']
                    and len([m for m in mounts if m['Type']=='bind'])==1
                    and all(m['Destination']=='/workspace' and not m['RW'] for m in mounts if m['Type']=='bind')):
                raise RuntimeError('Container safety topology mismatch')
            process=subprocess.Popen(['docker','start','--attach',name],stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            def drain():
                try:
                    while chunk:=process.stdout.read(4096):
                        total[0]+=len(chunk)
                        data.extend(chunk[:max(0,self.cap-len(data))])
                except Exception as exc:read_error.append(type(exc).__name__)
            reader=threading.Thread(target=drain,daemon=True);reader.start()
            timed_out=False
            try:process.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                timed_out=True
                docker('kill',name,check=False)
                process.kill();process.wait(timeout=5)
            reader.join(timeout=5)
            state=json.loads(docker('inspect','--format','{{json .State}}',name).stdout)
            if state['Running']:raise RuntimeError('Container still running')
            result={'exitCode':None if timed_out else state['ExitCode'],
                'output':bytes(data).decode('utf-8','replace'),'truncated':total[0]>self.cap,
                'timedOut':timed_out,'infraError':bool(read_error) or reader.is_alive() or (process.returncode!=state['ExitCode'] and not timed_out),
                'wallSeconds':round(time.monotonic()-started,3),'observedOutputBytes':total[0],
                'containerSafety':{'network':host['NetworkMode'],'readOnlyRootfs':host['ReadonlyRootfs'],
                    'user':info['Config']['User'],'capDrop':host['CapDrop'],'memoryBytes':host['Memory'],
                    'bindMounts':[{'destination':m['Destination'],'readOnly':not m['RW']} for m in mounts if m['Type']=='bind']}}
            self.evidence.append({k:v for k,v in result.items() if k!='output'})
            return result
        finally:
            if process is not None and process.poll() is None:process.kill();process.wait(timeout=5)
            if created:
                docker('rm','--force',name)
                self.active.discard(name)
            if reader is not None:reader.join(timeout=5)
            if process is not None and process.stdout:process.stdout.close()

    def assert_stopped(self):
        if self.active:raise RuntimeError('Active public-test container')
