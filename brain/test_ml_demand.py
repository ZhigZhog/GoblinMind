"""Demand-model emit: frozen synthetic artifact through the stdlib emit."""
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import goblin_brain as gb
from demand_model import FEATURES, MAX_MODEL_AGE, Predictor
from ml import export

SCOPE = 'Test-Alliance'
NOW = 1798000000
ITEM = 2008


def weights(units=30., price=150., scope=SCOPE, elasticity=-1.):
    """Synthetic model: heads answer log1p(units) / log1p(price)
    constants regardless of input."""
    return {
        'scope': scope, 'k': 3, 'hidden': 1,
        'elasticity': elasticity, 'shrink': 4.0,
        'norm': {n: {'transform': 'none', 'mean': 0., 'std': 1.}
                 for n in FEATURES},
        'first': [[0.] * (len(FEATURES) + 1)],
        'last': [[math.log1p(units)] + [0.] * 1,
                 [math.log1p(price)] + [0.] * 1],
    }


class DemandEmitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sv = self.root / 'GoblinMind.lua'
        self.feed = self.root / 'AppData.lua'
        self.out = self.root / 'Data.lua'
        self.artifact = self.root / 'ml_models.json'
        self.feed.touch()
        os.utime(self.feed, (NOW - 60, NOW - 60))
        for p in (patch.dict(gb._ML_CACHE, clear=True),
                  patch.object(gb.time, 'time', return_value=NOW),
                  patch.multiple(
                      gb, ML_MODELS_PATH=self.artifact,
                      HIST_PATH=str(self.root / 'missing-history.json'),
                      SALES_PATH=str(self.root / 'missing-sales.json'),
                      HIST_DAILY_PATH=str(self.root / 'missing-daily.json'),
                      API_BOOK_PATH=str(self.root / 'missing-apibook.json'),
                      API_STATE_PATH=str(self.root / 'missing-state.json'),
                      backend_upload_books=lambda *a, **k: None,
                      load_vendor_inf=lambda: {1: 1},
                      load_drop_sources=lambda: {1: []},
                      load_vendor_buy=lambda _p: {},
                      read_chunks=lambda _: [])):
            p.start()
            self.addCleanup(p.stop)

    def emit(self, *, model=None, sell=None, events=None, scope=SCOPE,
             trained=NOW - 100, lots=None, budget=False, release=True, mbx=None,
             public_vel=None):
        ledger = ''
        if sell:
            t, q, u = sell
            ledger = (f'GoblinMindLedger = {{byChar={{["A-Realm"]='
                      f'{{transactions={{{{ty="sell",i={ITEM},t={t},'
                      f'q={q},u={u}}}}}}}}}}}')
        if events is not None:
            (self.root / 'missing-sales.json').write_text(
                json.dumps({scope: {str(ITEM): events}}), encoding='utf-8')
        lots_lua = ''
        if lots:
            pairs = ','.join(f'["{fp}"]={n}' for fp, n in lots.items())
            lots_lua = f',lots={{{pairs}}}'
        budget_lua = ''
        if budget:
            budget_lua = (f'riskBudget=0.4,wealthHist={{{{t={NOW},g=50000,'
                          f'c="A"}}}},')
        non_own = '' if mbx is None else f',mbx={mbx}'
        self.sv.write_text(
            f'GoblinMindSettings = {{{budget_lua}books={{["{scope}"]='
            f'{{t={NOW - 1},items={{[{ITEM}]={{mb=100,sup=4,n=1{non_own}}}}}'
            f'{lots_lua}}}}}}}\n{ledger}',
            encoding='utf-8')
        art = export.artifact(
            {'demand': model if model is not None else weights()}, {},
            trained_t=trained)
        self.artifact.write_text(json.dumps(art), encoding='utf-8')
        prior = {'p': 200, 'mkt': 200, 'hist': 190}
        if public_vel is not None:
            prior.update(vel=public_vel, tsmVel=public_vel, velSource='tsm')
        tsm = ({scope: {ITEM: prior}},
               NOW - 60, NOW - 60, 0)
        with patch.object(gb, 'tsm_items', return_value=tsm):
            gb.cmd_book(str(self.feed), [str(self.out)], realm=scope,
                        sources=gb._sv_sources([str(self.sv)]),
                        for_release=release)
        db = gb.load_sv_tables(self.out, ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][scope]

    def test_demand_fields_emit_with_model(self):
        row = self.emit(release=False)['items'][ITEM]
        self.assertEqual(row['demand'],
                         {'u': 10.0, 'e': -1.0, 'p': 100})
        # no side produced a vel, so none is emitted — the model's
        # units/day only rides inside `demand` until our data wins
        self.assertNotIn('vel', row)
        self.assertNotIn('veln', row)

    def test_local_release_demand_replaces_public_fallback_without_a_market_rate(self):
        for fallback, veln in ((12, 5), (None, 4)):
            with self.subTest(fallback=fallback):
                row = self.emit(sell=(NOW - 10, 19, 100),
                                model=weights() | {'shrink': veln},
                                public_vel=fallback)['items'][ITEM]
                self.assertEqual(row['demand']['u'], 10)
                self.assertEqual((row.get('vel'), row.get('veln'), row.get('velSource')),
                                 (10, veln, 'demand'))

    def test_posterior_blends_sale_events(self):
        # confident delta-engine events make our vel win the feed
        # race; the posterior shrinks the empirical rate toward the
        # pooled prior (1 event = mostly prior)
        row = self.emit(events=[[NOW - 50, 8, 150, 2, 3]])['items'][ITEM]
        # emp: 8u/7d, n=1, shrink 4 -> (1*(8/7) + 4*10)/5
        self.assertAlmostEqual(row['vel'], 41.1429 / 5, places=3)
        self.assertEqual(row['veln'], 5.0)
        self.assertEqual(row['demand']['p'], 100)

    def test_local_release_uses_public_rate_when_plan_velocity_would_cap_demand(self):
        for units, expected in ((1.8, (12, None, 'tsm')),
                                (1.5, (0.5, 4, 'demand'))):
            with self.subTest(units=units):
                row = self.emit(model=weights(units=units), public_vel=12)['items'][ITEM]
                self.assertAlmostEqual(row['demand']['u'], units / 3)
                self.assertEqual((row.get('vel'), row.get('veln'), row.get('velSource')),
                                 expected)

    def test_demand_uses_the_non_own_history_price(self):
        row = self.emit(mbx=150)['items'][ITEM]
        self.assertEqual(row['mb'], 100)
        self.assertEqual(row['demand']['p'], 150)
        self.assertNotIn('demand', self.emit(mbx=-1)['items'][ITEM])

    def test_no_demand_weights_falls_back(self):
        self.sv.write_text(
            f'GoblinMindSettings = {{books={{["{SCOPE}"]={{t={NOW - 1},'
            f'items={{[{ITEM}]={{mb=100,sup=4,n=1}}}}}}}}}}',
            encoding='utf-8')
        art = export.artifact({}, {}, trained_t=NOW - 100)
        self.artifact.write_text(json.dumps(art), encoding='utf-8')
        tsm = ({SCOPE: {ITEM: {'p': 200, 'mkt': 200}}}, NOW - 60, NOW - 60, 0)
        with patch.object(gb, 'tsm_items', return_value=tsm):
            gb.cmd_book(str(self.feed), [str(self.out)], realm=SCOPE,
                        sources=gb._sv_sources([str(self.sv)]),
                        for_release=True)
        db = gb.load_sv_tables(self.out, ['GoblinMindDB'])['GoblinMindDB']
        row = db['realms'][SCOPE]['items'][ITEM]
        self.assertNotIn('demand', row)

    def test_plan_never_serializes_in_release(self):
        # plan.b is the account's gold budget — the release Data.lua
        # keeps install state private, so the plan can't ride along
        # even when every solver input is present
        args = dict(events=[[NOW - 50, 8, 150, 2, 3]],
                    lots={f'{ITEM}:5:50': 4}, budget=True)
        watch = self.emit(**args, release=False)
        self.assertIn('plan', watch)
        self.assertEqual(watch['plan']['b'], 20000)
        self.assertEqual(watch['plan']['p'][1]['i'], ITEM)
        release = self.emit(**args, release=True)
        self.assertNotIn('plan', release)
        self.assertIn('reset', release['items'][ITEM])

    def test_refusals(self):
        for options in ({'model': weights(scope='Other-Alliance')},
                        {'model': weights(scope='x', units=0.)},
                        {'trained': NOW - MAX_MODEL_AGE}):
            with self.subTest(options=options):
                row = self.emit(**options)['items'][ITEM]
                self.assertNotIn('demand', row)


