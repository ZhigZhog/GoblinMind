"""Proof battery (ml/proof.py) against the current Predictor API.

    python brain/test_ml_proof.py -v

The synthetic bundle + synthetic artifact always run. Set
GOBLIN_ML_ARTIFACT to a trained ml_models.json to also smoke the
battery against real weights (and GOBLIN_ML_DATA to a raw training
bundle to replay the full proof on it); without them those checks skip.
"""
import json
import math
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demand_model                                # noqa: E402
from goblin_brain import ML_MODEL_V                 # noqa: E402
from ml import proof                               # noqa: E402
from ml.backtest import Example                    # noqa: E402
from value_model import (FEATURES, OPTIONAL, Predictor,  # noqa: E402
                         calibration_time)

SCOPE = 'Test-Alliance'
HOUR = 3600
CADENCE = 4 * HOUR       # sparse enough for the Dec 8 artifact's support
START = 1796000000
ITEMS = 12
SNAPSHOTS = 96
ARTIFACT = os.environ.get('GOBLIN_ML_ARTIFACT')
BUNDLE = os.environ.get('GOBLIN_ML_DATA')


def value_weights(scope=SCOPE, hidden=4, features=FEATURES[:-2], seed=3):
    rng = random.Random(seed)
    n = len(features)
    return {
        'scope': scope, 'features': list(features), 'hidden': hidden,
        'stats': [[0, 1, -50, 50] for _ in features],
        'first': [[rng.uniform(-0.2, 0.2) for _ in range(n + 1)]
                  for _ in range(hidden)],
        'taus': [0.1, 0.5, 0.9],
        'last': [[0.] + [rng.uniform(-0.2, 0.2) for _ in range(hidden)]]
        + [[math.log(p)] + [rng.uniform(-0.01, 0.01) for _ in range(hidden)]
           for p in (0.8, 1.0, 1.25)],
    }


def demand_weights(scope=SCOPE):
    n = len(demand_model.FEATURES)
    return {
        'scope': scope, 'k': 3, 'hidden': 1, 'elasticity': -1.,
        'shrink': 4.0,
        'norm': {f: {'transform': 'none', 'mean': 0., 'std': 1.}
                 for f in demand_model.FEATURES},
        'first': [[0.] * (n + 1)],
        'last': [[math.log1p(30.), 0.], [math.log1p(150.), 0.]],
    }


def write_bundle(root, scope=SCOPE):
    """Hourly book snapshots with a moving ask, so the tail has changed
    labels and the pre-tail has resolved residuals to calibrate on."""
    rng = random.Random(11)
    hist = {}
    for k in range(ITEMS):
        price, rows = 1000 * (k + 1), []
        for i in range(SNAPSHOTS):
            if rng.random() < 0.4:
                price = max(1, round(price * rng.uniform(0.9, 1.1)))
            rows.append([START + i * CADENCE, price, rng.randint(1, 40)])
        hist[str(2000 + k)] = rows
    (root / 'book_history.json').write_text(
        json.dumps({scope: hist}), encoding='utf-8')
    # an empty bundle Data.lua keeps load_inputs off the repo payload
    (root / 'Data.lua').write_text('', encoding='utf-8')


def artifact(value, demand=None):
    weights = {'value': value}
    if demand:
        weights['demand'] = demand
    return {'model_v': ML_MODEL_V, 'trained_t': START + SNAPSHOTS * CADENCE,
            'codename': 'gallywix',
            'metrics': {'models': {'demand': {
                'mae_log_units': 0.4, 'baseline_mae_log_units': 0.8,
                'holdout': 10}}},
            'weights': weights}


def row_at_means(predictor):
    """A feature row sitting on every column's training mean."""
    features = [0.] * len(FEATURES)
    for i, (mean, _, lo, hi) in zip(predictor.indices, predictor.stats):
        features[i] = min(hi, max(lo, mean))
    return math.exp(features[0]), features


