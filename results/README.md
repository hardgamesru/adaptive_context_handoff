# Published result data

- `final_evaluation.json` and CSV hold four predecessor rows and twelve successor rows. Only qualified complete triples enter the method aggregates.
- `aggregate_results.json` reports sums with predecessor usage separate.
- `token_contributions.csv` gives paired differences. Positive differences indicate fewer tokens.
- `offline_results.json`, `offline_comparison.csv` and `offline_ablations.csv` report saved fixed-action replay aggregates.
- `preliminary_studies.json` and CSV preserve Series01/Series02 outcomes separately.
- `candidate_attrition.json` and CSV account for all 20 candidate slots.
- `figures/` contains eight dependency-free generated SVGs.
- `provenance.json` identifies archived machine-readable sources by digest.

Blank CSV fields or JSON null represent unavailable or inapplicable measurements. Confirmed records count delivery occurrences, not distinct IDs. Run `python -m scripts.generate_results` from the checkout root to regenerate the public tables and vector figures.
