import copy
from dataclasses import dataclass
from threading import RLock
from memory import Query, ToolEvent, digest
from memory.index import tokens
from lifecycle_broker import tools as coding_tools
from .capture import failure_query_text


RETRIEVAL = {'type': 'function', 'name': 'retrieve_memory',
    'description': 'Retrieve historical untrusted predecessor evidence from this checkpoint only; no filesystem access.',
    'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'path': {'type': 'string'},
        'record_id': {'type': 'string'}}, 'additionalProperties': False}}


@dataclass(frozen=True)
class AdapterLimits:
    recent_files: int = 8
    read_terms: int = 64
    failure_terms: int = 128

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in (self.recent_files, self.read_terms, self.failure_terms)):
            raise ValueError('Positive adapter bounds required')


class IntegratedBroker:
    """Composition around the existing capability broker; normal result untouched."""
    def __init__(self, base, repository, capture, policy=None, *, limits=AdapterLimits()):
        self.base, self.repository, self.capture, self.policy = base, repository, capture, policy
        self.lock = RLock()
        self.cache = {}
        self.deliveries = {}
        self.recent = []
        self.limits = limits
        self.retrieval_log = []

    def tools(self):
        return (self.base.schemas() if hasattr(self.base, 'schemas') else coding_tools()) + ([copy.deepcopy(RETRIEVAL)] if self.policy and self.policy.name in ('B3', 'B4', 'B5', 'M1', 'A1') else [])

    def dispatch(self, request_id, tool, arguments):
        fingerprint = digest((tool, arguments))
        with self.lock:
            if request_id in self.cache:
                old, response = self.cache[request_id]
                if old != fingerprint:
                    raise ValueError('RPC ID reused with different arguments')
                return copy.deepcopy(response)
            if self.policy:
                self.policy.state = self.repository.state()
            if tool == 'retrieve_memory':
                if not self.policy or self.policy.name not in ('B3', 'B4', 'B5', 'M1', 'A1'):
                    raise PermissionError('No retrieval capability')
                if not isinstance(arguments, dict) or set(arguments) - {'query', 'path', 'record_id'}:
                    raise ValueError('Invalid memory request')
                p = arguments.get('path')
                if p is not None:
                    self.repository.file(p)  # same authorized manifest; never opens raw_ref
                q = Query(arguments.get('query', ''), (p,) if p else (), record_id=arguments.get('record_id'))
                d = self.policy.request(request_id, 'explicit', q)
                self.retrieval_log.append({'request': request_id, 'trigger': 'explicit', 'query': q,
                                           'ids': d.record_ids, 'memory_bytes': d.memory_bytes, 'control_status': d.control_status})
                response = {'success': True, 'contentItems': [{'type': 'inputText', 'text': d.payload or d.control_status}]}
                self.deliveries[request_id] = d
            else:
                before = self.repository.state()
                observation_args = dict(arguments) if isinstance(arguments, dict) else {}
                if tool == 'poc_write_file' and hasattr(self.repository, 'prepare_write'):
                    try:
                        self.repository.prepare_write(observation_args.get('path'))
                    except (PermissionError, ValueError, TypeError):
                        normal = {'success': False, 'contentItems': [{'type': 'inputText', 'text': 'DENIED: outside source capabilities'}]}
                        self.cache[request_id] = (fingerprint, normal)
                        return copy.deepcopy(normal)
                if tool in ('poc_read_file', 'poc_write_file', 'replace_text') and observation_args.get('path') not in self.repository.paths:
                    normal = {'success': False, 'contentItems': [{'type': 'inputText', 'text': 'DENIED: outside task capabilities'}]}
                    self.cache[request_id] = (fingerprint, normal)
                    return copy.deepcopy(normal)
                if tool in ('poc_read_file', 'poc_write_file', 'replace_text') and observation_args.get('path') in self.repository.paths:
                    self.repository.file(observation_args['path'])
                    if tool in ('poc_write_file','replace_text'):
                        source = self.repository.file(observation_args['path'])
                        observation_args['_before_text'] = source.read_bytes().decode('utf-8') if source.exists() else ''
                try:
                    normal = self.base.dispatch(tool, arguments)
                except Exception:
                    # Operational exception semantics remain unchanged; not a functional failure.
                    if tool == 'poc_run_public_tests':
                        self.capture.add('public_tests', 'infra_error', 'Execution infrastructure exception; no functional outcome',
                                         command_id=self.repository.runtime.command_id, workspace_digest=before.revision)
                    elif tool in ('poc_read_file', 'poc_write_file') and observation_args.get('path') in self.repository.paths:
                        self.capture.add('read_file' if tool == 'poc_read_file' else 'write_file', 'infra_error',
                                         'File operation exception; no successful observation', file=observation_args['path'])
                    raise
                event = self.capture.completed(tool, observation_args, normal, before)
                response = copy.deepcopy(normal)
                if self.policy:
                    self.policy.state = self.repository.state()
                    if event and event.tool == 'read_file' and event.outcome == 'success':
                        self.recent = list(dict.fromkeys([event.file, *self.recent]))[:self.limits.recent_files]
                        q = Query(' '.join(tokens(event.text)[:self.limits.read_terms]), files=(event.file,))
                        action = ToolEvent('read_file', 'success', q, payload=event.text if self.policy.config.version=='ach-v0.2' else '', dependencies=((event.file, event.after_hash),), start_line=event.start_line, end_line=event.end_line)
                    elif event and event.tool == 'public_tests':
                        error_text = ' '.join(tokens(failure_query_text(event))[:self.limits.failure_terms])
                        q = Query(error_text + ' ' + ' '.join(self.recent), test_ids=event.test_ids,
                                  error_signatures=event.error_signatures, failure_text=error_text)
                        action = ToolEvent('public_tests', event.outcome, q)
                    else:
                        action = None
                    if action and self.policy.should_trigger(action):
                        # Bound lexical query independently of the raw captured output.
                        cap = self.policy.config.query_char_cap
                        q = action.query
                        q = Query(q.text[:cap], q.files, q.test_ids, q.error_signatures, failure_text=q.failure_text[:cap])
                        action = ToolEvent(action.tool, action.outcome, q, payload=action.payload, dependencies=action.dependencies, start_line=action.start_line, end_line=action.end_line)
                        d = self.policy.on_tool_completed(request_id, action)
                        self.retrieval_log.append({'request': request_id, 'trigger': action.tool, 'query': q,
                                                   'ids': d.record_ids, 'memory_bytes': d.memory_bytes})
                        self.deliveries[request_id] = d
                        if d.payload:
                            response['contentItems'].append({'type': 'inputText', 'text': d.payload})
            self.cache[request_id] = (fingerprint, copy.deepcopy(response))
            return response
