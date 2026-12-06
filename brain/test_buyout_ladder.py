#!/usr/bin/env python
"""Standalone buyout ladder: lot selection, bag batching, skip, rescan,
and the executor handoff — the real
Reset/Ladder/PlanQueue/AH Lua under the WoW stub.

    python brain/test_buyout_ladder.py [--ref <git-ref>]
"""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21

import test_reset_planner as reset

ROOT = Path(__file__).resolve().parents[1]

SCENARIO = r'''
local LD, PQ = GM.Ladder, GM.PlanQueue
PQ.Refresh = function() end
PQ.Enqueue = function(plan)
	for i, s in ipairs(plan.steps) do
		local ok, err = PQ.ValidateStep(s)
		if not ok then return nil, "step " .. i .. ": " .. err end
	end
	PQ.plan, PQ.stepIndex = plan, 1
	return true
end
local id, gear = 123, 456
local function fresh(gold)
	GoblinMindSettings._money = gold or 100000
	GoblinMindHistory.resets = {}
	PQ.plan, PQ.stepIndex = nil, 1
	FREE = 99
end
local function ladder()
	return { { unit = 320, qty = 10 }, { unit = 300, qty = 10 },
		{ unit = 310, qty = 4, own = true }, { unit = 1200, qty = 5 } }
end
local function legs(plan, from)
	local t = {}
	for i = from or 1, #plan.steps do
		local s = plan.steps[i]
		t[#t + 1] = s.kind .. (s.auctionID and (" #" .. s.auctionID) or "")
			.. ":" .. s.qty .. (s.total and ("=" .. s.total) or "")
			.. (s.bagBase and ("@" .. s.bagBase) or "")
	end
	return table.concat(t, ",")
end
local function emit(asks, opts)
	local plan, err = LD.Emit(asks.id or id, asks, opts)
	return plan and legs(plan) or err
end

fresh()
check("commodity: every honest unit up to the ceiling, own lot skipped",
	emit(ladder(), { maxUnit = 320 }), "buy:20=6200,mailcollect:20@0")
check("plan carries spend, units and ceiling for the planner summary",
	PQ.plan.mode .. " " .. PQ.plan.spend .. " " .. PQ.plan.qty .. " " .. PQ.plan.maxUnit,
	"ladder 6200 20 320")
check("expected unit is the batch's average, not the ceiling",
	PQ.plan.steps[1].unit, 310)
check("a ceiling between levels stops at the cheaper level",
	emit(ladder(), { maxUnit = 319 }), "buy:10=3000,mailcollect:10@0")
check("quantity cap takes the next level in part",
	emit(ladder(), { maxUnit = 2000, maxQty = 15 }), "buy:15=4600,mailcollect:15@0")
fresh(5000)
check("gold caps the ladder at what it can pay for",
	emit(ladder(), { maxUnit = 2000 }), "buy:16=4920,mailcollect:16@0")
fresh()
FREE = 1
check("one free slot batches by stack, each batch at its own slice price",
	emit(ladder(), { maxUnit = 320 }),
	"buy:10=3000,mailcollect:10@0,buy:10=3200,mailcollect:10@10")
PQ.SkipStep()
check("skipping a batch drops its collect, the next collect rebases",
	legs(PQ.plan, PQ.stepIndex), "buy:10=3200,mailcollect:10@0")
check("skipped batch leaves the spend", PQ.plan.spend .. " " .. PQ.plan.qty, "3200 10")

fresh()
local lots = { id = gear,
	{ id = 1, unit = 500, qty = 1 }, { id = 2, unit = 600, qty = 1 },
	{ unit = 650, qty = 1 }, { id = 3, unit = 700, qty = 1, total = 700 },
	{ id = 4, unit = 800, qty = 1 } }
FREE = 2
check("gear buys whole lots by auction id, book lots skipped, two per bag batch",
	emit(lots, { maxUnit = 700 }),
	"buy #1:1=500,buy #2:1=600,mailcollect:2@0,buy #3:1=700,mailcollect:1@2")
PQ.SkipStep()
check("skipping one lot shrinks its batch's collect and rebases the next",
	legs(PQ.plan, PQ.stepIndex), "buy #2:1=600,mailcollect:1@0,buy #3:1=700,mailcollect:1@1")
check("book-only gear ladder asks for a scan",
	emit({ id = gear, { unit = 500, qty = 1 } }, { maxUnit = 700 }),
	"scan the item — book lots can't be bought out")
check("nothing at or under the ceiling",
	emit(ladder(), { maxUnit = 299 }),
	"nothing you can afford is listed at or under that price")
check("no ceiling, no ladder", emit(ladder(), {}), "set a unit-price ceiling for the ladder")
FREE = 0
check("full bags refuse the ladder", emit(ladder(), { maxUnit = 320 }),
	"bags full — the ladder collects into your bags; free a slot")

-- the emitted steps run through the real executors
fresh()
local calls = {}
C_AuctionHouse = C_AuctionHouse or {}
C_AuctionHouse.StartCommoditiesPurchase = function(i, q, u) calls[#calls + 1] = "start " .. i .. " " .. q .. " " .. u end
C_AuctionHouse.ConfirmCommoditiesPurchase = function(i, q) calls[#calls + 1] = "confirm " .. i .. " " .. q end
C_AuctionHouse.PlaceBid = function(a, t) calls[#calls + 1] = "buyout #" .. a .. " " .. t end
GM.AH.open = true
LD.Emit(id, ladder(), { maxUnit = 320 })
GM.AH.Execute(PQ.plan.steps[1])
fire_event("COMMODITY_PRICE_UPDATED", 310, 6200)
GM.AH.Execute({ kind = "confirm" })
LD.Emit(gear, lots, { maxUnit = 600 })
GM.AH.Execute(PQ.plan.steps[1])
check("commodity batch stages one quote and confirms; gear lot buys out by id",
	table.concat(calls, " | "), "start 123 20 310 | confirm 123 20 | buyout #1 500")
GM.AH.pendingConfirm = nil

-- RESCAN re-emits from a fresh scan; bought units leave the cap
fresh()
FREE = 1
LD.Emit(id, ladder(), { maxUnit = 2000, maxQty = 25 })
PQ.stepIndex = 3
GM.AH.ScanItem = function(i, _, done) done({ { unit = 330, qty = 30 } }) end
local done
LD.Rescan(PQ.plan, function(ok, err) done = ok and "ok" or err end)
check("rescan re-emits what is still listed, minus units already bought",
	done .. " " .. legs(PQ.plan), "ok buy:10=3300,mailcollect:10@0,buy:5=1650,mailcollect:5@10")
'''

