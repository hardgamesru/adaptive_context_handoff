"""Constructive safety properties and integration boundaries; entirely offline."""
import copy
import difflib
import json
import random
import unittest
from dataclasses import replace

from memory import Event, State, Query, digest, canonical
from memory_v03 import extract03, Switches, ObservationLedger, Store03, source_observation
from memory_v03.extraction import partition, patch_units
from memory_v03.core import quality
from tests import test_v03 as f
from tests import test_v03_adapters as adapters


class MoreExtractionTests(unittest.TestCase):
    def test_forged_sidecar_cannot_invent_source_bytes(self):
        e=f.event('real = 1\n');s=f.store([e],{1:{'segments':[{'start':1,'end':1,'text':'invented = 2\n'}]}})
        self.assertTrue(all('invented' not in r.content for r in s.records))
        self.assertFalse(any(u['known'] for m in s.metadata.values() for u in m.get('units',[])))
    def test_literal_marker_is_observed_source_not_sanitization(self):
        e=f.event('[inadmissible line omitted]\n');s=f.store([e],{1:{'segments':[{'start':1,'end':1,'text':e.text}],'marker_lines':[0],'truncated_or_sanitized':True}})
        self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'UNKNOWN')
    def test_ast_depth_resource_failure_is_partial(self):
        pieces=list(partition('x = '+' + '.join(['value']*150)+'\n'))
        self.assertTrue(all(not p[3] and p[4]=='PARTIAL_FALLBACK' for p in pieces))
    def test_preorder_parent_split_nested_decorators(self):
        text='@decorate\nclass A:\n    @other\n    async def f(self):\n        return "я"\n\nx = (1 +\n     2)\n'
        pieces=list(partition(text,80))
        self.assertEqual(''.join(x[2] for x in pieces),text)
        self.assertTrue(any('@other\n    async def f' in x[2] for x in pieces))
        self.assertTrue(all(len(x[2].encode())<=80 for x in pieces))
    def test_known_segments_never_fill_gap(self):
        e=f.event('a = 1\n[omitted]\nb = 2\n')
        meta={1:{'segments':[{'start':1,'end':1,'text':'a = 1\n'},{'start':3,'end':3,'text':'b = 2\n'}],'truncated_or_sanitized':True}}
        s=f.store([e],meta);units=[u for m in s.metadata.values() for u in m.get('units',[]) if u.get('role')=='source']
        self.assertEqual([(u['start'],u['end']) for u in units],[(1,1),(3,3)])
        self.assertTrue(all('[omitted]' not in u['text'] for u in units))
    def test_duplicate_event_id_idempotent(self):
        e=f.event();self.assertEqual(f.store([e]),f.store([e,e]))
    def test_diagnostics_chunk_all_observed_text(self):
        text='FAILED tests/test_a.py::test_a - AssertionError\n'*100
        e=Event(1,'task','public_tests','fail',text,command_id='public',test_ids=('tests/test_a.py::test_a',))
        s=f.store([e]);records=[r for r in s.records if r.kind=='test_result']
        self.assertGreater(len(records),1);self.assertEqual(''.join(json.loads(r.content)['excerpt'] for r in records),text)
        self.assertTrue(all(len(json.loads(r.content)['excerpt'].encode())<=2400 for r in records))
    def test_metadata_scope_rejected_even_when_resealed(self):
        e=f.event();s=f.store([e],{1:f.metadata(e)});m=s.metadata;next(iter(m.values()))['units'][0]['path']='other.py'
        with self.assertRaises(ValueError):replace(s,metadata_json=canonical(m))
    def test_quality_markers_require_metadata_and_header_inventory(self):
        e=f.event('[inadmissible line omitted]\n');s=f.store([e]);r=s.records[0]
        self.assertEqual(quality(r,s.metadata[r.id]),'UNKNOWN')
        s=f.store([e],{1:{'truncated_or_sanitized':True}})
        self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'UNKNOWN')
        s=f.store([e],{1:{'truncated_or_sanitized':True,'marker_lines':[0]}})
        self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'SANITIZATION_ONLY')
        self.assertEqual(quality(r,{'diagnostic':{'transport_header_only':True}}),'NON_OBSERVATION_HEADER')
    def test_license_and_real_failure_are_not_hard_rejected(self):
        for text in ('# Copyright 2026\n','AssertionError: expected 2, got 1\n'):
            e=f.event(text);s=f.store([e]);self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'UNKNOWN')


