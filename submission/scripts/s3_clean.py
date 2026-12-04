"""Stage 3 - clean. Applies an explicit, ordered rule table. Every rule writes
a ledger record with rows/cells before and after and the affected row ids,
plus numeric distribution deltas. Default policy is conservative:
  * sentinel tokens -> NaN (recorded),
  * non-numeric cells in numeric columns -> NaN (raw value kept in log),
  * exact duplicate rows -> FLAGGED, kept (plan.dedup.mode='drop_exact' drops),
  * outliers / range violations -> FLAGGED, kept (plan.outlier.action='drop'
    or plan.range_action='set_nan' changes that),
  * missing values -> kept, analyses use available cases
    (plan.impute.strategy in {none, drop_rows, median, mean}).
Nothing is removed silently: row_flags.csv lists every flag per _row_id."""
import numpy as np
import pandas as pd

from common import SkillError, dump_json, load_json, resolve_col
from s1_import import is_num
from s2_profile import load_raw, numeric_cols, outlier_stats


def dist(df, cols):
    out = {}
    for c in cols:
        if c in df.columns:
            x = pd.to_numeric(df[c], errors="coerce")
            out[c] = {"n": int(x.notna().sum()), "mean": x.mean(), "sd": x.std(), "median": x.median()}
    return out


