# Failure playbook

Every problem is logged to `logs/issues.jsonl` with a code and shown in report section 8.
Re-running a stage replaces that stage's earlier issues (history stays in `logs/run.log`).
A failed stage never stops later independent stages (e.g. SQL still runs if stats fail);
dependent stages are marked `skipped`. `finalize` always writes result.json.

| code | typical cause | what the pipeline does | what you do |
|---|---|---|---|
| E_INPUT_MISSING | wrong input dir, case.json absent | warn; uses folder name as case_id | check `--input-dir`; continue with what exists |
| E_CONTRACT | no output_contract found | generic result schema (all sections) | mention in summary; fill fields with `note --field` if the task names them |
| E_EMPTY_TABLE | header only / blank file | import fails → status `failed` | report it; do not invent rows |
| E_PARSE | ragged rows, bad JSON | pads/merges ragged rows and lists them | check `tables.<t>.sep/header`; `from import` |
| W_NO_HEADER | header-less file, no dictionary of matching length | names `col_1..n`; near-match name lists in the warning | `set 'tables.<t>.columns=[...]'` from the .names/dictionary, `from import` |
| W_NAMES_FROM_DICTIONARY | names taken from a dictionary | applied | verify order against the dictionary |
| E_ENCODING | non-UTF-8 file | tries utf-8-sig, utf-8, gb18030, big5, cp1252, latin-1; logs which | if text looks wrong, say so |
| E_TYPE_MISMATCH | text in numeric column / out-of-range values | non-numeric → NaN (raw kept); ranges flagged | review `coercion_failures.csv`; consider `ranges` |
| E_MISSING_COLUMN | plan names a column that does not exist | name ignored, error logged (status `partial`) | use a name from `columns` in the `set`/`run` output (suggestions in `unresolved_columns`), then `from profile` |
| E_DIV_ZERO | constant column / zero variance | statistic not computed; reported | mention; nothing to fix |
| W_CONSTANT_COLUMN | single value in a column | warned | exclude or mention |
| E_INSUFFICIENT_N | < 2 groups with n ≥ 2, too few rows for OLS | test skipped with reason | report the limitation |
| E_DB_CONNECT | corrupt / missing / not SQLite | DB skipped; queries marked failed | report; use the tabular file if equivalent |
| E_DB_QUERY | SQL error, timeout (20 s), non-read-only SQL | query failed with message | fix SQL (`PRAGMA table_info` names in `sql_results.json`; `STDEV/VARIANCE/SQRT/POWER/LN/LOG10/EXP` are available), `from sql` |
| E_PERMISSION | unreadable input / unwritable output | file skipped / clear error | report; use `--work-dir/--output-dir` if output not writable |
| E_DEPENDENCY | scipy / matplotlib missing | stats or figures skipped, tables still produced | report; do not hand-compute |
| W_SOURCE_DIFF | two versions of the data differ | diff table, review item | state which version is used and why |
| W_CROSSCHECK | SQL and pandas aggregates differ | QC check fails → partial | investigate (type casting, filters); report |
| QC_FAIL | a verification check failed | status `partial` | read `qc_report.json`; fix cause or explain |

Self-check before finishing: `run_pipeline.py status` → `qc_failed` empty, `unfilled_contract_fields`
empty (or explained), roles match the task, headline consistent with report section 0.
