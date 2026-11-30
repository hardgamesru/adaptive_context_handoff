"""Separate admissible research capture; never reconstruct old operational logs."""
import difflib
import re
from memory import Event, canonical, digest
from memory.schema import safe_text
from memory.extract import chunks


def failures(result):
    if result.get('framework') == 'pytest':
        from .pytest_results import failures as pytest_failures
        return pytest_failures(result)
    output = result.get('output', '')
    ids = tuple(sorted(set(re.findall(r'(?m)^(?:FAIL|ERROR): ([^\n]+)', output))))
    errors = tuple(sorted(set(re.findall(r'(?m)^([A-Za-z_]\w*(?:Error|Exception)):', output))))
    if '_FailedTest' in output or 'Failed to import test module' in output or 'TimeoutError' in errors:
        return 'infra_error', (), ()
    if result.get('exitCode') == 0 and re.search(r'(?m)^OK\s*$', output) and re.search(r'Ran \d+ tests?', output):
        return 'pass', (), ()
    if result.get('exitCode') == 1 and re.search(r'Ran \d+ tests?', output) and re.search(r'FAILED \((?:failures|errors)=', output) and (ids or errors):
        return 'fail', ids, errors
    return 'infra_error', (), ()


def failure_query_text(event):
    """Only observed test IDs/error lines; whitespace normalized, no path hints."""
    messages = [' '.join(line.split()) for line in event.text.splitlines()
                if re.match(r'^(?:FAIL|ERROR):|^[A-Za-z_]\w*(?:Error|Exception):', line)]
    return ' '.join((*event.test_ids, *event.error_signatures, *messages))


class Capture:
    def __init__(self, task_id, repository, directory, *, max_payload_bytes=16384):
        self.repository, self.task_id = repository, task_id
        self.directory = directory.resolve()
        if self.directory.is_relative_to(repository.root):
            raise ValueError('Research capture cannot be in workspace')
        if type(max_payload_bytes) is not int or max_payload_bytes < 64:
            raise ValueError('Capture bound too small')
        self.cap = max_payload_bytes
        self.directory.mkdir(parents=True, exist_ok=True)
        self.events, self.diagnostics = [], []
        self.sealed = False
        self.coverage_metadata = False

    def clean(self, text):
        # Only known container workspace spellings are mapped. Other absolute
        # runtime frames or secret-like lines are omitted, explicitly marked.
        output = []
        omitted = False
        for line in text.splitlines(keepends=True):
            for p in self.repository.paths:
                line = line.replace('/workspace/' + p, p)
                line = line.replace(str(self.repository.root / p), p)
            try:
                safe_text(line)
            except ValueError:
                line = '[inadmissible line omitted]\n'
                omitted = True
            if len((''.join(output) + line).encode()) > self.cap:
                omitted = True
                break
            output.append(line)
        if omitted:
            # Marker is data, not invented output; original digest is recorded separately.
            marker = '[capture truncated or sanitized]'
            while output and len((''.join(output) + marker).encode()) > self.cap:
                output.pop()
            output.append(marker)
        return ''.join(output)

    def add(self, tool, outcome, text='', **metadata):
        if self.sealed:
            raise RuntimeError('Predecessor capture already frozen')
        cleaned = self.clean(text)
        partial = metadata.pop('truncated', False)
        event = Event(len(self.events) + 1, self.task_id, tool, outcome, cleaned, truncated=partial or cleaned != text, **metadata)
        self.events.append(event)
        with (self.directory / 'capture.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(canonical(event) + '\n')
        with (self.directory / 'capture_meta.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(canonical({'event_id': event.event_id, 'observed_payload_hash': digest(text.encode('utf-8')),
                'observed_payload_bytes': len(text.encode('utf-8')), 'captured_payload_bytes': len(cleaned.encode('utf-8')),
                'truncated_or_sanitized': cleaned != text, 'partial_observation': bool(partial)}) + '\n')
        return event

    def agent_item(self, item):
        # Explicit emitted commentary/final text only. Unknown/reasoning types ignored.
        if item.get('type') == 'agentMessage' and item.get('phase') in (None, 'commentary', 'partial_answer', 'final_answer'):
            return self.add('agent_message', 'success', item['text'])

    def completed(self, tool, arguments, response, before):
        data = None
        if response.get('success'):
            data = __import__('json').loads(response['contentItems'][0]['text'])
        name = {'poc_read_file': 'read_file', 'poc_write_file': 'write_file', 'replace_text':'write_file',
                'poc_run_public_tests': 'public_tests', 'poc_list_files': 'list_files'}.get(tool)
        if not name:
            if tool in ('poc_find_files', 'poc_search_text') and data is not None:
                # Discovery capture is excluded from L2 extraction, like listing;
                # it never creates a read trigger or changes core policies.
                return self.add('list_files', 'success', canonical({'tool':tool,'result':data}))
            return None
        if not response.get('success'):
            if name in ('read_file', 'write_file') and arguments.get('path') not in self.repository.paths:
                return None  # never invent or retain a foreign path
            metadata = {'file': arguments['path']} if name in ('read_file', 'write_file') else {}
            return self.add(name, 'denied', 'Tool denied; not executed', **metadata)
        if name == 'read_file':
            p = arguments['path']
            # Capture the actual returned text and its digest, not a reconstructed read.
            return self.add(name, 'success', data['content'], file=p, after_hash=dict(before.manifest)[p], truncated=data.get('partial',False), start_line=data.get('start_line') if self.coverage_metadata else None, end_line=data.get('end_line') if self.coverage_metadata else None)
        if name == 'write_file':
            p = arguments['path']
            after = self.repository.state()
            after_text = self.repository.file(p).read_bytes().decode('utf-8')
            diff = ''.join(difflib.unified_diff(arguments['_before_text'].splitlines(True), after_text.splitlines(True), fromfile=p, tofile=p))
            return self.add(name, 'success', diff, file=p, before_hash=dict(before.manifest).get(p), after_hash=dict(after.manifest)[p])
        if name == 'public_tests':
            outcome, ids, errors = failures(data)
            # Parse only admissible output; no absolute path/error-message leaks in tags.
            ids = tuple(self.clean(i) for i in ids)
            return self.add(name, outcome, data.get('output', ''), command_id=self.repository.runtime.command_id,
                            workspace_digest=before.revision, test_ids=ids, error_signatures=errors)
        return self.add(name, 'success')
