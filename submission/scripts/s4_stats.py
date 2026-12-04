"""Stage 4 - statistics with assumption checks and logged method decisions.

Group comparison (plan.group_col):
  per numeric variable: Shapiro-Wilk per group + Levene (median) ->
    2 groups : Student t | Welch t | Mann-Whitney U
    3+ groups: one-way ANOVA + Tukey HSD | Welch ANOVA + Games-Howell |
               Kruskal-Wallis + Dunn (Holm)
  omnibus p-values Holm-adjusted across variables; effect sizes reported.
Association: Pearson + Spearman matrices (pairwise complete); correlations
  with plan.target_col, Holm-adjusted.
Regression (plan.target_col numeric): OLS on numeric predictors (numpy),
  VIF, Breusch-Pagan, Jarque-Bera, Durbin-Watson, HC3 SEs if heteroscedastic,
  5-fold CV R^2.
Robustness: headline results re-computed without duplicate rows / without
  flagged outliers when those exist; flips are reported.
Only scipy is required; numpy OLS avoids a statsmodels dependency."""
import math

import numpy as np
import pandas as pd

from common import SkillError, dump_json, load_json, resolve_col, resolve_many

try:
    from scipy import stats
except ImportError:  # pragma: no cover
    stats = None

NORMAL_N_CLT = 50  # groups at least this large: rely on CLT unless |skew| > 1


def holm(pvals):
    p = np.asarray([np.nan if v is None else v for v in pvals], dtype=float)
    idx = [i for i in range(len(p)) if not np.isnan(p[i])]
    out = [None] * len(p)
    m = len(idx)
    order = sorted(idx, key=lambda i: p[i])
    run = 0.0
    for r, i in enumerate(order):
        adj = min(1.0, (m - r) * p[i])
        run = max(run, adj)
        out[i] = run
    return out


def welch_anova(groups):
    k = len(groups)
    n = np.array([len(g) for g in groups], float)
    m = np.array([np.mean(g) for g in groups])
    v = np.array([np.var(g, ddof=1) for g in groups])
    if np.any(v == 0):
        raise ZeroDivisionError("zero within-group variance")
    w = n / v
    mw = np.sum(w * m) / np.sum(w)
    a = np.sum(w * (m - mw) ** 2) / (k - 1)
    tmp = np.sum((1 - w / np.sum(w)) ** 2 / (n - 1))
    b = 1 + 2 * (k - 2) / (k ** 2 - 1) * tmp
    F = a / b
    df1, df2 = k - 1, (k ** 2 - 1) / (3 * tmp)
    return F, df1, df2, stats.f.sf(F, df1, df2)


def games_howell(groups, names):
    out = []
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            a, b = np.asarray(groups[i]), np.asarray(groups[j])
            na, nb = len(a), len(b)
            va, vb = a.var(ddof=1) / na, b.var(ddof=1) / nb
            diff = a.mean() - b.mean()
            se = math.sqrt((va + vb) / 2)
            q = abs(diff) / se if se > 0 else float("inf")
            df = (va + vb) ** 2 / (va ** 2 / (na - 1) + vb ** 2 / (nb - 1))
            p = float(stats.studentized_range.sf(q, len(groups), df)) if hasattr(stats, "studentized_range") else None
            out.append({"group_a": names[i], "group_b": names[j], "mean_diff": diff, "q": q, "df": df, "p_adj": p})
    return out


def dunn(groups, names):
    allv = np.concatenate(groups)
    ranks = stats.rankdata(allv)
    N = len(allv)
    _, counts = np.unique(allv, return_counts=True)
    tie = np.sum(counts ** 3 - counts) / (12.0 * (N - 1))
    pos, rbar = 0, []
    for g in groups:
        rbar.append(ranks[pos:pos + len(g)].mean())
        pos += len(g)
    res, ps = [], []
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            se = math.sqrt((N * (N + 1) / 12.0 - tie) * (1.0 / len(groups[i]) + 1.0 / len(groups[j])))
            z = (rbar[i] - rbar[j]) / se
            p = 2 * stats.norm.sf(abs(z))
            res.append({"group_a": names[i], "group_b": names[j], "z": z, "p_raw": p})
            ps.append(p)
    for r, pa in zip(res, holm(ps)):
        r["p_adj"] = pa
    return res


