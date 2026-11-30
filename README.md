# Adaptive Context Handoff (ACH)

**Deterministic action-aware memory retrieval across LLM-based coding agent sessions**

When a coding session ends, a fresh agent may inherit the repository without the investigation that led to it. Sending a complete transcript consumes context and can reintroduce stale observations. ACH converts tool observations into a bounded memory store and selects evidence using the successor's current action, repository state, and confirmed prior exposure.

## What the project implements

- Deterministic retrieval with lexical ranking, exact entity alignment, freshness checks, and UTF-8 byte budgets.
- Independent sessions that share a sealed predecessor checkpoint and the same essential state.
- Source extraction from observed spans, evidence quality checks, receipt-backed novelty proofs, state-aware patch deduplication, and compact memory rendering.
- A scoped broker and a separate evaluator, with model usage, selection decisions, and delivery receipts recorded independently.

```mermaid
flowchart LR
    P[Predecessor] --> T[Scoped tool observations]
    T --> C[Canonical trace and sealed checkpoint]
    C --> L[Shared EssentialState and repository state]
    C --> S[Immutable v0.2 and v0.3 stores]
    S --> R[Deterministic retrieval]
    L --> B[B4-v02: on demand]
    L --> M[M1-v02: action aware]
    L --> N[M1-v03: action aware with Q S N D C]
    R --> B
    R --> M
    R --> N
    B --> E[Independent evaluator]
    M --> E
    N --> E
```

v0.1 established the record model and baseline policies. v0.2 requires exact range and payload coverage before treating a current read as duplicate evidence. Preliminary traces exposed generic denials, partly repeated reads, and weak diagnostic content. v0.3 addresses those cases through quality filtering (Q), structural extraction (S), session-wide novelty (N), state-aware deduplication (D), and compact rendering (C).

## Offline quick start

Use Python 3.12 from the repository root. The core implementation, synthetic example and result generator use the standard library.

```text
python -m examples.handoff
python -m scripts.generate_results
python -m unittest tests.test_memory tests.test_coverage_v02 tests.test_v03 tests.test_v03_properties
```

Git is needed for the disposable workspace tests exercised by the property suite. The example uses synthetic source and executes locally without Docker, network, or a model account. The controller template can also be inspected offline with `python -m ach_v03.controller`.

## Final matched evaluation

The final analysis uses four qualified SWE-bench Verified issues from SymPy. Each of the three successors used the same per-task checkpoint, task and essential state, with gpt-6.2-sol / medium / default. The predecessor stopped at eight functional actions or earlier completion; eligibility determines which checkpoints advance to comparison.

| Method | Resolved | Total tokens | Uncached input | Uncached total | Turn time, s | Confirmed memory, bytes |
|---|---:|---:|---:|---:|---:|---:|
| B4-v02 | 3/4 | 1,765,824 | 152,038 | 161,088 | 984.219 | 11,569 |
| M1-v02 | 3/4 | 1,947,127 | 193,641 | 203,767 | 1,041.734 | 31,405 |
| M1-v03 | 3/4 | 1,439,799 | 198,302 | 206,391 | 1,004.594 | 30,180 |

v0.3 logged **18.5% fewer aggregate total tokens than B4** and **26.1% fewer than v0.2**. Total includes cached input. Uncached totals were higher for v0.3 than both comparators. Turn time was higher than B4. All three methods resolved the same three issues, and the largest v0.3 vs v0.2 token difference came from SymPy-13031. These descriptive differences do not establish statistical superiority, lower compute, lower API cost, or lower subscription consumption.

![Per-task total tokens](results/figures/tokens_by_task.svg)

The final sample is small, uses one repository and one repetition per issue, and is conditional on checkpoint eligibility. Receipts establish delivery, while actual reliance on memory remains unobserved. [Results and limitations](docs/RESULTS.md) · [Protocol](docs/EXPERIMENTAL_PROTOCOL.md)

## Repository map

| Path | Contents |
|---|---|
| `memory/`, `memory_v03/` | Versioned memory and retrieval implementation |
| `ach/`, `ach_v03/` | Broker, capture, checkpoint, transport and controller |
| `benchmark/`, `main_study/` | Benchmark and historical orchestration utilities |
| `final_study/`, `configs/` | Plan and qualification templates, descriptive settings |
| `examples/`, `tests/`, `scripts/` | Synthetic demo, offline verification, result generation |
| `docs/`, `results/` | Technical documentation and derived results |

Use the [reproduction guide](docs/REPRODUCIBILITY.md) for the boundary between public offline analysis and the private live environment. The [algorithm specification](docs/ALGORITHM.md) describes ranking and evidence gates. Original traces, private evaluator inputs, and full historical checkpoints are retained outside this checkout.

## Citation and license

Cite **Andrei Baldin, Adaptive Context Handoff (ACH)** using the software metadata in [CITATION.cff](CITATION.cff).

The original project code is licensed under [Apache-2.0](LICENSE). The licenses and notices of third-party dependencies remain with their upstream distributions. [Licensing and attribution](docs/LICENSING.md)
