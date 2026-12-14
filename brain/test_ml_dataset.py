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
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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

    def test_literal_and_faction_dark_aliases_fold(self):
        # 'Realm-Alliance' — the client's literal realm fallback —
        # folds like the empty form; 'REALM-?' (faction API dark)
        # folds by unique same-realm named scope; 'Realm-?' is
        # unkeyable on both axes and stays
        canon = gb.canon_scopes({'Realm-Alliance', REALM,
                                 'CAMWOWUS1Realm5PvE-?', 'Realm-?'})
        self.assertEqual(canon['Realm-Alliance'], REALM)
        self.assertEqual(canon['CAMWOWUS1Realm5PvE-?'], REALM)
        self.assertEqual(canon['Realm-?'], 'Realm-?')
        # a squashed-vs-spaced realm spelling still matches
        spaced = 'CAMWOW US1 Realm 5 PvE-?'
        self.assertEqual(gb.canon_scopes({spaced, REALM})[spaced],
                         REALM)

    def test_neutral_scopes_stay_segregated(self):
        # goblin-house books are their own market: '-Neutral' folds
        # only into a named Neutral scope, never into the faction one
        neutral = 'CAMWOWUS1Realm5PvE-Neutral'
        canon = gb.canon_scopes({'-Neutral', neutral, '-Alliance', REALM})
        self.assertEqual(canon['-Neutral'], neutral)
        self.assertEqual(canon['-Alliance'], REALM)
        self.assertEqual(canon[neutral], neutral)
        # with no named Neutral scope the orphan keeps itself —
        # folding it into the Alliance scope would merge two markets
        self.assertEqual(gb.canon_scopes({'-Neutral', REALM})['-Neutral'],
                         '-Neutral')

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

    def test_ambiguous_alias_reads_no_other_realms_sales(self):
        sales = {'A-Alliance': {'7': [
            [int(gb.time.time()) - 60, 4, 50, 1, 3, 's']]}}
        self.assertEqual(gb.delta_stats(
            '-Alliance', sales, {'A-Alliance', 'B-Alliance'}), {})
        self.assertIn(7, gb.delta_stats('-Alliance', sales, {'A-Alliance'}))

    def test_failed_save_keeps_the_lot_checkpoint(self):
        now = int(gb.time.time())
        gb.delta_record({REALM: {'lotsT': now - 600,
                                 'lots': {'7:4:50:3': 2}}})
        with patch.object(gb, 'save_sale_events', return_value=False):
            gb.delta_record({REALM: {'lotsT': now - 300,
                                     'lots': {'7:4:50:3': 1}}})
        self.assertEqual(self.state['lotsT'][REALM], now - 600)
        gb.delta_record({REALM: {'lotsT': now, 'lots': {'7:4:50:3': 1}}})
        self.assertEqual([e[1:3] for e in self.stored()[REALM]['7']],
                         [[4, 50]])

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


DAY = 86400


class EmitSaleScopeTests(unittest.TestCase):
    def test_unnamed_book_reads_sales_when_only_history_names_its_realm(self):
        with tempfile.TemporaryDirectory() as d:
            root, now = Path(d), int(gb.time.time())
            sv = root / 'WTF' / 'Account' / '1' / 'SavedVariables'
            sv.mkdir(parents=True)
            (sv / 'GoblinMind.lua').write_text(
                'GoblinMindSettings = { books = { ["-Alliance"] = '
                f'{{ t = {now}, items = {{ [7] = {{ mb = 100 }} }} }} }} }}',
                encoding='utf-8')
            (root / 'AppData.lua').write_text('', encoding='utf-8')
            (root / 'history.json').write_text(json.dumps(
                {REALM: {'7': [[now - 3600, 100, 1, 1]]}}))
            (root / 'sales.json').write_text(json.dumps(
                {'-Alliance': {'7': [[now - 60, 4, 50, 1, 3, 's']]}}))
            with patch.multiple(
                    gb, _backend_cfg=lambda: {}, _backend_req=Mock(),
                    _install_uuid=lambda: 'test-install',
                    API_STATE_PATH=str(root / 'state.json'),
                    API_BOOK_PATH=str(root / 'book.json'),
                    HIST_PATH=str(root / 'history.json'),
                    SALES_PATH=str(root / 'sales.json'),
                    HIST_DAILY_PATH=str(root / 'daily.json'),
                    FILED_PATH=str(root / 'filed.json'),
                    read_chunks=lambda path: {},
                    tsm_items=lambda chunks, realm=None: ({}, 0, 0, 0)):
                gb.cmd_book(str(root / 'AppData.lua'),
                            [str(root / 'Data.lua')], root=str(root))
            db = gb._parse_sv_tables(
                (root / 'Data.lua').read_text(encoding='utf-8'),
                ['GoblinMindDB'])['GoblinMindDB']
        # the emitted realms key must canonicalize — the addon's
        # healed GM.Scope() answers REALM, so a '-Alliance' emit would
        # sit unread while the stale named scope answers
        self.assertEqual(db['realms'][REALM]['items'][7].get('veln'), 1)


