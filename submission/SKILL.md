---
name: multistep-data-analysis
description: Reproducible multi-step analysis of scientific tabular data (CSV/TSV/UCI .data/Excel/JSON/SQLite) from raw files to a verifiable report. Use when a task asks to import, check fields, clean (missing values, duplicates, outliers), run statistics (group comparison, correlation, regression) with assumption checks, query a SQLite database, draw figures, and write a report plus result.json with evidence, quality checks and uncertainty. Scripts do the computation; the agent makes the decisions and writes the interpretation.
---

# Multistep data analysis (import → clean → stats → SQL → figures → report → verify)

Scripts in `scripts/` do every computation and write an audit trail. **You** read the task,
pick the analysis roles, run the commands, check the QC, and write the interpretation.
Never type numbers yourself: every number must come from the files the scripts produce.

`$S` below is the directory containing this file (normally `/skills/weekly-skill`); shell
state may not persist between tool calls, so write the full path or prefix each call with
`S=/skills/weekly-skill;`.
Defaults: input `/input`, work `/app/work`, output `/app/output` (override with
`--input-dir/--work-dir/--output-dir`). Needs python3 + pandas, numpy, scipy, matplotlib
(statsmodels not needed). Each command prints one JSON line.

## Fast path (aim for ≤ 12 tool calls; budget is 64 requests / 900 s)

1. **Intake** – writes an honest `partial` result.json immediately.
   `python3 $S/scripts/run_pipeline.py intake`
   → shows case_id, contract fields, materials, task.md path.
2. **Read the task** – `cat` task.md (and the data dictionary / `.names` file if a table has
   no header). Decide: which table, which column is the group (categorical comparison) or
   the target (numeric outcome), what SQL the task asks for, how duplicates should be treated.
3. **Set the plan** (one command, several keys; values are JSON when they parse as JSON):
   ```bash
   python3 $S/scripts/run_pipeline.py set group_col=species \
     'sql_queries=[{"name":"n_by_species","sql":"SELECT species, COUNT(*) n FROM iris GROUP BY species"}]'
   ```
   Common keys (full list: `references/plan_reference.md`): `primary_table`, `group_col`,
   `target_col`, `id_col`, `predictors`, `analysis_cols`, `tables.<t>.columns=[...]`
   (names for a header-less file, in file order), `dedup.mode=flag|drop_exact`,
   `outlier.action=flag|drop`, `impute.strategy=none|drop_rows|median|mean`, `ranges`,
   `nonnegative_cols`, `missing_tokens`, `alpha`, `sql_queries`.
   Column names may be given raw or as the snake_case name; they are matched case-insensitively.
4. **Run everything**: `python3 $S/scripts/run_pipeline.py run`
   (≈5–30 s). The JSON shows stage status, failed QC checks, unfilled contract fields and
   the headline.
5. **Check, fix, re-run only what changed** – if a stage failed or roles were wrong:
   look at `errors`, then `set ...` and `python3 $S/scripts/run_pipeline.py from <stage>`
   (`import|profile|clean|stats|sql|plots|report`). Changing columns/tables → `from import`;
   roles → `from profile`; cleaning policy → `from clean`; only SQL → `from sql`.
   Read `/app/output/report.md` sections 0, 3, 4 and 8 (short) to understand the results.
6. **Write the interpretation** (numbers copied exactly from report.md / results.json):
   ```bash
   python3 $S/scripts/run_pipeline.py note --summary "..." --interpretation "..." \
     --review "item a human must confirm" --uncertainty "..." --field some_contract_field='"value"'
   ```
   Use `--field` only for contract fields listed as unfilled that you can fill from real outputs.
7. **Finalize**: `python3 $S/scripts/run_pipeline.py finalize` → rebuilds report, publishes
   outputs, writes `/app/output/result.json`, runs QC. Done. Reply with status, headline
   and where the files are.

If time is short at any point: run `finalize` – a partial result with its limits stated is
better than none. `status` prints the current summary at any time.

## Decisions you own (scripts give heuristic defaults – check them against task.md)

| Task says | Do |
|---|---|
| compare groups / species / treatments | `group_col=<categorical column>` |
| relationship with / predict / effect on Y | `target_col=Y` (correlation + OLS with diagnostics) |
| specific variables only | `analysis_cols=[...]` (and/or `predictors=[...]`) |
| "remove duplicates" | `dedup.mode=drop_exact`; otherwise duplicates are **flagged and kept** and a with/without comparison is reported |
| a variant / version / corrected file | `primary_table=<that table>`; other same-shape tables are compared cell by cell automatically |
| query the database | `sql_queries=[...]` (read-only; SELECT/WITH/PRAGMA only); SQL-vs-pandas cross-checks run automatically |
| values must be in a range / non-negative | `ranges={"col":[lo,hi]}` / `nonnegative_cols=[...]` (flag by default; `range_action=set_nan` to blank) |

Method choice (normality, variance, Welch/Kruskal, post hoc, Holm, effect sizes) is automatic
and logged with the reason – see `references/stats_decision_tree.md`. Do not override it
unless the task requires a specific test; if it does, compute it in a small script under
`/app/work/custom_*.py`, save outputs under `/app/output/extra/`, and record it with
`note --change "custom: what/why/file"`.

## What gets produced (`/app/output`)

`result.json` (every contract field + `_pipeline` evidence block) · `report.md/.html` +
`report_preview.pdf` · `tables/` (field_map, clean, row_flags, rules_table, descriptive,
group_tests, posthoc, correlations, regression, sql__*) · `figures/*.png` each with
`*_data.csv` · `logs/ledger.jsonl` (every rule: rows before/after, affected row ids) ·
`logs/issues.jsonl` · `qc_report.json` · `numbers_used.json` (each printed number → key →
source) · `raw_snapshot/` (inputs + sha256) · `code/` (scripts, plan, `reproduce.sh`) ·
`evidence_index.json`. Schema: `references/output_schema.md`.

## Rules

- Do not edit result.json, report.md or tables by hand; change the plan or use `note`.
- Never fabricate data, numbers, software state or query results. Missing → say so.
- Status is computed: `complete` only if all stages ran and every QC check passed;
  otherwise `partial` (limits listed) or `failed` (no readable data).
- Nothing is dropped silently: removals only via explicit rules, each in the ledger.
- Errors have codes (`E_EMPTY_TABLE`, `E_MISSING_COLUMN`, `E_TYPE_MISMATCH`, `E_DIV_ZERO`,
  `E_ENCODING`, `E_DB_CONNECT`, `E_DB_QUERY`, `E_PERMISSION`, `E_DEPENDENCY`, …):
  what each means and what to do → `references/failure_playbook.md`.
- Figures use ASCII text (headless fonts); the report is Chinese with English method names.
