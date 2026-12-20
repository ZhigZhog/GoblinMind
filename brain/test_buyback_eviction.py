#!/usr/bin/env python
"""Drive merchant events and the money feed with the real addon ledger."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
MERCHANT = r'''
local slots = {}
GetNumBuybackItems = function() return #slots end
GetBuybackItemLink = function(slot)
	local id = slots[slot]
	return id and id ~= 0 and "|Hitem:" .. id .. "|h[Item]|h" or nil
end
GetBuybackItemInfo = function(slot) return "Item", nil, 20, 1 end
BuyMerchantItem = function() end
BuybackItem = function(slot) table.remove(slots, slot) end
hooksecurefunc = function(name, post)
	local original = _G[name]
	_G[name] = function(...)
		original(...)
		post(...)
	end
end
return slots
'''

SCENARIO = r'''
local slots = ...
local ledger = GM.Ledger
local function money(delta)
	GoblinMindSettings._money = (GoblinMindSettings._money or 0) + delta
	fire_event("PLAYER_MONEY")
	_NOW.t = _NOW.t + 1
	run_due()
	-- the flush's inner +0.1s re-verify lands past the frozen now —
	-- a second advance drains it (real time flows, the sim must step)
	_NOW.t = _NOW.t + 0.2
	run_due()
end
return function(scenario)
	ledger.Init()
	money(1000)
	local initialSize = scenario == "batch from 11" and 11 or 12
	for slot = 1, initialSize do slots[slot] = 100 + slot end
	if scenario == "missing link" then slots[4] = 0 end
	fire_event("MERCHANT_SHOW")
	local function sell(id)
		if #slots == 12 then table.remove(slots, 1) end
		table.insert(slots, id)
	end
	local repair = true
	if scenario == "hooked buyback" then
		BuybackItem(2)
		repair = false
	elseif scenario == "unhooked buyback" then
		table.remove(slots, 2)
		repair = false
	elseif scenario == "hooked buyback and sale" then
		BuybackItem(2)
		sell(113)
		repair = false
	else
		sell(113)
		if scenario == "batch from 11" then sell(114) end
	end
	fire_event("MERCHANT_UPDATE")
	fire_event("BUYBACK_UPDATE")
	local pending = ledger.Pending().buys
	local firstExpense = #ledger.db.gold + 1
	money(-250)
	-- A second unrelated spend must not consume a leftover duplicate.
	if not repair then money(-40) end
	local gold = ledger.db.gold
	return pending, ledger.db.transactions, #gold >= firstExpense and gold[#gold].je.ext or nil
end
'''


def run(runtime, scenario):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute('GM.CharKey = function() return "Tester-Realm" end; '
                'GM.LinkID = function(link) return link and tonumber(link:match("item:(%d+)")) end; '
                'GM.VendorSellPrice = function() return 20 end')
    slots = lua.execute(MERCHANT)
    for name in ("Model/Ledger", "Model/Vendoring"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    pending, tx, expense = lua.execute(SCENARIO, slots)(scenario)
    sales = sorted(row.i for row in tx.values() if row.ty == "vendor")
    buys = [(row.i, row.u) for row in tx.values() if row.ty == "vendorbuy"]
    return pending, sales, buys, expense


class BuybackEvictionTest(unittest.TestCase):
    def test_buyback_and_repair_at_capacity(self):
        cases = {
            # Pending buys after merchant events, vendor sales, vendor buys,
            # and the last external expense (copper).
            "eviction": (0, [113], [], 250),
            "missing link": (0, [113], [], 250),
            "batch from 11": (0, [113, 114], [], 250),
            "hooked buyback": (1, [], [(102, 250)], 40),
            "unhooked buyback": (1, [], [(102, 250)], 40),
            "hooked buyback and sale": (1, [113], [(102, 250)], 40),
        }
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for scenario, expected in cases.items():
                with self.subTest(runtime=label, scenario=scenario):
                    actual = run(runtime, scenario)
                    print(f"{label} {scenario}: {actual}", flush=True)
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
