"""Scoped real-repository capabilities; no shell or evaluator access."""
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import tempfile
from .state import Repository
from memory import digest
from memory.schema import path


class ScopedRepository(Repository):
    def __init__(self, root, source_paths, writable_roots, runtime, *, protected_paths=()):
        self.explicit_protected=frozenset(path(p) for p in protected_paths)
        self.writable_roots = tuple(path(p) for p in writable_roots)
        paths = tuple(source_paths)
        if len(paths) > 10000 or len(set(p.casefold() for p in paths)) != len(paths):
            raise ValueError('Scope too large or case collision')
        protected = tuple(p for p in paths if not self.writable(p))
        super().__init__(root, paths, protected, runtime)
        self.base_commit = self.git('rev-parse', 'HEAD').strip()
        self.initial_paths = frozenset(paths)

    def writable(self, relative):
        path(relative)
        if relative in self.explicit_protected:return False
        parts = relative.split('/')
        if any(p in ('tests','testing','test') or p.startswith('.') or p.rstrip(' .') != p
               or any(ord(c)<32 or c in '<>"|?*' for c in p) or p.split('.')[0].upper() in
               {'CON','PRN','AUX','NUL', *('COM'+str(i) for i in range(1,10)), *('LPT'+str(i) for i in range(1,10))}
               for p in parts):
            return False
        return (relative.endswith('.py') and not parts[-1].startswith('test')
                and parts[-1] not in ('conftest.py','setup.py')
                and any(relative == r or relative.startswith(r + '/') for r in self.writable_roots))

    def prepare_write(self, relative):
        if not self.writable(relative) or len(relative)>512:
            raise PermissionError('Outside source write capability')
        if relative not in self.paths:
            if len(self.paths) >= 10000 or relative.casefold() in {p.casefold() for p in self.paths}:
                raise PermissionError('Scope collision or capacity')
            prefixes={p[:n] for p in self.paths for n in range(1,len(p)+1) if n==len(p) or p[n]=='/'}
            for i in range(1,len(relative)+1):
                if i==len(relative) or relative[i]=='/':
                    prefix=relative[:i]
                    if any(prefix.casefold()==old.casefold() and prefix!=old for old in prefixes):
                        raise PermissionError('Case-colliding parent')
            # Validate linked/escaping parents before admitting a new source path.
            old = self.paths
            self.paths = tuple(sorted((*old, relative)))
            try:
                self.file(relative)
            except Exception:
                self.paths = old
                raise

    def git(self, *args, env=None):
        # Per-command Windows path support; never change global/repository config.
        options=['-c','core.longpaths=true'] if os.name=='nt' else []
        result = subprocess.run(['git',*options,'--literal-pathspecs','-C',str(self.root),*args],
            check=True,capture_output=True,timeout=30,env=env)
        return result.stdout.decode('utf-8')

    def relocated(self, root):
        result=ScopedRepository(root,self.paths,self.writable_roots,self.runtime,protected_paths=self.explicit_protected)
        if result.base_commit!=self.base_commit:raise RuntimeError('Clone base identity changed')
        return result

    def descriptor(self):
        return {**super().descriptor(),'writable_roots':self.writable_roots,
            'protected_extra':sorted(self.explicit_protected),'patch_base_commit':self.base_commit}

    def cumulative_patch(self):
        """Entire authorized source delta from immutable original base, including new files."""
        self.state()  # Protected test/config bytes must still match.
        for p in self.root.rglob('*'):
            relative=p.relative_to(self.root).as_posix()
            if relative=='.git' or relative.startswith('.git/'):
                continue
            if p.is_symlink() or getattr(p.lstat(),'st_file_attributes',0)&0x400:
                raise PermissionError('Linked workspace entry')
            if p.is_file() and relative not in self.paths:
                raise PermissionError('Unmanifested file in cumulative patch workspace')
        if self.git('rev-parse','HEAD').strip() != self.base_commit:
            raise RuntimeError('Base Git identity changed')
        # Separate index: do not alter the coding index or rely on gitignore for new files.
        with tempfile.TemporaryDirectory(prefix='ach-patch-') as tmp:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp)/'index'))
            self.git('read-tree',self.base_commit,env=env)
            batch=[];characters=0
            for p in self.paths:
                if self.file(p).exists():
                    if batch and characters+len(p)+3>6000:
                        self.git('add','-f','--',*batch,env=env);batch=[];characters=0
                    batch.append(p);characters+=len(p)+3
            if batch:self.git('add','-f','--',*batch,env=env)
            patch = self.git('diff','--cached','--binary',self.base_commit,'--',env=env)
            names = self.git('diff','--cached','--name-only',self.base_commit,'--',env=env).splitlines()
            if any(not self.writable(p) for p in names):
                raise PermissionError('Patch changes protected paths')
            return patch


