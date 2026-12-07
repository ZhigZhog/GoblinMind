"""Value replay and the stdlib book emit, using a synthetic frozen model."""
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import goblin_brain as gb
from ml import backtest, export, train
from value_model import FEATURES, MAX_MODEL_AGE

SCOPE = 'Test-Alliance'
NOW = 1796500000
ITEM = 2008


def weights():
    return {
        'scope': SCOPE, 'features': list(FEATURES[:-2]), 'hidden': 1,
        'stats': [[0, 1, -10, 10] for _ in FEATURES[:-2]],
        'first': [[0] * (len(FEATURES) - 1)],
        'last': [[math.log(p), 0] for p in (0.8, 1.1, 1.4)],
    }


class ValueEmitTests(unittest.TestCase):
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
                      HIST_PATH=self.root / 'missing-history.json',
                      SALES_PATH=self.root / 'missing-sales.json',
                      load_vendor_inf=lambda: {1: 1},
                      load_drop_sources=lambda: {1: []}, read_chunks=lambda _: [])):
            p.start()
            self.addCleanup(p.stop)

    def emit(self, *, age=60, mb=100, supply='sup=4,', scope=SCOPE,
             trained=NOW - 100, model=None):
        self.sv.write_text(
            f'GoblinMindSettings = {{books={{["{scope}"]={{t={NOW - 1},'
            f'items={{[{ITEM}]={{mb={mb},{supply}n=1}}}}}}}}}}',
            encoding='utf-8')
        art = export.artifact({'value': weights() if model is None else model},
                              {}, trained_t=trained)
        self.artifact.write_text(json.dumps(art), encoding='utf-8')
        tsm = ({SCOPE: {ITEM: {'p': 200, 'mkt': 200, 'hist': 190}}},
               NOW - age, NOW - age, 0)
        with patch.object(gb, 'tsm_items', return_value=tsm):
            gb.cmd_book(str(self.feed), [str(self.out)], realm=SCOPE,
                        sources=gb._sv_sources([str(self.sv)]), for_release=True)
        db = gb.load_sv_tables(self.out, ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][scope]['items'][ITEM]

    def test_quantiles_and_legacy_value_fields(self):
        row = self.emit()
        self.assertEqual([row[k] for k in ('p10', 'p50', 'p90')], [80, 110, 140])
        self.assertEqual([row[k] for k in ('p', 'mkt', 'hist', 'recent')],
                         [110] * 4)
        self.assertEqual((row['mb'], row['sup']), (100, 4))

    def test_abstention_keeps_existing_price_fields(self):
        for options, expected in (
                ({'supply': ''}, 100),
                ({'supply': 'sup=999999,'}, 100),  # out of training support
                ({'scope': 'Other-Alliance'}, 100),
                ({'trained': NOW - MAX_MODEL_AGE}, 100),
                ({'model': {'scope': SCOPE}}, 100),
                ({'age': 0}, 200)):  # fresher TSM remains authoritative
            with self.subTest(options=options):
                row = self.emit(**options)
                self.assertEqual(row['p'], expected)
                self.assertEqual(row['p'], row['mkt'])
                self.assertFalse({'p10', 'p50', 'p90'} & row.keys())

    def test_missing_trained_prior_abstains(self):
        model = weights()
        model['features'].append('rmkt_ratio')
        model['stats'].append([0, 1, -10, 10])
        model['first'][0].append(0)
        row = self.emit(model=model)
        self.assertEqual(row['p'], 100)
        self.assertNotIn('p90', row)


class ValueBacktestTests(unittest.TestCase):
    def test_features_and_split_do_not_read_future(self):
        inputs = {
            'hist': {SCOPE: {str(ITEM): [[70, 100, 4], [80, 120, 4],
                                        [90, 140, 6], [110, 150, 10],
                                        [120, 160, 20], [130, 170, 20]]}},
            'priors': {SCOPE: {ITEM: {'hist': 150}}},
            'priors_t': {SCOPE: 100},
            'vendor_inf': set(), 'drops': {},
        }
        rows = list(backtest.examples(inputs, SCOPE))
        self.assertEqual((rows[0].row[0], rows[0].target, rows[0].heuristic),
                         (100, 120, 100))
        self.assertIsNone(rows[2].row[1][-2])
        self.assertIsNotNone(rows[3].row[1][-2])
        fit, holdout, cutoff, end = backtest.split(rows)
        self.assertEqual(([e.label_at for e in fit], [e.at for e in holdout],
                          cutoff, end), ([80, 90, 110], [120], 115, 130))

    def test_failed_gate_does_not_replace_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / 'ml_models.json'
            out.write_text('last-good', encoding='utf-8')
            (root / 'book_history.json').touch()
            with patch.object(backtest, 'run',
                              return_value=(None, {'accepted': False}, 'FAIL')):
                with self.assertRaisesRegex(ValueError, 'holdout gate failed'):
                    train.run(td, out, device='cpu', log=lambda _: None)
            self.assertEqual(out.read_text(encoding='utf-8'), 'last-good')

    def test_passed_gate_exports_the_frozen_model(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / 'nested' / 'models' / 'ml_models.json'
            (root / 'book_history.json').touch()
            metrics = {'accepted': True}
            with patch.object(backtest, 'run',
                              return_value=(weights(), metrics, 'PASS')):
                art = train.run(td, out, device='cpu', log=lambda _: None)
            self.assertEqual(json.loads(out.read_text(encoding='utf-8')), art)
            self.assertEqual(art['weights']['value'], weights())
            self.assertEqual(art['metrics']['models']['value'], metrics)


if __name__ == '__main__':
    unittest.main()
