"""Value replay and the stdlib book emit, using a synthetic frozen model."""
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import goblin_brain as gb
import value_model
from ml import backtest, export, train
from value_model import (CALIBRATION_STEP, CALIBRATION_WINDOW, FEATURES,
                         GAP_FEATURE, MAX_BOOK_AGE, MAX_INTERVAL_SHRINK,
                         MAX_MODEL_AGE, Predictor, calibration_time)

SCOPE = 'Test-Alliance'
NOW = 1796500000
ITEM = 2008


def weights():
    return {
        'scope': SCOPE, 'features': list(FEATURES[:-2]), 'hidden': 1,
        'stats': [[0, 1, -10, 10] for _ in FEATURES[:-2]],
        'first': [[0] * (len(FEATURES) - 1)],
        'taus': [0.1, 0.5, 0.9],
        # head 0 is the move logit — +30 pins p_move ≈ 1 so the mixture
        # degenerates to the conditional grid below (the old fixed
        # quantile behavior the fixtures assert)
        'last': [[30., 0.]] + [[math.log(p), 0] for p in (0.8, 1.1, 1.4)],
        'calibration': {'start': NOW - 2 * CALIBRATION_WINDOW,
                        'as_of': calibration_time(NOW), 'offsets': [0., 0.]},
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
             trained=NOW - 100, model=None, prior=200, mbx=None,
             observed=NOW - 1, for_release=True):
        non_own = '' if mbx is None else f'mbx={mbx},'
        self.sv.write_text(
            f'GoblinMindSettings = {{books={{["{scope}"]={{t={observed},'
            f'items={{[{ITEM}]={{mb={mb},{non_own}{supply}n=1}}}}}}}}}}',
            encoding='utf-8')
        art = export.artifact({'value': weights() if model is None else model},
                              {}, trained_t=trained)
        self.artifact.write_text(json.dumps(art), encoding='utf-8')
        tsm = ({SCOPE: {ITEM: {'p': prior, 'mkt': prior, 'hist': 190}}},
               NOW - age, NOW - age, 0)
        with patch.object(gb, 'tsm_items', return_value=tsm):
            gb.cmd_book(str(self.feed), [str(self.out)], realm=SCOPE,
                        sources=gb._sv_sources([str(self.sv)]),
                        for_release=for_release)
        db = gb.load_sv_tables(self.out, ['GoblinMindDB'])['GoblinMindDB']
        return db['realms'][scope]['items'][ITEM]

    def test_quantiles_do_not_replace_legacy_prices_or_reset_anchor(self):
        row = self.emit()
        self.assertEqual([row[k] for k in ('p10', 'p50', 'p90')], [80, 110, 140])
        self.assertEqual([row[k] for k in ('p', 'mkt', 'hist', 'recent')],
                         [100] * 4)
        self.assertEqual((row['reset']['a'], row['reset']['as']), (100, 'hist'))
        self.assertEqual((row['mb'], row['sup']), (100, 4))

    def test_calibrated_interval_keeps_the_median(self):
        model = weights()
        model['calibration']['offsets'] = [math.log(1.1), math.log(1.2)]
        row = self.emit(model=model)
        self.assertEqual([row[k] for k in ('p10', 'p50', 'p90')], [73, 110, 168])
        self.assertEqual(row['p'], 100)

    def test_value_uses_the_non_own_history_price(self):
        row = self.emit(mbx=150)
        self.assertEqual(row['mb'], 100)
        self.assertEqual(row['p50'], 165)
        self.assertNotIn('p50', self.emit(mbx=-1))

    def test_delayed_watcher_emit_matches_value_replay(self):
        at = NOW - 120
        history = [[at - days * MAX_BOOK_AGE + 1, price, supply, 1]
                   for days, price, supply in ((7, 40, 1), (3, 60, 2), (1, 80, 3))]
        inputs = {'hist': {SCOPE: {str(ITEM): history + [[at, 100, 4, 1],
                                                       [at + 1, 110, 5, 1]]}},
                  'vendor_inf': {1}, 'drops': {1: []}}
        replay = next(e.row for e in backtest.examples(inputs, SCOPE) if e.at == at)
        model = weights()
        model['stats'][FEATURES.index(GAP_FEATURE)][3] = 20
        snapshots = FEATURES.index('snapshots_3d')
        model['stats'][snapshots][3] = math.log1p(2)
        feature_row = value_model.feature_row
        emitted = []

        def capture(*args, **kwargs):
            row = feature_row(*args, **kwargs)
            if kwargs.get('expected') is not None:
                emitted.append(row)
            return row

        with patch.multiple(
                gb, load_book_hist=lambda _: {SCOPE: {str(ITEM): list(history)}},
                api_books=dict, backend_upload_books=lambda *a, **kw: None,
                delta_record=lambda _: None, tier_book_hist=lambda *_: None,
                save_book_hist=lambda _: None, _backend_cfg=dict, _api_cfg=dict,
                _load_api_state=lambda: {'install_uuid': 'test'}), \
                patch.object(value_model, 'feature_row', side_effect=capture):
            row = self.emit(observed=at, model=model, for_release=False)
            self.assertEqual(row['p50'], 110)
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][1][:-2], replay[1][:-2])
            self.assertEqual(emitted[0][1][snapshots], math.log1p(2))

            model['stats'][snapshots][3] = math.log1p(1)
            row = self.emit(observed=at, model=model, for_release=False)
            self.assertNotIn('p50', row)

    def test_snapshot_day_coverage_is_stable_across_intraday_polls(self):
        day = value_model.DAY
        midnight = 20000 * day
        at = midnight + 600
        sparse = [[at - i * day, 100, 4] for i in range(7)]
        earlier_partial_day = [midnight - 6 * day - 1, 100, 4]
        dense = sparse + [earlier_partial_day] + [[at - i, 100, 4]
                                                 for i in range(1, 600)]
        columns = [FEATURES.index(f'snapshots_{w}d') for w in value_model.WINDOWS]
        for records in (sparse, dense):
            _, row = value_model.feature_row(records, at, ITEM, set(), {}, {})
            self.assertEqual([row[i] for i in columns],
                             [math.log1p(n) for n in (1, 3, 7)])

    def test_value_observation_must_be_fresh_at_emit_time(self):
        self.assertIn('p50', self.emit(observed=NOW - MAX_BOOK_AGE + 1))
        for at in (NOW - MAX_BOOK_AGE, NOW + 1):
            with self.subTest(at=at):
                self.assertNotIn('p50', self.emit(observed=at))

    def test_persistence_is_on_interval_boundary_when_model_expects_a_drop(self):
        model = weights()
        model['last'][1:] = [[math.log(p), 0] for p in (0.6, 0.8, 0.9)]
        row = self.emit(model=model)
        self.assertEqual([row[k] for k in ('p10', 'p50', 'p90')], [60, 80, 100])

    def test_emit_rejects_an_interval_diverging_from_the_tsm_anchor(self):
        row = self.emit(prior=5)
        self.assertFalse({'p10', 'p50', 'p90'} & row.keys())
        self.assertEqual(row['p'], 100)

    def test_hourly_refresh_matches_replay_and_ignores_unresolved_labels(self):
        cut, step = calibration_time(NOW), CALIBRATION_STEP
        start = cut - 2 * step
        row = (100, [0] * len(FEATURES))
        model = weights()
        # conformal scores only count CHANGED labels — unchanged
        # targets are covered by construction and carry no residual
        inputs = [backtest.Example(start, cut - 1, 150, 100, row)] * 9
        inputs.extend([backtest.Example(start, cut, 200, 100, row),
                       backtest.Example(cut, cut + step, 150, 100, row),
                       backtest.Example(cut + step, cut + 2 * step, 150, 100, row)])
        metrics, seed = backtest.evaluate(model, SCOPE, inputs, cut, start)
        self.assertEqual(metrics['coverage'], 1)
        self.assertEqual(metrics['above_p90'], 0)
        self.assertEqual(metrics['p50_mae'], 40)
        model['calibration'] = seed
        predictor = Predictor(model)
        history = {str(i): [[start, 100, 4], [cut - 1, 150, 4]]
                   for i in range(1, 10)}
        history['10'] = [[start, 100, 4], [cut, 200, 4]]
        history['11'] = [[cut, 100, 4], [cut + step, 150, 4]]
        for t, upper in ((cut, 150), (cut + step - 1, 150), (cut + step, 200)):
            with self.subTest(t=t):
                calibration = predictor.refresh(t, history, set(), {}, {}, 0)
                q = predictor.infer(SCOPE, row, calibration)
                self.assertEqual(q, {'p10': 100, 'p50': 110, 'p90': upper})
        # nothing in history scores at all → no live conformal, and
        # the seed fallback is past its window → abstain
        self.assertIsNone(predictor.refresh(
            cut + CALIBRATION_WINDOW + 2 * step, {}, set(), {}, {}, 0))

    def test_abstention_keeps_existing_price_fields(self):
        for options, expected in (
                ({'supply': ''}, 100),
                ({'supply': 'sup=999999,'}, 100),  # out of training support
                ({'scope': 'Other-Alliance'}, 100),
                ({'trained': NOW - MAX_MODEL_AGE}, 100),
                ({'model': {'scope': SCOPE}}, 100)):
            with self.subTest(options=options):
                row = self.emit(**options)
                self.assertEqual(row['p'], expected)
                self.assertEqual(row['p'], row['mkt'])
                self.assertFalse({'p10', 'p50', 'p90'} & row.keys())

    def test_snapshot_prior_is_dated_at_the_scope_clock(self):
        scope = 'CAMWOWUS1Realm5PvE-Alliance'
        model = weights()
        model['scope'] = scope
        model['features'].append('rmkt_ratio')
        model['stats'].append([0, 1, -10, 10])
        model['first'][0].append(0)
        art = export.artifact({'value': model}, {}, trained_t=NOW - 100)
        self.artifact.write_text(json.dumps(art), encoding='utf-8')
        realms = {
            f'CAMWOWUS1Realm5PvE-{f}': {
                'dataAge': NOW - 10, 'generated': NOW - 5,
                'items': {ITEM: {'mb': 100, 'sup': 4, 'p': 110, 'mkt': 110,
                                 'hist': 105, 'rmkt': 120}}}
            for f in ('Alliance', 'Horde', 'Neutral')}
        snapshot = self.root / 'snapshot.lua'
        snapshot.write_bytes(gb._encode_db({
            'version': 3, 'source': 'bookfeed', 'generated': NOW - 5,
            'dataAge': NOW - 10, 'realmAge': NOW - 3600,
            'regionAge': NOW - 3600, 'realms': realms}))
        history = self.root / 'history-input.json'

        def emit(at):
            history.write_text(json.dumps({scope: {str(ITEM): [[at, 100, 4, 1]]}}),
                               encoding='utf-8')
            gb.cmd_book(str(snapshot), [str(self.out)], str(self.root), for_release=True,
                        market_snapshot=str(snapshot), models_path=str(self.artifact),
                        book_history_path=str(history))
            db = gb.load_sv_tables(self.out, ['GoblinMindDB'])['GoblinMindDB']
            return db['realms'][scope]['items'][ITEM]

        self.assertIn('p50', emit(NOW - 10))
        # The merged hist/rmkt are newer than this sample; the build
        # refuses rather than feed the model a future prior.
        with self.assertRaisesRegex(ValueError, 'prediction'):
            emit(NOW - 60)

    def test_missing_trained_prior_abstains(self):
        model = weights()
        model['features'].append('rmkt_ratio')
        model['stats'].append([0, 1, -10, 10])
        model['first'][0].append(0)
        row = self.emit(model=model)
        self.assertEqual(row['p'], 100)
        self.assertNotIn('p90', row)


