#!/usr/bin/env python3
"""Check Banking's scans and warehousing moves on both Lua runtimes."""

import unittest

from sim.bench_bank_slot_counts import RUNTIMES, STUB, banking_source, make_scan, snapshot


MOVE_STUB = """
local slots, cursor
function GetItemInfo() return nil, nil, nil, nil, nil, nil, nil, 20 end
function GetCursorInfo() return cursor and "item" end
C_Container.PickupContainerItem = function(bag, slot)
    local target = slots[bag][slot]
    if cursor and target and target.itemID == cursor.itemID then
        local qty = math.min(20 - target.stackCount, cursor.stackCount)
        target.stackCount = target.stackCount + qty
        cursor.stackCount = cursor.stackCount - qty
        if cursor.stackCount == 0 then cursor = nil end
    else
        slots[bag][slot], cursor = cursor or false, target or nil
    end
end
C_Container.SplitContainerItem = function(bag, slot, qty)
    local source = slots[bag][slot]
    assert(not cursor and qty > 0 and qty < source.stackCount)
    source.stackCount = source.stackCount - qty
    cursor = { itemID = source.itemID, stackCount = qty }
end

local function count(bag)
    local total = 0
    for _, row in ipairs(slots[bag]) do
        total = total + (row and row.stackCount or 0)
    end
    return total
end

function warehouse(data)
    slots = data.slots
    prepare(data)
    local result = run("WarehousingScan")
    assert(result.shown and #result.plan.steps == 1)
    local step = result.plan.steps[1]
    return step.qty, function()
        local done = GM.Banking.Execute(step)
        assert(not cursor, "move left an item on the cursor")
        return count(0), count(2), step.moved, done
    end
end
"""


def stack(item_id, count, **fields):
    return {"itemID": item_id, "stackCount": count, **fields}


def array(*rows):
    return dict(enumerate(rows, 1))


def row(path, pend, n, keep=2, cap=3):
    return {"path": path, "name": path.rsplit("/", 1)[-1], "to": "Alt",
            "keep": keep, "maxQ": cap, "pend": pend, "n": n}


def step(item_id, qty, source=None, dest=None):
    fields = {"itemID": item_id, "qty": qty, "name": f"Item {item_id}"}
    if source:
        return dict(fields, kind="move", **{"from": source, "to": dest})
    return dict(fields, kind="mail", to="Alt")


def plan(mode, *steps):
    return {"plan": {"mode": mode, "itemCount": len(steps), "steps": array(*steps)},
            "shown": True}