class PredictorContractTests(unittest.TestCase):
    def test_malformed_weights_raise(self):
        for bad in ({}, {'scope': ''}, weights() | {'hidden': 0},
                    weights() | {'elasticity': 1.},
                    weights() | {'shrink': 0.},
                    weights() | {'norm': {}},
                    weights() | {'first': [[0.]]}):
            with self.subTest(bad=bad):
                self.assertRaises((TypeError, KeyError, ValueError),
                                  Predictor, bad)

    def test_infer_contract(self):
        p = Predictor(weights())
        self.assertIsNone(p.infer('Wrong-Alliance', [1.] * 36))
        self.assertIsNone(p.infer(SCOPE, None))
        out = p.infer(SCOPE, [0.] * 15 + [100.] + [0.] * 20)
        self.assertEqual(set(out), {'vel', 'veln', 'demand'})
        self.assertEqual(set(out['demand']), {'u', 'e', 'p'})

    def test_infer_clamps_degenerate_price_head(self):
        # an unbounded p_hat on a degenerate artifact must clamp
        # before expm1 — not raise OverflowError into the emit
        model = weights()
        model['last'][1][0] = 710.     # p_hat head → expm1 overflows
        row = [0.] * 15 + [None] + [0.] * 20   # no mb_last → p_hat path
        out = Predictor(model).infer(SCOPE, row)
        self.assertIsNotNone(out)
        self.assertLess(out['demand']['p'], 1e15)


if __name__ == '__main__':
    unittest.main()
