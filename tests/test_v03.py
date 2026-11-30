import json
import random
import unittest
from dataclasses import replace
from memory import Event,State,EssentialState,Config,Query,ToolEvent,digest
from memory.budget import block
from memory_v03 import extract03,Policy03,Switches,Store03,ObservationLedger,source_observation
from memory_v03.extraction import partition,patch_units
from memory_v03.core import quality

CFG=Config(12000,3500,2400,3,1024,12000,version='ach-v0.3')
L1=EssentialState((),(),True,('scoped tools only',),1,'revision')
TEXT='def alpha(x):\n    return x + 1\n\ndef beta(x):\n    return x * 2\n'

def event(text=TEXT,n=1,p='pkg/a.py',**kw):return Event(n,'task','read_file','success',text,file=p,after_hash=digest(text.encode()),start_line=1,end_line=len(text.splitlines()),**kw)
def metadata(e):return {'observed_payload_hash':digest(e.text.encode()),'truncated_or_sanitized':False}
def store(events,meta=None,switches=Switches()):return extract03(events,task_id='task',checkpoint_id='cp',barrier=99,allowed_paths=['pkg/a.py'],metadata=meta or {},switches=switches)
def policy(st,flags=Switches(),state=None,config=CFG):return Policy03('M1',st,L1,state or State.from_bytes({'pkg/a.py':TEXT.encode()},'env','cmd'),config,task_id='task',checkpoint_id='cp',switches=flags)
def action(text=TEXT):return ToolEvent('read_file','success',Query('alpha',('pkg/a.py',)),text,(('pkg/a.py',digest(TEXT.encode())),),1,len(text.splitlines()))


class Extraction03Tests(unittest.TestCase):
    def test_ast_all_functions_not_first_240(self):
        e=event();s=store([e],{1:metadata(e)})
        bodies=[json.loads(r.content)['excerpt'] for r in s.records if r.kind=='file_observation']
        self.assertTrue(any('def beta' in x for x in bodies));self.assertEqual(''.join(bodies),TEXT)
    def test_partial_and_unicode_roundtrip_property(self):
        rng=random.Random(20261128)
        for _ in range(80):
            value=rng.randrange(1000);text=f'@decorate\nasync def функция(x):\r\n    return x + {value}\r\n'
            pieces=list(partition(text,cap=rng.randrange(40,130)))
            self.assertEqual(''.join(p[2] for p in pieces),text)
            self.assertTrue(all(p[2]==''.join(text.splitlines(True)[p[0]:p[1]]) for p in pieces))
    def test_missing_metadata_unknown(self):
        e=event();s=store([e]);self.assertTrue(all(not u['known'] for m in s.metadata.values() for u in m.get('units',[])))
    def test_sanitized_range_never_invented(self):
        e=event();s=store([e],{1:{**metadata(e),'truncated_or_sanitized':True}})
        self.assertFalse(any(u['known'] for m in s.metadata.values() for u in m.get('units',[])))
    def test_cross_task_rejected(self):
        with self.assertRaises(ValueError):store([replace(event(),task_id='other')])
    def test_safe_partial_parse(self):
        text='    return missing(\n';pieces=list(partition(text));self.assertEqual(pieces[0][4],'PARTIAL_FALLBACK');self.assertFalse(pieces[0][3])
    def test_overlong_utf8_line_not_split(self):
        parts=list(partition('я'*200+'\n',20));self.assertEqual(parts[0][4],'OVERLONG_LINE');self.assertEqual(parts[0][2],'')
    def test_stable_store_roundtrip_and_tampering(self):
        e=event();s=store([e],{1:metadata(e)});self.assertEqual(s,Store03.load(s.jsonl(),s.manifest()))
        m=s.manifest();m['metadata_json']='{}'
        with self.assertRaises(ValueError):Store03.load(s.jsonl(),m)
    def test_aliases_same_revision_only(self):
        e=event();s=store([e,replace(e,event_id=2)],{1:metadata(e),2:metadata(e)})
        self.assertTrue(any(len(r.source_event_ids)==2 for r in s.records if r.kind=='file_observation'))
        other=replace(e,event_id=2,after_hash=digest(b'different'))
        s=store([e,other],{1:metadata(e),2:metadata(other)});self.assertFalse(any(len(r.source_event_ids)==2 for r in s.records))


