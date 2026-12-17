#!/usr/bin/env python3
"""Purge api-wall price samples from book_history / book_daily.

Companion to purge_lot_total.py (which handles stackable lot-total
poison). Until the _api_book fix, API-poll rows carried the ask
CEILING in mbx and _history_price recorded it — so every covered
item's price series filled with wall samples (~6000 items, all
stack sizes). Coverage is derived per scope from api_state's `lots`
fingerprint map (the last api poll's item set — items covered only
historically keep their tail, which decays out of the window).

Records for covered iids are dropped wholesale: pre-fix samples are
wall-dominated (polls outpace scans ~30min vs on-demand) and the
series rebuilds clean from floor samples within a day. sale_events
are NOT touched — the api fingerprint path computed per-unit prices
correctly from the dump's qty field.

Usage:
    python purge_api_wall.py [--apply] <brain dir>
Dry-run by default; --apply writes with *.preapiwall.bak backups.
"""

import json
import os
import sys
import time


def _load(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _atomic_write(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, separators=(',', ':'))
    os.replace(tmp, path)


def _fp_iid(fp):
    """Base iid of a lot fingerprint (plain or v-variant)."""
    if fp.startswith('v'):
        parts = fp.split(':', 1)
        return parts[0][1:]
    return fp.split(':', 1)[0]


def main():
    args = sys.argv[1:]
    apply = '--apply' in args
    args = [a for a in args if a != '--apply']
    if not args:
        sys.exit('usage: purge_api_wall.py [--apply] <brain dir>')
    brain = args[0]

    st = _load(os.path.join(brain, 'api_state.json')) or {}
    lots = st.get('lots') or {}
    covered = {}  # scope -> set(iid str)
    for scope, fps in lots.items():
        covered[scope] = {_fp_iid(f) for f in fps}
        print('api coverage %-28s %d iids' % (scope, len(covered[scope])))

    stats = {}
    for name in ('book_history', 'book_daily'):
        path = os.path.join(brain, name + '.json')
        data = _load(path)
        if not isinstance(data, dict):
            print('%s: not found, skipping' % name)
            continue
        dropped = kept = 0
        for scope, items in data.items():
            iids = covered.get(scope)
            if not iids:
                continue
            dead = [k for k in items if str(k) in iids]
            for k in dead:
                recs = items[k]
                dropped += len(recs) if isinstance(recs, list) else 1
                if apply:
                    del items[k]
            kept += sum(len(v) for v in items.values()
                        if isinstance(v, list)) if not apply else 0
        stats[name] = (dropped, kept)
        print('%s: drop %d records across covered iids%s'
              % (name, dropped, '' if apply else ' (dry run)'))
        if apply:
            bak = path + '.preapiwall.bak'
            if not os.path.exists(bak):
                import shutil
                shutil.copy2(path, bak)
                print('  backup: %s' % bak)
            _atomic_write(path, data)
            print('  wrote %s' % path)

    if not apply:
        print('dry run — pass --apply to rewrite')
    else:
        print('api-wall purge applied at %s'
              % time.strftime('%H:%M:%S'))


if __name__ == '__main__':
    main()
