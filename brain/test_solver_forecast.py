#!/usr/bin/env python3
"""Drive the forecast-aware plan on Lua 5.1 and LuaJIT; --ref selects Lua sources."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SETUP = r'''
local function noop() end
GM.View = { Register = noop }
GM.Money = tostring
GM.Auctioning = { Cheapest = function(asks) return asks[1].unit end }
GM.Time.Now = time
GM.Scope = function() return "Normal-Alliance" end
GM.AH = {
	BookKey = function(id, key) return key or id end,
	IsCommodity = function() return false end,
	DepositCost = function() return 0 end,
}
GM.ItemEntry = function() return { p = 120, vel = 2 } end
GM.Groups = {
	GetOps = function() return {} end,
	EvalOp = function(_, field)
		if field == "normal" then return 120 end
		return nil
	end,
}
GM.Model = { Pref = noop }
GM.BagCount = function() return 1 end
GM.BankCount = function() return 0 end
GetMoney = function() return 10000 end
'''
CASES = r'''
local PQ = GM.PlanQueue
local plan
PQ.Enqueue = function(p) plan = p end
local asks = { { qty = 1, unit = 60 }, { qty = 2, unit = 90 } }
local function result(p)
	return p.qty, p.spend, p.postPrice, p.daysToClear, p.ev
end
return {
	solver = function(forecast, riskBudget, owned)
		local p, err = GM.Solver.Plan(asks, 120, nil, 10000, 2,
			{ normal = 120, forecast = forecast, riskBudget = riskBudget, owned = owned })
		if not p then return err end
		return result(p)
	end,
	queue = function(f, stale, foreign, key)
		local items = { [123] = { f = f, ft = stale and time() or time() + 1 },
			variant = { f = 80, ft = time() + 1 } }
		local scope = foreign and "Other-Alliance" or "Normal-Alliance"
		GoblinMindDB = { items = items, realms = {
			[scope] = { items = items, forecast = { version = 1 } } } }
		PQ.Solve(asks, 123, key)
		return result(plan)
	end,
}
'''


def source(path, ref):
    if ref:
        return subprocess.check_output(['git', 'show', f'{ref}:{path}'],
                                       cwd=ROOT, encoding='utf-8')
    return (ROOT / path).read_text(encoding='utf-8')


def run(label, runtime, ref):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(source('brain/sim/wow_stub.lua', ref))
    lua.execute(SETUP)
    for name in ('Solver', 'PlanQueue'):
        lua.execute(source(f'addons/GoblinMind/{name}.lua', ref),
                    'GoblinMind', lua.globals().GM)
    cases = lua.execute(CASES)
    solver, queue = cases.solver, cases.queue
    checks = (
        ('no model', solver(None), (3, 240, 120, 1.5, 102)),
        ('upside has no effect', solver(180), (3, 240, 120, 1.5, 102)),
        ('downside cuts second buy', solver(80), (1, 60, 120, 0.5, 54)),
        ('drop blocks all buys', solver(50), 'no buy path — cheapest 60 > ceiling 42'),
        ('risk budget unchanged', solver(180, .01), (1, 60, 120, 0.5, 54)),
        ('scope forecast reaches Solver', queue(80), (1, 60, 120, 1, 168)),
        ('missing forecast falls back', queue(None), (3, 240, 120, 2, 216)),
        ('expired forecast falls back', queue(80, True), (3, 240, 120, 2, 216)),
        ('foreign forecast falls back', queue(80, False, True), (3, 240, 120, 2, 216)),
        ('variant uses its own forecast', queue(110, False, False, 'variant'),
         (1, 60, 120, 1, 168)),
        ('uncovered variant ignores base', queue(50, False, False, 'unknown'),
         (3, 240, 120, 2, 216)),
    )
    failures = 0
    for name, got, expected in checks:
        ok = got == expected
        detail = f'{got!r}' if ok else f'{got!r} != {expected!r}'
        print(f'{label}: {"ok" if ok else "FAIL"} {name}: {detail}')
        failures += not ok
    return failures


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref')
    args = parser.parse_args()
    failures = sum(run(label, runtime, args.ref)
                   for label, runtime in (('Lua 5.1', lua51), ('LuaJIT', luajit21)))
    print(f'Solver forecast: {22 - failures}/22 checks passed')
    raise SystemExit(bool(failures))
