#!/usr/bin/env python
"""Exercise the real AH full-scan collector with simulated replicate snapshots."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
AH = (ROOT / "addons/GoblinMind/Model/AH.lua").read_text(encoding="utf-8")
SNIPER = (ROOT / "addons/GoblinMind/Model/Sniper.lua").read_text(encoding="utf-8")

FIXTURE = r'''
local itemID, link = 123, "|Hitem:123|h[Test item]|h"
local bucket, count, delivered, lastBucket
local function timeLeft(idx)
	return (idx == count - 1 and lastBucket) or bucket
end
GM.Inventory = {}
GM.LinkID = function(value) return tonumber(value:match("item:(%d+)")) end
GM.PlanQueue.ScanStatus = function() end
GM.PlanQueue.Progress = function() end
C_AuctionHouse = {
	ReplicateItems = function() end,
	GetNumReplicateItems = function() return count end,
	GetReplicateItemLink = function() return link end,
	GetReplicateItemTimeLeft = timeLeft,
	GetReplicateItemInfo = function(idx)
		return "Test item", 0, 5, 0, 0, 0, 0, timeLeft(idx), 0, 0,
			100, 0, 0, 0, "Seller", 0, 0, itemID
	end,
}

GM.AH.open = true
table.insert(GM.AH.bookSubs, function(rows) delivered = rows end)

return function(nextBucket, nextCount, nextLastBucket)
	bucket, count, delivered, lastBucket = nextBucket, nextCount, nil, nextLastBucket
	_NOW.t = _NOW.t + 900
	GM.AH.FullScan()
	for _ = 1, 20 do
		_NOW.t = _NOW.t + 0.5
		run_due()
		if delivered then return delivered, GetTime(), GM.AH.book[itemID] end
	end
	error("replicate scan never completed")
end
'''


def make_runtime(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.globals().GM.Cmd = lua.eval("function() end")
    lua.execute(AH, "GoblinMind", lua.globals().GM)
    return lua


def make_scan(runtime):
    return make_runtime(runtime).execute(FIXTURE)


def cold_bucket_four(runtime):
    scan = make_scan(runtime)
    rows, _, book = scan(4, 2)
    assert len(rows) == 2, f"kept {len(rows)} of 2 rows"
    assert book.n == 2, f"aggregated {book.n} of 2 rows"
    for row in (rows[1], rows[2]):
        assert row.tl == 172800, f"expected 172800 s, got {row.tl}"
        assert row.tlex is None, f"unexpected expiry estimate: {row.tlex}"
    return "kept 2 of 2 rows with 172800 s duration and no expiry estimate"


def duplicate_crossing(runtime):
    scan = make_scan(runtime)
    before, now, _ = scan(3, 2)
    assert len(before) == 2 and before[1].key == before[2].key
    assert tuple(row.tlex - now for row in (before[1], before[2])) == (108000, 108000)
    rows, now, _ = scan(2, 2)
    assert len(rows) == 2 and rows[1].key == rows[2].key == before[1].key
    left = tuple(row.tlex - now for row in (rows[1], rows[2]))
    assert left == (43200, 43200), f"expected (43200, 43200) s, got {left} s"
    return f"both rows kept the transition expiry: {left} s"


def mixed_buckets(runtime):
    lua = make_runtime(runtime)
    scan = lua.execute(FIXTURE)
    lua.execute(r'''
GM.Groups = {
	GetOps = function() return {} end,
	EvalOp = function() return 200 end,
}
GM.ItemEntry = function() end
GM.Price = function() return 1000 end
GM.LinkName = function() return "Test item" end
GM.Shopping = { Status = function() end }
''')
    gm = lua.globals().GM
    lua.execute(SNIPER, "GoblinMind", gm)
    rows, now, _ = scan(3, 2, 0)
    assert len(rows) == 2 and rows[1].key == rows[2].key
    hits = gm.Sniper.hits
    assert len(hits) == 1 and hits[1].tl == 1800, "Sniper did not retain the shorter row"
    pending = gm.Sniper.PendingCount()
    left = hits[1].tlex - now if hits[1].tlex is not None else hits[1].tl
    assert pending == 1, f"SOON hid the 1800 s listing using {left} s"
    return f"SOON kept the 1800 s listing using {left} s"


if __name__ == "__main__":
    failures = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for case, check in (("cold bucket 4", cold_bucket_four),
                            ("duplicate 3 -> 2 crossing", duplicate_crossing),
                            ("mixed buckets (3, 0)", mixed_buckets)):
            try:
                result = check(runtime)
            except AssertionError as error:
                failures += 1
                print(f"{name} FAIL {case}: {error}")
            else:
                print(f"{name} PASS {case}: {result}")
    raise SystemExit(bool(failures))
