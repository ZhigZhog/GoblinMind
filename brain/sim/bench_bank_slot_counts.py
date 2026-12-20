#!/usr/bin/env python3
"""Benchmark Banking scans against a Git ref on Lua 5.1 and LuaJIT 2.1."""

import argparse
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
BANKING = "addons/GoblinMind/Model/Banking.lua"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))
SCANS = ("WarehousingScan", "MailableGroups", "MailingScan")

STUB = """
local fixture, bagReads, bankReads, result
tinsert = table.insert
GM = {
    Groups = {},
    PlanQueue = {},
    CarriedBagMax = function() return 1 end,
    BankContainerList = function() return { -1, 2, 3 } end,
    ItemName = function(id) return "Item " .. id end,
    CC = function() return "" end,
    Print = function(msg) result.message = msg end,
}
MailFrame = { IsShown = function() return fixture.mailOpen ~= false end }
C_Container = {
    GetContainerNumSlots = function(bag)
        return fixture.slots[bag] and #fixture.slots[bag] or 0
    end,
    GetContainerItemInfo = function(bag, slot)
        if bag == 0 or bag == 1 then bagReads = bagReads + 1
        else bankReads = bankReads + 1 end
        return fixture.slots[bag][slot] or nil
    end,
}
GM.Groups.List = function() return fixture.groups end
GM.Groups.Leaf = function(path) return path:match("[^/]+$") end
GM.Groups.GetOpsForPath = function(path, op)
    local group = GM.Groups.db.groups[path]
    return (group.resolved or group.ops)[op]
end
GM.Groups.IterateItems = function(path)
    local items, i = GM.Groups.db.groups[path].items, 0
    return function() i = i + 1; return items[i] end
end
GM.PlanQueue.SetScanPlan = function(plan) result.plan = plan end
GM.PlanQueue.Show = function() result.shown = true end

function prepare(data)
    fixture = data
    GM.bankOpen = data.bankOpen ~= false
    GM.Groups.db = { groups = {} }
    for _, group in ipairs(data.groups) do
        GM.Groups.db.groups[group.path] = group
    end
end

function run(scan, onlyPath)
    result, bagReads, bankReads = {}, 0, 0
    result.rows = GM.Banking[scan](onlyPath)
    return result, bagReads, bankReads
end
"""


def banking_source(ref=None):
    if ref is None:
        return (ROOT / BANKING).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{BANKING}"], cwd=ROOT, encoding="utf-8"
    )


def make_scan(runtime, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.execute(source, "GoblinMind", lua.globals().GM)

    def prepare(data):
        lua.globals().prepare(lua.table_from(data, recursive=True))

    return prepare, lua.globals().run


def snapshot(runtime, value):
    if runtime.lua_type(value) == "table":
        return {key: snapshot(runtime, item) for key, item in value.items()}
    return value


def scout_fixture():
    def slots(ids):
        return [{"itemID": item_id, "stackCount": 5} for item_id in ids]

    return {
        "slots": {
            0: slots(range(1, 51)),
            1: slots(range(51, 101)),
            2: slots(range(101, 161)),
            3: slots(range(161, 221)),
        },
        "groups": [
            {"path": f"Group {start}", "items": list(range(start, start + 100)),
             "ops": {
                 "warehousing": {"keepQty": 3, "moveTo": "bags"},
                 "mailing": {"sendTo": "Alt", "keepQty": 2, "maxQty": 2},
             }}
            for start in range(1, 501, 100)
        ],
    }


def measure(runtime, sources, samples):
    runs = []
    for source in sources:
        prepare, run = make_scan(runtime, source)
        prepare(scout_fixture())
        runs.append(run)
    for scan in SCANS:
        readings = [[] for _ in runs]
        outputs, calls = [], []
        for run in runs:
            for _ in range(5):
                result, bags, bank = run(scan)
            outputs.append(snapshot(runtime, result))
            calls.append(bags + bank)
        assert all(result == outputs[0] for result in outputs), scan
        for _ in range(samples):
            for times, run in zip(readings, runs):
                start = perf_counter()
                run(scan)
                times.append((perf_counter() - start) * 1000)
        yield scan, [median(times) for times in readings], calls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_ref", help="Git ref to compare the working tree against")
    parser.add_argument("--samples", type=int, default=11)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    sources = (banking_source(args.base_ref), banking_source())
    print(f"500 items across 5 groups, 100 bag + 120 bank slots; "
          f"median of {args.samples} calls per version after 5 warmups; "
          "Lua slot API stubs, Python perf_counter.")
    for name, runtime in RUNTIMES:
        print(f"\n{name}")
        print("| Scan | Before ms | After ms | Speedup | Before slot reads | After slot reads |")
        print("| --- | ---: | ---: | ---: | ---: | ---: |")
        for scan, (before, after), (old_calls, new_calls) in measure(runtime, sources, args.samples):
            print(f"| {scan} | {before:.3f} | {after:.3f} | {before / after:.1f}x | "
                  f"{old_calls:,} | {new_calls:,} |")
        print("All three scan outputs match the base ref.")


if __name__ == "__main__":
    main()
