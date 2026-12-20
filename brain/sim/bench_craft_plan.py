#!/usr/bin/env python3
"""Benchmark real craft queue builds and compare complete plans to a Git ref."""

import argparse
import subprocess
from pathlib import Path
from statistics import median
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
ADDON = Path("addons/GoblinMind")
SAMPLES = 9
BUILDS = 30
SIZES = ((200, 1), (800, 5), (2000, 40), (5000, 150))

FIXTURE = r'''
local C = GM.Crafting
local plan
local stock, prices = {}, {}
GM.ItemEntry = function(id) return prices[id] end
GM.TSMMarket = function() end
GM.BagCount = function(id) return (stock[id] or {}).bags or 0 end
GM.ItemName = function(id) return "item " .. id end
GM.Money = tostring
GM.Inventory = { Count = function(id) return stock[id] or {} end }
GM.PlanQueue = { SetScanPlan = function(p) plan = p end }

local function setup(bookSize, queueSize, covered)
	local recipes, queue, order = {}, {}, {}
	stock, prices = {}, { [4000001] = { mkt = 100 }, [5000001] = { mkt = 2 } }
	GoblinMindCrafting = { recipes = recipes, queue = queue, queueOrder = order }
	local function recipe(rid, output, mats, unlearned)
		recipes[rid] = { itemID = output, mats = mats, unlearned = unlearned }
	end
	recipe(300000, 4000001, { { id = 5000001, qty = 1 } })
	recipe(300010, 3000001, {}, true)
	for i = 1, queueSize do
		local rid, output, intermediate, raw = 100000 + i, 1000000 + i, 2000000 + i, 3000000 + i
		recipe(rid, output, { { id = intermediate, qty = 1 }, { id = raw, qty = 2 } })
		recipe(200000 + i, intermediate, { { id = 4000001, qty = 1 } })
		recipe(400000 + i, intermediate, { { id = 4000001, qty = 2 } })
		prices[intermediate], prices[raw] = { mkt = 1000 }, { mkt = 10 + i }
		queue[rid], order[i] = 1, rid
		if covered then
			stock[intermediate], stock[raw] = { bags = 1, allTotal = 1 }, { bags = 2, allTotal = 2 }
		elseif i % 3 == 0 then
			stock[raw] = { bank = 1, allTotal = 1 }
		end
	end
	for i = 1, bookSize - 3 * queueSize - 2 do
		recipe(600000 + 3 * i, 6000000 + i, {})
	end
end

local function build(count)
	for _ = 1, count do assert(C.QueueEmit()) end
end

local function plans()
	build(1)
	local queued, missing = plan, C.QueueMissing()
	C.Queue(GoblinMindCrafting.queueOrder[1], 1)
	return { queued = queued, single = plan, missing = missing }
end

return setup, build, plans
'''


def load(runtime, source, book_size, queue_size, covered):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    gm = lua.globals().GM
    lua.execute((ROOT / ADDON / "Model/Pricing.lua").read_text(encoding="utf-8"), "GoblinMind", gm)
    lua.execute(source, "GoblinMind", gm)
    setup, build, plans = lua.execute(FIXTURE)
    setup(book_size, queue_size, covered)
    build(5)
    return build, plans


def unpack(runtime, value):
    if runtime.lua_type(value) == "table":
        return {key: unpack(runtime, child) for key, child in value.items()}
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="Git ref with the old Crafting.lua")
    args = parser.parse_args()
    path = ADDON / "Model/Crafting.lua"
    before = subprocess.check_output(
        ["git", "show", f"{args.baseline}:{path.as_posix()}"], cwd=ROOT, encoding="utf-8"
    )
    after = (ROOT / path).read_text(encoding="utf-8")
    print(f"Median of {SAMPLES} samples of {BUILDS} QueueEmit builds each; setup and parity excluded.")
    print("| Runtime | Recipes | Queued | Stock | Before (ms/build) | After (ms/build) | Speedup |")
    print("| --- | ---: | ---: | --- | ---: | ---: | ---: |")
    cases = [(book, queued, False) for book, queued in SIZES] + [(5000, 1, True)]
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for book, queued, covered in cases:
            states = [load(runtime, source, book, queued, covered) for source in (before, after)]
            timings = [[], []]
            for sample in range(SAMPLES):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    build, _ = states[i]
                    start = perf_counter()
                    build(BUILDS)
                    timings[i].append((perf_counter() - start) * 1000 / BUILDS)
            old_ms, new_ms = map(median, timings)
            old, new = (unpack(runtime, plans()) for _, plans in states)
            for key in old:
                assert old[key] == new[key], f"{label}, {book}/{queued}, {key} differs"
            stock = "covered" if covered else "shortfalls"
            print(f"| {label} | {book:,} | {queued} | {stock} | {old_ms:.3f} | "
                  f"{new_ms:.3f} | {old_ms / new_ms:.2f}x |")
    print("Parity: all queue plans, single-recipe plans, and missing maps identical on both runtimes.")
    print("Shortfall cases include duplicate outputs, nested sub-crafts, unlearned rows, and raw buys.")


if __name__ == "__main__":
    main()
