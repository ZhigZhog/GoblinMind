"""Value-model feature contract and frozen, stdlib-only inference."""
from bisect import bisect_left, bisect_right
import math
from statistics import median

DAY = 86400
MAX_MODEL_AGE = 90 * DAY
MAX_BOOK_AGE = DAY
MAX_LOG_OFFSET = math.log(25)
MAX_INTERVAL_SHRINK = -2 * MAX_LOG_OFFSET
CALIBRATION_WINDOW = DAY
CALIBRATION_STEP = 3600
WINDOWS = (1, 3, 7)
GAP_FEATURE = 'log_previous_gap'
FEATURES = ('log_mb', 'log_sup', 'vendor_inf', 'log_drop_sources', GAP_FEATURE) + tuple(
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


def calibration_time(now):
    return int(now) // CALIBRATION_STEP * CALIBRATION_STEP


def observed_prior(prior, observed_at, at):
    return prior if observed_at and 0 < observed_at <= at else {}


def accepts_interval(quantiles, anchor):
    return bool(quantiles and (not anchor or anchor / 25 <= quantiles['p10']
                               <= quantiles['p90'] <= anchor * 25))


def residuals(price, offsets, target):
    log_target = math.log(target / price)
    lo, mid, hi = offsets
    # The emitted interval always includes both persistence and the median.
    lower = MAX_INTERVAL_SHRINK if log_target >= min(0., mid) else lo - log_target
    upper = MAX_INTERVAL_SHRINK if log_target <= max(0., mid) else log_target - hi
    return lower, upper


CONFORMAL_RANK = 0.925
MIN_SCORES = 200        # below this, the residual lookback widens once
MAX_SCORES = 2000       # conformal uses the most recent K residuals


def conformal_offsets(scores, rank=CONFORMAL_RANK):
    """Signed one-sided order statistic for each endpoint — the rank
    is the per-side coverage target on the changed-label window."""
    lo, hi = [], []
    for lower, upper in scores:
        lo.append(lower)
        hi.append(upper)
    i = int(rank * (len(lo) + 1))
    if i < 1 or i > len(lo):
        return None
    return sorted(lo)[i - 1], sorted(hi)[i - 1]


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
    previous_gap = next((ts - r[0] for r in reversed(usable[:-1])
                         if r[0] < ts and observation(r)), 0)
    row = [log_mb, math.log1p(sup), float(base in vendor_inf),
           math.log1p(len(drops.get(base, ()))), math.log1p(previous_gap)]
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
        taus = model.get('taus')
        if (not isinstance(taus, list) or not 3 <= len(taus) <= 15
                or not all(finite(t) and 0 < t < 1 for t in taus)
                or list(taus) != sorted(taus)):
            raise ValueError('invalid value model quantile grid')
        self.taus = taus
        self.first = self._matrix(model['first'], hidden, len(self.names) + 1)
        self.last = self._matrix(model['last'], 1 + len(taus), hidden + 1)
        # conformal params ride the artifact when tuned (ml-sweep);
        # absent = the documented constants
        conf = model.get('conformal') or {}
        self.rank = conf.get('rank', CONFORMAL_RANK)
        self.min_scores = conf.get('min', MIN_SCORES)
        self.max_scores = conf.get('max', MAX_SCORES)
        self.window = conf.get('window', CALIBRATION_WINDOW)
        if (not 0.5 < self.rank < 1 or self.min_scores < 1
                or self.min_scores > self.max_scores
                or self.max_scores > 50000 or self.window <= 0):
            raise ValueError('invalid conformal parameters')
        self.calibration_start = self.seed_asof = None
        self.seed_offsets = self._calibration = None
        if 'calibration' in model:
            calibration = model['calibration']
            self.calibration_start = calibration['start']
            self.seed_asof = calibration['as_of']
            self.seed_offsets = calibration['offsets']
            if (not finite(self.calibration_start) or not finite(self.seed_asof)
                    or not 0 <= self.calibration_start < self.seed_asof
                    or self.seed_asof != calibration_time(self.seed_asof)
                    or not isinstance(self.seed_offsets, list)
                    or len(self.seed_offsets) != 2
                    or not all(finite(v) for v in self.seed_offsets)):
                raise ValueError('invalid value model calibration')

    def refresh(self, now, history, vendor_inf, drops, priors, prior_at):
        """Cache one calibration snapshot per emit hour for this artifact."""
        asof = calibration_time(now)
        if self.calibration_start is None or asof < self.seed_asof:
            return None
        if self._calibration is None or self._calibration[0] != asof:
            scores = self._history_scores(asof, history, vendor_inf, drops,
                                          priors, prior_at)
            offsets = conformal_offsets(scores, self.rank)
            if offsets is None and asof - self.seed_asof < self.window:
                offsets = self.seed_offsets
            self._calibration = asof, offsets
        return self._calibration[1]

    def _history_scores(self, asof, history, vendor_inf, drops, priors, prior_at):
        """The most recent max_scores changed-label residuals before
        asof. The lookback starts at the trailing day and widens once
        when it comes back thin — a snapshot gap shouldn't starve
        conformal when older residuals exist."""
        for span in (1, 4):
            since = max(self.calibration_start, asof - span * self.window)
            scored = []
            for iid, records in history.items():
                series = sorted((r for r in records if r and finite(r[0]) and r[0] > 0),
                                key=lambda r: r[0])
                times = [r[0] for r in series]
                start = max(1, bisect_left(times, since))
                end = bisect_left(times, asof)
                key = int(iid) if iid.isdigit() else iid
                for j in range(start, end):
                    at, label_at = times[j - 1:j + 1]
                    label = series[j]
                    if (not self.calibration_start <= at < label_at
                            or len(label) < 2 or not finite(label[1]) or label[1] <= 0):
                        continue
                    i = bisect_left(times, at - 7 * DAY, 0, j)
                    row = feature_row(series[i:j], at, iid, vendor_inf, drops,
                                      observed_prior(priors.get(key, {}), prior_at, at))
                    offsets = self.log_quantiles(self.scope, row)
                    # calibrate on labels that moved — persistence labels
                    # are covered by construction (the emit includes mb)
                    # and would drown the move tail's residuals
                    if offsets is not None and label[1] != row[0]:
                        scored.append((label_at, residuals(row[0], offsets, label[1])))
            if len(scored) >= self.min_scores or span == 4:
                scored.sort(key=lambda s: s[0])
                return [r for _, r in scored[-self.max_scores:]]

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

    def _g(self, tau, gs):
        """Conditional log-offset at tau — piecewise-linear over the
        trained grid, clamped at the endpoints."""
        taus, n = self.taus, len(self.taus)
        if tau <= taus[0]:
            return gs[0]
        if tau >= taus[-1]:
            return gs[-1]
        i = bisect_right(taus, tau) - 1
        span = taus[i + 1] - taus[i]
        w = (tau - taus[i]) / span if span else 0.
        return gs[i] + w * (gs[i + 1] - gs[i])

    def _invg(self, z, gs):
        """G(z) — the move-conditional CDF at log-offset z — found by
        interpolating tau against the quantile grid, clamped to [0,1]."""
        taus, n = self.taus, len(self.taus)
        if z <= gs[0]:
            return 0.
        if z >= gs[-1]:
            return 1.
        i = bisect_right(gs, z) - 1
        span = gs[i + 1] - gs[i]
        w = (z - gs[i]) / span if span else 0.
        return taus[i] + w * (taus[i + 1] - taus[i])

    def log_quantiles(self, scope, row):
        if scope != self.scope or row is None:
            return None
        price, features = row
        if not finite(price) or price <= 0 or len(features) != len(FEATURES):
            return None
        x = self.inputs(features)
        if x is None:
            return None
        h = [max(0., self._linear(layer, x)) for layer in self.first]
        # head 0: move-logit → p_move; heads 1..n: move-conditional
        # quantile offsets over the tau grid (sorted for monotonicity)
        logit = self._linear(self.last[0], h)
        p_move = 1. / (1. + math.exp(-max(-30., min(30., logit))))
        gs = sorted(self._linear(layer, h) for layer in self.last[1:])
        if not all(finite(v) and abs(v) <= MAX_LOG_OFFSET for v in gs):
            return None
        # mixture CDF: mass (1-p_move) at the current ask plus the
        # conditional move distribution G — invert at 0.1/0.5/0.9.
        stay = 1. - p_move
        lower_tail = p_move * self._invg(0., gs)   # P(next < mb)
        upper_tail = p_move - lower_tail           # P(next > mb)
        offsets = []
        for a in (0.1, 0.5, 0.9):
            if a < lower_tail:
                off = self._g(a / p_move, gs)
            elif a < 1. - upper_tail:
                off = 0.
            else:
                off = self._g((a - stay) / p_move, gs)
            if not finite(off):
                return None
            offsets.append(max(-MAX_LOG_OFFSET, min(MAX_LOG_OFFSET, off)))
        return offsets

    def infer(self, scope, row, calibration):
        if calibration is None:
            return None
        offsets = self.log_quantiles(scope, row)
        if offsets is None:
            return None
        return self.prices(row[0], offsets, calibration)

    @staticmethod
    def prices(price, offsets, calibration):
        lo, mid, hi = offsets
        lower, upper = calibration
        lo = max(-MAX_LOG_OFFSET, min(0., mid, lo - lower))
        hi = min(MAX_LOG_OFFSET, max(0., mid, hi + upper))
        prices = [price * math.exp(v) for v in (lo, mid, hi)]
        if not all(finite(v) for v in prices):
            return None
        prices = [max(1, round(v)) for v in prices]
        return dict(zip(('p10', 'p50', 'p90'), prices))

    @staticmethod
    def _linear(layer, inputs):
        return sum(w * x for w, x in zip(layer[1:], inputs)) + layer[0]
