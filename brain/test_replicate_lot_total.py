#!/usr/bin/env python
"""Replicate buyout is the LOT total (stackSize x per-item), not
per-item like item-search's buyoutAmount — the lot fingerprints
prove it ("10512:10000:70000" = 10k slugs for 700s = 7c/unit).
ProcessRow must divide by stackSize or every multi-stack item
prices xstackSize. Covers: unit math, mb/mbx aggregation, the
per-unit fingerprint field, and the ownSet lot-total match."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
AH = (ROOT / "addons/GoblinMind/Model/AH.lua").read_text(encoding="utf-8")

# tuple layout: stackSize at [3], buyout at [11] (itemID at [18] =
# buyIdx+7 → buyIdx=11), seller inside the [12..17] window, tl enum
# at [8]. buyout = LOT TOTAL (stackSize × per-item price).
FIXTURE = r'''
local itemID = 10512
local rows, delivered
local function link() return "|Hitem:" .. itemID .. "|h[slugs]|h" end
GM.Inventory = { auctions = {} }
GM.LinkID = function(v) return tonumber(v:match("item:(%d+)")) end
GM.PlanQueue.ScanStatus = function() end
GM.PlanQueue.Progress = function() end
C_AuctionHouse = {
	ReplicateItems = function() end,
	GetNumReplicateItems = function() return #rows end,
	GetReplicateItemLink = link,
	GetReplicateItemInfo = function(idx)
		local stack, lot = rows[idx][1], rows[idx][2]
		return "slugs", 0, stack, 0, 0, 0, 0, 3, 0, 0,
			lot, 0, 0, 0, "Seller", 0, 0, itemID
	end,
}
GM.AH.open = true
table.insert(GM.AH.bookSubs, function(r) delivered = r end)
return function(spec)
	-- spec "stack:lot,stack:lot" — Python lists cross as userdata
	rows, delivered = {}, nil
	for stack, lot in spec:gmatch("(%d+):(%d+)[,;]?") do
		rows[#rows + 1] = { tonumber(stack), tonumber(lot) }
	end
	GM.AH.FullScan()
	-- dispatch gap (~1.5s) + 8 stable 0.5s polls before CollectBook
	for _ = 1, 60 do
		_NOW.t = _NOW.t + 0.5
		run_due()
		if delivered then
			return delivered, GM.AH.book[itemID], GM.AH.bookLots
		end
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


RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))


def run_all(label, runtime):
    scan = make_scan(runtime)
    # three lots: 200-stack @1600 (8c/u), 10k-stack @70000 (7c/u),
    # 1000-stack @5000 (5c/u) — cheapest unit = 5c
    delivered, book, lots = scan("200:1600,10000:70000,1000:5000")
    units = sorted(r.unit for r in delivered.values())
    assert units == [5, 7, 8], f"{label}: units {units} — buyout wasn't divided by stackSize"
    assert book.mb == 5, f"{label}: book.mb {book.mb} (want 5)"
    assert book.mbx == 5, f"{label}: book.mbx {book.mbx} (want 5)"
    assert book.sup == 11200, f"{label}: sup {book.sup} (want 11200)"
    assert book.n == 3, f"{label}: n {book.n}"
    # fingerprint third field = per-unit (brain contract: q, u)
    fps = sorted(fp for fp in lots.keys()
                 if fp.startswith("10512:"))
    assert any(fp.startswith("10512:10000:7:") for fp in fps), \
        f"{label}: fingerprints {fps} carry lot-total, not unit"
    assert any(fp.startswith("10512:200:8:") for fp in fps), \
        f"{label}: fingerprints {fps} carry lot-total, not unit"
    return f"units {units}, mb={book.mb} sup={book.sup}, fps per-unit"


def run_own(label, runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.globals().GM.Cmd = lua.eval("function() end")
    lua.execute(AH, "GoblinMind", lua.globals().GM)
    scan = lua.execute(FIXTURE)
    # own listing: 200-stack at 8c/item → lot total 1600
    lua.execute(
        "GM.Inventory.auctions = { { itemID = 10512, itemKey = nil,"
        " qty = 200, buyout = 8, aid = 1 } }")
    delivered, book, lots = scan("200:1600,1000:5000")
    own = [r for r in delivered.values() if r.own]
    assert len(own) == 1, f"{label}: {len(own)} rows flagged own (want 1)"
    assert own[0].unit == 8, f"{label}: own unit {own[0].unit}"
    # ex-own cheapest = the foreign 5c lot; own's 8c must not drag mbx
    assert book.mbx == 5, f"{label}: mbx {book.mbx} — own lot leaked"
    return f"own lot flagged at lot-total match, mbx={book.mbx}"


def main():
    for label, runtime in RUNTIMES:
        print(f"{label} PASS lot-total division:", run_all(label, runtime))
        print(f"{label} PASS own-set:", run_own(label, runtime))


if __name__ == "__main__":
    main()
