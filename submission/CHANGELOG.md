# Changelog

## 1.0.0 – 2026-12-05
- First release: 9-stage pipeline (intake, import, profile, clean, stats, sql, plots, report, verify)
  with checkpoints, resume and partial re-runs.
- Audit trail: cleaning ledger, issue codes, number registry (`numbers_used.json`), evidence index.
- Assumption-driven test selection with Holm correction and effect sizes; OLS diagnostics and CV R².
- Read-only SQL with SQL-vs-pandas cross-checks.
- result.json filled from the output contract by keyword mapping; unfilled fields listed.
- Tested on synthetic and public-format mock cases including dirty encodings, header-less files,
  empty tables, corrupt databases, missing contracts and unreadable files.