class ValueBacktestTests(unittest.TestCase):
    def test_calibration_window_purges_both_boundaries(self):
        rows = [backtest.Example(a, b, 100, 100, None)
                for a, b in [(0, 1), (70, 75), (75, 80), (99, 100), (100, 101)]]
        fit, validation, start = backtest.calibration_split(rows, 100)
        self.assertEqual((fit, validation, start), ([rows[0]], [rows[2]], 75))

    def test_cqr_can_shrink_an_overwide_interval(self):
        model = weights()
        row = (100, [0] * len(FEATURES))
        cut = calibration_time(NOW)
        validation = [backtest.Example(cut - 2, cut - 1, y, 100, row)
                      for y in [110] * 8 + [100]]
        tail = [backtest.Example(cut, cut + 1, 110, 100, row)]
        _, seed = backtest.evaluate(model, SCOPE, validation + tail, cut, cut - 2)
        # the label lands exactly on the predicted median — the honest
        # residual is how far the over-wide upper arm must pull IN,
        # not the boundary shortcut
        self.assertEqual(seed['offsets'][0], MAX_INTERVAL_SHRINK)
        self.assertAlmostEqual(seed['offsets'][1],
                               math.log(1.1) - math.log(1.4), places=9)
        predictor = Predictor(model)
        before = predictor.infer(SCOPE, row, (0, 0))
        after = predictor.infer(SCOPE, row, seed['offsets'])
        self.assertEqual(after, {'p10': 100, 'p50': before['p50'], 'p90': 110})

    def test_features_and_split_do_not_read_future(self):
        inputs = {
            'hist': {SCOPE: {str(ITEM): [[70, 100, 4], [80, 120, 4],
                                        [90, 140, 6], [110, 150, 10],
                                        [120, 160, 20], [130, 170, 20]]}},
            'priors': {SCOPE: {ITEM: {'hist': 150}}},
            'priors_t': {SCOPE: 100},
            'vendor_inf': set(), 'drops': {},
        }
        book_rows = list(backtest.examples(inputs, SCOPE))
        self.assertIsNone(book_rows[3].row[1][-2])
        with tempfile.TemporaryDirectory() as td:
            snap = Path(td) / 'AppData.lua'
            snap.write_text(
                'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY","TSM-Alliance",'
                '[[return {downloadTime=100,fields={"itemString","historical"},'
                'data={{"i:2008","4M"}}}]])\n', encoding='utf-8')
            tsm = backtest.tsm_snapshot(td, SCOPE)
        rows = list(backtest.examples(inputs, SCOPE, tsm))
        self.assertEqual((rows[0].row[0], rows[0].target, rows[0].heuristic),
                         (100, 120, 100))
        self.assertIsNone(rows[2].row[1][-2])
        self.assertAlmostEqual(rows[3].row[1][-2], math.log(150 / 150))
        self.assertIsNone(rows[2].anchor)
        self.assertEqual(rows[3].anchor, 150)
        gap = FEATURES.index(GAP_FEATURE)
        self.assertEqual(rows[0].row[1][gap], 0.0)
        self.assertAlmostEqual(rows[2].row[1][gap], math.log1p(10))
        self.assertAlmostEqual(rows[3].row[1][gap], math.log1p(20))
        fit, holdout, cutoff, end = backtest.split(rows)
        self.assertEqual(([e.label_at for e in fit], [e.at for e in holdout],
                          cutoff, end), ([80, 90, 110], [120], 115, 130))

    def test_coverage_counts_copper_endpoints_and_separates_fallbacks(self):
        tally = backtest.Tally()
        row = (109, [0] * len(FEATURES))
        interval = {'p10': 100, 'p50': 110, 'p90': 120}
        for y in (100, 120):
            tally.add(backtest.Example(1, 2, y, 125, row), interval, (0., 0., 0.))
        tally.add(backtest.Example(1, 2, 110, 125, row), None, None, gap_ood=True)
        metrics = tally.metrics()
        self.assertEqual((metrics['covered'], metrics['boundary_ties']), (2, 2))
        self.assertEqual(metrics['coverage'], 1)
        self.assertEqual(metrics['coverage_all'], 2 / 3)
        self.assertEqual(metrics['gap_ood'], 1)

    def test_replay_rejects_the_same_divergent_interval_as_emit(self):
        cut = calibration_time(NOW)
        row = (100, [0] * len(FEATURES))
        validation = [backtest.Example(cut - 2, cut - 1, 140, 100, row)] * 9
        tail = [backtest.Example(cut, cut + 1, 140, 100, row, anchor)
                for anchor in (5, 200)]
        metrics, _ = backtest.evaluate(weights(), SCOPE, validation + tail, cut, cut - 2)
        self.assertEqual(metrics['predicted'], 1)
        self.assertEqual(metrics['coverage_all'], 0.5)
        self.assertEqual(metrics['p50_mae'], 35)

    def test_failed_gate_does_not_replace_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / 'ml_models.json'
            out.write_text('last-good', encoding='utf-8')
            (root / 'book_history.json').touch()
            with patch.object(backtest, 'run',
                              return_value=(None, {'accepted': False}, 'FAIL')):
                with self.assertRaisesRegex(ValueError, 'holdout gate failed'):
                    train.run(td, out, device='cpu', log=lambda _: None, record=False)
            self.assertEqual(out.read_text(encoding='utf-8'), 'last-good')

    def test_passed_gate_exports_the_frozen_model(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / 'nested' / 'models' / 'ml_models.json'
            (root / 'book_history.json').touch()
            metrics = {'accepted': True}
            with patch.object(backtest, 'run',
                              return_value=(weights(), metrics, 'PASS')):
                art = train.run(td, out, device='cpu', log=lambda _: None, record=False)
            self.assertEqual(json.loads(out.read_text(encoding='utf-8')), art)
            self.assertEqual(art['weights']['value'], weights())
            self.assertEqual(art['metrics']['models']['value'], metrics)


    def test_conformal_overrides_reach_the_fit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'book_history.json').touch()
            seen = {}

            def fake(*args, **kw):
                seen.update(kw)
                return weights(), {'accepted': True}, 'PASS'
            with patch.object(backtest, 'run', side_effect=fake):
                train.run(td, root / 'a.json', device='cpu',
                          log=lambda _: None, record=False,
                          conformal={'max': 5000})
                self.assertEqual(seen['hyper'], {'conformal': {'max': 5000}})
                train.run(td, root / 'b.json', device='cpu',
                          log=lambda _: None, record=False)
                self.assertIsNone(seen['hyper'])


