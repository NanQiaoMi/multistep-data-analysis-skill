"""Stage 8 - verification. Independent checks on the delivered outputs:
contract coverage, referenced files exist, row accounting, orphan numbers in
the report, independent recomputation of key numbers from clean.csv, SQL
cross-checks, figure/data pairing. Writes qc_report.json."""
import os
import re

import numpy as np
import pandas as pd

from common import dump_json, load_json

NUM_TOKEN = re.compile(r"(?<![\w.\-/])[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?%?(?![\w/])", re.I)


def _close(a, b, rel=1e-6):
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return abs(a - b) <= rel * max(1.0, abs(a), abs(b))


def _num_strings(obj, acc):
    if isinstance(obj, dict):
        for v in obj.values():
            _num_strings(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            _num_strings(v, acc)
    elif isinstance(obj, str) and re.match(r"^-?\d+(\.\d+)?$", obj.strip()):
        acc.add(obj.strip())
        _num_strings(float(obj), acc)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        acc.add(str(obj))
        for f in ("%.0f", "%.1f", "%.2f", "%.3f", "%.4f", "%.2g", "%.3g", "%.4g", "%.2e", "%.1e"):
            try:
                acc.add(f % obj)
            except (TypeError, ValueError):
                pass


def known_values(ctx):
    """Numbers a careful writer may legitimately quote: raw cell values of the
    primary table, row ids, and any number stored in the result files."""
    acc = set()
    man = load_json(ctx.w("import_manifest.json"), {}) or {}
    p = ctx.w("tables", "raw__%s.csv" % man.get("primary_table"))
    if os.path.exists(p):
        raw = pd.read_csv(p, dtype=str, keep_default_na=False)
        acc |= set(raw.values.ravel().tolist())
        acc |= {str(i) for i in range(len(raw) + 2)}
    for f in ("results.json", "profile.json", "clean_summary.json", "sql_results.json", "field_map.json",
              "dictionaries.json"):
        _num_strings(load_json(ctx.w(f), {}) or {}, acc)
    # computed summary tables (descriptives, correlations, coefficients, tests, SQL results);
    # row-level tables are excluded so arbitrary numbers cannot slip through
    skip = ("clean.csv", "row_flags.csv", "regression_residuals.csv", "coercion_failures.csv")
    tdir = ctx.w("tables")
    for fn in sorted(os.listdir(tdir)) if os.path.isdir(tdir) else []:
        if not fn.endswith(".csv") or fn in skip or fn.startswith(("raw__", "variant_diff__")):
            continue
        try:
            t = pd.read_csv(os.path.join(tdir, fn))
        except Exception:  # unreadable table: its numbers are simply not whitelisted
            continue
        if len(t) <= 2000:
            for v in t.select_dtypes("number").values.ravel().tolist():
                _num_strings(v, acc)
    return acc


def orphan_numbers(md, used, extra=()):
    allowed = set(used) | set(extra)
    orphans, in_code = [], False
    for ln in md.splitlines():
        if ln.startswith("```"):
            in_code = not in_code
            continue
        if in_code or ln.startswith("#") or ln.startswith("![") or ln.startswith("> "):
            continue
        if ln.startswith("|---"):
            continue
        s = re.sub(r"`[^`]*`", " ", ln)  # identifiers / paths
        s = re.sub(r"\([^)]*\.(csv|json|png|jsonl|md|pdf)\)", " ", s)
        for m in NUM_TOKEN.finditer(s):
            tok = m.group(0)
            if tok in allowed or tok.lstrip("+") in allowed:
                continue
            if tok in ("0", "1", "-1", "2", "3", "4", "5", "10", "95%", "95", "12", "1.5", "3.5"):  # fixed method constants / labels
                continue
            orphans.append({"token": tok, "line": ln[:160]})
    return orphans


def walk_paths(obj, acc):
    if isinstance(obj, dict):
        for v in obj.values():
            walk_paths(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            walk_paths(v, acc)
    elif isinstance(obj, str) and re.match(r"^[\w./\-]+\.(csv|json|jsonl|png|md|html|pdf|sh|log)$", obj) and not obj.startswith("/"):
        acc.add(obj)


def run(ctx, log, plan):
    checks = []

    def add(cid, passed, critical, detail):
        checks.append({"id": cid, "passed": bool(passed), "critical": critical, "detail": detail})

    contract = load_json(ctx.w("contract.json"), {}) or {}
    result = load_json(ctx.o("result.json"), {}) or {}
    fields = [f["name"] for f in contract.get("fields", [])]
    missing = [f for f in fields if f not in result]
    nulls = [f for f in fields if f in result and result[f] is None]
    add("contract_fields_present", not missing, True, {"n_fields": len(fields), "missing": missing,
                                                        "null_fields": nulls})
    paths = set()
    walk_paths(result, paths)
    absent = sorted(p for p in paths if not (os.path.exists(ctx.o(p)) or os.path.exists(os.path.join(ctx.input_dir, p))))
    add("referenced_files_exist", not absent, True, {"n_paths": len(paths), "absent": absent})

    cs = load_json(ctx.w("clean_summary.json"), {}) or {}
    if cs:
        removed = sum(r["rows_before"] - r["rows_after"] for r in cs.get("rules", []))
        n_clean_file = len(pd.read_csv(ctx.w("tables", "clean.csv"))) if os.path.exists(ctx.w("tables", "clean.csv")) else None
        ok = cs["rows_raw"] - removed == cs["rows_clean"] == n_clean_file
        add("row_accounting", ok, True, {"rows_raw": cs["rows_raw"], "removed_by_rules": removed,
                                         "rows_clean": cs["rows_clean"], "rows_in_clean_csv": n_clean_file})

    if os.path.exists(ctx.w("report.md")):
        md = open(ctx.w("report.md"), encoding="utf-8").read()
        used = load_json(ctx.w("numbers_used.json"), {}) or {}
        orph = orphan_numbers(md, used, known_values(ctx))
        add("report_numbers_traceable", not orph, False, {"n_registered": len(used), "orphans": orph[:50],
                                                          "note": "orphans are numbers in report text not produced via the registry "
                                                                  "(e.g. typed by the agent); verify or remove them"})

    res = load_json(ctx.w("results.json"), {}) or {}
    if res and os.path.exists(ctx.w("tables", "clean.csv")):
        df = pd.read_csv(ctx.w("tables", "clean.csv"))
        mism = []
        g = res.get("group_col")
        for t in res.get("tests", []):
            if not t.get("group_means") or not g:
                continue
            gm = df.groupby(df[g].astype(str))[t["variable"]].mean()
            for k, v in t["group_means"].items():
                if k in gm and not _close(gm[k], v):
                    mism.append({"variable": t["variable"], "group": k, "results": v, "recomputed": gm[k]})
        reg = res.get("regression")
        if reg:
            d = df[[reg["target"]] + reg["predictors"]].dropna()
            X = np.column_stack([np.ones(len(d)), d[reg["predictors"]].values])
            b = np.linalg.lstsq(X, d[reg["target"]].values, rcond=None)[0]
            e = d[reg["target"]].values - X @ b
            r2 = 1 - (e @ e) / ((d[reg["target"]] - d[reg["target"]].mean()) ** 2).sum()
            if not _close(r2, reg["r2"], 1e-6):
                mism.append({"regression_r2": reg["r2"], "recomputed": r2})
        add("independent_recompute", not mism, True, {"mismatches": mism,
                                                      "method": "group means and OLS R2 recomputed from clean.csv with a separate code path"})

    sqlr = load_json(ctx.w("sql_results.json"), {}) or {}
    if sqlr.get("cross_checks") or sqlr.get("queries"):
        dis = [c["db_table"] for c in sqlr.get("cross_checks", []) if not c.get("all_agree")]
        failed = [q["name"] for q in sqlr.get("queries", []) if q.get("status") != "ok"]
        add("sql_crosscheck_agree", not dis, False, {"disagreeing_tables": dis,
                                                     "n_cross_checks": len(sqlr.get("cross_checks", []))})
        add("sql_queries_ok", not failed, False, {"failed_queries": failed})
    if sqlr.get("databases"):
        bad_db = [d["path"] for d in sqlr["databases"] if d.get("error")]
        add("databases_open", not bad_db, False, {"unopenable": bad_db})

    figs = load_json(ctx.w("figures.json"), []) or []
    bad = [f["id"] for f in figs if not (os.path.exists(ctx.w(f["path"])) and os.path.getsize(ctx.w(f["path"])) > 0
                                         and os.path.exists(ctx.w(f["data_path"])))]
    add("figures_have_data", not bad, False, {"n_figures": len(figs), "broken": bad})

    from common import read_jsonl
    RUN_ERR = ("E_PERMISSION", "E_MISSING_COLUMN", "E_DB_CONNECT", "E_DB_QUERY", "E_DEPENDENCY", "E_INPUT_MISSING",
               "E_PARSE", "E_CONTRACT", "E_INTERNAL", "E_EMPTY_TABLE", "E_ENCODING")
    errs = [i for i in read_jsonl(ctx.w("logs", "issues.jsonl")) if i.get("code") in RUN_ERR]
    add("no_run_errors", not errs, False, {"n": len(errs), "codes": sorted(set(i["code"] for i in errs)),
                                           "note": "data-quality findings (type mismatch, outliers) are reported "
                                                   "separately and do not count here"})
    st = load_json(ctx.w("state.json"), {}) or {}
    failed_stages = [s for s, v in (st.get("stages") or {}).items() if v.get("status") not in ("ok", "running") and s != "verify"]
    add("all_stages_ok", not failed_stages, False, {"failed_or_skipped": failed_stages})

    passed = all(c["passed"] for c in checks if c["critical"])
    qc = {"passed": passed, "n_checks": len(checks), "n_failed": sum(1 for c in checks if not c["passed"]),
          "checks": checks}
    dump_json(qc, ctx.w("qc_report.json"))
    for c in checks:
        if not c["passed"]:
            log.warn("verify", "QC_FAIL", "%s failed: %s" % (c["id"], str(c["detail"])[:300]))
    log.ledger("verify", "V0", "Quality checks", passed=passed, failed=[c["id"] for c in checks if not c["passed"]])
    return {"passed": passed, "failed": [c["id"] for c in checks if not c["passed"]]}
