"""Deterministic extractive partition; never reads repository files."""
import ast
import re
import textwrap
import bisect
import io
import tokenize

MAX_PARSE_BYTES=16384
MAX_AST_NODES=8192
MAX_AST_DEPTH=128


def partition(text, cap=2400):
    if type(cap) is not int or cap<=0:raise ValueError('Positive extraction cap required')
    lines=text.splitlines(keepends=True);nodes={};parsed=False
    sizes=[0]
    for line in lines:sizes.append(sizes[-1]+len(line.encode()))
    if sizes[-1]<=MAX_PARSE_BYTES:
        try:
            tree=ast.parse(textwrap.dedent(text));parsed=True
            stack=[(tree,0)];count=0
            while stack:
                node,depth=stack.pop();count+=1
                if count>MAX_AST_NODES or depth>MAX_AST_DEPTH:raise ValueError('AST resource cap')
                if isinstance(node,ast.stmt) and getattr(node,'end_lineno',None):
                    start=min([node.lineno,*[d.lineno for d in getattr(node,'decorator_list',[])]])-1
                    nodes.setdefault(start,[]).append(node.end_lineno)
                stack.extend((child,depth+1) for child in ast.iter_child_nodes(node))
        except (SyntaxError,ValueError,RecursionError,MemoryError):nodes={};parsed=False
    boundaries=sorted(nodes)
    if not parsed and sizes[-1]<=MAX_PARSE_BYTES:
        # Tokenizer is bounded and never executes source; incomplete lexical
        # groups remain explicitly partial and return the original whole lines.
        try:
            for token in tokenize.generate_tokens(io.StringIO(text).readline):
                if token.type in (tokenize.NEWLINE,tokenize.DEDENT):
                    boundaries.append(min(len(lines),token.end[0]))
        except (tokenize.TokenError,IndentationError,SyntaxError):pass
        boundaries=sorted(set(boundaries))
    pos=0
    while pos<len(lines):
        if len(lines[pos].encode())>cap:
            yield pos,pos+1,'',False,'OVERLONG_LINE';pos+=1;continue
        options=[end for end in nodes.get(pos,[]) if sizes[end]-sizes[pos]<=cap]
        if options:
            end=max(options);complete=True
        else:
            end=pos;size=0
            # Never merge a prefix across the start of a later AST statement.
            idx=bisect.bisect_right(boundaries,pos)
            boundary=boundaries[idx] if idx<len(boundaries) else len(lines)
            while end<boundary and size+len(lines[end].encode())<=cap:
                size+=len(lines[end].encode());end+=1
            complete=False
        yield pos,end,''.join(lines[pos:end]),complete,'AST' if parsed else 'PARTIAL_FALLBACK';pos=end


def diagnostic_partition(text,cap=2400,patch=False):
    """Bounded exact observed blocks, separating complete unified hunks."""
    if not patch:
        lines=text.splitlines(keepends=True);starts=[(0,'DIAGNOSTIC_LINES')]
        for i,line in enumerate(lines):
            stripped=line.lstrip();kind=None
            if 'short test summary info' in line or stripped.startswith(('FAILED ','ERROR ','FAIL:','ERROR:')):kind='TEST_SUMMARY'
            elif stripped.startswith(('Traceback (most recent call last):','File "')):kind='TRACEBACK_FRAME'
            elif stripped.startswith('E   '):kind='ERROR_DIAGNOSTIC'
            if kind and (kind!=starts[-1][1] or kind=='TRACEBACK_FRAME'):
                if i==starts[-1][0]:starts[-1]=(i,kind)
                else:starts.append((i,kind))
        for (a,kind),(b,_) in zip(starts,[*starts[1:],(len(lines),'')]):
            for lo,hi,piece,_,_ in partition(''.join(lines[a:b]),cap):
                yield a+lo,a+hi,piece,bool(piece),kind
        return
    lines=text.splitlines(keepends=True)
    boundaries=[0,*[i for i,line in enumerate(lines) if line.startswith('@@ ') and i>0],len(lines)]
    # Attach file headers to first hunk, without copying or inventing bytes.
    if len(boundaries)>2 and all(line.startswith(('--- ','+++ ')) for line in lines[:boundaries[1]]):boundaries.pop(1)
    for a,b in zip(boundaries,boundaries[1:]):
        segment=''.join(lines[a:b])
        if len(segment.encode())<=cap:yield a,b,segment,True,'OBSERVED_HUNK'
        else:
            for lo,hi,piece,_,_ in partition(segment,cap):yield a+lo,a+hi,piece,False,'PARTIAL_HUNK'


def patch_units(text,p,revision,certificate):
    """Certificate must come from capture of actual before/after bytes, not guesses."""
    from memory import digest
    if not certificate or certificate.get('verified_apply') is not True or certificate.get('diff_hash')!=digest(text.encode()) or certificate.get('after_hash')!=revision:return None
    lines=text.splitlines(keepends=True);out=[];i=0
    while i<len(lines):
        m=re.fullmatch(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[^\r\n]*[\r\n]*',lines[i])
        if not m:i+=1;continue
        old_expected=int(m[2] or 1);new_expected=int(m[4] or 1);start=int(m[3]);old_start=int(m[1]);i+=1;old=0;new=0;after=[];removed=[]
        if old_expected and old_start<1 or new_expected and start<1:return None
        while i<len(lines) and not lines[i].startswith('@@ '):
            line=lines[i]
            if not line or line[0] not in ' +-':return None
            if line[0]=='-':removed.append((old_start+old,line[1:]))
            if line[0] in ' -':old+=1
            if line[0] in ' +':new+=1;after.append(line[1:])
            i+=1
        if (old,new)!=(old_expected,new_expected):return None
        if after:out.append({'role':'patch_after','path':p,'revision':revision,'start':start,'end':start+new-1,'text':''.join(after),'known':True})
        if removed:
            before_hash=certificate.get('before_hash')
            if not isinstance(before_hash,str) or not re.fullmatch(r'sha256:[a-f0-9]{64}',before_hash):return None
            groups=[]
            for n,line in removed:
                if groups and groups[-1][-1][0]+1==n:groups[-1].append((n,line))
                else:groups.append([(n,line)])
            for group in groups:out.append({'role':'patch_before','path':p,'revision':before_hash,'start':group[0][0],'end':group[-1][0],'text':''.join(line for _,line in group),'known':True})
    return out or None