class CoveragePropertyTests(unittest.TestCase):
    def test_empty_or_inverted_span_is_not_covered(self):
        unit={'role':'source','path':'pkg/a.py','revision':digest(b'file'),'start':1,'end':0,'text':'','known':True}
        self.assertEqual(ObservationLedger().coverage(unit),'UNKNOWN')
    def test_random_union_no_false_covered(self):
        rng=random.Random(7612)
        for _ in range(100):
            text=''.join(f'{i}: я\r\n' for i in range(20));lines=text.splitlines(True)
            unit={'role':'source','path':'pkg/a.py','revision':digest(text.encode()),'start':1,'end':20,'text':text,'known':True}
            ledger=ObservationLedger();covered=set()
            for _ in range(12):
                start=rng.randrange(20);end=rng.randrange(start+1,21);covered.update(range(start,end))
                ledger.confirm([source_observation(unit['path'],unit['revision'],start+1,end,''.join(lines[start:end]),known=True)])
            self.assertEqual(ledger.coverage(unit)=='COVERED',len(covered)==20)
    def test_defensive_copy_and_reverted_hash(self):
        text='a\nb\n';o=source_observation('pkg/a.py',digest(text.encode()),1,2,text,known=True);ledger=ObservationLedger();ledger.confirm([o]);o['text']='x\ny\n'
        unit={**o,'text':text,'role':'source','known':True};self.assertEqual(ledger.coverage(unit),'COVERED')
        unit['revision']=digest(b'changed');self.assertNotEqual(ledger.coverage(unit),'COVERED')
        unit['revision']=digest(text.encode());self.assertEqual(ledger.coverage(unit),'COVERED')
    def test_same_bytes_wrong_position_not_proof(self):
        ledger=ObservationLedger();o=source_observation('pkg/a.py',digest(b'file'),8,8,'pass\n',known=True);ledger.confirm([o])
        self.assertNotEqual(ledger.coverage({**o,'role':'source','known':True,'start':1,'end':1}),'COVERED')
    def test_source_payload_must_match_line_count(self):
        self.assertIsNone(source_observation('pkg/a.py',digest(b'x'),1,3,'a\n',known=True))


class DiffPropertyTests(unittest.TestCase):
    def test_before_fact_requires_separate_exact_receipt(self):
        diff='--- pkg/a.py\n+++ pkg/a.py\n@@ -1 +1 @@\n-old\n+new\n';cert={'verified_apply':True,'before_hash':digest(b'old\n'),'after_hash':digest(b'new\n'),'diff_hash':digest(diff.encode())};e=Event(1,'task','write_file','success',diff,file='pkg/a.py',before_hash=cert['before_hash'],after_hash=cert['after_hash']);s=f.store([e],{1:{'patch_certificate':cert}});p=f.policy(s,state=State.from_bytes({'pkg/a.py':b'new\n'},'env','cmd'));r=s.records[0];units=patch_units(diff,e.file,e.after_hash,cert);before=next(u for u in units if u['role']=='patch_before')
        p.current=[source_observation(e.file,e.after_hash,1,1,'new\n',known=True)];self.assertEqual(len(p._view(r,f.action())),1)
        p.observations.confirm(facts=[p.unit_fact(r,before)]);self.assertEqual(p._view(r,f.action()),[])
    def test_exact_after_map_randomized_roundtrip(self):
        rng=random.Random(91)
        for _ in range(80):
            before=''.join(f'x{i} = {i}\n' for i in range(20));rows=before.splitlines(True);index=rng.randrange(20);rows[index]=f'x{index} = "я+{rng.randrange(100)}"\n';after=''.join(rows)
            diff=''.join(difflib.unified_diff(before.splitlines(True),after.splitlines(True),fromfile='pkg/a.py',tofile='pkg/a.py'))
            cert={'verified_apply':True,'before_hash':digest(before.encode()),'after_hash':digest(after.encode()),'diff_hash':digest(diff.encode())}
            units=patch_units(diff,'pkg/a.py',cert['after_hash'],cert)
            for u in units:
                if u['role']=='patch_after':self.assertEqual(u['text'],''.join(after.splitlines(True)[u['start']-1:u['end']]))
    def test_replacement_retains_before_fact(self):
        diff='--- pkg/a.py\n+++ pkg/a.py\n@@ -1 +1 @@\n-old\n+new\n';after='new\n';cert={'verified_apply':True,'before_hash':digest(b'old\n'),'after_hash':digest(after.encode()),'diff_hash':digest(diff.encode())}
        e=Event(1,'task','write_file','success',diff,file='pkg/a.py',before_hash=cert['before_hash'],after_hash=cert['after_hash']);s=f.store([e],{1:{'patch_certificate':cert}});p=f.policy(s,state=State.from_bytes({'pkg/a.py':after.encode()},'env','cmd'));p.current=[source_observation('pkg/a.py',cert['after_hash'],1,1,after,known=True)]
        d=p.request('read','auto',Query('new',('pkg/a.py',)),f.action());self.assertTrue(d.record_ids);units=p.pending_units['read'][d.record_ids[0]];self.assertEqual([u['role'] for u in units],['patch_before']);self.assertIn('old',d.payload)
    def test_missing_certificate_does_not_suppress_by_file_hash(self):
        diff='--- pkg/a.py\n+++ pkg/a.py\n@@ -0,0 +1 @@\n+new\n';e=Event(1,'task','write_file','success',diff,file='pkg/a.py',after_hash=digest(b'new\n'));s=f.store([e]);p=f.policy(s,state=State.from_bytes({'pkg/a.py':b'new\n'},'env','cmd'));p.current=[source_observation('pkg/a.py',e.after_hash,1,1,'new\n',known=True)]
        self.assertTrue(p.request('read','auto',Query('new',('pkg/a.py',)),f.action()).record_ids)
    def test_CRLF_preserved(self):
        diff='--- pkg/a.py\n+++ pkg/a.py\n@@ -1 +1 @@\n-a\r\n+b\r\n';cert={'verified_apply':True,'diff_hash':digest(diff.encode()),'after_hash':digest(b'b\r\n'),'before_hash':digest(b'a\r\n')}
        self.assertEqual(patch_units(diff,'pkg/a.py',cert['after_hash'],cert)[0]['text'],'b\r\n')