def tukey(groups, names):
    if hasattr(stats, "tukey_hsd"):
        r = stats.tukey_hsd(*groups)
        out = []
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                out.append({"group_a": names[i], "group_b": names[j],
                            "mean_diff": float(np.mean(groups[i]) - np.mean(groups[j])),
                            "p_adj": float(r.pvalue[i, j])})
        return out
    return games_howell(groups, names)  # conservative fallback for old scipy


def group_test(x, g, alpha):
    d = pd.DataFrame({"x": x, "g": g}).dropna()
    names = sorted(d["g"].unique(), key=lambda v: str(v))
    groups = [d.loc[d["g"] == n, "x"].values.astype(float) for n in names]
    keep = [(n, a) for n, a in zip(names, groups) if len(a) >= 2]
    dropped = [str(n) for n, a in zip(names, groups) if len(a) < 2]
    names, groups = [k[0] for k in keep], [k[1] for k in keep]
    res = {"n_total": int(sum(len(a) for a in groups)), "groups": [str(n) for n in names],
           "group_n": [len(a) for a in groups], "groups_dropped_n_lt_2": dropped}
    if len(groups) < 2:
        res.update({"method": None, "error": "E_INSUFFICIENT_N: fewer than 2 groups with n>=2"})
        return res
    norm = []
    for n, a in zip(names, groups):
        sw = stats.shapiro(a) if 3 <= len(a) <= 5000 and np.ptp(a) > 0 else None
        sk = float(stats.skew(a)) if len(a) > 2 else None
        ok = (sw is not None and sw.pvalue >= alpha) or (len(a) >= NORMAL_N_CLT and sk is not None and abs(sk) <= 1)
        norm.append({"group": str(n), "n": len(a), "shapiro_W": None if sw is None else sw.statistic,
                     "shapiro_p": None if sw is None else sw.pvalue, "skew": sk, "normal_ok": bool(ok)})
    all_const = all(np.ptp(a) == 0 for a in groups)
    if all_const:
        res.update({"method": None, "error": "E_DIV_ZERO: zero variance in all groups"})
        return res
    lev = stats.levene(*groups, center="median")
    normal_ok = all(r["normal_ok"] for r in norm)
    eqvar = lev.pvalue >= alpha
    res["assumptions"] = {"normality": norm, "levene_W": lev.statistic, "levene_p": lev.pvalue,
                          "normal_ok": normal_ok, "equal_variance_ok": bool(eqvar),
                          "rule": "normal_ok: Shapiro p>=alpha, or n>=%d and |skew|<=1 (CLT); "
                                  "equal variance: Levene(median) p>=alpha" % NORMAL_N_CLT}
    k = len(groups)
    N = res["n_total"]
    means = [float(np.mean(a)) for a in groups]
    try:
        if k == 2:
            a, b = groups
            sp = math.sqrt(((len(a) - 1) * a.var(ddof=1) + (len(b) - 1) * b.var(ddof=1)) / (len(a) + len(b) - 2))
            dval = (a.mean() - b.mean()) / sp if sp > 0 else None
            if normal_ok and eqvar:
                t = stats.ttest_ind(a, b, equal_var=True)
                res.update(method="Student t-test", statistic=t.statistic, p=t.pvalue, df=len(a) + len(b) - 2)
            elif normal_ok:
                t = stats.ttest_ind(a, b, equal_var=False)
                res.update(method="Welch t-test", statistic=t.statistic, p=t.pvalue)
            else:
                u = stats.mannwhitneyu(a, b, alternative="two-sided")
                res.update(method="Mann-Whitney U", statistic=u.statistic, p=u.pvalue,
                           rank_biserial=1 - 2 * u.statistic / (len(a) * len(b)))
            res["cohens_d"] = dval
        else:
            grand = np.concatenate(groups).mean()
            ssb = sum(len(a) * (a.mean() - grand) ** 2 for a in groups)
            sst = sum(((a - grand) ** 2).sum() for a in groups)
            ssw = sst - ssb
            msw = ssw / (N - k) if N > k else float("nan")
            eta2 = ssb / sst if sst > 0 else None
            omega2 = (ssb - (k - 1) * msw) / (sst + msw) if sst > 0 else None
            if normal_ok and eqvar:
                f = stats.f_oneway(*groups)
                res.update(method="One-way ANOVA", statistic=f.statistic, p=f.pvalue, df=[k - 1, N - k],
                           eta_squared=eta2, omega_squared=omega2, posthoc_method="Tukey HSD",
                           posthoc=tukey(groups, names))
            elif normal_ok:
                F, d1, d2, p = welch_anova(groups)
                res.update(method="Welch ANOVA", statistic=F, p=p, df=[d1, d2], eta_squared=eta2,
                           posthoc_method="Games-Howell", posthoc=games_howell(groups, names))
            else:
                h = stats.kruskal(*groups)
                res.update(method="Kruskal-Wallis H", statistic=h.statistic, p=h.pvalue, df=k - 1,
                           epsilon_squared=h.statistic / (N - 1), posthoc_method="Dunn (Holm)",
                           posthoc=dunn(groups, names))
    except ZeroDivisionError as e:
        res.update(method=None, error="E_DIV_ZERO: %s" % e)
    res["group_means"] = dict(zip([str(n) for n in names], means))
    res["why"] = ("normality %s, equal variances %s -> %s" %
                  ("OK" if normal_ok else "violated", "OK" if eqvar else "violated", res.get("method")))
    return res


