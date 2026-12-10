local _, GM = ...

-- Part 6a (headless): the Shopping window is gone — every surface it
-- had lives elsewhere now: target asks sit in the AH window's SHOP
-- page, profitable recipes are the CRAFT window's PROFITABLE filter,
-- deals are the SNIPER panel. What survives here is the buy executor
-- the sniper drives: SniperUI's click handlers call BuyHit/BidHit,
-- and AH.lua reports staged-quote deaths through QuoteDied. Every
-- buy is one protected call per click: items buy via PlaceBid,
-- commodities via the staged quote→CONFIRM flow — the same executor
-- the plan queue uses.

GM.Shopping = {}
local S = GM.Shopping

function S.Status(text)
	-- the window's status line went with it — land status in chat
	if text and text ~= "" then GM.Print(text) end
end

-- hit state (h.state/h.done/h.live) is painted by SniperUI — the
-- refresh calls inside the executors below just repaint sniper
function S.Refresh()
	GM.View.Refresh("sniper")
end

local function ArmBid(h, asks)
	-- Replicate lots have no auctionID. Within the queried variant,
	-- match stack size and per-item buyout, not scan order.
	local match, aggregate, available, ambiguous
	for _, a in ipairs(asks) do
		if not a.own then
			available = true
			if not a.id then
				aggregate = aggregate or a
			elseif not a.bidOnly and a.qty == h.qty and a.unit == h.unit then
				if match then
					ambiguous = true
					break
				end
				match = a
			end
		end
	end
	if ambiguous then match, aggregate = nil, nil end
	h.live = match or aggregate
	h.state = h.live and "ready" or nil
	h.wantBid = match and true or nil
	if match then
		GM.Print(GM.CC("textDim") .. "bid armed — click Bid +1c again to place it|r")
	elseif aggregate then
		GM.Print(GM.CC("textDim") .. "aggregate row — no bid path, use Buy instead|r")
	elseif available then
		GM.Print(format("sniper: cannot identify the selected %s lot", h.name or h.itemID))
	else
		GM.Print(format("sniper: %s gone", h.name or h.itemID))
		h.done = true
	end
end

-- sniper hit: click 1 re-queries the item's book; click 2 buys the
-- matching listing — the two clicks keep purchases hardware-driven.
-- The Buy button fires this directly (no defer): PlaceBid is a
-- protected call and a timer callback isn't a hardware event
local stagedHit
function S.BuyHit(h)
	if h.done then return end
	if not GM.AH.open then
		GM.Print(GM.CC("warn") .. "sniper needs the auction house open|r")
		return
	end
	-- commodity hits stage a quote — the next click confirms it, but
	-- only once a quote actually LANDED. Confirming a pendingConfirm
	-- with no quote fires ConfirmCommoditiesPurchase at a staged
	-- purchase that doesn't exist server-side — the client refuses
	-- and the row looked "bought" on a failed purchase
	if h.state == "staged" then
		local pc = GM.AH.pendingConfirm
		if pc and pc.itemID == h.itemID and pc.quote then
			if not GM.AH.Execute({ kind = "confirm" }) then return end
			-- done when the server confirms — PURCHASE_FAILED and
			-- PRICE_UNAVAILABLE revive the row via QuoteDied
			h.done = true
		elseif pc and pc.itemID == h.itemID then
			GM.Print(GM.CC("textDim") .. "quote still in flight…|r")
		else
			h.state = nil -- quote died or was replaced — rescan
		end
		S.Refresh()
		return
	end
	if h.state == "ready" and h.live then
		if h.live.bidOnly then return end
		if h.live.id then
			GM.AH.Execute({ kind = "buy", itemID = h.itemID, qty = h.live.qty,
				unit = h.live.unit, total = h.live.total, auctionID = h.live.id })
			h.done = true
			h.state = nil
		elseif h.quoteDead then
			-- the quote API already refused this itemID once — the
			-- aggregate buy path is dead on this client, don't stage
			-- another quote that can never land
			GM.Print(GM.CC("warn") .. format(
				"sniper: %s is aggregate-only — no buy API here, "
				.. "grab it in the BLIZZARD UI|r", h.name or h.itemID))
			h.done = true
			h.state = nil
		else
			if GM.AH.CommodityQuoteBusy() then return end
			local r = GM.AH.Execute({ kind = "buy", itemID = h.itemID, qty = h.qty,
				unit = h.live.unit, commodity = true })
			-- "confirm" = quote staged, NOT purchased — mark staged so
			-- the next click fires ConfirmCommoditiesPurchase
			if r == "confirm" then
				h.state = "staged"
				stagedHit = h
			else
				h.done = true
				h.state = nil
			end
		end
		S.Refresh()
		return
	end
	if h.state then return end -- already scanning
	h.state = "scanning"
	S.Refresh()
	-- the hit's link carries the variant — without it a suffixed item
	-- re-queries the suffix-0 base and comes back "gone"
	GM.Auctioning.QueueScan(h.itemID, function(asks)
		if h.wantBid then
			ArmBid(h, asks)
			GM.View.Refresh("sniper")
			return
		end
		h.state = nil
		local cheapest, outsideSoon
		for _, a in ipairs(asks) do
			if not a.own and not a.bidOnly then
				if not GM.Sniper or GM.Sniper.PassSoon(h, a) then
					cheapest = a
					break
				end
				outsideSoon = outsideSoon or a
			end
		end
		local limit = ceil(h.unit * 1.02)
		if cheapest and cheapest.unit <= limit then
			h.live = { id = cheapest.id, qty = cheapest.qty,
				unit = cheapest.unit, total = cheapest.total or cheapest.unit * cheapest.qty,
				bid = cheapest.bid, minBid = cheapest.minBid,
				tl = cheapest.tl }
			h.state = "ready"
		elseif outsideSoon and outsideSoon.unit <= limit then
			GM.Print(format("sniper: no %s buyout in the SOON window — toggle SOON to widen",
				h.name or h.itemID))
		else
			GM.Print(format("sniper: %s gone — cheapest now %s",
				h.name, GM.Money(cheapest and cheapest.unit or 0)))
			h.done = true
		end
		GM.View.Refresh("sniper")
	end, GM.AH.ItemKeyFromLink(h.link))
