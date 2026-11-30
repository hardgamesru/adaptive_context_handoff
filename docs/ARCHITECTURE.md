# Architecture

1. A scoped broker executes an allowlisted read, search, edit, or public-test operation in a task workspace.
2. Capture normalizes admissible evidence into a canonical trace. Events retain task identity, ordering and available content/state metadata. Private tests and gold patches remain in the host evaluator.
3. The controller waits for terminal receipt and OS quiescence. It seals the workspace snapshot, EssentialState, trace, and both immutable stores. A branch validates the seal before cloning its own workspace.
4. The successor starts a fresh thread and receives the same task and EssentialState across methods. A normal tool response is preserved. Automatic memory, when selected, is a separate content item.
5. The transport binds receipts to thread, turn, call and exact content. An attempted delivery remains reserved when its receipt is uncertain. The v0.3 observation ledger uses verified exposures as coverage evidence.
6. A private evaluator applies each cumulative patch to its independent base using the pinned SWE-bench harness. F2P, P2P, official results and execution qualification are stored separately.

The coding workspace exposes protected public tests and authorized source operations. Model sessions use scoped capabilities and independent homes. Public actions run in a fixed-command, network-isolated Docker environment. The evaluator has its own image and private inputs. The core can run independently of all of these components.

Implementation entry points are `ach.broker.IntegratedBroker`, `ach_v03.factory.assemble`, and `ach_v03.controller`. `ach_v03.runtime` binds versioned adapters to the existing turn loop. Historical controllers and utility modules still use archive paths.
