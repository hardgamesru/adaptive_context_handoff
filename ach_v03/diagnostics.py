"""Local technical diagnostics without frame locals or source text."""
import json
import os
import re
import traceback
from datetime import datetime, timezone
from pathlib import Path


def redact(message):
    for name in ('USERPROFILE', 'TEMP', 'TMP', 'CODEX_HOME'):
        directory = os.environ.get(name)
        if directory:
            for spelling in {directory, directory.replace('\\', '/'), directory.replace('\\', '\\\\')}:
                message = re.sub(re.escape(spelling), '<private-path>', message, flags=re.I)
    message = re.sub(r'(?i)\bBearer\s+[^\s,;]+', 'Bearer <redacted>', message)
    message = re.sub(
        r'''(?i)(["']?(?:access_token|refresh_token|id_token|api[_-]?key|password|secret|authorization|cookie)["']?\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)''',
        r'\1<redacted>', message,
    )
    return re.sub(r'\b(?:sk-[A-Za-z0-9_-]{8,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)', '<redacted>', message)


def record_exception(directory, phase, exc):
    frames = traceback.extract_tb(exc.__traceback__)
    lines = [f'  File "{redact(f.filename)}", line {f.lineno}, in {f.name}' for f in frames]
    message = redact(str(exc))
    row = {'timeUtc': datetime.now(timezone.utc).isoformat(), 'phase': phase,
           'type': type(exc).__name__, 'message': message,
           'traceback': '\n'.join(['Traceback (most recent call last):', *lines,
                                   f'{type(exc).__name__}: {message}'])}
    try:
        with (Path(directory) / 'diagnostics.jsonl').open('a', encoding='utf8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    except OSError:
        # A failed diagnostic write must not replace the original exception.
        pass
