# Changelog

## 1.0.1 – 2026-12-05
Fixes found by running the Skill with a DeepSeek agent (Codex CLI) in a simulated harness:
- Column names: `set` checks names after import and lists `unresolved_columns` with suggestions;
  unknown predictors / analysis columns are logged as `E_MISSING_COLUMN` instead of being
  silently dropped; names that still carry a unit suffix resolve to the clean name.
- Re-running a stage replaces that stage's earlier issues, so fixed problems no longer fail QC.
- SQLite connections register `SQRT`, `POWER`, `LN`, `LOG10`, `EXP`, `STDEV`/`STDDEV`/`VARIANCE`.
- `run`/`finalize`/`status` output adds `columns` and `qc_detail` (e.g. the exact orphan numbers).
- Numbers from computed summary tables (`tables/*.csv`) count as traceable.
- More Chinese synonyms for contract field mapping.

## 1.0.0 – 2026-12-05
- First release: 9-stage pipeline (intake, import, profile, clean, stats, sql, plots, report, verify)
  with checkpoints, resume and partial re-runs.
- Audit trail: cleaning ledger, issue codes, number registry (`numbers_used.json`), evidence index.
- Assumption-driven test selection with Holm correction and effect sizes; OLS diagnostics and CV R².
- Read-only SQL with SQL-vs-pandas cross-checks.
- result.json filled from the output contract by keyword mapping; unfilled fields listed.
- Tested on synthetic and public-format mock cases including dirty encodings, header-less files,
  empty tables, corrupt databases, missing contracts and unreadable files.