class InferOffsetsTests(unittest.TestCase):
    def test_hidden_and_move_prob_come_from_the_net(self):
        v = Predictor(value_weights())
        row = (100, [0.1] * len(FEATURES))
        [(off, h, pm)] = proof._infer_offsets(v, SCOPE, [row])
        self.assertEqual(h, v.net.hidden(v.inputs(row[1])))
        self.assertEqual(len(h), len(v.net.first))
        logit = v.net.head(h, 0)
        self.assertAlmostEqual(pm, 1. / (1. + math.exp(-logit)))
        self.assertEqual(off, v.log_quantiles(SCOPE, row))

    def test_out_of_support_row_has_no_pass(self):
        v = Predictor(value_weights())
        [res] = proof._infer_offsets(v, SCOPE,
                                     [(100, [99.] * len(FEATURES))])
        self.assertEqual(res, (None, None, None))

    def test_layer_stats_read_the_hidden_matrix(self):
        stats = proof._layer_stats(Predictor(value_weights()).net.first)
        self.assertEqual(stats['rows'], 4)
        self.assertGreater(stats['w_std'], 0)


class PermutationTests(unittest.TestCase):
    def rows(self, n=50):
        rng = random.Random(5)
        rows = [(100, [rng.uniform(-1, 1) for _ in FEATURES])
                for _ in range(n)]
        return rows, [100 * math.exp(rng.uniform(-.2, .2)) for _ in rows]

    def test_every_value_feature_family_is_probed(self):
        v = Predictor(value_weights(features=FEATURES))
        perms = proof._permutation(v, SCOPE, *self.rows(), seed=7)
        self.assertEqual(set(perms), {
            'book stats 1d', 'book stats 3d', 'book stats 7d',
            'cadence gap', 'statics', 'priors'})
        self.assertTrue(all(m.after is not None for m in perms.values()))

    def test_priors_family_is_the_optional_ratios(self):
        self.assertEqual(OPTIONAL, {'hist_ratio', 'rmkt_ratio'})
        v = Predictor(value_weights())        # no optional columns
        perms = proof._permutation(v, SCOPE, *self.rows(), seed=7)
        self.assertNotIn('priors', perms)


    def test_missing_priors_stay_on_unscored_rows(self):
        w = value_weights(features=FEATURES)
        for layer in w['first']:            # the net ignores the priors
            layer[-2:] = [0., 0.]
        w['last'][0][0] = 5.               # moves, so p50 reads the net
        v = Predictor(w)
        rows, targets = self.rows()
        for _, f in rows[::2]:
            f[FEATURES.index('hist_ratio')] = None
        p50s = []
        for price, f in rows:
            off = v.log_quantiles(SCOPE, (price, f))
            p50s.append(price * math.exp(off[1]) if off else None)
        perms = proof._permutation(v, SCOPE, rows, targets, seed=7)
        self.assertAlmostEqual(perms['priors'].after,
                               proof._mae(targets, p50s))

    def test_columns_follow_the_feature_layout(self):
        # rmkt_ratio without hist_ratio: its contract slot (20) differs
        # from its FEATURES slot (21), which is what the rows carry
        w = value_weights(features=[n for n in FEATURES
                                    if n != 'hist_ratio'])
        for layer in w['first']:
            layer[-1] = 1.
        w['last'][0][0] = 5.
        v = Predictor(w)
        rows, targets = self.rows()
        p50s = [price * math.exp(v.log_quantiles(SCOPE, (price, f))[1])
                for price, f in rows]
        perms = proof._permutation(v, SCOPE, rows, targets, seed=7)
        self.assertNotAlmostEqual(perms['priors'].after,
                                  proof._mae(targets, p50s))

    def test_permutation_compares_only_rows_scored_both_times(self):
        gap = FEATURES.index('log_previous_gap')

        class GapPredictor:
            names = ('log_previous_gap',)

            def log_quantiles(self, scope, row):
                price, features = row
                if price == 100 and features[gap] == 2:
                    return None
                return (0., 0., 0.)

        first, second = [0.] * len(FEATURES), [0.] * len(FEATURES)
        first[gap], second[gap] = 1, 2
        perms = proof._permutation(
            GapPredictor(), SCOPE, [(100, first), (200, second)],
            [1000, 210], seed=1)
        matched = perms['cadence gap']
        self.assertEqual(matched, (10., 10., 1))


