#!/usr/bin/env python
"""Test the real Sniper book subscriber on Lua 5.1 and LuaJIT."""

from itertools import count

from lupa import lua51, luajit21

from test_replicate_expiry import ROOT, SNIPER, make_runtime


FIXTURE = """
local function Noop() end
GM.Groups = {
    GetOps = function() return {} end,
    EvalOp = function() return 1000 end,
}
GM.Price = function() return 1000 end
GM.LinkName = function() end
GM.PlanQueue.Progress, GM.PlanQueue.ScanStatus = Noop, Noop
GM.Shopping = { Status = Noop }
GM.db._money = 200

function Row(i, unit, qty, tl, bid)
    return { id = i, key = tostring(i), unit = unit, qty = qty, tl = tl, bid = bid }
end

function Rows()
    local rows = {}
    for i = 1, 50 do
        rows[i] = Row(i, i, 1, 43200, 0)
    end
    for i = 51, 150 do
        -- Some cheap SOON lots lack bids; others are too expensive
        -- by stack size. A 1c current bid makes several lots affordable.
        local bid = i % 3 == 0 and 1 or (i % 3 == 1 and 0 or nil)
        rows[i] = Row(i, i, i <= 100 and 10 or 1, 1800, bid)
    end
    return rows
end
"""


def check(runtime):
    lua = make_runtime(runtime)
    lua.execute(FIXTURE)
    gm = lua.globals().GM
    lua.globals().debugprofilestop = count(step=9).__next__
    lua.execute(SNIPER, "GoblinMind", gm)
    sniper = gm.Sniper
    rows = lua.globals().Rows()
    collect = gm.AH.bookSubs[1]
    collect(rows, None, lua.eval("function() end"))

    def expect(ids, label):
        retained, pending = len(sniper.hits), sniper.PendingCount()
        counts = f"retained={retained} pending={pending}"
        assert retained == pending == len(ids), f"{label}: {counts} expected {len(ids)}"
        assert [sniper.hits[i + 1].itemID for i in range(retained)] == list(ids), label
        return counts

    counts = expect(range(51, 101), "default SOON")

    def toggle(key, enabled):
        sniper.SetFilter(key, enabled)
        lua.globals().run_due()

    toggle("soon", False)
    expect(range(1, 51), "SOON off")
    toggle("soon", True)
    expect(range(51, 101), "SOON back on")
    toggle("bid", True)
    expect([i for i in range(51, 151) if i % 3 != 2][:50], "BID on")
    toggle("gold", True)
    expect([i for i in range(51, 151) if i % 3 == 0 or i > 100 and i % 3 == 1],
           "SOON + BID + GOLD")
    toggle("bid", False)
    expect([i for i in range(51, 151) if i % 3 == 0 or i > 100][:50],
           "BID off")
    toggle("gold", False)
    expect(range(51, 101), "GOLD off")

    toggle("soon", False)
    lua.execute("""
        GM.View.Register = function() end
        GM.AH.open = true
        GM.AH.Execute = function() return "confirm" end
    """)
    shopping = (ROOT / "addons/GoblinMind/Model/Shopping.lua").read_text(encoding="utf-8")
    lua.execute(shopping, "GoblinMind", gm)
    staged = sniper.hits[1]
    staged.state = "ready"
    staged.live = lua.table(unit=1)
    gm.Shopping.BuyHit(staged)
    assert staged.state == "staged"
    toggle("soon", True)
    gm.Shopping.QuoteDied(staged.itemID)
    toggle("soon", False)
    assert sniper.hits[1].state is None and sniper.hits[1].quoteDead, "hidden quote not cleared"
    toggle("soon", True)

    # A dismissal must not come back when a filter is toggled. A later
    # snapshot drops vanished candidates and includes previously hidden ones.
    sniper.hits[1].done = True
    sniper.SetFilter("soon", False)
    assert sniper.hits[1].itemID == 51, "rebuild did not yield before publishing"
    toggle("soon", True)
    expect(range(52, 102), "toggle after dismissal")
    surviving = lua.table_from([rows[i] for i in range(53, 151)])
    collect(surviving, None, lua.eval("function() end"))
    expect(range(53, 103), "subsequent snapshot")

    lua.execute("""
        local checks = 0
        GM.Sniper.Collect(..., nil, function()
            checks = checks + 1
            if checks == 249 then GM.Sniper.SetFilter("gold", true) end
        end)
        run_due()
    """, surviving)
    expect([i for i in range(53, 151) if i % 3 == 0 or i > 100][:50],
           "toggle during snapshot projection")

    toggle("gold", False)
    row = lua.globals().Row
    # The best discounts arrive last, after earlier batches have
    # already been pruned to their own prefixes.
    collect(lua.table_from([row(i, 701 - i, 1, 1800) for i in range(201, 701)]),
            None, lua.eval("function() end"))
    expect(range(700, 650, -1), "best hits after multiple prefix batches")

    tied = lua.table_from([row(i, 100, 1, 1800, 0) for i in range(1300, 1000, -1)])
    collect(lua.table_from([]), None, lua.eval("function() end"))
    collect(tied, None, lua.eval("function() end"))
    before = [sniper.hits[i].itemID for i in range(1, 51)]
    toggle("bid", True)
    expect(before, "all-pass BID toggle preserves tied alerts and their order")
    return (f"default SOON: {counts}; toggles, quote recovery, dismissal, "
            "in-flight rebuild and stable discount ties")


if __name__ == "__main__":
    failures = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        try:
            result = check(runtime)
        except AssertionError as error:
            failures += 1
            print(f"{name} FAIL {error}")
        else:
            print(f"{name} PASS {result}")
    raise SystemExit(bool(failures))
