"""Hyperparameter/config sweep for the value model (M.B tuning).

    python brain/goblin_brain.py ml-sweep --data <bundle dir> [options]

Builds the chronological examples ONCE, then fits and evaluates one
cell per grid point with the same backtest.evaluate the acceptance
gate uses — swept numbers are directly comparable to report.md's.

Grid axes (comma lists, repeatable):
    --hidden 8,16,32        hidden width (one layer — the artifact
                            contract is two matrices)
    --lr 1e-3,2e-3,4e-3
    --taus default|dense|edges
    --rank 0.90,0.925,0.95  conformal order-statistic rank
    --max-scores 1000,2000  residual pool cap
    --drop NAME             feature-ablation probe (repeatable):
                            book1d book3d book7d gap statics priors

Every cell is scored on the held-out tail; `contract` marks whether
value_model.Predictor accepts the weights (ablations dropping
non-optional features score net-only via npnet — research rows, not
shippable artifacts). Writes --out (default: reports dir's
sweep.md — vault Projects/GoblinMind/ml/ when mounted) and a
proofs ledger line.
"""
import argparse
import itertools
import math
import os
import sys
import time

BRAIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BRAIN not in sys.path:
    sys.path.insert(0, BRAIN)

from ml import backtest, dataset, export, models, provenance  # noqa: E402
from value_model import FEATURES, GAP_FEATURE, Predictor  # noqa: E402

TAU_SETS = {
    'default': (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95),
    'dense': (0.02, 0.05, 0.1, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 0.95, 0.98),
    'edges': (0.05, 0.15, 0.5, 0.85, 0.95),
}

_BOOK = ('mb_ratio', 'sup_median', 'snapshots', 'price_changes',
         'mean_abs_return')
FAMILIES = {'book1d': {f + '_1d' for f in _BOOK},
            'book3d': {f + '_3d' for f in _BOOK},
            'book7d': {f + '_7d' for f in _BOOK},
            'gap': {GAP_FEATURE},
            'statics': {'log_mb', 'log_sup', 'vendor_inf',
                        'log_drop_sources'},
            'priors': {'hist_ratio', 'rmkt_ratio'}}


def _csv(text, cast):
    return [cast(x) for x in text.split(',') if x != '']


def cells(a):
    """The grid as (label, hyper) pairs — one entry per combination,
    or a single ablation row per --drop family."""
    hidden = a.hidden or [16]
    lrs = a.lr or [0.002]
    taus = a.taus or ['default']
    ranks = a.rank or [None]
    maxs = a.max_scores or [None]
    if a.drop:
        for fam in a.drop:
            names = FAMILIES.get(fam)
            if names is None:
                raise ValueError('unknown family %s (have: %s)'
                                 % (fam, ', '.join(sorted(FAMILIES))))
            yield ('drop:%s' % fam,
                   {'hidden': hidden[0], 'lr': lrs[0],
                    'taus': TAU_SETS[taus[0]], 'drop': sorted(names)})
        return
    for h, lr, ts, rk, ms in itertools.product(
            hidden, lrs, taus, ranks, maxs):
        hyper = {'hidden': h, 'lr': lr, 'taus': TAU_SETS[ts]}
        if rk is not None or ms is not None:
            hyper['conformal'] = {k: v for k, v in
                                  (('rank', rk), ('max', ms)) if v is not None}
        yield ('h%s lr%g %s r%s k%s' % (h, lr, ts, rk or 'def',
                                        ms or 'def'), hyper)