class FitContractTests(unittest.TestCase):
    def _rows(self, n=8):
        vec = tuple(float(i % 7 + 1) for i in range(len(FEATURES)))
        return [backtest.Example(NOW + k * 60, NOW + k * 60 + 60,
                                 100 + k, 100, (100.0, vec))
                for k in range(n)]

    def test_ablated_fit_skips_the_ship_contract(self):
        # --drop ablation weights can never satisfy the artifact
        # contract — fit() must not run the ship gate on them
        # (ml-sweep re-validates contract itself to pick scoring)
        from ml import models, sweep
        dropped = sweep.FAMILIES['book7d']
        with patch.object(value_model, 'Predictor',
                          side_effect=ValueError('contract')) as pred:
            w = models.ValueModel().fit(
                self._rows(), SCOPE, backend='numpy',
                hyper={'epochs': 1, 'drop': sorted(dropped)})
        self.assertFalse(pred.called)
        self.assertFalse(set(w['features']) & dropped)

    def test_unablated_fit_still_validates_the_contract(self):
        from ml import models
        with patch.object(value_model, 'Predictor') as pred:
            models.ValueModel().fit(self._rows(), SCOPE,
                                    backend='numpy', hyper={'epochs': 1})
        self.assertTrue(pred.called)


class TrainCliTests(unittest.TestCase):
    def test_conformal_arg_parses_typed_pairs(self):
        self.assertEqual(train._conformal_arg('rank=0.95,max=5000,'),
                         {'rank': 0.95, 'max': 5000})
        self.assertIsNone(train._conformal_arg(''))
        for bad in ('size=5', 'max', 'rank0.9'):
            with self.assertRaises(train.argparse.ArgumentTypeError):
                train._conformal_arg(bad)

    def test_cli_forwards_conformal(self):
        with patch.object(train, 'run') as run:
            train.main(['--data', 'd', '--out', 'o',
                        '--conformal', 'max=5000,window=7200'])
        self.assertEqual(run.call_args.kwargs['conformal'],
                         {'max': 5000, 'window': 7200})

    def test_single_model_retrain_keeps_sibling_backends(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'ml_models.json'
            prev = export.artifact({'demand': {'d': 1}}, {'models': {}},
                                   provenance={'backend': {'demand': 'numpy',
                                                           'value': 'numpy'}})
            out.write_text(json.dumps(prev), encoding='utf-8')
            art = train._merge_previous(
                export.artifact({'value': weights()}, {'models': {}},
                                provenance={'backend': {'value': 'torch'}}),
                out)
        self.assertEqual(art['provenance']['backend'],
                         {'demand': 'numpy', 'value': 'torch'})
        self.assertEqual(art['weights']['demand'], {'d': 1})

    def test_sweep_ledger_points_at_an_archived_report(self):
        from ml import provenance, sweep
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out, ledger = root / 'sweep.md', root / 'ledger.jsonl'
            cells = [[{'label': 'first', 'p50_mae': 1.}],
                     [{'label': 'second', 'p50_mae': 2.}]]
            with patch.object(sweep, 'run', side_effect=cells),                     patch.object(provenance, 'proofs_dir',
                                 return_value=str(root / 'proofs')),                     patch.object(provenance, 'ledger_path',
                                 return_value=str(ledger)),                     patch('builtins.print'):
                for t in (100, 200):
                    with patch.object(sweep.time, 'time', return_value=t):
                        sweep.main(['--data', td, '--out', str(out)])
            entries = [json.loads(l) for l in
                       ledger.read_text(encoding='utf-8').splitlines()]
            self.assertEqual([e['codename'] for e in entries],
                             [export.CODENAME] * 2)
            first, second = (Path(e['out']) for e in entries)
            self.assertNotEqual(first, second)
            self.assertNotEqual(first, out)
            self.assertIn('| first |', first.read_text(encoding='utf-8'))
            self.assertIn('| second |', out.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
