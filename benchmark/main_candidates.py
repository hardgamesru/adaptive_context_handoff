"""Predeclared public-metadata-only candidate selection; no patch/outcome columns."""
import json
from pathlib import Path
import random
import pyarrow.parquet as pq

DATASET_REVISION='78f471bf655a3137b2e8a75af1501690ec009ec3'
SEED=20261125
EXCLUDED={'psf__requests-2931','psf__requests-6028','pytest-dev__pytest-5631','pytest-dev__pytest-5787','sphinx-doc__sphinx-8548'}
QUEUE=[('pytest-dev/pytest','1-4 hours'),('sympy/sympy','1-4 hours'),('sphinx-doc/sphinx','1-4 hours'),
       ('django/django','15 min - 1 hour'),('pylint-dev/pylint','15 min - 1 hour'),('pydata/xarray','15 min - 1 hour'),
       ('astropy/astropy','1-4 hours'),('scikit-learn/scikit-learn','15 min - 1 hour'),
       ('matplotlib/matplotlib','<15 min fix'),('mwaskom/seaborn','<15 min fix')]


def main():
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('study_preparation/dataset'))
    args=parser.parse_args()
    out=args.output;out.mkdir(parents=True,exist_ok=False)
    rows=pq.read_table('benchmark/preflight/psf__requests-2931/private/pinned.parquet',columns=[
        'instance_id','repo','base_commit','difficulty','problem_statement','image','version']).to_pylist()
    randomizer=random.Random(SEED);selected=[]
    for order,(repo,wanted) in enumerate(QUEUE,1):
        candidates=sorted([r for r in rows if r['repo']==repo and r['instance_id'] not in EXCLUDED],key=lambda r:r['instance_id'])
        stratum=[r for r in candidates if r['difficulty']==wanted]
        fallback=not bool(stratum)
        if fallback:stratum=candidates
        randomizer.shuffle(stratum);row=stratum[0]
        selected.append(dict(order=order,**row,dataset_revision=DATASET_REVISION,requested_difficulty=wanted,
            difficulty_fallback=fallback,status='NOT PREFLIGHTED',selection='seeded public-metadata stratum; no outcomes/gold paths'))
    (out/'candidates.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in selected),encoding='utf-8')
    (out/'selection.json').write_text(json.dumps({'seed':SEED,'queue':QUEUE,'excludedDevelopmentIds':sorted(EXCLUDED),
        'metadataColumnsOnly':True,'datasetRevision':DATASET_REVISION},indent=2)+'\n',encoding='utf-8')
    print(json.dumps([{k:r[k] for k in ('order','instance_id','repo','difficulty','difficulty_fallback','base_commit','image')} for r in selected],indent=2))


if __name__=='__main__':main()
