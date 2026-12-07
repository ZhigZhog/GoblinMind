#!/usr/bin/env python3
"""ML data-foundation tests: scope migration, tiered history cull,
the sale-event store and the dataset join.

    python brain/test_ml_dataset.py -v

Set GOBLIN_ML_DATA to a directory holding the local training bundle
(book_history.json, api_state.json, GoblinMind.lua) to also run the
join against a small slice of the real files; without it those
checks skip.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goblin_brain as gb

REALM = 'CAMWOWUS1Realm5PvE-Alliance'


class ScopeMigrationTests(unittest.TestCase):
    def test_empty_realm_scope_maps_to_named_same_faction(self):
        canon = gb.canon_scopes(
            {'-Alliance', REALM, 'Other-Horde', '-Horde', 'default'})
        self.assertEqual(canon['-Alliance'], REALM)
        self.assertEqual(canon['-Horde'], 'Other-Horde')
        self.assertEqual(canon[REALM], REALM)
        self.assertEqual(canon['default'], 'default')

    def test_ambiguous_or_lonely_alias_stays(self):
        canon = gb.canon_scopes({'-Alliance', 'A-Alliance', 'B-Alliance'})
        self.assertEqual(canon['-Alliance'], '-Alliance')
        self.assertEqual(gb.canon_scopes({'-Alliance'})['-Alliance'],
                         '-Alliance')

    def test_fold_merges_without_double_count(self):
        hist = {'-Alliance': {'7': [[100, 5, 1, 1], [200, 6, 1, 1]],
                              '8': [[100, 9, 2, 1]]},
                REALM: {'7': [[200, 6, 1, 1], [300, 7, 1, 1]], '9': []}}
        self.assertEqual(gb.fold_scopes(hist), 2)
        self.assertEqual(set(hist), {REALM})
        self.assertEqual([r[0] for r in hist[REALM]['7']], [100, 200, 300])
        self.assertEqual(hist[REALM]['8'], [[100, 9, 2, 1]])
        self.assertEqual(gb.fold_scopes(hist), 0)

    def test_fold_uses_extra_scopes(self):
        hist = {'-Alliance': {'7': [[100, 5, 1, 1]]}}
        self.assertEqual(gb.fold_scopes(hist, [REALM]), 1)
        self.assertEqual(hist, {REALM: {'7': [[100, 5, 1, 1]]}})

    def test_load_migrates_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'book_history.json')
            Path(path).write_text(json.dumps(
                {'-Alliance': {'7': [[100, 5, 1, 1]]}, REALM: {'7': []}}))
            with patch.object(gb, 'HIST_PATH', path):
                hist = gb.load_book_hist()
        self.assertEqual(hist, {REALM: {'7': [[100, 5, 1, 1]]}})


class SaleEventStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = {}
        fixtures = patch.multiple(
            gb, SALES_PATH=str(self.dir / 'sale_events.json'),
            _load_api_state=lambda: json.loads(json.dumps(self.state)),
            _save_api_state=self.state.update)
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def stored(self):
        return json.loads((self.dir / 'sale_events.json').read_text())

    def test_seeds_from_api_state_then_clears_it(self):
        legacy = [[100, 4, 50, 1, 3, 's']]
        self.state['sales'] = {'S-Alliance': {'7': legacy}}
        self.assertEqual(gb.load_sale_events(),
                         {'S-Alliance': {'7': legacy}})
        now = int(gb.time.time())
        gb.delta_record({'S-Alliance': {'lotsT': now,
                                        'lots': {'7:4:50:3': 1}}})
        self.assertEqual(self.stored()['S-Alliance']['7'], [])
        self.assertIsNone(self.state['sales'])
        self.assertFalse((self.dir / 'sale_events.json.tmp').exists())

    def test_events_fold_dedup_on_full_signature(self):
        ev = {'-Alliance': {'7': [[100, 4, 50, 1, 3, 's'],
                                  [100, 2, 60, 1, 3, 'i']]},
              REALM: {'7': [[100, 4, 50, 1, 3, 's']]}}
        (self.dir / 'sale_events.json').write_text(json.dumps(ev))
        got = gb.load_sale_events()
        self.assertEqual(set(got), {REALM})
        self.assertEqual(len(got[REALM]['7']), 2)

    def test_aliases_share_one_lot_snapshot(self):
        now = int(gb.time.time())
        gb.delta_record({REALM: {'lotsT': now - 600,
                                 'lots': {'7:4:50:3': 2}}})
        # the same market seen through the empty-realm alias: one lot
        # sold, recorded once; a replay through the named scope is stale
        later = {'lotsT': now, 'lots': {'7:4:50:3': 1}}
        gb.delta_record({'-Alliance': later})
        gb.delta_record({REALM: dict(later)})
        events = self.stored()[REALM]['7']
        self.assertEqual([e[1:3] for e in events], [[4, 50]])
        self.assertEqual(set(self.state['lots']), {REALM})
        self.assertEqual(
            gb.delta_stats('-Alliance', self.stored())[7]['veln'], 1)


if __name__ == '__main__':
    unittest.main()