def ols(y, X, names):
    n, p = X.shape
    Xc = np.column_stack([np.ones(n), X])
    XtX_inv = np.linalg.pinv(Xc.T @ Xc)
    beta = XtX_inv @ Xc.T @ y
    fit = Xc @ beta
    e = y - fit
    dfr = n - p - 1
    if dfr <= 0:
        raise SkillError("E_INSUFFICIENT_N", "n=%d too small for %d predictors" % (n, p))
    s2 = (e @ e) / dfr
    se = np.sqrt(np.clip(np.diag(XtX_inv) * s2, 0, None))
    h = np.einsum("ij,jk,ik->i", Xc, XtX_inv, Xc)
    meat = Xc.T @ (Xc * (e ** 2 / np.clip((1 - h) ** 2, 1e-12, None))[:, None])
    se_hc3 = np.sqrt(np.clip(np.diag(XtX_inv @ meat @ XtX_inv), 0, None))
    sst = ((y - y.mean()) ** 2).sum()
    r2 = 1 - (e @ e) / sst if sst > 0 else None
    adj = 1 - (1 - r2) * (n - 1) / dfr if r2 is not None else None
    F = (r2 / p) / ((1 - r2) / dfr) if r2 is not None and r2 < 1 else None
    # Breusch-Pagan (Koenker) : regress e^2 on X
    e2 = e ** 2
    g = np.linalg.lstsq(Xc, e2, rcond=None)[0]
    r2a = 1 - ((e2 - Xc @ g) ** 2).sum() / ((e2 - e2.mean()) ** 2).sum()
    bp = n * r2a
    jb = stats.jarque_bera(e)
    dw = float(np.sum(np.diff(e) ** 2) / np.sum(e ** 2))
    vif = {}
    for j in range(p):
        others = np.delete(X, j, axis=1)
        if others.shape[1] == 0:
            vif[names[j]] = 1.0
            continue
        oc = np.column_stack([np.ones(n), others])
        gj = np.linalg.lstsq(oc, X[:, j], rcond=None)[0]
        rr = X[:, j] - oc @ gj
        tot = ((X[:, j] - X[:, j].mean()) ** 2).sum()
        r2j = 1 - (rr @ rr) / tot if tot > 0 else 1.0
        vif[names[j]] = float(1 / (1 - r2j)) if r2j < 1 else float("inf")
    return {"beta": beta, "se": se, "se_hc3": se_hc3, "dfr": dfr, "r2": r2, "adj_r2": adj, "F": F,
            "F_p": stats.f.sf(F, p, dfr) if F is not None else None, "bp_LM": bp,
            "bp_p": stats.chi2.sf(bp, p), "jb": jb.statistic, "jb_p": jb.pvalue, "dw": dw, "vif": vif,
            "resid": e, "fitted": fit, "cond_number": float(np.linalg.cond(Xc))}


