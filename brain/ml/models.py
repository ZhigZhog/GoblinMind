"""Model definitions for the ML solver (stubs until M.B / M.C land).

Each model is a class with `name`, `targets` (TARGET_NAMES it learns),
`fit(X, Y, norm, device)` returning a JSON-able weights dict, and a
static `infer(weights, row)` that must stay pure Python — the watcher
runs it at emit time with no numpy or torch. `fit` may import torch
lazily; nothing else in this package may.

REGISTRY lists every model train.py knows; a stub raises
NotImplementedError from fit and train.py reports it as skipped.
"""


class ValueModel:
    """M.B value model v1: pooled quantile regression across items.

    Learns p10/p50/p90 of the next-snapshot min-buyout (`next_mb`) from
    rolling mb/sup stats, item statics and the TSM hist/rmkt priors —
    per-item series are too thin (median 9 observations) for per-item
    fits. A small torch MLP with a pinball loss, or a quantile GBM.
    Exports its layers as nested lists; `infer` returns
    {'p10', 'p50', 'p90'} or None, and None falls back to the
    heuristic `_market_value` so the emit never loses a field.
    Acceptance: on the held-out last ~25% of the timeline, p50 MAE <=
    the heuristic MAE and p10/p90 coverage near 80%.
    """
    name = 'value'
    targets = ('next_mb',)

    def fit(self, X, Y, norm, device='cpu'):
        raise NotImplementedError('M.B value model')

    @staticmethod
    def infer(weights, row):
        return None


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
