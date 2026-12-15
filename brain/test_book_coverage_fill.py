#!/usr/bin/env python3
"""History-covered items missing from every current book still emit a
row ("regress with the AI"): p/mkt/hist/recent regress from the series,
est flags it as regression output, and listing fields stay absent —
nothing was observed this scan.

    python brain/test_book_coverage_fill.py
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
SEEN = 2008     # in the book — untouched by the fill
GHOST = 99999   # history only — the fill target
BOOK_T = 1000


class CoverageFillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'Data.lua'
        (self.root / 'AppData.lua').write_text('', encoding='utf-8')
        settled_at = time.time() - gb.APPDATA_SETTLE_SECONDS - 1
        os.utime(self.root / 'AppData.lua', (settled_at, settled_at))
        sv = self.root / 'WTF' / 'Account' / '1' / 'SavedVariables'
        sv.mkdir(parents=True)
        (sv / 'GoblinMind.lua').write_text(
            f'GoblinMindSettings = {{ books = {{ ["{SCOPE}"] = '
            f'{{ t = {BOOK_T}, items = {{ [{SEEN}] = {{ mb = 100 }} }} }} }} }}',
            encoding='utf-8')
        # ghost has a live series (2 samples) + a dead-stale one
        now = int(time.time())
        (self.root / 'history.json').write_text(json.dumps({SCOPE: {
            str(GHOST): [[now - 86400, 4200, 5, 2], [now - 7200, 4300, 4, 2]],
            '88888': [[now - 200 * 86400, 500, 1, 1]],  # older than HIST_KEEP
        }}), encoding='utf-8')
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

    def emitted(self, scope=SCOPE):
        gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                    root=str(self.root), realm=SCOPE)
        db = gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                 ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][scope]['items']

    def test_history_only_item_emits_estimated_row(self):
        items = self.emitted()
        row = items.get(GHOST)
        self.assertIsNotNone(row, 'history-covered item missing from emit')
        self.assertEqual(row['est'], 1)
        self.assertEqual(row['p'], row['mkt'])
        self.assertTrue(4200 <= row['p'] <= 4300, row['p'])
        self.assertEqual(row['hist'], 4250)
        # no observation this scan — listing fields must NOT fabricate
        for k in ('mb', 'mbx', 'mbx2', 'sup', 'n'):
            self.assertNotIn(k, row, k)

    def test_book_row_untouched_by_fill(self):
        row = self.emitted()[SEEN]
        self.assertEqual(row.get('mb'), 100)
        self.assertNotIn('est', row)

    def test_dead_stale_series_emits_nothing(self):
        self.assertNotIn(88888, self.emitted())


if __name__ == '__main__':
    unittest.main(verbosity=2)
