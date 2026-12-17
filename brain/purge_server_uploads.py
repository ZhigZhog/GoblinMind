#!/usr/bin/env python3
"""Purge stackable-item rows from goblin_backend.db `uploads`.

Companion to purge_lot_total.py: the addon's pre-fix scans recorded
whole-lot prices as per-unit for stacked lots, and every upload the
local backend stored still carries those rows. merged_book serves
them newest-wins for 7 days (MERGE_MAX_AGE), re-poisoning the
emitted market after every pull. There is exactly one contributor
install, so no foreign rows exist.

Stackable detection = same rule as the local purge: an item id that
appears in any stored `lots` fingerprint with qty > 1
(`iid:qty:unit[:tlb]`, or `v<iid>:<sfx>:<lvl>:qty:unit[:tlb]` for
variants). For every uploads row:
  - drop `items` entries whose base iid is stackable
  - drop `lots` fingerprints whose iid is stackable
Rows keep their (install, scope, t) so merge ordering is untouched.

Usage:
    python purge_server_uploads.py [--apply] <goblin_backend.db>
Dry-run by default. --apply rewrites the rows (a .prepurge.bak copy
of the db is made first). Stop goblin_server before applying — its
_BOOK_CACHE serializes the merged book and would keep serving the
old body otherwise.
"""

import json
import os
import shutil
import sqlite3
import sys
import time


def _fp_iid_qty(fp):
    """Return (iid_str, qty) for a lot fingerprint, or None."""
    if fp.startswith('v'):
        parts = fp.split(':', 4)
        if len(parts) < 5:
            return None
        return parts[0][1:], _to_int(parts[3])
    parts = fp.split(':')
    if len(parts) < 3:
        return None
    return parts[0], _to_int(parts[1])


def _to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _key_iid(key):
    """Base iid of an items-dict key (plain digits or v-variant)."""
    s = str(key)
    if s.startswith('v'):
        return s[1:].split(':', 1)[0]
    return s


def main():
    args = sys.argv[1:]
    apply = '--apply' in args
    args = [a for a in args if a != '--apply']
    if not args:
        sys.exit('usage: purge_server_uploads.py [--apply] <db>')
    path = args[0]

    conn = sqlite3.connect(path, timeout=30)
    rows = conn.execute('SELECT id, items, lots FROM uploads').fetchall()
    print('uploads rows: %d' % len(rows))

    # pass 1: stackable set from every stored lots map
    stackable = set()
    parsed_lots = []
    for row_id, items_j, lots_j in rows:
        try:
            lts = json.loads(lots_j or '{}')
        except ValueError:
            lts = {}
        parsed_lots.append(lts)
        for fp in lts:
            got = _fp_iid_qty(fp)
            if got and got[1] and got[1] > 1:
                stackable.add(got[0])
    print('stackable item set: %d iids' % len(stackable))

    # pass 2: what would be dropped
    drop_items = drop_fps = changed = 0
    for i, (row_id, items_j, _) in enumerate(rows):
        try:
            its = json.loads(items_j or '{}')
        except ValueError:
            continue
        di = sum(1 for k in its if _key_iid(k) in stackable)
        df = sum(1 for f in parsed_lots[i]
                 if (_fp_iid_qty(f) or (None, None))[0] in stackable)
        if di or df:
            changed += 1
            drop_items += di
            drop_fps += df
    print('would update %d uploads rows: drop %d item rows, %d lots fps'
          % (changed, drop_items, drop_fps))

    if not apply:
        print('dry run — pass --apply to rewrite')
        return

    bak = path + '.prepurge.bak'
    if not os.path.exists(bak):
        print('backup: %s' % bak)
        shutil.copy2(path, bak)

    t0 = time.time()
    with conn:
        for i, (row_id, items_j, _) in enumerate(rows):
            try:
                its = json.loads(items_j or '{}')
            except ValueError:
                continue
            lts = parsed_lots[i]
            n_its = {k: v for k, v in its.items()
                     if _key_iid(k) not in stackable}
            n_lts = {f: n for f, n in lts.items()
                     if (_fp_iid_qty(f) or (None, None))[0] not in stackable}
            if len(n_its) != len(its) or len(n_lts) != len(lts):
                conn.execute('UPDATE uploads SET items=?, lots=? WHERE id=?',
                             (json.dumps(n_its, separators=(',', ':')),
                              json.dumps(n_lts, separators=(',', ':')),
                              row_id))
    print('applied in %.1fs' % (time.time() - t0))


if __name__ == '__main__':
    main()
