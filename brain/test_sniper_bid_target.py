#!/usr/bin/env python
"""Drive the Sniper row actions from a replicate snapshot to PlaceBid."""

import argparse
import subprocess
import unittest

from test_bid_only import ADDON, ROOT, SETUP, lua51, luajit21
from sim.goblinui import load_goblinui

REF = None


FIXTURE = r'''
local id, link = 123, ITEM_DB[123].link
GM.Inventory.auctions = {}
GM.LinkID = function() return id end
GM.ItemQuality = function() return 1 end
GM.QualityColor = function() return 1, 1, 1 end
GM.PlanQueue.Progress = function() end
GM.PlanQueue.ScanStatus = function() end
GM.Groups.EvalOp = function() return 200 end
GM.AH.open = true

local function widget()
	return setmetatable({
		_gmClickBound = false,
		ctx = false,
		useCtx = false,
		SetScript = function(self, event, fn) self[event] = fn end,
		HookScript = function(self, event, fn) self[event] = fn end,
		SetItem = function(self, item)
			self.id = item.itemID
			if self.useCtx then self.ctx = GM.Ctx(item) end
		end,
		SetText = function(self, value) self.value = value end,
		SetEnabled = function(self, enabled) self.enabled = enabled end,
		SetControlEnabled = function(self, enabled) self:SetEnabled(enabled) end,
		SetControlText = function(self, value) self.text:SetText(value) end,
		SetAction = function(self, fn) self:SetScript("OnClick", fn) end,
		Show = function(self) self.shown = true end,
		Hide = function(self) self.shown = false end,
		SetColorTexture = function(self) self.selected = true end,
		SetZebra = function(self) self.bg.selected = false end,
		Click = function(self)
			assert(rawget(self, "OnClick"), "Sniper action was not painted")
			assert(self.enabled ~= false, "Sniper action was disabled")
			local down = rawget(self, "OnMouseDown")
			if down then down(self, "LeftButton") end
			self:OnClick("LeftButton")
		end,
	}, { __index = function() return function() end end })
end
local ui = {
	snap = widget(), auto = { text = widget() }, gold = { text = widget() },
	bid = { text = widget() }, soon = { text = widget() },
	filters = GM.Sniper.filters, status = widget(), empty = widget(),
	rows = {},
}
for i = 1, 13 do
	local row = widget()
	for _, k in ipairs({ "name", "qty", "bid", "unit", "tl", "cap",
			"pct", "state", "x", "bidBtn", "buyBtn", "bg" }) do
		row[k] = widget()
	end
	row.bidBtn.text, row.buyBtn.text = widget(), widget()
	ui.rows[i] = row
end
for i = 1, math.huge do
	local name = debug.getupvalue(GM.SniperUI.Refresh, i)
	assert(name, "Sniper UI state not found")
	if name == "ui" then
		debug.setupvalue(GM.SniperUI.Refresh, i, ui)
		break
	end
end
GM.View.Refresh = function(key)
	if key == "sniper" then GM.SniperUI.Refresh() end
end

local first = { auctionID = 101, quantity = 2, buyoutAmount = 50, minBid = 20 }
local selected = { auctionID = 202, quantity = 3, buyoutAmount = 80,
	bidAmount = 31, minBid = 30 }
local function replicate()
	C_AuctionHouse.GetNumReplicateItems = function() return 1 end
	C_AuctionHouse.GetReplicateItemLink = function() return link end
	C_AuctionHouse.GetReplicateItemTimeLeft = function() return 0 end
	C_AuctionHouse.GetReplicateItemInfo = function()
		-- replicate returns LOT totals: buyout/bidAmount scale by count
		return "Test item", 0, selected.quantity, 0, 0, 0, 0, 0, 0, 0,
			selected.buyoutAmount * selected.quantity,
			30 * selected.quantity, 0, 0, "Seller", 0, 0, id
	end
	GM.AH.CollectBook()
	run_due()
end

return function(scenario)
	if scenario == "linkless" then
		GM.Sniper.filters.soon = false
		GM.Sniper.Collect({ { id = id, bk = id, qty = 3, unit = 80,
			buyout = 80, key = "b:123:80" } })
	else
		replicate()
	end
	local hit = GM.Sniper.hits[1]
	assert(hit and hit.qty == 3 and hit.unit == 80,
		"selected snapshot lot changed during collection")
	assert(scenario == "linkless" or hit.bid == 30, "snapshot bid changed")
	local row = ui.rows[1]
	if scenario == "modified-variant" then
		local variant = "|Hitem:123:0:0:0:0:0:42|h[Test item of Defense]|h"
		hit.link = variant
		row.useCtx = true
		GM.Ctx = function(item)
			if type(item) == "table" then
				return { id = item.id or item.itemID, link = item.link, _link = item.link }
			end
			return { id = item }
		end
		GM.SniperUI.Refresh()
		IsModifiedClick = function() return true end
		IsShiftKeyDown = function() return true end
		GM.PlanQueue.IsShown = function() return false end
		local linked = {}
		GM.ModifiedItemClick = function(itemID, itemLink)
			assert(itemID == id, "modified click targeted a different item")
			assert(itemLink == variant, "modified click lost the auction variant link")
			linked[#linked + 1] = itemLink
		end
		row.buyBtn:Click()
		row.bidBtn:Click()
		assert(not hit.state and not placed, "modified click started a transaction")
		return #linked, linked[1]
	end
	GM.SniperUI.Refresh()
	assert(rawget(row.bidBtn, "OnClick"), "Sniper bid action was not painted")

	-- A new cheaper listing appeared after the snapshot. Also distinguish
	-- the selected stack from a different quantity at the same unit price.
	lots = { first, { auctionID = 303, quantity = 1, buyoutAmount = 80, minBid = 19 } }
	if scenario == "gone" then
		lots = { { auctionID = 707, quantity = 3, buyoutAmount = 80, owners = { "player" } } }
	elseif scenario ~= "missing" then
		tinsert(lots, selected)
	end
	if scenario == "ambiguous" then
		tinsert(lots, { auctionID = 404, quantity = 3, buyoutAmount = 80, minBid = 21 })
	end

	if scenario == "soon-buy" or scenario == "unfiltered-buy" or scenario == "soon-toggle" then
		if scenario == "unfiltered-buy" then GM.Sniper.filters.soon = false end
		first.timeLeftSeconds, lots[2].timeLeftSeconds = 10800, 9200
		selected.timeLeftSeconds = scenario == "soon-toggle" and 9200 or 1200
		if rawget(row.buyBtn, "OnClick") then row.buyBtn:Click() else row:Click() end
		deliver()
		if scenario == "soon-toggle" then
			assert(not hit.done and not hit.state and not placed, "SOON discarded an out-of-window bargain")
			GM.Sniper.filters.soon = false
			row.buyBtn:Click()
			deliver()
		end
		local immediatelyShown = row.shown
		GM.SniperUI.Refresh()
		local armed = hit.live and hit.live.id
		local expected = scenario == "soon-buy" and 202 or 101
		assert(not placed and armed == expected and immediatelyShown and row.shown,
			format("expected lot %d, got %s (visible after scan: %s; after repaint: %s)",
				expected, tostring(armed), tostring(immediatelyShown), tostring(row.shown)))
		row.buyBtn:Click()
		return armed, placed and placed[1], placed and placed[2]
	end

	if scenario == "modified-buy" or scenario == "modified-bid" then
		local button = scenario == "modified-buy" and row.buyBtn or row.bidBtn
		button:Click()
		deliver()
		assert(hit.state == "ready" and not placed, "transaction was not armed safely")
		local gesture, itemActions = nil, {}
		IsModifiedClick = function() return gesture ~= nil end
		GM.Ops.Click = function(item)
			assert(item == id, "modified click did not target the row item")
			itemActions[#itemActions + 1] = gesture
		end
		for _, key in ipairs({"shift", "ctrl"}) do
			gesture = key
			button:Click()
			assert(not placed and not hit.done, key .. "-click submitted a transaction")
		end
		return table.concat(itemActions, ","), hit.state
	end

	if scenario == "buy" then
		row:Click()
		assert(not hit.state and not placed, "row selection started a transaction")
		assert(row.bg.selected == true, "selected row was not highlighted")
		assert(row.buyBtn.text.value == "Buy" and row.bidBtn.text.value == "Bid +1c",
			"buy and bid were not explicitly labelled")
		row.buyBtn:Click()
		assert(not placed and row.buyBtn.text.value == "Checking…" and not row.buyBtn.enabled,
			"Buy did not check the listing first")
		deliver()
		assert(not placed and row.buyBtn.text.value == "Buy now",
			"live buy result was not painted before the second click")
		row.buyBtn:Click()
		return hit.done, placed and placed[1], placed and placed[2]
	end
	if scenario == "aggregate" then
		hit.state, hit.live = "ready", { unit = hit.unit }
		local calls = {}
		GM.AH.Execute = function(step)
			calls[#calls + 1] = step.kind
			if step.kind == "buy" then
				GM.AH.pendingConfirm = { itemID = id, quote = true }
				return "confirm"
			end
			return true
		end
		GM.SniperUI.Refresh()
		assert(not row.bidBtn.enabled, "aggregate lot showed an enabled Bid action")
		GM.Shopping.BidHit(hit)
		assert(#calls == 0, "Bid started a commodity purchase")
		row.buyBtn:Click()
		assert(row.buyBtn.text.value == "Confirm" and not row.bidBtn.enabled,
			"staged commodity did not show a separate Confirm action")
		GM.Shopping.BidHit(hit)
		assert(#calls == 1, "Bid confirmed a commodity purchase")
		row.buyBtn:Click()
		return table.concat(calls, ","), hit.done
	end

	if scenario == "buy-ready" or scenario == "buy-in-flight" then
		row.buyBtn:Click()
		if scenario == "buy-ready" then deliver() end
	end
	row.bidBtn:Click()
	if placed then return nil, placed[1], placed[2], "premature bid" end
	deliver()
	assert(not placed, "scan callback placed a bid")
	for _, line in ipairs(_PRINTS) do
		assert(not line:find(" failed: ", 1, true), line)
	end
	local armed = hit.live and hit.live.id
	local status = hit.done and "gone" or hit.state or "retry"
	if status == "retry" then assert(not hit.wantBid, "bid intent was not cleared") end
	if armed then row.bidBtn:Click() end
	return armed, placed and placed[1], placed and placed[2], status
end
'''


