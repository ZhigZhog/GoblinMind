"""Model definitions for the ML solver (stubs until M.B / M.C land).

Each model names its targets and exports JSON-compatible weights.
Value fitting consumes chronological examples so the backtest can
replay the exact emit inputs with the stdlib predictor.

REGISTRY lists every model train.py knows; a stub raises
NotImplementedError from fit and train.py reports it as skipped.
"""


class ValueModel:
    """M.B value model v2: hurdle/mixture model over zero-inflated labels.

    ~70% of next-observed min-buyouts equal the current ask — a point
    mass a continuous quantile net smooths into a narrow band that
    covers persistence and misses the moves (v1: 27.8% coverage on
    labels that changed). v2 fits a mixture: head 0 is a move-logit
    (BCE on target != mb); heads 1..7 are pinball quantile offsets at
    TAUS trained on moved rows only. Inference inverts the mixture
    CDF — mass `1-p_move` at the current ask plus the conditional
    tail — into emitted p10/p50/p90 log offsets, so dead items emit
    a degenerate [mb, mb] band and likely movers emit a wide one.
    Exports layers as nested lists; `infer` returns {'p10','p50','p90'}
    or None, and None falls back to the heuristic `_market_value` so
    the emit never loses a field. Acceptance: held-out tail p50 MAE <=
    heuristic and changed-label coverage within 75–85%.
    """
    name = 'value'
    targets = ('next_mb',)
    TAUS = (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)

    def fit(self, examples, scope, device='cpu'):
        import math
        import torch
        from torch import nn
        from value_model import FEATURES, OPTIONAL, Predictor, finite

        torch.manual_seed(42)
        rows = [e for e in examples if e.row is not None]
        indices = [
            i for i, f in enumerate(FEATURES)
            if f not in OPTIONAL or sum(finite(e.row[1][i]) for e in rows)
            >= 0.9 * len(rows)
        ]
        rows = [e for e in rows if all(finite(e.row[1][i]) for i in indices)]
        if not rows:
            raise ValueError('no complete value-model training rows')
        x = torch.tensor([[e.row[1][i] for i in indices] for e in rows],
                         dtype=torch.float64)
        mean = x.mean(0)
        std = x.std(0, unbiased=False)
        std[std < 1e-8] = 1.0
        stats = torch.stack((mean, std, x.amin(0), x.amax(0)), dim=1).tolist()
        x = ((x - mean) / std).float().to(device)
        y = torch.tensor([math.log(e.target / e.row[0]) for e in rows],
                         dtype=torch.float32, device=device).unsqueeze(1)
        moved = (y.abs() > 1e-9).float().squeeze(1)
        move_idx = moved.nonzero().squeeze(1)
        hidden = 16
        heads = 1 + len(self.TAUS)
        net = nn.Sequential(nn.Linear(len(indices), hidden), nn.ReLU(),
                            nn.Linear(hidden, heads)).to(device)
        opt = torch.optim.Adam(net.parameters(), lr=0.002)
        quantiles = torch.tensor(self.TAUS, device=device)
        n_taus = len(self.TAUS)
        for _ in range(24):
            for batch in torch.randperm(len(x), device=device).split(1024):
                out = net(x[batch])
                bce = torch.nn.functional.binary_cross_entropy_with_logits(
                    out[:, 0], moved[batch])
                mask = torch.isin(batch, move_idx)
                if mask.any():
                    q_out = out[mask][:, 1:].sort(dim=1).values
                    error = y[batch][mask] - q_out
                    pin = torch.maximum(
                        quantiles * error, (quantiles - 1) * error).mean()
                    loss = bce + pin
                else:
                    loss = bce
                opt.zero_grad()
                loss.backward()
                opt.step()

        def matrix(layer):
            return torch.cat((layer.bias[:, None], layer.weight), 1).tolist()

        weights = {'scope': scope, 'features': [FEATURES[i] for i in indices],
                   'stats': stats, 'hidden': hidden, 'taus': list(self.TAUS),
                   'first': matrix(net[0]), 'last': matrix(net[2])}
        Predictor(weights)
        return weights

