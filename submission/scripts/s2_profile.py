"""Stage 2 - profile: missing (incl. sentinel tokens), type problems, exact and
key duplicates, range violations (dictionary/plan), IQR + robust-z outliers,
group balance, and cell-level diffs between tables that look like versions of
the same data (e.g. a CSV snapshot vs the SQLite copy, or two source
variants). Nothing is modified here."""
import numpy as np
import pandas as pd

from common import SkillError, dump_json, load_json, resolve_col
from s1_import import is_num


def load_raw(ctx, name):
    return pd.read_csv(ctx.w("tables", "raw__%s.csv" % name), dtype=str, keep_default_na=False)


def to_num(s, missing_tokens):
    s2 = s.where(~s.isin(missing_tokens), None)
    return pd.to_numeric(s2, errors="coerce")


def numeric_cols(field_rows, table):
    return [f["clean_name"] for f in field_rows if f["table"] == table
            and f["inferred_type"] in ("float", "integer")]


def outlier_stats(x, k=1.5, z=3.5):
    x = x.dropna()
    if len(x) < 4:
        return None
    q1, q3 = np.percentile(x, [25, 75])
    iqr = q3 - q1
    lo, hi = q1 - k * iqr, q3 + k * iqr
    med = np.median(x)
    mad = np.median(np.abs(x - med))
    rz = 0.6745 * (x - med) / mad if mad > 0 else pd.Series(0.0, index=x.index)
    return {"q1": q1, "q3": q3, "iqr": iqr, "lower_fence": lo, "upper_fence": hi,
            "n_iqr_outliers": int(((x < lo) | (x > hi)).sum()),
            "iqr_outlier_rows": [int(i) for i in x[(x < lo) | (x > hi)].index[:200]],
            "n_robust_z_gt": int((np.abs(rz) > z).sum()), "mad": mad}


def compare_tables(a, b, missing_tokens, max_report=200):
    """Cell-level comparison of two same-shaped tables (positional rows,
    columns aligned by name if names overlap else by position)."""
    if a.shape[1] != b.shape[1] or a.size > 2000000:
        return None
    common = [c for c in a.columns if c in b.columns]
    if len(common) == a.shape[1]:
        bb = b[list(a.columns)]
    else:
        bb = b.copy()
        bb.columns = a.columns
    n = min(len(a), len(b))
    diffs = []
    for c in a.columns:
        va, vb = a[c].iloc[:n].values, bb[c].iloc[:n].values
        for i in range(n):
            x, y = str(va[i]).strip(), str(vb[i]).strip()
            if x == y:
                continue
            if is_num(x) and is_num(y) and abs(float(x) - float(y)) <= 1e-9 * max(1.0, abs(float(x))):
                continue
            diffs.append({"row": i + 1, "column": c, "value_a": x, "value_b": y})
    return {"rows_a": len(a), "rows_b": len(b), "rows_compared": n, "n_cell_diffs": len(diffs),
            "diffs": diffs[:max_report], "row_count_equal": len(a) == len(b)}


