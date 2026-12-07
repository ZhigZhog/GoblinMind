"""Replay next-snapshot value estimation on a purged chronological tail."""
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os

import goblin_brain as gb
from ml import dataset
from value_model import DAY, Predictor, feature_row, finite


@dataclass(frozen=True)
class Example:
    at: int
    label_at: int
    target: int
    heuristic: int
    row: tuple | None


def examples(inputs, scope):
    """Use only full-resolution records: daily medians are not next asks."""
    priors = inputs['priors'].get(scope, {})
    prior_t = (inputs.get('priors_t') or {}).get(scope)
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
                              prior if prior_t and prior_t <= at else {})
            yield Example(at, label_at, nxt[1], baseline, row)


def split(rows):
    start = min((e.at for e in rows), default=0)
    end = max((e.label_at for e in rows), default=0)
    cut = start + math.ceil((end - start) * 0.75)
    train = [e for e in rows if e.label_at < cut]
    test = [e for e in rows if e.at >= cut]
    return train, test, cut, end


def evaluate(weights, scope, test):
    predictor = Predictor(weights)
    model_error = base_error = covered = predicted = 0
    below = above = 0
    for e in test:
        q = predictor.infer(scope, e.row)
        base_error += abs(e.target - e.heuristic)
        model_error += abs(e.target - (q['p50'] if q else e.heuristic))
        if q:
            predicted += 1
            covered += q['p10'] <= e.target <= q['p90']
            below += e.target < q['p10']
            above += e.target > q['p90']
    n = len(test)
    coverage = covered / predicted if predicted else 0.0
    return {'n': n, 'predicted': predicted,
            'p50_mae': model_error / n if n else None,
            'heuristic_mae': base_error / n if n else None,
            'coverage': coverage, 'below_p10': below, 'above_p90': above,
            'accepted': bool(n and model_error <= base_error
                             and 0.75 <= coverage <= 0.85)}


def report(metrics, path):
    def utc(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')

    m = metrics
    status = 'PASS' if m['accepted'] else 'FAIL'
    body = f"""# M.B value-model backtest

Scope: `{m['scope']}`. Device: `{m['device']}`. Gate: **{status}**.

Held-out tail: {utc(m['cut'])} through {utc(m['end'])} (last ~25% of elapsed
time); training rows: {m['train_n']:,}. Training labels at or after the
cutoff and test features before it are excluded.

| Holdout n | Model predictions | p50 MAE (copper) | Heuristic MAE (copper) | p10–p90 coverage |
| ---: | ---: | ---: | ---: | ---: |
| {m['n']:,} | {m['predicted']:,} | {m['p50_mae']:,.2f} | {m['heuristic_mae']:,.2f} | {m['coverage']:.2%} |

Coverage is measured on emitted intervals ({m['below_p10']:,} below p10;
{m['above_p90']:,} above p90). Both MAEs use all held-out rows, including
heuristic fallback when inference abstains. Acceptance requires p50 MAE at
most the heuristic's and coverage within 75–85% (80% nominal).

The label is the next observed min-buyout, not an actual sale or a
fixed-horizon forecast. TSM priors must predate the feature row and are
selected only with sufficient training coverage. Exported features:
{', '.join(m['features'])}.
"""
    tmp = os.fspath(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(body)
    if not gb._atomic_replace(tmp, path):
        raise OSError(f'could not replace {path}')
    return body


def run(data_dir, model, device, report_path):
    inputs = dataset.load_inputs(data_dir)
    scope = dataset.pick_scope({'hist': inputs['hist']})
    train, test, cut, end = split(list(examples(inputs, scope)))
    if not train or not test:
        raise ValueError('value training requires labeled observations on both '
                         'sides of the timeline cutoff')
    weights = model.fit(train, scope, device)
    metrics = dict(evaluate(weights, scope, test), scope=scope, cut=cut,
                   end=end, train_n=len(train), device=device,
                   features=weights['features'])
    return weights, metrics, report(metrics, report_path)
