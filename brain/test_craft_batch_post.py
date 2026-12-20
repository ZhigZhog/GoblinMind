#!/usr/bin/env python
"""Drive crafted-output listings through the real plan and AH event handlers."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SETUP = r'''
local function noop() end
GM.Cmd = noop
GM.View.Register = noop
GM.Price = function() return 100 end
GM.ItemName = GetItemInfo
GM.Inventory = {
	QueryOwned = noop,
	Count = function() return { bags = 0, bank = 0, allTotal = 0 } end,
}
'''
SCENARIO = r'''
local id = 123
local slots, posts, request, events, bound, boundByItemAPI
local commodity
local PQ = GM.PlanQueue
PQ.Refresh = function() end
PQ.SetScanPlan = function(plan)
	PQ.plan, PQ.stepIndex = plan, 1
end
GM.AH.open = true
GM.AH.DepositCost = function() return 0 end
GM.BagCount = function()
	local n = 0
	for _, count in pairs(slots) do n = n + count end
	return n
end
GM.EachBagSlot = function(_, visit)
	for slot = 1, 6 do
		if slots[slot] and visit(0, slot, id, slots[slot], false, bound[slot]) then return end
	end
end
GM.CarriedContainerList = function() return { 0 } end
ItemLocation = { CreateFromBagAndSlot = function(_, _, slot) return slot end }
C_Item = { IsBound = function(slot) return boundByItemAPI[slot] or false end }
Enum = { ItemCommodityStatus = { Commodity = 2 } }
local function submit(slot, qty, total)
	posts[#posts + 1] = qty .. "@" .. total
	request = { slot = slot, qty = qty }
end
C_AuctionHouse = {
	GetItemCommodityStatus = function() return commodity and 2 or 1 end,
	PostItem = function(slot, _, qty, _, total)
		assert(qty <= slots[slot], "PostItem exceeds the selected stack")
		if bound[slot] or C_Item.IsBound(slot) then
			posts[#posts + 1] = "rejected bound"
			fire_event("AUCTION_HOUSE_POST_ERROR")
			return
		end
		submit(slot, qty, total)
	end,
	PostCommodity = function(slot, _, qty, unit) submit(slot, qty, unit) end,
}

local function start(bags, qty, isCommodity)
	slots, posts, request, events = bags, {}, nil, 0
	bound, boundByItemAPI = {}, {}
	commodity = isCommodity
	GoblinMindCrafting = {
		recipes = { [1] = { itemID = id, name = "Bracers", mats = {} } },
		queue = { [1] = qty }, queueOrder = { 1 },
		queueSeq = { { recipeID = 1, qty = qty } },
	}
	assert(GM.Crafting.QueueEmit())
	assert(PQ.ActiveStep().recipeID == 1)
	PQ.Advance()
	assert(PQ.ActiveStep().kind == "post" and PQ.ActiveStep().qty == qty)
end

local function accept()
	if not request then return end
	local slot = request.slot
	local remaining = slots[slot] - request.qty
	slots[slot] = remaining > 0 and remaining or nil
	request = nil
	events = events + 1
	fire_event("AUCTION_HOUSE_AUCTION_CREATED", events)
end

local function tick()
	_NOW.t = _NOW.t + 16
	run_due()
end

start({ 1, 1, 1, 1, 1, 1 }, 6)
PQ.ExecuteNext()
local afterFirst, callsBeforeAck = PQ.stepIndex, #posts
PQ.ExecuteNext()
check("double click before confirmation", #posts, callsBeforeAck)
local autoPosted = 0
for _ = 1, 6 do
	local before = #posts
	accept()
	autoPosted = autoPosted + #posts - before
	if PQ.ActiveStep() then PQ.ExecuteNext() end
end
check("confirmation never submits another listing", autoPosted, 0)
check("six bracers (index after first click; requests; bags; final index)",
	("%d; %d; %d; %d"):format(afterFirst, #posts, GM.BagCount(), PQ.stepIndex),
	"2; 6; 0; 3")

start({ 2, 3 }, 4)
PQ.ExecuteNext()
fire_event("AUCTION_HOUSE_POST_ERROR")
check("rejected stack keeps output step active", PQ.stepIndex, 2)
PQ.ExecuteNext()
tick() -- no auction-created event, so it must be safe to retry
check("unacknowledged stack keeps output step active", PQ.stepIndex, 2)
PQ.ExecuteNext()
accept()
PQ.ExecuteNext()
accept()
check("retries keep the target and final listing respects the cap",
	table.concat(posts, ",") .. "; " .. GM.BagCount() .. "; " .. PQ.stepIndex,
	"2@200,2@200,2@200,2@200; 1; 3")

start({ 1 }, 1)
PQ.plan.steps[3] = { kind = "note", qty = 1 }
PQ.ExecuteNext()
PQ.SkipStep()
accept()
check("confirmation for a skipped listing does not advance the next step", PQ.stepIndex, 3)

start({ 3, 3 }, 6, true)
PQ.ExecuteNext()
check("commodity still posts the batch in one call",
	table.concat(posts, ",") .. "; " .. PQ.stepIndex, "6@100; 3")

start({ 1, 1, 1, 1 }, 2)
bound[2], boundByItemAPI[3] = true, true
PQ.ExecuteNext()
accept()
PQ.ExecuteNext()
accept()
check("posts skip both bound copies (requests; bags; final index)",
	table.concat(posts, ",") .. "; " .. GM.BagCount() .. "; " .. PQ.stepIndex,
	"1@100,1@100; 2; 3")

start({ 3, 3 }, 6, true)
bound[2] = true
PQ.ExecuteNext()
check("batch stock excludes bound copies", table.concat(posts, ","), "3@100")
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
    for module in ("Model/AH.lua", "Plan/PlanQueue.lua", "Model/Crafting.lua"):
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
