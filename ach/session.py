"""Opt-in AppServer bridge for a future approved live check. Never starts on import."""
from .transport import Transport
from .checkpoint import Stopped, freeze
from dataclasses import dataclass
import math
import time
from pathlib import Path


class SessionLimitReached(RuntimeError):
    """Expected cooperative stop, not a tool/infrastructure failure."""
    def __init__(self,reason):
        self.reason=reason
        super().__init__(reason)


@dataclass(frozen=True)
class SessionLimits:
    coding_calls: int = 12
    retrieval_calls: int = 4
    wall_seconds: float = 120

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.coding_calls, self.retrieval_calls)) or not math.isfinite(self.wall_seconds) or self.wall_seconds <= 0:
            raise ValueError('Positive session bounds required; fixture defaults are not experiment settings')


class Session:
    def __init__(self, server, thread_id, broker, *, allow_live=False, limits=SessionLimits()):
        self.server, self.thread_id, self.broker = server, thread_id, broker
        self.allow_live = allow_live
        self.transport = Transport(broker) if broker.policy else None
        self.turn_id = None
        self.seen_messages = set()
        self.start_attempted = False
        self.limits, self.started_at = limits, None
        self.counts = {'coding': 0, 'retrieval': 0}
        self.seen_calls = set()
        self.interrupt_requested = False
        self.interrupt_result = None
        self.interrupt_error = None
        self.terminal_status = None

    def observe_terminal(self,message):
        p=message.get('params',{});turn=p.get('turn',{})
        if (message.get('method')=='turn/completed' and p.get('threadId')==self.thread_id
                and self.turn_id is not None and turn.get('id')==self.turn_id
                and turn.get('status') in ('completed','interrupted','failed','cancelled')):
            self.terminal_status=turn['status']
        return self.terminal_status

    def start(self, task, *, request_id='initial', **options):
        if not self.allow_live:
            raise PermissionError('Live disabled; separate user authorization required')
        if self.start_attempted:
            raise RuntimeError('Session start already attempted; no automatic retries')
        self.start_attempted = True
        account = self.server.request('account/read', {'refreshToken': False}).get('account')
        if not account or account.get('type') != 'chatgpt' or account.get('planType') != 'plus':
            raise PermissionError('ChatGPT Plus required')
        limits = self.server.request('account/rateLimits/read')
        def exhausted(value):
            if isinstance(value, dict):
                return value.get('usedPercent', 0) >= 100 or any(exhausted(v) for v in value.values())
            return isinstance(value, list) and any(exhausted(v) for v in value)
        if limits.get('ordinaryUsageAllowed') is not True or exhausted(limits):
            raise PermissionError('Included usage unavailable; no retries/credits fallback')
        if self.turn_id:
            raise RuntimeError('This minimal session permits one turn only')
        if self.transport:
            result = self.transport.send_initial(self.server, request_id, self.thread_id, task, **options)
        else:
            result = self.server.request('turn/start', {**options, 'threadId': self.thread_id,
                'input': [{'type': 'text', 'text': task}]})
        self.turn_id = result['turn']['id']
        self.started_at = time.monotonic()
        return result

    def handle(self, message):
        self.observe_terminal(message)
        if message.get('method') in ('error', 'model/rerouted', 'model/verification'):
            raise RuntimeError('Model/infrastructure event; stop without retry')
        p = message.get('params', {})
        if (p.get('threadId'), p.get('turnId')) != (self.thread_id, self.turn_id):
            return
        if (message.get('method')=='item/tool/call' and self.started_at is not None
                and time.monotonic() - self.started_at > self.limits.wall_seconds):
            self.server.respond(message['id'],{'success':False,'contentItems':[{'type':'inputText','text':'STOPPED: wall limit; action was not executed'}]})
            self.interrupt()
            raise SessionLimitReached('wall_limit')
        if self.transport:
            self.transport.observe(message)
        if message.get('method') == 'item/tool/call':
            if p['callId'] not in self.seen_calls:
                self.seen_calls.add(p['callId'])
                kind = 'retrieval' if p['tool'] == 'retrieve_memory' else 'coding'
                self.counts[kind] += 1
                if self.counts[kind] > (self.limits.retrieval_calls if kind == 'retrieval' else self.limits.coding_calls):
                    self.server.respond(message['id'],{'success':False,'contentItems':[{'type':'inputText','text':'STOPPED: action bound; action was not executed'}]})
                    self.interrupt()
                    raise SessionLimitReached('retrieval_action_limit' if kind=='retrieval' else 'coding_action_limit')
            if self.transport:
                return self.transport.send_tool(self.server, message)
            response = self.broker.dispatch('tool-' + p['callId'], p['tool'], p['arguments'])
            self.server.respond(message['id'], response)
            return response
        if message.get('method') == 'item/completed':
            item = p['item']
            if item.get('type') == 'agentMessage' and item['id'] not in self.seen_messages:
                self.broker.capture.agent_item(item)
                self.seen_messages.add(item['id'])

    def interrupt(self, *, timeout=None):
        def received_terminal():
            for _,message in getattr(self.server,'events',()):self.observe_terminal(message)
            return self.terminal_status is not None
        if received_terminal():return self.interrupt_result
        if self.interrupt_requested:
            if self.interrupt_error is not None:raise self.interrupt_error
            return self.interrupt_result
        self.interrupt_requested=True
        try:
            options={} if timeout is None else {'timeout':timeout}
            self.interrupt_result=self.server.request('turn/interrupt', {'threadId': self.thread_id, 'turnId': self.turn_id},**options)
        except Exception as exc:
            # A terminal receipt can race the RPC. Other failures stay failures;
            # never hide an arbitrary -32600 or retry an uncertain request.
            if not received_terminal():
                self.interrupt_error=exc
                raise
        return self.interrupt_result

    def checkpoint(self, directory, checkpoint_id, terminal_status, *, constraints, task_unfinished=None):
        from lifecycle_poc import quiescent_snapshot
        directory = Path(directory).resolve()
        # Existing verified POC helper requires terminal evidence, idle operations,
        # exited server, process tree, stable bytes and write-excluding handles.
        terminal = [m for _, m in self.server.events if m.get('method') == 'turn/completed'
            and m['params'].get('threadId') == self.thread_id and m['params']['turn']['id'] == self.turn_id]
        if not terminal or terminal[-1]['params']['turn']['status'] != terminal_status:
            raise RuntimeError('Matching terminal confirmation required')
        self.broker.base.runner.assert_stopped()
        evidence = quiescent_snapshot(self.server, self.broker.repository.root,
                                     directory.parent / (directory.name + '-poc-quiescence'), self.server.events)
        # Persist OS evidence before pure extraction can fail. A successful OS
        # snapshot and a successfully frozen MemoryStore are distinct outcomes.
        from .checkpoint import write_json
        write_json(directory.parent / (directory.name + '-quiescence.json'), evidence)
        stopped = Stopped(terminal_status, evidence['serverExited'], evidence['activeToolCount'],
                          len(self.broker.base.runner.active), evidence['childCountAfterClose'], 'verified_live_quiescence')
        return freeze(self.broker, directory, stopped, checkpoint_id, constraints=constraints, task_unfinished=task_unfinished)