class TieredRetentionTests(unittest.TestCase):
    NOW = 2000 * DAY + 3600  # an hour into a UTC day

    def test_old_days_roll_into_daily_medians(self):
        old = 1980 * DAY  # 20 days back: past the 14d tier
        hist = {REALM: {'7': [[old + 10, 100, 4, 1], [old + 20, 300, 6, 3],
                              [old + 30, 200, None, 2],
                              [self.NOW - 60, 90, 1, 1]]}}
        daily = {}
        self.assertEqual(gb.roll_book_hist(hist, daily, self.NOW), (3, 1, 0))
        date = gb.time.strftime('%Y-%m-%d', gb.time.gmtime(old))
        self.assertEqual(daily[REALM]['7'], [[date, 200, 5, 3, 3]])
        self.assertEqual(gb.roll_book_hist(hist, daily, self.NOW), (0, 0, 0))
        self.assertEqual(gb.cull_book_hist(hist, self.NOW), 3)
        self.assertEqual(hist[REALM]['7'], [[self.NOW - 60, 90, 1, 1]])

    def test_failed_daily_save_keeps_full_resolution(self):
        old = 1980 * DAY
        recs = [[old + 10, 100, 4, 1], [self.NOW - 60, 90, 1, 1]]
        for saved, left in ((False, recs), (True, recs[1:])):
            hist = {REALM: {'7': list(recs)}}
            with patch.multiple(gb, load_book_daily=lambda _: {},
                                save_book_daily=lambda _: saved):
                gb.tier_book_hist(hist, self.NOW)
            self.assertEqual(hist[REALM]['7'], left)

    def test_partial_day_at_cutoff_stays_full_resolution(self):
        cut_day = (self.NOW - gb.HIST_KEEP) // DAY * DAY
        hist = {REALM: {'7': [[cut_day + 5, 100, 1, 1]]}}
        self.assertEqual(gb.roll_book_hist(hist, {}, self.NOW), (0, 0, 0))
        self.assertEqual(len(hist[REALM]['7']), 1)

    def test_daily_tier_culls_past_90_days(self):
        stale = gb.time.strftime('%Y-%m-%d', gb.time.gmtime(1900 * DAY))
        fresh = gb.time.strftime('%Y-%m-%d', gb.time.gmtime(1950 * DAY))
        daily = {REALM: {'7': [[stale, 1, 1, 1, 1], [fresh, 2, 2, 2, 2]],
                         '8': [[stale, 1, 1, 1, 1]]}}
        self.assertEqual(gb.roll_book_hist({}, daily, self.NOW), (0, 0, 2))
        self.assertEqual(daily, {REALM: {'7': [[fresh, 2, 2, 2, 2]]}})

    def test_rerolled_day_is_not_double_counted(self):
        old = 1980 * DAY
        date = gb.time.strftime('%Y-%m-%d', gb.time.gmtime(old))
        daily = {REALM: {'7': [[date, 100, 1, 1, 1]]}}
        hist = {REALM: {'7': [[old + 5, 999, 9, 9]]}}
        gb.roll_book_hist(hist, daily, self.NOW)
        self.assertEqual(daily[REALM]['7'], [[date, 100, 1, 1, 1]])


