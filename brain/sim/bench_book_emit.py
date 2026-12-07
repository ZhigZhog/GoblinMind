#!/usr/bin/env python3
"""Compare book emit write time and exact Lua bytes against a Git ref.

Run from the repo root: python brain/sim/bench_book_emit.py <baseline-ref>
"""
import argparse
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'brain'))
BRAIN = 'brain/goblin_brain.py'
NOW = 1796000000
ITEMS = 12_000
CEILING_ITEM = 1000


def load_brain(source):
    gb = ModuleType('bench_goblin_brain')
    gb.__file__ = str(ROOT / BRAIN)
    exec(compile(source, gb.__file__, 'exec'), gb.__dict__)
    return gb


def emit(gb, paths, book, feed):
    entry = '_encode_db' if hasattr(gb, '_encode_db') else 'write_db'
    encode = getattr(gb, entry)

    def start_write_timer(*args):
        nonlocal start
        if start is None:
            start = perf_counter()
        return encode(*args)

    start = None
    with patch.multiple(
            gb, time=SimpleNamespace(time=lambda: NOW, sleep=sleep),
            api_books=lambda: {'Bénch-Alliance': book},
            backend_upload_books=lambda *_, **__: None, delta_record=lambda *_, **__: None,
            load_book_hist=lambda *_: {}, save_book_hist=lambda *_: None,
            delta_stats=lambda *_: {}, load_filed=dict, _load_api_state=dict,
            _backend_emit=dict, api_boards=dict, api_rosters=dict, api_writs=dict,
            _api_emit=dict, _brain_emit=dict, load_vendor_buy=lambda _: {},
            load_recipe_sources=dict, load_drop_sources=dict,
            load_sale_events=lambda *_: {}, tier_book_hist=lambda *_: None,
            create=True, **{entry: start_write_timer}):
        gb.cmd_book(str(feed), list(map(str, paths)), sources=[])
        elapsed = (perf_counter() - start) * 1000
    return elapsed, [path.read_bytes() for path in paths]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='Git ref before the emit change')
    parser.add_argument('--samples', type=int, default=11)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error('--samples must be positive')

    original = subprocess.check_output(['git', 'show', f'{args.baseline}:{BRAIN}'],
                                       cwd=ROOT)
    modules = (load_brain(original), load_brain((ROOT / BRAIN).read_bytes()))
    book = {'t': NOW, 'items': {
        i: {'mb': i * 2, 'mbx': i * 3, 'sup': 29, 'n': 12}
        for i in range(1, ITEMS + 1)
    }}
    print(f'{ITEMS:,} items; median of {args.samples} pairs after 2 warm-up pairs')
    print('| Destinations | Before (ms) | After (ms) | Speedup | Exact bytes |')
    print('| ---: | ---: | ---: | ---: | --- |')
    with TemporaryDirectory() as tmp:
        feed = Path(tmp, 'AppData.lua')
        feed.write_text(
            'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY","Normal-Alliance",'
            f'[[return {{downloadTime={NOW - 60},fields={{"itemString","marketValue"}},'
            f'data={{{{"i:{CEILING_ITEM}","V8"}}}}}}]])\n', encoding='utf-8')
        expected = None
        for count in (1, 2):
            timings = [[], []]
            paths = [[Path(tmp, str(count), variant, str(i), 'Data.lua')
                      for i in range(count)] for variant in ('before', 'after')]
            for out in paths[0] + paths[1]:
                out.parent.mkdir(parents=True)
            for sample in range(-2, args.samples):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    elapsed, outputs = emit(modules[i], paths[i], book, feed)
                    if expected is None:
                        expected = outputs[0]
                        db = modules[i].load_sv_tables(paths[i][0], ['GoblinMindDB'])
                        row = db['GoblinMindDB']['items'][CEILING_ITEM]
                        assert row['p'] == 2000 and row['p90'] == 1150
                    assert all(data == expected for data in outputs)
                    if sample >= 0:
                        timings[i].append(elapsed)
            before, after = map(median, timings)
            print(f'| {count} | {before:.2f} | {after:.2f} | {before / after:.3f}× '
                  f'| {args.samples}/{args.samples} pairs, {len(expected):,} B/file |')
        print('Byte parity includes heuristic p=2000 constrained by TSM p90=1150.')


if __name__ == '__main__':
    main()
