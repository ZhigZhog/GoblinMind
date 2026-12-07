# M.B value-model backtest

Scope: `CAMWOWUS1Realm5PvE-Alliance`. Device: `cpu`. Gate: **FAIL**.

Held-out tail: 2026-12-02 23:32:51 UTC through 2026-12-07 00:04:27 UTC (last ~25% of elapsed
time). Fit rows: 254,558; fit labels precede the calibration window.

Calibration begins 2026-11-29 23:09:09 UTC. Pre-tail seed as of
2026-12-02 23:00:00 UTC: lower -0.179610,
upper +0.135119 (signed log-price adjustments).
No tail labels enter the fit or exported seed. During replay, each side
uses a 90% conformal order statistic on residuals from labels resolved
strictly before the hour, over the trailing 24h.
The interval includes the current ask and the predicted median; residuals
account for those bounds. The point estimator stays frozen.

The watcher refreshes the same 60-minute calibration
on its first book emit in each UTC hour, from locally retained full-resolution
history for the trained scope. It caches the offsets in memory and reconstructs
them after restart. Late snapshots can contribute only once present locally.
TSM priors newer than a historical feature row are ignored. If there are too
few in-support labels, it uses the exported pre-tail seed for at most one
calibration window after the seed time, then falls back to heuristic pricing.

| Holdout n | Model predictions | p50 MAE (copper) | Heuristic MAE (copper) | p10–p90 coverage |
| ---: | ---: | ---: | ---: | ---: |
| 286,793 | 271,595 | 3,528.87 | 7,466.46 | 88.19% |

Coverage is measured on emitted intervals (21,397 below p10;
10,666 above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and coverage within 75–85% (80% nominal).

Counting each fallback as a miss, overall coverage is **83.52%**.
Intervals were scored inclusively; 176,662 labels exactly tied
an endpoint. Of the above-p90 misses, 0 had unchanged
min-buyout and 0 had p90 below the current ask.

The cadence feature is the log of one plus the seconds since the item's
previous valid snapshot within seven days (zero if none). The realized next
gap is used only to group the evaluation, never as a model input.

| Realized label horizon | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| <1h | 198,763 | 198,016 | 199 | 2,316.00 | 6,939.81 | 90.22% | 89.88% |
| 1–6h | 73,822 | 73,579 | 42 | 3,389.01 | 6,236.81 | 82.74% | 82.47% |
| 6–24h | 7,004 | 0 | 10 | 14,129.41 | 14,129.41 | n/a | 0.00% |
| >24h | 7,204 | 0 | 7,173 | 28,119.79 | 28,119.79 | n/a | 0.00% |

| Prediction date (UTC) | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-04 | 7,180 | 0 | 7,173 | 28,035.53 | 28,035.53 | n/a | 0.00% |
| 2026-12-05 | 7,028 | 0 | 10 | 14,263.27 | 14,263.27 | n/a | 0.00% |
| 2026-12-06 | 272,585 | 271,595 | 241 | 2,606.59 | 6,749.42 | 88.19% | 87.87% |

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. TSM priors must predate the feature row and are
selected only with sufficient training coverage. Exported features:
log_mb, log_sup, vendor_inf, log_drop_sources, log_previous_gap, mb_ratio_1d, sup_median_1d, snapshots_1d, price_changes_1d, mean_abs_return_1d, mb_ratio_3d, sup_median_3d, snapshots_3d, price_changes_3d, mean_abs_return_3d, mb_ratio_7d, sup_median_7d, snapshots_7d, price_changes_7d, mean_abs_return_7d.
