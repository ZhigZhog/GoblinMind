# M.B value-model backtest

Scope: `CAMWOWUS1Realm5PvE-Alliance`. Device: `cuda`. Gate: **PASS**.

Held-out tail: 2026-12-03 21:23:15 UTC through 2026-12-07 00:04:27 UTC (last ~25% of elapsed
time). Fit rows: 269,152; fit labels precede the calibration window.

Calibration begins 2026-12-01 13:22:21 UTC. Pre-tail seed as of
2026-12-03 21:00:00 UTC: lower +0.113776,
upper +0.375428 (signed log-price adjustments).
No tail labels enter the fit or exported seed. During replay, each side
uses a 92% conformal order statistic on the most recent
2000 residuals from labels resolved strictly before the hour —
time-bounded to the trailing 24h when dense,
count-bounded across snapshot gaps.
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
| 286,793 | 269,589 | 3,176.20 | 7,466.46 | 96.54% |

Coverage is measured on emitted intervals (3,047 below p10;
6,278 above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and **changed-label coverage** within 75–85% (80%
nominal): labels equal to the current ask are covered by construction
(the emit always includes it) and can't measure calibration — on this
market they are ~70% of mass. Changed-label coverage here:
**80.28%** over 47,293 labels that moved.

Counting each fallback as a miss, overall coverage is **90.75%**.
Intervals were scored inclusively; 100,903 labels exactly tied
an endpoint. Of the above-p90 misses, 0 had unchanged
min-buyout and 0 had p90 below the current ask.

The cadence feature is the log of one plus the seconds since the item's
previous valid snapshot within seven days (zero if none). The realized next
gap is used only to group the evaluation, never as a model input.

| Realized label horizon | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| <1h | 198,763 | 196,479 | 202 | 1,999.89 | 6,939.81 | 97.12% | 96.01% |
| 1–6h | 73,822 | 73,097 | 42 | 2,870.04 | 6,236.81 | 94.98% | 94.04% |
| 6–24h | 7,004 | 6 | 6,998 | 14,129.41 | 14,129.41 | 100.00% | 0.09% |
| >24h | 7,204 | 7 | 7,197 | 28,119.61 | 28,119.61 | 85.71% | 0.08% |

| Prediction date (UTC) | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-04 | 7,180 | 7 | 7,173 | 28,035.35 | 28,035.35 | 85.71% | 0.08% |
| 2026-12-05 | 7,028 | 6 | 7,022 | 14,263.27 | 14,263.27 | 100.00% | 0.09% |
| 2026-12-06 | 272,585 | 269,576 | 244 | 2,235.54 | 6,749.42 | 96.54% | 95.48% |

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. Priors come only from a raw TSM AppData snapshot
known by the feature time and are selected only with sufficient training
coverage. Exported features:
log_mb, log_sup, vendor_inf, log_drop_sources, log_previous_gap, mb_ratio_1d, sup_median_1d, snapshots_1d, price_changes_1d, mean_abs_return_1d, mb_ratio_3d, sup_median_3d, snapshots_3d, price_changes_3d, mean_abs_return_3d, mb_ratio_7d, sup_median_7d, snapshots_7d, price_changes_7d, mean_abs_return_7d.
