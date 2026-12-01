#!/usr/bin/env python
"""Drive Banking's real gbank deposit (gmove to gbank) under Lua 5.1 and LuaJIT.

`python brain/test_gbank_deposit_slot.py [--ref <git-ref>]` checks the working
tree, or Banking.lua at that ref.
"""

import argparse
import sys
import unittest

from sim.bench_bank_slot_counts import RUNTIMES, banking_source


STUB = """
local fixture, drops
tinsert = table.insert
GM = {
    CarriedBagMax = function() return 0 end,
    BankContainerList = function() return {} end,
    LinkID = function(link) return tonumber(link:match("item:(%d+)")) end,
    CC = function() return "" end,
    Print = function(msg) drops.printed = msg end,
}
GuildBankFrame = { IsShown = function() return true end }
GetCurrentGuildBankTab = function() return 1 end
GetGuildBankTabPermissions = function() return "Tab", true, true, 10 end
GetNumGuildBankSlots = function() return #fixture.tab end
GetGuildBankItemLink = function(tab, slot)
    local s = fixture.tab[slot]
    return s and ("|Hitem:" .. s[1] .. "|h") or nil
end
-- live signature: texture, itemCount, locked, isFiltered, quality
GetGuildBankItemInfo = function(tab, slot)
    local s = fixture.tab[slot]
    if not s then return nil, 0, false, false, nil end
    return 134400, s[2], false, false, 1
end
PickupGuildBankItem = function(tab, slot) drops[#drops + 1] = slot end
GetCursorInfo = function() return nil end
ClearCursor = function() end
C_Item = { GetItemInfo = function(id)
    return "Item " .. id, nil, 1, 1, 1, "Trade", "", fixture.maxStack
end }
C_Container = {
    GetContainerNumSlots = function(bag) return bag == 0 and 1 or 0 end,
    GetContainerItemInfo = function(bag, slot)
        return { itemID = fixture.bagItem, stackCount = 5 }
    end,
    PickupContainerItem = function() end,
}

function deposit(data)
    fixture, drops = data, {}
    local ok, reason = GM.Banking.Execute({ kind = "gmove", from = "bags",
        to = "gbank", itemID = data.bagItem, qty = 5 })
    return drops[1] or false, ok, reason
end
"""


def load(runtime, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.execute(source, "GoblinMind", lua.globals().GM)

    def deposit(tab, max_stack=20, item=100):
        rows = [lua.table_from(s) if s else False for s in tab]
        data = lua.table_from({"maxStack": max_stack, "bagItem": item})
        data.tab = lua.table_from(rows)
        return tuple(lua.globals().deposit(data))

    return deposit


class GBankDepositSlot(unittest.TestCase):
    source = None

    def each_runtime(self, case):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                deposit = load(runtime, self.source)
                case(deposit)
                print(f"  {name}: ok", file=sys.stderr)

    def test_full_stack_skipped_for_empty_slot(self):
        def case(deposit):
            # slot 1 holds a full 20/20 stack of the item, slot 2 is empty
            self.assertEqual(deposit([(100, 20), None]), (2, True, None))
        self.each_runtime(case)

    def test_partial_stack_still_merged(self):
        def case(deposit):
            self.assertEqual(deposit([(100, 20), None, (100, 12)]), (3, True, None))
        self.each_runtime(case)

    def test_only_full_stacks_bounces(self):
        def case(deposit):
            self.assertEqual(deposit([(100, 20), (200, 3)]),
                             (False, "bounce", "no room in the tab"))
        self.each_runtime(case)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="test Banking.lua at this git ref")
    args, rest = parser.parse_known_args()
    GBankDepositSlot.source = banking_source(args.ref)
    unittest.main(argv=[sys.argv[0], "-v", *rest])
