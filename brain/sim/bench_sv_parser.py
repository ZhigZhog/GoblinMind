#!/usr/bin/env python3
"""Compare SavedVariables parsing against a baseline Git ref.

Run from the repo root: python -u brain/sim/bench_sv_parser.py <baseline-ref>
"""

import argparse
from hashlib import sha256
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from types import ModuleType


ROOT = Path(__file__).resolve().parents[2]
BRAIN = 'brain/goblin_brain.py'
NAMES = ['GoblinMindSettings', 'GoblinMindLedger']
SIZES = (10_000, 50_000, 100_000)
SAMPLES = 3
SCOPE = 'CAMWOWUS1Realm5PvE-Alliance'


def load_parser(source):
    module = ModuleType('bench_goblin_brain')
    module.__file__ = str(ROOT / BRAIN)
    exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module.load_sv_tables


def write_sv(path, lot_count):
    # Shape from AH.SaveBook and the replicate scan's lot fingerprints:
    # one scoped book, mixed numeric/variant item keys, and lot counts.
    with path.open('w', encoding='utf-8', newline='\n') as fh:
        fh.write(f'''GoblinMindSettings = {{
    ["books"] = {{
        ["{SCOPE}"] = {{
            ["t"] = 1796000000,
            ["kind"] = "replicate",
            ["scope"] = "{SCOPE}",
            ["lotsT"] = 1796000000,
            ["items"] = {{
''')
        lots = []
        for i in range(5_000):
            iid = 10_000 + i
            key = f'v{iid}:-12:42' if i % 20 == 0 else str(iid)
            sv_key = f'"{key}"' if key.startswith('v') else key
            qty, unit = i % 20 + 1, 1_000 + i
            count = lot_count // 5_000
            fh.write(f'                [{sv_key}] = {{ ["mb"] = {unit}, '
                     f'["mbx"] = {unit}, ["mbx2"] = {unit + 1}, '
                     f'["sup"] = {qty * count}, ["n"] = {count} }},\n')
            for j in range(count):
                lots.append(f'                ["{key}:{qty}:{unit + j}:{j % 4}"] = 1,\n')
        fh.write('            },\n            ["lots"] = {\n')
        fh.writelines(lots)
        fh.write('''            },
        },
    },
}
GoblinMindLedger = {
    ["byChar"] = {
        ["Goblin-Test Realm"] = {
            ["transactions"] = {
                { ["t"] = 1795999999, ["ty"] = "sell", ["i"] = 10001, ["q"] = 2, ["u"] = 1001 },
            },
            ["gold"] = {},
        },
    },
    ["itemStats"] = {},
}
''')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='Git ref with the old parser')
    args = parser.parse_args()
    before = subprocess.check_output(['git', 'show', f'{args.baseline}:{BRAIN}'], cwd=ROOT)
    loaders = (load_parser(before), load_parser((ROOT / BRAIN).read_bytes()))
    print(f'Median of {SAMPLES} file reads and parses (serialization excluded).')
    print('| Lots | Before (s) | After (s) | Speedup | Identical output SHA-256 |')
    print('| ---: | ---: | ---: | ---: | --- |')
    with TemporaryDirectory() as directory:
        path = Path(directory) / 'GoblinMind.lua'
        for count in SIZES:
            write_sv(path, count)
            timings = [[], []]
            output = [None, None]
            for sample in range(SAMPLES):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    start = perf_counter()
                    tables = loaders[i](path, NAMES)
                    timings[i].append(perf_counter() - start)
                    book = tables[NAMES[0]]['books'][SCOPE]
                    assert len(book['lots']) == count and tables[NAMES[1]]['byChar']
                    output[i] = repr(tables).encode('utf-8')
                # repr preserves insertion order and distinguishes numeric from string keys.
                assert output[0] == output[1], f'{count:,} lots: parsed output differs'
            old, new = map(median, timings)
            print(f'| {count:,} | {old:.3f} | {new:.3f} | {old / new:.1f}x | '
                  f'`{sha256(output[1]).hexdigest()}` |')


if __name__ == '__main__':
    main()