def cv_r2(y, X, k=5, seed=0):
    n = len(y)
    if n < 2 * k:
        return None
    idx = np.random.RandomState(seed).permutation(n)
    folds = np.array_split(idx, k)
    ss_res, ss_tot = 0.0, 0.0
    for f in folds:
        tr = np.setdiff1d(idx, f)
        Xt = np.column_stack([np.ones(len(tr)), X[tr]])
        b = np.linalg.lstsq(Xt, y[tr], rcond=None)[0]
        pred = np.column_stack([np.ones(len(f)), X[f]]) @ b
        ss_res += ((y[f] - pred) ** 2).sum()
        ss_tot += ((y[f] - y[tr].mean()) ** 2).sum()
    return 1 - ss_res / ss_tot


def regression(df, target, preds, alpha):
    d = df[[target] + preds].dropna()
    y, X = d[target].values.astype(float), d[preds].values.astype(float)
    r = ols(y, X, preds)
    robust = r["bp_p"] < alpha
    se = r["se_hc3"] if robust else r["se"]
    rows = []
    tcrit = stats.t.ppf(1 - alpha / 2, r["dfr"])
    for i, name in enumerate(["intercept"] + preds):
        t = r["beta"][i] / se[i] if se[i] > 0 else None
        rows.append({"term": name, "coef": r["beta"][i], "se": se[i], "t": t,
                     "p": 2 * stats.t.sf(abs(t), r["dfr"]) if t is not None else None,
                     "ci_low": r["beta"][i] - tcrit * se[i], "ci_high": r["beta"][i] + tcrit * se[i],
                     "vif": r["vif"].get(name)})
    return {"target": target, "predictors": preds, "n": int(len(y)), "n_dropped_missing": int(len(df) - len(y)),
            "r2": r["r2"], "adj_r2": r["adj_r2"], "F": r["F"], "F_p": r["F_p"], "cv5_r2": cv_r2(y, X),
            "se_type": "HC3 (heteroscedasticity-robust)" if robust else "classical OLS",
            "diagnostics": {"breusch_pagan_LM": r["bp_LM"], "breusch_pagan_p": r["bp_p"],
                            "jarque_bera": r["jb"], "jarque_bera_p": r["jb_p"], "durbin_watson": r["dw"],
                            "max_vif": max(r["vif"].values()) if r["vif"] else None,
                            "condition_number": r["cond_number"]},
            "coefficients": rows, "_resid": r["resid"], "_fitted": r["fitted"]}


