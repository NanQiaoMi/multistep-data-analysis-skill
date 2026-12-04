# Chart selection (implemented in scripts/s6_plots.py)

| data / intent | chart | why not something else |
|---|---|---|
| continuous variable by group | box (median, IQR) + every observation jittered, n under each group, test + p in the title | bar-of-means hides spread, n and outliers |
| shape of each numeric variable | histogram grid, bins ≈ √n (5–30) | shows skew, multimodality, sentinel spikes (e.g. 0 or −999) |
| many pairwise associations | Spearman heatmap, fixed −1…1 diverging scale, grey at 0, values printed (≤14 vars) | fixed symmetric scale keeps colour comparable across figures |
| target vs predictors | scatter + simple OLS line for the 6 predictors with largest abs(r) | raw points reveal non-linearity / heteroscedasticity |
| regression assumptions | residual vs fitted + normal Q–Q | required whenever regression p-values are reported |
| missing data | horizontal bar of missing cells per column (only if any) | counts per category |

Conventions: one y-axis per panel (no dual axes); categorical colours in a fixed order
(blue, orange, aqua, yellow, magenta, green, violet, red) – more than 8 groups share one
colour; thin marks, light grid; ASCII text only. Every PNG has a `*_data.csv` with exactly
the rows plotted, and an entry in `figures.json` with caption and reason.
