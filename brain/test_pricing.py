#!/usr/bin/env python
"""Pricing regression checks; --benchmark main also compares against main."""

import argparse
import hashlib
import statistics
import subprocess
import time
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
ITEMS = 5000
SAMPLES = 5

FIXTURE = r'''
local items = {}
for id = 1, ... do
	local market = 10000 + id * 41
	items[id] = {
		mkt = id % 7 ~= 0 and market or nil,
		mb = id % 5 ~= 0 and market - 800 or nil,
	}
	ITEM_DB[id] = { sell = id % 11 ~= 0 and 30 + id or nil }
end
GM.ItemEntry = function(id) return items[id] end
GM.TSMMarket = function() return nil end
GM.Crafting = { MatPrice = function(id) return id * 37 end }
GoblinMindPrices = { customSources = {
	floorprice = "max(vendorsell, 10s)",
	marketanchor = "first(dbminbuyout, 80% dbmarket, floorprice)",
	targetprice = "max(floorprice, 120% marketanchor + i:1 / 4)",
} }
'''

CHECKS = r'''
local Eval = GM.Pricing.Eval
local sources = GoblinMindPrices.customSources

local function expect(expr, value, err)
	local actual, actualErr = Eval(expr, 1)
	assert(actual == value and actualErr == err,
		tostring(expr) .. ": got " .. tostring(actual) .. ", " .. tostring(actualErr))
end

return {
	{ "cold and repeated malformed input", function()
		for pass = 1, 2 do
			expect(false, nil, "empty")
			expect("", nil, "empty")
			expect("i:x", nil, "bad item ref at 1")
			expect("2 + .", nil, "bad number at 5")
			expect("bad@", nil, 'unexpected char "@"')
			expect("1g 2", nil, "trailing input")
			expect("1g +", nil)
			expect("max(1g,", nil)
			expect("max(1g 2)", nil, "trailing input")
			expect("1 / 0", nil)
		end
	end },
	{ "self and mutual cycles; reuse after a cycle", function()
		sources.cyclea = "cyclea"
		for pass = 1, 2 do expect("cyclea", nil) end
		sources.cyclea = "cycleb"
		sources.cycleb = "cyclea"
		for pass = 1, 2 do expect("first(cyclea, 1g)", 10000) end
		sources.cycleb = "2g"
		expect("cyclea + cyclea", 40000)
	end },
	{ "edits, deletion, and shared formula text in nested sources", function()
		sources.edge = "1g"
		sources.otheredge = "1g"
		sources.wrapper = "edge + otheredge"
		expect("wrapper", 20000)
		sources.edge = "2g"
		expect("wrapper", 30000)
		sources.edge = "1g"
		expect("wrapper", 20000)
		sources.edge = nil
		expect("wrapper", nil)
	end },
	{ "live prices, item references, and missing prices", function()
		sources.quote = "dbmarket + i:2"
		expect("quote", 20123)
		GM.ItemEntry(1).mkt = 20000
		GM.ItemEntry(2).mkt = 30000
		expect("quote", 50000)
		assert(Eval("quote", 2) == 60000)
		GM.ItemEntry(2).mkt = nil
		expect("quote", nil)
	end },
	{ "cache hits for exact text, nested sources, and tokenizer errors", function()
		local match, matches = string.match, 0
		string.match = function(...)
			matches = matches + 1
			return match(...)
		end
		sources.cacheleaf = "10g + 4c"
		sources.cachebranch = "cacheleaf + 6c"
		expect("cachebranch", 100010)
		assert(matches > 0)
		matches = 0
		expect("cachebranch", 100010)
		assert(matches == 0)
		expect(" CacheBranch ", 100010)
		assert(matches > 0)
		expect("badcache@", nil, 'unexpected char "@"')
		matches = 0
		expect("badcache@", nil, 'unexpected char "@"')
		assert(matches == 0)
		string.match = match
	end },
	{ "FIFO cache stays bounded after 256 distinct expressions", function()
		local match, matches = string.match, 0
		string.match = function(...)
			matches = matches + 1
			return match(...)
		end
		expect("1g + 1c", 10001)
		for i = 2, 256 do expect("1g + " .. i .. "c", 10000 + i) end
		matches = 0
		expect("1g + 1c", 10001)
		assert(matches == 0)
		expect("1g + 257c", 10257)
		matches = 0
		expect("1g + 1c", 10001)
		assert(matches > 0)
		string.match = match
	end },
}
'''