class Ledger03Tests(unittest.TestCase):
    def unit(self,text='a\nb\nc\n'):
        return {'path':'pkg/a.py','revision':digest(b'file'),'start':1,'end':len(text.splitlines()),'text':text,'known':True,'role':'source'}
    def obs(self,start,end,text,revision=None):return source_observation('pkg/a.py',revision or digest(b'file'),start,end,text,known=True)
    def test_union_hole_and_conflict(self):
        o=ObservationLedger();o.confirm([self.obs(1,1,'a\n'),self.obs(3,3,'c\n')]);self.assertEqual(o.coverage(self.unit()),'NOT_PROVEN_COVERED')
        o.confirm([self.obs(2,2,'b\n')]);self.assertEqual(o.coverage(self.unit()),'COVERED')
        o.confirm([self.obs(2,2,'z\n')]);self.assertEqual(o.coverage(self.unit()),'UNKNOWN')
    def test_same_file_hash_does_not_cover_disjoint(self):
        o=ObservationLedger();o.confirm([self.obs(3,3,'c\n')]);self.assertNotEqual(o.coverage(self.unit()),'COVERED')
    def test_revision_and_path_isolation(self):
        o=ObservationLedger();o.confirm([self.obs(1,3,'a\nb\nc\n',digest(b'other'))]);self.assertNotEqual(o.coverage(self.unit()),'COVERED')
        u=self.unit();u['path']='pkg/b.py';self.assertNotEqual(o.coverage(u),'COVERED')
    def test_range_coverage_property(self):
        for n in range(1,25):
            text=''.join(f'line{i}\n' for i in range(n));o=ObservationLedger()
            for i,line in enumerate(text.splitlines(True),1):o.confirm([self.obs(i,i,line)])
            self.assertEqual(o.coverage(self.unit(text)),'COVERED')
    def test_unknown_and_epoch(self):
        o=ObservationLedger();o.confirm([self.obs(1,3,'a\nb\nc\n')]);o.reset_epoch();self.assertNotEqual(o.coverage(self.unit()),'COVERED');u=self.unit();u['known']=False;self.assertEqual(o.coverage(u),'UNKNOWN')
    def test_eviction_and_metadata_bound(self):
        o=ObservationLedger(4);o.confirm([self.obs(1,3,'a\nb\nc\n')],[{'x':'a'*99}]);self.assertLessEqual(o.bytes+o.fact_bytes,4);self.assertNotEqual(o.coverage(self.unit()),'COVERED')


class Policy03Tests(unittest.TestCase):
    def test_quality_generic_denial_and_explicit(self):
        e=Event(1,'task','read_file','denied','Tool denied; not executed',file='pkg/a.py');s=store([e]);p=policy(s)
        self.assertFalse(p.request('q','auto',Query('alpha',('pkg/a.py',)),action()).record_ids)
        self.assertTrue(p.request('x','explicit',Query(record_id=s.records[0].id)).record_ids)
    def test_empty_rejected_but_meaningful_short_code_kept(self):
        for text,expected in [('',False),('pass\n',True)]:
            e=event(text);s=store([e],{1:metadata(e)});p=policy(s,state=State.from_bytes({'pkg/a.py':text.encode()},'env','cmd'))
            d=p.request('r','auto',Query('pass',('pkg/a.py',)),action());self.assertEqual(bool(d.record_ids),expected)
    def test_structured_diagnostic_kept(self):
        e=Event(1,'task','read_file','denied','Tool denied; not executed',file='pkg/a.py');s=store([e],{1:{'diagnostic':{'reason_code':'hash_mismatch','executed':False}}});self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'KEEP')
    def test_source_session_novelty_and_ablation(self):
        e=event();s=store([e],{1:metadata(e)});o=source_observation('pkg/a.py',e.after_hash,1,5,TEXT,known=True)
        p=policy(s);p.observations.confirm([o]);self.assertFalse(p.request('r','auto',Query('alpha',('pkg/a.py',)),action()).record_ids)
        p=policy(s,Switches(N=False));p.observations.confirm([o]);self.assertTrue(p.request('r','auto',Query('alpha',('pkg/a.py',)),action()).record_ids)
    def test_current_packet_even_without_N(self):
        e=event();s=store([e],{1:metadata(e)});p=policy(s,Switches(N=False));p.current=[source_observation(e.file,e.after_hash,1,5,TEXT,known=True)];self.assertFalse(p.request('r','auto',Query('alpha',('pkg/a.py',)),action()).record_ids)
    def test_stale_auto_excluded_explicit_label(self):
        e=event();s=store([e],{1:metadata(e)});p=policy(s,state=State.from_bytes({'pkg/a.py':b'changed'},'env','cmd'))
        self.assertFalse(p.request('r','auto',Query('alpha',('pkg/a.py',)),action()).record_ids);self.assertIn('stale',p.request('id','explicit',Query(record_id=s.records[0].id)).payload)
    def test_byte_accounting_unicode_and_escape(self):
        e=event('x = "я<&>"\n');s=store([e],{1:metadata(e)});p=policy(s,state=State.from_bytes({'pkg/a.py':e.text.encode()},'env','cmd'))
        d=p.request('r','explicit',Query(record_id=s.records[0].id));self.assertEqual(d.memory_bytes,len(d.payload.encode()));self.assertIn('\\u003c',d.payload);self.assertEqual(p.ledger.remaining,12000-d.memory_bytes)
    def test_idempotence_conflict_and_uncertain_reservation(self):
        e=event();s=store([e],{1:metadata(e)});p=policy(s);q=Query('alpha',('pkg/a.py',));d=p.request('r','auto',q,action());p.ledger.acknowledge('r','uncertain');remaining=p.ledger.remaining
        self.assertEqual(d,p.request('r','auto',q,action()));self.assertEqual(remaining,p.ledger.remaining)
        with self.assertRaises(ValueError):p.request('r','auto',Query('beta',('pkg/a.py',)),action())
    def test_no_auto_on_write_or_passing_test(self):
        e=event();s=store([e],{1:metadata(e)});p=policy(s)
        for tool,outcome in [('write_file','success'),('public_tests','pass')]:
            self.assertFalse(p.request(tool,'auto',Query('alpha',('pkg/a.py',)),ToolEvent(tool,outcome,Query('alpha',('pkg/a.py',)))).record_ids)
    def test_reference_ranking_cost_independent_of_C(self):
        e=event();s=store([e],{1:metadata(e)});a=policy(s);b=policy(s,Switches(C=False));q=Query('alpha',('pkg/a.py',));a.request('a','auto',q,action());b.request('b','auto',q,action());self.assertEqual([(x['id'],x['score']) for x in a.audit if 'score' in x],[(x['id'],x['score']) for x in b.audit if 'score' in x])


