from contextlib import contextmanager
import time
import unittest
from unittest.mock import Mock,patch
from ach.session import Session,SessionLimits,SessionLimitReached
from ach import pilot
from ach.checkpoint import freeze,Stopped
from tests.test_pilot import FakeServer,FakeRunner
from tests import test_pilot as fixtures
from codex_client import RpcError


def terminal(thread='t',turn='u'):
    return {'method':'turn/completed','params':{'threadId':thread,'turn':{'id':turn,'status':'interrupted'}}}


class InterruptUnitTests(unittest.TestCase):
    def session(self,server):
        s=Session(server,'t',Mock(policy=None));s.turn_id='u';return s
    def test_interrupt_at_most_once(self):
        server=Mock(events=[]);s=self.session(server)
        s.interrupt();s.interrupt();self.assertEqual(server.request.call_count,1)
    def test_known_terminal_no_rpc(self):
        server=Mock(events=[(0,terminal())]);s=self.session(server);s.interrupt();server.request.assert_not_called()
    def test_terminal_racing_rpc_error_is_processed(self):
        server=Mock(events=[])
        def race(*a,**kw):server.events.append((0,terminal()));raise RpcError({'code':-32600,'message':'already terminal'})
        server.request.side_effect=race;s=self.session(server);s.interrupt();s.interrupt()
        self.assertEqual(server.request.call_count,1);self.assertEqual(s.terminal_status,'interrupted')
    def test_unconfirmed_or_wrong_thread_error_not_hidden_or_retried(self):
        for event in ([],[(0,terminal(thread='other'))],[(0,terminal(turn='other'))]):
            server=Mock(events=event);server.request.side_effect=RuntimeError('real failure');s=self.session(server)
            for _ in range(2):
                with self.assertRaises(RuntimeError):s.interrupt()
            self.assertEqual(server.request.call_count,1)
    def test_late_terminal_metadata_not_blocked_by_clock(self):
        server=Mock(events=[]);s=self.session(server);s.started_at=time.monotonic()-1000
        s.handle(terminal());self.assertEqual(s.terminal_status,'interrupted');server.request.assert_not_called()


class ControllerRaceTests(unittest.TestCase):
    setUp=fixtures.PilotExecutionTests.setUp
    def test_expiry_between_controller_check_and_tool_dispatch(self):
        fake=FakeServer(['a.py','b.py']);fake.responses=[]
        fake.respond=lambda rpc_id,response:fake.responses.append((rpc_id,response))
        @contextmanager
        def runtime(*args):yield fake
        original=Session.handle
        def late(session,msg):
            if msg.get('method')=='item/tool/call':session.started_at=time.monotonic()-session.limits.wall_seconds-1
            return original(session,msg)
        def checkpoint(session,directory,checkpoint_id,status,**kw):
            return freeze(session.broker,directory,Stopped(status,True,0,0,0,'offline_replay'),checkpoint_id,constraints=kw['constraints'])
        with patch.object(pilot,'SOURCE',self.source),patch.object(pilot,'server_for',runtime),patch.object(pilot,'FixedDockerRunner',FakeRunner),patch.object(Session,'handle',late),patch.object(Session,'checkpoint',checkpoint):
            result,cp=pilot.execute_turn(self.dir,self.cfg,self.state,'predecessor')
        self.assertEqual(fake.interrupts,1)
        self.assertEqual(result['status'],'stopped_and_quiescent')
        self.assertEqual(result['stopReason'],'wall_limit')
        self.assertEqual(result['terminalStatus'],'interrupted')
        self.assertEqual(result['functionalCodingActions'],0)
        self.assertEqual(result['infrastructureFailures'],[])
        self.assertTrue(fake.responses and all(not r['success'] for _,r in fake.responses))
        self.assertIsNotNone(cp)


if __name__=='__main__':unittest.main()
