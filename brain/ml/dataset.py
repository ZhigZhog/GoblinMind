"""Build the per-(item, day) training matrix (M.A.4).

Joins the brain's local stores — book_history.json (+ the book_daily
90d tier), sale_events.json (or a legacy api_state.json 'sales' key),
the GoblinMind.lua ledger — with the shipped statics (vendor_buy,
vendor_inf, drop_sources) and the TSM priors in Data.lua. One row per
item per UTC day that has a book snapshot; columns are features.py's
FEATURES, targets its TARGETS.

    python brain/ml/dataset.py --data <bundle dir> --out <dir> [--k 3]

writes X.npy (rows x features, float32), Y.npy (rows x targets,
float32, NaN = no label), keys.npy (rows x [item, itemID, day]) and a
features.json manifest. The bundle is local-only data: never write
the output inside the repo.
"""
import argparse
import bisect
import calendar
import json
import math
import os
import sys
import time

BRAIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(BRAIN)
if BRAIN not in sys.path:
    sys.path.insert(0, BRAIN)

import goblin_brain as gb  # noqa: E402
from goblin_brain import _iid_key  # noqa: E402
from ml import features as F  # noqa: E402

DAY = 86400
NAN = float('nan')
DATASET_V = 1
DATA_LUA = os.path.join(ROOT, 'addons', 'GoblinMind_Data', 'Data.lua')
PRIOR_FIELDS = ('hist', 'recent', 'rmkt', 'rhist', 'rsale', 'rsalep', 'vel')


def _json(path, default):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def load_inputs(data_dir, priors_path=None):
    """Read a bundle directory into one dict of joined inputs. Alias
    scopes fold exactly as the watcher folds them."""
    hist = _json(os.path.join(data_dir, 'book_history.json'), {})
    daily = _json(os.path.join(data_dir, 'book_daily.json'), {})
    sales = _json(os.path.join(data_dir, 'sale_events.json'), None)
    if sales is None:
        sales = _json(os.path.join(data_dir, 'api_state.json'),
                      {}).get('sales') or {}
    scopes = set(hist) | set(daily) | set(sales)
    gb.fold_scopes(hist, scopes)
    gb.fold_scopes(daily, scopes)
    gb.fold_scopes(sales, scopes, key=gb._sale_key)

    ledger = {}
    sv_path = os.path.join(data_dir, 'GoblinMind.lua')
    if os.path.exists(sv_path):
        ledger = gb.load_sv_tables(
            sv_path, ['GoblinMindLedger']).get('GoblinMindLedger') or {}
    sells = {}
    for _ck, iid, t, qty, unit in gb.ledger_sells(ledger.get('byChar') or {}):
        if unit:
            sells.setdefault(iid, []).append((t, qty, unit))

    if priors_path is None:
        own = os.path.join(data_dir, 'Data.lua')
        priors_path = own if os.path.exists(own) else DATA_LUA
    db = (gb.load_sv_tables(priors_path, ['GoblinMindDB'])
          .get('GoblinMindDB') or {}) if os.path.exists(priors_path) else {}
    source_realms = db.get('realms') or {}
    canonical = gb.canon_scopes(scopes | set(source_realms))
    realms = {}
    for scope, row in source_realms.items():
        target = canonical[scope]
        if target == scope or target not in realms:
            realms[target] = row or {}
    priors = {s: r.get('items') or {} for s, r in realms.items()}
    # when each scope's priors were computed — rows older than that
    # would read the future through them
    priors_t = {s: r.get('dataAge') or r.get('generated') or db.get('dataAge')
                for s, r in realms.items()}

    return {
        'hist': hist, 'daily': daily, 'sales': sales, 'sells': sells,
        'priors': priors, 'priors_t': priors_t,
        'vendor_buy': _json(os.path.join(BRAIN, 'vendor_buy.json'), {}),
        'vendor_inf': set(_json(os.path.join(BRAIN, 'vendor_inf.json'), [])),
        'drops': _json(os.path.join(BRAIN, 'drop_sources.json'), {}),
    }


def pick_scope(inputs):
    """The canonical scope with the most retained book records."""
    hist, daily = inputs['hist'], inputs.get('daily') or {}
    return max(sorted(set(hist) | set(daily)), key=lambda s: sum(
        len(rows) for tier in (hist, daily) for rows in tier.get(s, {}).values()),
        default=None)


