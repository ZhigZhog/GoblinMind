# M.B value-model backtest

Scope: `CAMWOWUS1Realm5PvE-Alliance`. Device: `cpu`. Gate: **FAIL**.

Held-out tail: 2026-12-02 23:32:51 UTC through 2026-12-07 00:04:27 UTC (last ~25% of elapsed
time); training rows: 283,931. Training labels at or after the
cutoff and test features before it are excluded.

| Holdout n | Model predictions | p50 MAE (copper) | Heuristic MAE (copper) | p10–p90 coverage |
| ---: | ---: | ---: | ---: | ---: |
| 286,793 | 286,090 | 2,556.13 | 7,466.46 | 88.85% |

Coverage is measured on emitted intervals (22,947 below p10;
8,966 above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and coverage within 75–85% (80% nominal).

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. TSM priors must predate the feature row and are
selected only with sufficient training coverage. Exported features:
log_mb, log_sup, vendor_inf, log_drop_sources, mb_ratio_1d, sup_median_1d, snapshots_1d, price_changes_1d, mean_abs_return_1d, mb_ratio_3d, sup_median_3d, snapshots_3d, price_changes_3d, mean_abs_return_3d, mb_ratio_7d, sup_median_7d, snapshots_7d, price_changes_7d, mean_abs_return_7d.
