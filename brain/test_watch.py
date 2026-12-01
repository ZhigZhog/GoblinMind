#!/usr/bin/env python3
"""Watcher regression tests (run with python brain/test_watch.py)."""
from builtins import open as real_open
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import goblin_brain as gb


class InlineThread:
    def __init__(self, target, **kwargs):
        self.target = target

    def start(self):
        with patch.object(gb, '_EMIT_LOCAL', SimpleNamespace()):
            self.target()


class WatchTests(unittest.TestCase):
    def watch_flush(self, *, after_read=False, identical=False, reads=None):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sv = root / 'WTF' / 'Account' / 'Test' / 'SavedVariables'
            sv.mkdir(parents=True)
            sv = sv / 'GoblinMind.lua'
            now = 1000
            emitted = []

            def tracked_open(path, *args, **kwargs):
                if reads is not None and path == str(sv):
                    reads.append(now)
                return real_open(path, *args, **kwargs)

            def flush(price, mtime):
                sv.write_text(
                    'GoblinMindSettings = { book = { t = 1000, items = '
                    f'{{ [1] = {{ mb = {price} }} }} }} }}\n',
                    encoding='utf-8')
                os.utime(sv, (mtime, mtime))

            def write_db(db, out):
                emitted.append((now, db['items'][1]['mb']))
                if after_read and len(emitted) == 1:
                    flush(200, 1001)

            # In the after-read case, the watcher first sees the new
            # mtime when the floor has already elapsed.
            ticks = iter([1300, 1305] if after_read
                         else [1005, 1299, 1300, 1305])

            def sleep(_):
                nonlocal now
                now = next(ticks, None)
                if now is None:
                    raise KeyboardInterrupt
                if now == 1005:
                    flush(100 if identical else 200, now)

            flush(100, now)
            consumers = (dict(OPS_CONSUMERS=(), SV_CONSUMERS=(),
                              process_bugs=lambda *args, **kwargs: [])
                         if reads is None else {})
            with patch.multiple(
                    gb, _watch_single_instance=lambda: None,
                    _api_cfg=dict, _backend_cfg=dict,
                    _install_uuid=lambda: 'test-install',
                    HIST_PATH=str(root / 'history.json'),
                    API_STATE_PATH=str(root / 'state.json'),
                    FILED_PATH=str(root / 'filed.json'),
                    _DEFERRED_API=[],
                    threading=SimpleNamespace(Thread=InlineThread),
                    write_db=write_db, **consumers), \
                    patch.object(gb, 'open', tracked_open, create=True), \
                    patch.object(gb.time, 'time', lambda: now), \
                    patch.object(gb.time, 'sleep', sleep), \
                    self.assertRaises(KeyboardInterrupt):
                gb.cmd_watch(str(root / 'AppData.lua'), ['Data.lua'],
                             feed='book', root=d)
            return emitted

    def test_flush_during_cooldown_emits_at_floor(self):
        self.assertEqual(self.watch_flush(), [(1000, 100), (1300, 200)])

    def test_flush_after_read_is_not_acknowledged_by_first_emit(self):
        self.assertEqual(self.watch_flush(after_read=True),
                         [(1000, 100), (1300, 200)])

    def test_identical_autosave_does_not_emit(self):
        self.assertEqual(self.watch_flush(identical=True), [(1000, 100)])

    def test_one_sv_read_per_poll_with_consumers_and_emit(self):
        reads = []
        self.assertEqual(self.watch_flush(reads=reads), [(1000, 100), (1300, 200)])
        self.assertEqual(reads, [1000, 1005, 1299, 1300, 1305])


if __name__ == '__main__':
    unittest.main()
