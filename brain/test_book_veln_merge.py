#!/usr/bin/env python3
"""veln rides with the delta-engine vel through the TSM backend merge.

    python brain/test_book_veln_merge.py
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import goblin_brain as gb

SCOPE = 'Normal-Alliance'
ITEM = 2008
BOOK_T = 1000


class BookVelnMergeTests(unittest.TestCase):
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
            f'{{ t = {BOOK_T}, items = {{ [{ITEM}] = {{ mb = 100 }} }} }} }} }}',
            encoding='utf-8')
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
            delta_stats=lambda scope, sales=None, scopes=(): {ITEM: {'vel': 234, 'veln': 1}})
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def emitted(self, feed_row, feed_age, scope=SCOPE, *, for_release=False):
        tsm = ({SCOPE: {ITEM: feed_row}}, feed_age, feed_age, 0)
        with patch.object(gb, 'tsm_items', lambda chunks, realm=None: tsm):
            gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                        root=str(self.root), realm=SCOPE, for_release=for_release)
        db = gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                 ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][scope]['items'][ITEM]

    def test_fresher_feed_without_vel_keeps_measured_veln(self):
        row = self.emitted({'mkt': 500}, BOOK_T + 100)
        self.assertEqual((row.get('vel'), row.get('veln')), (234, 1))

    def test_demoted_feed_vel_cannot_drop_measured_veln(self):
        # feed is a coverage-filler — a fresher backend snapshot can
        # never displace the book's own measured velocity
        row = self.emitted({'mkt': 500, 'vel': 200}, BOOK_T + 100)
        self.assertEqual((row.get('vel'), row.get('veln')), (234, 1))

    def test_public_rate_survives_separately_from_the_winning_book_rate(self):
        chunks = {
            ('AUCTIONDB_NON_COMMODITY', SCOPE): {
                'downloadTime': BOOK_T,
                'fields': {1: 'itemString', 2: 'marketValue'},
                'data': {1: {1: ITEM, 2: 500}},
            },
            ('AUCTIONDB_REGION_STAT', 'Forever-US'): {
                'downloadTime': BOOK_T,
                'fields': {1: 'itemString', 2: 'regionSoldPerDay'},
                'data': {1: {1: ITEM, 2: 12}},
            },
        }
        items, *_ = gb.tsm_items(chunks)
        public = items[SCOPE][ITEM]
        self.assertEqual((public['vel'], public['velSource']), (12, 'tsm'))
        row = self.emitted(public, BOOK_T)
        self.assertEqual((row['vel'], row['velSource'], row['tsmVel']),
                         (234, 'market', 12))

    def test_local_release_drops_ledger_rate_and_keeps_only_public_fallback(self):
        sv = self.root / 'WTF' / 'Account' / '1' / 'SavedVariables' / 'GoblinMind.lua'
        with sv.open('a', encoding='utf-8') as fh:
            fh.write('\nGoblinMindLedger = {byChar={["Test-Normal"]={transactions={'
                     f'{{ty="sell",i={ITEM},t={int(time.time())},q=19,u=100}}'
                     '}}}}')
        with patch.object(gb, 'delta_stats', return_value={}):
            watched = self.emitted({'mkt': 500}, BOOK_T)
            self.assertEqual((watched['vel'], watched['velSource']), (19, 'ledger'))
            for fallback in (12, None):
                with self.subTest(fallback=fallback):
                    public = ({'vel': fallback, 'tsmVel': fallback, 'velSource': 'tsm'}
                              if fallback is not None else {})
                    row = self.emitted({'mkt': 500, **public}, BOOK_T, for_release=True)
                    self.assertEqual((row.get('vel'), row.get('velSource')),
                                     (fallback, 'tsm' if fallback is not None else None))
                    self.assertEqual(row['reset'].get('vel'), fallback)

    def test_fresher_book_vel_keeps_measured_veln(self):
        row = self.emitted({'mkt': 500, 'vel': 200}, BOOK_T - 100)
        self.assertEqual((row.get('vel'), row.get('veln')), (234, 1))

    def test_same_faction_realm_does_not_inherit_measured_fields(self):
        sv = self.root / 'WTF' / 'Account' / '2' / 'SavedVariables'
        sv.mkdir(parents=True)
        (sv / 'GoblinMind.lua').write_text(
            'GoblinMindSettings = { books = { ["Other-Alliance"] = '
            f'{{ t = {BOOK_T}, items = {{ [101] = {{ mb = 100 }} }} }} }} }}',
            encoding='utf-8')
        row = self.emitted({'mkt': 500}, BOOK_T + 100, 'Other-Alliance')
        self.assertEqual((row.get('vel'), row.get('veln'), row.get('mb')),
                         (None, None, None))


if __name__ == '__main__':
    unittest.main()