class DemandProbeTests(unittest.TestCase):
    def test_posterior_moves_with_sale_evidence(self):
        pts = proof._demand_probe(demand_model.Predictor(demand_weights()))
        self.assertEqual([p[0] for p in pts], [0, 1, 2, 4, 8, 16, 32])
        self.assertTrue(all(p[1] > 0 and p[2] >= 0 for p in pts))

    def test_probe_reports_the_feature_dependent_pool(self):
        weights = demand_weights()
        weights['first'][0][1 + demand_model.EVENTS_IDX] = 0.1
        weights['last'][0][1] = 0.1
        pts = proof._demand_probe(demand_model.Predictor(weights))
        self.assertGreater(pts[-1][4], pts[0][4])
        for events, vel, _, empirical, pool in pts:
            self.assertAlmostEqual(
                vel, (events * empirical + 4 * pool) / (events + 4),
                places=4)


class RunTests(unittest.TestCase):
    def run_proof(self, art, scope=SCOPE):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_bundle(root, scope)
            path = root / 'ml_models.json'
            path.write_text(json.dumps(art), encoding='utf-8')
            out = root / 'proof.md'
            checks = proof.run(td, str(path), str(out),
                               log=lambda _: None, record=False)
            return checks, out.read_text(encoding='utf-8')

    def test_incompatible_model_is_rejected_before_replay(self):
        previous = ML_MODEL_V - 1
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'ml_models.json'
            out = Path(td) / 'proof.md'
            path.write_text(json.dumps(dict(artifact(value_weights()),
                                            model_v=previous)), encoding='utf-8')
            with patch.object(proof.dataset, 'load_inputs') as load, \
                    patch('ml.provenance.record') as record:
                with self.assertRaisesRegex(ValueError,
                                            f'model_v {previous} is not {ML_MODEL_V}'):
                    proof.run(td, str(path), str(out))
                load.assert_not_called()
                record.assert_not_called()
            self.assertFalse(out.exists())

    def test_synthetic_artifact_replays_end_to_end(self):
        checks, body = self.run_proof(
            artifact(value_weights(), demand_weights()))
        verdicts = {name: ok for name, _, ok in checks}
        self.assertTrue(verdicts['hidden weights non-degenerate'])
        self.assertTrue(verdicts['demand posterior responds to sale evidence'])
        self.assertTrue(verdicts['demand holdout beats pooled baseline'])
        self.assertTrue(body.startswith('# Trained-model proof'))
        self.assertEqual(body.count('| PASS |')
                         + body.count('| **FAIL** |'), len(checks))

    def test_declined_row_cannot_turn_matched_heuristic_loss_into_win(self):
        row = (100, [0.] * len(FEATURES))
        replay = [
            Example(0, 1, 100, 100, row),
            Example(98, 99, 120, 120, row),
            Example(99, 100, 1500, 100, row),
        ]
        median = math.log(1.1)
        with (patch.object(proof, 'examples', return_value=replay),
              patch.object(proof, '_infer_offsets', return_value=[
                  ((median, median, median), [1.] * 4, 0.5),
                  (None, None, None)]),
              patch.object(proof, 'evaluate', return_value=(
                  {'coverage': 0.8, 'changed_coverage': 0.8}, None))):
            checks, _ = self.run_proof(artifact(value_weights()))
        comparisons = [ok for name, _, ok in checks
                       if name.startswith('beats TSM heuristic')]
        self.assertEqual(comparisons, [False, False])

    def demand_verdict(self, pts):
        art = artifact(value_weights(), demand_weights())
        with patch.object(proof, '_demand_probe', return_value=pts):
            checks, _ = self.run_proof(art)
        return {name: ok for name, _, ok in checks}[
            'demand posterior responds to sale evidence']

    def complete_probes(self, *points):
        overrides = {p[0]: p for p in points}
        return [overrides.get(n, (n, n / 7., n + 4., n / 7., n / 7.))
                for n in (0, 1, 2, 4, 8, 16, 32)]

    def test_demand_check_accepts_shrinkage_from_either_side(self):
        emp = 32 / 7.
        rising = [(0, 0.2, 0., 0., 0.2), (32, 4.0, 1., emp, 0.2)]
        falling = [(0, 10., 0., 0., 10.), (32, 5.17, 1., emp, 10.)]
        self.assertTrue(self.demand_verdict(self.complete_probes(*rising)))
        self.assertTrue(self.demand_verdict(self.complete_probes(*falling)))

    def test_demand_check_rejects_flat_or_diverging_posteriors(self):
        emp = 32 / 7.
        self.assertFalse(self.demand_verdict(self.complete_probes(
            (0, 3., 0., 0., 3.), (32, 3., 1., emp, 3.))))
        self.assertFalse(self.demand_verdict(self.complete_probes(
            (0, 5., 0., 0., 5.), (32, 8., 1., emp, 5.))))
        self.assertFalse(self.demand_verdict([]))

    def test_demand_compares_each_posterior_to_its_own_pool(self):
        self.assertTrue(self.demand_verdict(self.complete_probes(
            (0, 4.5, 4., 0., 4.5),
            (8, 1.5, 12., 8 / 7., 2.2),
            (32, 5., 36., 32 / 7., 9.),
        )))
        self.assertFalse(self.demand_verdict(self.complete_probes(
            (0, 10., 4., 0., 10.),
            (8, 2., 12., 8 / 7., 1.2),
            (32, 5., 36., 32 / 7., 9.),
        )))

    def test_demand_check_rejects_and_names_declined_probes(self):
        art = artifact(value_weights(), demand_weights())
        with patch.object(proof, '_demand_probe',
                          return_value=[(32, 5., 36., 32 / 7., 9.)]):
            checks, _ = self.run_proof(art)
        evidence, passed = {name: (evidence, ok)
                            for name, evidence, ok in checks}[
            'demand posterior responds to sale evidence']
        self.assertFalse(passed)
        self.assertIn('0, 1, 2, 4, 8, 16', evidence)

    def test_value_only_artifact_skips_demand_checks(self):
        checks, _ = self.run_proof(artifact(value_weights()))
        names = [c[0] for c in checks]
        self.assertIn('uses its inputs (permutation)', names)
        self.assertNotIn('demand posterior responds to sale evidence',
                         names)


