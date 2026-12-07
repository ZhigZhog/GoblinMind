"""Value-model feature contract and frozen, stdlib-only inference."""
import math
from statistics import median

DAY = 86400
MAX_MODEL_AGE = 90 * DAY
MAX_BOOK_AGE = DAY
WINDOWS = (1, 3, 7)
FEATURES = ('log_mb', 'log_sup', 'vendor_inf', 'log_drop_sources') + tuple(
    f'{field}_{days}d' for days in WINDOWS
    for field in ('mb_ratio', 'sup_median', 'snapshots', 'price_changes',
                  'mean_abs_return')
) + ('hist_ratio', 'rmkt_ratio')
OPTIONAL = frozenset(('hist_ratio', 'rmkt_ratio'))


def finite(v):
    return ((type(v) is int and v.bit_length() <= 53)
            or (type(v) is float and math.isfinite(v)))


def observation(row):
    return (len(row) >= 3 and all(finite(v) for v in row[:3])
            and row[0] > 0 and row[1] > 0 and row[2] >= 0)


def feature_row(records, now, item_id, vendor_inf, drops, priors, expected=None):
    """Return (observed price, feature tuple) or None if core inputs are absent."""
    usable = sorted((r for r in records if r and finite(r[0])
                     and now - 7 * DAY < r[0] <= now), key=lambda r: r[0])
    if (not usable or not observation(usable[-1])
            or vendor_inf is None or drops is None):
        return None
    ts, mb, sup = usable[-1][:3]
    if now - ts >= MAX_BOOK_AGE or (expected is not None
                                    and (ts, mb, sup) != expected):
        return None
    base = str(item_id).split(':', 1)[0].removeprefix('v')
    if not base.isdigit():
        return None
    base = int(base)
    log_mb = math.log(mb)
    row = [log_mb, math.log1p(sup), float(base in vendor_inf),
           math.log1p(len(drops.get(base, ())))]
    for days in WINDOWS:
        win = [r for r in usable if r[0] > now - days * DAY and observation(r)]
        logs = [math.log(r[1]) for r in win]
        steps = [abs(b - a) for a, b in zip(logs, logs[1:])]
        row += [math.log(median(r[1] for r in win)) - log_mb,
                math.log1p(median(r[2] for r in win)), math.log1p(len(win)),
                sum(s > 0 for s in steps) / len(steps) if steps else 0.,
                sum(steps) / len(steps) if steps else 0.]
    for key in ('hist', 'rmkt'):
        p = priors.get(key)
        row.append(math.log(p) - log_mb if finite(p) and p > 0 else None)
    return mb, row


class Predictor:
    """Validated one-hidden-layer MLP; any unsupported input returns None."""

    def __init__(self, model):
        self.scope = model['scope']
        self.names = model['features']
        if (not isinstance(self.scope, str) or not self.scope
                or not isinstance(self.names, list)
                or self.names != [f for f in FEATURES if f in self.names]
                or not set(FEATURES).difference(OPTIONAL).issubset(self.names)):
            raise ValueError('invalid value model feature contract')
        self.indices = [FEATURES.index(f) for f in self.names]
        self.stats = self._matrix(model['stats'], len(self.names), 4)
        if any(scale <= 0 or lo > hi for _, scale, lo, hi in self.stats):
            raise ValueError('invalid normalization or support')
        hidden = model['hidden']
        if type(hidden) is not int or not 1 <= hidden <= 64:
            raise ValueError('invalid value model hidden size')
        self.first = self._matrix(model['first'], hidden, len(self.names) + 1)
        self.last = self._matrix(model['last'], 3, hidden + 1)

    @staticmethod
    def _matrix(rows, height, width):
        if (not isinstance(rows, list) or len(rows) != height
                or any(not isinstance(row, list) or len(row) != width
                       or any(not finite(v) for v in row) for row in rows)):
            raise ValueError('invalid value model matrix')
        return rows

    def inputs(self, row):
        x = []
        for i, (mean, scale, lo, hi) in zip(self.indices, self.stats):
            v = row[i]
            if not finite(v) or not lo <= v <= hi:
                return None
            x.append((v - mean) / scale)
        return x

    def infer(self, scope, row):
        if scope != self.scope or row is None:
            return None
        price, features = row
        if not finite(price) or price <= 0 or len(features) != len(FEATURES):
            return None
        x = self.inputs(features)
        if x is None:
            return None
        h = [max(0., self._linear(layer, x)) for layer in self.first]
        offsets = sorted(self._linear(layer, h) for layer in self.last)
        if not all(finite(v) and abs(v) <= math.log(25) for v in offsets):
            return None
        prices = [price * math.exp(v) for v in offsets]
        if not all(finite(v) for v in prices):
            return None
        prices = [max(1, round(v)) for v in prices]
        return dict(zip(('p10', 'p50', 'p90'), prices))

    @staticmethod
    def _linear(layer, inputs):
        return sum(w * x for w, x in zip(layer[1:], inputs)) + layer[0]