def check_scans(runtime, source, check_reads=True):
    prepare, run = make_scan(runtime, source)

    def check(scan, expected, reads, path=None):
        result, bags, bank = run(scan, path)
        result = snapshot(runtime, result)
        assert result == expected, (scan, path, result, expected)
        if check_reads:
            assert (bags, bank) == reads, (scan, path, (bags, bank), reads)

    slots = {
        0: [stack(10, 3), False, stack(12, 6, isLocked=True), {"itemID": 14},
            {"stackCount": 50}, stack(19, 11), stack(20, 11), stack(21, 5)],
        1: [stack(10, 4), stack(11, 4), stack(15, 1)],
        2: [stack(10, 3), stack(13, 8), False],
        3: [stack(13, 3), {"itemID": 16}],
        -3: [stack(17, 4), stack(13, 1)],
        -1: [stack(18, 99)],
    }
    groups = [
        {"path": "DefaultOnly", "items": [21],
         "opNames": {"warehousing": "Default", "mailing": "Default"}},
        {"path": "Parent", "items": [], "ops": {
            "warehousing": {"keepQty": "9"},
            "mailing": {"sendTo": "Alt", "keepQty": "2", "maxQty": "3"},
        }},
        {"path": "Parent/Child", "items": [10, 12, 13, 14, 16, 17, 18, "19", 20],
         "resolved": {
             "warehousing": {"keepQty": "9"},
             "mailing": {"sendTo": "Alt", "keepQty": "2", "maxQty": "3"},
         }},
        {"path": "Pusher", "items": [11, 15],
         "opNames": {"warehousing": "Push"}, "ops": {"mailing": {"sendTo": ""}},
         "resolved": {"warehousing": {"moveTo": "bank", "keepQty": 1},
                      "mailing": {"sendTo": ""}}},
    ]
    prepare({"slots": slots, "groups": groups})
    check("WarehousingScan", plan("warehousing", step(10, 2, "bank", "bags"),
                                  step(13, 9, "bank", "bags"), step(17, 4, "bank", "bags"),
                                  step(20, 2, "bags", "bank"), step(11, 3, "bags", "bank")),
          (11, 7))
    check("MailableGroups", {"rows": array(row("Parent", 0, 0), row("Parent/Child", 9, 3))},
          (11, 0))
    mail_plan = plan("mailing", step(10, 3), step(12, 3), step(20, 3))
    check("MailingScan", mail_plan, (11, 0))
    check("MailingScan", mail_plan, (11, 0), "Parent/Child")
    nothing_to_send = {"message": "mailing: nothing to send|r"}
    check("MailingScan", nothing_to_send, (0, 0), "Parent")
    check("MailingScan", nothing_to_send, (0, 0), "Pusher")
    check("MailingScan", nothing_to_send, (0, 0), "Unknown")

    prepare({"slots": slots, "groups": groups, "bankOpen": False, "mailOpen": False})
    check("WarehousingScan", {"message": "warehousing needs the bank frame open|r"}, (0, 0))
    check("MailingScan", {"message": "mailing needs the mailbox open|r"}, (0, 0))
    check("MailableGroups", {"rows": array(row("Parent", 0, 0), row("Parent/Child", 9, 3))},
          (11, 0))

    prepare({"slots": slots, "groups": [groups[0]]})
    check("WarehousingScan", {"message": "warehousing: nothing to move|r"}, (0, 0))
    check("MailableGroups", {"rows": {}}, (0, 0))
    check("MailingScan", nothing_to_send, (0, 0))

    prepare({"slots": {0: [stack(10, 1)]}, "groups": [
        {"path": "Parent/Child", "items": [10], "ops": {
            "warehousing": {}, "mailing": {"sendTo": "Alt"},
        }},
    ]})
    check("WarehousingScan", plan("warehousing", step(10, 1, "bags", "bank")), (1, 0))
    check("MailableGroups", {"rows": array(row("Parent/Child", 1, 1, keep=0, cap=0))}, (1, 0))
    check("MailingScan", plan("mailing", step(10, 1)), (1, 0))


class BankSlotCountsTests(unittest.TestCase):
    def test_scan_outputs_and_slot_reads(self):
        source = banking_source()
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                check_scans(runtime, source)

    def check_warehousing_moves(self, runtime):
        source = banking_source()
        cases = (
            ("single-stack deposit", [10], [], "bank", 7, 3, [(7, 3, 3, True)]),
            ("multi-stack deposit", [2, 8], [], "bank", 7, 3,
             [(8, 2, 2, False), (7, 3, 3, True)]),
            ("whole-stack deposit", [3], [], "bank", 0, 3, [(0, 3, 3, True)]),
            ("deposit into nearly full stack", [10], [19], "bank", 7, 3,
             [(9, 20, 1, False), (7, 22, 3, True)]),
            ("partial withdrawal", [], [10], "bags", 7, 7, [(7, 3, 7, True)]),
        )
        for case, bags, bank, move_to, keep, qty, expected in cases:
            with self.subTest(case=case):
                lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                lua.execute(STUB + MOVE_STUB)
                lua.execute(source, "GoblinMind", lua.globals().GM)
                planned, click = lua.globals().warehouse(lua.table_from({
                    "slots": {0: [*(stack(10, n) for n in bags), False],
                              2: [*(stack(10, n) for n in bank), False]},
                    "groups": [{"path": "Warehouse", "items": [10], "ops": {
                        "warehousing": {"moveTo": move_to, "keepQty": keep},
                    }}],
                }, recursive=True))
                self.assertEqual(planned, qty)
                for outcome in expected:
                    self.assertEqual(click(), outcome, "(bags, bank, moved, done)")

    def test_warehousing_respects_keep_qty_lua51(self):
        self.check_warehousing_moves(RUNTIMES[0][1])

    def test_warehousing_respects_keep_qty_luajit21(self):
        self.check_warehousing_moves(RUNTIMES[1][1])


if __name__ == "__main__":
    unittest.main()