def run(ctx, log, plan):
    man = load_json(ctx.w("import_manifest.json"))
    fmap = load_json(ctx.w("field_map.json"), [])
    if not man:
        raise SkillError("E_INPUT_MISSING", "import_manifest.json missing; run import first")
    mt = plan.get("missing_tokens", [])
    prim = man["primary_table"]
    df = load_raw(ctx, prim)
    df.index = np.arange(1, len(df) + 1)  # 1-based data-row ids, same as _row_id in clean.csv
    if df.shape[0] == 0:
        raise SkillError("E_EMPTY_TABLE", "Primary table %s has no rows" % prim)
    cols = list(df.columns)
    ncols = numeric_cols(fmap, prim)
    for c in plan.get("numeric_cols") or []:
        rc = resolve_col(c, cols, fmap)
        if rc and rc not in ncols:
            ncols.append(rc)
    prof = {"table": prim, "n_rows": int(df.shape[0]), "n_cols": int(df.shape[1]), "columns": []}

    # missing
    miss = {}
    for c in cols:
        tok = df[c].isin(mt)
        counts = df[c][tok].value_counts().to_dict()
        miss[c] = {"n_missing": int(tok.sum()), "pct": round(100.0 * tok.mean(), 3), "tokens": counts,
                   "rows": [int(i) for i in df.index[tok][:100]]}
    prof["missing_summary"] = {"total_missing_cells": int(sum(m["n_missing"] for m in miss.values())),
                               "rows_with_any_missing": int(df.isin(mt).any(axis=1).sum()),
                               "by_column": {c: m for c, m in miss.items() if m["n_missing"]}}

    # type problems: non-numeric values inside numeric-looking columns
    tp = {}
    for c in cols:
        f = next((x for x in fmap if x["table"] == prim and x["clean_name"] == c), {})
        if f.get("inferred_type") in ("float", "integer") or c in ncols:
            vals = df[c]
            bad = ~vals.isin(mt) & ~vals.apply(is_num)
            if bad.any():
                tp[c] = {"n_bad": int(bad.sum()), "examples": vals[bad].value_counts().head(10).to_dict(),
                         "rows": [int(i) for i in df.index[bad][:100]]}
        elif 0.5 <= (f.get("numeric_fraction") or 0) < 0.95:
            tp[c] = {"n_bad": None, "note": "column is %.0f%% numeric: mixed type; left as text"
                     % (100 * f["numeric_fraction"])}
    prof["type_problems"] = tp
    for c, v in tp.items():
        log.warn("profile", "E_TYPE_MISMATCH", "%s: %s non-numeric values in numeric column" % (c, v.get("n_bad")),
                 column=c)

    # duplicates
    id_col = resolve_col(plan.get("id_col"), cols, fmap) if plan.get("id_col") else None
    dup_mask = df.duplicated(keep=False)
    dup_first = df.duplicated(keep="first")
    dups = {"n_exact_duplicate_rows_extra": int(dup_first.sum()),
            "n_rows_in_duplicate_groups": int(dup_mask.sum()),
            "n_duplicate_groups": int(df[dup_mask].drop_duplicates().shape[0]),
            "examples": [], "id_col": id_col}
    if dup_mask.any():
        grp = df[dup_mask].groupby(list(df.columns), sort=False).groups
        for i, (k, idx) in enumerate(grp.items()):
            if i >= 20:
                break
            dups["examples"].append([int(j) for j in idx])
    if id_col:
        dk = df[id_col].duplicated(keep=False)
        dups["n_duplicate_ids"] = int(df[id_col][dk].nunique())
        nonid = [c for c in cols if c != id_col]
        dups["n_rows_dup_ignoring_id"] = int(df.duplicated(subset=nonid, keep="first").sum())
    keys = [resolve_col(k, cols, fmap) for k in (plan.get("dedup", {}) or {}).get("keys", []) or []]
    keys = [k for k in keys if k]
    if keys:
        dups["key_columns"] = keys
        dups["n_key_duplicates_extra"] = int(df.duplicated(subset=keys, keep="first").sum())
    prof["duplicates"] = dups

    # numeric stats, range, outliers
    num = pd.DataFrame({c: to_num(df[c], mt) for c in ncols})
    rng = {}
    ranges = dict(plan.get("ranges") or {})
    for f in fmap:
        if f["table"] == prim and (f.get("dict_min") not in (None, "") or f.get("dict_max") not in (None, "")):
            ranges.setdefault(f["clean_name"], [f.get("dict_min"), f.get("dict_max")])
    nonneg = plan.get("nonnegative_cols") or []
    for c in nonneg:
        rc = resolve_col(c, cols, fmap)
        if rc:
            ranges.setdefault(rc, [0, None])
    for c, (lo, hi) in ranges.items():
        rc = resolve_col(c, list(num.columns), fmap)
        if not rc:
            continue
        x = num[rc]
        bad = pd.Series(False, index=x.index)
        if lo not in (None, "") and is_num(lo):
            bad |= x < float(lo)
        if hi not in (None, "") and is_num(hi):
            bad |= x > float(hi)
        if bad.any():
            rng[rc] = {"range": [lo, hi], "n_violations": int(bad.sum()),
                       "rows": [int(i) for i in x.index[bad][:100]],
                       "values": [float(v) for v in x[bad].head(20)]}
            log.warn("profile", "E_TYPE_MISMATCH", "%s: %d values outside [%s, %s]" % (rc, bad.sum(), lo, hi))
    prof["range_violations"] = rng
    out_cfg = plan.get("outlier") or {}
    k = float(out_cfg.get("k", 1.5))
    osum = {}
    for c in num.columns:
        x = num[c]
        st = outlier_stats(x, k=k)
        desc = {"column": c, "n": int(x.notna().sum()), "mean": x.mean(), "sd": x.std(), "min": x.min(),
                "max": x.max(), "n_zero": int((x == 0).sum()), "n_unique": int(x.nunique())}
        if st:
            desc.update({k2: v for k2, v in st.items() if k2 != "iqr_outlier_rows"})
            if st["n_iqr_outliers"]:
                osum[c] = {"n_iqr_outliers": st["n_iqr_outliers"], "fences": [st["lower_fence"], st["upper_fence"]],
                           "rows": st["iqr_outlier_rows"], "n_robust_z_gt_3.5": st["n_robust_z_gt"]}
        if x.notna().sum() > 1 and x.std() == 0:
            log.warn("profile", "E_DIV_ZERO", "%s has zero variance" % c)
        prof["columns"].append(desc)
    prof["outlier_summary"] = {"method": "Tukey IQR fences (k=%.2g) + robust z (MAD) > 3.5; flagged only" % k,
                               "by_column": osum}
    for c in cols:
        if df[c].nunique(dropna=False) == 1 and len(df) > 1:
            log.warn("profile", "W_CONSTANT_COLUMN", "%s has a single value (%r) in all rows; no information for "
                     "comparisons" % (c, df[c].iloc[0]))
    # categorical / group balance
    g = resolve_col(plan.get("group_col"), cols, fmap) if plan.get("group_col") else None
    if plan.get("group_col") and not g:
        log.warn("profile", "E_MISSING_COLUMN", "group_col %s not in table" % plan.get("group_col"))
    if g:
        vc = df[g].value_counts(dropna=False)
        prof["group_balance"] = {"column": g, "counts": vc.to_dict(), "n_groups": int(vc.shape[0]),
                                 "min_group_n": int(vc.min())}
        lab = [str(v) for v in vc.index]
        near = sorted(set(l.strip().lower() for l in lab))
        if len(near) < len(lab):
            log.warn("profile", "W_LABEL_VARIANTS", "group labels differ only by case/whitespace: %s" % lab)

    # source-variant / cross-source comparisons
    vd = []
    for t, s in man["tables_summary"].items():
        if t == prim or s["cols"] != prof["n_cols"]:
            continue
        if abs(s["rows"] - prof["n_rows"]) > max(5, 0.05 * prof["n_rows"]):
            continue
        res = compare_tables(df, load_raw(ctx, t), mt)
        if res is not None:
            res.update({"table_a": prim, "table_b": t})
            vd.append(res)
            if res["n_cell_diffs"] or not res["row_count_equal"]:
                log.warn("profile", "W_SOURCE_DIFF", "%s vs %s: %d differing cells, rows %d vs %d"
                         % (prim, t, res["n_cell_diffs"], res["rows_a"], res["rows_b"]))
            pd.DataFrame(res["diffs"]).to_csv(ctx.w("tables", "variant_diff__%s__vs__%s.csv" % (prim, t)), index=False)
    prof["variant_diffs"] = vd
    pd.DataFrame(prof["columns"]).to_csv(ctx.w("tables", "profile_numeric.csv"), index=False)
    dump_json(prof, ctx.w("profile.json"))
    log.ledger("profile", "P0", "Profiled primary table (read-only)", rows=prof["n_rows"],
               missing_cells=prof["missing_summary"]["total_missing_cells"],
               exact_dup_extra=dups["n_exact_duplicate_rows_extra"],
               outlier_cols=len(osum), type_problem_cols=len(tp), range_violation_cols=len(rng),
               variant_comparisons=len(vd))
    return {"rows": prof["n_rows"], "dups": dups["n_exact_duplicate_rows_extra"],
            "missing": prof["missing_summary"]["total_missing_cells"]}
