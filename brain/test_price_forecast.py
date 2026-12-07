#!/usr/bin/env python3
"""Fit, chronological validation, and book-emit checks for the price forecast."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import goblin_brain as gb
import price_forecast as pf
from sim.backtest_price_forecast import NOW, SCOPE, replay, synthetic_history


class PriceForecastTests(unittest.TestCase):
    def test_as_of_features_and_rolling_cutoffs(self):
        history = synthetic_history()
        examples, _ = pf.examples_and_current(history, NOW, gb._market_value)
        first = str(min(map(int, history)))
        earliest = min(e.t for e in examples)
        source = {first: [row for row in history[first] if row[0] <= earliest]}
        past, current = pf.examples_and_current(source, earliest, gb._market_value)
        self.assertTrue(all(e.target_t <= earliest for e in past))
        self.assertEqual(next(e.x for e in examples if e.t == earliest),
                         current[first][2])
        seen = []

        def record(train):
            seen.append(max(e.target_t for e in train))
            return fit(train)

        fit = pf.fit
        with patch.object(pf, 'fit', side_effect=record):
            result = pf.backtest(examples, NOW)
        days = sorted({e.t // pf.DAY * pf.DAY for e, _ in result.cases})
        self.assertEqual(len(seen), pf.FOLDS)
        self.assertTrue(all(label < day for label, day in zip(seen, days)))
        self.assertTrue(result.accepted)
        self.assertLess(replay(result.cases, True)[1],
                        replay(result.cases, False)[1])

    def test_fit_requires_coverage_and_beats_both_baselines(self):
        history = synthetic_history()
        history['stale'] = [r for r in history['100'] if r[0] < NOW]
        history['sparse'] = history['100'][-2:]
        prices, meta = pf.forecast(history, NOW, gb._market_value)
        self.assertEqual(set(prices), {str(i) for i in range(100, 116)})
        self.assertEqual(meta['items'], len(prices))
        self.assertEqual(prices['100'][1], NOW + pf.DAY)
        self.assertGreater(prices['100'][0], history['100'][-1][1])
        self.assertLess(prices['101'][0], history['101'][-1][1])
        self.assertEqual(pf.forecast({'100': history['100']},
                                     NOW, gb._market_value), ({}, None))
        flat = {iid: [[r[0], 500, *r[2:]] for r in rows]
                for iid, rows in synthetic_history().items()}
        examples, _ = pf.examples_and_current(flat, NOW, gb._market_value)
        result = pf.backtest(examples, NOW)
        self.assertEqual(result.folds, pf.FOLDS)
        self.assertEqual(result.persistence_mae, 0)
        self.assertEqual(pf.forecast(flat, NOW, gb._market_value), ({}, None))

    def test_book_emit_and_fallback(self):
        history = synthetic_history()
        history['999'] = history['100'][-2:]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sv_path = root / 'GoblinMind.lua'
            out = root / 'Data.lua'
            items = {int(iid): {'mb': samples[-1][1], 'sup': samples[-1][2],
                                'n': samples[-1][3]}
                     for iid, samples in history.items()}
            settings = {'books': {SCOPE: {'t': NOW, 'items': items}}}
            sv_path.write_text('GoblinMindSettings = ' + gb._enc(settings),
                               encoding='utf-8')
            with patch.multiple(gb, HIST_PATH=str(root / 'history.json'),
                                API_STATE_PATH=str(root / 'state.json'),
                                API_BOOK_PATH=str(root / 'book.json'),
                                FILED_PATH=str(root / 'filed.json')), \
                    patch.object(gb, '_backend_cfg', return_value={}), \
                    patch.object(gb.time, 'time', return_value=NOW):
                for store, expected in (({SCOPE: history}, True), ({}, False)):
                    gb.save_book_hist(store)
                    gb.cmd_book(str(sv_path), [str(out)], root=str(root))
                    db = gb._parse_sv_tables(
                        out.read_text(encoding='utf-8'), ['GoblinMindDB']
                    )['GoblinMindDB']
                    scope = db['realms'][SCOPE]
                    self.assertEqual('forecast' in scope, expected)
                    self.assertEqual('f' in scope['items'][101], expected)
                    self.assertNotIn('f', scope['items'][999])
                    if expected:
                        self.assertEqual(scope['forecast']['items'], 16)
                        self.assertEqual(scope['forecast']['version'], pf.VERSION)
                        self.assertEqual(scope['items'][101]['ft'], NOW + pf.DAY)
                        self.assertEqual(db['items'][101]['f'],
                                         scope['items'][101]['f'])


if __name__ == '__main__':
    unittest.main()
