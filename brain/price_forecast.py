"""Local next-day asking-price forecast from the auction book."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import math

VERSION = 1
DAY = 86400
TARGET_SLACK = 6 * 3600
LOOKBACK = 7 * DAY
MIN_POINTS = 4
MIN_TRAIN = 60
MIN_VALID = 20
FOLDS = 3
RIDGE = 0.01


@dataclass(frozen=True)
class Example:
    t: int
    target_t: int
    x: tuple
    price: int
    market: int
    target: int

    @property
    def change(self):
        return math.log(self.target / self.price)


@dataclass(frozen=True)
class Backtest:
    cases: list
    folds: int
    model_mae: float
    persistence_mae: float
    market_mae: float

    @property
    def accepted(self):
        return (self.folds == FOLDS and len(self.cases) >= MIN_VALID
                and self.model_mae < min(self.persistence_mae, self.market_mae))


def _points(samples, now):
    points = {}
    for row in samples:
        if len(row) < 2:
            continue
        t, price = row[:2]
        if (type(t) is int and 0 < t <= now and t >= now - 14 * DAY
                and type(price) is int and price > 0):
            points[t] = row
    return [points[t] for t in sorted(points)]


def _features(points, times, i, market_value):
    t, price = points[i][:2]
    left = bisect_left(times, t - LOOKBACK, 0, i)
    prev = bisect_right(times, t - DAY, left, i) - 1
    if (i - left + 1 < MIN_POINTS or t - times[left] < 2 * DAY
            or prev < left or t - times[prev] > 2 * DAY):
        return None
    window = points[:i + 1]
    market = market_value([(row[0], row[1]) for row in window], t)
    if not market:
        return None
    supply, lots = (list(points[i][2:4]) + [0, 0])[:2]
    return ((1.0, math.log(price / market),
             math.log(price / points[prev][1]),
             math.log1p(max(0, supply or 0)), math.log1p(max(0, lots or 0))),
            market)


def examples_and_current(history, now, market_value):
    examples, current = [], {}
    for item, samples in history.items():
        points = _points(samples, now)
        if len(points) < MIN_POINTS:
            continue
        times = [row[0] for row in points]
        # Thin frequent scans to the last origin per UTC day, regardless
        # of the label, so an hourly scanner does not dominate the fit.
        for i, t in enumerate(times[:-1]):
            if t // DAY == times[i + 1] // DAY:
                continue
            j = bisect_left(times, t + DAY, i + 1)
            if j == len(times) or times[j] > t + DAY + TARGET_SLACK:
                continue
            features = _features(points, times, i, market_value)
            if features:
                x, market = features
                examples.append(Example(t, times[j], x, points[i][1],
                                        market, points[j][1]))
        if now - times[-1] < DAY:
            features = _features(points, times, len(times) - 1, market_value)
            if features:
                current[item] = (times[-1], points[-1][1], features[0])
    return examples, current


def fit(examples):
    """Solve the ridge normal equations by Cholesky (intercept unpenalized)."""
    n = len(examples[0].x)
    gram = [[0.0] * n for _ in range(n)]
    rhs = [0.0] * n
    for example in examples:
        y = example.change
        for i, xi in enumerate(example.x):
            rhs[i] += xi * y
            for j in range(i + 1):
                gram[i][j] += xi * example.x[j]
    for i in range(1, n):
        gram[i][i] += RIDGE * len(examples)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            value = gram[i][j] - sum(lower[i][k] * lower[j][k]
                                     for k in range(j))
            lower[i][j] = math.sqrt(value) if i == j else value / lower[j][j]
    forward = [0.0] * n
    for i in range(n):
        forward[i] = (rhs[i] - sum(lower[i][j] * forward[j]
                                   for j in range(i))) / lower[i][i]
    coef = [0.0] * n
    for i in reversed(range(n)):
        coef[i] = (forward[i] - sum(lower[j][i] * coef[j]
                                     for j in range(i + 1, n))) / lower[i][i]
    return coef


def predict(coef, price, x):
    change = sum(w * v for w, v in zip(coef, x))
    return max(1, round(price * math.exp(change)))


def backtest(examples, now):
    # Only complete UTC origin days count; their entire target window
    # must have elapsed. Train each fold on labels known at its start.
    stop = (now - DAY - TARGET_SLACK) // DAY * DAY
    cases, folds = [], 0
    for start in range(stop - FOLDS * DAY, stop, DAY):
        train = [e for e in examples if e.target_t < start]
        valid = [e for e in examples if start <= e.t < start + DAY]
        if len(train) < MIN_TRAIN or not valid:
            continue
        coef = fit(train)
        cases.extend((e, predict(coef, e.price, e.x)) for e in valid)
        folds += 1
    if not cases:
        return Backtest(cases, folds, math.inf, math.inf, math.inf)

    def mae(prices):
        return sum(abs(math.log(p / e.target))
                   for (e, _), p in zip(cases, prices)) / len(cases)

    return Backtest(cases, folds, mae(p for _, p in cases),
                    mae(e.price for e, _ in cases),
                    mae(e.market for e, _ in cases))


def forecast(history, now, market_value):
    examples, current = examples_and_current(history, now, market_value)
    validation = backtest(examples, now) if current else None
    if not validation or not validation.accepted:
        return {}, None
    coef = fit(examples)
    forecasts = {iid: (predict(coef, price, x), t + DAY)
                 for iid, (t, price, x) in current.items()}
    return forecasts, {
        'version': VERSION,
        'horizon': DAY,
        'train': len(examples),
        'heldOut': len(validation.cases),
        'folds': validation.folds,
        'items': len(forecasts),
    }
