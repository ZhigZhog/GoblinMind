#!/usr/bin/env python3
"""Scope-health records: each book scope emits a health dict so
thinning coverage surfaces as "book thin, rescan" instead of silent
emptiness. w bit 1 = observed < half of history-known; w bit 2 =
emit shrank below 60% of the prior emit's item count.

    python brain/test_scope_health.py
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import goblin_brain as gb

SCOPE = 'Normal-Alliance'


class ScopeHealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'Data.lua'
        (self.root / 'AppData.lua').write_text('', encoding='utf-8')
        settled_at = time.time() - gb.APPDATA_SETTLE_SECONDS - 1
        os.utime(self.root / 'AppData.lua', (settled_at, settled_at))
        self.sv = self.root / 'WTF' / 'Account' / '1' / 'SavedVariables'
        self.sv.mkdir(parents=True)
        fixtures = patch.multiple(
            gb, _backend_cfg=lambda: {}, _backend_req=Mock(),
            _install_uuid=lambda: 'test-install',
            API_STATE_PATH=str(self.root / 'state.json'),
            API_BOOK_PATH=str(self.root / 'book.json'),
            HIST_PATH=str(self.root / 'history.json'),
            SALES_PATH=str(self.root / 'sales.json'),
            HIST_DAILY_PATH=str(self.root / 'daily.json'),
            FILED_PATH=str(self.root / 'filed.json'),
            read_chunks=lambda path: {},
            tsm_items=lambda chunks, realm=None: ({}, 0, 0, 0),
            delta_stats=lambda scope, sales=None, scopes=(): {})
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def write_book(self, items):
        body = ', '.join(f'[{iid}] = {{ mb = 100 }}' for iid in items)
        (self.sv / 'GoblinMind.lua').write_text(
            f'GoblinMindSettings = {{ books = {{ ["{SCOPE}"] = '
            f'{{ t = {int(time.time())}, items = {{ {body} }} }} }} }}',
            encoding='utf-8')

    def write_history(self, n):
        now = int(time.time())
        hist = {SCOPE: {
            str(90000 + i): [[now - 86400, 4200, 5, 2]]
            for i in range(n)}}
        (self.root / 'history.json').write_text(
            json.dumps(hist), encoding='utf-8')

    def emit(self):
        gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                    root=str(self.root), realm=SCOPE)
        db = gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                 ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][SCOPE]

    def test_thin_scope_warns_bit1(self):
        # 40 history-known items, only 2 observed in the book
        self.write_book({1, 2})
        self.write_history(40)
        h = self.emit()['health']
        self.assertTrue(h['w'] & 1, h)
        self.assertEqual(h['o'], 2)
        # the history fold already counted the 2 book items this emit
        self.assertEqual(h['k'], 42)
        self.assertGreaterEqual(h['e'], 30)   # most known rows est-filled

    def test_emit_shrink_warns_bit2(self):
        # first emit establishes the baseline (60 observed items —
        # the fold records them as history-known the same pass)
        self.write_book(set(range(1, 61)))
        self.write_history(0)
        first = self.emit()['health']
        self.assertEqual(first['w'], 0, first)
        # second emit drops to 20 OBSERVED — under 60% of the prior
        # emit. The coverage fill est-fills the missing 40, so `i`
        # stays whole while `o` carries the shrink signal
        self.write_book(set(range(1, 21)))
        h = self.emit()['health']
        self.assertTrue(h['w'] & 2, h)
        self.assertEqual(h['o'], 20)
        self.assertLess(h['s'], 0.6)

    def test_full_coverage_no_warn(self):
        items = set(range(1, 41))
        self.write_book(items)
        self.write_history(40)
        h = self.emit()['health']
        self.assertEqual(h['w'], 0, h)
        self.assertEqual(h['o'], 40)

    def test_tiny_known_set_never_warns_thin(self):
        # 10 history-known items is under the warn floor — a young
        # scope shouldn't alarm on thin coverage
        self.write_book({1})
        self.write_history(10)
        h = self.emit()['health']
        self.assertFalse(h['w'] & 1, h)


if __name__ == '__main__':
    unittest.main()
