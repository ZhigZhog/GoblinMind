#!/usr/bin/env python3
"""Exercise real Destroying vendor/DE reads and /goblin deprobe under lupa.

    python -X utf8 brain/test_destroying_item_reads.py [--ref origin/main]
"""
import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
STUB = ROOT / "brain/sim/wow_stub.lua"


def addon_source(name, ref):
    path = ADDON / name
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path.as_posix()}"], cwd=ROOT
        ).decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def run(runtime, sources):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB.read_text(encoding="utf-8"))
    lua.execute(r"""
        SlashCmdList = {}
        function print() end
        function IsEquippableItem() return false end
        local function Info(id)
            if id == 99 then return "Uncached" end
            if id == 2996 then
                return "Cloth", "item:2996", 1, 10, nil, nil, nil, 20, "", nil, 480, 7
            end
            if id == 42 or id == 43 then
                local equipLoc = id == 42 and "INVTYPE_WEAPON" or ""
                return "Blade", "item:" .. id, 2, 34, nil, nil, nil, 1, equipLoc, nil, 0, 2
            end
            if id == 44 then
                return "Recipe", "item:44", 2, 34, nil, nil, nil, 1, "", nil, 0, 9
            end
            if id == 45 then
                return "Plate", "item:45", 3, 34, nil, nil, nil, 1, "INVTYPE_CHEST", nil, 2345678, 4
            end
            if id == 46 then
                return "Plate", "item:46", 3, 34, nil, nil, nil, 1, "INVTYPE_CHEST", nil, 1000000, 4
            end
        end
        C_Item = {
            GetItemInfo = Info,
            GetItemQualityByID = function(id) if id == 43 then return 2 end end,
            GetDetailedItemLevelInfo = function(id) if id == 43 then return 44 end end,
        }
        GameTooltip = {
            GetItem = function() return "Blade", "item:42" end,
            NumLines = function() return 0 end,
        }
        GoblinMindDB.items = {
            [2996] = { p = 100 }, [45] = { p = 30000 }, [11134] = { mkt = 200 },
        }
        GM.Banking = { BagSlots = function()
            return { {itemID = 2996, count = 2}, {itemID = 99, count = 1}, {itemID = 45, count = 1} }
        end }
        GM.Groups = {
            GroupForItem = function() end,
            GetOpsForPath = function() end,
            EvalOp = function() return 0 end,
        }
    """)
    g = lua.globals()
    for name, source in sources.items():
        lua.execute(source, "GoblinMind", g.GM, name="@" + name)

    d = g.GM.Destroying
    results = []

    def check(label, actual, expected):
        passed = actual == expected
        status = "PASS" if passed else "FAIL"
        detail = f" (expected {expected!r})" if not passed else ""
        print(f"  {status} {label}: {actual!r}{detail}")
        results.append(passed)

    check("Pricing vendor authority", g.GM.VendorSellPrice(2996), 480)
    rows = {row.id: row for row in d.Candidates().values()}
    row = rows.get(2996)
    check("vendor candidate (action, copper, quantity)",
          (row.action, row.vendor, row.qty) if row else None, ("vendor", 480, 2))
    check("field 11 at 100g is unreadable", g.GM.VendorSellPrice(46), None)
    check("unrelated field 11 produces no vendor quote", d.Split(45)[0], None)
    row = rows.get(45)
    check("unrelated field 11 does not beat market",
          (row.action, row.vendor, row.mkt) if row else None, None)
    d.SeedDemo()
    demo_row = next(row for row in d.demo.values() if row.id == 2996)
    check("demo vendor copper", demo_row.vendor, 480)

    def essence(id):
        drops = d.DisenchantDrops(id)
        return (drops[2].id, drops[2].pct) if drops else None

    check("DE equipLoc fallback (essence, chance)", essence(42), (11134, 75))
    check("DE classID fallback with dedicated ilvl", essence(43), (11174, 75))
    check("green recipe has no DE drops", essence(44), None)
    check("DE expected value", d.DisenchantEV(42), 225)
    check("name-only item has no vendor/DE value", d.Value(99), None)

    g.SlashCmdList.GOBLINMIND("deprobe 42")
    log = g.GM.log
    expected = "deprobe 42: name=Blade q=2 ilvl=34 equipLoc=INVTYPE_WEAPON classID=2 (ret=12)"
    check("deprobe raw tuple", log[1], expected)
    g.GM.lastTooltipItemID = 2996
    g.GM.log = lua.table()
    g.SlashCmdList.GOBLINMIND("deprobe")
    check("deprobe prefers hover link to stale tooltip ID", g.GM.log[1], expected)
    print(f"  {sum(results)}/{len(results)} passed")
    return all(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua files at this git ref")
    args = parser.parse_args()
    files = ("Core/Core.lua", "Model/Pricing.lua", "Model/Destroying.lua")
    if not args.ref:
        files = ("Core/Core.lua", "Core/ViewMgr.lua", "Model/Pricing.lua",
                 "Model/Destroying.lua", "Vendor/module.lua")
    sources = {name: addon_source(name, args.ref) for name in files}
    passed = []
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        print(f"== {label} ({args.ref or 'working tree'}) ==")
        passed.append(run(runtime, sources))
    return 0 if all(passed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
