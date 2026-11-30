"""Five opt-in mechanisms, reusing legacy immutable records/index/budget/freshness."""
from dataclasses import dataclass,replace
import json
from memory import MemoryRecord,Store,canonical,digest,Config,Policy,Query,ToolEvent
from memory.state import validity
from memory.budget import block,Delivery
from memory.policies import render
from memory.schema import safe_record_content
from .observations import ObservationLedger,source_observation
from .extraction import partition,patch_units,diagnostic_partition


@dataclass(frozen=True)
class Switches:
    Q:bool=True
    S:bool=True
    N:bool=True
    D:bool=True
    C:bool=True
    def __post_init__(self):
        if any(type(getattr(self,key)) is not bool for key in 'QSNDC'):raise ValueError('Boolean mechanism switches required')


@dataclass(frozen=True)
class Store03:
    task_id:str
    checkpoint_id:str
    records:tuple
    metadata_json:str
    version:str='ach-v0.3'
    def __post_init__(self):
        object.__setattr__(self,'records',tuple(self.records));safe_record_content(self.metadata_json)
        Store(self.task_id,self.checkpoint_id,self.records)
        if self.version!='ach-v0.3':raise ValueError('Store version mismatch')
        records={r.id:r for r in self.records};metadata=json.loads(self.metadata_json)
        if not isinstance(metadata,dict) or set(metadata)-set(records):raise ValueError('Unbound record metadata')
        for rid,meta in metadata.items():
            r=records[rid];body=json.loads(r.content)
            for u in meta.get('units',[]):
                if u.get('path') and u['path'] not in r.files:raise ValueError('Cross-scope unit')
                if u.get('text','') not in body.get('excerpt',''):raise ValueError('Unit is not observed extract')
                if u.get('known') and source_observation(u.get('path'),u.get('revision'),u.get('start'),u.get('end'),u['text'],known=True) is None:raise ValueError('Invalid source proof')
                if u.get('known') and dict(r.dependencies).get(u.get('path'))!=u.get('revision'):raise ValueError('Unit revision differs from provenance')
    @property
    def address(self):return digest(self)
    @property
    def metadata(self):return json.loads(self.metadata_json)
    def jsonl(self):return ''.join(canonical(r)+'\n' for r in self.records)
    def manifest(self):return {'task_id':self.task_id,'checkpoint_id':self.checkpoint_id,'metadata_json':self.metadata_json,'version':self.version,'address':self.address}
    @classmethod
    def load(cls,text,manifest):
        result=cls(manifest['task_id'],manifest['checkpoint_id'],tuple(MemoryRecord(**json.loads(x)) for x in text.splitlines() if x),manifest['metadata_json'],manifest['version'])
        if result.address!=manifest['address']:raise ValueError('Store seal mismatch')
        return result


def observed_sources(event, metadata):
    if event.tool!='read_file' or event.outcome!='success':return []
    if 'segments' in metadata:
        result=[];lines=event.text.splitlines(keepends=True)
        for s in metadata['segments']:
            if type(event.start_line) is not int or type(event.end_line) is not int or type(s.get('start')) is not int or type(s.get('end')) is not int:continue
            if not event.start_line<=s['start']<=s['end']<=event.end_line:continue
            lo,hi=s['start']-event.start_line,s['end']-event.start_line+1
            if hi>len(lines) or ''.join(lines[lo:hi])!=s.get('text'):continue
            o=source_observation(event.file,event.after_hash,s['start'],s['end'],s['text'],known=True)
            if o:result.append(o)
        return result
    # Historic ranges alone are insufficient: retained bytes must equal raw payload.
    known=metadata.get('truncated_or_sanitized') is False and metadata.get('observed_payload_hash')==digest(event.text.encode())
    o=source_observation(event.file,event.after_hash,event.start_line,event.end_line,event.text,known=known)
    return [o] if o else []


