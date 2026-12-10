# Trained-model proof

Objective checks that `ml_models.json` is a trained model — learned parameters applied to real features — not a heuristic in disguise. Held-out tail = the same purge the gate uses (labels past the 75% time cut, 2026-12-05 20:29 UTC). 30000 rows sampled.

| Check | Evidence | Verdict |
| --- | --- | :-: |
| hidden weights non-degenerate | std 0.3056, 16/16 distinct rows | PASS |
| hidden units not dead | 0/16 dead over 27268 rows | PASS |
| predictions vary | p_move std 0.2159, median-offset std 0.0459 | PASS |
| beats TSM heuristic (all rows) | 3,405 vs 6,693 | PASS |
| beats TSM heuristic (changed labels) | 11,118 vs 12,719 on 8,453 | PASS |
| beats persistence (changed labels) | 11,118 vs 12,190 | PASS |
| conformal coverage ≈ nominal (canonical replay) | 80% band → 89.7% all, 65.6% changed | **FAIL** |
| uses its inputs (permutation) | worst family +14.8% MAE | PASS |
| demand posterior responds to sale evidence | vel 0.135→4.780 over 0→32 events | PASS |
| demand holdout beats pooled baseline | 0.452 vs 0.865 log-units MAE on 21056 held-out rows | PASS |

Baselines, same held-out rows — MAE of the net's raw median (`mb·e^mid`, conformal stripped so learned skill isn't smeared by the band): model **3,405**; TSM heuristic **6,693**; persistence (predict no change) **3,435**. Persistence wins overall by construction — most labels are unchanged asks — so only the changed-label rows measure actual forecasting.

Permutation importance — net-median MAE when a feature family is shuffled across rows:

| Feature family |   MAE | Δ vs model |
| -------------- | ----: | ---------: |
| book stats 1d  | 3,536 |      +3.9% |
| book stats 3d  | 3,503 |      +2.9% |
| book stats 7d  | 3,909 |     +14.8% |
| cadence gap    | 3,407 |      +0.0% |
| statics        | 3,395 |      -0.3% |

Feature selection under noise — live data is dirty: scans land in the wrong market, APIs go dark for days, snapshots gap out. The defense is *learned soft selection* plus explicit staleness plumbing, and the table above is the receipt:

- **Trust is distributed.** Reliance is spread across families — the worst permutation costs +14.8% MAE, degraded but still ~1.7x better than the heuristic baseline. No single corrupted window can redirect the model's answer; it degrades accuracy, it doesn't steer.
- **Staleness is an input, not a silent failure.** `log_previous_gap` (seconds since the item's previous valid snapshot) is a first-class feature — its learned weight scales with how broken the cadence is (permuting it costs +0.0% on this dense tail; on the earlier sparse-cadence tail it was the second-most important family at +33.1%). The net reads *how stale* a row is instead of mistaking a sparse window for a quiet market.
- **Stale means abstain, not predict.** A latest snapshot over a day old never becomes a feature row, and `observation()` drops non-finite/zero records at the boundary. When the gap feature lands outside the range the model trained on, the emitted interval defers to the heuristic outright — report.md's sparse-cadence days show the signature: nearly every row gap-out-of-fit, emitted coverage-as-misses ~0.1%, p50 MAE identical to the heuristic. It emits nothing rather than emit with out-of-distribution confidence.
- **Corruption reads as volatility, not truth.** A poisoned scan (a neutral-house dump that overwrote the faction book, observed live 2026-12-08/09) lands unevenly — it inflates `mean_abs_return_7d` / `price_changes_7d` while the 1d window stays clean and `snapshots_*` says how much evidence the window had. On the wire: the corrupted scan's spike still sits in the 7d price chart while the emitted fair price holds within ~2% of the long-run average — and the conformal layer never ships an interval that excludes persistence, so even a fooled net can't emit a crazy band.

Demand posterior probe — confident sale events in the trailing 7d vs emitted `vel` (units/day):

| events | vel | veln | empirical rate |
| ---: | ---: | ---: | ---: |
| 0 | 0.135 | 4.00 | 0.000 |
| 1 | 0.288 | 5.00 | 0.143 |
| 2 | 0.512 | 6.00 | 0.286 |
| 4 | 0.875 | 8.00 | 0.571 |
| 8 | 1.483 | 12.00 | 1.143 |
| 16 | 2.618 | 20.00 | 2.286 |
| 32 | 4.780 | 36.00 | 4.571 |
