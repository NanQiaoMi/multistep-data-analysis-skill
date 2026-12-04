# result.json

1. **Contract fields** – every field of the case's `output_contract` appears at top level.
   Each is filled from pipeline content by keyword (see `scripts/result_writer.py`, `SYNONYMS`):

| content key | filled for contract names containing | value |
|---|---|---|
| case_id | case_id | case id from case.json |
| status | status, state, outcome | `complete` / `partial` / `failed` |
| summary | summary, result, conclusion, finding | headline, key numbers, rows raw/clean |
| cleaned_data | clean | path to `tables/clean.csv`, flags, row counts |
| rules | rule | ordered cleaning rules with row/cell counts, ledger path |
| statistics | stat, test, analysis, model, regression | tests, methods + reasons, correlations, regression |
| sql | sql, query, database | queries, results paths, SQL-vs-pandas cross-checks |
| figures | figure, chart, plot | path, data path, chart type, caption, reason |
| code | code, script, reproduce | `code/` dir, `reproduce.sh`, plan |
| quality | quality, qc, check, validation | QC checks and pass/fail |
| anomalies | anomal, exception, outlier, missing, error | missing, duplicates, outliers, type problems, ranges, source diffs, issues |
| uncertainty | uncertain, limitation, caveat | list of statements |
| human_review | manual, human, confirm | items needing a person |
| field_map | field, mapping, dictionary, schema | field map path and table summaries |
| raw | raw, snapshot, original, input | materials with sha256, snapshot manifest |
| sources | source, evidence, provenance | input paths, evidence index |
| logs / versions / changes / report / artifacts | log / version, env / change / report / artifact, file | paths, environment, ledger + agent changes, report paths, file list |

   Unmapped or empty fields are `null` and listed in `_pipeline._unfilled_fields` – fill them
   with `note --field name=<json>` only from real outputs. Agent values override automatic ones.
   With no contract, all content keys are written.

2. **`_pipeline`** – skill version, write time, status, field mapping, stage states,
   uncertainty and an evidence block (sources, logs, code, report, raw snapshot).

All paths are relative to the output directory; input files are relative to the input dir.
