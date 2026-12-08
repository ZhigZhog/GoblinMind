"""Demand-model feature contract and frozen, stdlib-only inference.

Mirrors value_model.py: the trained net lives in ml/models.py, the
frozen artifact in ml_models.json, and this module is the only piece
the watcher needs — no numpy, no torch. FEATURES must equal
ml.features.FEATURE_NAMES exactly (fit validates it); feature_row
must reproduce dataset.build's per-(item, day) row for the current
moment, so training and inference see the same columns.
"""
from bisect import bisect_left
import math
import time

DAY = 86400
MAX_MODEL_AGE = 90 * DAY
WINDOWS = (1, 3, 7)
PRIOR_FIELDS = ('hist', 'recent', 'rmkt', 'rhist', 'rsale', 'rsalep',
                'vel')
FEATURES = tuple(
    f'{field}_{w}d' for w in WINDOWS for field in
    ('mb_med', 'mb_min', 'sup_med', 'n_mean', 'snaps')
) + ('mb_last', 'sup_last', 'sale_units_1d', 'sale_units_7d',
     'sale_events_7d', 'sale_price_med_7d', 'sale_inconclusive_7d',
     'own_sold_units_7d', 'own_sale_price_7d', 'vendor_buy',
     'vendor_inf', 'drop_sources', 'drop_chance_max',
     'tsm_hist', 'tsm_recent', 'tsm_rmkt', 'tsm_rhist', 'tsm_rsale',
     'tsm_rsalep', 'tsm_vel', 'dow')
EVENTS_IDX = FEATURES.index('sale_events_7d')
UNITS_IDX = FEATURES.index('sale_units_7d')
MB_IDX = FEATURES.index('mb_last')


def finite(v):
    return ((type(v) is int and v.bit_length() <= 53)
            or (type(v) is float and math.isfinite(v)))


def base_id(key):
    key = str(key)
    return int(key) if key.isdigit() else int(key[1:].split(':', 1)[0])


