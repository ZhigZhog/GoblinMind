#!/usr/bin/env python
"""Drive the real GatherMap.Cluster merge and the world-map adapter's
FlatClusters on point sets whose cluster centroids drift across a
spatial-hash cell boundary as records join them."""

from pathlib import Path
import sys

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons" / "GoblinMind"

STUB = """
GM.HealCont = function() end
GM.Cmd = function() end
"""

SCENARIOS = r"""
local M = GM.GatherMap
local floor = math.floor
local function xy(p) return p.x, p.y end
local function pts(list)
	local out = {}
	for i, p in ipairs(list) do out[i] = { x = p[1], y = p[2] } end
	return out
end
local function sizes(cls)
	local s = {}
	for i, c in ipairs(cls) do s[i] = c.n end
	table.sort(s)
	return table.concat(s, ",")
end

-- 9 and 18 merge (centroid 13.5, now in cell 1); 21 is 7.5 from it
local cls = M.Cluster(pts({ { 9, 0 }, { 18, 0 }, { 21, 0 } }), xy, 10)
check("1D drift: 9, 18, 21 at radius 10 form one cluster",
	sizes(cls), "3")
check("1D drift: merged centroid", cls[1] and cls[1].x, 16)

-- drift across both axes at once: (9,9)+(18,12) -> (13.5,10.5) in
-- cell (1,1); (21,13) is 7.9 from it
cls = M.Cluster(pts({ { 9, 9 }, { 18, 12 }, { 21, 13 } }), xy, 10)
check("2D drift: diagonal records form one cluster", sizes(cls), "3")

-- negative coordinates: floor() puts -1 and -9 in cell -1
cls = M.Cluster(pts({ { -9, 0 }, { -18, 0 }, { -21, 0 } }), xy, 10)
check("negative drift: one cluster", sizes(cls), "3")

-- a centroid that drifts out of a cell shared with another cluster
-- must not take that neighbor with it
cls = M.Cluster(pts({ { 1, 0 }, { 8, 0 }, { 8.5, 0 }, { 30, 0 },
	{ 1, 50 } }), xy, 10)
check("shared-cell drift keeps the others", sizes(cls), "1,1,3")

-- well-separated records never merge, and every record is kept
local far, n = {}, 0
for i = 0, 9 do for j = 0, 9 do
	far[#far + 1] = { i * 25, j * 25 }
end end
cls = M.Cluster(pts(far), xy, 10)
for _, c in ipairs(cls) do n = n + #c.nodes end
check("separated grid stays 100 clusters", #cls, 100)
check("separated grid keeps every record", n, 100)

-- greedy contract on a dense random field, replayed in input order
-- from the output membership: a record joins a cluster only within
-- thresh of its centroid, and founds one only when no existing
-- centroid is within thresh
local seed, rec = 7, {}
local function rnd()
	seed = (seed * 1103515245 + 12345) % 2147483648
	return seed / 2147483648
end
for i = 1, 3000 do
	local s = i % 150
	rec[i] = { x = (s % 15) * 40 + rnd() * 30,
		y = floor(s / 15) * 40 + rnd() * 30 }
end
cls = M.Cluster(rec, xy, 10)
local owner, live, joinOk, foundOk = {}, {}, true, true
for _, c in ipairs(cls) do
	for _, r in ipairs(c.nodes) do owner[r] = c end
end
for _, r in ipairs(rec) do
	local c = owner[r]
	local st = live[c]
	if st then
		local dx, dy = r.x - st.x, r.y - st.y
		if dx * dx + dy * dy >= 100 then joinOk = false end
		st.x = (st.x * st.n + r.x) / (st.n + 1)
		st.y = (st.y * st.n + r.y) / (st.n + 1)
		st.n = st.n + 1
	else
		for _, o in pairs(live) do
			local dx, dy = r.x - o.x, r.y - o.y
			if dx * dx + dy * dy < 100 then foundOk = false end
		end
		live[c] = { x = r.x, y = r.y, n = 1 }
	end
end
check("random field: every join is within radius", joinOk, true)
check("random field: no new cluster beside a live centroid",
	foundOk, true)

-- world-map adapter: CLUSTER_PX = 14 px, records at 12.6/25.2/29.4 px
-- (the 9/18/21 case scaled to the 14 px radius)
local view = GM.MapMgr.View("world")
view.mapID, view.w, view.h = 1, 1000, 500
local recs = {}
for i, px in ipairs({ 12.6, 25.2, 29.4 }) do
	recs[i] = { map = 1, x = px / 1000, y = 0.5 }
end
cls = view:clusters(recs)
check("world adapter: one pin for the drifting trio", sizes(cls), "3")
"""


def run(name, runtime):
    print(f"== {name} ==")
    failures = []
    count = 0

    def check(label, actual, expected):
        nonlocal count
        count += 1
        if actual == expected:
            print(f"  ok   {label}")
        else:
            failures.append(label)
            print(f"  FAIL {label}: got {actual!r}, expected {expected!r}")

    lua = runtime()
    lua.execute((ROOT / "brain" / "sim" / "wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(STUB)
    lua.globals().check = check
    for filename in ("Gather/MapManager.lua", "Gather/GatherMap.lua"):
        lua.execute(
            (ADDON / filename).read_text(encoding="utf-8"),
            "GoblinMind",
            lua.globals().GM,
            name=f"@{filename}",
        )
    lua.execute(SCENARIOS)
    print(f"  {count - len(failures)}/{count} checks passed")
    return not failures


if __name__ == "__main__":
    results = (run("Lua 5.1", lua51.LuaRuntime), run("LuaJIT 2.1", luajit21.LuaRuntime))
    sys.exit(0 if all(results) else 1)