def run_case(runtime, scenario):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    load_goblinui(lua, REF)
    lua.execute(SETUP)
    lua.execute("GM.MoneyShort = tostring")
    for name in ("Model/AH", "Model/Auctioning", "Model/Ops", "Core/ItemInput", "Core/Widgets", "Model/Shopping", "Model/Sniper", "AH/SniperUI"):
        path = ADDON / f"{name}.lua"
        source = (
            subprocess.check_output(["git", "show", f"{REF}:{path.relative_to(ROOT).as_posix()}"],
                                    cwd=ROOT).decode("utf-8")
            if REF else path.read_text(encoding="utf-8")
        )
        lua.execute(source, "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)(scenario)


class SniperBidTargetTest(unittest.TestCase):
    def test_bid_button(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for scenario, expected in (
                ("selected", (202, 202, 32, "ready")),
                ("linkless", (202, 202, 32, "ready")),
                ("missing", (None, None, None, "retry")),
                ("ambiguous", (None, None, None, "retry")),
                ("gone", (None, None, None, "gone")),
                ("buy-in-flight", (202, 202, 32, "ready")),
                ("buy-ready", (202, 202, 32, "ready")),
            ):
                with self.subTest(runtime=label, scenario=scenario):
                    armed, sent, amount, status = got = run_case(runtime, scenario)
                    print(f"{label} {scenario}: armed={armed}, sent={sent}, "
                          f"amount={amount}, state={status}", flush=True)
                    self.assertEqual(got, expected)

    def test_separate_actions(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for scenario, expected in (
                ("buy", (True, 101, 100)),
                ("aggregate", ("buy,confirm", True)),
            ):
                with self.subTest(runtime=label, scenario=scenario):
                    got = run_case(runtime, scenario)
                    print(f"{label} {scenario}: {got}", flush=True)
                    self.assertEqual(got, expected)

    def test_modified_clicks(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for scenario in ("modified-buy", "modified-bid"):
                with self.subTest(runtime=label, scenario=scenario):
                    got = run_case(runtime, scenario)
                    print(f"{label} {scenario}: {got}", flush=True)
                    self.assertEqual(got, ("shift,ctrl", "ready"))

    def test_buy_respects_soon(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for scenario, expected in (
                ("soon-buy", (202, 202, 240)),
                ("unfiltered-buy", (101, 101, 100)),
                ("soon-toggle", (101, 101, 100)),
            ):
                with self.subTest(runtime=label, scenario=scenario):
                    got = run_case(runtime, scenario)
                    print(f"{label} {scenario}: {got}", flush=True)
                    self.assertEqual(got, expected)

    def test_modified_click_preserves_variant(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            with self.subTest(runtime=label):
                count, link = run_case(runtime, "modified-variant")
                print(f"{label} modified-variant: {count} actions linked {link}", flush=True)
                self.assertEqual((count, link), (2, "|Hitem:123:0:0:0:0:0:42|h[Test item of Defense]|h"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ref")
    args, remaining = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *remaining])
