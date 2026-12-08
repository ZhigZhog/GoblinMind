"""The portfolio solver (M.E) — stdlib-only, shipped.

Selects the reset sweep set the emitted `plan` table ranks: maximize
summed modeled EV subject to the capital budget the SavedVariables
report (gold × riskBudget − open-position exposure). Candidates are
the scope's items whose reset signal carried an `ev` — which already
means the demand model answered and its vel/veln won the feed race.

The problem is a 0-1 knapsack (each sweep is atomic — take it or
skip it). Budget is in copper, far too fine-grained for exact DP, so
this is the standard greedy approximation: sort by ev-per-copper,
take while capital lasts, then a single-item swap pass trades the
worst pick for the best skip whenever that strictly gains EV.
"""
import math


def gold_on_hand(settings, bychar=None):
    """Account gold in copper. Preferred source: the wealthHist
    samples in GoblinMindSettings — each {t, g, c} carries a real
    GetMoney() snapshot tagged by char, so the latest sample per char
    summed is current gold on hand. Falls back to replaying the
    ledger journal's cash legs (Ledger.Accounts arithmetic) per char,
    clamped at 0 — a bucket whose journal predates tracking replays
    negative. None when neither source has any data, so the caller
    can tell "broke" (0) from "can't see the wallet" (None)."""
    w = (settings or {}).get('wealthHist')
    if w:
        latest = {}
        for s in (w.values() if isinstance(w, dict) else w):
            if not isinstance(s, dict):
                continue
            g = s.get('g')
            if not isinstance(g, (int, float)) or not math.isfinite(g):
                continue
            c = s.get('c') or '_'
            if c not in latest or (s.get('t') or 0) > (
                    latest[c].get('t') or 0):
                latest[c] = s
        if latest:
            return int(sum(s['g'] for s in latest.values()))
    total, seen = 0, False
    for c in (bychar or {}).values():
        if not isinstance(c, dict):
            continue
        cash = 0
        for stream in (c.get('gold'), c.get('transactions')):
            entries = (stream.values() if isinstance(stream, dict)
                       else stream) or ()
            for e in entries:
                je = e.get('je') if isinstance(e, dict) else None
                d = (je or {}).get('cash')
                if isinstance(d, (int, float)) and math.isfinite(d):
                    cash += d
                    seen = True
        total += max(0, int(cash))
    return total if seen else None


def exposure_from_positions(resets):
    """Capital still at risk across tracked resets: Σ basis × held
    (bought − sold). Plan-queue reserves are transient client state —
    the emitted budget nets out committed holdings only."""
    total = 0
    for p in (resets or {}).values():
        if not isinstance(p, dict):
            continue
        # basis < 0 or non-numeric fields are corrupt, not a credit —
        # clamp/skip rather than let them move the budget
        bought, sold, basis = (p.get(k) for k in ('bought', 'sold', 'basis'))
        if not all(isinstance(v, (int, float)) for v in
                   (bought or 0, sold or 0, basis or 0)):
            continue
        held = (bought or 0) - (sold or 0)
        if held > 0:
            total += max(0, basis or 0) * held
    return int(total)


def solve(candidates, budget):
    """Greedy density knapsack over reset candidates.

    candidates: iterable of {iid, qty, cost, ev, uc} — cost>0, ev>0.
    budget: copper ceiling. Returns a ranked list of picks (same dict
    shape plus 'rank'), best-first. Empty list when nothing fits."""
    cands = [dict(c) for c in candidates
             if c.get('cost') and c['cost'] > 0
             and c.get('ev') and c['ev'] > 0]
    cands.sort(key=lambda c: (-c['ev'] / c['cost'], -c['ev'], c['iid']))
    picked, skipped, spent = [], [], 0
    for c in cands:
        if spent + c['cost'] <= budget:
            c['rank'] = len(picked) + 1
            picked.append(c)
            spent += c['cost']
        else:
            skipped.append(c)
    # one swap pass: drop the least-efficient pick if a skipped
    # candidate's (freed budget) package nets more EV — repeat until
    # no strictly-improving swap exists, bounded by candidate count.
    for _ in range(len(cands)):
        if not picked:
            break
        worst = min(picked, key=lambda c: c['ev'] / c['cost'])
        room = budget - (spent - worst['cost'])
        best = max((c for c in skipped if c['cost'] <= room),
                   key=lambda c: c['ev'], default=None)
        if best is None or best['ev'] <= worst['ev']:
            break
        picked.remove(worst)
        skipped.remove(best)
        skipped.append(worst)
        spent += best['cost'] - worst['cost']
        picked.append(best)
    picked.sort(key=lambda c: (-c['ev'] / c['cost'], -c['ev'], c['iid']))
    for i, c in enumerate(picked):
        c['rank'] = i + 1
    return picked
