#!/usr/bin/env python3
"""The emit computes the reset signal in-house from raw fields.

    python brain/test_reset_signal.py
"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import goblin_brain as gb

SCOPE = 'Normal-Alliance'
ITEM = 2008
BOOK_T = 1000


class ResetSignalTests(unittest.TestCase):
    def test_anchor_prefers_long_run_median(self):
        sig = gb.reset_signal({'hist': 1000, 'recent': 400, 'rmkt': 900,
                               'mb': 300, 'sup': 12, 'vel': 6, 'veln': 9})
        self.assertEqual((sig['a'], sig['as']), (1000, 'hist'))
        self.assertEqual((sig['mb'], sig['sup'], sig['vel'], sig['veln']),
                         (300, 12, 6, 9))
        self.assertEqual(sig['below'], 300)
        self.assertEqual(sig['gap'], int(1000 * 0.95 - 300))

    def test_anchor_falls_back_to_region(self):
        sig = gb.reset_signal({'rhist': 800, 'mb': 790})
        self.assertEqual((sig['a'], sig['as']), (800, 'rhist'))
        self.assertNotIn('below', sig)

    def test_no_anchor_no_signal(self):
        self.assertIsNone(gb.reset_signal({'mb': 100, 'sup': 3}))

    def test_tsm_verdict_not_consumed(self):
        chunk_row = {'minBuyout': 200, 'marketValue': 300,
                     'historical': 1000, 'numAuctions': 4}
        with patch.object(gb, 'tsm_items', wraps=gb.tsm_items):
            sig = gb.reset_signal({'hist': chunk_row['historical'],
                                   'mb': chunk_row['minBuyout'],
                                   'sup': chunk_row['numAuctions']})
        # TSM's old rule anchored on marketValue (300): 200 < 255 bargain,
        # ev from p. Ours anchors on the pre-suppression median.
        self.assertEqual(sig['a'], 1000)
        self.assertEqual(sig['gap'], int(1000 * 0.95 - 200))


class ResetEvTests(unittest.TestCase):
    """M.D: ev is the modeled expected profit of the canonical sweep —
    demand-model sell-through over the hold window, undercut-rate
    discounted, unsold carried at salvage."""

    def test_poisson_e_min_bounds(self):
        # lam >> cap → everything sells; lam << cap → ~lam sells
        self.assertAlmostEqual(gb._poisson_e_min(5, 100), 5.0, places=6)
        self.assertAlmostEqual(gb._poisson_e_min(1000, 3), 3.0, places=2)
        self.assertEqual(gb._poisson_e_min(0, 5), 0.0)
        self.assertEqual(gb._poisson_e_min(10, 0), 0.0)
        # huge cap must not iterate — the survival tail truncates
        self.assertAlmostEqual(gb._poisson_e_min(10 ** 9, 4), 4.0, places=2)

    def test_undercut_pairs(self):
        recs = [[0, 100], [1, 90], [2, 95], [3, 95], [4, 80]]
        self.assertEqual(gb._undercut_pairs(recs), (2, 4))
        self.assertEqual(gb._undercut_pairs([]), (0, 0))
        # malformed rows (short records, dicts, junk) are skipped —
        # book_history.json is a local cache and can carry bad rows
        self.assertEqual(gb._undercut_pairs(
            [[0, 100], [1], 'junk', [3, 90], [4, 80]]), (1, 1))

    def test_no_demand_no_ev(self):
        sig = {'a': 1000, 'as': 'hist'}
        gb.reset_ev(sig, {}, 42, {'42:5:300': 4}, (), 100, (3, 10))
        self.assertNotIn('ev', sig)

    def test_full_clear_matches_client_profit_shape(self):
        # demand answers: u=10/day at p=1000 (ref), flat elasticity.
        # lam = 10*(1-uc)*3 — recs carry no undercuts, pool gives the
        # 0.3 prior over 10 pseudo-pairs → uc = 0.3, lam = 21 ≥ qty 20
        # → nearly the whole ladder sells.
        sig = {'a': 1000, 'as': 'hist'}
        it = {'demand': {'u': 10.0, 'e': 0.0, 'p': 1000}}
        gb.reset_ev(sig, it, 42, {'42:5:300': 4}, (), 10, (0, 0))
        # uc = 0.3 (prior), e_sold = E[min(20, Pois(21))] ≈ 19.46
        e_sold = gb._poisson_e_min(20, 10 * 0.7 * 3)
        self.assertAlmostEqual(sig['uc'], 0.3, places=6)
        self.assertEqual(sig['eq'], int(round(e_sold)))
        dep = 10 * 20 * 0.30 * 2
        salvage = 300 * 0.8  # no p10 → 0.8 × basis
        expect = int(e_sold * 1000 * 0.95 - 6000
                     + (20 - e_sold) * salvage - dep)
        self.assertEqual(sig['ev'], expect)
        self.assertGreater(sig['ev'], 0)

    def test_dead_velocity_is_negative_ev(self):
        sig = {'a': 1000, 'as': 'hist'}
        it = {'demand': {'u': 0.01, 'e': 0.0, 'p': 1000}}
        gb.reset_ev(sig, it, 42, {'42:5:300': 4}, (), 10, (0, 0))
        # almost nothing sells → salvage 0.8×basis can't cover the
        # buy-in: an honest negative, the client's +profit hides this
        self.assertLess(sig['ev'], 0)

    def test_undercut_lowers_ev(self):
        lots = {'42:5:300': 4}
        dem = {'u': 10.0, 'e': 0.0, 'p': 1000}
        calm = {'a': 1000, 'as': 'hist'}
        gb.reset_ev(calm, {'demand': dem}, 42, lots,
                    [(i, 100) for i in range(6)], 10, (0, 0))
        choppy = {'a': 1000, 'as': 'hist'}
        gb.reset_ev(choppy, {'demand': dem}, 42, lots,
                    [(0, 100), (1, 80), (2, 95), (3, 70), (4, 90),
                     (5, 60)], 10, (0, 0))
        self.assertGreater(calm['ev'], choppy['ev'])
        self.assertGreater(choppy['uc'], calm['uc'])

    def test_variant_iid_fingerprints_parse_correctly(self):
        # 'v<id>:<sfx>:<lvl>' iids carry their own colons — the old
        # positional split read the iid's own fields as qty/unit
        sig = {'a': 1000, 'as': 'hist'}
        it = {'demand': {'u': 10.0, 'e': 0.0, 'p': 1000}}
        gb.reset_ev(sig, it, 'v42:3:7',
                    {'v42:3:7:5:300': 4,      # qty 5, unit 300 (x4)
                     'v42:3:7:9:200:2': 1,    # + tl bucket rides 4th
                     '43:9:100': 8},          # other item ignored
                    (), 10, (0, 0))
        self.assertEqual(sig['q'], 5 * 4 + 9)
        self.assertEqual(sig['c'], 5 * 300 * 4 + 9 * 200)

    def test_ladder_ignores_lots_at_or_over_anchor(self):
        sig = {'a': 1000, 'as': 'hist'}
        it = {'demand': {'u': 10.0, 'e': 0.0, 'p': 1000}}
        # every lot priced at/above the anchor → nothing to sweep
        gb.reset_ev(sig, it, 42,
                    {'42:5:1000': 4, '42:5:1200': 2, '43:9:300': 8},
                    (), 10, (0, 0))
        self.assertNotIn('ev', sig)


class EmitSchemaTests(unittest.TestCase):
    def test_invalid_signal_does_not_replace_good_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'Data.lua'
            valid = {'items': {1: {'reset': {'a': 1000, 'as': 'hist'}}},
                     'vendorInf': {1: 1}, 'vendorBuy': {1: 50}}
            gb.write_db(valid, out)
            original = out.read_bytes()
            legacy = {2: {'reset': {'below': 300, 'ev': 50, 'maxN': 10}}}
            for bad, path in (
                ({'items': legacy}, 'items[2].reset'),
                ({'realms': {SCOPE: {'items': legacy}}}, f'realms[{SCOPE!r}].items[2].reset'),
                ({'items': {1: {'reset': {'a': float('nan'), 'as': 'hist'}}}}, 'items[1].reset'),
                ({'vendorInf': {1: {'available': True}}}, 'vendorInf'),
                ({'vendorBuy': {'item:1': 50}}, 'vendorBuy'),
            ):
                with self.subTest(path=path):
                    with self.assertLogs(gb.LOG, level='ERROR') as logs:
                        with self.assertRaises(ValueError):
                            gb.write_db({**valid, **bad}, out)
                    self.assertIn(path, logs.output[0])
                    self.assertEqual(out.read_bytes(), original)


class BookEmitResetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'Data.lua'
        (self.root / 'AppData.lua').write_text('', encoding='utf-8')
        sv = self.root / 'WTF' / 'Account' / '1' / 'SavedVariables'
        sv.mkdir(parents=True)
        (sv / 'GoblinMind.lua').write_text(
            f'GoblinMindSettings = {{ books = {{ ["{SCOPE}"] = '
            f'{{ t = {BOOK_T}, items = {{ [{ITEM}] = '
            f'{{ mb = 300, sup = 7 }} }} }} }} }}',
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
            delta_stats=lambda scope, sales=None, scopes=(): {ITEM: {'vel': 20, 'veln': 14}})
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def emitted(self, tsm_by_scope, feed_age=0, realm=None):
        tsm = (tsm_by_scope, feed_age, feed_age, 0)
        with patch.object(gb, 'tsm_items', lambda chunks, realm=None: tsm):
            gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                        root=str(self.root), realm=realm)
        return gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                   ['GoblinMindDB'])['GoblinMindDB']

    def test_book_only_item_gets_signal_without_tsm(self):
        now = int(time.time())
        samples = [[now - d * 86400, 1000] for d in range(10, 4, -1)]
        samples += [[now - h * 3600, 300] for h in (30, 20, 10)]
        (self.root / 'history.json').write_text(
            json.dumps({SCOPE: {str(ITEM): samples}}), encoding='utf-8')
        row = self.emitted({})['realms'][SCOPE]['items'][ITEM]
        sig = row['reset']
        # the dump dragged recent toward 300; the 9-sample median
        # still remembers the pre-suppression 1000
        self.assertEqual((sig['a'], sig['as']), (1000, 'hist'))
        self.assertLess(row['recent'], sig['a'])
        self.assertEqual((sig['mb'], sig['sup'], sig['veln'], sig['below']),
                         (300, 7, 14, 300))

    def test_item_without_anchor_has_no_signal(self):
        row = self.emitted({})['realms'][SCOPE]['items'][ITEM]
        self.assertNotIn('reset', row)

    def test_merged_row_signal_uses_feed_anchor(self):
        feed = {ITEM: {'hist': 1000, 'recent': 900, 'mkt': 950,
                       'reset': {'below': 1, 'ev': 999999}}}
        row = self.emitted({SCOPE: feed}, realm=SCOPE)['realms'][SCOPE]['items'][ITEM]
        sig = row['reset']
        self.assertEqual((sig['a'], sig['as'], sig['mb']), (1000, 'hist', 300))
        self.assertEqual(sig['below'], 300)
        self.assertNotIn('ev', sig)
        self.assertEqual(sig['gap'], int(1000 * 0.95 - 300))

    def test_tsm_only_scope_signal_is_recomputed(self):
        other = 'Other-Horde'
        feed = {ITEM: {'hist': 500, 'mb': 480,
                       'reset': {'below': 480, 'ev': 7}}}
        db = self.emitted({other: feed})
        sig = db['realms'][other]['items'][ITEM]['reset']
        self.assertEqual(sig['a'], 500)
        self.assertNotIn('below', sig)


if __name__ == '__main__':
    unittest.main(verbosity=2)
