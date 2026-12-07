"""Model definitions for the ML solver (stubs until M.B / M.C land).

Each model names its targets and exports JSON-compatible weights.
Value fitting consumes chronological examples so the backtest can
replay the exact emit inputs with the stdlib predictor.

REGISTRY lists every model train.py knows; a stub raises
NotImplementedError from fit and train.py reports it as skipped.
"""


class ValueModel:
    """M.B value model v1: pooled quantile regression across items.

    Learns p10/p50/p90 of the next-snapshot min-buyout (`next_mb`) from
    rolling mb/sup stats, item statics and the TSM hist/rmkt priors —
    per-item series are too thin for per-item fits. Small torch MLP
    with pinball loss on log price ratios.
    Exports its layers as nested lists; `infer` returns
    {'p10', 'p50', 'p90'} or None, and None falls back to the
    heuristic `_market_value` so the emit never loses a field.
    Acceptance: on the held-out last ~25% of the timeline, p50 MAE <=
    the heuristic MAE and p10/p90 coverage near 80%.
    """
    name = 'value'
    targets = ('next_mb',)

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
        hidden = 16
        net = nn.Sequential(nn.Linear(len(indices), hidden), nn.ReLU(),
                            nn.Linear(hidden, 3)).to(device)
        opt = torch.optim.Adam(net.parameters(), lr=0.002)
        quantiles = torch.tensor((0.1, 0.5, 0.9), device=device)
        for _ in range(24):
            for batch in torch.randperm(len(x), device=device).split(1024):
                error = y[batch] - net(x[batch]).sort(dim=1).values
                loss = torch.maximum(quantiles * error,
                                     (quantiles - 1) * error).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()

        def matrix(layer):
            return torch.cat((layer.bias[:, None], layer.weight), 1).tolist()

        weights = {'scope': scope, 'features': [FEATURES[i] for i in indices],
                   'stats': stats, 'hidden': hidden, 'first': matrix(net[0]),
                   'last': matrix(net[2])}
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
