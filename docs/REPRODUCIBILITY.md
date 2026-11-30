# Reproduction guide

## Public offline work

Tested on Windows with Python 3.12.10 and Git 2.46.0.windows.1. The targeted release suite passed 128 tests, and the example, controller template inspection, and result regeneration ran offline. From the checkout root, run the example, published table/figure generator and unit tests using the commands in the README. The core has no third-party packages; the benchmark dependencies are optional. The generator uses an allowlisted public projection. It can recompute tables and SVGs without the original logs.

## Experimental workflows

The controller accepts `--plan` and `--freeze-to`. `final_study/FINAL_SERIES_TEMPLATE.json` and `final_study/QUALIFICATION_TEMPLATE.json` describe inputs. Use a fresh run directory, issue and source descriptors, verified image IDs and host-private base/gold receipts. Freeze and inspect the plan before live use. The historical CLI uses Windows paths under `benchmark/.venv/Scripts` for the evaluator. For that layout, create the venv with `python -m venv benchmark/.venv` and use its Python to install `requirements-benchmark.txt`. The benchmark adapter expects the exact upstream commit declared there.

A live run additionally needs a compatible Codex CLI and included-usage access, Docker Desktop with Linux containers, Git, pinned benchmark inputs and images, and vetted isolated public commands. `benchmark.prepare_source` validates a pinned export and `benchmark.evaluate_reference` is the host-only harness wrapper. The publication checkout has templates and tools. Historical run commands refer to descriptors, qualification logs, and images retained in the archive, so those commands require the corresponding evidence and environment. Resume only a valid frozen plan with its journal. Exact historical replay requires the local traces.

The release keeps source namespaces and the historical entry points. Operator convenience scripts under `main_study/` and benchmark data preparation utilities contain archive-relative paths and some Windows or process-local proxy assumptions. Their help/import paths are separable from actual data acquisition. No new live run was used to validate publication.