class DemandModel:
    """M.C demand model v1: expected units/day conditioned on price.

    Learns E[sales | price, item] from confident sale events
    (`units_next_k`, `sale_price_next_k`), pooled with item-feature
    priors and a per-item posterior that shrinks toward the pool —
    veln becomes the model's confidence, so one bulk lot on a dead
    item never outranks 40 events on a live one. `infer` returns
    {'vel', 'veln', 'demand'} (the price-conditioned curve the solver
    needs) or None, and None keeps the heuristic vel/veln.

    Two heads on one trunk: log1p(units_next_k) and
    log1p(sale_price_next_k), each MSE'd on its own labeled subset.
    Price conditioning is a single pooled elasticity estimated by
    WITHIN-ITEM first differences — day-to-day changes in an item's
    listing-to-anchor log ratio against changes in its log-units,
    which differences out item heterogeneity (the raw pooled slope
    is dominated by composition: fast items list cheaper). On 16
    days of Forever data this identifies e ≈ 0 — demand is
    price-inelastic and the emitted curve is honestly flat rather
    than borrowing a confounded slope. A seeded 20% holdout must
    beat the persistence baseline (7d rate continued over k days)
    on log1p-units MAE or fit refuses — shipping a prior that's no
    better than the heuristic it replaces is strictly worse than
    shipping nothing.
    """
    name = 'demand'
    targets = ('units_next_k', 'sale_price_next_k')
    HIDDEN = 16
    SHRINK = 4.0          # pseudo-events the pooled prior counts for
    ELASTICITY_CLIP = (-4., 0.)
    DEFAULT_ELASTICITY = -1.

    def fit(self, X, Y, norm, device='cpu', keys=None):
        import math
        import numpy as np
        import torch
        from torch import nn
        import demand_model
        from ml import features as F

        torch.manual_seed(42)
        rng = np.random.default_rng(42)
        if tuple(F.FEATURE_NAMES) != demand_model.FEATURES:
            raise ValueError('demand feature contract drifted from '
                             'ml.features — rebuild demand_model.FEATURES')
        ui = F.TARGET_NAMES.index('units_next_k')
        pi = F.TARGET_NAMES.index('sale_price_next_k')
        labeled = ~np.isnan(Y[:, ui])
        if labeled.sum() < 1000:
            return None
        idx = np.flatnonzero(labeled)
        hold = idx[rng.random(idx.size) < 0.2]
        tr = np.setdiff1d(idx, hold)
        if not hold.size or not tr.size:
            return None

        kinds = np.array([norm[n]['transform'] == 'log1p'
                          for n in F.FEATURE_NAMES])
        means = np.array([norm[n]['mean'] for n in F.FEATURE_NAMES])
        stds = np.array([norm[n]['std'] for n in F.FEATURE_NAMES])

        def normed(rows):
            xt = np.where(kinds[None, :], np.log1p(np.clip(rows, 0, None)),
                          rows)
            return np.nan_to_num((xt - means) / stds, nan=0.)

        x = torch.tensor(normed(X[idx]), dtype=torch.float32,
                         device=device)
        yu = torch.tensor(np.log1p(np.clip(Y[idx, ui], 0, None)),
                          dtype=torch.float32, device=device)
        price_ok = ~np.isnan(Y[idx, pi])
        yp = torch.tensor(np.nan_to_num(
            np.log1p(np.clip(Y[idx, pi], 0, None))),
            dtype=torch.float32, device=device)
        pmask = torch.tensor(price_ok, dtype=torch.bool, device=device)
        tr_t = torch.tensor(np.searchsorted(idx, tr), device=device)
        net = nn.Sequential(nn.Linear(X.shape[1], self.HIDDEN), nn.ReLU(),
                            nn.Linear(self.HIDDEN, 2)).to(device)
        opt = torch.optim.Adam(net.parameters(), lr=0.002)
        for _ in range(30):
            for batch in torch.randperm(len(x), device=device).split(2048):
                out = net(x[batch])
                loss = ((out[:, 0] - yu[batch]) ** 2).mean()
                pm = pmask[batch]
                if pm.any():
                    loss = loss + ((out[pm, 1] - yp[batch][pm]) ** 2).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()

        with torch.no_grad():
            pred_u = net(x)[:, 0].cpu().numpy()
        # within-item first-difference elasticity — the identified
        # estimate. keys row = [item idx, base iid, day]; consecutive
        # days of the same item give Δlog(price ratio) vs Δlog(units),
        # which differences out composition. Restricted to training
        # rows so the holdout stays untouched.
        elasticity = self.DEFAULT_ELASTICITY
        if keys is not None:
            anchor_names = ('sale_price_med_7d', 'mb_med_7d', 'tsm_hist')
            anchors = np.stack([X[:, F.FEATURE_NAMES.index(n)]
                                for n in anchor_names], axis=1)
            anchor = anchors[np.arange(len(X)),
                             np.argmax(~np.isnan(anchors), axis=1)]
            anchor[np.isnan(anchors).all(1)] = np.nan
            r = np.log(X[:, F.FEATURE_NAMES.index('mb_last')] / anchor)
            lu = np.log1p(np.clip(Y[:, ui], 0, None))
            lab = ~np.isnan(Y[:, ui]) & np.isfinite(r)
            tr_set = set(tr.tolist())
            in_tr = np.array([i in tr_set for i in range(len(X))])
            order = np.lexsort((keys[:, 2], keys[:, 0]))
            K, R, U, L, T = keys[order], r[order], lu[order], \
                lab[order], in_tr[order]
            same = (K[1:, 0] == K[:-1, 0]) & (K[1:, 2] == K[:-1, 2] + 1)
            m = same & L[1:] & L[:-1] & T[1:] & T[:-1]
            dr, du = (R[1:] - R[:-1])[m], (U[1:] - U[:-1])[m]
            ok = np.abs(dr) > 0.02
            if ok.sum() >= 300:
                e_hat = float(np.sum(dr[ok] * du[ok])
                              / np.sum(dr[ok] ** 2))
                elasticity = min(self.ELASTICITY_CLIP[1],
                                 max(self.ELASTICITY_CLIP[0], e_hat))

        # gate: held-out rows must beat "recent rate continues"
        su7 = X[hold, F.FEATURE_NAMES.index('sale_units_7d')]
        base = np.log1p(np.clip(su7 / 7. * 3., 0, None))
        actual = np.log1p(np.clip(Y[hold, ui], 0, None))
        hold_pos = np.searchsorted(idx, hold)
        pred_hold = pred_u[hold_pos]
        mae = float(np.abs(pred_hold - actual).mean())
        base_mae = float(np.abs(base - actual).mean())
        self.eval_metrics = {
            'labels': int(labeled.sum()), 'holdout': int(hold.size),
            'mae_log_units': round(mae, 4),
            'baseline_mae_log_units': round(base_mae, 4),
            'elasticity': round(elasticity, 4),
            'price_labels': int(price_ok.sum()),
        }
        if not mae < base_mae:
            return None

        def matrix(layer):
            return torch.cat((layer.bias[:, None], layer.weight), 1).tolist()

        weights = {'k': 3, 'norm': norm, 'hidden': self.HIDDEN,
                   'elasticity': elasticity, 'shrink': self.SHRINK,
                   'first': matrix(net[0]), 'last': matrix(net[2])}
        demand_model.Predictor(weights | {'scope': 'x'})
        return weights


REGISTRY = {m.name: m for m in (ValueModel, DemandModel)}
