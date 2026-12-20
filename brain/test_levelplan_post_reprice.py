#!/usr/bin/env python
"""Level-plan post steps reprice at click time.

A segmented level-plan emit (Crafting.QueueEmit over queueSeq) lays
down post steps hours before the user reaches them — mats, crafts and
earlier segments sit in between. The executor must price the listing
off the market at the click, through the same decision post scans
make (group ops normal/min/max/undercut vs the cheapest honest ask),
not post the emit-time dbmarket verbatim."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SETUP = r'''
local function noop() end
GM.Cmd = noop
GM.View.Register = noop
PRICE = { [123] = 100 }
GM.Price = function(_, id) return PRICE[id] end
GM.ItemName = GetItemInfo
OWNED = {}
GM.Inventory = {
	QueryOwned = noop,
	ListedAt = function(id, unit) return OWNED[id] == unit end,
	Count = function() return { bags = 0, bank = 0, allTotal = 0 } end,
}
OPS = {}
GM.Groups = {
	GetOps = function() return OPS end,
	EvalOp = function(ops, field) return ops[field] end,
	IsProtected = function() return false end,
}
-- resolver stub with ItemEntry's precedence: a newer mesh beacon
-- beats a live book, a live book beats the emitted row
ENTRY, MESH, BAIT = {}, {}, {}
GM.ItemEntry = function(id)
	if MESH[id] then return { mb = MESH[id], mbx = MESH[id], _src = "mesh" } end
	local b = GM.AH.book and GM.AH.book[id]
	if BOOK_LIVE and b then
		return { mb = b.mb or b.mbx, mbx = b.mbx, _src = "book" }
	end
	return ENTRY[id]
end
GM.Intel = { Mark = function(id) return BAIT[id] end }
GM.VendorSellPrice = function() return nil end
'''
SCENARIO = r'''
local id = 123
local slots, posts, request, events
local PQ = GM.PlanQueue
PQ.Refresh = function() end
PQ.SetScanPlan = function(plan)
	PQ.plan, PQ.stepIndex = plan, 1
end
GM.AH.open = true
GM.AH.DepositCost = function() return 0 end
GM.AH.BookLive = function() return BOOK_LIVE end
GM.BagCount = function()
	local n = 0
	for _, count in pairs(slots) do n = n + count end
	return n
end
GM.EachBagSlot = function(_, visit)
	for slot = 1, 6 do
		if slots[slot] and visit(0, slot, id, slots[slot], false, false) then return end
	end
end
GM.CarriedContainerList = function() return { 0 } end
ItemLocation = { CreateFromBagAndSlot = function(_, _, slot) return slot end }
C_Item = { IsBound = function() return false end }
Enum = { ItemCommodityStatus = { Commodity = 2 } }
C_AuctionHouse = {
	GetItemCommodityStatus = function() return 1 end,
	PostItem = function(slot, _, qty, _, total)
		posts[#posts + 1] = qty .. "@" .. total
		request = { slot = slot, qty = qty }
	end,
	PostCommodity = function(slot, _, qty, unit)
		posts[#posts + 1] = qty .. "@" .. unit
	end,
}

local function accept()
	if not request then return end
	local slot = request.slot
	local remaining = slots[slot] - request.qty
	slots[slot] = remaining > 0 and remaining or nil
	request = nil
	events = events + 1
	fire_event("AUCTION_HOUSE_AUCTION_CREATED", events)
end

-- emit at dbmarket 100 with an empty book, then move the market
-- before the post click
local function start(qty)
	accept()
	slots, posts, request, events = {}, {}, nil, 0
	for i = 1, qty do slots[i] = 1 end
	PRICE[id], OPS, ENTRY, BOOK_LIVE = 100, {}, {}, false
	MESH, BAIT, OWNED = {}, {}, {}
	GM.AH.book = {}
	GoblinMindCrafting = {
		recipes = { [1] = { itemID = id, name = "Bracers", mats = {} } },
		queue = { [1] = qty }, queueOrder = { 1 },
		queueSeq = { { recipeID = 1, qty = qty } },
	}
	assert(GM.Crafting.QueueEmit())
	PQ.Advance()
	assert(PQ.ActiveStep().kind == "post")
end

start(1)
check("emit-time unit is the emit-time market", PQ.ActiveStep().unit, 100)

-- market fell: dbmarket 70, live book's cheapest honest ask 60,
-- undercut 1 → a post scan would list at 59
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 70, 1, true
GM.AH.book[id] = { mbx = 60 }
PQ.ExecuteNext()
check("market fell: posts at book cheapest minus undercut",
	table.concat(posts, ","), "1@59")
check("step carries the click-time unit", PQ.plan.steps[2].unit, 59)

-- market rose, no cheaper ask: post at the click-time normal price,
-- not the stale emit-time 100
start(1)
PRICE[id] = 150
PQ.ExecuteNext()
check("market rose: posts at click-time market", table.concat(posts, ","), "1@150")

-- no live book: the resolver's cheapest (ItemEntry mbx) drives it,
-- same source PreviewPost reads
start(1)
OPS.undercut = 2
ENTRY[id] = { mbx = 80 }
PQ.ExecuteNext()
check("resolver cheapest when the book is stale", table.concat(posts, ","), "1@78")

-- a mesh beacon newer than the live book wins, as ItemEntry decides
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 80, 1, true
GM.AH.book[id] = { mbx = 60 }
MESH[id] = 75
PQ.ExecuteNext()
check("newer mesh quote beats the live book", table.concat(posts, ","), "1@74")

-- a peer's beacon reports our own listing as the min: not a
-- competitor, so no self-undercut
start(1)
PRICE[id], OPS.undercut = 80, 1
MESH[id], OWNED[id] = 75, 75
PQ.ExecuteNext()
check("mesh quote of our own lot is not undercut", table.concat(posts, ","), "1@80")

-- a beacon below our listing is real competition
start(1)
PRICE[id], OPS.undercut = 80, 1
MESH[id], OWNED[id] = 70, 75
PQ.ExecuteNext()
check("mesh quote under our lot is undercut", table.concat(posts, ","), "1@69")

-- an emitted row with only mb (ownership unknown) at our own unit
start(1)
PRICE[id], OPS.undercut = 80, 1
ENTRY[id], OWNED[id] = { mb = 75 }, 75
PQ.ExecuteNext()
check("bare mb of our own lot is not undercut", table.concat(posts, ","), "1@80")

-- the book holds only our own lots (mbx = huge, mb = ours): nothing
-- to undercut — never list under ourselves
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 70, 1, true
GM.AH.book[id] = { mb = 40, mbx = math.huge }
PQ.ExecuteNext()
check("own listings are not undercut", table.concat(posts, ","), "1@70")

-- a flagged drag lot at 50 under an honest wall at 90: normal 70
-- would sit in the trap gap — list just under the honest ask
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 70, 1, true
GM.AH.book[id] = { mbx = 50, mbx2 = 90 }
BAIT[id] = { bait = true }
PQ.ExecuteNext()
check("bait gap: lists under the honest ask", table.concat(posts, ","), "1@89")

-- a real ask shares the bait's price: it is still the honest wall
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 70, 1, true
GM.AH.book[id] = { mbx = 50, mbx2 = 50 }
BAIT[id] = { bait = true }
PQ.ExecuteNext()
check("bait-priced competitor still counts", table.concat(posts, ","), "1@49")

-- all-bait book: the drag is the only reference
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = 70, 1, true
GM.AH.book[id] = { mbx = 90, mbx2 = math.huge }
BAIT[id] = { bait = true }
PQ.ExecuteNext()
check("all-bait book: undercuts the drag lot", table.concat(posts, ","), "1@89")

-- op normal overrides dbmarket, same as a post scan
start(1)
OPS.normal = 120
PQ.ExecuteNext()
check("group normal op prices the post", table.concat(posts, ","), "1@120")

-- market crashed below the op minimum: "when below min: don't post"
-- — the step stays armed instead of dumping at the stale price
start(1)
OPS.min, OPS.undercut, BOOK_LIVE = 90, 1, true
GM.AH.book[id] = { mbx = 50 }
PQ.ExecuteNext()
check("below min: nothing posts, step stays armed",
	#posts .. "; " .. PQ.stepIndex, "0; 2")

-- batch posts reprice every click: the second stack follows a book
-- that moved between listings
start(2)
OPS.undercut, BOOK_LIVE = 1, true
GM.AH.book[id] = { mbx = 90 }
PQ.ExecuteNext()
accept()
GM.AH.book[id] = { mbx = 80 }
PQ.ExecuteNext()
accept()
check("each batch listing reprices at its own click",
	table.concat(posts, ",") .. "; " .. PQ.stepIndex, "1@89,1@79; 3")

-- scan posts are priced off the asks their own scan just read —
-- the click must leave them alone
accept()
slots, posts, request, events = { 1 }, {}, nil, 0
PRICE[id], OPS, BOOK_LIVE = 70, { undercut = 1 }, true
GM.AH.book[id] = { mbx = 10 }
PQ.plan = { mode = "postscan", steps = { { kind = "post", itemID = id,
	qty = 1, unit = 65 } } }
PQ.stepIndex = 1
PQ.ExecuteNext()
check("scan post steps keep their scan-time unit", table.concat(posts, ","), "1@65")

-- a book-only market (fresh neutral scope — asks but no p/mkt yet)
-- posts against the observed wall instead of dying "no price"
start(1)
PRICE[id], OPS.undercut, BOOK_LIVE = nil, 1, true
GM.AH.book[id] = { mbx = 60 }
PQ.ExecuteNext()
check("book-only market: posts under the live wall",
	table.concat(posts, ","), "1@59")

-- no model AND no observed ask: still nothing to price against —
-- the step stays armed rather than dumping at the emit-time unit
start(1)
PRICE[id], BOOK_LIVE = nil, false
GM.AH.book[id] = nil
PQ.ExecuteNext()
check("fully dataless market: nothing posts, step stays armed",
	#posts .. "; " .. PQ.stepIndex, "0; 2")
'''


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def run(label, runtime, ref):
    results = []

    def check(name, actual, expected):
        ok = actual == expected
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual}"
              + ("" if ok else f" (expected {expected})"))

    lua = runtime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    lua.execute(SETUP)
    for module in ("Model/AH.lua", "Model/Auctioning.lua", "Plan/PlanQueue.lua", "Model/Crafting.lua"):
        lua.execute(source(f"addons/GoblinMind/{module}", ref),
                    "GoblinMind", lua.globals().GM, name=f"@{module}")
    lua.globals().check = check
    lua.execute(SCENARIO)
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = (
        run("Lua 5.1", lua51.LuaRuntime, args.ref),
        run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref),
    )
    raise SystemExit(0 if all(results) else 1)