def run(ctx, log, plan):
    if stats is None:
        raise SkillError("E_DEPENDENCY", "scipy not installed: inferential statistics skipped",
                         hint="pip install scipy; descriptive tables are still produced by profile")
    summ = load_json(ctx.w("clean_summary.json"))
    fmap = load_json(ctx.w("field_map.json"), [])
    prof = load_json(ctx.w("profile.json"), {})
    if not summ:
        raise SkillError("E_INPUT_MISSING", "clean_summary.json missing; run clean first")
    df = pd.read_csv(ctx.w("tables", "clean.csv"))
    if df.empty:
        raise SkillError("E_EMPTY_TABLE", "Clean table is empty")
    flags = pd.read_csv(ctx.w("tables", "row_flags.csv"))
    alpha = float(plan.get("alpha", 0.05))
    cols = [c for c in df.columns if c != "_row_id"]
    id_col = resolve_col(plan.get("id_col"), cols, fmap) if plan.get("id_col") else None
    ncols = [c for c in summ["numeric_cols"] if c in df.columns and c != id_col]
    sel = plan.get("analysis_cols")
    if sel:
        ncols, bad = resolve_many(sel, ncols, fmap)
        if bad:
            log.warn("stats", "E_MISSING_COLUMN", "analysis_cols not found among numeric columns: %s" % bad,
                     available=list(summ["numeric_cols"]))
    g = resolve_col(plan.get("group_col"), cols, fmap) if plan.get("group_col") else None
    tgt = resolve_col(plan.get("target_col"), cols, fmap) if plan.get("target_col") else None
    if plan.get("target_col") and not tgt:
        log.warn("stats", "E_MISSING_COLUMN", "target_col %s not found; available: %s" % (plan["target_col"], cols))
    out = {"alpha": alpha, "n_rows_analysed": int(len(df)), "group_col": g, "target_col": tgt,
           "numeric_cols": ncols, "decisions": [], "uncertainty": [], "needs_human_review": [], "key_numbers": {}}
    K = out["key_numbers"]
    K["rows_raw"] = summ["rows_raw"]
    K["rows_clean"] = summ["rows_clean"]
    K["rows_removed"] = summ["rows_removed"]

    # descriptive
    desc = df[ncols].describe().T
    desc["missing"] = df[ncols].isna().sum()
    desc.to_csv(ctx.w("tables", "descriptive.csv"))
    if g:
        by = df.groupby(g)[ncols].agg(["count", "mean", "std", "median", "min", "max"])
        by.to_csv(ctx.w("tables", "descriptive_by_group.csv"))
        K["n_groups"] = int(df[g].nunique())
        for lvl, n in df[g].value_counts().items():
            K["group_n.%s" % lvl] = int(n)
        out["decisions"].append({"step": "descriptive", "choice": "mean/SD/median/min/max by %s" % g,
                                 "why": "group column present; medians reported because some tests are rank-based"})

    # group tests
    tests = []
    if g:
        for c in ncols:
            r = group_test(df[c], df[g], alpha)
            r["variable"] = c
            tests.append(r)
        adj = holm([t.get("p") for t in tests])
        for t, a in zip(tests, adj):
            t["p_holm_across_variables"] = a
            t["significant_after_holm"] = (a is not None and a < alpha)
            if t.get("method"):
                K["test.%s.method" % t["variable"]] = t["method"]
                K["test.%s.statistic" % t["variable"]] = t.get("statistic")
                K["test.%s.p" % t["variable"]] = t.get("p")
                K["test.%s.p_holm" % t["variable"]] = a
                es = t.get("eta_squared") if t.get("eta_squared") is not None else t.get("epsilon_squared")
                if es is None:
                    es = t.get("cohens_d")
                K["test.%s.effect" % t["variable"]] = es
            if t.get("error"):
                log.warn("stats", t["error"].split(":")[0], "%s: %s" % (t["variable"], t["error"]))
        methods = pd.Series([t.get("method") for t in tests]).value_counts().to_dict()
        out["decisions"].append({"step": "group comparison", "choice": methods,
                                 "why": "chosen per variable from Shapiro/Levene results (see tests[].why); "
                                        "omnibus p Holm-adjusted across %d variables" % len(tests)})
        pd.DataFrame([{k: v for k, v in t.items() if k not in ("assumptions", "posthoc", "group_means")}
                      for t in tests]).to_csv(ctx.w("tables", "group_tests.csv"), index=False)
        ph = []
        for t in tests:
            for p in t.get("posthoc") or []:
                ph.append(dict(p, variable=t["variable"], method=t.get("posthoc_method")))
        if ph:
            pd.DataFrame(ph).to_csv(ctx.w("tables", "posthoc.csv"), index=False)
        small = [t["variable"] for t in tests if t.get("group_n") and min(t["group_n"]) < 5]
        if small:
            out["uncertainty"].append("Some groups have n<5 for %s; test power is low." % small)
    out["tests"] = tests

    # correlations
    if len(ncols) >= 2:
        pear = df[ncols].corr(method="pearson")
        spear = df[ncols].corr(method="spearman")
        pear.to_csv(ctx.w("tables", "corr_pearson.csv"))
        spear.to_csv(ctx.w("tables", "corr_spearman.csv"))
        pairs = []
        for i, a in enumerate(ncols):
            for b in ncols[i + 1:]:
                pairs.append((a, b, pear.loc[a, b]))
        strongest = sorted([p for p in pairs if not pd.isna(p[2])], key=lambda p: -abs(p[2]))[:5]
        out["correlation_summary"] = {"strongest_pearson_pairs": [{"a": a, "b": b, "r": r} for a, b, r in strongest]}
        if tgt and tgt in ncols:
            rows = []
            for c in ncols:
                if c == tgt:
                    continue
                d = df[[c, tgt]].dropna()
                if len(d) < 3 or d[c].std() == 0:
                    continue
                pr = stats.pearsonr(d[c], d[tgt])
                sr = stats.spearmanr(d[c], d[tgt])
                rows.append({"variable": c, "n": len(d), "pearson_r": pr[0], "pearson_p": pr[1],
                             "spearman_rho": sr[0], "spearman_p": sr[1]})
            for r, a in zip(rows, holm([r["pearson_p"] for r in rows])):
                r["pearson_p_holm"] = a
            pd.DataFrame(rows).to_csv(ctx.w("tables", "corr_with_target.csv"), index=False)
            out["correlation_summary"]["with_target"] = rows
            for r in rows:
                K["corr.%s.r" % r["variable"]] = r["pearson_r"]
                K["corr.%s.rho" % r["variable"]] = r["spearman_rho"]
        out["decisions"].append({"step": "correlation", "choice": "Pearson and Spearman, pairwise complete",
                                 "why": "Spearman added because normality/linearity is not guaranteed"})

    # regression
    reg = None
    if tgt and tgt in ncols and (plan.get("regression", True) is not False):
        if plan.get("predictors"):
            preds, bad = resolve_many(plan["predictors"], ncols, fmap)
            if bad:
                log.warn("stats", "E_MISSING_COLUMN", "predictors not found among numeric columns (regression "
                         "run without them): %s" % bad, available=ncols)
        else:
            preds = [c for c in ncols if c != tgt]
        preds = [p for p in preds if p and p != tgt]
        if preds:
            try:
                reg = regression(df, tgt, preds, alpha)
                resid, fitted = reg.pop("_resid"), reg.pop("_fitted")
                pd.DataFrame({"fitted": fitted, "residual": resid}).to_csv(ctx.w("tables", "regression_residuals.csv"), index=False)
                pd.DataFrame(reg["coefficients"]).to_csv(ctx.w("tables", "regression_coefficients.csv"), index=False)
                K["reg.n"] = reg["n"]
                K["reg.r2"] = reg["r2"]
                K["reg.adj_r2"] = reg["adj_r2"]
                K["reg.cv5_r2"] = reg["cv5_r2"]
                K["reg.F_p"] = reg["F_p"]
                K["reg.max_vif"] = reg["diagnostics"]["max_vif"]
                for c in reg["coefficients"]:
                    K["reg.coef.%s" % c["term"]] = c["coef"]
                    K["reg.p.%s" % c["term"]] = c["p"]
                out["decisions"].append({"step": "regression", "choice": "OLS %s ~ %d numeric predictors, %s SE" % (
                    tgt, len(preds), reg["se_type"]), "why": "numeric target; Breusch-Pagan test (alpha) decides classical vs HC3 SE"})
                if reg["diagnostics"]["max_vif"] and reg["diagnostics"]["max_vif"] > 10:
                    out["uncertainty"].append("Max VIF %.1f > 10: individual coefficients are unstable (collinearity)."
                                              % reg["diagnostics"]["max_vif"])
                if reg["diagnostics"]["jarque_bera_p"] < alpha:
                    out["uncertainty"].append("Residuals not normal (Jarque-Bera p<%.2g); coefficient p-values are approximate." % alpha)
                if reg["cv5_r2"] is not None and reg["r2"] is not None and reg["r2"] - reg["cv5_r2"] > 0.1:
                    out["uncertainty"].append("In-sample R2 exceeds 5-fold CV R2 by >0.1 (possible overfit).")
                out["uncertainty"].append("Linear OLS assumes additive linear effects; association, not causation.")
            except SkillError as e:
                log.warn("stats", e.code, e.message)
    out["regression"] = reg

    # robustness: duplicates / outliers
    rob = []
    fl = flags.set_index("_row_id")
    dup_ids = set(fl.index[fl.get("duplicate_of_earlier_row", pd.Series(False, index=fl.index)).fillna(False).astype(bool)])
    out_ids = set(fl.index[fl.get("iqr_outlier_any", pd.Series(False, index=fl.index)).fillna(False).astype(bool)])
    for label, ids in (("without_duplicate_rows", dup_ids), ("without_iqr_outlier_rows", out_ids)):
        ids = ids & set(df["_row_id"])
        if not ids:
            continue
        sub = df[~df["_row_id"].isin(ids)]
        item = {"variant": label, "rows_excluded": len(ids), "n": len(sub), "changes": []}
        if g:
            for t in tests:
                if not t.get("method"):
                    continue
                r2 = group_test(sub[t["variable"]], sub[g], alpha)
                flip = _sig(t.get("p"), alpha) != _sig(r2.get("p"), alpha)
                item["changes"].append({"variable": t["variable"], "p_main": t.get("p"), "p_variant": r2.get("p"),
                                        "method_variant": r2.get("method"), "significance_flipped": bool(flip)})
        if reg:
            try:
                r3 = regression(sub, tgt, reg["predictors"], alpha)
                item["regression_r2_main"], item["regression_r2_variant"] = reg["r2"], r3["r2"]
                item["changes"].extend({"term": c3["term"], "coef_main": c1["coef"], "coef_variant": c3["coef"],
                                        "p_main": c1["p"], "p_variant": c3["p"],
                                        "significance_flipped": _sig(c1["p"], alpha) != _sig(c3["p"], alpha)}
                                       for c1, c3 in zip(reg["coefficients"], r3["coefficients"]))
            except SkillError:
                pass
        item["n_flips"] = sum(1 for c in item["changes"] if c.get("significance_flipped"))
        rob.append(item)
        K["robust.%s.rows_excluded" % label] = len(ids)
        K["robust.%s.n_flips" % label] = item["n_flips"]
        if item["n_flips"]:
            out["uncertainty"].append("%d conclusion(s) change when %s are excluded; see robustness." % (item["n_flips"], label.replace("_", " ")))
    out["robustness"] = rob

    # data-quality driven review items
    dups = prof.get("duplicates", {})
    if dups.get("n_exact_duplicate_rows_extra"):
        K["dup.extra_rows"] = dups["n_exact_duplicate_rows_extra"]
        K["dup.groups"] = dups["n_duplicate_groups"]
        out["needs_human_review"].append(
            "%d exact duplicate rows (%d groups) were %s. Confirm whether they are true replicates or entry errors."
            % (dups["n_exact_duplicate_rows_extra"], dups["n_duplicate_groups"],
               "removed" if (plan.get("dedup") or {}).get("mode", "flag") != "flag" else "kept and flagged"))
    for vd in prof.get("variant_diffs") or []:
        if vd["n_cell_diffs"] or not vd["row_count_equal"]:
            out["needs_human_review"].append("Source %s vs %s differ in %d cells (rows %d vs %d); confirm which version is authoritative."
                                             % (vd["table_a"], vd["table_b"], vd["n_cell_diffs"], vd["rows_a"], vd["rows_b"]))
    if prof.get("type_problems"):
        out["needs_human_review"].append("Non-numeric values found in numeric columns %s were set to NaN." % list(prof["type_problems"]))
    if not g and not tgt:
        out["uncertainty"].append("No group_col or target_col identified: only descriptive statistics and correlations were run.")
    out["uncertainty"].append("Inference assumes independent observations (rows); this was not verifiable from the data "
                              "and should be confirmed from the study design.")
    if g and tests:
        out["uncertainty"].append("p-values describe this sample; group differences are associations, not causal effects.")
    out["headline"] = _headline(out, g, tgt, alpha)
    dump_json(out, ctx.w("results.json"))
    log.ledger("stats", "S0", "Statistics computed", n_tests=len(tests), regression=bool(reg), robustness=len(rob))
    return {"tests": len(tests), "regression": bool(reg)}


def _sig(p, alpha):
    return p is not None and not (isinstance(p, float) and math.isnan(p)) and p < alpha


def _headline(out, g, tgt, alpha):
    parts = []
    if g and out["tests"]:
        sig = [t["variable"] for t in out["tests"] if t.get("significant_after_holm")]
        parts.append("%d/%d variables differ across %s groups after Holm correction (alpha=%.2g)"
                     % (len(sig), len(out["tests"]), g, alpha))
    if out.get("regression"):
        r = out["regression"]
        parts.append("OLS for %s: R2=%.3f (5-fold CV R2=%s), n=%d" % (
            r["target"], r["r2"], "%.3f" % r["cv5_r2"] if r["cv5_r2"] is not None else "NA", r["n"]))
    return "; ".join(parts) or "Descriptive analysis only"
