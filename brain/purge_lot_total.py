#!/usr/bin/env python
"""One-shot repair for the replicate lot-total poisoning (addon fix
landed 2026-12-14 in PR #258).

Pre-fix, addon books stored LOT TOTALS as unit prices for stack>1
lots, and API-poll books wrote the ask ceiling into the price series
(_api_book mbx-as-wall; fixed alongside this script). Every stored
price sample for a stackable item predates any clean source, so we
drop them wholesale — hist/recent/mkt/p then rebuild from post-fix
scans and polls instead of decaying over 14d/90d.

Targets (default dir = the one the script sits in; the canonical
watcher runs from the installed addon's brain/):
  book_history.json  records for stackable iids
  book_daily.json    daily rows for stackable iids
  sale_events.json   events for stackable iids (unit_price poisoned;
                     the lot-diff matching also keyed on poisoned fps)
  api_state.json     prev-lots fingerprints for stackable iids —
                     REQUIRED, else the next delta diff reads every
                     re-priced stack as "old lot sold at lot-total"
                     + the legacy 'sales' seed
  api_book.json      stackable items + their fps inside stored
                     api/remote books (they'd win newest-per-item in
                     the merge until the next poll/pull)

Stackable iids = every iid appearing with qty>1 in any fingerprint
(`iid:qty:unit[:tlb]`) under any stored book's `lots` — api_state's
prev snapshot, api_book's stored books, and the addon SavedVariables
books when --sv is given.

Usage:
  python brain/purge_lot_total.py <brain_dir> [--sv path] [--apply]
Default is a dry run printing counts; --apply backs up each file to
<name>.prepurge.bak then writes the purged versions.
"""

import json
import os
import re
import sys
import time

FP_RE = re.compile(r'^(\d+):(\d+):')
LOTS_RE = re.compile(r'\["lots"\]\s*=\s*\{')


def _stackables_from_lots(lots, out):
    """lots = {fingerprint: count} -> add iids whose qty>1."""
    for fp in (lots or {}):
        m = FP_RE.match(str(fp))
        if m and int(m.group(2)) > 1:
            out.add(m.group(1))


def _scan_books_table(tbl, out):
    for _scope, b in (tbl or {}).items():
        if isinstance(b, dict):
            _stackables_from_lots(b.get('lots'), out)


def _sv_lots_keys(path, out):
    """Walk the SV text; inside every ["lots"] = { ... } block pull
    fingerprint keys `["iid:qty:price"]`."""
    try:
        txt = open(path, encoding='utf-8', errors='replace').read()
    except OSError as e:
        print('  sv scan skipped:', e)
        return
    key_re = re.compile(r'\["(\d+:\d+:[^"]+)"\]')
    for m in LOTS_RE.finditer(txt):
        i, depth = m.end(), 1
        while depth and i < len(txt):
            c = txt[i]
            if c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
            i += 1
        for km in key_re.finditer(txt[m.end():i]):
            fm = FP_RE.match(km.group(1))
            if fm and int(fm.group(2)) > 1:
                out.add(fm.group(1))


def collect_stackables(brain_dir, sv_path=None):
    iids = set()
    for name in ('api_state.json', 'api_book.json'):
        try:
            st = json.load(open(os.path.join(brain_dir, name),
                                encoding='utf-8'))
        except (OSError, ValueError):
            continue
        _scan_books_table(st.get('books'), iids)
        # api_state keeps the delta engine's prev fingerprint snapshot
        # under 'lots' keyed by scope
        _scan_books_table(
            {s: {'lots': l} for s, l in (st.get('lots') or {}).items()},
            iids)
    if sv_path:
        _sv_lots_keys(sv_path, iids)
    return iids


def _load(brain_dir, name):
    path = os.path.join(brain_dir, name)
    try:
        return path, json.load(open(path, encoding='utf-8'))
    except FileNotFoundError:
        return path, None


def purge(brain_dir, sv_path=None, apply=False):
    stack = collect_stackables(brain_dir, sv_path)
    print('stackable item set: %d iids' % len(stack))
    report = {}

    path, hist = _load(brain_dir, 'book_history.json')
    if hist:
        dropped = kept = 0
        for items in hist.values():
            for iid in [i for i in items if i in stack]:
                dropped += len(items[iid])
                del items[iid]
            for recs in items.values():
                kept += len(recs)
        report['book_history'] = (dropped, kept)

    path, daily = _load(brain_dir, 'book_daily.json')
    if daily:
        dropped = 0
        for items in daily.values():
            for iid in [i for i in items if i in stack]:
                dropped += len(items[iid])
                del items[iid]
        report['book_daily'] = (dropped, None)

    path, sales = _load(brain_dir, 'sale_events.json')
    if sales:
        dropped = 0
        for items in sales.values():
            for iid in [i for i in items if i in stack]:
                dropped += len(items[iid])
                del items[iid]
        report['sale_events'] = (dropped, None)

    path, st = _load(brain_dir, 'api_state.json')
    if st:
        dropped = 0
        for scope, lots in (st.get('lots') or {}).items():
            for fp in [fp for fp in lots
                       if (lambda m: m and int(m.group(2)) > 1
                           and m.group(1) in stack)(FP_RE.match(str(fp)))]:
                dropped += 1
                del lots[fp]
        legacy = st.get('sales') or {}
        for items in legacy.values():
            for iid in [i for i in items if i in stack]:
                dropped += len(items[iid])
                del items[iid]
        report['api_state(lots+sales)'] = (dropped, None)

    path, api_books = _load(brain_dir, 'api_book.json')
    if api_books:
        dropped_items = dropped_fps = 0
        for b in (api_books.get('books') or {}).values():
            items = b.get('items') or {}
            for iid in [k for k in items if str(k) in stack]:
                dropped_items += 1
                del items[iid]
            lots = b.get('lots') or {}
            for fp in [fp for fp in lots
                       if (lambda m: m and int(m.group(2)) > 1
                           and m.group(1) in stack)(FP_RE.match(str(fp)))]:
                dropped_fps += 1
                del lots[fp]
        report['api_book(items,fps)'] = (dropped_items, dropped_fps)

    for name, (dropped, kept) in report.items():
        print('  %-24s dropped %s%s' % (
            name, dropped,
            '' if kept is None else ' (kept %d)' % kept))
    if not apply:
        print('dry run — pass --apply to write (backups to *.prepurge.bak)')
        return

    for name, obj in (('book_history.json', hist),
                      ('book_daily.json', daily),
                      ('sale_events.json', sales),
                      ('api_state.json', st),
                      ('api_book.json', api_books)):
        if obj is None:
            continue
        path = os.path.join(brain_dir, name)
        bak = path + '.prepurge.bak'
        if not os.path.exists(bak):
            import shutil
            shutil.copy2(path, bak)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(obj, fh)
        os.replace(tmp, path)
        print('  wrote', path)
    print('purge applied at', time.strftime('%H:%M:%S'))


if __name__ == '__main__':
    apply = '--apply' in sys.argv
    sv = next((a.split('=', 1)[1] for a in sys.argv[1:]
               if a.startswith('--sv=')), None)
    args = [a for a in sys.argv[1:]
            if not a.startswith('--')]
    brain_dir = args[0] if args else os.path.dirname(
        os.path.abspath(__file__))
    purge(brain_dir, sv, apply)
