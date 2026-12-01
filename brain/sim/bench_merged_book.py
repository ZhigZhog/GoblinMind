#!/usr/bin/env python3
"""Compare cold merged_book timing and exact book JSON against a Git ref.

Run from the repo root: python brain/sim/bench_merged_book.py <baseline-ref>
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter, time
from types import ModuleType


ROOT = Path(__file__).resolve().parents[2]
SERVER = 'brain/goblin_server.py'
SCOPE = 'Bench-Realm-Alliance'
SHARED = 1000
ROTATING = 200
COHORTS = 6
LOTS_PER_ITEM = 3


def load_server(source, db_path):
    server = ModuleType('bench_goblin_server')
    server.__file__ = str(ROOT / SERVER)
    exec(compile(source, server.__file__, 'exec'), server.__dict__)
    server.DB_PATH = str(db_path)
    return server


def snapshot(install, now):
    start = SHARED + install % COHORTS * ROTATING + 1
    ids = (*range(1, SHARED + 1), *range(start, start + ROTATING))
    items, lots = {}, {}
    for iid in ids:
        key = f'v{iid - 1}:-2:10' if iid % 20 == 0 else str(iid)
        price = 1000 + iid + install
        items[key] = {'mb': price, 'mbx': price, 'sup': 6, 'n': 3}
        for lot in range(LOTS_PER_ITEM):
            lots[f'{key}:2:{price + lot}:2'] = 1
    # Adjacent uploads tie on t but belong to distinct installs.
    return install, SCOPE, now + install // 2, json.dumps(items), json.dumps(lots)


def measure(server):
    with closing(server.db()) as conn:
        start = perf_counter()
        book = server.merged_book(conn, SCOPE)
        elapsed = (perf_counter() - start) * 1000
    return elapsed, json.dumps(book).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='Git ref before the merge change')
    parser.add_argument('--samples', type=int, default=11)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error('--samples must be positive')

    original = subprocess.check_output(['git', 'show', f'{args.baseline}:{SERVER}'],
                                       cwd=ROOT)
    current = (ROOT / SERVER).read_bytes()
    print(f'{SHARED + ROTATING:,} items/upload ({SHARED:,} shared, '
          f'{ROTATING} rotating); {LOTS_PER_ITEM} lots/item; '
          f'median of {args.samples} pairs after 2 warm-up pairs')
    print('| Uploads | Before (ms) | After (ms) | Speedup | Exact JSON bytes |')
    print('| ---: | ---: | ---: | ---: | --- |')
    with TemporaryDirectory() as tmp:
        for count in (1, 12, 48, 96):
            db_path = Path(tmp) / f'{count}.db'
            modules = [load_server(source, db_path) for source in (original, current)]
            modules[0].init_db()
            with closing(modules[0].db()) as conn:
                now = int(time()) - 3600
                conn.executemany(
                    'INSERT INTO uploads(install_id,scope,t,items,lots) '
                    'VALUES(?,?,?,?,?)',
                    (snapshot(install, now) for install in range(count)))
                conn.commit()
            timings = [[], []]
            expected = None
            for sample in range(-2, args.samples):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    elapsed, body = measure(modules[i])
                    if expected is None:
                        expected = body
                    assert body == expected, f'book JSON differs for {count} uploads'
                    if sample >= 0:
                        timings[i].append(elapsed)
            before, after = map(median, timings)
            print(f'| {count} | {before:.2f} | {after:.2f} | {before / after:.2f}× '
                  f'| {args.samples}/{args.samples} pairs, {len(expected):,} B |')


if __name__ == '__main__':
    main()
