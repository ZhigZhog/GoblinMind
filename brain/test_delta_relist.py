"""Run with:
    python brain/test_delta_relist.py -v
    python brain/test_delta_relist.py --benchmark origin/main
"""
from functools import lru_cache
from itertools import permutations
import os
import random
import subprocess
import sys
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goblin_brain as gb


def _run_delta(old_lots, new_lots, now=1700000000, scope='TestScope-Alliance'):
    state, sales = {}, {}
    with (patch.object(gb.time, 'time', return_value=now),
          patch.object(gb, '_load_api_state', side_effect=state.copy),
          patch.object(gb, '_save_api_state', side_effect=state.update),
          patch.object(gb, 'load_sale_events',
                       return_value=sales),
          patch.object(gb, 'save_sale_events',
                       return_value=True)):
        gb.delta_record({scope: {'lotsT': now - 900, 'lots': old_lots}})
        gb.delta_record({scope: {'lotsT': now, 'lots': new_lots}})
    return sales[scope]


def _brute_max_matched(gone, app):
    """Exact max (matched_lots, price_matched_lots) for small unit-expanded graphs."""
    g_slots = [(u, q) for u, q, c in gone for _ in range(c)]
    a_slots = [(u, q) for u, q, c in app for _ in range(c)]
    m, n = len(g_slots), len(a_slots)

    @lru_cache(maxsize=None)
    def dp(i, mask):
        if i == m:
            return (0, 0)
        best = dp(i + 1, mask)
        gu, gq = g_slots[i]
        for j in range(n):
            if not (mask & (1 << j)):
                au, aq = a_slots[j]
                if gu == au:
                    cand = dp(i + 1, mask | (1 << j))
                    cand = (cand[0] + 1, cand[1] + 1)
                    if cand > best:
                        best = cand
                elif gq == aq:
                    cand = dp(i + 1, mask | (1 << j))
                    cand = (cand[0] + 1, cand[1])
                    if cand > best:
                        best = cand
        return best

    return dp(0, 0)


