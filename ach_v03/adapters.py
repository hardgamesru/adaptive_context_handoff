import copy
import difflib
import json
from memory import canonical,digest
from memory.schema import safe_record_content
from ach.capture import Capture
from ach.broker import IntegratedBroker
from ach.transport import Transport
from ach.session import Session
from memory_v03.core import observed_sources


def admissible_normal(raw):
    """Keep admissible exact values/lines; never store a secret-bearing packet."""
    try:
        safe_record_content(raw)
        return raw,True
    except ValueError:pass
    def project(value):
        if isinstance(value,str):
            retained=[]
            for line in value.splitlines(keepends=True):
                try:safe_record_content(json.dumps(line));retained.append(line)
                except ValueError:retained.append('[inadmissible observation line omitted]\n')
            return ''.join(retained)
        if isinstance(value,list):return [project(x) for x in value]
        if isinstance(value,dict):return {project(k):project(v) for k,v in value.items()}
        return value
    try:value=json.loads(raw)
    except (ValueError,RecursionError):value=raw
    return canonical(project(value)),False


class Capture03(Capture):
    """Additional sidecar metadata; legacy capture and normal result unchanged."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.coverage_metadata=True;self.metadata={}
    def completed(self,tool,arguments,response,before):
        event=super().completed(tool,arguments,response,before)
        if event is None:return None
        meta={}
        if tool=='poc_read_file' and response.get('success'):
            data=json.loads(response['contentItems'][0]['text']);raw=data['content'];segments=[]
            # Only positional equality against retained lines certifies a segment.
            # No fuzzy remapping when sanitization changes line layout.
            actual=raw.splitlines(keepends=True);clean=event.text.splitlines(keepends=True)
            integrity=(data.get('sha256')==event.after_hash and data.get('returned_sha256')==digest(raw.encode()) and data.get('returned_bytes')==len(raw.encode()))
            if integrity and len(actual)==len(clean):
                start=None
                for i in range(len(actual)+1):
                    equal=i<len(actual) and actual[i]==clean[i]
                    if equal and start is None:start=i
                    if not equal and start is not None:
                        segments.append({'start':data['start_line']+start,'end':data['start_line']+i-1,'text':''.join(clean[start:i])});start=None
            markers=('[inadmissible line omitted]','[capture truncated or sanitized]','[overlong line omitted]')
            marker_lines=[i for i,line in enumerate(clean) if line.strip() in markers and (i>=len(actual) or actual[i]!=line)]
            meta={'segments':segments,'marker_lines':marker_lines,'declared_range':[data['start_line'],data['end_line']],'integrity':'VERIFIED' if integrity else 'UNKNOWN','truncated_or_sanitized':raw!=event.text,'observed_payload_hash':digest(raw.encode()),'gap_status':'NONE' if raw==event.text else 'SANITIZED_OR_TRUNCATED'}
            if not raw and integrity:
                meta['diagnostic']={'reason_code':'empty_range','executed':True,'operation':tool,'requested_range':[arguments.get('start_line',1),arguments.get('end_line',200)],'returned_range':[data['start_line'],data['end_line']],'total_lines':data.get('total_lines')}
        if tool in ('replace_text','poc_write_file') and response.get('success'):
            old=arguments['_before_text'];new=self.repository.file(arguments['path']).read_bytes().decode('utf8')
            diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=arguments['path'],tofile=arguments['path']))
            if event.text==diff and not event.truncated and event.after_hash==digest(new.encode()) and event.before_hash in (None,digest(old.encode())):
                meta['patch_certificate']={'verified_apply':True,'diff_hash':digest(diff.encode()),'before_hash':event.before_hash,'after_hash':event.after_hash}
        self.metadata[event.event_id]=meta
        with (self.directory/'capture_v03.jsonl').open('a',encoding='utf8') as f:f.write(canonical({'event_id':event.event_id,**meta})+'\n')
        return event


class Broker03(IntegratedBroker):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.packet_observations={}
        if self.policy:
            self.policy.capture_metadata={}
            # Capture completed runs before the existing broker calls policy hooks.
            original=self.capture.completed
            def completed(*a,**kw):
                e=original(*a,**kw)
                if e:
                    meta=getattr(self.capture,'metadata',{}).get(e.event_id,{})
                    self.policy.capture_metadata['current']={'sources':observed_sources(e,meta)}
                return e
            self.capture.completed=completed
    def dispatch(self,request_id,tool,arguments):
        before=len(self.capture.events)
        response=super().dispatch(request_id,tool,arguments)
        if request_id not in self.packet_observations:
            events=self.capture.events[before:];sources=[]
            for e in events:sources.extend(observed_sources(e,getattr(self.capture,'metadata',{}).get(e.event_id,{})))
            raw=response['contentItems'][0]['text']
            normal,complete=admissible_normal(raw)
            self.packet_observations[request_id]={'sources':sources,'facts':[{'tool':tool,'normal':normal,'complete':complete,'content_hash':digest(raw.encode())}],'capture_events':[e.event_id for e in events]}
        return response


class Transport03(Transport):
    def __init__(self,integrated):
        super().__init__(integrated);self.observation_pending={};self.observation_receipts=[]
    def initial(self,*args,**kwargs):
        content=super().initial(*args,**kwargs)
        self.pending[args[0] if args else kwargs['request_id']].setdefault('epoch',self.policy.observations.epoch)
        return content
    def bind_tool(self,request_id,thread_id,turn_id,call_id,tool,response):
        expected={'thread':thread_id,'turn':turn_id,'call':call_id,'tool':tool,'content':copy.deepcopy(response['contentItems']),'committed':False,'epoch':self.policy.observations.epoch}
        old=self.observation_pending.get(request_id)
        if old and any(old[k]!=expected[k] for k in ('thread','turn','call','tool','content')):raise ValueError('Observation request scope conflict')
        super().bind_tool(request_id,thread_id,turn_id,call_id,tool,response)
        self.observation_pending.setdefault(request_id,expected)
    def observe(self,message):
        super().observe(message)
        if message.get('method')!='item/completed':return
        p=message.get('params',{});item=p.get('item',{})
        if item.get('type')=='contextCompaction':
            # Only a completed item scoped to this transport's active session.
            scopes={(x['thread'],x['turn']) for x in [*self.pending.values(),*self.observation_pending.values()]}
            if (p.get('threadId'),p.get('turnId')) in scopes:self.reset_context_epoch()
            return
        for rid,expected in self.pending.items():
            if expected['kind']=='initial' and self.policy.ledger.entries[rid][2]=='confirmed' and not expected.get('observed'):
                if expected.get('epoch')==self.policy.observations.epoch:self.policy.observations.confirm(facts=[{'kind':'initial_memory','payload':expected['delivery'].payload,'scope':{'thread':expected['thread'],'turn':expected['turn']}}])
                expected['observed']=True
        for rid,expected in self.observation_pending.items():
            if expected['committed'] or (p.get('threadId'),p.get('turnId'),item.get('id'),item.get('tool'))!=(expected['thread'],expected['turn'],expected['call'],expected['tool']):continue
            if item.get('type')!='dynamicToolCall' or item.get('status') not in ('completed','failed') or item.get('contentItems')!=expected['content']:continue
            packet=self.broker.packet_observations.get(rid,{'sources':[],'facts':[]})
            active=expected['epoch']==self.policy.observations.epoch
            if active:
                facts=[*packet['facts'],{'kind':'receipt','request':rid,'thread':expected['thread'],'turn':expected['turn'],'call':expected['call'],'content_hash':digest(expected['content'])}]
                delivery=self.broker.deliveries.get(rid)
                if delivery:facts.extend([{'kind':'memory','request':rid,'payload':delivery.payload},*self.policy.pending_facts.get(rid,[])])
                self.policy.observations.confirm([*packet['sources'],*self.policy.pending_sources.get(rid,[])],facts)
            expected['committed']=True;self.observation_receipts.append({'request':rid,'status':'confirmed' if active else 'inactive_epoch','source_count':len(packet['sources']),'fact_count':len(packet['facts'])})
    def reset_context_epoch(self):
        self.policy.observations.reset_epoch()


class Session03(Session):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if self.transport:self.transport=Transport03(self.broker)
