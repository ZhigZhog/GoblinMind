# Trained-model proof

Objective checks that `ml_models.json` is a trained model — learned parameters applied to real features — not a heuristic in disguise. Held-out tail = the same purge the gate uses (labels past the 75% time cut, 2026-12-03 21:23 UTC). 30000 rows sampled.

| Check | Evidence | Verdict |
| --- | --- | :-: |
| hidden weights non-degenerate | std 0.3056, 16/16 distinct rows | PASS |
| hidden units not dead | 0/16 dead over 28492 rows | PASS |
| predictions vary | p_move std 0.2065, median-offset std 0.0435 | PASS |
| beats TSM heuristic (all rows) | 1,544 vs 9,471 | PASS |
| beats TSM heuristic (changed labels) | 8,572 vs 11,166 on 6,186 | PASS |
| beats persistence (changed labels) | 8,572 vs 10,264 | PASS |
| conformal coverage ≈ nominal (canonical replay) | 80% band → 96.5% all, 80.3% changed | PASS |
| uses its inputs (permutation) | worst family +38.3% MAE | PASS |
| demand posterior responds to sale evidence | vel 0.160→4.959 over 0→32 events | PASS |
| demand holdout beats pooled baseline | 0.452 vs 0.865 log-units MAE on 21056 held-out rows | PASS |

Baselines, same held-out rows — MAE of the net's raw median (`mb·e^mid`, conformal stripped so learned skill isn't smeared by the band): model **1,544**; TSM heuristic **9,471**; persistence (predict no change) **2,116**. Persistence wins overall by construction — most labels are unchanged asks — so only the changed-label rows measure actual forecasting.

Permutation importance — net-median MAE when a feature family is shuffled across rows:

| Feature family | MAE | Δ vs model |
| --- | ---: | ---: |
| book stats 1d | 1,694 | +9.7% |
| book stats 3d | 1,658 | +7.3% |
| book stats 7d | 2,136 | +38.3% |
| cadence gap | 2,055 | +33.1% |
| statics | 1,547 | +0.2% |

Demand posterior probe — confident sale events in the trailing 7d vs emitted `vel` (units/day):

| events | vel | veln | empirical rate |
| ---: | ---: | ---: | ---: |
| 0 | 0.160 | 4.00 | 0.000 |
| 1 | 0.424 | 5.00 | 0.143 |
| 2 | 0.678 | 6.00 | 0.286 |
| 4 | 1.059 | 8.00 | 0.571 |
| 8 | 1.685 | 12.00 | 1.143 |
| 16 | 2.826 | 20.00 | 2.286 |
| 32 | 4.959 | 36.00 | 4.571 |
