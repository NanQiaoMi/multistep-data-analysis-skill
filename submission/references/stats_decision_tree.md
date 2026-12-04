# Statistical method selection (implemented in scripts/s4_stats.py)

All decisions are written to `results.json → decisions[]` and per test `tests[].why`.

## Group comparison (one numeric variable × `group_col`)
1. Groups with n < 2 are dropped (listed in `groups_dropped_n_lt_2`).
2. Normality per group: Shapiro–Wilk (3 ≤ n ≤ 5000). A group is "normal enough" if
   p ≥ alpha, **or** n ≥ 50 and |skew| ≤ 1 (central-limit fallback; Shapiro rejects trivial
   deviations at large n).
3. Equal variances: Levene test centred on the median (Brown–Forsythe), p ≥ alpha.

| groups | normal & equal var | normal, unequal var | not normal |
|---|---|---|---|
| 2 | Student t (Cohen's d) | Welch t (d) | Mann–Whitney U (rank-biserial) |
| ≥3 | one-way ANOVA + Tukey HSD (η², ω²) | Welch ANOVA + Games–Howell (η²) | Kruskal–Wallis + Dunn/Holm (ε²) |

4. Multiple variables: omnibus p-values are Holm-adjusted across variables
   (`p_holm_across_variables`); post hoc p-values are adjusted within each variable.
5. Zero variance in all groups → `E_DIV_ZERO`, test not run (reported, not hidden).

## Association
Pearson and Spearman matrices (pairwise complete). Correlations with `target_col`
carry n, p and Holm-adjusted p. Spearman is always shown because linearity/normality is
not assumed.

## Regression (`target_col` numeric)
OLS (numpy) on numeric predictors, complete cases (dropped rows counted). Reported:
coefficients, SE, t, p, 95% CI, R², adjusted R², F test, 5-fold CV R² (overfit check),
VIF per predictor, Breusch–Pagan (Koenker), Jarque–Bera, Durbin–Watson, condition number.
If Breusch–Pagan p < alpha the SEs/p/CI are HC3 (heteroscedasticity-robust).
Flags added to `uncertainty`: max VIF > 10, non-normal residuals, R² − CV R² > 0.1.

## Robustness
If duplicates or IQR outliers were flagged (and kept), every group test and the regression
is re-run without them; any change in significance is listed (`robustness[]`).

## Not covered automatically (do it as a custom step and record with `note --change`)
Repeated measures / paired designs, mixed models, survival, time series, non-linear models,
classification models. State in the report that the default independence assumption was
replaced.
