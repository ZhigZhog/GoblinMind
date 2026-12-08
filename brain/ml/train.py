"""Train the ML solver models and export ml_models.json (M.F).

    python brain/goblin_brain.py ml-train --data <dir> --out ml_models.json

--data is either a dataset directory written by dataset.py (X.npy,
Y.npy, features.json) for dry runs and demand, or a raw bundle directory
(book_history.json, optional sale/ledger data). Value training requires
the raw next-snapshot timestamps and replays the emit's feature builder.
--dry-run loads the M.A matrix and writes nothing. Torch is imported
only when a model actually fits.
"""
import argparse
import json
import os
import sys
import time

BRAIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BRAIN not in sys.path:
    sys.path.insert(0, BRAIN)

from ml import dataset, export, features as F, models  # noqa: E402


def load(data_dir, k=3):
    """(X, Y, meta) as numpy arrays from a dataset or bundle dir."""
    import numpy as np

    manifest = os.path.join(data_dir, 'features.json')
    if os.path.exists(manifest):
        with open(manifest, encoding='utf-8') as fh:
            meta = json.load(fh)
        names = [f['name'] for f in meta['features']]
        if names != F.FEATURE_NAMES:
            sys.exit('%s was built with a different feature set — rebuild '
                     'it with dataset.py' % manifest)
        keys = (np.load(os.path.join(data_dir, 'keys.npy'))
                if os.path.exists(os.path.join(data_dir, 'keys.npy'))
                else None)
        return (np.load(os.path.join(data_dir, 'X.npy')),
                np.load(os.path.join(data_dir, 'Y.npy')), meta, keys)
    built = dataset.build(dataset.load_inputs(data_dir), k=k)
    nf, nt = len(F.FEATURE_NAMES), len(F.TARGET_NAMES)
    return (np.asarray(built['X'], dtype=np.float32).reshape(-1, nf),
            np.asarray(built['Y'], dtype=np.float32).reshape(-1, nt),
            built['meta'], np.asarray(built['keys'], dtype=np.int64))


def _device(want):
    if want != 'auto':
        return want
    try:
        import torch
    except ImportError:
        return 'cpu'
    return 'cuda' if torch.cuda.is_available() else 'cpu'


def _merge_previous(art, out):
    """Union the new weights/metrics with the existing artifact's —
    a single-model retrain must not clobber its siblings' weights.
    Same model_v only: a contract bump replaces wholesale."""
    try:
        with open(out, encoding='utf-8') as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = None
    if not isinstance(prev, dict) or prev.get('model_v') != art['model_v']:
        return art
    for k, v in (prev.get('weights') or {}).items():
        art['weights'].setdefault(k, v)
    for k, v in ((prev.get('metrics') or {}).get('models') or {}).items():
        art['metrics'].setdefault('models', {}).setdefault(k, v)
    return art


def run(data_dir, out, dry_run=False, device='auto', only=None, k=3,
        log=print, report_path=None):
    t0 = time.time()
    if not dry_run and (not only or 'value' in only):
        from ml import backtest

        if not os.path.isfile(os.path.join(data_dir, 'book_history.json')):
            raise ValueError('value training requires the raw book_history.json '
                             'for chronological replay')
        report_path = report_path or os.path.join(BRAIN, 'ml', 'report.md')
        weights, metrics, body = backtest.run(
            data_dir, models.ValueModel(), _device(device), report_path)
        log(body)
        log('wrote %s' % report_path)
        if not metrics['accepted']:
            raise ValueError('value-model holdout gate failed; existing '
                             'artifact left unchanged')
        art = _merge_previous(export.artifact({"value": weights}, {"models": {"value": metrics}}), out)
        export.write(art, out)
        log('wrote %s (model_v %d, %.1fs)' % (out, art['model_v'],
                                             time.time() - t0))
        return art

    X, Y, meta, keys = load(data_dir, k)
    log('data: %s rows x %d features, %d targets, scope %s, days %s'
        % (X.shape[0], X.shape[1], Y.shape[1], meta.get('scope'),
           meta.get('days')))
    norm = F.norm_stats(X)
    thin = sorted(n for n, s in norm.items() if s['cover'] < 0.05)
    if thin:
        log('sparse features (<5%% rows): %s' % ', '.join(thin))
    weights = {'norm': norm}
    metrics = {'rows': int(X.shape[0]), 'scope': meta.get('scope'),
               'days': meta.get('days'), 'k': meta.get('k', k),
               'models': {}}
    for name, cls in sorted(models.REGISTRY.items()):
        if only and name not in only:
            continue
        cols = [F.TARGET_NAMES.index(t) for t in cls.targets]
        labels = int((~_nan_rows(Y[:, cols])).sum())
        log('model %-7s targets %s: %d labeled rows'
            % (name, ','.join(cls.targets), labels))
        if dry_run:
            continue
        if name == 'demand' and meta.get('k', k) != 3:
            log('model %-7s skipped: horizon is fixed at k=3 '
                '(dataset built with k=%s)' % (name, meta.get('k', k)))
            metrics['models'][name] = {'status': 'skipped',
                                       'labels': labels}
            continue
        try:
            model = cls()
            w = model.fit(X, Y, norm, _device(device), keys=keys)
            if w is None:
                log('model %-7s refused: failed its holdout gate'
                    % name)
                metrics['models'][name] = {'status': 'refused',
                                           'labels': labels}
                continue
            if isinstance(w, dict) and 'scope' not in w:
                w['scope'] = meta.get('scope')
            weights[name] = w
            entry = {'status': 'trained', 'labels': labels}
            entry.update(getattr(model, 'eval_metrics', None) or {})
            metrics['models'][name] = entry
        except NotImplementedError as e:
            log('model %-7s skipped: %s not implemented yet' % (name, e))
            metrics['models'][name] = {'status': 'stub', 'labels': labels}
    if dry_run:
        log('dry run: nothing written (%.1fs)' % (time.time() - t0))
        return None
    if not any(m['status'] == 'trained' for m in metrics['models'].values()) \
            and os.path.exists(out):
        log('no models trained; existing artifact left unchanged')
        return None
    art = _merge_previous(export.artifact(weights, metrics), out)
    export.write(art, out)
    log('wrote %s (model_v %d, %.1fs)' % (out, art['model_v'],
                                         time.time() - t0))
    return art


def _nan_rows(cols):
    import numpy as np
    return np.isnan(cols).all(axis=1)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='goblin_brain.py ml-train',
                                 description=__doc__.splitlines()[0])
    ap.add_argument('--data', required=True,
                    help='dataset dir (dataset.py output) or raw bundle dir')
    ap.add_argument('--out', default=os.path.join(BRAIN, 'ml_models.json'),
                    help='artifact path (default brain/ml_models.json)')
    ap.add_argument('--dry-run', action='store_true',
                    help='load and report only; write nothing')
    ap.add_argument('--device', default='auto',
                    help="torch device: auto, cpu, cuda (default auto)")
    ap.add_argument('--model', action='append', choices=sorted(models.REGISTRY),
                    help='train only this model (repeatable)')
    ap.add_argument('--report', help='value backtest report path (default brain/ml/report.md)')
    ap.add_argument('--k', type=int, default=3,
                    help='label horizon in days for a raw bundle')
    a = ap.parse_args(argv)
    try:
        run(a.data, a.out, a.dry_run, a.device, a.model, a.k,
            report_path=a.report)
    except (ValueError, OSError) as e:
        ap.exit(1, f'{e}\n')


if __name__ == '__main__':
    main()