class AdditionalAdapterTests(unittest.TestCase):
    setUp=adapters.Adapter03Tests.setUp
    broker=adapters.Adapter03Tests.broker
    request=adapters.Adapter03Tests.request
    receipt=adapters.Adapter03Tests.receipt
    def test_all_admissible_normal_lines_survive_partial_redaction(self):
        from ach_v03.adapters import admissible_normal
        raw=json.dumps({'output':'value = 1\nC:/synthetic_fixture/private.txt\nvalue = 2\n'})
        normal,complete=admissible_normal(raw);self.assertFalse(complete);self.assertIn('value = 1',normal);self.assertIn('value = 2',normal);self.assertNotIn('private.txt',normal)
    def test_empty_read_keeps_actual_range_diagnostic(self):
        b=self.broker();b.dispatch('empty','poc_read_file',{'path':'src/pkg/a.py','start_line':99,'end_line':100});meta=b.capture.metadata[1];self.assertEqual(meta['diagnostic']['reason_code'],'empty_range')
        s=extract03(b.capture.events,task_id='workspace',checkpoint_id='cp',barrier=1,allowed_paths=b.repository.paths,metadata=b.capture.metadata)
        self.assertEqual(quality(s.records[0],s.metadata[s.records[0].id]),'KEEP')
    def test_no_memory_envelope_mutates_normal_response(self):
        broker=self.broker('M1');req=self.request();normal=self.f.base.dispatch(req['params']['tool'],req['params']['arguments']);response=broker.dispatch('read',req['params']['tool'],req['params']['arguments']);self.assertEqual(response['contentItems'][:len(normal['contentItems'])],normal['contentItems'])
    def test_late_pre_reset_receipt_does_not_activate_old_observation(self):
        b=self.broker();t=adapters.Transport03(b);req=self.request();response=t.send_tool(adapters.Server(),req);t.reset_context_epoch();t.observe(self.receipt(req,response));self.assertFalse(b.policy.observations.sources);self.assertEqual(t.observation_receipts[-1]['status'],'inactive_epoch')
    def test_initial_match_is_exact_and_reservation_survives_reset(self):
        b=self.broker();t=adapters.Transport03(b);content=t.initial('initial','issue','thread');t.bind_initial('initial','turn');remaining=b.policy.ledger.remaining
        t.observe({'method':'item/completed','params':{'threadId':'thread','turnId':'turn','item':{'type':'userMessage','content':[{'type':'text','text':'mismatch'}]}}});self.assertFalse(b.policy.observations.facts)
        t.observe({'method':'item/completed','params':{'threadId':'thread','turnId':'turn','item':{'type':'userMessage','content':content}}});self.assertTrue(b.policy.observations.facts)
        t.reset_context_epoch();self.assertEqual(remaining,b.policy.ledger.remaining)
    def test_scoped_compaction_resets_only_observations(self):
        b=self.broker();t=adapters.Transport03(b);req=self.request();response=t.send_tool(adapters.Server(),req);t.observe(self.receipt(req,response));self.assertTrue(b.policy.observations.sources)
        notification={'method':'item/completed','params':{'threadId':'foreign','turnId':'turn','item':{'id':'compaction','type':'contextCompaction'}}};t.observe(notification);self.assertTrue(b.policy.observations.sources)
        notification['params']['threadId']='thread';t.observe(notification);self.assertFalse(b.policy.observations.sources)
    def test_confirmed_edit_does_not_claim_unreturned_diff_observed(self):
        b=self.broker();t=adapters.Transport03(b);old=self.f.repo.file('src/pkg/a.py').read_bytes();req=self.request('replace_text',{'path':'src/pkg/a.py','old_text':'return 1','new_text':'return 2','expected_sha256':digest(old)});response=t.send_tool(adapters.Server(),req);t.observe(self.receipt(req,response))
        self.assertFalse(b.policy.observations.sources)
        self.assertNotIn('@@',canonical(b.policy.observations.facts))


