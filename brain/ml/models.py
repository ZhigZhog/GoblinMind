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
    """
    name = 'demand'
    targets = ('units_next_k', 'sale_price_next_k')

    def fit(self, X, Y, norm, device='cpu'):
        raise NotImplementedError('M.C demand model')

    @staticmethod
    def infer(weights, row):
        return None


REGISTRY = {m.name: m for m in (ValueModel, DemandModel)}
