"""Reproduce Task 07's fixed public command through the generalized ACH broker.

No model turns. Requires previously prepared coding-source/image evidence; never
pulls images. Writes fresh evidence only, outside the coding workspace.
"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from ach.state import Runtime
from ach.workspace import ScopedRepository, PythonWorkspaceBroker
from ach.docker_runner import FixedDockerRunner
from ach.broker import IntegratedBroker
from ach.capture import Capture

ARGV=('python','-m','pytest','-rA','-p','no:cacheprovider','testing/test_compat.py')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace',type=Path,required=True)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    capture_dir=args.output.parent/(args.output.stem+'-capture')
    if args.output.exists() or capture_dir.exists():raise FileExistsError('Fresh output required')
    source=json.loads((args.evidence/'coding-source.json').read_text(encoding='utf-8'))
    image=json.loads((args.evidence/'coding-image.json').read_text(encoding='utf-8'))['codingImageId']
    repo=ScopedRepository(args.workspace,source['paths'],('src/_pytest','src/pytest.py'),
        Runtime(image,'Python 3.9.20; protected public build version 5.0.0','pytest-compat-public-v2',ARGV),protected_paths=source['protected_extra'])
    runner=FixedDockerRunner(args.workspace,image,ARGV)
    broker=IntegratedBroker(PythonWorkspaceBroker(repo,runner),repo,Capture('pytest-dev__pytest-5631',repo,capture_dir))
    before=repo.state()
    response=broker.dispatch('public-configured','poc_run_public_tests',{})
    data=json.loads(response['contentItems'][0]['text'])
    evidence={'response':response,'event':asdict(broker.capture.events[-1]),'sourceUnchanged':before==repo.state(),
              'argv':ARGV,'runtime':asdict(repo.runtime),'emptyBasePatch':repo.cumulative_patch()==''}
    args.output.write_text(json.dumps(evidence,indent=2)+'\n',encoding='utf-8')
    runner.assert_stopped()
    print(json.dumps({'exitCode':data['exitCode'],'classification':evidence['event']['outcome'],
        'wallSeconds':data['wallSeconds'],'outputTail':data['output'][-500:]}))
    return 0 if evidence['event']['outcome']=='pass' and evidence['sourceUnchanged'] and evidence['emptyBasePatch'] else 1


if __name__=='__main__':raise SystemExit(main())