WORKLOADS = r'''
local count = ...
local Groups = GM.Groups
local defaults = {}
for _, field in ipairs(Groups.OP_FIELDS) do
	if field[4] == "expr" then
		defaults[#defaults + 1] = { Groups.OP_DEFAULTS[field[2]], field[3] }
	end
end
local nested = { belowPrice = "round(max(targetprice, 1g25s) - 50c, 5c)" }

return {
	{ "Group defaults", count * #defaults, function()
		local out, n = {}, 0
		for id = 1, count do
			for _, field in ipairs(defaults) do
				n = n + 1
				out[n] = Groups.EvalOp(field[1], field[2], id) or false
			end
		end
		return out
	end },
	{ "Nested custom sources", count * 12, function()
		local out, n = {}, 0
		for pass = 1, 12 do
			for id = 1, count do
				n = n + 1
				out[n] = Groups.EvalOp(nested, "belowPrice", id) or false
			end
		end
		return out
	end },
}
'''


def source(path, ref=None):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path.as_posix()}"], cwd=ROOT
        ).decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def runtime(engine, ref=None):
    lua = engine.LuaRuntime()
    lua.execute(source(Path("brain/sim/wow_stub.lua")))
    lua.execute(FIXTURE, ITEMS)
    for module in ("Model/Pricing.lua", "Model/Groups.lua"):
        lua.execute(source(ADDON / module, ref), "GoblinMind", lua.globals().GM)
    return lua


def measure(lua, run, count):
    run()  # warm the cache and the JIT outside the measurement
    durations = []
    for _ in range(SAMPLES):
        lua.gccollect()
        start = time.perf_counter()
        results = run()
        durations.append((time.perf_counter() - start) * 1000)
    return statistics.median(durations), tuple(results[i] for i in range(1, count + 1))


def check_farm_cost(lua):
    lua.execute(source(ADDON / "Model/Drops.lua"), "GoblinMind", lua.globals().GM)
    lua.execute("""
        ITEM_DB[99] = { sell = 1500 }
        GM.ItemQuality = function() return 0 end
        GM.db.drops, GM.db.dropsN = { [99] = { mob = { q = 20 } } }, { mob = 20 }
        GM.Gather = { ItemVal = GM.FarmValue }
        assert(GM.Drops.FarmCost(99) == 1500, "initial source value")
        GM.Model.SetPref("tuning.ah.pricing.farmVendorCap", 1000)
        assert(GM.Drops.FarmCost(99) == 0, "cached farm cost survived a tuning edit")
        GM.Model.SetPref("tuning.ah.pricing.farmVendorCap", 1500)
        assert(GM.Drops.FarmCost(99) == 1500, "updated source value")
    """)


def benchmark(engine, ref):
    before, after = runtime(engine, ref), runtime(engine)
    bench_before, bench_after = (
        lua.execute(WORKLOADS, ITEMS) for lua in (before, after)
    )
    assert len(bench_before) == len(bench_after)
    for i in range(1, len(bench_after) + 1):
        previous, current = bench_before[i], bench_after[i]
        name, count, run = current[1], current[2], current[3]
        assert (name, count) == (previous[1], previous[2])
        before_ms, expected = measure(before, previous[3], count)
        after_ms, actual = measure(after, run, count)
        assert actual == expected, f"{name}: baseline and working tree results differ"
        digest = hashlib.sha256(repr(actual).encode("ascii")).hexdigest()
        print(f"| {after.lua_implementation} | {name} | {count:,} | {before_ms:,.2f} | "
              f"{after_ms:,.2f} | {before_ms / after_ms:.2f}x | {digest} |", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", metavar="BASE_REF", help="compare against this Git ref")
    args = parser.parse_args()
    engines = (lua51, luajit21)
    if args.benchmark:
        print(f"Median of {SAMPLES} warmed runs over {ITEMS:,} item IDs per workload; "
              f"{args.benchmark} vs working tree. Results compared element by element.")
        print("| Runtime | Workload | Calls | Before (ms) | After (ms) | Speedup | Matching SHA-256 |")
        print("| --- | --- | ---: | ---: | ---: | ---: | --- |")
        for engine in engines:
            benchmark(engine, args.benchmark)
    else:
        for engine in engines:
            lua = runtime(engine)
            checks = lua.execute(CHECKS)
            for i in range(1, len(checks) + 1):
                name, check = checks[i][1], checks[i][2]
                check()
                print(f"  ok  {name}")
            check_farm_cost(lua)
            print("  ok  farm cost revalues a cached source after price tuning")
            print(f"{lua.lua_implementation}: {len(checks) + 1} pricing checks passed")


if __name__ == "__main__":
    main()
