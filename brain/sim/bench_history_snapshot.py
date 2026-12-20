#!/usr/bin/env python3
"""Benchmark GM.History.Snapshot against a base git ref on Lua 5.1 and LuaJIT.

Run from the repo root:
    python -X utf8 -u brain/sim/bench_history_snapshot.py origin/main --samples 5
"""

import argparse
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
ADDON = Path("addons/GoblinMind")
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
FILES = ("Core/Time.lua", "Core/Core.lua", "Model/Pricing.lua", "Model/History.lua")

HARNESS = """
SlashCmdList = {}
function GetNormalizedRealmName() return "Normal" end
function UnitFactionGroup() return "Alliance" end

local queue, sim, started = {}, 0, nil
C_Timer = {
    After = function(delay, fn)
        local now = sim + (started and (debugprofilestop() - started) / 1000 or 0)
        local due = delay == 0 and (math.floor(now * 60) + 1) / 60 or now + delay
        queue[#queue + 1] = { due = due, delay = delay, fn = fn }
    end,
}

function SeedSynthetic(nItems, existingPts)
    local items, hist, book = {}, {}, {}
    local now = time()
    local packed = nil
    if existingPts > 0 then
        local pts = {}
        for j = 1, existingPts do
            local age = (existingPts - j + 1) * 10800
            if j == 1 and existingPts >= 56 then
                age = 9 * 86400 -- older than MAX_AGE to exercise expiry
            end
            local tail = (j % 3 == 0) and "" or (".5.2")
            pts[j] = (now - age) .. "." .. (1000 + j * 10) .. tail
        end
        packed = table.concat(pts, ",")
    end
    for id = 1, nItems do
        if id % 25 ~= 0 then
            items[id] = { mkt = 1000 + id * 3, mb = 900 + id * 3, sup = 10, n = 3 }
        else
            items[id] = { mb = 500 + id } -- no dbmarket price
        end
        if packed then hist[id] = packed end
        if id % 4 == 0 then
            book[id] = { sup = (id % 50) + 1, n = (id % 7) + 1 }
        end
    end
    GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
    GoblinMindHistory = { items = hist, lastT = now - 4 * 3600 }
    GM.History.db = GoblinMindHistory
    GM.AH = { book = book, BookLive = function() return false end }
    queue, sim, started = {}, 0, nil
end

function SeedRealData(existingPts)
    local items = GoblinMindDB.items
    local realmKey = "Normal-Alliance"
    if GoblinMindDB.realms then
        for k, v in pairs(GoblinMindDB.realms) do
            if v and v.items then
                realmKey = k
                items = v.items
                break
            end
        end
    end
    local realm, faction = realmKey:match("^(.+)%-(.+)$")
    if realm and faction then
        GetNormalizedRealmName = function() return realm end
        UnitFactionGroup = function() return faction end
    end
    local hist, book = {}, {}
    local now = time()
    local packed = nil
    if existingPts > 0 then
        local pts = {}
        for j = 1, existingPts do
            pts[j] = (now - (existingPts - j + 1) * 10800) .. "." .. (1000 + j * 10) .. ".5.2"
        end
        packed = table.concat(pts, ",")
    end
    local idx = 0
    for id in pairs(items) do
        idx = idx + 1
        if packed then hist[id] = packed end
        if idx % 4 == 0 then
            book[id] = { sup = (idx % 50) + 1, n = (idx % 7) + 1 }
        end
    end
    GoblinMindHistory = { items = hist, lastT = now - 4 * 3600 }
    GM.History.db = GoblinMindHistory
    GM.AH = { book = book, BookLive = function() return false end }
    queue, sim, started = {}, 0, nil
    return idx
end

function RunSnapshot()
    sim = 0
    started = debugprofilestop()
    GM.History.Snapshot()
    local firstMs = debugprofilestop() - started
    sim = firstMs / 1000
    started = nil

    local maxMs = firstMs
    local totalMs = firstMs
    local slices = 1

    while #queue > 0 do
        local best = 1
        for i = 2, #queue do
            if queue[i].due < queue[best].due then best = i end
        end
        local task = table.remove(queue, best)
        sim = math.max(sim, task.due)
        started = debugprofilestop()
        task.fn()
        local dt = debugprofilestop() - started
        sim = sim + dt / 1000
        started = nil
        if dt > maxMs then maxMs = dt end
        totalMs = totalMs + dt
        slices = slices + 1
    end
    return maxMs, totalMs, slices, sim * 1000
end

function CanonicalHistory()
    local db = GoblinMindHistory
    local parts = {}
    for k, v in pairs(db.items) do
        parts[#parts + 1] = type(k):sub(1, 1) .. tostring(k) .. "=" .. tostring(v)
    end
    table.sort(parts)
    return tostring(db.lastT) .. "|" .. #parts .. "|" .. table.concat(parts, ";")
end
"""


