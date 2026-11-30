# Results

The final outcome is three successes out of four for each method. All methods resolved SymPy-18698, SymPy-13031 and SymPy-13551. All three failed the F2P test on SymPy-13974 while maintaining all four P2P tests there. The public tables retain that task and report five counters for token usage plus separate confirmed, attempted and uncertain delivery bytes.

The v0.3 vs v0.2 total difference is 507,328 tokens. SymPy-13031 contributed 562,023, and the other three summed to 54,695 additional tokens. Relative to B4, v0.3 used fewer total tokens on each task. Relative to both baselines, aggregate uncached total was higher. The four shared predecessors used 208,370 total and 87,026 uncached total tokens. The method sums exclude these shared costs. [Per-task contributions](../results/token_contributions.csv)

## Offline replay

The comparison used 56 fixed-action replays, 476 trigger rows, eight historical successor trajectories and seven configurations, including five leave-one-component-out ablations. On the four M1 trajectories:

| Metric | v0.2 | v0.3 |
|---|---:|---:|
| Records | 23 | 46 |
| Proven low-information records | 7 | 0 |
| Proven duplicate records | 2 | 0 |
| Excerpt bytes | 3,417 | 8,898 |
| Nontrivial excerpt bytes without proven duplication | 2,845 | 8,898 |
| Runtime wire bytes | 22,886 | 30,039 |
| Retrieval processing, seconds | 0.951 | 2.462 |

v0.3 provided about 3.1× the nontrivial excerpt bytes without proven redundancy, while sending more total wire bytes and spending more processing time. Disabling D gives the same selection in this replay because the historical trace lacks checked modification certificates. Historical source spans or normal receipts may also be missing. Alternative envelope receipt is UNKNOWN. “Without proven duplication” conveys the limits of the proof; it does not establish usefulness or novelty to the model.

## Preliminary evidence

Series01 recorded three complete pairs (paired resolved difference 0). Series02 recorded four pairs (one B4-only success). The Pylint Series02 report has a collection confound: missing `appdirs` prevented the target from executing even though the official infrastructure flag did not record that issue. The individual preliminary statuses remain in a separate table. The fixed-action replay reuses development evidence from that series. It does not add live model outcomes.

The final pool disposition is four qualified triples, seven resolved predecessors, three technical checkpoint failures and six earlier preparation stops. The pool includes the separate Pytest-5809 block and its consumed attempt. See [all result artifacts](../results/README.md).
