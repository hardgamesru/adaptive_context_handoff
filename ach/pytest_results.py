"""Conservative parsing of actual pytest terminal output, not evaluator labels."""
import re


def failures(result):
    output=result.get('output','')
    lines=[line for line in output.splitlines() if line.strip()]
    terminal=lines[-1] if lines else ''
    if (result.get('timedOut') or result.get('truncated') or result.get('infraError')
            or result.get('exitCode') not in (0,1)
            or re.search(r'\b\d+ errors?\b',terminal)):
        return 'infra_error',(),()
    # Child pytest sessions can appear in captured stdout (notably pytest's own
    # tests). Only the final outer short-summary section supplies failure tags.
    summary=output.rsplit('short test summary info',1)[-1] if 'short test summary info' in output else ''
    ids=tuple(sorted(set(re.findall(r'(?m)^FAILED (\S+::\S+)',summary))))
    errors=tuple(sorted(set(re.findall(r'(?m)^FAILED \S+ - ([A-Za-z_]\w*(?:Error|Exception))\b',summary))))
    if result.get('exitCode')==0 and re.search(r'^=+ .*\b\d+ passed\b.*=+\s*$',terminal) and not re.search(r'\b\d+ failed\b',terminal):
        return 'pass',(),()
    if result.get('exitCode')==1 and ids and re.search(r'^=+ .*\b\d+ failed\b.*=+\s*$',terminal):
        return 'fail',ids,errors
    return 'infra_error',(),()