LEDGER_SV = """GoblinMindLedger = {
    ["byChar"] = {
        ["Zhig"] = {
            ["transactions"] = {
                { ["i"] = 5498, ["ty"] = "sell", ["u"] = 218,
                  ["t"] = 1795211866, ["q"] = 2,
                  ["x"] = { ["auctionID"] = 148052990 } },
                { ["i"] = 3864, ["ty"] = "buy", ["u"] = 50,
                  ["t"] = 1795211900, ["q"] = 1 },
                { ["i"] = 3864, ["ty"] = "sell", ["u"] = 1220,
                  ["t"] = 1795211925 },
            },
        },
    },
    ["itemStats"] = { [5498] = { ["buyQ"] = 10 } },
}
"""


class LedgerSellTests(unittest.TestCase):
    def test_per_transaction_sells_reach_the_brain(self):
        ledger = gb._parse_sv_tables(LEDGER_SV, ['GoblinMindLedger'])[
            'GoblinMindLedger']
        self.assertEqual(list(gb.ledger_sells(ledger['byChar'])),
                         [('Zhig', 5498, 1795211866, 2, 218),
                          ('Zhig', 3864, 1795211925, 1, 1220)])

from ml import dataset as ds  # noqa: E402
from ml import features as F  # noqa: E402

DAY = 86400
D0 = 20000 * DAY  # a UTC midnight


def _inputs(**kw):
    base = {'hist': {}, 'daily': {}, 'sales': {}, 'sells': {},
            'priors': {}, 'vendor_buy': {}, 'vendor_inf': set(),
            'drops': {}}
    base.update(kw)
    return base


def _col(row, name):
    return row[F.FEATURE_NAMES.index(name)]


def _tgt(row, name):
    return row[F.TARGET_NAMES.index(name)]