def _med(vals):
    vals = sorted(vals)
    if not vals:
        return NAN
    mid = len(vals) // 2
    return float(vals[mid] if len(vals) % 2
                 else (vals[mid - 1] + vals[mid]) / 2)


def _num(v):
    return float(v) if isinstance(v, (int, float)) else NAN


def _day_ts(date):
    return calendar.timegm(time.strptime(date, '%Y-%m-%d'))


def _series(full, daily):
    """Full-resolution records plus each daily-tier row as one midday
    pseudo-record, sorted by ts (a day both tiers hold keeps the full
    records)."""
    recs = [r for r in full or () if r and r[0]]
    have = {r[0] // DAY for r in recs}
    for row in daily or ():
        t = _day_ts(row[0])
        if t // DAY not in have:
            recs.append([t + DAY // 2, row[1], row[2], row[3]])
    recs.sort(key=lambda r: r[0])
    return recs


def _field(r, k):
    return r[k] if len(r) > k and r[k] is not None else None


def base_id(key):
    """Base itemID of a book key: '123' -> 123, variant 'v123:sfx:lvl'
    (see goblin_brain._iid_key) -> 123."""
    key = str(key)
    return int(key) if key.isdigit() else int(key[1:].split(':', 1)[0])


def build(inputs, scope=None, k=3, items=None):
    """Returns {'X', 'Y', 'keys', 'meta'} as plain lists — numpy only
    enters at write time. keys rows are [item index into meta['items'],
    base itemID, day]; `items` restricts to those book keys."""
    scope = scope or pick_scope(inputs)
    hist = inputs['hist'].get(scope) or {}
    daily = inputs['daily'].get(scope) or {}
    sales = inputs['sales'].get(scope) or {}
    priors = inputs['priors'].get(scope) or {}
    priors_t = (inputs.get('priors_t') or {}).get(scope)
    sale_ts = [e[0] for ev in sales.values() for e in ev if e]
    sale_end = max(sale_ts, default=0)
    # sale events start at the delta engine's first retained day — book
    # rows before it have unobserved sales, not zero sales
    cov0 = min(sale_ts, default=math.inf) // DAY * DAY
    iids = sorted({str(i) for i in set(hist) | set(daily)},
                  key=lambda i: (base_id(i), i))
    if items is not None:
        keep = {str(i) for i in items}
        iids = [i for i in iids if i in keep]

    X, Y, keys, item_keys = [], [], [], []
    for iid in iids:
        bid = base_id(iid)
        recs = _series(hist.get(iid), daily.get(iid))
        if not recs:
            continue
        idx = len(item_keys)
        item_keys.append(iid)
        ts = [r[0] for r in recs]
        ev = sorted((e for e in sales.get(iid) or () if e),
                    key=lambda e: e[0])
        conf = [e for e in ev if len(e) < 6 or e[5] != 'i']
        conf_ts = [e[0] for e in conf]
        inc_ts = [e[0] for e in ev if len(e) >= 6 and e[5] == 'i']
        own = sorted(inputs['sells'].get(bid) or ())
        own_ts = [s[0] for s in own]
        prior = (priors.get(_iid_key(iid)) or priors.get(iid)
                 or priors.get(bid) or {})
        drops = inputs['drops'].get(str(bid)) or []
        chances = [_num(d.get('chance')) for d in drops]
        statics = [
            _num(inputs['vendor_buy'].get(str(bid))),
            1.0 if bid in inputs['vendor_inf'] else 0.0,
            float(len(drops)),
            max((c for c in chances if math.isfinite(c)), default=NAN),
        ]
        prior_vals = [_num(prior.get(f)) for f in PRIOR_FIELDS]
        unknown_priors = [NAN] * len(PRIOR_FIELDS)

        for day in sorted({t // DAY for t in ts}):
            end = (day + 1) * DAY
            hi = bisect.bisect_left(ts, end)
            row = []
            for w in F.WINDOWS:
                win = recs[bisect.bisect_left(ts, end - w * DAY):hi]
                mbs = [m for m in (_field(r, 1) for r in win) if m]
                sups = [s for s in (_field(r, 2) for r in win) if s is not None]
                ns = [n for n in (_field(r, 3) for r in win) if n is not None]
                row += [_med(mbs), min(mbs) if mbs else NAN, _med(sups),
                        sum(ns) / len(ns) if ns else NAN, float(len(win))]
            last = recs[hi - 1]
            row += [_num(_field(last, 1)), _num(_field(last, 2))]

            c1 = conf[bisect.bisect_left(conf_ts, end - DAY):
                      bisect.bisect_left(conf_ts, end)]
            c7 = conf[bisect.bisect_left(conf_ts, end - 7 * DAY):
                      bisect.bisect_left(conf_ts, end)]
            o7 = own[bisect.bisect_left(own_ts, end - 7 * DAY):
                     bisect.bisect_left(own_ts, end)]
            row += ([float(sum(e[1] for e in c1)),
                     float(sum(e[1] for e in c7)),
                     float(len(c7)), _med(e[2] for e in c7),
                     float(bisect.bisect_left(inc_ts, end)
                           - bisect.bisect_left(inc_ts, end - 7 * DAY))]
                    if end > cov0 else [NAN] * 5)
            row += [float(sum(s[1] for s in o7)), _med(s[2] for s in o7)]
            row += statics
            row += (prior_vals if priors_t is not None and priors_t <= end
                    else unknown_priors)
            row.append(float(time.gmtime(day * DAY).tm_wday))

            nxt = next((_field(r, 1) for r in recs[hi:] if _field(r, 1)), None)
            horizon = end + k * DAY
            fut = conf[bisect.bisect_left(conf_ts, end):
                       bisect.bisect_left(conf_ts, horizon)]
            ofut = own[bisect.bisect_left(own_ts, end):
                       bisect.bisect_left(own_ts, horizon)]
            Y.append([_num(nxt),
                      float(sum(e[1] for e in fut))
                      if cov0 <= end and horizon <= sale_end else NAN,
                      _med(e[2] for e in fut),
                      _med(s[2] for s in ofut)])
            X.append(row)
            keys.append([idx, bid, day])

    days = [kk[2] for kk in keys]
    meta = {
        'dataset_v': DATASET_V, 'scope': scope, 'k': k,
        'rows': len(X), 'items': item_keys,
        'days': [min(days), max(days)] if days else [],
        'priors_asof': priors_t,
        'sale_coverage_start': min(sale_ts, default=0),
        'sale_coverage_end': sale_end,
        'features': F.manifest_entries(F.FEATURES),
        'targets': F.manifest_entries(F.TARGETS),
        'missing': F.MISSING,
        'label_rows': {name: sum(1 for y in Y if not math.isnan(y[j]))
                       for j, name in enumerate(F.TARGET_NAMES)},
    }
    return {'X': X, 'Y': Y, 'keys': keys, 'meta': meta}


def write(built, out_dir):
    """numpy arrays + features.json into out_dir (atomic per file)."""
    import numpy as np

    os.makedirs(out_dir, exist_ok=True)
    nf, nt = len(F.FEATURE_NAMES), len(F.TARGET_NAMES)
    arrays = {
        'X': np.asarray(built['X'], dtype=np.float32).reshape(-1, nf),
        'Y': np.asarray(built['Y'], dtype=np.float32).reshape(-1, nt),
        'keys': np.asarray(built['keys'], dtype=np.int64).reshape(-1, 3),
    }
    for name, arr in arrays.items():
        path = os.path.join(out_dir, name + '.npy')
        with open(path + '.tmp', 'wb') as fh:
            np.save(fh, arr)
        gb._atomic_replace(path + '.tmp', path)
    meta = dict(built['meta'], built_t=int(time.time()),
                shapes={k: list(v.shape) for k, v in arrays.items()})
    path = os.path.join(out_dir, 'features.json')
    with open(path + '.tmp', 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, indent=1)
    gb._atomic_replace(path + '.tmp', path)
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data', required=True, help='bundle directory')
    ap.add_argument('--out', required=True, help='output directory')
    ap.add_argument('--scope', help='canonical scope (default: largest)')
    ap.add_argument('--k', type=int, default=3, help='label horizon, days')
    ap.add_argument('--priors', help='Data.lua for TSM priors')
    a = ap.parse_args(argv)
    t0 = time.time()
    built = build(load_inputs(a.data, a.priors), a.scope, a.k)
    meta = write(built, a.out)
    print('scope %s: X %s, Y %s, %d items, days %s, %.1fs'
          % (meta['scope'], meta['shapes']['X'], meta['shapes']['Y'],
             len(meta['items']), meta['days'], time.time() - t0))
    print('label rows: %s' % meta['label_rows'])


if __name__ == '__main__':
    main()