class Diff03Tests(unittest.TestCase):
    DIFF='--- pkg/a.py\n+++ pkg/a.py\n@@ -1 +1,2 @@\n a\n+b\n'
    def cert(self,text=None):return {'verified_apply':True,'diff_hash':digest((text or self.DIFF).encode()),'after_hash':digest(b'a\nb\n'),'before_hash':digest(b'a\n')}
    def test_checked_hunk_post_span(self):
        u=patch_units(self.DIFF,'pkg/a.py',digest(b'a\nb\n'),self.cert());self.assertEqual(u[0]['text'],'a\nb\n');self.assertEqual((u[0]['start'],u[0]['end']),(1,2))
    def test_missing_malformed_and_deletion(self):
        self.assertIsNone(patch_units(self.DIFF,'pkg/a.py',digest(b'a\nb\n'),None))
        bad=self.DIFF.replace('+1,2','+1,3');self.assertIsNone(patch_units(bad,'pkg/a.py',digest(b'a\nb\n'),self.cert(bad)))
        text='--- pkg/a.py\n+++ pkg/a.py\n@@ -1 +0,0 @@\n-a\n';cert={**self.cert(text),'after_hash':digest(b'')};u=patch_units(text,'pkg/a.py',digest(b''),cert);self.assertEqual(u[0]['role'],'patch_before')
    def test_literal_plus_preserved(self):
        text='--- pkg/a.py\n+++ pkg/a.py\n@@ -0,0 +1 @@\n++value\n';cert={**self.cert(text),'after_hash':digest(b'+value\n')};self.assertEqual(patch_units(text,'pkg/a.py',digest(b'+value\n'),cert)[0]['text'],'+value\n')
    def test_D_drops_seen_add_only_but_retains_before(self):
        cert=self.cert();e=Event(1,'task','write_file','success',self.DIFF,file='pkg/a.py',before_hash=cert['before_hash'],after_hash=cert['after_hash']);s=store([e],{1:{'patch_certificate':cert}});state=State.from_bytes({'pkg/a.py':b'a\nb\n'},'env','cmd');p=policy(s,state=state);p.current=[source_observation('pkg/a.py',cert['after_hash'],1,2,'a\nb\n',known=True)]
        self.assertFalse(p.request('a','auto',Query('value',('pkg/a.py',)),action()).record_ids)
        p=policy(s,Switches(D=False),state=state);p.current=[source_observation('pkg/a.py',cert['after_hash'],1,2,'a\nb\n',known=True)];self.assertTrue(p.request('a','auto',Query('value',('pkg/a.py',)),action()).record_ids)
