from dataclasses import dataclass
import math
import re
import json
from .schema import canonical, digest, path, safe_text
from .state import validity
from .index import Index
from .budget import Ledger, Delivery, block


@dataclass(frozen=True)
class Config:
    total_memory_bytes: int
    max_event_memory_bytes: int
    max_record_bytes: int
    max_records_per_event: int
    record_scale_bytes: int
    reference_cap_bytes: int
    query_char_cap: int = 1024
    k1: float = 1.2
    b: float = .75
    auto_threshold: float = .20
    version: str = 'ach-v0.1-demo'

    def __post_init__(self):
        for f in ('total_memory_bytes', 'max_event_memory_bytes', 'max_record_bytes', 'max_records_per_event',
                  'record_scale_bytes', 'reference_cap_bytes', 'query_char_cap'):
            if type(getattr(self, f)) is not int or getattr(self, f) <= 0:
                raise ValueError('Positive integer byte/count caps required')
        if not all(math.isfinite(v) for v in (self.k1, self.b, self.auto_threshold)) or self.k1 <= 0 or not 0 <= self.b <= 1:
            raise ValueError('Invalid numeric parameters')


@dataclass(frozen=True)
class Query:
    text: str = ''
    files: tuple[str, ...] = ()
    test_ids: tuple[str, ...] = ()
    error_signatures: tuple[str, ...] = ()
    record_id: str | None = None
    failure_text: str = ''

    def __post_init__(self):
        safe_text(self.text)
        safe_text(self.failure_text)
        if self.record_id is not None and not re.fullmatch(r'm\d{6}(?:[ch]\d{4})?', self.record_id):
            raise ValueError('Invalid opaque record ID')
        for f in ('files', 'test_ids', 'error_signatures'):
            object.__setattr__(self, f, tuple(getattr(self, f)))
        for p in self.files:
            path(p)
        for t in (*self.test_ids, *self.error_signatures):
            safe_text(t)


@dataclass(frozen=True)
class ToolEvent:
    tool: str
    outcome: str
    query: Query
    payload: str = ''
    dependencies: tuple[tuple[str, str], ...] = ()
    start_line: int | None = None
    end_line: int | None = None

    def __post_init__(self):
        object.__setattr__(self, 'dependencies', tuple(tuple(v) for v in self.dependencies))


def render(record, state, no_freshness=False):
    freshness = 'historical_no_freshness_claim' if no_freshness else validity(record, state)
    label = {'stale': 'HISTORICAL / STALE', 'unknown': 'HISTORICAL / UNKNOWN',
             'current_match': 'HISTORICAL / STATE-COMPATIBLE'}.get(freshness, 'HISTORICAL / NO FRESHNESS CLAIM')
    return {'record': record, 'label': label, 'validity': freshness,
            'unverified': record.source_kind == 'agent_message'}


def covered_read(record, event):
    """Proof of coverage; missing metadata is not proof of duplication."""
    if record.kind!='file_observation' or event.tool!='read_file' or not event.dependencies or record.dependencies!=event.dependencies:
        return False
    try:
        body=json.loads(record.content)
        start,end=body['start_line'],body['end_line']
        if any(type(v) is not int for v in (start,end,event.start_line,event.end_line)):return False
        if not (1<=event.start_line<=start<=end<=event.end_line):return False
        excerpt=body['excerpt']
        if not isinstance(excerpt,str) or not excerpt:return False
        lines=event.payload.splitlines(keepends=True)
        return ''.join(lines[start-event.start_line:end-event.start_line+1])==excerpt
    except (ValueError,KeyError,TypeError):return False