def read_source(rel: Path, ref: str | None) -> str:
    if ref is None:
        return (ROOT / rel).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{rel.as_posix()}"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )


def make_vm(runtime, ref: str | None, load_real_data: bool = False):
    lua = runtime.LuaRuntime()
    lua.execute(STUB)
    lua.globals().print = lambda *args: None
    lua.globals().debugprofilestop = lambda: perf_counter() * 1000.0
    if load_real_data:
        data_src = (ROOT / "addons/GoblinMind_Data/Data.lua").read_text(encoding="utf-8")
        lua.execute(data_src, name="@Data.lua")
    lua.execute(HARNESS)
    for fname in FILES:
        src = read_source(ADDON / fname, ref if fname == "Model/History.lua" else None)
        lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{fname}")
    return lua


def run_case(runtime, ref: str | None, kind: str, n_items: int, pts: int, samples: int):
    lua = make_vm(runtime, ref, load_real_data=(kind == "real"))
    maxes, totals, slices_list, paced_list = [], [], [], []
    digest = None
    for _ in range(samples):
        if kind == "real":
            lua.globals().SeedRealData(pts)
        else:
            lua.globals().SeedSynthetic(n_items, pts)
        max_ms, total_ms, slices, paced_ms = lua.globals().RunSnapshot()
        maxes.append(max_ms)
        totals.append(total_ms)
        slices_list.append(slices)
        paced_list.append(paced_ms)
        if digest is None:
            digest = lua.globals().CanonicalHistory()
    return {
        "max_ms": median(maxes),
        "total_ms": median(totals),
        "slices": int(median(slices_list)),
        "paced_ms": median(paced_list),
        "digest": digest,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base_ref", nargs="?", default="origin/main")
    parser.add_argument("--samples", type=int, default=5)
    args = parser.parse_args()

    base_sha = subprocess.check_output(
        ["git", "rev-parse", "--short", args.base_ref],
        cwd=ROOT,
        text=True,
    ).strip()

    cases = [
        ("7,000 items (0 pts)", "synth", 7000, 0),
        ("7,000 items (56 pts)", "synth", 7000, 56),
        ("Data.lua (7,397 items, 56 pts)", "real", 0, 56),
    ]

    print(f"Benchmarking History.Snapshot: base={args.base_ref} ({base_sha}) vs working tree, samples={args.samples}")
    for runtime in (lua51, luajit21):
        rt_name = "Lua 5.1" if runtime is lua51 else "LuaJIT 2.1"
        print(f"\n### {rt_name}")
        print("| Scenario | Base max cb | Branch max cb | Speedup (max cb) | Base total | Branch total | Slices | Paced 60fps | Output |")
        print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for label, kind, n_items, pts in cases:
            base = run_case(runtime, args.base_ref, kind, n_items, pts, args.samples)
            cur = run_case(runtime, None, kind, n_items, pts, args.samples)
            same = base["digest"] == cur["digest"]
            if not same:
                raise AssertionError(f"Output mismatch on {rt_name} / {label}")
            speedup = base["max_ms"] / cur["max_ms"] if cur["max_ms"] > 0 else float("inf")
            print(
                f"| {label} | {base['max_ms']:.1f} ms | {cur['max_ms']:.1f} ms | {speedup:.1f}x"
                f" | {base['total_ms']:.1f} ms | {cur['total_ms']:.1f} ms"
                f" | {cur['slices']} | {cur['paced_ms']:.0f} ms | identical |"
            )


if __name__ == "__main__":
    main()
