"""Feature and target definitions for the per-(item, day) dataset.

Each entry is (name, source, transform, description). `transform`
names what normalization applies before a model sees the column:
'log1p' for copper prices, supplies and counts (heavy-tailed), 'none'
for flags and bounded values. dataset.py fills columns in this order;
norm_stats / normalize turn them into model inputs.
"""
import math

WINDOWS = (1, 3, 7)


def _book_features():
    out = []
    for w in WINDOWS:
        out += [
            (f'mb_med_{w}d', 'book', 'log1p',
             f'median min-buyout over the {w}d window ending the day'),
            (f'mb_min_{w}d', 'book', 'log1p',
             f'lowest min-buyout over the {w}d window'),
            (f'sup_med_{w}d', 'book', 'log1p',
             f'median listed supply over the {w}d window'),
            (f'n_mean_{w}d', 'book', 'log1p',
             f'mean auction count over the {w}d window'),
            (f'snaps_{w}d', 'book', 'log1p',
             f'book snapshots seen in the {w}d window'),
        ]
    return out


FEATURES = _book_features() + [
    ('mb_last', 'book', 'log1p', 'last min-buyout seen by day end'),
    ('sup_last', 'book', 'log1p', 'last supply seen by day end'),
    ('sale_units_1d', 'sales', 'log1p', 'confident units sold that day'),
    ('sale_units_7d', 'sales', 'log1p', 'confident units sold, 7d'),
    ('sale_events_7d', 'sales', 'log1p', "confident sale events, 7d (veln)"),
    ('sale_price_med_7d', 'sales', 'log1p',
     'median confident sale unit price, 7d'),
    ('sale_inconclusive_7d', 'sales', 'log1p',
     "inconclusive 'i' events (expiry/cancel fit), 7d"),
    ('own_sold_units_7d', 'ledger', 'log1p', 'own ledger units sold, 7d'),
    ('own_sale_price_7d', 'ledger', 'log1p',
     'median own ledger sale unit price, 7d'),
    ('vendor_buy', 'static', 'log1p', 'vendor buy price (vendor_buy.json)'),
    ('vendor_inf', 'static', 'none',
     'sold by a vendor in unlimited supply (vendor_inf.json)'),
    ('drop_sources', 'static', 'log1p', 'known drop sources (drop_sources.json)'),
    ('drop_chance_max', 'static', 'log1p',
     'best drop chance, percent (drop_sources.json)'),
    ('tsm_hist', 'prior', 'log1p', 'TSM historical price (Data.lua hist)'),
    ('tsm_recent', 'prior', 'log1p', 'TSM recent price (Data.lua recent)'),
    ('tsm_rmkt', 'prior', 'log1p', 'region market value (Data.lua rmkt)'),
    ('tsm_rhist', 'prior', 'log1p', 'region historical (Data.lua rhist)'),
    ('tsm_rsale', 'prior', 'log1p', 'region sale price (Data.lua rsale)'),
    ('tsm_rsalep', 'prior', 'none', 'region sale rate permille (Data.lua rsalep)'),
    ('tsm_vel', 'prior', 'log1p', 'emitted velocity (Data.lua vel)'),
    ('dow', 'calendar', 'none', 'UTC day of week, 0 = Monday'),
]

TARGETS = [
    ('next_mb', 'book', 'log1p',
     'first min-buyout seen after the day ends'),
    ('units_next_k', 'sales', 'log1p',
     'confident units sold over the next k days (NaN past sale coverage)'),
    ('sale_price_next_k', 'sales', 'log1p',
     'median confident sale unit price over the next k days'),
    ('own_sale_price_next_k', 'ledger', 'log1p',
     'median own ledger sale unit price over the next k days'),
]

# requested columns no brain-side source carries yet
MISSING = {
    'class': 'no item-info artifact ships brain-side (GetItemInfo statics '
             'are client-only today)',
    'subclass': 'same as class',
    'ilvl': 'same as class',
    'stack': 'same as class',
}

FEATURE_NAMES = [f[0] for f in FEATURES]
TARGET_NAMES = [t[0] for t in TARGETS]


def manifest_entries(defs):
    return [{'name': n, 'source': s, 'transform': tr, 'desc': d}
            for n, s, tr, d in defs]


def transform(kind, v):
    """One column's pre-normalization transform, pure Python so the
    watcher can apply it at inference without numpy."""
    if v is None or v != v:
        return float('nan')
    return math.log1p(max(v, 0.0)) if kind == 'log1p' else float(v)


def norm_stats(X, defs=None):
    """{name: {'transform', 'mean', 'std', 'cover'}} over the transformed
    columns of a rows x len(defs) numpy array, NaNs ignored. Rides the
    artifact so inference normalizes exactly as training did."""
    import numpy as np

    defs = FEATURES if defs is None else defs
    out = {}
    for j, (name, _src, kind, _desc) in enumerate(defs):
        col = X[:, j].astype(np.float64)
        ok = ~np.isnan(col)
        vals = np.log1p(np.clip(col[ok], 0, None)) if kind == 'log1p' \
            else col[ok]
        mean = float(vals.mean()) if vals.size else 0.0
        std = float(vals.std()) if vals.size else 0.0
        out[name] = {'transform': kind, 'mean': mean,
                     'std': std if std > 1e-9 else 1.0,
                     'cover': float(ok.mean()) if col.size else 0.0}
    return out


def normalize(row, stats, names=None):
    """Transformed + standardized feature row (NaN stays NaN — the
    model decides how to treat gaps)."""
    names = FEATURE_NAMES if names is None else names
    out = []
    for name, v in zip(names, row):
        s = stats[name]
        t = transform(s['transform'], v)
        out.append((t - s['mean']) / s['std'] if t == t else t)
    return out