def run(ctx, log, plan):
    man = load_json(ctx.w("import_manifest.json"))
    fmap = load_json(ctx.w("field_map.json"), [])
    prof = load_json(ctx.w("profile.json"), {})
    if not man:
        raise SkillError("E_INPUT_MISSING", "import_manifest.json missing; run import first")
    prim = man["primary_table"]
    mt = plan.get("missing_tokens", [])
    df = load_raw(ctx, prim)
    if df.empty:
        raise SkillError("E_EMPTY_TABLE", "Primary table %s has no rows" % prim)
    df.insert(0, "_row_id", np.arange(1, len(df) + 1))
    cols = [c for c in df.columns if c != "_row_id"]
    ncols = numeric_cols(fmap, prim)
    for c in plan.get("numeric_cols") or []:
        rc = resolve_col(c, cols, fmap)
        if rc and rc not in ncols:
            ncols.append(rc)
    gcol = resolve_col(plan.get("group_col"), cols, fmap) if plan.get("group_col") else None
    if gcol in ncols:
        ncols.remove(gcol)
    flags = pd.DataFrame({"_row_id": df["_row_id"]})
    rules = []
    rows_raw = len(df)

    def rule(rid, desc, before_rows, after_rows, cells=0, affected=None, **kw):
        r = {"rule_id": rid, "description": desc, "rows_before": int(before_rows), "rows_after": int(after_rows),
             "cells_changed": int(cells), "n_rows_affected": len(affected or []),
             "affected_row_ids_sample": [int(a) for a in (affected or [])[:50]]}
        r.update(kw)
        rules.append(r)
        log.ledger("clean", rid, desc, **{k: v for k, v in r.items() if k not in ("rule_id", "description")})

    # C1 trim whitespace (already stripped at import) + normalise label case variants
    if gcol:
        orig = df[gcol].copy()
        canon = {}
        for v in orig.unique():
            key = str(v).strip().lower()
            canon.setdefault(key, str(v).strip())
        df[gcol] = orig.map(lambda v: canon[str(v).strip().lower()])
        ch = orig != df[gcol]
        rule("C1", "Normalise group labels that differ only by case/whitespace (%s)" % gcol,
             len(df), len(df), cells=ch.sum(), affected=list(df["_row_id"][ch]))

    # C2 missing tokens -> NaN
    tok = df[cols].isin(mt)
    n_tok = int(tok.values.sum())
    aff = list(df["_row_id"][tok.any(axis=1)])
    df[cols] = df[cols].mask(tok)
    flags["missing_any"] = tok.any(axis=1).values
    rule("C2", "Sentinel/missing tokens %s -> NaN" % list(mt)[:12],
         len(df), len(df), cells=n_tok, affected=aff,
         by_column={c: int(tok[c].sum()) for c in cols if tok[c].sum()})

    # C3 numeric coercion
    bad_log = []
    before = dist(df, ncols)
    for c in ncols:
        s = df[c]
        bad = s.notna() & ~s.astype(str).apply(is_num)
        if bad.any():
            for rid, v in zip(df["_row_id"][bad], s[bad]):
                bad_log.append({"_row_id": int(rid), "column": c, "raw_value": v})
        df[c] = pd.to_numeric(s.where(~bad), errors="coerce")
    if bad_log:
        pd.DataFrame(bad_log).to_csv(ctx.w("tables", "coercion_failures.csv"), index=False)
    flags["type_coerced"] = df["_row_id"].isin([b["_row_id"] for b in bad_log]).values
    rule("C3", "Coerce numeric columns; non-numeric cells -> NaN (raw values in coercion_failures.csv)",
         len(df), len(df), cells=len(bad_log), affected=sorted(set(b["_row_id"] for b in bad_log)),
         columns=ncols)

    # C4 range violations
    rv = prof.get("range_violations") or {}
    action = plan.get("range_action", "flag")
    rv_ids = set()
    cells = 0
    for c, v in rv.items():
        if c not in df.columns:
            continue
        lo, hi = v["range"]
        x = df[c]
        bad = pd.Series(False, index=df.index)
        if lo not in (None, "") and is_num(lo):
            bad |= x < float(lo)
        if hi not in (None, "") and is_num(hi):
            bad |= x > float(hi)
        rv_ids |= set(df["_row_id"][bad])
        if action == "set_nan":
            df.loc[bad, c] = np.nan
            cells += int(bad.sum())
    flags["range_violation"] = df["_row_id"].isin(rv_ids).values
    rule("C4", "Range checks from dictionary/plan; action=%s" % action, len(df), len(df), cells=cells,
         affected=sorted(rv_ids), action=action)

    # C5 duplicates
    dmode = (plan.get("dedup") or {}).get("mode", "flag")
    keys = [resolve_col(k, cols, fmap) for k in ((plan.get("dedup") or {}).get("keys") or [])]
    keys = [k for k in keys if k] or cols
    dup = df.duplicated(subset=keys, keep="first")
    dup_any = df.duplicated(subset=keys, keep=False)
    flags["duplicate_of_earlier_row"] = dup.values
    flags["in_duplicate_group"] = dup_any.values
    # map each duplicate to its first occurrence
    first_of = {}
    if dup.any():
        grp = df[dup_any].groupby(keys, sort=False, dropna=False)["_row_id"].apply(list)
        for ids in grp:
            for r in ids[1:]:
                first_of[int(r)] = int(ids[0])
    flags["duplicate_first_row_id"] = flags["_row_id"].map(lambda r: first_of.get(int(r)))
    b = len(df)
    dropped = list(df["_row_id"][dup])
    if dmode in ("drop_exact", "drop", "drop_key") and dup.any():
        df = df[~dup].copy()
    rule("C5", "Duplicates on %s: mode=%s (%d extra rows in %d groups)" % (
        "all columns" if keys == cols else keys, dmode, int(dup.sum()), len(set(first_of.values()))),
         b, len(df), affected=dropped, mode=dmode, keys=keys if keys != cols else "all")

    # C6 outliers (flag by default)
    ocfg = plan.get("outlier") or {}
    oact, k = ocfg.get("action", "flag"), float(ocfg.get("k", 1.5))
    oflag = pd.Series(False, index=df.index)
    per_col = {}
    for c in ncols:
        st = outlier_stats(df[c], k=k)
        if st and st["n_iqr_outliers"]:
            m = (df[c] < st["lower_fence"]) | (df[c] > st["upper_fence"])
            per_col[c] = int(m.sum())
            oflag |= m
    flags["iqr_outlier_any"] = flags["_row_id"].isin(df["_row_id"][oflag]).values
    b = len(df)
    if oact == "drop":
        df = df[~oflag].copy()
    rule("C6", "Tukey IQR outliers (k=%.2g): action=%s" % (k, oact), b, len(df),
         affected=list(df["_row_id"][oflag]) if oact != "drop" else list(flags["_row_id"][flags["iqr_outlier_any"]]),
         by_column=per_col, action=oact)

    # C7 missing handling
    strat = (plan.get("impute") or {}).get("strategy", "none")
    b = len(df)
    nmiss = int(df[cols].isna().values.sum())
    if strat == "drop_rows":
        m = df[cols].isna().any(axis=1)
        aff = list(df["_row_id"][m])
        df = df[~m].copy()
        rule("C7", "Drop rows with any missing value", b, len(df), affected=aff, strategy=strat)
    elif strat in ("median", "mean"):
        aff, cells = set(), 0
        for c in ncols:
            m = df[c].isna()
            if m.any():
                val = df[c].median() if strat == "median" else df[c].mean()
                df.loc[m, c] = val
                cells += int(m.sum())
                aff |= set(df["_row_id"][m])
        flags["imputed"] = flags["_row_id"].isin(aff).values
        rule("C7", "Impute numeric NaN with column %s" % strat, b, len(df), cells=cells,
             affected=sorted(aff), strategy=strat)
    else:
        rule("C7", "Missing values kept as NaN; each analysis uses available cases (n reported per test)",
             b, len(df), cells=0, affected=[], strategy="none", n_missing_cells=nmiss)

    after = dist(df, ncols)
    delta = {c: {"mean_before": before[c]["mean"], "mean_after": after[c]["mean"],
                 "n_before": before[c]["n"], "n_after": after[c]["n"]} for c in ncols if c in before and c in after}
    df.to_csv(ctx.w("tables", "clean.csv"), index=False)
    flags.to_csv(ctx.w("tables", "row_flags.csv"), index=False)
    pd.DataFrame([{k: (v if not isinstance(v, (list, dict)) else str(v)) for k, v in r.items()} for r in rules]) \
        .to_csv(ctx.w("tables", "rules_table.csv"), index=False)
    summ = {"table": prim, "rows_raw": rows_raw, "rows_clean": int(len(df)), "rows_removed": rows_raw - int(len(df)),
            "columns": list(df.columns), "numeric_cols": ncols, "group_col": gcol, "rules": rules,
            "distribution_delta": delta,
            "flag_counts": {c: int(flags[c].fillna(False).astype(bool).sum()) for c in flags.columns
                            if c not in ("_row_id", "duplicate_first_row_id")}}
    dump_json(summ, ctx.w("clean_summary.json"))
    # row-accounting invariant: raw = clean + explicitly removed
    removed = sum(r["rows_before"] - r["rows_after"] for r in rules)
    if rows_raw - removed != len(df):
        raise SkillError("E_INTERNAL", "Row accounting mismatch: %d - %d != %d" % (rows_raw, removed, len(df)))
    return {"rows_raw": rows_raw, "rows_clean": int(len(df))}
