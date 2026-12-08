"""M.E portfolio solver + its SavedVariables inputs.

    python brain/test_solver.py
"""
import unittest

import solver


class GoldTests(unittest.TestCase):
    def test_wealth_latest_per_char_summed(self):
        settings = {'wealthHist': {
            1: {'t': 100, 'g': 500, 'c': 'A'},
            2: {'t': 200, 'g': 700, 'c': 'A'},   # newer A wins
            3: {'t': 150, 'g': 40, 'c': 'B'},
            4: {'t': 90, 'g': 999, 'c': 'B'},    # stale B ignored
        }}
        self.assertEqual(solver.gold_on_hand(settings), 740)

    def test_wealth_list_shape_also_parses(self):
        settings = {'wealthHist': [{'t': 1, 'g': 50, 'c': 'A'}]}
        self.assertEqual(solver.gold_on_hand(settings), 50)

    def test_ledger_fallback_replays_cash(self):
        bychar = {
            'A-Realm': {'gold': [{'je': {'cash': 1000, 'ext': -1000}},
                                 {'je': {'cash': -300, 'ext': 300}},
                                 {'je': {'posted': 50}},
                                 'junk-row'],
                        'transactions': [{'je': {'cash': 200}}]},
            'B-Realm': {'gold': [{'je': {'cash': 40}}]},
        }
        self.assertEqual(solver.gold_on_hand({}, bychar), 940)

    def test_ledger_fallback_clamps_negative_char(self):
        # a bucket whose journal predates tracking replays negative —
        # that's missing history, not debt
        bychar = {'Old': {'gold': [{'je': {'cash': -621655}}]},
                  'New': {'gold': [{'je': {'cash': 4823}}]}}
        self.assertEqual(solver.gold_on_hand({}, bychar), 4823)

    def test_no_data_is_none_not_zero(self):
        self.assertIsNone(solver.gold_on_hand({}))
        self.assertIsNone(solver.gold_on_hand(None, {}))
        # broke is still honest: wealth says 0 → 0, not None
        self.assertEqual(
            solver.gold_on_hand({'wealthHist': [{'t': 1, 'g': 0}]}), 0)


class ExposureTests(unittest.TestCase):
    def test_basis_times_held(self):
        resets = {1: {'basis': 100, 'bought': 10, 'sold': 3},
                  2: {'basis': 50, 'bought': 5, 'sold': 5},
                  3: {'basis': 7, 'bought': 0, 'sold': 0}}
        self.assertEqual(solver.exposure_from_positions(resets), 100 * 7)

    def test_negative_basis_is_corrupt_not_credit(self):
        resets = {1: {'basis': -500, 'bought': 3, 'sold': 0},
                  2: {'basis': 100, 'bought': 2, 'sold': 0}}
        self.assertEqual(solver.exposure_from_positions(resets), 200)

    def test_non_numeric_fields_skip_the_position(self):
        resets = {1: {'basis': 'many', 'bought': 3, 'sold': 0},
                  2: {'basis': 100, 'bought': 2, 'sold': 0}}
        self.assertEqual(solver.exposure_from_positions(resets), 200)


class SolveTests(unittest.TestCase):
    C = staticmethod(lambda iid, qty, cost, ev, uc=0.1:
                     {'iid': iid, 'qty': qty, 'cost': cost, 'ev': ev, 'uc': uc})

    def test_greedy_by_density(self):
        # density order 2 → 1 → 3; budget fits 2(300) + 1(500) = 1050 EV
        cands = [self.C(1, 10, 500, 600),   # density 1.2
                 self.C(2, 10, 300, 450),   # density 1.5
                 self.C(3, 10, 500, 550)]   # density 1.1
        picks = solver.solve(cands, 800)
        self.assertEqual([p['iid'] for p in picks], [2, 1])
        self.assertEqual([p['rank'] for p in picks], [1, 2])

    def test_nothing_fits_is_empty(self):
        self.assertEqual(solver.solve([self.C(1, 5, 100, 500)], 50), [])

    def test_nonpositive_ev_never_picked(self):
        picks = solver.solve([self.C(1, 5, 10, 0), self.C(2, 5, 10, -9),
                              self.C(3, 5, 10, 1)], 1000)
        self.assertEqual([p['iid'] for p in picks], [3])

    def test_density_greedy_uses_leftover_room(self):
        # 2 packs first (density 13.3), then only 3 fits the 40 left —
        # the pair beats 1's solo 900 EV
        cands = [self.C(1, 10, 100, 900),   # density 9, fills budget
                 self.C(2, 10, 60, 800),    # density 13.3
                 self.C(3, 10, 40, 200)]    # density 5
        picks = solver.solve(cands, 100)
        self.assertEqual([p['iid'] for p in picks], [2, 3])

    def test_swap_replaces_when_strictly_better(self):
        # 2 is denser so greedy packs it first, but 1 alone is worth
        # more EV — the swap pass trades down-density up-EV
        cands = [self.C(1, 10, 100, 500),   # density 5
                 self.C(2, 10, 60, 400)]    # density 6.7
        picks = solver.solve(cands, 100)
        self.assertEqual([p['iid'] for p in picks], [1])

    def test_deterministic_tiebreak(self):
        a = [self.C(1, 5, 10, 100), self.C(2, 5, 10, 100)]
        b = [self.C(2, 5, 10, 100), self.C(1, 5, 10, 100)]
        self.assertEqual([p['iid'] for p in solver.solve(a, 10)],
                         [p['iid'] for p in solver.solve(b, 10)])


if __name__ == '__main__':
    unittest.main(verbosity=2)