end

-- sniper bid: the Bid +1c button bids 1c over the current bid (or
-- the listing's minimum when nobody's bid yet). auctionID needs the
-- live re-query — the first click arms the row and scans;
-- the next fires PlaceBid (protected calls stay on
-- hardware clicks).
function S.BidHit(h)
	if h.done then return end
	if not GM.AH.open then
		GM.Print(GM.CC("warn") .. "sniper needs the auction house open|r")
		return
	end
	if h.state == "staged" then return end
	if h.state == "ready" and h.wantBid and h.live and h.live.id then
		local a = h.live
		-- +1c above the current lot bid; no bids yet → the server's
		-- required minimum. Below it the call is rejected anyway.
		local amt = (a.bid and a.bid > 0 and a.bid + 1) or a.minBid
		if not GM.Ops.Bid(GM.Ctx(h.itemID, h.link),
			{ auctionID = a.id, qty = a.qty, total = amt,
				buyout = not a.bidOnly and a.total or nil }) then return end
		h.done = true
		h.state = nil
		h.wantBid = nil
		S.Refresh()
		return
	end
	-- a scanned hit with no auctionID is an aggregate row — there is
	-- no bid endpoint for it.
	if h.state == "ready" and h.live and not h.live.id then return end
	-- An in-flight buy scan can arm a bid with its results; a buy
	-- already armed on the cheapest lot must not supply the bid ID.
	h.wantBid = true
	if h.state == "scanning" then return end
	h.live = nil
	h.state = "scanning"
	S.Refresh()
	GM.Auctioning.QueueScan(h.itemID, function(asks)
		ArmBid(h, asks)
		GM.View.Refresh("sniper")
	end, GM.AH.ItemKeyFromLink(h.link))
end

-- staged-quote death (COMMODITY_PRICE_UNAVAILABLE / quote timeout):
-- un-stage matching hits so they can't sit on CONFIRM forever, and
-- flag the itemID — a repeat click then says so instead of staging
-- another quote that can never land
function S.QuoteDied(itemID, alive)
	local h = stagedHit
	if h and h.state == "staged" and (not itemID or h.itemID == itemID) then
		stagedHit = nil
		h.state = nil
		-- the confirm click marked it bought before the server
		-- answered — a refused purchase means put the row back
		h.done = nil
		-- alive = drifted quote, not a dead API — keep the buy
		-- path open for the next click
		if not alive then h.quoteDead = true end
		GM.View.Refresh("sniper")
	end
end