class RelistMatchingTest(unittest.TestCase):
    def test_price_and_quantity_matches_share_appeared_lots(self):
        now = 1700000000
        for count in (1, 2):
            for old_items in (
                [('103:4:500:3', 1), ('103:8:400:3', count)],
                [('103:8:400:3', count), ('103:4:500:3', 1)],
            ):
                with self.subTest(appeared_count=count, old=old_items):
                    sales = _run_delta(
                        dict(old_items), {'103:8:500:3': count}, now=now)
                    self.assertEqual(
                        sales.get('103'),
                        [[now, 8, 400, 1, 1 + count, 's']])

    def test_best_fit_is_order_independent_on_finding4_case(self):
        # 2@100 + 4@200 gone, 4@100 + 3@100 appeared:
        # 2@100 pairs with 3@100 (price) and 4@200 pairs with 4@100 (qty).
        old_pairs = [('103:2:100:3', 1), ('103:4:200:3', 1)]
        new_pairs = [('103:4:100:3', 1), ('103:3:100:3', 1)]
        for old_ord in permutations(old_pairs):
            for new_ord in permutations(new_pairs):
                with self.subTest(old=old_ord, new=new_ord):
                    sales = _run_delta(dict(old_ord), dict(new_ord))
                    self.assertEqual(sales.get('103'), [])

    def test_capacitated_rerouting_and_partial_residual(self):
        now = 1700000000
        # 50 of 2@100 + 50 of 4@200 gone; 30 of 4@100 + 50 of 3@100 appeared.
        # Best fit matches all 50 of 2@100 (price) + 30 of 4@200 (qty) = 80,
        # leaving 20 of 4@200 as the only sale regardless of snapshot order.
        old_pairs = [('103:2:100:3', 50), ('103:4:200:3', 50)]
        new_pairs = [('103:4:100:3', 30), ('103:3:100:3', 50)]
        for old_ord in permutations(old_pairs):
            for new_ord in permutations(new_pairs):
                with self.subTest(old=old_ord, new=new_ord):
                    sales = _run_delta(dict(old_ord), dict(new_ord), now=now)
                    self.assertEqual(
                        sales.get('103'),
                        [[now, 80, 200, 20, 100, 's']])

    def test_price_preference_over_quantity_with_multi_hop_reroute(self):
        now = 1700000000
        # Gone: 1@100, 2@200, 3@300; Appeared: 1@200, 2@300, 4@200.
        # All three can be matched: 3@300->2@300 (price), 2@200->4@200 (price),
        # 1@100->1@200 (qty) => zero sales in every permutation.
        old_pairs = [('103:1:100:3', 1), ('103:2:200:3', 1), ('103:3:300:3', 1)]
        new_pairs = [('103:1:200:3', 1), ('103:2:300:3', 1), ('103:4:200:3', 1)]
        for old_ord in permutations(old_pairs):
            for new_ord in permutations(new_pairs):
                with self.subTest(old=old_ord, new=new_ord):
                    sales = _run_delta(dict(old_ord), dict(new_ord), now=now)
                    self.assertEqual(sales.get('103'), [])

    def test_tie_break_prefers_price_matches_among_equal_max_matchings(self):
        now = 1700000000
        # Gone: 1@100, 2@200, 3@200; Appeared: 1@200, 2@300.
        # Max matching size is 2; preferring price matches picks
        # 3@200->1@200 (price) + 2@200->2@300 (qty), leaving 1@100 as the sale.
        old_pairs = [('103:1:100:3', 1), ('103:2:200:3', 1), ('103:3:200:3', 1)]
        new_pairs = [('103:1:200:3', 1), ('103:2:300:3', 1)]
        for old_ord in permutations(old_pairs):
            for new_ord in permutations(new_pairs):
                with self.subTest(old=old_ord, new=new_ord):
                    sales = _run_delta(dict(old_ord), dict(new_ord), now=now)
                    self.assertEqual(
                        sales.get('103'),
                        [[now, 1, 100, 1, 3, 's']])

    def test_random_small_graphs_match_exact_oracle_and_are_order_invariant(self):
        rng = random.Random(42)
        for trial in range(100):
            shapes = list(dict.fromkeys(
                (rng.randint(1, 3), rng.randint(1, 3))
                for _ in range(rng.randint(2, 6))))
            if len(shapes) < 2:
                continue
            rng.shuffle(shapes)
            split = rng.randint(1, len(shapes) - 1)
            gone = sorted((u, q, rng.randint(1, 2)) for u, q in shapes[:split])
            app = sorted((u, q, rng.randint(1, 2)) for u, q in shapes[split:])
            left = gb._match_relists(gone, app)
            matched = sum(c - l for (_, _, c), l in zip(gone, left))
            opt_matched, _ = _brute_max_matched(gone, app)
            self.assertEqual(matched, opt_matched, f'trial {trial}')

            # Reversed snapshot dicts must produce identical delta_record sales.
            old_items = [(f'103:{q}:{u}:3', c) for u, q, c in gone]
            new_items = [(f'103:{q}:{u}:3', c) for u, q, c in app]
            s_fwd = _run_delta(dict(old_items), dict(new_items)).get('103')
            s_rev = _run_delta(
                dict(reversed(old_items)), dict(reversed(new_items))).get('103')
            self.assertEqual(s_fwd, s_rev, f'trial {trial}')

    def test_deep_alternating_chain_does_not_hit_recursion_limit(self):
        # 400-step chain (~1600 edges) would overflow Python's recursion limit
        # if Dinic DFS were recursive.
        n = 400
        old_lots = {f'103:{i}:{i}:3': 1 for i in range(1, n + 1)}
        new_lots = {f'103:{i}:{i + 1}:3': 1 for i in range(1, n + 1)}
        sales = _run_delta(old_lots, new_lots)
        self.assertEqual(sales.get('103'), [])