def _med(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return float(vals[mid] if len(vals) % 2
                 else (vals[mid - 1] + vals[mid]) / 2)


def _field(r, k):
    return r[k] if len(r) > k and r[k] is not None else None


MAX_BOOK_AGE = DAY


def feature_row(records, now, sales_ev, sells, prior, statics,
                expected=None):
    """One FEATURES-order row for `now` — the emit-time twin of
    dataset.build's per-(item, day) row. `records` = book history
    [ts, mb, sup, n]; `sales_ev` = the item's delta-engine events
    [t, units, price, gone, prev, flag?] — None when the scope has no
    sale coverage at all (features go NaN), [] when coverage exists
    and this item simply has none (features go 0); `sells` = own
    ledger (t, qty, unit); `prior` = the item's TSM row; `statics` =
    (vendor_buy, vendor_inf_flag, drops_list)."""
    usable = sorted((r for r in records if r and finite(r[0])
                     and r[0] <= now), key=lambda r: r[0])
    if not usable or not finite(_field(usable[-1], 1)):
        return None
    if now - usable[-1][0] >= MAX_BOOK_AGE or (
            expected is not None
            and usable[-1][:3] != list(expected)):
        return None
    ts = [r[0] for r in usable]
    hi = len(usable)
    row = []
    for w in WINDOWS:
        win = usable[bisect_left(ts, now - w * DAY):hi]
        mbs = [m for m in (_field(r, 1) for r in win) if m]
        sups = [s for s in (_field(r, 2) for r in win) if s is not None]
        ns = [n for n in (_field(r, 3) for r in win) if n is not None]
        row += [_med(mbs), min(mbs) if mbs else None, _med(sups),
                sum(ns) / len(ns) if ns else None, float(len(win))]
    last = usable[-1]
    row += [_field(last, 1), _field(last, 2)]

    if sales_ev is not None:
        conf = sorted((e for e in sales_ev
                       if e and finite(e[0])
                       and (len(e) < 6 or e[5] != 'i')),
                      key=lambda e: e[0])
        conf_ts = [e[0] for e in conf]
        inc = sorted(e[0] for e in sales_ev
                     if e and finite(e[0]) and len(e) >= 6
                     and e[5] == 'i')
        c1 = conf[bisect_left(conf_ts, now - DAY):]
        c7 = conf[bisect_left(conf_ts, now - 7 * DAY):]
        row += [float(sum(e[1] for e in c1)),
                float(sum(e[1] for e in c7)),
                float(len(c7)), _med([e[2] for e in c7]),
                float(bisect_left(inc, now)
                      - bisect_left(inc, now - 7 * DAY))]
    else:
        row += [None] * 5

    o7 = [s for s in (sells or ())
          if s and finite(s[0]) and now - 7 * DAY < s[0] <= now]
    row += [float(sum(s[1] for s in o7)),
            _med([s[2] for s in o7 if s[2]])]

    vendor_buy, vendor_inf, drops = statics
    chances = [d.get('chance') for d in (drops or ()) if isinstance(d, dict)]
    row += [vendor_buy,
            1.0 if vendor_inf else 0.0,
            float(len(drops or ())),
            max((c for c in chances if finite(c)), default=None)]
    prior = prior or {}
    row += [prior.get(f) for f in PRIOR_FIELDS]
    row.append(float(time.gmtime(int(now) // DAY * DAY).tm_wday))
    return row


class Predictor:
    """Validated one-hidden-layer MLP + empirical-Bayes posterior.

    The net is the pooled prior: E[units in k days | features] and the
    expected realized price. The item's own recent sale rate is the
    likelihood — `vel` is the shrunken posterior mean in units/day and
    `veln` the effective sample size (real events + SHRINK pseudo-
    events), so one bulk lot on a dead item never outranks forty
    events on a live one. `demand` is the solver-facing curve:
    E[units/day at price p] = u * (p/ref)**e.
    """

    def __init__(self, model):
        self.scope = model['scope']
        self.k = model.get('k', 3)
        if (not isinstance(self.scope, str) or not self.scope
                or not finite(self.k) or not 1 <= self.k <= 30):
            raise ValueError('invalid demand model scope/horizon')
        norm = model.get('norm') or {}
        self.stats = []
        for name in FEATURES:
            s = norm.get(name)
            if (not isinstance(s, dict) or not finite(s.get('mean'))
                    or not finite(s.get('std')) or s['std'] <= 0
                    or s.get('transform') not in ('log1p', 'none')):
                raise ValueError('invalid demand model normalization')
            self.stats.append((s['transform'], s['mean'], s['std']))
        hidden = model['hidden']
        if type(hidden) is not int or not 1 <= hidden <= 64:
            raise ValueError('invalid demand model hidden size')
        self.first = self._matrix(model['first'], hidden, len(FEATURES) + 1)
        self.last = self._matrix(model['last'], 2, hidden + 1)
        self.elasticity = model.get('elasticity')
        self.shrink = model.get('shrink')
        if (not finite(self.elasticity) or not -5 <= self.elasticity <= 0
                or not finite(self.shrink) or not 0 < self.shrink <= 100):
            raise ValueError('invalid demand model elasticity/shrink')

    @staticmethod
    def _matrix(rows, height, width):
        if (not isinstance(rows, list) or len(rows) != height
                or any(not isinstance(row, list) or len(row) != width
                       or any(not finite(v) for v in row) for row in rows)):
            raise ValueError('invalid demand model matrix')
        return rows

    @staticmethod
    def _linear(layer, inputs):
        return sum(w * x for w, x in zip(layer[1:], inputs)) + layer[0]

    def inputs(self, row):
        """Standardized features, NaN -> 0 (train-time mean)."""
        x = []
        for v, (kind, mean, std) in zip(row, self.stats):
            if v is None or not finite(v):
                x.append(0.)
                continue
            t = math.log1p(max(v, 0.)) if kind == 'log1p' else float(v)
            x.append((t - mean) / std if t == t else 0.)
        return x

    def infer(self, scope, row):
        """{'vel','veln','demand'} or None — None keeps heuristic vel."""
        if scope != self.scope or row is None \
                or len(row) != len(FEATURES):
            return None
        x = self.inputs(row)
        h = [max(0., self._linear(layer, x)) for layer in self.first]
        u_hat = self._linear(self.last[0], h)   # log1p units over k days
        p_hat = self._linear(self.last[1], h)   # log1p realized price
        if not all(finite(v) for v in (u_hat, p_hat)):
            return None
        pool_daily = math.expm1(min(u_hat, 20.)) / self.k
        if not finite(pool_daily) or pool_daily < 0:
            return None
        n7, u7 = row[EVENTS_IDX], row[UNITS_IDX]
        mb = row[MB_IDX]
        if finite(n7) and finite(u7):
            emp_daily = u7 / 7.
            total = n7 + self.shrink
            vel = (n7 * emp_daily + self.shrink * pool_daily) / total
            veln = total
        else:
            vel, veln = pool_daily, self.shrink
        if not finite(vel) or vel < 0:
            return None
        # expm1 overflows past ~710 — p_hat is an unbounded linear
        # head on possibly-degenerate weights; clamp like u_hat's
        # rather than let a corrupt artifact crash the emit
        ref = mb if finite(mb) and mb > 0 else (
            math.expm1(min(p_hat, 30.)) if finite(p_hat) else None)
        if ref is None or not finite(ref) or ref <= 0:
            return None
        return {'vel': round(vel, 4), 'veln': round(veln, 2),
                'demand': {'u': round(vel, 4), 'e': self.elasticity,
                           'p': max(1, round(ref))}}