def extract03(events,*,task_id,checkpoint_id,barrier,allowed_paths,metadata=None,switches=Switches(),cap=2400):
    from memory import extract
    events=list(events);metadata=metadata or {}
    if type(barrier) is not int or barrier<0:raise ValueError('Explicit extraction barrier required')
    # Legacy extractor supplies strict safety/scope/event ordering validation.
    legacy=extract(events,task_id=task_id,checkpoint_id=checkpoint_id,barrier=barrier,allowed_paths=allowed_paths)
    extras={};records=[]
    if not switches.S:
        for r in legacy.records:
            body=json.loads(r.content);e=next(e for e in events if e.event_id==r.source_event_ids[0]);sources=observed_sources(e,metadata.get(e.event_id,{}));a,b=body.get('start_line'),body.get('end_line')
            known=type(a) is int and type(b) is int and any(o['start']<=a<=b<=o['end'] and ''.join(o['text'].splitlines(True)[a-o['start']:b-o['start']+1])==body['excerpt'] for o in sources)
            unit={'role':'source' if r.kind=='file_observation' else 'patch_relation' if r.kind=='modification' else 'diagnostic','path':e.file,'revision':e.after_hash,'start':body.get('start_line'),'end':body.get('end_line'),'text':body['excerpt'],'known':known}
            extras[r.id]={'units':[unit],'certificate':metadata.get(e.event_id,{}).get('patch_certificate'),'diagnostic':metadata.get(e.event_id,{}).get('diagnostic',{}),'outcome':e.outcome}
        return Store03(task_id,checkpoint_id,legacy.records,canonical(extras))
    seen=set()
    for e in events:
        if e.event_id>barrier or e.tool=='list_files':continue
        if e.event_id in seen:continue
        seen.add(e.event_id)
        kind='agent_statement' if e.tool=='agent_message' else 'tool_error' if e.outcome in ('denied','not_run','infra_error') else 'file_observation' if e.tool=='read_file' else 'modification' if e.tool=='write_file' else 'test_result'
        source='agent_message' if kind=='agent_statement' else 'broker_diff' if kind=='modification' else 'broker_output'
        meta=dict(metadata.get(e.event_id,{}));observations=observed_sources(e,meta)
        segments=[(o['text'],o['start'],True) for o in observations] or [(e.text,None,False)]
        ordinal=0
        for text,start,known in segments:
            pieces=list(partition(text,cap)) if kind=='file_observation' else list(diagnostic_partition(text,cap,patch=kind=='modification'))
            if not pieces:pieces=[(0,0,'',False,'EMPTY')]
            for lo,hi,piece,complete,method in pieces:
                if ordinal>=10000 or e.event_id>=1000000:raise ValueError('Legacy-compatible ID capacity')
                rid=f'm{e.event_id:06}c{ordinal:04}';ordinal+=1
                role='source' if kind=='file_observation' else 'patch_relation' if kind=='modification' else 'diagnostic'
                unit={'role':role,'path':e.file,'revision':e.after_hash,'start':start+lo if start is not None else None,'end':start+hi-1 if start is not None else None,'text':piece,'known':known and bool(piece),'completeness':'COMPLETE_BLOCK' if complete else 'PARTIAL','gap_status':'KNOWN_SEGMENTS' if observations else 'UNKNOWN'}
                body={'tool':e.tool,'outcome':e.outcome,'command_id':e.command_id,'path':e.file,'before_hash':e.before_hash,'after_hash':e.after_hash,'excerpt':piece,'start_line':unit['start'],'end_line':unit['end'],'parent':f'trace:{e.event_id}','chunk':ordinal-1}
                deps=e.dependencies or (((e.file,e.after_hash),) if e.file and e.after_hash else ())
                r=MemoryRecord(rid,kind,canonical(body),(e.event_id,),source,(e.file,) if e.file else (),(),e.test_ids,e.error_signatures,deps,workspace_digest=e.workspace_digest if kind=='test_result' else None,sequence=e.event_id,raw_ref=f'trace:{e.event_id}:{ordinal-1}',truncated=e.truncated or not complete)
                cert=meta.get('patch_certificate') if not e.truncated else None
                if cert and piece!=e.text:
                    cert={**cert,'parent_diff_hash':cert.get('diff_hash'),'diff_hash':digest(piece.encode())} if method=='OBSERVED_HUNK' and cert.get('diff_hash')==digest(e.text.encode()) else None
                only_markers=not known and bool(piece.strip()) and all(lo+i in meta.get('marker_lines',[]) for i,line in enumerate(piece.splitlines(True)) if line.strip())
                records.append(r);extras[rid]={'units':[unit],'extraction':method,'certificate':cert,'diagnostic':meta.get('diagnostic',{}),'outcome':e.outcome,'sanitization_only':only_markers,'gap_status':'KNOWN_SEGMENTS' if observations else 'UNKNOWN','observed_offsets':[lo,hi]}
    # Preserve archival history unchanged and explicitly retrievable.
    records.extend(r for r in legacy.records if r.kind=='history')
    for r in records:
        if r.kind=='history':
            body=json.loads(r.content);extras[r.id]={'units':[{'role':'diagnostic','text':body.get('excerpt',''),'known':False}],'outcome':body.get('outcome'),'gap_status':'UNKNOWN'}
    # Exact semantic source aliases are coalesced across events, not revisions.
    merged={};final=[]
    for r in records:
        u=extras.get(r.id,{}).get('units',[])
        key=digest((r.kind,u,r.dependencies)) if r.kind=='file_observation' and u and u[0]['known'] else r.id
        if key in merged:
            idx=merged[key];old=final[idx];final[idx]=replace(old,source_event_ids=(*old.source_event_ids,*r.source_event_ids));extras[old.id].setdefault('aliases',[]).append(r.id)
            extras.pop(r.id,None)
        else:merged[key]=len(final);final.append(r)
    return Store03(task_id,checkpoint_id,tuple(final),canonical(extras))


