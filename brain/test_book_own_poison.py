#!/usr/bin/env python3
"""Own-post poison: book history must record mbx (cheapest ask
EXCLUDING the player's own), and the emitted model caps at ~3x the
observed non-own wall so a poisoned/stale window can't advertise
arbitrary prices.

    python brain/test_book_own_poison.py
"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import goblin_brain as gb

SCOPE = 'Normal-Alliance'
ITEM = 13928


class OwnPoisonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'Data.lua'
        self.hist = self.root / 'history.json'
        (self.root / 'AppData.lua').write_text('', encoding='utf-8')
        sv = self.root / 'WTF' / 'Account' / '1' / 'SavedVariables'
        sv.mkdir(parents=True)
        self.sv = sv / 'GoblinMind.lua'
        self.tsm = ({SCOPE: {}}, 0, 0, 0)
        fixtures = patch.multiple(
            gb, _backend_cfg=lambda: {}, _backend_req=Mock(),
            _install_uuid=lambda: 'test-install',
            API_STATE_PATH=str(self.root / 'state.json'),
            API_BOOK_PATH=str(self.root / 'book.json'),
            HIST_PATH=str(self.hist),
            SALES_PATH=str(self.root / 'sales.json'),
            HIST_DAILY_PATH=str(self.root / 'daily.json'),
            FILED_PATH=str(self.root / 'filed.json'),
            read_chunks=lambda path: {},
            tsm_items=lambda chunks, realm=None: self.tsm,
            delta_stats=lambda scope, sales=None, scopes=(): {})
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def emit(self, item_row, hist_seed=None, book_t=None):
        if hist_seed is not None:
            self.hist.write_text(json.dumps(
                {SCOPE: {str(ITEM): hist_seed}}), encoding='utf-8')
        self.sv.write_text(
            f'GoblinMindSettings = {{ books = {{ ["{SCOPE}"] = '
            f'{{ t = {book_t or int(time.time())}, items = '
            f'{{ [{ITEM}] = {item_row} }} }} }} }}', encoding='utf-8')
        gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                    root=str(self.root), realm=SCOPE)
        db = gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                 ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][SCOPE]['items'][ITEM]

    def test_history_records_mbx_not_mb(self):
        # own-inclusive mb=100 vs ex-own mbx=555 — the series must
        # take 555 or own asks teach the model their own price
        row = self.emit('{ mb = 100, mbx = 555 }')
        self.assertEqual(row.get('p'), 555)

    def test_own_only_wall_records_no_price(self):
        # mbx=-1 = every ask is ours — there is no market read, the
        # price sample stays nil rather than record our own price
        row = self.emit('{ mb = 100, mbx = -1 }')
        self.assertIsNone(row.get('p'))

    def test_stale_series_capped_by_live_wall(self):
        # a poisoned window (20 samples of ~1g from own posts) vs the
        # live 1128 wall — the emitted model can't advertise >3x
        old = int(time.time()) - 5 * 86400
        seed = [[old + i * 3600, 10152, 60, 9] for i in range(20)]
        row = self.emit('{ mb = 1128, mbx = 1128 }', hist_seed=seed)
        self.assertLessEqual(row.get('p'), 1128 * 3)
        # hist is the long-run anchor and stays uncapped — a high
        # series + low wall is ALSO the dump/reversion shape reset
        # signals bet on; the two are indistinguishable in the data
        self.assertEqual(row.get('hist'), 10152)

    def test_book_row_wins_over_feed(self):
        # demotion: the book row is the market of record — a feed-
        # fresher marketValue (90000) can never overwrite its fields
        now = int(time.time())
        self.tsm = ({SCOPE: {ITEM: {'mkt': 90000}}}, now + 100,
                    now + 100, 0)
        row = self.emit('{ mb = 100, mbx = 100 }')
        self.assertEqual(row.get('mkt'), 100)

    def test_feed_fill_still_wall_bounded(self):
        # a book row sampled >3d ago has no recent of its own — the
        # feed fills it, still under the observed wall, and the wall
        # prefers mbx2 (the price behind a lone dump lot)
        now = int(time.time())
        self.tsm = ({SCOPE: {ITEM: {'mkt': 90000, 'recent': 90000}}},
                    now + 100, now + 100, 0)
        row = self.emit('{ mb = 100, mbx = 100, mbx2 = 800 }',
                        book_t=now - 5 * 86400)
        self.assertEqual(row.get('recent'), 2400)


if __name__ == '__main__':
    unittest.main()
