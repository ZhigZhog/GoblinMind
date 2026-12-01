#!/usr/bin/env python3
"""Compare watcher SV reads, poll time, and exact Lua emits against a Git ref.

Run from the repo root: python -u brain/sim/bench_watch_reads.py <baseline-ref>
"""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from types import ModuleType, SimpleNamespace

from bench_sv_parser import BRAIN, ROOT, SCOPE, write_sv


START = 1796000000
LOTS = 55_000


def load_brain(source):
    module = ModuleType('bench_goblin_brain')
    module.__file__ = str(ROOT / BRAIN)
    exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module


def run(source, root, fixtures):
    gb = load_brain(source)
    root.mkdir()
    paths = []
    for i in range(len(fixtures)):
        path = root / 'WTF' / 'Account' / str(i) / 'SavedVariables' / 'GoblinMind.lua'
        path.parent.mkdir(parents=True)
        paths.append(path)
    path_names = {str(path) for path in paths}
    db = root / 'Data.lua'
    jobs, polls, emits = [], [], []
    reads = 0
    now = START

    def flush(versions):
        for path, data in zip(paths, versions):
            path.write_bytes(data)
            os.utime(path, (now, now))

    def tracked_open(path, *args, **kwargs):
        fh = open(path, *args, **kwargs)
        if path not in path_names:
            return fh

        def read():
            nonlocal reads
            reads += 1
            return fh.read()

        @contextmanager
        def tracked_file():
            with fh:
                yield SimpleNamespace(read=read)

        return tracked_file()

    def sleep(_):
        nonlocal now, start, reads
        elapsed = perf_counter() - start
        # Run the scheduled worker outside the poll timer, but count its
        # reads against the triggering poll and capture its real output.
        output = []
        for job in jobs:
            worker = Thread(target=job)
            worker.start()
            worker.join()
            output.append(db.read_bytes())
        polls.append((reads, elapsed * 1000))
        emits.append(output)
        jobs.clear()
        reads = 0
        if len(polls) == 2:
            now = START + gb.SV_EMIT_FLOOR
            flush([changed for _, changed in fixtures])
        elif len(polls) < 5:
            now += 5
        else:
            raise KeyboardInterrupt
        start = perf_counter()

    gb._watch_single_instance = lambda: None
    gb._api_cfg = dict
    gb._backend_cfg = lambda: {'url': 'https://benchmark.invalid', 'upload': False}
    gb._install_uuid = lambda: 'bench-install'
    gb.HIST_PATH = str(root / 'history.json')
    gb.API_STATE_PATH = str(root / 'state.json')
    gb.API_BOOK_PATH = str(root / 'book.json')
    gb.FILED_PATH = str(root / 'filed.json')
    gb.open = tracked_open
    gb.threading = SimpleNamespace(Thread=lambda target, **_: SimpleNamespace(
        start=lambda: jobs.append(target)))
    gb.time = SimpleNamespace(time=lambda: now, sleep=sleep,
                              strftime=gb.time.strftime,
                              localtime=gb.time.localtime)
    flush([initial for initial, _ in fixtures])
    start = perf_counter()
    try:
        gb.cmd_watch(str(root / 'AppData.lua'), [str(db)], feed='book',
                     root=str(root))
    except KeyboardInterrupt:
        pass
    assert [len(poll) for poll in emits] == [1, 0, 1, 0, 0], 'unexpected emit schedule'
    assert emits[0] != emits[2], 'changed snapshot did not change the emit'
    return (polls[2], polls[4]), emits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', help='Git ref with the pre-change watcher')
    parser.add_argument('--samples', type=int, default=5)
    args = parser.parse_args()
    before = subprocess.check_output(['git', 'show', f'{args.baseline}:{BRAIN}'],
                                     cwd=ROOT)
    sources = before, (ROOT / BRAIN).read_bytes()
    cases = ('One changed account', 'Unchanged poll', 'Two changed accounts')
    results = [{case: [] for case in cases} for _ in sources]
    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / 'fixture.lua'
        write_sv(path, LOTS)
        first = path.read_bytes()
        second = first.replace(SCOPE.encode(), b'OtherRealm-Alliance')
        fixtures = [(data, data.replace(b'1796000000', b'1796000300')
                     .replace(b'["mb"] = 1001,', b'["mb"] = 2001,'))
                    for data in (first, second)]
        for sample in range(args.samples):
            for count in (1, 2):
                emits = [None, None]
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    polls, emits[i] = run(sources[i], root / f'{sample}-{count}-{i}',
                                          fixtures[:count])
                    results[i][cases[0 if count == 1 else 2]].append(polls[0])
                    if count == 1:
                        results[i][cases[1]].append(polls[1])
                assert emits[0] == emits[1], f'{count} account(s): Lua emits differ'
    print(f'{args.samples} samples; {len(first) / 2**20:.2f} MiB SV per account, '
          f'{LOTS:,} lots; Lua emits byte-identical.')
    print('Median poll wall time excludes the emit worker; '
          'read counts include the worker.')
    print('Measured polls follow an untimed poll that drains pending emit writes.')
    print('| Poll | Before reads | After reads | Before ms | After ms |')
    print('| --- | ---: | ---: | ---: | ---: |')
    for case in cases:
        (old_reads, old_ms), (new_reads, new_ms) = (
            tuple(map(median, zip(*result[case]))) for result in results)
        print(f'| {case} | {old_reads:g} | {new_reads:g} | '
              f'{old_ms:.2f} | {new_ms:.2f} |')


if __name__ == '__main__':
    main()