class PythonWorkspaceBroker:
    def __init__(self, repository, runner, *, localized=False):
        self.localized=localized
        self.repository, self.runner = repository, runner
        self.workspace = repository.root
        self.active, self.actions = 0, []
        self.response_cap, self.file_cap = 16384, 2_000_000

    def schemas(self):
        def tool(name, description, props, required=()):
            return {'type':'function','name':name,'description':description,
                'inputSchema':{'type':'object','properties':props,'required':list(required),'additionalProperties':False}}
        integer={'type':'integer'}; string={'type':'string'}
        result=[tool('poc_list_files','Page authorized workspace paths; bounded output.',{'offset':integer,'limit':integer}),
            tool('poc_find_files','Find authorized paths using a bounded glob.',{'pattern':string,'offset':integer,'limit':integer},('pattern',)),
            tool('poc_search_text','Literal text search in authorized UTF-8 files; no automatic memory trigger.',{'query':string,'offset':integer,'limit':integer},('query',)),
            tool('poc_read_file','Read a bounded inclusive line range; returned and full-file hashes are distinct.',{'path':string,'start_line':integer,'end_line':integer},('path',)),
            tool('poc_write_file','Replace or create authorized Python source. Expected hash required; null for creation.',
                {'path':string,'content':string,'expected_sha256':{'type':['string','null']}},('path','content','expected_sha256')),
            tool('poc_run_public_tests','Execute only the fixed public pytest command in isolated Docker.',{})]
        if self.localized:
            result[4]['description']='Create a NEW authorized Python file only; existing-file overwrite is disabled. Use replace_text for edits.'
            result.append(tool('replace_text','Replace exactly one literal UTF-8 occurrence in an existing source file; preserve all other bytes. Hash must match current file.',
                {'path':string,'old_text':string,'new_text':string,'expected_sha256':string},('path','old_text','new_text','expected_sha256')))
        return result

    def bytes(self, relative):
        p=self.repository.file(relative)
        if not p.is_file() or p.stat().st_size > self.file_cap:
            raise PermissionError('File missing or over read cap')
        return p.read_bytes()

    def page(self, values, offset=0, limit=50):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1<=limit<=100:
            raise PermissionError('Invalid page')
        selected=[]
        for value in values[offset:offset+limit]:
            if len(json.dumps([*selected,value],ensure_ascii=False).encode()) > self.response_cap-256:
                break
            selected.append(value)
        next_offset=offset+len(selected)
        return {'items':selected,'next_offset':next_offset if next_offset<len(values) else None}

    def execute(self, tool, args):
        repo=self.repository
        if tool=='replace_text' and self.localized:
            if set(args)!={'path','old_text','new_text','expected_sha256'}:raise PermissionError('Invalid edit arguments')
            relative=args['path']
            if relative not in repo.paths or not repo.writable(relative):raise PermissionError('Outside existing source capability')
            target=repo.file(relative);data=self.bytes(relative)
            if digest(data)!=args['expected_sha256']:raise PermissionError('Stale edit hash')
            old,new=args['old_text'],args['new_text']
            if not all(isinstance(t,str) and '\0' not in t for t in (old,new)) or not old or max(len(old.encode()),len(new.encode()))>262144:
                raise PermissionError('Invalid replacement text')
            data.decode('utf-8');needle=old.encode('utf-8')
            first=data.find(needle)
            if first<0 or data.find(needle,first+1)>=0:raise PermissionError('Replacement must match exactly once')
            updated=data.replace(needle,new.encode('utf-8'),1)
            if len(updated)>self.file_cap:raise PermissionError('Edited source too large')
            fd,temp=tempfile.mkstemp(prefix='ach-edit-',dir=target.parent)
            try:
                import stat
                os.chmod(temp,stat.S_IMODE(target.stat().st_mode))
                with os.fdopen(fd,'wb') as stream:
                    stream.write(updated);stream.flush();os.fsync(stream.fileno())
                repo.file(relative)
                if target.read_bytes()!=data:raise PermissionError('Concurrent source change')
                os.replace(temp,target)
            finally:
                if os.path.exists(temp):os.unlink(temp)
            return {'written':relative,'sha256':digest(updated),'replacements':1}
        if tool in ('poc_list_files','poc_find_files'):
            allowed={'offset','limit'} | ({'pattern'} if tool=='poc_find_files' else set())
            if set(args)-allowed:raise PermissionError('Unknown arguments')
            pattern=args.get('pattern','*')
            if not isinstance(pattern,str) or len(pattern)>200:raise PermissionError('Invalid glob')
            return self.page([p for p in repo.paths if fnmatch.fnmatchcase(p,pattern)],args.get('offset',0),args.get('limit',50))
        if tool=='poc_search_text':
            if set(args)-{'query','offset','limit'} or not isinstance(args.get('query'),str) or not 1<=len(args['query'])<=200:
                raise PermissionError('Invalid search')
            matches=[];scanned=0;scan_limited=False
            for p in repo.paths:
                try:
                    data=self.bytes(p);scanned+=len(data)
                    if scanned>128_000_000:scan_limited=True;break
                    text=data.decode('utf-8')
                except (UnicodeError,PermissionError):continue
                if '\0' in text:continue
                for n,line in enumerate(text.splitlines(),1):
                    if args['query'] in line:
                        matches.append({'path':p,'line':n,'text':line[:300]})
                        if len(matches)>=1000:break
                if len(matches)>=1000:break
            result=self.page(matches,args.get('offset',0),args.get('limit',50))
            result['search_limit_reached']=len(matches)>=1000
            result['scan_limit_reached']=scan_limited
            return result
        if tool=='poc_read_file':
            if set(args)-{'path','start_line','end_line'}:raise PermissionError('Unknown arguments')
            data=self.bytes(args['path']);text=data.decode('utf-8')
            if '\0' in text:raise PermissionError('Binary file')
            lines=text.splitlines(keepends=True)
            start,end=args.get('start_line',1),args.get('end_line',200)
            if type(start) is not int or type(end) is not int or not 1<=start<=end or end-start>=200:
                raise PermissionError('Invalid read range')
            selected=[];size=0
            for line in lines[start-1:end]:
                cost=len(json.dumps(line,ensure_ascii=False)[1:-1].encode())
                if size+cost>self.response_cap-1024:break
                selected.append(line);size+=cost
            content=''.join(selected)
            return {'content':content,'start_line':start,'end_line':start+len(selected)-1,
                'total_lines':len(lines),'partial':start!=1 or len(selected)!=len(lines),
                'sha256':digest(data),'returned_sha256':digest(content.encode()),'returned_bytes':len(content.encode())}
        if tool=='poc_write_file' and set(args)=={'path','content','expected_sha256'}:
            p=args['path'];repo.prepare_write(p);target=repo.file(p)
            if self.localized and target.exists():raise PermissionError('Existing-file overwrite disabled; use replace_text')
            old=target.read_bytes() if target.exists() else None
            if args['expected_sha256']!=(digest(old) if old is not None else None):
                raise PermissionError('Stale write hash')
            content=args['content']
            if not isinstance(content,str) or len(content.encode())>262144 or '\0' in content:
                raise PermissionError('Invalid write content')
            target.parent.mkdir(parents=True,exist_ok=True)
            # Revalidate after mkdir and close/fsync before tool completion.
            target=repo.file(p)
            with target.open('wb') as f:f.write(content.encode());f.flush();os.fsync(f.fileno())
            return {'written':p,'sha256':digest(target.read_bytes())}
        if tool=='poc_run_public_tests' and not args:
            result=self.runner.run(repo.runtime.argv)
            repo.state()
            return {**result,'framework':'pytest'}
        raise PermissionError('Tool/arguments denied')

    def mutation_allowed(self,tool,args):
        """Side-effect-free authorization for a controller stop BEFORE mutation."""
        import copy
        try:
            if not isinstance(args,dict):return False
            repo=copy.copy(self.repository);relative=args['path']
            if tool=='replace_text' and self.localized:
                if set(args)!={'path','old_text','new_text','expected_sha256'} or relative not in repo.paths or not repo.writable(relative):return False
                data=self.bytes(relative);data.decode('utf-8');old,new=args['old_text'],args['new_text']
                if digest(data)!=args['expected_sha256'] or not all(isinstance(s,str) and '\0' not in s for s in (old,new)) or not old:return False
                needle=old.encode();first=data.find(needle)
                return first>=0 and data.find(needle,first+1)<0 and max(len(needle),len(new.encode()))<=262144 and len(data)-len(needle)+len(new.encode())<=self.file_cap
            if tool=='poc_write_file' and set(args)=={'path','content','expected_sha256'}:
                repo.prepare_write(relative);target=repo.file(relative)
                if self.localized and target.exists():return False
                old=target.read_bytes() if target.exists() else None
                return args['expected_sha256']==(digest(old) if old is not None else None) and isinstance(args['content'],str) and '\0' not in args['content'] and len(args['content'].encode())<=262144
        except (ValueError,PermissionError,KeyError,TypeError,FileNotFoundError,UnicodeError):return False
        return False

    def dispatch(self, tool, arguments):
        self.repository.state()
        self.active+=1
        try:
            if not isinstance(arguments,dict):raise PermissionError('Object arguments required')
            data=self.execute(tool,arguments)
            self.repository.state()
            self.actions.append({'tool':tool,'success':True})
            return {'success':True,'contentItems':[{'type':'inputText','text':json.dumps(data,ensure_ascii=False)}]}
        except (PermissionError,ValueError,KeyError,UnicodeError,FileNotFoundError):
            self.actions.append({'tool':tool,'success':False})
            return {'success':False,'contentItems':[{'type':'inputText','text':'DENIED: outside task capabilities or stale/invalid arguments'}]}
        finally:self.active-=1

    def close(self):
        self.runner.assert_stopped()
