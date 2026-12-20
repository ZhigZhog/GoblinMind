#!/usr/bin/env python3
"""Benchmark the real replicate finish with WoW APIs and frame timers stubbed.

Run: python brain/sim/bench_ah_finish.py 92c7929
Requires lupa with Lua 5.1 and LuaJIT 2.1.
"""

import argparse
from itertools import count
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
ADDON = Path("addons/GoblinMind")
FILES = ("Core/Time.lua", "Model/AH.lua", "Model/Intel.lua", "Model/Sniper.lua", "Model/Mesh.lua")
STUB = Path(__file__).with_name("wow_stub.lua").read_text(encoding="utf-8")

FIXTURE = """
GoblinMind = GM
local function Noop() end
GM.Inventory = { auctions = {} }
GM.PlanQueue.Progress = Noop
GM.PlanQueue.ScanStatus = Noop
GM.Shopping = { Status = Noop }
GM.Cmd = Noop
GM.Groups = { GetOps = function() return {} end, EvalOp = Noop }
GM.ItemEntry = function() return {} end
GM.Price = function() return 500000 end
GM.LinkID = function(link) return tonumber(link:match("item:(%d+)")) end
GM.LinkName = function(link) return link:match("%[(.-)%]") end
function GetTime() return _NOW.t end

local queue, sim, phase, started = {}, 0, nil, nil
local rows, refreshing, consumed, observed = {}, 0, 0, {}
local meshCommits = {}
_JOINED.goblinmindx = true
C_Timer = { After = function(delay, fn)
    local now = sim + (started and (debugprofilestop() - started) / 1000 or 0)
    local due = delay == 0 and (math.floor(now * 60) + 1) / 60 or now + delay
    queue[#queue + 1] = {due = due, delay = delay, fn = fn}
end }
C_AuctionHouse = {
    GetNumReplicateItems = function() return #rows end,
    GetReplicateItemLink = function(i) return rows[i + 1].link end,
    GetReplicateItemInfo = function(i)
        local r = rows[i + 1]
        return 1, 1, r.qty, 1, 1, 1, r.bucket, 1, 1, r.price, 0,
            1, 1, r.seller, 1, 1, r.id
    end,
    MakeItemKey = function(id, lvl, suffix)
        return {itemID = id, itemLevel = lvl, itemSuffix = suffix}
    end,
}

local function Seed(n, newer)
    rows = {}
    local kinds = math.floor(n / 40)
    for i = 1, n do
        local id = i % kinds + 1000
        local suffix = i % 157 == 0 and 9 or 0
        local price = 1000 + i * 17
        if newer and i % 5 ~= 0 then price = price + 3 end
        rows[i] = { id = id, qty = 1, price = price, bucket = 1 + i % 3,
            link = ("|Hitem:%d:0:0:0:0:0:%d|h[Item %d]|h"):format(id, suffix, id),
            seller = "Seller" .. id .. "Suffix" .. suffix }
    end
    GM.Inventory.auctions = { { itemID = rows[1].id, qty = 1, buyout = rows[1].price } }
end

local function MarkStage(name, fn)
    return function(...)
        phase = name
        fn(...)
        phase = nil
    end
end

function InstallObservers()
    GM.View.Refresh = function(key)
        if key == "planner" then refreshing = refreshing + 1 end
    end
    local subs = GM.AH.bookSubs
    subs[1] = MarkStage("intel", subs[1])
    subs[2] = MarkStage("sniper", subs[2])
    local onBook = GM.Mesh.OnBook
    GM.Mesh.OnBook = MarkStage("mesh", function(book, lots, prevBook, prevLots, prevT, checkpoint, scanT, keys)
        onBook(book, lots, prevBook, prevLots, prevT, checkpoint, scanT, keys)
        meshCommits[#meshCommits + 1] = GM.AH.bookT
    end)
    subs[#subs + 1] = function(scanned)
        observed = scanned
        assert(scanned[1].wall and next(GM.Intel.marks), "consumer ran without Intel marks")
        consumed = consumed + 1
    end
end

function Start(n, newer, keepWire)
    Seed(n, newer)
    if not keepWire then _WIRE, meshCommits = {}, {} end
    refreshing, consumed, observed = 0, 0, {}
    sim = 0
    GM.AH.open = true
    GM.AH.CollectBook()
end

function Step()
    local index
    for i, task in ipairs(queue) do
        if not index or task.due < queue[index].due then index = i end
    end
    if not index then return end
    local task = table.remove(queue, index)
    sim = math.max(sim, task.due)
    local collecting = GM.AH.collecting
    started = debugprofilestop()
    task.fn()
    local duration = debugprofilestop() - started
    local start = sim
    sim, started = sim + duration / 1000, nil
    return duration, not not collecting, not not GM.AH.collecting, task.delay, start, phase
end

local function Canonical(t)
    if type(t) == "number" then return ("%.17g"):format(t) end
    if type(t) ~= "table" then return ("%q"):format(tostring(t)) end
    local parts = {}
    for k, v in pairs(t) do
        parts[#parts + 1] = type(k):sub(1, 1) .. Canonical(k) .. "=" .. Canonical(v)
    end
    table.sort(parts)
    return "{" .. table.concat(parts, ",") .. "}"
end

function Result(compareHits)
    local nS, nM = 0, 0
    local flags = {}
    for i, r in ipairs(observed) do
        if r.bait or r.wall or r.step or r.solver then
            flags[i] = {r.bait, r.wall, r.step, r.solver}
        end
    end
    for _, msg in ipairs(_WIRE) do
        if msg.msg:match("^1|S|") then nS = nS + 1 end
        if msg.msg:match("^1|M|") then nM = nM + 1 end
    end
    assert(nS > 0 and nM > 0 and #GM.Sniper.hits == 50 and consumed == 1 and refreshing == 1,
        ("incomplete finish: S=%d M=%d hits=%d consumers=%d planner=%d"):
            format(nS, nM, #GM.Sniper.hits, consumed, refreshing))
    local sniper = GM.Sniper
    return Canonical(GM.db.books), Canonical(GM.AH.tlEst), Canonical(flags),
        Canonical(GM.Intel.marks), Canonical(GoblinMindHistory),
        Canonical({sniper.snapshot, compareHits and sniper.hits, sniper.lastT}), Canonical(_WIRE)
end

function Abort()
    fire_event("AUCTION_HOUSE_CLOSED")
end

function Counts()
    return consumed, refreshing, #_WIRE, GM.Sniper.lastT, GM.AH.bookT
end

function Wire()
    local messages = {}
    for i, msg in ipairs(_WIRE) do messages[i] = msg.msg end
    assert(table.concat(messages, ","):find("1|S|", 1, true)
        and table.concat(messages, ","):find("1|M|", 1, true),
        "missing Mesh sale or price messages")
    return Canonical(messages)
end

function MeshCommits()
    return unpack(meshCommits)
end

function IntelState()
    return Canonical(GM.Intel.marks), Canonical(GoblinMindHistory)
end

function InjectOldBait()
    local id = rows[1].id
    GM.Intel.marks[id] = {bait = true}
    assert(GM.AH.BookCheapest(id) == GM.AH.book[id].mbx2)
    return id
end

function CheckNewBookPrice(id)
    local e = GM.AH.book[id]
    assert(e.mbx < e.mbx2 and GM.AH.BookCheapest(id) == e.mbx,
        "new book used the previous book's bait mark")
end

function Targeted()
    local id = rows[1].id
    _NOW.t = _NOW.t + 1
    GM.Intel.AnalyzeItem(id, { {unit = 500} }, _NOW.t)
    return id, GM.Intel.marks[id]
end

function CheckTargeted(id, mark)
    assert(GM.Intel.marks[id] == mark and not mark.walls,
        "full scan overwrote the newer targeted mark")
end

function CheckSort()
    local a, b, c = {}, {}, {}
    for i = 1, 2500 do
        local row = {weight = i % 19, id = i}
        a[i], b[i], c[i] = row, row, row
    end
    local function less(x, y) return x.weight > y.weight end
    table.sort(a, less)
    GM.AH.SortBookRows(b, less, Noop)
    for i, row in ipairs(a) do assert(row == b[i], "different equal-weight order") end
    GM.AH.SortBookRows(c, less, Noop, 120)
    for i = 1, 120 do assert(a[i] == c[i], "different top 120 at equal-weight cutoff") end
end
"""


