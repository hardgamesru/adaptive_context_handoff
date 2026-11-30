# Algorithm

The immutable store binds evidence to a task and checkpoint. Records carry a stable ID, type, provenance, dependencies, observed content and optional coordinates. Typed evidence covers source reads, modifications, tests and diagnostics. Statements and history carry different admission rules. EssentialState is sent independently.

The score is

```text
0.50 L + 0.35 E + 0.15 V − 0.10 C
L = BM25 / (1 + BM25)
E = 1 for an exact aligned path/tag or test-failure entity, otherwise 0
V = 1 for current match, 0.5 for eligible unknown, 0 for stale/unsupported
C = min(1, reference encoding size in bytes / 1024)
```

BM25 uses k1 = 1.2 and b = 0.75. Automatic selection applies relevant-kind, action-specific entity and freshness gates, then the 0.20 threshold. M1 triggers on successful reads and failed public tests. B4 uses explicit retrieval. Explicit IDs can retrieve history with state labels. Stable ordering uses score, sequence and record ID. Final limits include 12,000 bytes overall, 3,500 bytes per event, 2,400 bytes per record and three records per event. The exact escaped UTF-8 envelope is charged at reservation.

v0.1 is preserved in `memory/policies_v01.py`. v0.2 replaces its file-hash-only same-output shortcut with exact span/content checks. v0.3 uses:

| Component | Behavior |
|---|---|
| Q | Suppress provably empty, marker-only, boilerplate denial or transport-only content in auto retrieval. Retain explicit access. |
| S | Extract bounded AST or lexical blocks from observed bytes. Preserve origins, partial coverage and unknown metadata. |
| N | Require the same path, revision and complete exact byte coverage over returned ranges. Earlier observations require exact scoped receipt. |
| D | Compare certified patch units with current observed source or receipt-backed same-event facts. Retain independent before/relation evidence. |
| C | Transmit compact labeled units. Preserve host-side provenance and keep the scoring reference cost independent of compact wire rendering. |

```text
freeze(trace, state) -> essential state, versioned stores
on_tool_completion(action, normal_result):
    collect scoped observed bytes
    if action triggers auto retrieval:
        score original records and apply eligibility gates
        apply quality and coverage proofs to the evidence view
        serialize and pack under actual remaining byte caps
        append memory separately from the normal tool result
    on exact scoped receipt:
        acknowledge the reservation and record verified observations
```

Extraction is bounded by capture, AST node and depth limits. Ranking scans the store and sorts eligible candidates. Coverage queries use a per-path/revision interval list and have worst-case linear traversal in retained matching intervals plus byte comparison. Initial receipt ambiguity, missing metadata and stale states remain explicit. A new context epoch deactivates earlier observation proofs and retains budget charges.