@unittest.skipUnless(ARTIFACT and os.path.isfile(ARTIFACT),
                     'set GOBLIN_ML_ARTIFACT to a trained ml_models.json')
class TrainedArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(ARTIFACT, encoding='utf-8') as fh:
            cls.art = json.load(fh)
        cls.v = Predictor(cls.art['weights']['value'])

    def test_value_pass_on_training_means(self):
        [(off, h, pm)] = proof._infer_offsets(
            self.v, self.v.scope, [row_at_means(self.v)])
        self.assertIsNotNone(off)
        self.assertEqual(len(h), len(self.v.net.first))
        self.assertTrue(0 <= pm <= 1)
        self.assertGreater(proof._layer_stats(self.v.net.first)['w_std'],
                           1e-3)

    def test_permutation_runs_on_trained_contract(self):
        rng = random.Random(9)
        price, base = row_at_means(self.v)
        rows = []
        for _ in range(40):
            f = list(base)
            for i, (_, scale, lo, hi) in zip(self.v.indices, self.v.stats):
                f[i] = min(hi, max(lo, f[i] + rng.uniform(-.3, .3) * scale))
            rows.append((price, f))
        perms = proof._permutation(self.v, self.v.scope, rows,
                                   [price] * len(rows), seed=7)
        self.assertIn('cadence gap', perms)

    def test_demand_probe_on_trained_weights(self):
        if not self.art['weights'].get('demand'):
            self.skipTest('artifact has no demand model')
        d = demand_model.Predictor(dict(self.art['weights']['demand'],
                                        scope=self.v.scope))
        self.assertEqual(len(proof._demand_probe(d)), 7)

    def test_full_replay_on_synthetic_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            write_bundle(Path(td), self.v.scope)
            out = os.path.join(td, 'proof.md')
            checks = proof.run(td, ARTIFACT, out, log=lambda _: None,
                               record=False)
            self.assertTrue(checks)
            self.assertTrue(os.path.isfile(out))

    @unittest.skipUnless(BUNDLE and os.path.isdir(BUNDLE),
                         'set GOBLIN_ML_DATA to the raw training bundle')
    def test_full_replay_on_real_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'proof.md')
            checks = proof.run(BUNDLE, ARTIFACT, out, log=lambda _: None,
                               record=False)
            self.assertTrue(checks)


if __name__ == '__main__':
    unittest.main()