def _bench_delta(mod, old_lots, new_lots, runs=7):
    times = []
    out_sales = None
    now = 1700000000
    scope = 'Bench-Alliance'
    orig_load = mod._load_api_state
    orig_save = mod._save_api_state
    orig_time = mod.time.time
    orig_sales = (getattr(mod, 'load_sale_events', None),
                  getattr(mod, 'save_sale_events', None))
    try:
        mod.time.time = lambda: now
        for _ in range(runs):
            state, sales = {}, {}
            mod._load_api_state = state.copy
            mod._save_api_state = state.update
            if hasattr(mod, 'save_sale_events'):
                mod.load_sale_events = lambda scopes=(), sales=sales: sales
                mod.save_sale_events = lambda ev: True
            mod.delta_record({scope: {'lotsT': now - 900, 'lots': old_lots}})
            t0 = time.perf_counter()
            mod.delta_record({scope: {'lotsT': now, 'lots': new_lots}})
            times.append((time.perf_counter() - t0) * 1000.0)
            out_sales = (sales or state['sales'])[scope]
    finally:
        mod._load_api_state = orig_load
        mod._save_api_state = orig_save
        mod.time.time = orig_time
        if orig_sales[1] is not None:
            mod.load_sale_events, mod.save_sale_events = orig_sales
    times.sort()
    return times[len(times) // 2], sum(len(v) for v in out_sales.values())


def _run_benchmark(base_ref):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src_old = subprocess.check_output(
        ['git', 'show', f'{base_ref}:brain/goblin_brain.py'],
        cwd=repo_root, text=True, encoding='utf-8')
    gb_old = types.ModuleType('goblin_brain_base')
    gb_old.__file__ = gb.__file__
    exec(compile(src_old, f'{base_ref}:brain/goblin_brain.py', 'exec'),
         gb_old.__dict__)

    cases = [
        (
            'Pure wall 500x500 @ 100c',
            {f'100:{q}:100:3': 10 for q in range(1, 501)},
            {f'100:{q}:100:3': 10 for q in range(501, 1001)},
        ),
        (
            'Wall+reroute 700x700 @ 100c',
            {**{f'100:{q}:100:3': 5 for q in range(1, 501)},
             **{f'100:{q}:200:3': 5 for q in range(501, 701)}},
            {f'100:{q}:100:3': 5 for q in range(501, 1201)},
        ),
        (
            'Large wall+reroute 2500x2200',
            {**{f'100:{q}:100:3': 3 for q in range(1, 2001)},
             **{f'100:{q}:200:3': 3 for q in range(2001, 2501)}},
            {f'100:{q}:100:3': 3 for q in range(2001, 4201)},
        ),
        (
            '200 items x 20 shapes (4k)',
            {**{f'{iid}:{q}:100:3': 2
                for iid in range(1, 201) for q in range(1, 16)},
             **{f'{iid}:{q}:200:3': 2
                for iid in range(1, 201) for q in range(16, 21)}},
            {f'{iid}:{q}:100:3': 2
             for iid in range(1, 201) for q in range(16, 36)},
        ),
    ]

    print(f'Benchmark vs {base_ref} (median of 7 runs):')
    print(f'{"Case":<30} {"base (ms)":>10} {"branch (ms)":>12} '
          f'{"ratio":>8} {"sales base->branch":>20}')
    for name, old_lots, new_lots in cases:
        t_old, s_old = _bench_delta(gb_old, old_lots, new_lots)
        t_new, s_new = _bench_delta(gb, old_lots, new_lots)
        print(f'{name:<30} {t_old:>10.2f} {t_new:>12.2f} '
              f'{t_new / t_old:>7.2f}x {f"{s_old} -> {s_new}":>20}')


if __name__ == '__main__':
    if '--benchmark' in sys.argv:
        idx = sys.argv.index('--benchmark')
        ref = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else 'origin/main'
        _run_benchmark(ref)
    else:
        unittest.main()
