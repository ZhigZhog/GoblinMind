# M.B value-model backtest

Scope: `CAMWOWUS1Realm5PvE-Alliance`. Device: `cpu`. Gate: **PASS**.

Held-out tail: 2026-12-02 23:32:51 UTC through 2026-12-07 00:04:27 UTC (last ~25% of elapsed
time). Fit rows: 254,558; fit labels precede the calibration window.

Calibration begins 2026-11-29 23:09:09 UTC. Pre-tail seed as of
2026-12-02 23:00:00 UTC: lower -0.120738,
upper +0.752393 (signed log-price adjustments).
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
| 286,793 | 269,141 | 3,282.15 | 7,466.46 | 96.19% |

Coverage is measured on emitted intervals (7,951 below p10;
2,308 above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and **changed-label coverage** within 75–85% (80%
nominal): labels equal to the current ask are covered by construction
(the emit always includes it) and can't measure calibration — on this
market they are ~70% of mass. Changed-label coverage here:
**78.27%** over 47,203 labels that moved.

Counting each fallback as a miss, overall coverage is **90.27%**.
Intervals were scored inclusively; 37,356 labels exactly tied
an endpoint. Of the above-p90 misses, 0 had unchanged
min-buyout and 0 had p90 below the current ask.

The cadence feature is the log of one plus the seconds since the item's
previous valid snapshot within seven days (zero if none). The realized next
gap is used only to group the evaluation, never as a model input.

| Realized label horizon | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| <1h | 198,763 | 196,190 | 199 | 2,101.32 | 6,939.81 | 96.52% | 95.27% |
| 1–6h | 73,822 | 72,951 | 42 | 3,008.55 | 6,236.81 | 95.30% | 94.18% |
| 6–24h | 7,004 | 0 | 10 | 14,129.41 | 14,129.41 | n/a | 0.00% |
| >24h | 7,204 | 0 | 7,173 | 28,119.79 | 28,119.79 | n/a | 0.00% |

| Prediction date (UTC) | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-04 | 7,180 | 0 | 7,173 | 28,035.53 | 28,035.53 | n/a | 0.00% |
| 2026-12-05 | 7,028 | 0 | 10 | 14,263.27 | 14,263.27 | n/a | 0.00% |
| 2026-12-06 | 272,585 | 269,141 | 241 | 2,347.01 | 6,749.42 | 96.19% | 94.97% |

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. Priors come only from a raw TSM AppData snapshot
known by the feature time and are selected only with sufficient training
coverage. Exported features:
log_mb, log_sup, vendor_inf, log_drop_sources, log_previous_gap, mb_ratio_1d, sup_median_1d, snapshots_1d, price_changes_1d, mean_abs_return_1d, mb_ratio_3d, sup_median_3d, snapshots_3d, price_changes_3d, mean_abs_return_3d, mb_ratio_7d, sup_median_7d, snapshots_7d, price_changes_7d, mean_abs_return_7d.
