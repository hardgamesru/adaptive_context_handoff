"""Receipt tracking for AppServer's public callbacks. No send implies model processing."""
import copy
from memory import Query, digest


class Transport:
    def __init__(self, integrated):
        if integrated.policy is None:
            raise ValueError('Successor policy required')
        self.broker = integrated
        self.policy = integrated.policy
        self.pending = {}
        self.receipts = []
        self.transmissions = []

    def initial(self, request_id, task, thread_id):
        # The original benchmark issue may contain absolute traceback paths. Keep
        # the user input intact; only the host retrieval query uses the existing
        # admissible-text adapter and configured bound.
        query_text=self.broker.capture.clean(task)[:self.policy.config.query_char_cap]
        d = self.policy.request(request_id, 'initial', Query(query_text, files=self.policy.l1.changed_paths))
        content = [{'type': 'text', 'text': task}]
        if d.payload:
            content.append({'type': 'text', 'text': d.payload})
        if request_id not in self.pending:
            self.pending[request_id] = {'kind': 'initial', 'thread': thread_id, 'turn': None,
                                       'content': copy.deepcopy(content), 'delivery': d}
        return content

    def bind_initial(self, request_id, turn_id):
        self.pending[request_id]['turn'] = turn_id
        # RPC acceptance alone has no content echo; preserve reservation.
        self.mark(request_id, 'uncertain', 'turn/start accepted without exact input receipt')

    def bind_tool(self, request_id, thread_id, turn_id, call_id, tool, response):
        if request_id not in self.broker.deliveries:
            return
        self.pending[request_id] = {'kind': 'tool', 'thread': thread_id, 'turn': turn_id, 'call': call_id,
                                   'tool': tool, 'content': copy.deepcopy(response['contentItems']),
                                   'delivery': self.broker.deliveries[request_id]}

    def mark(self, request_id, status, reason):
        current = self.policy.ledger.entries[request_id][2]
        if current in ('confirmed', 'failed'):
            return
        self.policy.ledger.acknowledge(request_id, status)
        self.receipts.append({'request': request_id, 'status': status, 'reason': reason})

    def observe(self, message):
        if message.get('method') != 'item/completed':
            return
        p = message.get('params', {})
        item = p.get('item', {})
        for request_id, expected in self.pending.items():
            if not expected['turn'] or (p.get('threadId'), p.get('turnId')) != (expected['thread'], expected['turn']):
                continue
            if expected['kind'] == 'initial' and item.get('type') == 'userMessage':
                if item.get('content') == expected['content']:
                    self.mark(request_id, 'confirmed', 'matching completed userMessage input')
            elif expected['kind'] == 'tool' and item.get('type') == 'dynamicToolCall' and item.get('id') == expected['call'] and item.get('tool') == expected['tool']:
                if item.get('status') in ('completed', 'failed') and item.get('contentItems') == expected['content']:
                    self.mark(request_id, 'confirmed', 'matching completed dynamic tool contentItems')
                else:
                    self.mark(request_id, 'uncertain', 'missing or mismatched tool receipt')

    def send_tool(self, server, rpc_message):
        p = rpc_message['params']
        # Connection/call namespace prevents RPC ID collisions across turns.
        request_id = 'tool-' + digest((p['threadId'], p['turnId'], p['callId']))
        response = self.broker.dispatch(request_id, p['tool'], p['arguments'])
        self.bind_tool(request_id, p['threadId'], p['turnId'], p['callId'], p['tool'], response)
        if request_id in self.pending:
            d = self.pending[request_id]['delivery']
            self.transmissions.append({'request': request_id, 'attempted_memory_bytes': d.memory_bytes,
                'rpc_retry': any(t['request'] == request_id for t in self.transmissions)})
        try:
            server.respond(rpc_message['id'], response)
        except Exception:
            if request_id in self.pending:
                self.mark(request_id, 'uncertain', 'send failed; partial write cannot be excluded')
            raise
        if request_id in self.pending:
            self.mark(request_id, 'uncertain', 'sent; awaiting exact receipt')
        return response

    def send_initial(self, server, request_id, thread_id, task, **turn_options):
        content = self.initial(request_id, task, thread_id)
        try:
            result = server.request('turn/start', {**turn_options, 'threadId': thread_id, 'input': content})
        except Exception:
            self.mark(request_id, 'uncertain', 'turn/start error; server acceptance unknown')
            raise
        self.bind_initial(request_id, result['turn']['id'])
        # Responses/items may have arrived before request() returned. Replay safe.
        for _, message in server.events:
            self.observe(message)
        return result

    def log_callback(self, operational_log):
        def callback(direction, message):
            operational_log(direction, message)
            if direction == 'receive':
                self.observe(message)
        return callback
