"""Replay next-snapshot value estimation on a purged chronological tail."""
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import heapq
import math
import os

import goblin_brain as gb
from ml import dataset
from value_model import (CALIBRATION_STEP, CALIBRATION_WINDOW, CONFORMAL_RANK,
                         FEATURES, GAP_FEATURE, MAX_SCORES, MIN_SCORES,
                         Predictor,
                         accepts_interval, calibration_time, conformal_offsets,
                         feature_row, finite, observed_prior, residuals)


@dataclass(frozen=True)
class Example:
    at: int
    label_at: int
    target: int
    heuristic: int
    row: tuple | None
    anchor: int | None = None


HORIZONS = ('<1h', '1–6h', '6–24h', '>24h')


def horizon(seconds):
    if seconds < 3600:
        return HORIZONS[0]
    if seconds < 6 * 3600:
        return HORIZONS[1]
    return HORIZONS[2] if seconds <= 24 * 3600 else HORIZONS[3]


@dataclass
class Tally:
    n: int = 0
    predicted: int = 0
    model_error: int = 0
    base_error: int = 0
    covered: int = 0
    changed: int = 0
    changed_covered: int = 0
    below: int = 0
    above: int = 0
    above_unchanged: int = 0
    above_p90_lt_mb: int = 0
    p90_lt_mb: int = 0
    boundary_ties: int = 0
    ood: int = 0
    gap_ood: int = 0

    def add(self, e, q, offsets, gap_ood=False):
        self.n += 1
        self.base_error += abs(e.target - e.heuristic)
        self.model_error += abs(e.target - (q['p50'] if q else e.heuristic))
        if e.row is not None and offsets is None:
            self.ood += 1
        self.gap_ood += gap_ood
        if q is None:
            return
        self.predicted += 1
        mb = e.row[0]
        below = e.target < q['p10']
        above = e.target > q['p90']
        self.covered += q['p10'] <= e.target <= q['p90']
        if e.target != mb:
            # informative mass: persistence labels (target == current
            # ask) are covered by any interval containing mb — the
            # emit always includes it, so they can't measure honesty
            self.changed += 1
            self.changed_covered += q['p10'] <= e.target <= q['p90']
        self.below += below
        self.above += above
        self.above_unchanged += above and e.target == mb
        self.above_p90_lt_mb += above and q['p90'] < mb
        self.p90_lt_mb += q['p90'] < mb
        self.boundary_ties += e.target == q['p10'] or e.target == q['p90']

    def metrics(self):
        coverage = self.covered / self.predicted if self.predicted else 0.0
        changed_cov = (self.changed_covered / self.changed
                       if self.changed else 0.0)
        return {'n': self.n, 'predicted': self.predicted, 'covered': self.covered,
                'changed': self.changed, 'changed_coverage': changed_cov,
                'p50_mae': self.model_error / self.n if self.n else None,
                'heuristic_mae': self.base_error / self.n if self.n else None,
                'coverage': coverage,
                'coverage_all': self.covered / self.n if self.n else 0.0,
                'below_p10': self.below, 'above_p90': self.above,
                'above_unchanged': self.above_unchanged,
                'above_p90_lt_mb': self.above_p90_lt_mb,
                'p90_lt_mb': self.p90_lt_mb, 'boundary_ties': self.boundary_ties,
                'ood': self.ood, 'gap_ood': self.gap_ood,
                'accepted': bool(self.n and self.model_error <= self.base_error
                                 and 0.75 <= changed_cov <= 0.85)}


def tsm_snapshot(data_dir, scope):
    path = os.path.join(data_dir, 'AppData.lua')
    if os.path.isfile(path):
        realms, _, realm_at, region_at = gb.tsm_items(gb.read_chunks(path))
        if len(realms) == 1:
            realm, items = next(iter(realms.items()))
            if realm.rsplit('-', 1)[-1] == scope.rsplit('-', 1)[-1]:
                return items, realm_at, region_at
    return {}, 0, 0


def examples(inputs, scope, tsm=None):
    """Use only full-resolution records: daily medians are not next asks."""
    priors, realm_at, region_at = tsm or ({}, 0, 0)
    prior_at = max(realm_at, region_at)
    drops = {int(i): v for i, v in inputs['drops'].items()}
    vendor_inf = inputs['vendor_inf']
    for iid, series in inputs['hist'].get(scope, {}).items():
        series = sorted((r for r in series if r and finite(r[0]) and r[0] > 0),
                        key=lambda r: r[0])
        times = [r[0] for r in series]
        prior = priors.get(gb._iid_key(iid), {})
        for j, (r, nxt) in enumerate(zip(series, series[1:])):
            at, label_at = r[0], nxt[0]
            if (label_at <= at or len(nxt) < 2 or not finite(nxt[1])
                    or nxt[1] <= 0):
                continue
            lo = bisect_right(times, at - gb.HIST_KEEP, 0, j + 1)
            known = series[lo:j + 1]
            baseline = gb._market_value(
                [(x[0], x[1]) for x in known
                 if len(x) > 1 and finite(x[1]) and x[1] > 0], at)
            if baseline is None:
                continue
            row = feature_row(known, at, iid, vendor_inf, drops,
                              observed_prior(prior, prior_at, at))
            anchor_prior = observed_prior(prior, realm_at, at)
            anchor = anchor_prior.get('mkt') or anchor_prior.get('hist')
            yield Example(at, label_at, nxt[1], baseline, row, anchor)


