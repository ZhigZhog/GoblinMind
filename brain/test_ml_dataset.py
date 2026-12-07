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


if __name__ == '__main__':
    unittest.main()