class DatasetJoinTests(unittest.TestCase):
    def build(self):
        hist = {REALM: {'5498': [
            [D0 + 3600, 200, 10, 2], [D0 + 7200, 220, 12, 3],
            [D0 + DAY + 3600, 240, 8, 2], [D0 + 2 * DAY + 60, 250, 7, 2]]}}
        daily = {REALM: {'5498': [['1970-01-01', 1, 1, 1, 1]]}}
        sales = {REALM: {'5498': [
            [D0 + 5000, 3, 205, 1, 2, 's'],
            [D0 + 6000, 9, 999, 1, 2, 'i'],
            [D0 + DAY + 100, 2, 230, 1, 2, 's'],
            [D0 + 5 * DAY, 1, 260, 1, 1, 's']]}}
        sells = {5498: [(D0 + DAY + 500, 2, 225)]}
        priors = {REALM: {5498: {'hist': 300, 'rmkt': 280}}}
        return ds.build(_inputs(
            hist=hist, daily=daily, sales=sales, sells=sells,
            priors=priors, priors_t={REALM: D0}, vendor_buy={'5498': 25},
            vendor_inf={5498}, drops={'5498': [{'chance': 2.5}]}), k=3)

    def test_rows_join_book_sales_ledger_statics_and_priors(self):
        out = self.build()
        self.assertEqual([k[1:] for k in out['keys']],
                         [[5498, 0], [5498, 20000], [5498, 20001],
                          [5498, 20002]])
        x, y = out['X'][1], out['Y'][1]
        self.assertEqual(len(x), len(F.FEATURE_NAMES))
        self.assertEqual(_col(x, 'mb_med_1d'), 210)
        self.assertEqual(_col(x, 'mb_last'), 220)
        self.assertEqual(_col(x, 'n_mean_1d'), 2.5)
        self.assertEqual(_col(x, 'sale_units_1d'), 3)  # 'i' excluded
        self.assertEqual(_col(x, 'sale_inconclusive_7d'), 1)
        self.assertEqual(_col(x, 'vendor_buy'), 25)
        self.assertEqual(_col(x, 'vendor_inf'), 1)
        self.assertEqual(_col(x, 'drop_chance_max'), 2.5)
        self.assertEqual(_col(x, 'tsm_hist'), 300)
        self.assertEqual(_tgt(y, 'next_mb'), 240)
        self.assertEqual(_tgt(y, 'units_next_k'), 2)
        self.assertEqual(_tgt(y, 'own_sale_price_next_k'), 225)

    def test_windows_are_trailing_and_labels_stop_at_coverage(self):
        out = self.build()
        x2 = out['X'][2]
        self.assertEqual(_col(x2, 'snaps_1d'), 1)
        self.assertEqual(_col(x2, 'snaps_3d'), 3)
        self.assertEqual(_col(x2, 'sale_units_7d'), 5)
        self.assertEqual(_col(x2, 'own_sold_units_7d'), 2)
        last = out['Y'][3]
        self.assertTrue(last[0] != last[0])  # no later snapshot: NaN
        self.assertTrue(last[1] != last[1])  # past sale coverage: NaN

    def test_priors_only_reach_rows_after_they_were_computed(self):
        out = self.build()
        self.assertTrue(math.isnan(_col(out['X'][0], 'tsm_hist')))
        self.assertEqual(_col(out['X'][1], 'tsm_hist'), 300)
        self.assertEqual(out['meta']['priors_asof'], D0)

    def test_rows_before_sale_coverage_have_no_sale_signal(self):
        out = self.build()
        x0, y0 = out['X'][0], out['Y'][0]  # the 1970 daily row
        for name in ('sale_units_1d', 'sale_units_7d',
                     'sale_inconclusive_7d'):
            self.assertTrue(math.isnan(_col(x0, name)), name)
        self.assertTrue(math.isnan(_tgt(y0, 'units_next_k')))
        self.assertEqual(_tgt(out['Y'][1], 'units_next_k'), 2)

    def test_variant_keys_resolve_to_base_item(self):
        out = ds.build(_inputs(
            hist={REALM: {'v10072:14326:51': [[D0 + 60, 5, 1, 1]]}},
            vendor_buy={'10072': 7}))
        self.assertEqual(out['meta']['items'], ['v10072:14326:51'])
        self.assertEqual(out['keys'], [[0, 10072, 20000]])
        self.assertEqual(_col(out['X'][0], 'vendor_buy'), 7)

    def test_daily_only_scope_and_missing_drop_chance(self):
        out = ds.build(_inputs(
            hist={'Empty-Horde': {}},
            daily={REALM: {'5498': [['2024-10-04', 20, 10, 1, 2]]}},
            drops={'5498': [{'chance': None}, {'chance': 2.5}]}))
        self.assertEqual(out['meta']['scope'], REALM)
        self.assertEqual(len(out['X']), 1)
        self.assertEqual(_col(out['X'][0], 'drop_chance_max'), 2.5)

    def test_canonical_priors_win_regardless_of_input_order(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'Data.lua'
            scopes = [
                f'["{REALM}"]={{dataAge=200,items={{[5498]={{hist=30}}}}}}',
                '["-Alliance"]={dataAge=100,items={[5498]={hist=90}}}',
            ]
            for rows in (scopes, scopes[::-1]):
                path.write_text('GoblinMindDB = {realms={' + ','.join(rows)
                                + '}}', encoding='utf-8')
                inputs = ds.load_inputs(td)
                self.assertEqual(inputs['priors'], {REALM: {5498: {'hist': 30}}})
                self.assertEqual(inputs['priors_t'], {REALM: 200})

    def test_write_emits_arrays_and_manifest(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy not installed')
        with tempfile.TemporaryDirectory() as td:
            meta = ds.write(self.build(), td)
            self.assertEqual(meta['shapes']['X'], [4, len(F.FEATURE_NAMES)])
            self.assertEqual(np.load(os.path.join(td, 'Y.npy')).shape,
                             (4, len(F.TARGET_NAMES)))
            with open(os.path.join(td, 'features.json')) as fh:
                self.assertEqual([f['name'] for f in json.load(fh)['features']],
                                 F.FEATURE_NAMES)


BUNDLE = os.environ.get('GOBLIN_ML_DATA')


@unittest.skipUnless(BUNDLE and os.path.isdir(BUNDLE),
                     'set GOBLIN_ML_DATA to the local training bundle')
class BundleSliceTests(unittest.TestCase):
    """The join, scope fold and tiered cull on a 25-item slice of the
    real bundle, written to a temp dir (never into the repo)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(BUNDLE, 'book_history.json')) as fh:
            hist = json.load(fh)
        with open(os.path.join(BUNDLE, 'api_state.json')) as fh:
            sales = json.load(fh).get('sales') or {}
        pool = sorted(((len(v), k) for s in hist.values()
                       for k, v in s.items() if v), reverse=True)
        cls.items = sorted({k for _, k in pool[:25]})
        cls.hist = {s: {k: v[k] for k in cls.items if k in v}
                    for s, v in hist.items()}
        cls.sales = {s: {k: v[k] for k in cls.items if k in v}
                     for s, v in sales.items()}
        cls.td = tempfile.TemporaryDirectory()
        for name, obj in (('book_history.json', cls.hist),
                          ('sale_events.json', cls.sales)):
            with open(os.path.join(cls.td.name, name), 'w') as fh:
                json.dump(obj, fh)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_slice_folds_into_one_scope_without_loss(self):
        raw = sum(len(v) for s in self.hist.values() for v in s.values())
        inputs = ds.load_inputs(self.td.name)
        self.assertEqual(list(inputs['hist']), [REALM])
        self.assertEqual(sum(len(v) for v in inputs['hist'][REALM].values()),
                         raw)

    def test_slice_join_matches_raw_counts(self):
        out = ds.build(ds.load_inputs(self.td.name))
        hist = ds.load_inputs(self.td.name)['hist'][REALM]
        days = {(k, r[0] // DAY) for k, v in hist.items() for r in v}
        self.assertEqual(len(out['X']), len(days))
        self.assertEqual(sorted(out['meta']['items']), self.items)
        for x in out['X']:
            self.assertEqual(len(x), len(F.FEATURE_NAMES))
            self.assertGreater(_col(x, 'mb_last'), 0)

    def test_slice_tiered_cull_is_lossless_and_idempotent(self):
        hist = ds.load_inputs(self.td.name)['hist']
        now = max(r[0] for v in hist[REALM].values() for r in v) + 20 * DAY
        before = sum(len(v) for v in hist[REALM].values())
        daily = {}
        rolled, written, _ = gb.roll_book_hist(hist, daily, now)
        self.assertEqual(rolled, before)
        self.assertEqual(sum(r[4] for v in daily[REALM].values() for r in v),
                         before)
        again = gb.roll_book_hist(hist, daily, now)
        self.assertEqual(again[:2], (0, 0))


class TrainScaffoldTests(unittest.TestCase):
    def test_missing_numpy_is_a_cli_error_without_traceback(self):
        from ml import train
        with patch.object(train, 'load', side_effect=ModuleNotFoundError(
                "No module named 'numpy'", name='numpy')):
            with self.assertRaisesRegex(SystemExit, 'ml-train requires numpy'):
                gb._run_ml_train(['--data', '.', '--dry-run'])

    def test_top_level_help_lists_ml_train(self):
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with patch.object(sys, 'argv', ['goblin_brain.py', '--help']):
            with redirect_stdout(output), self.assertRaises(SystemExit) as exc:
                gb.main()
        self.assertEqual(exc.exception.code, 0)
        self.assertIn('ml-train', output.getvalue())

    def test_watcher_import_stays_stdlib(self):
        import subprocess
        code = ('import sys, goblin_brain; '
                "bad = {'numpy', 'torch', 'ml'} & set(sys.modules); "
                'sys.exit(sorted(bad) or 0)')
        r = subprocess.run([sys.executable, '-c', code],
                           cwd=os.path.dirname(os.path.abspath(__file__)),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_normalize_matches_transform(self):
        stats = {'mb_last': {'transform': 'log1p', 'mean': 1.0, 'std': 2.0},
                 'dow': {'transform': 'none', 'mean': 3.0, 'std': 1.0}}
        out = F.normalize([99.0, 5.0], stats, ['mb_last', 'dow'])
        self.assertAlmostEqual(out[0], (math.log1p(99.0) - 1.0) / 2.0)
        self.assertEqual(out[1], 2.0)
        self.assertTrue(math.isnan(F.normalize([None], stats, ['dow'])[0]))

    def test_dry_run_writes_nothing_and_train_exports_stubs(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy not installed')
        from ml import train
        with tempfile.TemporaryDirectory() as td:
            ds.write(DatasetJoinTests().build(), td)
            out = os.path.join(td, 'ml_models.json')
            lines = []
            self.assertIsNone(train.run(td, out, dry_run=True,
                                        log=lines.append))
            self.assertFalse(os.path.exists(out))
            self.assertIn('dry run', lines[-1])
            art = train.run(td, out, only=['demand'], log=lines.append, record=False)
            with open(out) as fh:
                self.assertEqual(json.load(fh), art)
            self.assertEqual(set(art), {'model_v', 'trained_t', 'metrics',
                                        'weights', 'provenance',
                                        'codename'})
            self.assertEqual(art['metrics']['rows'], 4)
            # demand is implemented now — a 4-row fixture is under the
            # 1000-label floor, so it refuses rather than stubbing
            self.assertEqual({m['status'] for m in
                              art['metrics']['models'].values()},
                             {'refused'})
            self.assertEqual(set(art['weights']['norm']),
                             set(F.FEATURE_NAMES))
            fitted = dict(art, weights={'value': {'scope': REALM}})
            Path(out).write_text(json.dumps(fitted), encoding='utf-8')
            original = Path(out).read_bytes()
            self.assertIsNone(train.run(td, out, only=['demand'], log=lines.append, record=False))
            self.assertEqual(Path(out).read_bytes(), original)
            self.assertIn('existing artifact left unchanged', lines[-1])


class ModelArtifactTests(unittest.TestCase):
    def load(self, body):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'ml_models.json')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(body if isinstance(body, str) else json.dumps(body))
            with patch.object(gb, 'ML_MODELS_PATH', path),                     patch.dict(gb._ML_CACHE, clear=True):
                return gb.load_ml_models()

    def test_shipped_stub_is_accepted(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               'ml_models.json'), encoding='utf-8') as fh:
            stub = json.load(fh)
        self.assertEqual(stub['model_v'], gb.ML_MODEL_V)
        self.assertEqual(self.load(stub), stub)

    def test_unknown_or_malformed_artifacts_are_refused(self):
        good = {'model_v': gb.ML_MODEL_V, 'trained_t': 1, 'metrics': {},
                'weights': {}}
        with self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load(dict(good, model_v=99)))
        with self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load(dict(good, model_v=4)))
        with patch.object(gb, 'ML_MODEL_V', 1), self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load(dict(good, model_v=True)))
        with self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load({'model_v': gb.ML_MODEL_V}))
        with self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load('{not json'))
        with self.assertLogs(gb.LOG, 'WARNING'):
            self.assertIsNone(self.load([1]))

    def test_missing_artifact_is_heuristics_only(self):
        with patch.object(gb, 'ML_MODELS_PATH', os.path.join(
                tempfile.gettempdir(), 'no-such-ml_models.json')):
            self.assertIsNone(gb.load_ml_models())

    def test_export_writes_the_contract_version(self):
        from ml import export
        art = export.artifact({'norm': {}}, {'rows': 0}, trained_t=5)
        self.assertEqual(art, {'model_v': gb.ML_MODEL_V, 'trained_t': 5,
                               'metrics': {'rows': 0},
                               'weights': {'norm': {}},
                               'codename': export.CODENAME})
        self.assertEqual(self.load(art), art)
        with tempfile.TemporaryDirectory() as td,                 self.assertRaises(ValueError):
            export.write(dict(art, metrics={'mae': float('nan')}),
                         os.path.join(td, 'm.json'))


if __name__ == '__main__':
    unittest.main()