def sources(ref=None):
    if ref:
        return [subprocess.check_output(
            ["git", "show", f"{ref}:{(ADDON / name).as_posix()}"],
            cwd=ROOT, encoding="utf-8",
        ) for name in FILES]
    return [(ROOT / ADDON / name).read_text(encoding="utf-8") for name in FILES]


def load(runtime, scripts, clock=None):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.execute(FIXTURE)
    lua.globals().debugprofilestop = clock or (lambda: perf_counter() * 1000)
    for name, source in zip(FILES, scripts):
        lua.eval("loadstring")(source, "@" + name)("GoblinMind", lua.globals().GM)
    lua.globals().InstallObservers()
    return lua.globals()


def steps(state):
    while (step := state.Step()) is not None:
        yield step


def prime(state, n):
    state.Start(n, False)
    for _ in steps(state):
        pass
    state._NOW.t += 1200


def measure(runtime, scripts, n, sniper_soon):
    state = load(runtime, scripts)
    state.GM.Sniper.filters.soon = sniper_soon
    prime(state, n)
    state.Start(n, True)
    work = []
    first = last = None
    for elapsed, was_collecting, collecting, delay, due, _ in steps(state):
        if was_collecting and not collecting:
            first = due
        if first is not None and delay in (0, 0.03):
            work.append(elapsed)
            last = due + elapsed / 1000
    assert work, "scan did not reach finish"
    return (max(work), sum(work), 1000 * (last - first)), state.Result(not sniper_soon)