def split(rows):
    start = min((e.at for e in rows), default=0)
    end = max((e.label_at for e in rows), default=0)
    cut = start + math.ceil((end - start) * 0.75)
    train = [e for e in rows if e.label_at < cut]
    test = [e for e in rows if e.at >= cut]
    return train, test, cut, end


def calibration_split(rows, cut):
    """Reserve the last quarter of the pre-tail timeline for calibration."""
    start = min(e.at for e in rows)
    validation_start = start + math.ceil((cut - start) * 0.75)
    fit = [e for e in rows if e.label_at < validation_start]
    validation = [e for e in rows
                  if validation_start <= e.at <= e.label_at < cut]
    return fit, validation, validation_start


def evaluate(weights, scope, replay, cut, cal_start):
    predictor = Predictor(weights)
    gap_index = FEATURES.index(GAP_FEATURE)
    _, _, gap_min, gap_max = predictor.stats[predictor.names.index(GAP_FEATURE)]
    pending, resolved = [], deque(maxlen=predictor.max_scores)
    seed = None
    seed_time = calibration_time(cut)
    asof = calibration = None
    total = Tally()
    horizons = {key: Tally() for key in HORIZONS}
    days = defaultdict(Tally)

    def advance(t):
        while pending and pending[0][0] < t:
            label_at, _, price, offsets, target = heapq.heappop(pending)
            if target != price:
                resolved.append((label_at, residuals(price, offsets, target)))
        # the emit's contract: most-recent-K residuals, never older
        # than its widest lookback (4x the base window) — a deeper
        # gap means abstention live, and the gate must see it too
        while resolved and resolved[0][0] < t - 4 * predictor.window:
            resolved.popleft()
        scores = [score for _, score in resolved]
        # and when the trailing day is dense the emit uses only it —
        # the wide window is a starvation fallback, not the pool
        dense = sum(1 for label_at, _ in resolved
                    if label_at >= t - predictor.window)
        if dense >= predictor.min_scores:
            scores = [score for label_at, score in resolved
                      if label_at >= t - predictor.window]
        return conformal_offsets(scores[-predictor.max_scores:],
                                 predictor.rank)

    for seq, e in enumerate(sorted(replay, key=lambda e: e.at)):
        if e.at < cal_start:
            continue
        if e.at >= cut and seed is None:
            initial = calibration if asof == seed_time else advance(seed_time)
            if initial is None:
                raise ValueError('not enough resolved pre-tail labels for calibration')
            seed = {'start': cal_start, 'as_of': seed_time, 'offsets': list(initial)}
        bucket = calibration_time(e.at)
        if bucket != asof:
            calibration = advance(bucket)
            asof = bucket
        offsets = predictor.log_quantiles(scope, e.row)
        if e.at >= cut:
            local = calibration
            if local is None and asof - seed_time < predictor.window:
                local = seed['offsets']
            q = (predictor.prices(e.row[0], offsets, local)
                 if offsets is not None and local is not None else None)
            if not accepts_interval(q, e.anchor):
                q = None
            gap_ood = e.row is not None and not gap_min <= e.row[1][gap_index] <= gap_max
            total.add(e, q, offsets, gap_ood)
            horizons[horizon(e.label_at - e.at)].add(e, q, offsets, gap_ood)
            days[e.at // 86400].add(e, q, offsets, gap_ood)
        if offsets is not None:
            heapq.heappush(pending, (e.label_at, seq, e.row[0], offsets, e.target))

    return dict(total.metrics(), horizons={k: v.metrics() for k, v in horizons.items()},
                days={datetime.fromtimestamp(k * 86400, timezone.utc).date().isoformat():
                      v.metrics() for k, v in days.items()}), seed


def report(metrics, path):
    def utc(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')

    m = metrics
    status = 'PASS' if m['accepted'] else 'FAIL'

    def breakdown(groups):
        lines = []
        for key, v in groups.items():
            if v['n']:
                coverage = f"{v['coverage']:.2%}" if v['predicted'] else 'n/a'
                lines.append(
                    f"| {key} | {v['n']:,} | {v['predicted']:,} | {v['gap_ood']:,} | "
                    f"{v['p50_mae']:,.2f} | {v['heuristic_mae']:,.2f} | "
                    f"{coverage} | {v['coverage_all']:.2%} |")
        return '\n'.join(lines)

    body = f"""# M.B value-model backtest

Scope: `{m['scope']}`. Device: `{m['device']}`. Gate: **{status}**.

Held-out tail: {utc(m['cut'])} through {utc(m['end'])} (last ~25% of elapsed
time). Fit rows: {m['train_n']:,}; fit labels precede the calibration window.

Calibration begins {utc(m['calibration']['start'])}. Pre-tail seed as of
{utc(m['calibration']['as_of'])}: lower {m['calibration']['offsets'][0]:+.6f},
upper {m['calibration']['offsets'][1]:+.6f} (signed log-price adjustments).
No tail labels enter the fit or exported seed. During replay, each side
uses a {m['conformal']['rank']:.0%} conformal order statistic on the most recent
{m['conformal']['max']} residuals from labels resolved strictly before the hour —
time-bounded to the trailing {m['conformal']['window'] // 3600}h when dense,
count-bounded across snapshot gaps.
The interval includes the current ask and the predicted median; residuals
account for those bounds. The point estimator stays frozen.

The watcher refreshes the same {CALIBRATION_STEP // 60}-minute calibration
on its first book emit in each UTC hour, from locally retained full-resolution
history for the trained scope. It caches the offsets in memory and reconstructs
them after restart. Late snapshots can contribute only once present locally.
TSM priors newer than a historical feature row are ignored. If there are too
few in-support labels, it uses the exported pre-tail seed for at most one
calibration window after the seed time, then falls back to heuristic pricing.

| Holdout n | Model predictions | p50 MAE (copper) | Heuristic MAE (copper) | p10–p90 coverage |
| ---: | ---: | ---: | ---: | ---: |
| {m['n']:,} | {m['predicted']:,} | {m['p50_mae']:,.2f} | {m['heuristic_mae']:,.2f} | {m['coverage']:.2%} |

Coverage is measured on emitted intervals ({m['below_p10']:,} below p10;
{m['above_p90']:,} above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and **changed-label coverage** within 75–85% (80%
nominal): labels equal to the current ask are covered by construction
(the emit always includes it) and can't measure calibration — on this
market they are ~70% of mass. Changed-label coverage here:
**{m['changed_coverage']:.2%}** over {m['changed']:,} labels that moved.

Counting each fallback as a miss, overall coverage is **{m['coverage_all']:.2%}**.
Intervals were scored inclusively; {m['boundary_ties']:,} labels exactly tied
an endpoint. Of the above-p90 misses, {m['above_unchanged']:,} had unchanged
min-buyout and {m['above_p90_lt_mb']:,} had p90 below the current ask.

The cadence feature is the log of one plus the seconds since the item's
previous valid snapshot within seven days (zero if none). The realized next
gap is used only to group the evaluation, never as a model input.

| Realized label horizon | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{breakdown(m['horizons'])}

| Prediction date (UTC) | Rows | Intervals | Prior gap outside fit range | p50 MAE | Heuristic MAE | Emitted coverage | Coverage counting fallbacks as misses |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{breakdown(m['days'])}

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. Priors come only from a raw TSM AppData snapshot
known by the feature time and are selected only with sufficient training
coverage. Exported features:
{', '.join(m['features'])}.
"""
    tmp = os.fspath(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(body)
    if not gb._atomic_replace(tmp, path):
        raise OSError(f'could not replace {path}')
    return body


def run(data_dir, model, device, report_path, backend='torch',
        hyper=None):
    inputs = dataset.load_inputs(data_dir)
    scope = dataset.pick_scope({'hist': inputs['hist']})
    rows = list(examples(inputs, scope, tsm_snapshot(data_dir, scope))) if scope else []
    train, test, cut, end = split(rows)
    if not train or not test:
        raise ValueError('value training requires labeled observations on both '
                         'sides of the timeline cutoff')
    fit, validation, cal_start = calibration_split(train, cut)
    if not fit or not validation:
        raise ValueError('value training requires a separate pre-tail calibration window')
    weights = model.fit(fit, scope, device, backend=backend, hyper=hyper)
    metrics, seed = evaluate(weights, scope, rows, cut, cal_start)
    weights['calibration'] = seed
    conformal = weights.get('conformal') or {}
    metrics = dict(metrics, scope=scope, cut=cut, calibration=seed,
                   end=end, train_n=len(fit), device=device,
                   features=weights['features'],
                   conformal={'rank': conformal.get('rank', CONFORMAL_RANK),
                              'max': conformal.get('max', MAX_SCORES),
                              'window': conformal.get('window',
                                                      CALIBRATION_WINDOW)})
    return weights, metrics, report(metrics, report_path)
