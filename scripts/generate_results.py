"""Regenerate public CSV tables, study aggregates and SVG figures offline."""
from collections import Counter
import csv
from decimal import Decimal
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'results'
METHODS = ('B4-v02', 'M1-v02', 'M1-v03')
COLORS = ('#48667f', '#9b6134', '#197970')


def read(name):
    return json.loads((ROOT / name).read_text(encoding='utf-8'))


def table(name, rows):
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with (ROOT / name).open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (list, dict)) else v for k, v in row.items()})


def chart(name, title, subtitle, unit, groups, labels, display):
    """Draw grouped horizontal bars with a zero origin and directly labelled values."""
    width, plot_x, plot_width = 860, 250, 500
    top, line, gap = 92, 31, 17
    height = top + sum(len(values) * line + gap for _, values in groups) + 60
    ceiling = max(value for _, values in groups for value in values) or 1
    bits = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
            f'<title>{escape(title)}</title><desc>{escape(subtitle)}. {escape(unit)}.</desc>',
            f'<rect width="{width}" height="{height}" fill="#fff"/>']
    def text(x, y, value, size=13, anchor='start'):
        bits.append(f'<text x="{x}" y="{y}" font-family="sans-serif" font-size="{size}" text-anchor="{anchor}" fill="#172634">{escape(str(value))}</text>')
    text(24, 32, title, 22)
    text(24, 58, subtitle)
    y = top
    for group, values in groups:
        text(24, y + 13, group, 14)
        for i, value in enumerate(values):
            if labels:
                text(plot_x - 12, y + 14, labels[i], 12, 'end')
            bar = plot_width * value / ceiling
            color = COLORS[i % len(COLORS)] if labels else COLORS[0]
            bits.append(f'<rect x="{plot_x}" y="{y}" width="{bar:.3f}" height="18" fill="{color}"/>')
            text(plot_x + bar + 9, y + 14, display(value))
            y += line
        y += gap
    bits.append(f'<line x1="{plot_x}" y1="{top-5}" x2="{plot_x}" y2="{y-gap-11}" stroke="#617686"/>')
    text(plot_x, y + 11, f'0  ·  {unit}')
    bits.append('</svg>')
    (ROOT / 'figures' / (name + '.svg')).write_text('\n'.join(bits) + '\n', encoding='utf-8')