def quality(record,meta):
    body=json.loads(record.content);text=body.get('excerpt','');diag=meta.get('diagnostic',{})
    if diag.get('reason_code') and diag.get('executed') is not None:return 'KEEP'
    if record.kind=='test_result' and body.get('outcome') in ('pass','fail') and body.get('command_id') and (record.workspace_digest or record.test_ids or record.error_signatures):return 'KEEP'
    if not text.strip():return 'EMPTY'
    if meta.get('sanitization_only'):return 'SANITIZATION_ONLY'
    if meta.get('diagnostic',{}).get('transport_header_only') is True:return 'NON_OBSERVATION_HEADER'
    if meta.get('outcome',body.get('outcome')) in ('denied','not_run') and text.strip() in ('Tool denied; not executed','DENIED: outside task capabilities or stale/invalid arguments'):
        return 'GENERIC_DENIAL'
    return 'UNKNOWN'


class Policy03(Policy):
    def __init__(self,name,store,l1,state,config,*,task_id,checkpoint_id,switches=Switches()):
        if not isinstance(store,Store03):raise ValueError('Explicit v0.3 store required')
        super().__init__(name,store,l1,state,replace(config,version='ach-v0.3'),task_id=task_id,checkpoint_id=checkpoint_id)
        if name not in ('M1','B4'):raise ValueError('v0.3 supports M1/B4 adapters only')
        if l1.referenced_ids:raise ValueError('Common v0.3 L1 requires no legacy record references')
        self.switches=switches;self.meta=store.metadata;self.store_address=store.address;self.observations=ObservationLedger();self.proofs=[];self.current=[];self.pending_sources={};self.pending_units={};self.pending_facts={};self.capture_metadata={}

    def unit_fact(self,r,unit):
        return {'kind':'memory_unit','task':self.store.task_id,'checkpoint':self.store.checkpoint_id,'events':r.source_event_ids,'unit':unit}

    def _view(self,r,event):
        meta=self.meta.get(r.id,{});body=json.loads(r.content)
        units=meta.get('units') or [{'role':'diagnostic','text':body.get('excerpt',''),'known':False}]
        if self.switches.D and r.kind=='modification':
            normalized=patch_units(body.get('excerpt',''),body.get('path'),body.get('after_hash'),meta.get('certificate'))
            if normalized is None:self.proofs.append({'id':r.id,'proof':'UNKNOWN','mechanism':'D'})
            else:units=normalized
        kept=[]
        for unit in units:
            if self.switches.D and unit.get('role') in ('patch_before','patch_relation') and self.observations.has_fact(self.unit_fact(r,unit)):
                self.proofs.append({'id':r.id,'mechanism':'D','proof':'COVERED_SAME_EVENT_FACT'});continue
            active=unit.get('role')=='source' or unit.get('role')=='patch_after' and self.switches.D
            proof=self.observations.coverage(unit,self.current,include_previous=self.switches.N) if active else 'UNKNOWN'
            self.proofs.append({'id':r.id,'mechanism':'N' if unit.get('role')=='source' else 'D','proof':proof})
            if proof!='COVERED':kept.append(unit)
        return kept

    def _wire(self,r,units):
        state=validity(r,self.state)
        if not self.switches.C:
            body=json.loads(r.content)
            value=render(replace(r,content=canonical({'units':units,'outcome':body.get('outcome'),'command_id':body.get('command_id'),'diagnostic':self.meta.get(r.id,{}).get('diagnostic',{})})),self.state)
            return value
        value={'id':r.id,'kind':r.kind,'path':list(r.files),'state':state,'span_basis':'historical','partial':r.truncated,'source':'agent_unverified' if r.source_kind=='agent_message' else 'tool_evidence','units':[{**{k:v for k,v in u.items() if k in ('role','text','start','end')},'coverage_metadata':'KNOWN' if u.get('known') else 'UNKNOWN'} for u in units],'outcome':json.loads(r.content).get('outcome'),'command':json.loads(r.content).get('command_id'),'scope_revision':r.workspace_digest if r.kind=='test_result' else None,'test_ids':r.test_ids,'error_signatures':r.error_signatures,'event':r.source_event_ids[0]}
        if self.meta.get(r.id,{}).get('diagnostic'):value['diagnostic']=self.meta[r.id]['diagnostic']
        return value

    def request(self,request_id,mode,query=Query(),event=None):
        if mode=='initial':return super().request(request_id,mode,query,event)
        if mode not in ('auto','explicit'):raise ValueError('Invalid retrieval mode')
        if len(query.text)>self.config.query_char_cap or len(query.failure_text)>self.config.query_char_cap:raise ValueError('Query cap')
        if any(p not in dict(self.state.manifest) for p in query.files):raise ValueError('Unauthorized query path')
        if mode=='explicit' and not query.record_id and not query.text.strip():raise ValueError('Empty query')
        fingerprint=digest((mode,query,event,self.state.revision,self.switches))
        with self.ledger.lock:
            old=self.ledger.entries.get(request_id)
            if old and old[2]!='failed':
                if old[0]!=fingerprint:raise ValueError('Request ID conflict')
                return old[1]
            envelope=lambda values:block({'schema':'ach03','store':self.store_address,'records':values})
            candidates=[]
            for i,r in enumerate(self.store.records):
                raw=self.index.score(i,query.text);L=raw/(raw+1);state=validity(r,self.state);exact_file=bool(set(query.files)&set(r.files));failure=bool(set(query.test_ids)&set(r.test_ids) or set(query.error_signatures)&set(r.error_signatures));E=int(exact_file or failure);V=1 if state=='current_match' else .5 if state=='unknown' and r.source_kind!='agent_message' else 0
                C=min(1,len(block({'records':[render(r,self.state)]}).encode())/self.config.record_scale_bytes);score=.5*L+.35*E+.15*V-.10*C;reason=''
                if query.record_id and r.id!=query.record_id:reason='id_mismatch'
                elif not query.record_id and r.id in self.ledger.unavailable:reason='delivered_or_reserved'
                elif mode=='auto' and state=='stale':reason='stale'
                elif not query.record_id and not (E or raw>0):reason='irrelevant'
                elif mode=='auto' and r.kind not in ('file_observation','modification','test_result','tool_error'):reason='not_proactive_kind'
                elif mode=='auto' and (event is None or not self.should_trigger(event)):reason='no_trigger'
                elif mode=='auto' and event.tool=='read_file' and not (exact_file or failure):reason='read_requires_exact_tag'
                elif mode=='auto' and event.tool=='public_tests' and not (failure or self.index.score(i,query.failure_text)>0):reason='failure_text_not_relevant'
                elif mode=='auto' and score<self.config.auto_threshold:reason='below_threshold'
                q=quality(r,self.meta.get(r.id,{}))
                if not reason and mode=='auto' and self.switches.Q and q not in ('KEEP','UNKNOWN'):reason='Q:'+q
                units=self._view(r,event) if not reason and mode=='auto' else self.meta.get(r.id,{}).get('units',[{'role':'diagnostic','text':json.loads(r.content).get('excerpt',''),'known':False}])
                if not reason and not units:reason='covered_units'
                wire=self._wire(r,units) if not reason else None
                if not reason and len(envelope([wire]).encode())>self.config.max_record_bytes:reason='record_oversize'
                self.audit.append({'id':r.id,'mode':mode,'score':score,'L':L,'E':E,'V':V,'C':C,'validity':state,'reason':reason,'quality':q})
                if not reason:candidates.append((score,r.sequence,r.id,r,units,wire))
            chosen=[];ids=[];sources=[];raw_bytes=0;unit_views={};cap=min(self.config.max_event_memory_bytes,self.ledger.remaining)
            for _,_,rid,r,units,wire in sorted(candidates,key=lambda x:(-x[0],-x[1],x[2])):
                if mode=='auto' and sources and self.switches.N:
                    current=self.current
                    try:
                        self.current=[*current,*sources];units=self._view(r,event)
                    finally:self.current=current
                    if not units:self.audit.append({'id':rid,'packing_reason':'same_packet_covered'});continue
                    wire=self._wire(r,units)
                if len(chosen)>=self.config.max_records_per_event or len(envelope([*chosen,wire]).encode())>cap:self.audit.append({'id':rid,'packing_reason':'event_total_or_count_cap'});continue
                chosen.append(wire);ids.append(rid);raw_bytes+=sum(len(u['text'].encode()) for u in units)
                unit_views[rid]=units
                for u in units:
                    if u.get('known') and u.get('role') in ('source','patch_after'):
                        o=source_observation(u['path'],u['revision'],u['start'],u['end'],u['text'],known=True)
                        if o:sources.append(o)
                self.audit.append({'id':rid,'packing_reason':'selected'})
            payload=envelope(chosen) if chosen else '';status='' if payload or mode=='auto' else 'NO_ADDITIONAL_MEMORY'
            if mode=='explicit' and not payload and self.ledger.remaining<len(envelope([]).encode()):status='BUDGET_EXHAUSTED'
            d=Delivery(request_id,payload,tuple(ids),status,raw_bytes);self.ledger.reserve(fingerprint,d);self.pending_sources[request_id]=sources;self.pending_units[request_id]=unit_views
            byid={r.id:r for r in self.store.records}
            self.pending_facts[request_id]=[self.unit_fact(byid[rid],u) for rid,units in unit_views.items() for u in units]
            return d

    def on_tool_completed(self,request_id,event):
        self.current=[]
        if event.tool=='read_file':
            meta=self.capture_metadata.get('current',{})
            # A normal response in this packet may suppress itself before ACK.
            self.current=meta.get('sources',[])
        return self.request(request_id,'auto',event.query,event)