def git_source(ref, path):
    if not ref:
        return (ROOT / path).read_text(encoding="utf-8")
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT).decode("utf-8")


def run(label, runtime, ref):
    results = []

    def check(name, actual, expected):
        ok = actual == expected
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual}"
              + ("" if ok else f" (expected {expected})"))

    def load(lua, module):
        lua.execute(git_source(ref, f"addons/GoblinMind/{module}"),
                    "GoblinMind", lua.globals().GM, name=f"@{module}")

    def guarded(fn):
        try:
            fn()
        except Exception as e:  # missing module on the base ref
            check("scenario runs", str(e).splitlines()[0], "no error")

    def model():
        lua = runtime()
        lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
        lua.execute(reset.SETUP)
        for module in ("AH.lua", "Auctioning.lua", "TradePlan.lua", "PlanQueue.lua",
                       "Intel.lua", "Reset.lua", "Ladder.lua"):
            load(lua, module)
        lua.globals().check = check
        lua.execute(SCENARIO)

    guarded(model)
    print(f"{label}: {sum(results)}/{len(results)} checks passed")
    return bool(results) and all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua at this git ref")
    args = parser.parse_args()
    results = (run("Lua 5.1", lua51.LuaRuntime, args.ref),
               run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref))
    raise SystemExit(0 if all(results) else 1)
