"""Receipt-backed observations; no mtime cache or inferred missing content."""
import re
import copy
import bisect
from collections import defaultdict
from threading import RLock
from memory import digest
from memory.schema import path, safe_record_content


def source_observation(p, revision, start, end, text, *, known=False):
    path(p);safe_record_content(__import__('json').dumps(text))
    if not known or type(start) is not int or type(end) is not int or start<1 or end<start:
        return None
    if not revision or not re.fullmatch(r'sha256:[a-f0-9]{64}',revision) or len(text.splitlines(keepends=True))!=end-start+1:return None
    return {'path':p,'revision':revision,'start':start,'end':end,'text':text}


class ObservationLedger:
    def __init__(self, max_bytes=16_000_000):
        if type(max_bytes) is not int or max_bytes<=0:raise ValueError('Positive observation cap')
        self.max_bytes=max_bytes;self.bytes=0;self.fact_bytes=0;self.sources=[];self.facts=[];self.keys=set();self.evictions=0;self.epoch=0
        self.intervals=defaultdict(list);self.lock=RLock()

    def confirm(self, sources=(), facts=()):
        with self.lock:self._confirm(sources,facts)

    def _confirm(self,sources,facts):
        for fact in facts:
            fact=copy.deepcopy(fact)
            key=digest(fact)
            if key not in self.keys:
                self.facts.append({'epoch':self.epoch,'fingerprint':key,'fact':fact});self.keys.add(key);self.fact_bytes+=len(__import__('memory').canonical(fact).encode())
        for source in sources:
            if source is None:continue
            source=copy.deepcopy(source)
            if source_observation(source['path'],source['revision'],source['start'],source['end'],source['text'],known=True) is None:raise ValueError('Invalid confirmed observation')
            key=digest(source)
            if key in self.keys:continue
            self.keys.add(key);self.sources.append(source);self.bytes+=len(source['text'].encode())
            bisect.insort(self.intervals[(source['path'],source['revision'])],(source['start'],key,source))
        while self.bytes>self.max_bytes and self.sources:
            old=self.sources.pop(0);self.bytes-=len(old['text'].encode());self.keys.discard(digest(old));self.evictions+=1
            self.intervals[(old['path'],old['revision'])].remove((old['start'],digest(old),old))
        # Bound metadata too; losing a proof can only increase future retrieval.
        while self.facts and (len(self.facts)>10000 or self.bytes+self.fact_bytes>self.max_bytes):
            old=self.facts.pop(0);self.keys.discard(old['fingerprint']);self.fact_bytes-=len(__import__('memory').canonical(old['fact']).encode());self.evictions+=1

    def reset_epoch(self):
        with self.lock:
            self.epoch+=1;self.sources.clear();self.facts.clear();self.keys.clear();self.intervals.clear();self.bytes=0;self.fact_bytes=0

    def has_fact(self,fact):
        with self.lock:return digest(fact) in self.keys

    def coverage(self, unit, current=(), *, include_previous=True):
        if not unit.get('known') or unit.get('role') not in ('source','patch_after'):return 'UNKNOWN'
        start,end=unit.get('start'),unit.get('end')
        if type(start) is not int or type(end) is not int or start<1 or end<start or not unit.get('text') or not unit.get('path') or not unit.get('revision'):return 'UNKNOWN'
        target=unit['text'].splitlines(keepends=True)
        if len(target)!=end-start+1:return 'UNKNOWN'
        observed={};conflicts=set()
        with self.lock:
            intervals=self.intervals.get((unit['path'],unit['revision']),[])
            upto=bisect.bisect_right(intervals,(end,'\uffff'))
            prior=[o for _,_,o in intervals[:upto] if o['end']>=start] if include_previous else []
        for o in [*prior,*current]:
            if o is None or (o['path'],o['revision'])!=(unit['path'],unit['revision']):continue
            for n,line in enumerate(o['text'].splitlines(keepends=True),o['start']):
                if n<start or n>end:continue
                if n in observed and observed[n]!=line:conflicts.add(n)
                observed[n]=line
        if any(n in conflicts for n in range(start,end+1)):return 'UNKNOWN'
        return 'COVERED' if all(observed.get(n)==line for n,line in enumerate(target,start)) else 'NOT_PROVEN_COVERED'
