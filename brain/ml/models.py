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
    HYPER = {'hidden': 16, 'lr': 0.002, 'epochs': 24, 'batch': 1024}

    def fit(self, examples, scope, device='cpu', backend='torch',
            hyper=None):
        import math
        import numpy as np
        from value_model import FEATURES, OPTIONAL, Predictor, finite

        h = dict(self.HYPER)
        h.update(hyper or {})
        taus = tuple(h.get('taus') or self.TAUS)
        dropped = set(h.get('drop') or ())
        rows = [e for e in examples if e.row is not None]
        indices = [
            i for i, f in enumerate(FEATURES)
            if f not in dropped
            and (f not in OPTIONAL
                 or sum(finite(e.row[1][i]) for e in rows)
                 >= 0.9 * len(rows))
        ]
        rows = [e for e in rows if all(finite(e.row[1][i]) for i in indices)]
        if not rows:
            raise ValueError('no complete value-model training rows')
        x = np.array([[e.row[1][i] for i in indices] for e in rows],
                     dtype=np.float64)
        mean, std = x.mean(0), x.std(0)
        std[std < 1e-8] = 1.0
        stats = np.stack((mean, std, x.min(0), x.max(0)), axis=1).tolist()
        x = ((x - mean) / std).astype(np.float32)
        y = np.array([math.log(e.target / e.row[0]) for e in rows],
                     dtype=np.float32).reshape(-1, 1)
        moved = (np.abs(y[:, 0]) > 1e-9).astype(np.float32)
        layers = h['hidden'] if isinstance(h['hidden'], (list, tuple)) \
            else (h['hidden'],)
        sizes = [len(indices), *layers, 1 + len(taus)]
        if backend == 'numpy':
            from ml import npnet
            net = npnet.fit(sizes, x,
                            npnet.value_loss(moved, y, taus),
                            epochs=h['epochs'], batch=h['batch'],
                            lr=h['lr'])
            first, last = npnet.export_matrices(net)
        else:
            if len(sizes) != 3:
                raise ValueError('torch backend supports one hidden layer')
            first, last = self._fit_torch(x, y, moved, sizes, taus,
                                          h['epochs'], h['batch'],
                                          h['lr'], device)
        weights = {'scope': scope, 'features': [FEATURES[i] for i in indices],
                   'stats': stats, 'hidden': (layers[0] if len(layers) == 1
                                              else list(layers)),
                   'taus': list(taus), 'first': first, 'last': last,
                   'backend': backend,
                   'hyper': {k: h[k] for k in ('hidden', 'lr', 'epochs',
                                               'batch')}}
        if h.get('conformal'):
            weights['conformal'] = h['conformal']
        Predictor(weights)
        return weights

    @staticmethod
    def _fit_torch(x_np, y_np, moved_np, sizes, taus, epochs, batch, lr,
                   device):
        import torch
        from torch import nn

        torch.manual_seed(42)
        x = torch.tensor(x_np, dtype=torch.float32, device=device)
        y = torch.tensor(y_np, dtype=torch.float32, device=device)
        moved = torch.tensor(moved_np, dtype=torch.float32, device=device)
        move_idx = moved.nonzero().squeeze(1)
        net = nn.Sequential(nn.Linear(sizes[0], sizes[1]), nn.ReLU(),
                            nn.Linear(sizes[1], sizes[2])).to(device)
        opt = torch.optim.Adam(net.parameters(), lr=lr)
        quantiles = torch.tensor(taus, device=device)
        for _ in range(epochs):
            for b in torch.randperm(len(x), device=device).split(batch):
                out = net(x[b])
                bce = torch.nn.functional.binary_cross_entropy_with_logits(
                    out[:, 0], moved[b])
                mask = torch.isin(b, move_idx)
                if mask.any():
                    q_out = out[mask][:, 1:].sort(dim=1).values
                    error = y[b][mask] - q_out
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

        return matrix(net[0]), matrix(net[2])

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
    HYPER = {'hidden': HIDDEN, 'lr': 0.002, 'epochs': 30, 'batch': 2048}
    SHRINK = 4.0          # pseudo-events the pooled prior counts for
    ELASTICITY_CLIP = (-4., 0.)
    DEFAULT_ELASTICITY = -1.

    def fit(self, X, Y, norm, device='cpu', keys=None, backend='torch',
            hyper=None):
        import math
        import numpy as np
        import demand_model
        from ml import features as F

        h = dict(self.HYPER)
        h.update(hyper or {})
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

        x_np = normed(X[tr]).astype(np.float32)
        yu_np = np.log1p(np.clip(Y[tr, ui], 0, None)).astype(np.float32)
        price_ok = ~np.isnan(Y[tr, pi])
        yp_np = np.nan_to_num(
            np.log1p(np.clip(Y[tr, pi], 0, None))).astype(np.float32)
        emb_dim = int(h.get('emb_dim') or 0)
        items = vocab = None
        if emb_dim:
            if keys is None:
                raise ValueError('item embeddings need keys (base iid)')
            if backend != 'numpy':
                raise ValueError('item embeddings: numpy backend only')
            # vocab = base iids with >= emb_min rows; rarer items map
            # to row 0 (OOV) — a singleton-item embedding memorizes
            # its own rows rather than learning a deviation.
            u, c = np.unique(keys[:, 1], return_counts=True)
            vocab = u[c >= int(h.get('emb_min') or 5)]
            vmap = {int(v): i + 1 for i, v in enumerate(vocab)}
            items = np.array([vmap.get(int(v), 0) for v in keys[:, 1]])
        if backend == 'numpy':
            from ml import npnet
            loss = npnet.demand_loss(yu_np, yp_np, price_ok)
            seed = int(h.get('seed', 42))
            if emb_dim:
                net = npnet.fit_emb([X.shape[1] + emb_dim,
                                     h['hidden'], 2], x_np, items[tr],
                                    len(vocab) + 1, emb_dim, loss,
                                    epochs=h['epochs'],
                                    batch=h['batch'], lr=h['lr'],
                                    seed=seed)
                pred_u = net.forward(
                    normed(X[hold]).astype(np.float32),
                    items[hold])[0][:, 0]
            else:
                net = npnet.fit([X.shape[1], h['hidden'], 2], x_np,
                                loss, epochs=h['epochs'],
                                batch=h['batch'], lr=h['lr'],
                                seed=seed)
                pred_u = net.forward(
                    normed(X[hold]).astype(np.float32))[0][:, 0]
            first, last = npnet.export_matrices(net)
        else:
            first, last, pred_u = self._fit_torch(
                x_np, yu_np, yp_np, price_ok, normed(X[hold]), h, device)
        # within-item first-difference elasticity — the identified
        # estimate. keys row = [item idx, base iid, day]; consecutive
        # days of the same item give Δlog(price ratio) vs Δlog(units),
        # which differences out composition. Restricted to training
        # rows so the holdout stays untouched.
        elasticity = self.DEFAULT_ELASTICITY
        e_raw = e_pairs = None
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
                e_raw, e_pairs = e_hat, int(ok.sum())
                elasticity = min(self.ELASTICITY_CLIP[1],
                                 max(self.ELASTICITY_CLIP[0], e_hat))

        # gate: held-out rows must beat "recent rate continues".
        # su7 is structurally NaN on a retained window's first days
        # (no 7d lookback exists yet) — score on the baseline's
        # support or a NaN pool silently refuses every fit
        self._debug = {'hold': hold, 'pred_u': pred_u,
                       'items': items, 'keys': keys,
                       'net': net if backend == 'numpy' else None,
                       'norm_fn': normed}
        su7 = X[hold, F.FEATURE_NAMES.index('sale_units_7d')]
        ok = np.isfinite(su7)
        if ok.sum() < 500:
            return None
        base = np.log1p(np.clip(su7[ok] / 7. * 3., 0, None))
        actual = np.log1p(np.clip(Y[hold, ui][ok], 0, None))
        mae = float(np.abs(pred_u[ok] - actual).mean())
        base_mae = float(np.abs(base - actual).mean())
        self.eval_metrics = {
            'labels': int(labeled.sum()), 'holdout': int(hold.size),
            'gate_rows': int(ok.sum()),
            'mae_log_units': round(mae, 4),
            'baseline_mae_log_units': round(base_mae, 4),
            'elasticity': round(elasticity, 4),
            'elasticity_raw': (round(e_raw, 4) if e_raw is not None
                               else None),
            'elasticity_pairs': e_pairs,
            'price_labels': int(price_ok.sum()),
        }
        if not mae < base_mae:
            return None

        weights = {'k': 3, 'norm': norm, 'hidden': h['hidden'],
                   'elasticity': elasticity, 'shrink': self.SHRINK,
                   'first': first, 'last': last, 'backend': backend,
                   'hyper': {k: h[k] for k in ('hidden', 'lr', 'epochs',
                                               'batch')}}
        if emb_dim:
            weights['emb_dim'] = emb_dim
            weights['emb'] = {'vocab': [int(v) for v in vocab],
                              'rows': net.emb.tolist()}
            self.eval_metrics['emb_vocab'] = int(len(vocab))
            # strict Predictor is the feature-only (model_v:4)
            # contract — the widened input needs the v5 Predictor;
            # smoke-check finiteness so a dead table can't export
            flat = [v for row in weights['emb']['rows'] for v in row]
            if not all(math.isfinite(v) for v in flat):
                raise ValueError('non-finite embedding table')
        else:
            demand_model.Predictor(weights | {'scope': 'x'})
        return weights

    @staticmethod
    def _fit_torch(x_np, yu_np, yp_np, price_ok, x_hold_np, h, device):
        import numpy as np
        import torch
        from torch import nn

        torch.manual_seed(42)
        x = torch.tensor(x_np, dtype=torch.float32, device=device)
        yu = torch.tensor(yu_np, dtype=torch.float32, device=device)
        yp = torch.tensor(yp_np, dtype=torch.float32, device=device)
        pmask = torch.tensor(price_ok, dtype=torch.bool, device=device)
        net = nn.Sequential(nn.Linear(x_np.shape[1], h['hidden']),
                            nn.ReLU(),
                            nn.Linear(h['hidden'], 2)).to(device)
        opt = torch.optim.Adam(net.parameters(), lr=h['lr'])
        for _ in range(h['epochs']):
            for b in torch.randperm(len(x), device=device).split(
                    h['batch']):
                out = net(x[b])
                loss = ((out[:, 0] - yu[b]) ** 2).mean()
                pm = pmask[b]
                if pm.any():
                    loss = loss + ((out[pm, 1] - yp[b][pm]) ** 2).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()
        with torch.no_grad():
            xh = torch.tensor(x_hold_np, dtype=torch.float32,
                              device=device)
            pred_u = net(xh)[:, 0].cpu().numpy()

        def matrix(layer):
            return torch.cat((layer.bias[:, None], layer.weight), 1).tolist()

        return matrix(net[0]), matrix(net[2]), pred_u


REGISTRY = {m.name: m for m in (ValueModel, DemandModel)}
