#!/usr/bin/env python3
"""Compare cold Crafting.List builds against a base revision using lupa."""

import argparse
import subprocess
from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter


SIM = Path(__file__).resolve().parent
ROOT = SIM.parent.parent
ADDON = Path('addons/GoblinMind')
RUNS = 5
BUCKETS = 20
ITEMS = 1200
LOTS = 5000

STUBS = r'''
_NAME, _REALM = "Crafter", "Sim"
function GetRealmName() return _REALM end
SlashCmdList = {}
'''

FIXTURE = r'''
local rows, full = {}, true
local inv = GM.Inventory
local own = GM.CharKey()
GM.AH = { open = true }
GM.Ledger = { Record = function() end }
GM.Groups = {}
GM.BagCount = function(id) return id % 7 end
GM.BankCount = function(id) return id % 4 end
GM.Price = function(src, id)
	if src == "dbmarket" then return 100 + id % 50 end
end
C_AuctionHouse = {
	GetNumOwnedAuctions = function() return #rows end,
	GetOwnedAuctionInfo = function(i) return rows[i] end,
	HasFullOwnedAuctionResults = function() return full end,
}

local function lot(id, qty, buyout, aid, status)
	return { itemID = id, quantity = qty, buyoutAmount = buyout,
		auctionID = aid, status = status }
end

local function counts()
	_NOW.t = _NOW.t + 1
	return inv.Count(1).auction, inv.Count(2).auction
end

function check_snapshots()
	local sv = GoblinMindSettings
	sv.owned = { [own] = { at = time(), rows = {
		["1:2:10"] = { itemID = 1, qty = 2, n = 2, buyout = 10 },
		["1:3:11"] = { itemID = 1, qty = 3, buyout = 11 },
		["2:9:10"] = { itemID = 2, qty = 9, buyout = 10, at = time() - 5, tLeft = 4 },
	} } }
	fire_event("PLAYER_LOGIN")
	local a, b = counts()
	assert(a == 5 and b == 0, "restored snapshot (expired row excluded)")

	sv.owned[own].rows = { ["2:7:10"] = { itemID = 2, qty = 7, buyout = 10 } }
	inv.MigrateKeys()
	a, b = counts()
	assert(a == 0 and b == 7, "migration reload replaces restored rows")
	local saved = sv.owned
	sv.owned = nil
	inv.MigrateKeys()
	a, b = counts()
	assert(a == 0 and b == 0, "migration with no snapshot clears counts")
	sv.owned = saved
	inv.MigrateKeys()

	rows = { lot(1, 6, 15, 1), lot(1, 6, 15, 2), lot(1, 8, 15, 3, 1) }
	fire_event("OWNED_AUCTIONS_UPDATED")
	a, b = counts()
	assert(a == 6 and b == 0, "live snapshot replaces saved rows (distinct fingerprints only)")
	assert(inv.PostedQty(1) == 12, "posted quantity still includes multiplicity")

	full, rows = false, { lot(2, 4, 15, 1) }
	fire_event("OWNED_AUCTIONS_UPDATED")
	a, b = counts()
	assert(a == 6 and b == 0, "partial refresh retains last snapshot")

	full, rows = true, {}
	fire_event("OWNED_AUCTIONS_UPDATED")
	a, b = counts()
	assert(a == 6 and b == 0, "transient empty refresh retains last snapshot")
	_NOW.t = _NOW.t + 15
	fire_event("OWNED_AUCTIONS_UPDATED")
	a, b = counts()
	assert(a == 0 and b == 0, "sustained empty replaces last snapshot")
end

function seed(items, lots)
	local alt = { bags = {}, bank = {}, at = time() }
	GoblinMindSettings.inv = { ["Alt-Sim"] = alt }
	GoblinMindCrafting = { recipes = {} }
	for id = 1, items do
		alt.bags[id], alt.bank[id] = id % 8, id % 5
		local rid = math.ceil(id / 6)
		local r = GoblinMindCrafting.recipes[rid]
		if not r then
			r = { itemID = items + rid, name = "Recipe " .. rid, mats = {} }
			GoblinMindCrafting.recipes[rid] = r
		end
		r.mats[#r.mats + 1] = { id = id, qty = 3 + id % 100 }
	end
	for i = 1, lots do
		rows[i] = lot(1 + (i - 1) % (items - 100), 1 + i % 20, i, i)
	end
	fire_event("OWNED_AUCTIONS_UPDATED")
end

function cold_lists(buckets)
	local result
	for _ = 1, buckets do
		_NOW.t = _NOW.t + 4
		result = GM.Crafting.List()
	end
	return result
end
'''


def source(name, revision):
    path = ADDON / name
    if revision is None:
        return (ROOT / path).read_text(encoding='utf-8')
    return subprocess.check_output(
        ['git', 'show', f'{revision}:{path.as_posix()}'], cwd=ROOT,
    ).decode('utf-8')


def to_python(value, runtime):
    if runtime.lua_type(value) == 'table':
        return {key: to_python(v, runtime) for key, v in value.items()}
    return value


def measure(runtime, revision):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((SIM / 'wow_stub.lua').read_text(encoding='utf-8'))
    lua.execute(STUBS)
    for name in ('Core/Core.lua', 'Model/Inventory.lua', 'Model/Crafting.lua'):
        lua.execute(source(name, revision), 'GoblinMind', lua.globals().GM)
    lua.execute(FIXTURE)
    g = lua.globals()
    g.check_snapshots()
    g.seed(ITEMS, LOTS)
    g.cold_lists(2)  # untimed warmup, including for LuaJIT
    times = []
    for _ in range(RUNS):
        start = perf_counter()
        result = g.cold_lists(BUCKETS)
        times.append((perf_counter() - start) * 1000)
    assert g.GM.Crafting._listCalls == 2 + RUNS * BUCKETS
    counts = [to_python(g.GM.Inventory.Count(i), runtime) for i in range(1, ITEMS + 1)]
    return median(times), to_python(result, runtime), counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True, help='Git revision to compare with the working tree')
    args = parser.parse_args()
    print(f'{LOTS} lots, {ITEMS} reagents, {ITEMS // 6} recipes; '
          f'median of {RUNS} runs of {BUCKETS} cold C.List() builds')
    timings = []
    for engine, name in [('lua51', 'Lua 5.1'), ('luajit21', 'LuaJIT 2.1')]:
        runtime = import_module(f'lupa.{engine}')
        before, before_rows, before_counts = measure(runtime, args.base)
        after, after_rows, after_counts = measure(runtime, None)
        assert before_rows == after_rows and before_counts == after_counts, name
        assert len(after_rows) == ITEMS // 6
        timings.append(f'| {name} | {before:,.2f} | {after:,.2f} | {before / after:.2f}x |')
        auction_total = sum(c['auction'] for c in after_counts)
        stock_total = sum(c['allTotal'] for c in after_counts)
        assert auction_total == LOTS // 20 * sum(range(1, 21))
        print(f'{name}: {ITEMS // 6} recipe rows and {ITEMS} inventory counts identical '
              f'({auction_total:,} auction units, {stock_total:,} total stock).')
    print('| Runtime | Before (ms) | After (ms) | Speedup |')
    print('| --- | ---: | ---: | ---: |')
    print('\n'.join(timings))
    print('Both revisions and runtimes: snapshot restore, migration, live swap, '
          'partial/empty holds, and sustained-empty swap passed.')


if __name__ == '__main__':
    main()