def run(a, log=print):
    from ml import npnet

    inputs = dataset.load_inputs(a.data)
    scope = dataset.pick_scope({'hist': inputs['hist']})
    if not scope:
        raise ValueError('no scope in bundle')
    rows = list(backtest.examples(inputs, scope,
                                  backtest.tsm_snapshot(a.data, scope)))
    train, test, cut, end = backtest.split(rows)
    fit_rows, _, cal_start = backtest.calibration_split(train, cut)
    log('%d examples, %d fit, %d held out (scope %s)'
        % (len(rows), len(fit_rows), len(test), scope))
    results = []
    for label, hyper in cells(a):
        t0 = time.time()
        try:
            weights = models.ValueModel().fit(
                fit_rows, scope, backend=a.backend, hyper=hyper)
        except ValueError as e:
            log('%-36s FAIL %s' % (label, e))
            results.append({'label': label, 'error': str(e)})
            continue
        contract = True
        try:
            Predictor(weights)
        except ValueError:
            contract = False
        if contract:
            metrics, _ = backtest.evaluate(weights, scope, rows, cut,
                                           cal_start)
            entry = {'label': label, 'contract': True,
                     'p50_mae': metrics['p50_mae'],
                     'heuristic_mae': metrics['heuristic_mae'],
                     'coverage': metrics['coverage'],
                     'changed_coverage': metrics['changed_coverage'],
                     'accepted': metrics['accepted'],
                     'seconds': round(time.time() - t0, 1)}
        else:
            # research-only cell — score the raw net without the
            # artifact contract or conformal layer
            errs, cov, moved, n_moved = [], 0, 0, 0
            for e in test:
                if e.row is None:
                    continue
                off = npnet.infer_offsets(weights, e.row[1])
                if off is None:
                    errs.append(abs(e.target - e.heuristic))
                    continue
                p50 = e.row[0] * math.exp(off[1])
                errs.append(abs(e.target - p50))
                cov += off[0] <= math.log(e.target / e.row[0]) <= off[2]
                if e.target != e.row[0]:
                    moved += 1
                    n_moved += off[0] <= math.log(e.target / e.row[0]) \
                        <= off[2]
            n = len(errs)
            entry = {'label': label, 'contract': False,
                     'p50_mae': sum(errs) / n if n else None,
                     'coverage': cov / n if n else None,
                     'changed_coverage': n_moved / moved if moved else None,
                     'accepted': None, 'seconds': round(time.time() - t0, 1)}
        results.append(entry)
        log('%-36s p50 %s cov %s chg %s%s (%.0fs)'
            % (label,
               '%.0f' % entry['p50_mae'] if entry.get('p50_mae') else 'n/a',
               '%.3f' % entry['coverage'] if entry.get('coverage') else 'n/a',
               ('%.3f' % entry['changed_coverage']
                if entry.get('changed_coverage') is not None else 'n/a'),
               '' if entry.get('contract', True) else ' (non-contract)',
               entry.get('seconds', 0)))
    return results


def report(results, path):
    lines = ['# Value-model sweep', '',
             '| cell | contract | p50 MAE | heuristic MAE | coverage '
             '| changed coverage | gate | s |',
             '| --- | :-: | ---: | ---: | ---: | ---: | :-: | ---: |']
    for r in sorted(results, key=lambda r: (r.get('p50_mae') is None,
                                            r.get('p50_mae') or 0)):
        lines.append('| %s | %s | %s | %s | %s | %s | %s | %.1f |' % (
            r['label'],
            'yes' if r.get('contract', True) else 'NO',
            '%.0f' % r['p50_mae'] if r.get('p50_mae') else 'n/a',
            '%.0f' % r['heuristic_mae'] if r.get('heuristic_mae') else 'n/a',
            (format(r['coverage'], '.2%')
             if r.get('coverage') is not None else 'n/a'),
            (format(r['changed_coverage'], '.2%')
             if r.get('changed_coverage') is not None else 'n/a'),
            ('PASS' if r['accepted'] else 'FAIL')
            if r.get('accepted') is not None else '—',
            r.get('seconds', 0)))
    body = '\n'.join(lines) + '\n'
    tmp = os.fspath(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(body)
    os.replace(tmp, path)
    return body


def main(argv=None):
    ap = argparse.ArgumentParser(prog='goblin_brain.py ml-sweep',
                                 description=__doc__.splitlines()[0])
    ap.add_argument('--data', required=True, help='raw bundle dir')
    ap.add_argument('--backend', choices=('torch', 'numpy'),
                    default='numpy')
    ap.add_argument('--hidden', type=lambda s: _csv(s, int),
                    help='comma list of hidden widths')
    ap.add_argument('--lr', type=lambda s: _csv(s, float),
                    help='comma list of learning rates')
    ap.add_argument('--taus', type=lambda s: _csv(s, str),
                    help='comma list of tau sets: %s'
                         % ' '.join(sorted(TAU_SETS)))
    ap.add_argument('--rank', type=lambda s: _csv(s, float),
                    help='comma list of conformal ranks')
    ap.add_argument('--max-scores', type=lambda s: _csv(s, int),
                    help='comma list of residual pool caps')
    ap.add_argument('--drop', action='append',
                    help='ablate this feature family: %s'
                         % ' '.join(sorted(FAMILIES)))
    ap.add_argument('--out', default=os.path.join(
        provenance.reports_dir(), 'sweep.md'))
    a = ap.parse_args(argv)
    try:
        results = run(a)
        body = report(results, a.out)
        t = int(time.time())
        # a.out is overwritten each run — the ledger points at an
        # immutable copy so earlier entries keep their own cells
        snap = provenance.snapshot(a.out, t, text=body)
        provenance.record({'t': t, 'kind': 'sweep',
                           'codename': export.CODENAME,
                           'code_rev': provenance.code_rev()[0],
                           'cells': len(results), 'out': snap or a.out,
                           'best': min(
                               (r for r in results
                                if r.get('p50_mae')),
                               key=lambda r: r['p50_mae'],
                               default=None)})
        print('wrote %s' % a.out)
    except (ValueError, OSError) as e:
        ap.exit(1, f'{e}\n')


if __name__ == '__main__':
    main()