def check_generations(runtime, scripts):
    state = load(runtime, scripts)
    state.CheckSort()
    prime(state, 20000)
    state.Start(20000, True)
    for _ in steps(state):
        pass
    expected_wire = state.Wire()
    state._NOW.t += 1200
    state.Start(1000, True, True)
    for _ in steps(state):
        pass
    expected_combined_wire = state.Wire()

    for stage in ("intel", "sniper", "mesh"):
        state = load(runtime, scripts, count(step=0.025).__next__)
        prime(state, 20000)
        id_ = state.InjectOldBait()
        state.Start(20000, True)
        pending = steps(state)
        assert any(step[-1] == stage for step in pending), f"did not yield in {stage}"
        if stage == "intel":
            state.CheckNewBookPrice(id_)
        intel = state.IntelState()
        state.Abort()
        for _ in pending:
            pass
        observed, refreshes, _, sniper_t, book_t = state.Counts()
        assert observed == refreshes == 1 and sniper_t == book_t == state._NOW.t
        assert stage != "intel" or state.IntelState() != intel, "closed AH discarded new marks"
        assert state.Wire() == expected_wire, f"AH close changed Mesh messages during {stage}"

    state = load(runtime, scripts, count(step=0.025).__next__)
    prime(state, 20000)
    before = state.Counts()[-1]
    state.Start(20000, True)
    pending = steps(state)
    assert any(was_collecting and not collecting for _, was_collecting, collecting, *_ in pending)
    state.Abort()
    for _ in pending:
        pass
    assert state.Counts() == (0, 0, 0, before, before), "closed AH published an uncommitted book"

    state = load(runtime, scripts, count(step=0.025).__next__)
    prime(state, 20000)
    state.Start(20000, True)
    pending = steps(state)
    assert any(step[-1] == "intel" for step in pending)
    target = state.Targeted()
    for _ in pending:
        pass
    state.CheckTargeted(*target)

    state = load(runtime, scripts, count(step=0.025).__next__)
    prime(state, 20000)
    state.Start(20000, True)
    pending = steps(state)
    assert any(step[-1] == "intel" for step in pending)
    first_book_t = state._NOW.t
    state._NOW.t += 1200
    state.Start(1000, True, True)
    assert any(was_collecting and not collecting for _, was_collecting, collecting, *_ in pending)
    assert state.Counts()[-1] == first_book_t and state.MeshCommits() is None
    for _ in pending:
        pass
    observed, refreshes, wire, sniper_t, book_t = state.Counts()
    assert observed == refreshes == 2 and wire > 0 and sniper_t == book_t == state._NOW.t
    assert state.MeshCommits() == (first_book_t, book_t)
    assert state.Wire() == expected_combined_wire, "overlapping collects changed the Mesh baseline"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", nargs="?", default="92c7929")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--sniper-soon", action="store_true",
                        help="enable SOON and allow the retained Sniper hits to differ")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    before, after = sources(args.baseline), sources()
    print(f"Median of {args.samples} runs; real replicate finish through the last "
          f"Sniper/Mesh computation (not paced Mesh sends); SOON {'on' if args.sniper_soon else 'off'}.")
    print("| Runtime | Auctions | Longest callback before / after (ms) | "
          "Total callback time before / after (ms) | Paced completion before / after (ms)* |")
    print("| --- | ---: | ---: | ---: | ---: |")
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for n in (10_000, 50_000, 100_000):
            times = [[], []]
            for sample in range(args.samples):
                outputs = {}
                for i in (sample % 2, 1 - sample % 2):
                    timing, outputs[i] = measure(runtime, (before, after)[i], n, args.sniper_soon)
                    times[i].append(timing)
                for part, old, new in zip(
                    ("saved book", "expiry anchors", "consumer flags", "Intel marks",
                     "Intel history", "Sniper", "Mesh wire"), outputs[0], outputs[1],
                ):
                    assert old == new, f"{label} {n:,}: different {part}"
            timings = [list(map(median, zip(*samples))) for samples in times]
            pairs = " | ".join(f"{old:.2f} / {new:.2f}" for old, new in zip(*timings))
            print(f"| {label} | {n:,} | {pairs} |", flush=True)
    print("* Simulated wall time: real callback durations on a 60 Hz timeline; "
          "zero-delay timers run at the next frame boundary.")
    sniper_state = "Sniper snapshot/timestamp" if args.sniper_soon else "Sniper state"
    print("Identical saved book, expiry anchors, row flags, Intel marks/history, "
          f"{sniper_state} and Mesh wire messages in all six comparisons.")
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        check_generations(runtime, after)
        print(f"{label}: matching sort tie order; AH close cancels an uncommitted finish; "
              "new prices ignore old bait marks; after commit, AH close and a newer collect "
              "preserve ordered consumers and identical Mesh messages; targeted marks survive.")


if __name__ == "__main__":
    main()
