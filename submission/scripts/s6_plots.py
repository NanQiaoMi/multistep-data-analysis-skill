"""Stage 6 - figures. Chart type is chosen from data shape and intent (see
references/chart_selection.md); every PNG is saved with the exact data behind
it (CSV) and a manifest entry with caption and the reason for the chart type.

  group x numeric     -> box plot + jittered raw points (shows n, spread, outliers)
  numeric distribution-> histogram grid (shape, skew, sentinel spikes)
  numeric x numeric   -> correlation heatmap (diverging, fixed -1..1 scale)
  target vs predictors-> scatter + OLS line for the strongest |r| predictors
  regression          -> residual vs fitted + normal Q-Q (assumption checks)
  missing values      -> bar chart of missing count per column (only if any)
Text in figures is ASCII to avoid missing CJK fonts in headless containers."""
import os

import numpy as np
import pandas as pd

from common import SkillError, dump_json, load_json

PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INK, INK2, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"


def _setup():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        raise SkillError("E_DEPENDENCY", "matplotlib not installed; figures skipped",
                         hint="Tables in tables/ still contain all numbers")
    plt.rcParams.update({"figure.dpi": 110, "savefig.dpi": 150, "font.size": 9, "axes.edgecolor": INK2,
                         "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
                         "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
                         "axes.spines.top": False, "axes.spines.right": False, "axes.titlesize": 9,
                         "axes.titleweight": "bold", "legend.frameon": False})
    return plt


def _short(s, n=22):
    s = str(s)
    return s if len(s) <= n else s[:n - 1] + "~"


