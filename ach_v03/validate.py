"""Run the full existing unittest suite with a machine-readable offline receipt."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import shlex
import time
import unittest


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = []
    def startTest(self, test):
        self.started = time.perf_counter()
        super().startTest(test)
    def record(self, test, status, detail=None):
        self.rows.append({'test': test.id(), 'status': status, 'detail': detail,
                          'seconds': time.perf_counter()-self.started})
    def addSuccess(self, test):
        super().addSuccess(test); self.record(test, 'PASS')
    def addFailure(self, test, error):
        super().addFailure(test, error); self.record(test, 'FAIL', self._exc_info_to_string(error, test))
    def addError(self, test, error):
        super().addError(test, error); self.record(test, 'ERROR', self._exc_info_to_string(error, test))
    def addSkip(self, test, reason):
        super().addSkip(test, reason); self.record(test, 'SKIP', reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    operations = Counter()
    def audit(event, values):
        if event == 'subprocess.Popen':
            command = values[0]
            if command is None:
                command = values[1][0] if isinstance(values[1], (list, tuple)) else shlex.split(values[1], posix=False)[0].strip('"')
            executable = str(command).replace('\\', '/').rsplit('/', 1)[-1].lower()
            if executable not in ('git', 'git.exe', 'python', 'python.exe', 'python3', 'python3.exe'):
                raise PermissionError('Offline validation forbids subprocess ' + executable)
            operations[executable] += 1
        elif event in ('socket.connect', 'os.system'):
            raise PermissionError('Offline validation forbids ' + event)
    sys.addaudithook(audit)
    suite = unittest.defaultTestLoader.discover('.', pattern='test*.py')
    started = time.perf_counter()
    with (args.output/'unittest.txt').open('w', encoding='utf8') as log:
        result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=Result).run(suite)
    report = {'status': 'PASS' if result.wasSuccessful() else 'FAIL', 'tests': result.testsRun,
              'passed': sum(v['status']=='PASS' for v in result.rows),
              'skipped': len(result.skipped), 'failures': len(result.failures), 'errors': len(result.errors),
              'seconds': time.perf_counter()-started, 'results': result.rows,
              'subprocess_executables': dict(operations), 'experimental_model_turns': 0,
              'network_connections': 0, 'docker_operations': 0,
              'guard': 'Only Git and local Python subprocesses; socket.connect/os.system denied'}
    (args.output/'regression.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('results','guard')}))
    if not result.wasSuccessful():raise SystemExit(1)


if __name__=='__main__': main()