class Policy:
    def __init__(self, name, store, l1, state, config, *, task_id, checkpoint_id):
        name = 'B4' if name == 'A2' else name
        if name not in ('B0', 'B1', 'B2', 'B3', 'B4', 'B5', 'M1', 'A1'):
            raise ValueError('Unknown policy')
        if (task_id, checkpoint_id) != (store.task_id, store.checkpoint_id):
            raise ValueError('Cross-task/checkpoint store')
        self.name, self.store, self.l1, self.state, self.config = name, store, l1, state, config
        self.index = Index(store.records, config.k1, config.b)
        # Historical references have their separately declared context/safety cap.
        self.ledger = Ledger(config.reference_cap_bytes if name in ('B1', 'B2') else config.total_memory_bytes)
        self.audit = []
        self.initial_request_id = None

    def should_trigger(self, event):
        return (self.name in ('M1', 'A1') and event.tool == 'read_file' and event.outcome == 'success') or (
            self.name in ('B5', 'M1', 'A1') and event.tool == 'public_tests' and event.outcome == 'fail')

    def _rank(self, query, mode, event=None):
        ranked = []
        for i, r in enumerate(self.store.records):
            state = 'historical_no_freshness_claim' if self.name == 'A1' else validity(r, self.state)
            reason = ''
            raw = self.index.score(i, query.text)
            exact_file = bool(set(query.files) & set(r.files))
            exact_failure = bool(set(query.test_ids) & set(r.test_ids) or set(query.error_signatures) & set(r.error_signatures))
            exact = int(exact_file or exact_failure)
            lexical = raw / (raw + 1)
            v = .5 if self.name == 'A1' else 1 if state == 'current_match' else .5 if state == 'unknown' and r.source_kind != 'agent_message' else 0
            rendered = render(r, self.state, self.name == 'A1')
            # Individual cap also includes its complete serialized memory envelope.
            size = len(block({'records': [rendered]}).encode('utf-8'))
            score = .5 * lexical + .35 * exact + .15 * v - .10 * min(1, size / self.config.record_scale_bytes)
            if query.record_id and r.id != query.record_id:
                reason = 'id_mismatch'
            elif not query.record_id and r.id in self.ledger.unavailable:
                reason = 'delivered_or_reserved'
            elif mode != 'explicit' and self.name != 'A1' and state == 'stale':
                reason = 'stale'
            elif not query.record_id and not (exact or raw > 0):
                reason = 'irrelevant'
            elif mode == 'auto' and r.kind not in ('file_observation', 'modification', 'test_result', 'tool_error'):
                reason = 'not_proactive_kind'
            elif mode == 'auto' and event.tool == 'read_file' and not (exact_file or exact_failure):
                reason = 'read_requires_exact_tag'
            elif mode == 'auto' and event.tool == 'public_tests' and not (exact_failure or self.index.score(i, query.failure_text) > 0):
                reason = 'failure_text_not_relevant'
            elif mode == 'auto' and score < self.config.auto_threshold:
                reason = 'below_threshold'
            elif size > self.config.max_record_bytes:
                reason = 'record_oversize'
            elif event and (r.content == event.payload or canonical(rendered) == event.payload or (
                covered_read(r,event) if self.config.version=='ach-v0.2' else
                r.kind == 'file_observation' and event.dependencies and r.dependencies == event.dependencies)):
                reason = 'current_output_duplicate'
            self.audit.append({'id': r.id, 'mode': mode, 'bm25': raw, 'L': lexical, 'E': exact, 'V': v,
                               'C': min(1, size / self.config.record_scale_bytes), 'score': score, 'validity': state, 'reason': reason})
            if not reason:
                ranked.append((score, r.sequence, r.id, rendered))
        return sorted(ranked, key=lambda x: (-x[0], -x[1], x[2]))

    def request(self, request_id, mode, query=Query(), event=None):
        if mode not in ('initial', 'explicit', 'auto'):
            raise ValueError('Invalid mode')
        for p in query.files:
            if p not in dict(self.state.manifest):
                raise ValueError('Unauthorized query path')
        if len(query.text) > self.config.query_char_cap or len(query.failure_text) > self.config.query_char_cap:
            raise ValueError('Query cap exceeded')
        if mode == 'explicit' and not query.record_id and not query.text.strip():
            raise ValueError('Nonempty query or opaque record ID required')
        fingerprint = digest((mode, query, event, self.state.revision))
        with self.ledger.lock:
            if mode == 'initial' and self.initial_request_id not in (None, request_id):
                raise ValueError('Startup already attempted; no ledger rollover')
            old = self.ledger.entries.get(request_id)
            if old and old[2] != 'failed':
                if old[0] != fingerprint:
                    raise ValueError('Request ID input conflict')
                return old[1]
            payload, ids = '', ()
            status = 'NO_ADDITIONAL_MEMORY' if mode == 'explicit' else ''
            remaining = self.ledger.remaining
            structured = self.name in ('B3', 'B4', 'B5', 'M1', 'A1')
            if mode == 'initial' and self.name in ('B1', 'B2'):
                # Chronological capped reference; no hidden richer source.
                candidates = [r for r in self.store.records if r.kind == 'history'] if self.name == 'B1' else [r for r in self.store.records if r.kind != 'history']
                def reference(items, truncated):
                    if self.name == 'B1':
                        return block({'format': 'raw_trace', 'records': items, 'truncated': truncated})
                    markdown = '# Historical extractive handoff\n' + '\n'.join(
                        f"- {item['record'].kind}; revision={item['record'].workspace_digest or 'unknown'}; "
                        f"unverified={item['historical_unverified']}: {item['record'].content}" for item in items)
                    return block({'markdown': markdown, 'truncated': truncated})
                chosen = []
                for r in candidates:
                    item = {'historical_unverified': r.source_kind == 'agent_message', 'record': r}
                    trial = reference(chosen + [item], True)
                    if len(trial.encode()) > min(remaining, self.config.reference_cap_bytes):
                        break
                    chosen.append(item)
                payload = reference(chosen, len(chosen) < len(candidates))
                if len(payload.encode()) > min(remaining, self.config.reference_cap_bytes):
                    raise ValueError('Reference header does not fit')
                ids = tuple(item['record'].id for item in chosen)
            elif structured:
                initial = mode == 'initial'
                if initial:
                    payload = block({'essential_state': self.l1})
                    if len(payload.encode()) > remaining:
                        raise ValueError('L1 including constraints does not fit')
                    ids = self.l1.referenced_ids
                retrieve = (initial and self.name == 'B3') or (mode == 'explicit' and self.name != 'B3') or (
                    mode == 'auto' and event is not None and self.should_trigger(event))
                if retrieve:
                    cap = remaining if initial else min(remaining, self.config.max_event_memory_bytes)
                    chosen = []
                    for _, _, rid, data in self._rank(query, 'static' if initial else mode, event):
                        trial = payload + block({'records': chosen + [data]})
                        if len(trial.encode()) <= cap and (initial or len(chosen) < self.config.max_records_per_event):
                            chosen.append(data)
                            self.audit.append({'id': rid, 'packing_reason': 'selected'})
                        else:
                            self.audit.append({'id': rid, 'packing_reason': 'event_or_total_cap' if len(trial.encode()) > cap else 'record_count_cap'})
                    if chosen:
                        payload += block({'records': chosen})
                        ids += tuple(item['record'].id for item in chosen)
                        status = ''
                    elif mode == 'explicit' and remaining < len(block({'records': []}).encode()):
                        status = 'BUDGET_EXHAUSTED'
            raw_bytes = 0
            for r in self.store.records:
                if r.id in ids and r.id not in self.l1.referenced_ids:
                    try:
                        excerpt = json.loads(r.content).get('excerpt', r.content)
                    except (ValueError, AttributeError):
                        excerpt = r.content
                    raw_bytes += len(excerpt.encode('utf-8'))
            delivery = Delivery(request_id, payload, ids, status, raw_bytes)
            if query.record_id and payload:
                self.audit.append({'reason': 'explicit_id_refetch', 'id': query.record_id})
            reserved = self.ledger.reserve(fingerprint, delivery)
            if mode == 'initial':
                self.initial_request_id = request_id
            return reserved

    def on_tool_completed(self, request_id, event):
        # Returns only the additional memory. M2 will append it to untouched output.
        return self.request(request_id, 'auto', event.query, event)
