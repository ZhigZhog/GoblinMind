#!/usr/bin/env python
"""Exercise the real AH full-scan collector with simulated replicate snapshots."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
AH = (ROOT / "addons/GoblinMind/AH.lua").read_text(encoding="utf-8")

FIXTURE = r'''
local itemID, link = 123, "|Hitem:123|h[Test item]|h"
local bucket, count, delivered
GM.Inventory = {}
GM.LinkID = function(value) return tonumber(value:match("item:(%d+)")) end
GM.PlanQueue.ScanStatus = function() end
GM.PlanQueue.Progress = function() end
C_AuctionHouse = {
	ReplicateItems = function() end,
	GetNumReplicateItems = function() return count end,
	GetReplicateItemLink = function() return link end,
	GetReplicateItemTimeLeft = function() return bucket end,
	GetReplicateItemInfo = function()
		return "Test item", 0, 5, 0, 0, 0, 0, bucket, 0, 0,
			100, 0, 0, 0, "Seller", 0, 0, itemID
	end,
}

GM.AH.open = true
table.insert(GM.AH.bookSubs, function(rows) delivered = rows end)

return function(nextBucket, nextCount)
	bucket, count, delivered = nextBucket, nextCount, nil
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


def make_scan(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.globals().GM.Cmd = lua.eval("function() end")
    lua.execute(AH, "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)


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


if __name__ == "__main__":
    failures = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for case, check in (("cold bucket 4", cold_bucket_four),
                            ("duplicate 3 -> 2 crossing", duplicate_crossing)):
            try:
                result = check(runtime)
            except AssertionError as error:
                failures += 1
                print(f"{name} FAIL {case}: {error}")
            else:
                print(f"{name} PASS {case}: {result}")
    raise SystemExit(bool(failures))
