#!/usr/bin/env python
"""Benchmark the real GatherMap.Cluster merge (and the world-map
adapter that wraps it) against a git ref on large pin sets.

usage: python -X utf8 brain/sim/bench_gather_cluster.py <base-ref> [--samples N]
"""

import argparse
from pathlib import Path
import statistics
import subprocess
import sys

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[2]
REL = "addons/GoblinMind"

SETUP = r"""
GM.HealCont = function() end
GM.Cmd = function() end
"""

# deterministic LCG so both refs see identical pin sets
WORKLOAD = r"""
local seed = 12345
local function rnd()
	seed = (seed * 1103515245 + 12345) % 2147483648
	return seed / 2147483648
end
local sets = {}
-- uniform spawn specks over a 1000x667 px canvas
local function uniform(n)
	local t = {}
	for i = 1, n do t[i] = { x = rnd() * 1000, y = rnd() * 667 } end
	return t
end
-- spawn records clumped around node spots (real gather fields):
-- many records per spot is what drives centroid drift
local function clumped(n, spots, spread)
	local c = {}
	for i = 1, spots do c[i] = { rnd() * 1000, rnd() * 667 } end
	local t = {}
	for i = 1, n do
		local s = c[(i % spots) + 1]
		t[i] = { x = s[1] + (rnd() - 0.5) * spread,
			y = s[2] + (rnd() - 0.5) * spread }
	end
	return t
end
sets["uniform 6,366 @14px"] = { uniform(6366), 14 }
sets["uniform 20,000 @14px"] = { uniform(20000), 14 }
sets["clumped 6,366 @14px"] = { clumped(6366, 400, 30), 14 }
sets["clumped 20,000 @14px"] = { clumped(20000, 800, 30), 14 }
-- minimap merge: world yards, 70yd radius
local yd = {}
for i, p in ipairs(clumped(6366, 400, 30)) do
	yd[i] = { x = p.x * 4, y = p.y * 4 }
end
sets["minimap 6,366 @70yd"] = { yd, 70 }

local view = GM.MapMgr.View("world")
view.mapID, view.w, view.h = 1, 1000, 667
local recs = {}
for i, p in ipairs(clumped(20000, 800, 30)) do
	recs[i] = { map = 1, x = p.x / 1000, y = p.y / 667 }
end

local function xy(p) return p.x, p.y end
-- each sample averages REPS passes: os.clock ticks in whole ms on
-- Windows, coarser than one LuaJIT pass
local REPS = 5
function bench(name, samples)
	local ms, n = {}, 0
	local set = sets[name]
	local function pass()
		if set then return #GM.GatherMap.Cluster(set[1], xy, set[2]) end
		return #view:clusters(recs)
	end
	n = pass()
	for s = 1, samples do
		local t0 = os.clock()
		for _ = 1, REPS do pass() end
		ms[s] = (os.clock() - t0) * 1000 / REPS
	end
	return ms, n
end
"""

NAMES = ["uniform 6,366 @14px", "uniform 20,000 @14px",
         "clumped 6,366 @14px", "clumped 20,000 @14px",
         "minimap 6,366 @70yd", "world adapter 20,000"]


def source(ref, filename):
    if ref is None:
        return (ROOT / REL / filename).read_text(encoding="utf-8")
    return subprocess.run(["git", "show", f"{ref}:{REL}/{filename}"],
                          cwd=ROOT, check=True, capture_output=True,
                          encoding="utf-8").stdout


def run(runtime, ref, samples):
    lua = runtime()
    lua.execute((ROOT / "brain" / "sim" / "wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    for filename in ("Gather/MapManager.lua", "Gather/GatherMap.lua"):
        lua.execute(source(ref, filename), "GoblinMind", lua.globals().GM,
                    name=f"@{filename}")
    lua.execute(WORKLOAD)
    out = {}
    for name in NAMES:
        ms, n = lua.globals().bench(name, samples)
        out[name] = (statistics.median(list(ms.values())), n)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--samples", type=int, default=21)
    args = ap.parse_args()
    for label, runtime in (("Lua 5.1", lua51.LuaRuntime),
                           ("LuaJIT 2.1", luajit21.LuaRuntime)):
        base = run(runtime, args.base, args.samples)
        head = run(runtime, None, args.samples)
        print(f"\n{label} (median of {args.samples})")
        print("| pin set | base ms | branch ms | change | base pins | branch pins |")
        print("|---|---:|---:|---:|---:|---:|")
        for name in NAMES:
            (bm, bn), (hm, hn) = base[name], head[name]
            print(f"| {name} | {bm:.2f} | {hm:.2f} | "
                  f"{(hm - bm) / bm * 100:+.1f}% | {bn} | {hn} |")


if __name__ == "__main__":
    sys.exit(main())