def run(ctx, log, plan):
    plt = _setup()
    summ = load_json(ctx.w("clean_summary.json"))
    res = load_json(ctx.w("results.json"), {}) or {}
    if not summ:
        raise SkillError("E_INPUT_MISSING", "clean_summary.json missing; run clean first")
    df = pd.read_csv(ctx.w("tables", "clean.csv"))
    ncols = res.get("numeric_cols") or [c for c in summ["numeric_cols"] if c in df.columns]
    g = res.get("group_col") or summ.get("group_col")
    tgt = res.get("target_col")
    figs = []
    fdir = ctx.w("figures")
    max_panels = int(plan.get("max_panels", 16))

    def save(fig, name, data, ftype, caption, why):
        p = os.path.join(fdir, name + ".png")
        dp = os.path.join(fdir, name + "_data.csv")
        fig.savefig(p, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        data.to_csv(dp, index=False)
        figs.append({"id": name, "path": "figures/%s.png" % name, "data_path": "figures/%s_data.csv" % name,
                     "type": ftype, "caption": caption, "why": why, "n_rows_in_data": int(len(data))})

    def grid(n):
        c = min(4, n)
        r = int(np.ceil(n / float(c)))
        return r, c

    # 1 missing values (only if any)
    raw_missing = load_json(ctx.w("profile.json"), {}).get("missing_summary", {}).get("by_column", {})
    if raw_missing:
        d = pd.DataFrame([{"column": c, "n_missing": v["n_missing"], "pct": v["pct"]} for c, v in raw_missing.items()])
        d = d.sort_values("n_missing", ascending=True)
        fig, ax = plt.subplots(figsize=(6, 0.35 * len(d) + 1.2))
        ax.barh([_short(c, 30) for c in d["column"]], d["n_missing"], color=PALETTE[0], height=0.6)
        for y, (n, pc) in enumerate(zip(d["n_missing"], d["pct"])):
            ax.text(n, y, " %d (%.1f%%)" % (n, pc), va="center", color=INK, fontsize=8)
        ax.set_xlabel("missing cells (raw data, incl. sentinel tokens)")
        ax.set_title("Missing values per column")
        ax.grid(axis="y", visible=False)
        save(fig, "fig_missing", d, "bar", "Missing cells per column in the raw primary table (before cleaning).",
             "Counts per category -> horizontal bar; only columns with missing values shown.")

    # 2 distributions
    if ncols:
        cols = ncols[:max_panels]
        r, c = grid(len(cols))
        fig, axes = plt.subplots(r, c, figsize=(3.1 * c, 2.3 * r), squeeze=False)
        for ax, col in zip(axes.flat, cols):
            x = df[col].dropna()
            ax.hist(x, bins=min(30, max(5, int(np.sqrt(len(x))))), color=PALETTE[0], edgecolor="white", linewidth=0.6)
            ax.set_title("%s (n=%d)" % (_short(col), len(x)))
            ax.grid(axis="x", visible=False)
        for ax in list(axes.flat)[len(cols):]:
            ax.axis("off")
        fig.suptitle("Distributions of numeric variables (clean data)", fontsize=10, color=INK)
        fig.tight_layout()
        save(fig, "fig_distributions", df[["_row_id"] + cols], "histogram grid",
             "Histogram of each numeric variable after cleaning; n = non-missing values.",
             "Single continuous variables -> histograms show shape, skew, spikes from sentinel values.")

    # 3 group comparison
    if g and g in df.columns and ncols:
        levels = sorted(df[g].dropna().unique(), key=str)
        if len(levels) > len(PALETTE):
            log.warn("plots", "W_TOO_MANY_GROUPS", "%d groups > %d colours; boxes share one colour" % (len(levels), len(PALETTE)))
        cols = [c for c in ncols if c != g][:max_panels]
        tests = {t["variable"]: t for t in res.get("tests", [])}
        r, c = grid(len(cols))
        fig, axes = plt.subplots(r, c, figsize=(3.2 * c, 2.7 * r), squeeze=False)
        rng = np.random.RandomState(0)
        for ax, col in zip(axes.flat, cols):
            data = [df.loc[df[g] == lv, col].dropna().values for lv in levels]
            bp = ax.boxplot(data, widths=0.5, patch_artist=True, showfliers=False,
                            medianprops={"color": INK, "linewidth": 1.4},
                            whiskerprops={"color": INK2}, capprops={"color": INK2})
            for i, (patch, vals) in enumerate(zip(bp["boxes"], data)):
                col_i = PALETTE[i % len(PALETTE)] if len(levels) <= len(PALETTE) else PALETTE[0]
                patch.set_facecolor(col_i)
                patch.set_alpha(0.25)
                patch.set_edgecolor(col_i)
                ax.scatter(i + 1 + rng.uniform(-0.15, 0.15, len(vals)), vals, s=8, color=col_i, alpha=0.75,
                           linewidths=0)
            ax.set_xticks(range(1, len(levels) + 1))
            ax.set_xticklabels(["%s\nn=%d" % (_short(lv, 12), len(v)) for lv, v in zip(levels, data)], fontsize=7)
            t = tests.get(col, {})
            sub = ""
            if t.get("method"):
                sub = "\n%s p=%.2g (Holm %.2g)" % (t["method"], t.get("p") or float("nan"),
                                                  t.get("p_holm_across_variables") or float("nan"))
            ax.set_title(_short(col) + sub, fontsize=8)
            ax.grid(axis="x", visible=False)
        for ax in list(axes.flat)[len(cols):]:
            ax.axis("off")
        fig.suptitle("%s by %s: box = median/IQR, dots = every observation" % ("Numeric variables", g),
                     fontsize=10, color=INK)
        fig.tight_layout()
        save(fig, "fig_group_comparison", df[["_row_id", g] + cols], "box + jittered points",
             "Each panel: distribution per %s group; title shows the test chosen from assumption checks." % g,
             "Group comparison of continuous data -> boxes show median/IQR, raw points show n and outliers "
             "(a bar of means would hide spread).")

    # 4 correlation heatmap
    if len(ncols) >= 2:
        from matplotlib.colors import LinearSegmentedColormap
        cm = LinearSegmentedColormap.from_list("div", ["#1757ac", "#84b9f3", "#efefef", "#f39a9a", "#b8282a"])
        corr = df[ncols].corr(method="spearman")
        n = len(ncols)
        fig, ax = plt.subplots(figsize=(0.55 * n + 2.6, 0.55 * n + 1.8))
        im = ax.imshow(corr.values, cmap=cm, vmin=-1, vmax=1)
        ax.set_xticks(range(n))
        ax.set_yticks(range(n))
        ax.set_xticklabels([_short(c, 16) for c in ncols], rotation=60, ha="right", fontsize=7)
        ax.set_yticklabels([_short(c, 16) for c in ncols], fontsize=7)
        ax.grid(False)
        if n <= 14:
            for i in range(n):
                for j in range(n):
                    v = corr.values[i, j]
                    if not np.isnan(v):
                        ax.text(j, i, "%.2f" % v, ha="center", va="center", fontsize=6,
                                color="white" if abs(v) > 0.6 else INK)
        fig.colorbar(im, ax=ax, fraction=0.04, label="Spearman rho")
        ax.set_title("Spearman correlation matrix (pairwise complete)")
        cd = corr.reset_index().rename(columns={"index": "variable"})
        save(fig, "fig_correlation", cd, "heatmap",
             "Spearman rank correlations between numeric variables; fixed -1..1 diverging scale with grey at 0.",
             "Many pairwise associations -> heatmap; fixed symmetric scale so colour intensity is comparable.")

    # 5 target vs top predictors
    if tgt and tgt in df.columns:
        wt = (res.get("correlation_summary") or {}).get("with_target") or []
        top = [w["variable"] for w in sorted(wt, key=lambda w: -abs(w["pearson_r"] or 0))][:6]
        if top:
            r, c = grid(len(top))
            fig, axes = plt.subplots(r, c, figsize=(3.2 * c, 2.7 * r), squeeze=False)
            for ax, col in zip(axes.flat, top):
                d = df[[col, tgt]].dropna()
                ax.scatter(d[col], d[tgt], s=9, color=PALETTE[0], alpha=0.55, linewidths=0)
                if len(d) > 2 and d[col].std() > 0:
                    b = np.polyfit(d[col], d[tgt], 1)
                    xs = np.linspace(d[col].min(), d[col].max(), 50)
                    ax.plot(xs, b[0] * xs + b[1], color=PALETTE[1], linewidth=2)
                w = next(x for x in wt if x["variable"] == col)
                ax.set_title("%s\nr=%.2f rho=%.2f n=%d" % (_short(col), w["pearson_r"], w["spearman_rho"], w["n"]), fontsize=8)
                ax.set_xlabel(_short(col, 30), fontsize=7)
                ax.set_ylabel(_short(tgt, 30), fontsize=7)
            for ax in list(axes.flat)[len(top):]:
                ax.axis("off")
            fig.suptitle("%s vs strongest predictors (line = simple OLS fit)" % _short(tgt, 40), fontsize=10)
            fig.tight_layout()
            save(fig, "fig_target_scatter", df[["_row_id", tgt] + top], "scatter + fit",
                 "Scatter of the target against the predictors with largest |Pearson r|.",
                 "Two continuous variables -> scatter; raw points expose non-linearity and heteroscedasticity.")

    # 6 regression diagnostics
    rp = ctx.w("tables", "regression_residuals.csv")
    if res.get("regression") and os.path.exists(rp):
        from scipy import stats
        rr = pd.read_csv(rp)
        fig, axes = plt.subplots(1, 2, figsize=(7.5, 3))
        axes[0].scatter(rr["fitted"], rr["residual"], s=8, color=PALETTE[0], alpha=0.6, linewidths=0)
        axes[0].axhline(0, color=INK2, linewidth=1)
        axes[0].set_xlabel("fitted")
        axes[0].set_ylabel("residual")
        axes[0].set_title("Residuals vs fitted")
        (osm, osr), (sl, ic, _) = stats.probplot(rr["residual"], dist="norm")
        axes[1].scatter(osm, osr, s=8, color=PALETTE[0], alpha=0.6, linewidths=0)
        axes[1].plot(osm, sl * np.asarray(osm) + ic, color=PALETTE[1], linewidth=2)
        axes[1].set_xlabel("theoretical quantile")
        axes[1].set_ylabel("ordered residual")
        axes[1].set_title("Normal Q-Q of residuals")
        dg = res["regression"]["diagnostics"]
        fig.suptitle("OLS diagnostics: Breusch-Pagan p=%.2g, Jarque-Bera p=%.2g, max VIF=%.1f"
                     % (dg["breusch_pagan_p"], dg["jarque_bera_p"], dg["max_vif"] or float("nan")), fontsize=9)
        fig.tight_layout()
        save(fig, "fig_regression_diagnostics", rr, "residual + Q-Q",
             "Regression assumption checks: residual spread vs fitted and residual normality.",
             "Diagnostics must be shown when regression p-values are reported.")

    dump_json(figs, ctx.w("figures.json"))
    log.ledger("plots", "F0", "Figures rendered", n_figures=len(figs), figures=[f["id"] for f in figs])
    return {"figures": len(figs)}