class Checkpoint03Tests(unittest.TestCase):
    def test_metadata_digest_across_json_boundary_and_tampering(self):
        from ach_v03.checkpoint import metadata_digest
        from memory import canonical, digest
        import json
        metadata = {i: {'value': i} for i in range(1, 11)}
        loaded = json.loads(canonical(metadata))
        self.assertNotEqual(digest(metadata), digest(loaded))
        self.assertEqual(metadata_digest(metadata), metadata_digest(loaded))
        loaded['10']['value'] = -1
        self.assertNotEqual(metadata_digest(metadata), metadata_digest(loaded))

    setUp=adapters.Adapter03Tests.setUp
    broker=adapters.Adapter03Tests.broker
    def test_freeze_reload_dual_views_and_common_l1(self):
        from ach_v03.checkpoint import freeze_views,load_views
        from ach.checkpoint import Stopped
        b=self.broker();b.dispatch('read','poc_read_file',{'path':'src/pkg/a.py'})
        destination=self.f.root.parent/'checkpoint03'
        views=freeze_views(b,destination,Stopped('interrupted',True,0,0,0,'offline_replay'),'cp',constraints=('No network',))
        loaded=load_views(destination,expected_lineage=views.lineage)
        self.assertEqual(loaded.semantic,views.semantic);self.assertEqual(loaded.legacy,views.legacy);self.assertEqual(loaded.l1,views.l1);self.assertTrue(b.capture.sealed)
        for method in ('B4-v02','M1-v02','M1-v03'):
            broker,_=adapters.assemble(method,repository=views.checkpoint.repository,runner=self.f.runner,capture_directory=self.f.root.parent/method,task_id='workspace',checkpoint_id='cp',legacy_store=views.legacy,semantic_store=views.semantic,l1=views.l1,config=adapters.CFG)
            self.assertEqual(broker.policy.l1,views.l1)
        payload=json.loads((destination/'essential_state.json').read_text());payload['constraints']=['tampered'];(destination/'essential_state.json').write_text(json.dumps(payload),encoding='utf8')
        with self.assertRaises(ValueError):load_views(destination,expected_lineage=views.lineage)
    def test_freeze_rejects_unconfirmed_quiescence(self):
        from ach_v03.checkpoint import freeze_views
        from ach.checkpoint import Stopped
        with self.assertRaises(RuntimeError):freeze_views(self.broker(),self.f.root.parent/'bad',Stopped('interrupted',True,0,1,0,'offline_replay'),'cp',constraints=())


class BudgetBoundaryTests(unittest.TestCase):
    def test_empty_store_explicit_returns_bounded_status(self):
        p=f.policy(f.store([]));self.assertFalse(p.request('none','explicit',Query('anything')).record_ids)
    def test_total_event_individual_caps_and_refetch_property(self):
        e=f.event('value = "я<&>"\n');s=f.store([e],{1:f.metadata(e)})
        for total in (400,700,1000,2500,12000):
            cfg=replace(f.CFG,total_memory_bytes=total,max_event_memory_bytes=800,max_record_bytes=800)
            p=f.policy(s,state=State.from_bytes({'pkg/a.py':e.text.encode()},'env','cmd'),config=cfg)
            initial=p.request('initial','initial');p.ledger.acknowledge('initial','uncertain')
            for i in range(4):
                d=p.request(str(i),'explicit',Query(record_id=s.records[0].id))
                self.assertLessEqual(d.memory_bytes,800);self.assertEqual(d.memory_bytes,len(d.payload.encode()))
            self.assertGreaterEqual(p.ledger.remaining,0);self.assertEqual(total-p.ledger.remaining,sum(d.memory_bytes for _,d,status in p.ledger.entries.values() if status!='failed'))
    def test_switches_are_strict_booleans(self):
        with self.assertRaises(ValueError):Switches(Q=1)


if __name__=='__main__':unittest.main()