def main():
    rows = read('final_evaluation.json')
    final = [r for r in rows if r['method'] in METHODS]
    instances = list(dict.fromkeys(r['instance'] for r in final))
    assert len(final) == len(instances) * len(METHODS)
    index = {(r['instance'], r['method']): r for r in final}
    assert len(index) == len(final)
    for r in rows:
        assert r['total_tokens'] == r['input_tokens'] + r['output_tokens']
        assert r['uncached_input_tokens'] == r['input_tokens'] - r['cached_input_tokens']
        assert r['uncached_total_tokens'] == r['total_tokens'] - r['cached_input_tokens']
    keys = ('total_tokens', 'uncached_input_tokens', 'uncached_total_tokens',
            'memory_attempted_bytes', 'memory_confirmed_bytes', 'memory_uncertain_bytes',
            'memory_confirmed_records', 'automatic_deliveries', 'resolved')
    aggregate = {}
    for method in METHODS:
        selected = [index[instance, method] for instance in instances]
        aggregate[method] = {'tasks': len(selected), **{key: sum(r[key] for r in selected) for key in keys},
                             'wall_seconds': float(sum(Decimal(str(r['wall_seconds'])) for r in selected)),
                             'covered_proof_decisions':sum(r['novelty'].get('COVERED',0) for r in selected) if method=='M1-v03' else None,
                             'quality_exclusions':sum(r['quality_exclusions'] for r in selected) if method=='M1-v03' else None}
    predecessor = [r for r in rows if r['method']=='predecessor']
    contrasts = []
    for name in instances:
        for base, new in [('B4-v02', 'M1-v02'), ('B4-v02', 'M1-v03'), ('M1-v02', 'M1-v03')]:
            contrasts.append({'instance':name,'baseline':base,'method':new,
                'total_saved':index[name,base]['total_tokens']-index[name,new]['total_tokens'],
                'uncached_total_saved':index[name,base]['uncached_total_tokens']-index[name,new]['uncached_total_tokens']})
    observed = {'methods': aggregate,
                'common_predecessors': {'tasks':len(predecessor), 'total_tokens':sum(r['total_tokens'] for r in predecessor),
                                        'uncached_total_tokens':sum(r['uncached_total_tokens'] for r in predecessor)},
                'total_reduction_v03_vs_B4_percent':100*(1-aggregate['M1-v03']['total_tokens']/aggregate['B4-v02']['total_tokens']),
                'total_reduction_v03_vs_v02_percent':100*(1-aggregate['M1-v03']['total_tokens']/aggregate['M1-v02']['total_tokens'])}
    (ROOT/'aggregate_results.json').write_text(json.dumps(observed,indent=2)+'\n',encoding='utf-8')
    offline = read('offline_results.json')
    pool = read('candidate_attrition.json')
    table('final_evaluation.csv',rows)
    table('token_contributions.csv',contrasts)
    table('candidate_attrition.csv',pool)
    table('preliminary_studies.csv',read('preliminary_studies.json'))
    flat = [{'arm':r['arm'],'trajectory':r['trajectory'],**r['metrics'],'retrieval_seconds':r['retrieval_seconds']} for r in offline['results']]
    table('offline_comparison.csv',[r for r in flat if r['arm'] in ('v02','v03')])
    table('offline_ablations.csv',[r for r in flat if r['arm'].startswith('v03')])
    (ROOT/'figures').mkdir(exist_ok=True)
    live = f'Final live evaluation · {len(instances)} matched SymPy tasks · successors only'
    as_integer = lambda value: f'{value:,}'
    for name,title,unit,key,display in (
        ('final_success','Official issue resolution','issues resolved','resolved',lambda v:f'{v}/{len(instances)}'),
        ('total_tokens','Total model tokens','tokens including cached input','total_tokens',as_integer),
        ('uncached_tokens','Uncached model tokens','uncached input plus output tokens','uncached_total_tokens',as_integer),
        ('wall_time','Turn elapsed time','seconds','wall_seconds',lambda v:f'{v:,.1f}')):
        chart(name,title,live,unit,[('Sum',[aggregate[m][key] for m in METHODS])],METHODS,display)
    chart('tokens_by_task','Total tokens by task',live,'tokens including cached input',
          [(n.replace('sympy__sympy-','SymPy-'),[index[n,m]['total_tokens'] for m in METHODS]) for n in instances],METHODS,as_integer)
    historical = {r['arm']:r for r in flat if r['trajectory']=='M1'}
    unit = 'excerpt bytes without proven redundancy'
    key = 'nontrivial_not_proven_duplicate_bytes'
    labels = ('v02','v03')
    chart('offline_density','Evidence bytes per 100 wire bytes','Offline replay · 4 saved M1 trajectories',
          'excerpt bytes per 100 runtime wire bytes',[('Density',[100*historical[m][key]/historical[m]['memory_bytes'] for m in labels])],labels,lambda v:f'{v:.1f}')
    labels = ('v03',*(f'v03-minus-{x}' for x in 'QSNDC'))
    chart('offline_ablations','Evidence by component ablation','Offline replay · 4 saved M1 trajectories',unit,
          [('Evidence',[historical[m][key] for m in labels])],labels,as_integer)
    counts = Counter(r['category'] for r in pool)
    chart('candidate_attrition','Candidate disposition',f'Independent candidate pool · n={len(pool)}','candidate count',
          [(label,[counts[key]]) for label,key in [('Qualified triple','qualified_triple'),('Resolved predecessor','resolved_checkpoint'),('Checkpoint technical failure','checkpoint_technical_failure'),('Preparation stop','preparation_stop')]],(),as_integer)
    print(f'Regenerated {len(final)} matched successor rows and 8 SVG figures.')


if __name__ == '__main__':
    main()
