from contextlib import contextmanager
import unittest
from unittest.mock import patch
from tests import test_pilot as fixtures
from ach import pilot
from ach.checkpoint import freeze,Stopped
from ach.pilot_state import save
from memory import digest


class EarlyHandoffTests(unittest.TestCase):
    setUp=fixtures.PilotExecutionTests.setUp

    def test_before_mutation_lifecycle_and_no_modification(self):
        self.cfg.update(localizedEditing=True,stopBeforeFirstMutation=True,predecessorBarrier=3)
        self.state['configHash']=digest(self.cfg);save(self.dir/'config.json',self.cfg);save(self.dir/'state.json',self.state)
        class Server(fixtures.FakeServer):
            def request(inner,method,params=None,**kw):
                result=super().request(method,params,**kw)
                if method=='turn/start':
                    inner.events=[x for x in inner.events if x[1].get('method')!='item/tool/call']
                    for i,p in enumerate(('a.py','b.py')):
                        inner.events.append((0,{'id':100+i,'method':'item/tool/call','params':{'threadId':'t','turnId':'u','callId':str(i),'tool':'poc_read_file','arguments':{'path':p}}}))
                    inner.events.append((0,{'id':200,'method':'item/tool/call','params':{'threadId':'t','turnId':'u','callId':'mutation','tool':'replace_text','arguments':{'path':'a.py','old_text':'a=1','new_text':'a=9','expected_sha256':digest((self.source/'a.py').read_bytes())}}}))
                return result
            def respond(inner,rpc_id,response):
                if rpc_id==200:inner.emit('item/completed',{'threadId':'t','turnId':'u','item':{'id':'mutation','type':'dynamicToolCall','tool':'replace_text','status':'failed','contentItems':response['contentItems']}})
        server=Server(['a.py','b.py'])
        @contextmanager
        def runtime(*args):yield server
        def checkpoint(session,directory,checkpoint_id,terminal_status,**kw):
            return freeze(session.broker,directory,Stopped(terminal_status,True,0,0,0,'offline_replay'),checkpoint_id,constraints=kw['constraints'])
        with patch.object(pilot,'SOURCE',self.source),patch.object(pilot,'server_for',runtime),patch.object(pilot,'FixedDockerRunner',fixtures.FakeRunner),patch.object(pilot.Session,'checkpoint',checkpoint):
            result,cp=pilot.execute_turn(self.dir,self.cfg,self.state,'predecessor')
        self.assertEqual(result['stopReason'],'before_mutation');self.assertEqual(result['functionalCodingActions'],2)
        self.assertTrue(result['blockedMutation']['terminalReceipt']);self.assertFalse(result['blockedMutation']['executed'])
        self.assertEqual((cp.repository.root/'a.py').read_bytes(),(self.source/'a.py').read_bytes())
        self.assertFalse(any(r.kind=='modification' for r in cp.store.records))

    def test_three_action_barrier(self):
        self.cfg['predecessorBarrier']=3
        fake=fixtures.FakeServer(['a.py','b.py'])
        @contextmanager
        def runtime(*args):yield fake
        def checkpoint(session,directory,checkpoint_id,terminal_status,**kw):
            return freeze(session.broker,directory,Stopped(terminal_status,True,0,0,0,'offline_replay'),checkpoint_id,constraints=kw['constraints'])
        with patch.object(pilot,'SOURCE',self.source),patch.object(pilot,'server_for',runtime),patch.object(pilot,'FixedDockerRunner',fixtures.FakeRunner),patch.object(pilot.Session,'checkpoint',checkpoint):
            result,cp=pilot.execute_turn(self.dir,self.cfg,self.state,'predecessor')
        self.assertEqual(result['functionalCodingActions'],3);self.assertEqual(fake.interrupts,1)
