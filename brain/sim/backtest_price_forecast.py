#!/usr/bin/env python3
"""Synthetic next-day asking-price backtest: python brain/sim/backtest_price_forecast.py."""

from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from goblin_brain import _market_value
from price_forecast import DAY, backtest, examples_and_current, forecast

NOW = 20000 * DAY + 12 * 3600
SCOPE = 'Normal-Alliance'


def synthetic_history():
    rng = random.Random(184)
    history = {}
    for iid in range(100, 116):
        anchor = 400 + 55 * (iid - 100)
        rows = []
        for d in range(14):
            # Alternating shocks overcorrect toward the anchor. Neither
            # persistence nor a rolling price average predicts the swing.
            sign = (-1) ** (d + iid)
            shock = sign * (0.2 + rng.random() * 0.04)
            t = NOW - (13 - d) * DAY
            rows.append([t, round(anchor * (1 + shock)),
                         70 + sign * 20, 9 + iid % 7])
        history[str(iid)] = rows
    return history


def replay(cases, cap):
    def passes(basis, ask):
        return (int(basis * 0.95) - ask) / ask >= 0.10

    buys = misses = skipped_good = 0
    for e, prediction in cases:
        basis = min(e.market, prediction) if cap else e.market
        for discount in (0.75, 0.90):
            ask = round(e.price * discount)
            legacy_buy = passes(e.market, ask)
            buy = passes(basis, ask)
            meets_margin = passes(e.target, ask)
            buys += buy
            misses += buy and not meets_margin
            skipped_good += legacy_buy and not buy and meets_margin
    return buys, misses, skipped_good


def main():
    history = synthetic_history()
    examples, _ = examples_and_current(history, NOW, _market_value)
    result = backtest(examples, NOW)
    predictions, _ = forecast(history, NOW, _market_value)
    print('SYNTHETIC mean-reversion data (not live auction performance)')
    print(f'Rolling holdout: {result.folds} days, {len(result.cases)} cases; '
          f'gate={str(result.accepted).lower()}, emitted items={len(predictions)}')
    print(f'{"Method":<21} {"Log-price MAE":>13}')
    for label, mae in (('Ridge', result.model_mae),
                       ('Persistence', result.persistence_mae),
                       ('_market_value', result.market_mae)):
        print(f'{label:<21} {mae:13.6f}')
    print('Replay: hypothetical asks; margin judged at next-day observed ask')
    print(f'{"Buy basis":<21} {"Buys":>5} {"Miss margin":>12} {"Good buys skipped":>17}')
    for name, cap in (('Heuristic', False), ('Ridge downside cap', True)):
        buys, misses, skipped_good = replay(result.cases, cap)
        print(f'{name:<21} {buys:5d} {misses:12d} {skipped_good:17d}')
    return not result.accepted


if __name__ == '__main__':
    sys.exit(main())
