"""Isolated App Server runtime shared by pilot execution and metadata preflight."""
from contextlib import contextmanager
import csv
import io
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
from codex_client import AppServer, codex_command
from lifecycle_poc import configuration, sanitized_env, LifecycleAudit
from smoke_test import executable
from .pilot_guard import ResourceStop, rate_snapshot


def windows_identity_sid():
    # whoami is a native Windows command: its username can use the console/OEM
    # code page even when Python runs with -X utf8. Capture both pipes as bytes.
    result=subprocess.run(['whoami','/user','/fo','csv','/nh'],check=True,
                          capture_output=True,text=False,timeout=10)
    # Only the final CSV field (ASCII SID) is needed. surrogateescape preserves
    # arbitrary username bytes losslessly; no locale-dependent decoding is used.
    rows=list(csv.reader(io.StringIO(result.stdout.decode('ascii',errors='surrogateescape'))))
    if len(rows)!=1 or len(rows[0])!=2 or not re.fullmatch(r'S-1-(?:[0-9]+-)*[0-9]+',rows[0][-1]):
        raise ValueError('Invalid whoami SID response')
    return rows[0][-1]


@contextmanager
def server_for(workspace, directory):
    exe=executable()
    version=subprocess.run(codex_command(exe,['--version']),capture_output=True,text=True,check=True,timeout=20).stdout.strip()
    if version!='codex-cli 0.172.0':raise ResourceStop('CLI version pin mismatch')
    source=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))
    auth=json.loads((source/'auth.json').read_text(encoding='utf-8'))
    if auth.get('auth_mode')!='chatgpt' or auth.get('OPENAI_API_KEY'):raise ResourceStop('ChatGPT auth only')
    with tempfile.TemporaryDirectory(prefix='ach-pilot-home-') as temp:
        home=Path(temp)
        sid=windows_identity_sid()
        subprocess.run(['icacls',str(home),'/inheritance:r','/grant:r',f'*{sid}:(OI)(CI)F'],check=True,capture_output=True,timeout=15)
        (home/'auth.json').write_text(json.dumps(auth),encoding='utf-8');del auth
        cfg=configuration(workspace).replace('shell_tool = true','shell_tool = false').replace('unified_exec = true','unified_exec = false')+'[agents]\nenabled = false\n'
        (home/'config.toml').write_text(cfg,encoding='utf-8')
        directory.mkdir(parents=True,exist_ok=True)
        audit=LifecycleAudit(directory/'events.jsonl','pilot')
        try:
            with AppServer(exe,cwd=workspace,env=sanitized_env(home),log=audit,args=['--strict-config'],server_request_methods=('item/tool/call',)) as server:
                server.request('initialize',{'clientInfo':{'name':'ach_pilot_01','version':'0.1'},'capabilities':{'experimentalApi':True}},timeout=15)
                server.notify('initialized')
                yield server
        finally:audit.close()


def preflight(server):
    account=server.request('account/read',{'refreshToken':False},timeout=15).get('account') or {}
    if account.get('type')!='chatgpt' or account.get('planType')!='plus':raise ResourceStop('ChatGPT Plus required')
    return {'auth':{'type':'chatgpt','planType':'plus'},'limits':rate_snapshot(server.request('account/rateLimits/read',timeout=15),20)}
