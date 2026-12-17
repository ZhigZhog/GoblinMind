local _, GM = ...

local Now = debugprofilestop or function() return GetTime() * 1000 end

-- Every C_AuctionHouse mutation is invoked exclusively from a hardware
-- click routed through PlanQueue. Nothing here self-drives.
--
-- API surface verified against TSM v4.15 on the _forever_ (1.60.x) client
-- — see WoWVault/forever-auction-api.md. Notably: item searches are
-- ItemKey-based via MakeItemKey, results come from Get{Num,}*SearchResult*
-- (no GetNumBrowseResults), and purchase confirm is
-- ConfirmCommoditiesPurchase, not ConfirmPurchase.

GM.AH = {
	open = false,
	scanItemID = nil,
	scanItemKey = nil,
	asks = nil,
	onScanDone = nil,
	pendingConfirm = nil, -- { itemID } awaiting ConfirmCommoditiesPurchase
}

local EMPTY_SORTS = {}
local activeFinish, queuedFinish
local BID_ACK_WINDOW = 5
local pendingBids = {}
local pendingBatchPost
local BID_PLACED = Enum and Enum.AuctionHouseNotification
	and Enum.AuctionHouseNotification.BidPlaced

function GM.AH.HasPendingBid()
	return next(pendingBids) ~= nil
end

local function CancelFinish()
	queuedFinish = nil
	if activeFinish and not activeFinish.committed then
		activeFinish = nil
		GM.PlanQueue.Progress(nil)
	end
end

-- cancel-ledger dedupe: the owned-enum snapshot can rekey or duplicate
-- a listing between the cancel scan and the click, so the same real
-- auction reaches Execute under several keys. Record once per emitted
-- key, and per fingerprint cap at the cached listing count (identical
-- stacks share one fp — twins may each record, ghosts may not)
local cancelLedger = {} -- [key] = {count, cap, t}
-- scope-health nudge dedup: the emit's coverage verdict prints once
-- per scope per session, at the house whose book is thin
local healthWarned = {}

local function RefreshUIs()
	GM.View.Refresh("planner")
	GM.View.Refresh("crafting")
	if GM.MarketUI then GM.MarketUI.Refresh() end
end

local function DropMarketQuote(pc, status)
	GM.AH.pendingConfirm = nil
	pc.status = status
	if GM.Ledger and GM.Ledger.Unexpect then
		GM.Ledger.Unexpect(pc.itemID, "buy")
	end
end

function GM.AH.CancelMarketQuote(pc, status)
	if not (pc and pc.marketAsk and GM.AH.pendingConfirm == pc and not pc.sent) then
		return false
	end
	DropMarketQuote(pc, status or "Quote canceled")
	if GM.AH.open and C_AuctionHouse.CancelCommoditiesPurchase then
		C_AuctionHouse.CancelCommoditiesPurchase()
	end
	RefreshUIs()
	return true
end

local f = CreateFrame("Frame")
-- pcall each: an unknown event name would error and skip the rest
for _, evt in ipairs({
	"AUCTION_HOUSE_SHOW", "AUCTION_HOUSE_CLOSED", "PLAYER_LOGIN",
	"COMMODITY_SEARCH_RESULTS_UPDATED", "ITEM_SEARCH_RESULTS_UPDATED",
	"COMMODITY_PRICE_UPDATED", "COMMODITY_PRICE_UNAVAILABLE",
	"COMMODITY_PURCHASE_SUCCEEDED", "COMMODITY_PURCHASE_FAILED",
	"AUCTION_HOUSE_POST_ERROR", "AUCTION_MULTISELL_FAILURE",
	"AUCTION_HOUSE_AUCTION_CREATED", "REPLICATE_ITEM_LIST_UPDATE",
	-- this client may deliver replicate results under the legacy name
	"AUCTION_ITEM_LIST_UPDATE",
	-- browse-all is the fallback book source when replicate is silent
	"AUCTION_HOUSE_BROWSE_RESULTS_UPDATED", "AUCTION_HOUSE_BROWSE_RESULTS_ADDED",
	-- the shop driver parks sends on these
	"AUCTION_HOUSE_THROTTLED_SYSTEM_READY",
	"AUCTION_HOUSE_THROTTLED_MESSAGE_DROPPED",
	-- buy-result signals: silent rejections surface here
	"BIDS_UPDATED", "AUCTION_CANCELED", "UI_ERROR_MESSAGE", "CHAT_MSG_SYSTEM",
	"AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION",
}) do
	pcall(f.RegisterEvent, f, evt)
end
-- === item-vs-commodity dispatch ===
-- Stackables answer BOTH search endpoints on Forever: item rows carry
-- auctionID/bid (biddable, per-lot buyout) while commodity rows are
-- anonymous aggregates with no bid path. The events don't arrive in a
-- fixed order — the item set must get its window before commodity
-- rows are allowed through, or a laggy ITEM_SEARCH_RESULTS_UPDATED
-- hands the job aggregate asks for a listing it could have bid on.
local function ItemResultCount()
	return (GM.AH.scanItemKey and C_AuctionHouse.GetNumItemSearchResults
		and C_AuctionHouse.GetNumItemSearchResults(GM.AH.scanItemKey)) or 0
end
local function PollResults(itemID, waited)
	if GM.AH.scanItemID ~= itemID or GM.AH.scanConsumed then return end
	if ItemResultCount() > 0 then
		-- authoritative whenever they exist — the aggregate side of
		-- the same item is polluted junk (no auctionID, no bid)
		GM.AH.CollectItemAsks()
		return
	end
	local commN = (C_AuctionHouse.GetNumCommoditySearchResults
		and C_AuctionHouse.GetNumCommoditySearchResults(itemID)) or 0
	if GM.AH.itemEvtSeen and commN > 0 then
		-- item set is FINAL-empty: aggregate rows are the real data
		GM.AH.CollectCommodityAsks(itemID)
		return
	end
	-- nothing is provably empty until both sides have answered — but
	-- a non-stackable can't have an aggregate side at all, and the
	-- commodity event may already have landed for a real one
	local gi = C_Item and C_Item.GetItemInfo or GetItemInfo
	local ms = gi and select(8, gi(itemID))
	if GM.AH.itemEvtSeen and (GM.AH.commEvtSeen or (ms and ms <= 1)) then
		GM.AH.CollectItemAsks() -- honest empty book
		return
	end
	if waited < 3 then
		GM.Time.After(0.5, function() PollResults(itemID, waited + 0.5) end)
		return
	end
	-- deadline: partial data beats none
	if commN > 0 then GM.AH.CollectCommodityAsks(itemID)
	else GM.AH.CollectItemAsks() end
end

-- Goblin houses are cross-faction markets — a scan there must land
-- in the realm's "-Neutral" scope, never the faction book. Detection
-- is layered because the client's unit API is unreliable here: the
-- auctioneer's faction group if UnitFactionGroup answers for the
-- interact unit, else the auctioneer's NAME against the known
-- Steamwheedle/neutral list, else the SUBZONE — Gadgetzan, Booty Bay
-- and Everlook host only neutral houses, so any auctioneer there is
-- neutral even when the client reports nothing at all (the live
-- probe proved UnitFactionGroup never answers for AH NPCs here).
-- Every probe is captured into the SV so a miss shows exactly what
-- the client reported.
local NEUTRAL_AUCTIONEERS = {
	["Auctioneer Beardo"] = true,   -- Gadgetzan
	["Auctioneer Grizzle"] = true,
	["Auctioneer Grimful"] = true,
	["Auctioneer Kresky"] = true,
	["Auctioneer Cain"] = true,
	["Auctioneer Graves"] = true,
	["Auctioneer O'reely"] = true,  -- Booty Bay
	["Auctioneer Grizzlin"] = true, -- Everlook
}
local NEUTRAL_SUBZONES = {
	["Gadgetzan"] = true,
	["Booty Bay"] = true,
	["Everlook"] = true,
	["Riverlands"] = true,    -- Forever custom zone's goblin house
}
local HOUSE_UNITS = { "npc", "target", "mouseover" }
local function HouseProbe()
	local p = {}
	for _, unit in ipairs(HOUSE_UNITS) do
		local name = UnitName and UnitName(unit)
		local guid = UnitGUID and UnitGUID(unit)
		local fac = UnitFactionGroup and UnitFactionGroup(unit)
		if name or guid or fac then
			p[unit] = { name = name, guid = guid, fac = fac }
		end
	end
	p.zone = GetRealZoneText and GetRealZoneText()
	p.sub = GetSubZoneText and GetSubZoneText()
	return p
end
function GM.AH.IsNeutralHouse()
	local probe = HouseProbe()
	if GM.db then GM.db.ahHouseProbe = probe end
	-- a taught verdict outranks every heuristic: custom-server
	-- houses (the Riverlands' auctioneer) can't be enumerated ahead
	-- of time — /goblin ahfaction neutral|faction teaches the map
	local learned = GM.db and GM.db.ahHouses
		and probe.sub and GM.db.ahHouses[probe.sub]
	if learned ~= nil then
		probe.hit = "learned"
		return learned
	end
	-- faction group on the interact unit: anything that isn't
	-- Alliance/Horde is a neutral house
	local npc = probe.npc
	if npc and npc.fac and npc.fac ~= ""
		and npc.fac ~= "Alliance" and npc.fac ~= "Horde" then
		probe.hit = "fac"
		return true
	end
	-- name check across the units — auctioneer names are unique
	for _, unit in ipairs(HOUSE_UNITS) do
		local u = probe[unit]
		if u and u.name and NEUTRAL_AUCTIONEERS[u.name] then
			probe.hit = "name"
			return true
		end
	end
	-- subzone fallback — the goblin towns host no faction house, so
	-- an open AH there is neutral regardless of what units report
	if probe.sub and NEUTRAL_SUBZONES[probe.sub] then
		probe.hit = "zone"
		return true
	end
	return false
end

f:SetScript("OnEvent", function(_, event, ...)
	if event == "AUCTION_HOUSE_SHOW" then
		GM.AH.open = true
		-- market scope switches to the house BEFORE its book restores —
		-- a neutral house loads "-Neutral" data, faction stays clean
		GM.AH.neutralHouse = GM.AH.IsNeutralHouse()
		GM.AH.RestoreBook()
		-- scope-health nudge: the emit flags thinning coverage — say
		-- it once per scope per session so "no data" reads as "thin
		-- book, rescan" instead of a broken pipeline
		local health = GM.ScopeHealth and GM.ScopeHealth()
		local scope = GM.Scope()
		if health and health.w and health.w > 0
			and scope and not healthWarned[scope] then
			healthWarned[scope] = true
			local house = (scope:match("%-([A-Za-z]+)$") or "?"):lower()
			if health.w % 2 == 1 then
				GM.Print(GM.CC("warn") .. format(
					"%s book thin — %d observed of %d known; FULL SCAN advised|r",
					house, health.o or 0, health.k or 0))
			else
				GM.Print(GM.CC("warn") .. format(
					"%s emit shrank to %d%% of last (%d items) — feed or scan trouble|r",
					house, (health.s or 0) * 100, health.i or 0))
			end
		end
		-- follow the Blizzard AH window like a normal panel
		GM.PlanQueue.Show()
		-- an armed plan's buy legs price off the last emit — scan them
		-- live so a moved market doesn't dead-end at stale ceilings.
		-- Delayed off the open path; the dispatcher serializes anyway
		GM.Time.After(1.5, function()
			if GM.AH.open and GM.PlanQueue.ScanPlan then
				GM.PlanQueue.ScanPlan()
			end
		end)
		-- auto-scan only when no book exists or it's a day old — full
		-- scans are expensive (they stall window open); manual FULL SCAN
		-- covers everything in between. Delayed so it doesn't stack on
		-- top of TSM's own AH-open work
		if GM.AH.BookAge() > 86400 then
			GM.Time.After(3, function()
				if GM.AH.open and GM.AH.BookAge() > 86400 then GM.AH.FullScan() end
			end)
		end
	elseif event == "PLAYER_LOGIN" then
		GM.AH.RestoreBook()
		if GM.Reset then
			GM.Reset.RestoreOpps()
			GM.Reset.CheckPayload()
		end
	elseif event == "AUCTION_HOUSE_CLOSED" then
		GM.AH.open = false
		GM.AH.neutralHouse = nil
		GM.AH.browse = nil
		-- the in-memory book was the house's — put the faction book
		-- back so post-close reads stop quoting the neutral market
		GM.AH.RestoreBook()
		CancelFinish()
		GM.AH.asks = nil
		local pc = GM.AH.pendingConfirm
		if pc and pc.marketAsk and not pc.sent then
			DropMarketQuote(pc, "Auction house closed")
		else
			GM.AH.pendingConfirm = nil
		end
		-- peers stay open and degrade to their AH-closed states —
		-- only the session takeover (AHUI) closes with the frame
	elseif event == "REPLICATE_ITEM_LIST_UPDATE" or event == "AUCTION_ITEM_LIST_UPDATE" then
		if GM.AH.dbgEvents then GM.AH.dbgEvents[event] = true end
		-- either name may carry the replicate result on this client, but
		-- AUCTION_ITEM_LIST_UPDATE also fires for ordinary list updates —
		-- only collect while a full scan is actually outstanding
		if GM.AH.wantBook and not GM.AH.bookPending and not GM.AH.collecting then
			GM.AH.bookPending = true
			-- data can lag the event — retry the read while the buffer
			-- is still empty instead of giving up on the first try
			local tries = 0
			local function TryCollect()
				GM.AH.bookPending = nil
				if not (GM.AH.wantBook and not GM.AH.collecting) then return end
				tries = tries + 1
				local n = C_AuctionHouse.GetNumReplicateItems() or 0
				if n > 0 then
					GM.AH.CollectBook()
				elseif tries < 8 then
					GM.AH.bookPending = true
					GM.Time.After(0.5, TryCollect)
				end
			end
			GM.Time.After(0.5, TryCollect)
		end
	elseif event == "AUCTION_HOUSE_BROWSE_RESULTS_UPDATED"
		or event == "AUCTION_HOUSE_BROWSE_RESULTS_ADDED" then
		if GM.AH.dbgEvents then GM.AH.dbgEvents[event] = true end
		-- these fire for every browse — ours and TSM's; only consume
		-- while a browse book build is active
		if GM.AH.browse then GM.AH.OnBrowseResults() end
		-- the shop driver consumes the same events for its own query
		if event == "AUCTION_HOUSE_BROWSE_RESULTS_UPDATED" then
			GM.AH.ShopDelivered()
		else
			GM.AH.ShopMore()
		end
	elseif event == "AUCTION_HOUSE_THROTTLED_SYSTEM_READY"
		or event == "AUCTION_HOUSE_THROTTLED_MESSAGE_DROPPED" then
		GM.AH.ShopRetry()
	elseif event == "COMMODITY_SEARCH_RESULTS_UPDATED" then
		local itemID = ...
		-- flags are per-scan: foreign searches (TSM's scans run
		-- alongside ours) must not pretend our commodity side
		-- answered, or an item final-empty + a stale flag reads
		-- as "honest empty" while our rows are still in flight
		if itemID == GM.AH.scanItemID then
			GM.AH.commEvtSeen = true
			PollResults(itemID, 0)
		end
	elseif event == "ITEM_SEARCH_RESULTS_UPDATED" then
		local ikey = ...
		-- same guard — the event carries the queried ItemKey (or
		-- nothing on some clients; a keyless arg can't be verified
		-- so it counts as ours rather than hanging the job)
		local iid = type(ikey) == "table" and ikey.itemID or ikey
		if GM.AH.scanItemID and (not iid or iid == GM.AH.scanItemID) then
			GM.AH.itemEvtSeen = true
			PollResults(GM.AH.scanItemID, 0)
		end
	elseif event == "COMMODITY_PRICE_UPDATED" then
		-- arg is the quoted total for the staged quantity
		local totalPrice = select(2, ...)
		local pc = GM.AH.pendingConfirm
		if pc and not pc.sent and totalPrice and totalPrice > 0 then
			-- TSM's wrapper only resolves the buy when the quoted
			-- unit matches what the buy expected (bait pulled / cheap
			-- lots eaten between request and confirm must not buy at
			-- the drifted price). <= passes — a cheaper quote is a
			-- bargain, not a trap
			local unit = math.ceil((totalPrice or 0) / math.max(pc.qty or 1, 1))
			-- a buyout ladder's ceiling is the player's limit, not an
			-- estimate: a quote averaging past it is never confirmable
			if pc.maxUnit and unit > pc.maxUnit then
				GM.AH.pendingConfirm = nil
				if GM.Ledger and GM.Ledger.Unexpect then
					GM.Ledger.Unexpect(pc.itemID, "buy")
				end
				if C_AuctionHouse.CancelCommoditiesPurchase then
					C_AuctionHouse.CancelCommoditiesPurchase()
				end
				GM.Print(GM.CC("warn") .. format(
					"quote %s ea is over the ladder ceiling %s — RESCAN|r",
					GM.Money(unit), GM.Money(pc.maxUnit)))
				RefreshUIs()
				return
			end
			if pc.unit and unit > pc.unit then
				-- the quote IS the freshest ask in the game — the
				-- scan ladder that set pc.unit lags it, so aborting
				-- and re-solving just re-arms the same dead expected
				-- price (the drift loop). Keep the stage, update the
				-- expectation to the quote, and let CONFIRM commit at
				-- the price the user is looking at right now
				pc.unit, pc.quote = unit, totalPrice
				GM.Print(GM.CC("warn") .. format(
					"quote moved — now %s ea — CONFIRM buys at the new price|r",
					GM.Money(unit)))
			else
				pc.quote = totalPrice
				GM.Print("quote ready — total " .. GM.Money(totalPrice or 0) .. " — click CONFIRM")
			end
			if pc.marketAsk then
				local remaining = C_AuctionHouse.GetQuoteDurationRemaining
				local duration = remaining and remaining() or 30
				if duration <= 0 then
					GM.AH.CancelMarketQuote(pc, "Quote expired — try again")
					return
				end
				pc.expires = GM.Time.Now() + duration
				local expires = pc.expires
				GM.Time.After(duration, function()
					if pc.expires == expires then
						GM.AH.CancelMarketQuote(pc, "Quote expired — try again")
					end
				end)
			end
			RefreshUIs()
		end
	elseif event == "COMMODITY_PRICE_UNAVAILABLE" then
		local pc = GM.AH.pendingConfirm
		if not pc then return end
		if pc.marketAsk then
			DropMarketQuote(pc, pc.sent and "Purchase failed — try again"
				or pc.quote and "Quote expired — try again" or "Quote unavailable — try again")
			RefreshUIs()
			return
		end
		GM.AH.pendingConfirm = nil
		if pc and GM.Ledger and GM.Ledger.Unexpect then
			GM.Ledger.Unexpect(pc.itemID, "buy") end
		GM.Print(GM.CC("warn") .. "no commodity quote — falling back to per-lot buyouts|r")
		if GM.PlanQueue.CommodityFallback then GM.PlanQueue.CommodityFallback() end
		if GM.Shopping and GM.Shopping.QuoteDied then
			GM.Shopping.QuoteDied(pc and pc.itemID)
		end
		RefreshUIs()
	elseif event == "COMMODITY_PURCHASE_FAILED" then
		local pc = GM.AH.pendingConfirm
		if pc and pc.marketAsk then
			DropMarketQuote(pc, "Purchase failed — try again")
			RefreshUIs()
			return
		end
		GM.AH.pendingConfirm = nil
		if pc and GM.Ledger and GM.Ledger.Unexpect then
			GM.Ledger.Unexpect(pc.itemID, "buy") end
		GM.Print(GM.CC("err") .. "commodity purchase failed|r")
		if GM.Shopping and GM.Shopping.QuoteDied then
			GM.Shopping.QuoteDied(pc and pc.itemID)
		end
		RefreshUIs()
	elseif event == "COMMODITY_PURCHASE_SUCCEEDED" then
		local pc = GM.AH.pendingConfirm
		if pc and pc.marketAsk then
			if not pc.sent then return end
			pc.status = "Purchase complete"
		end
		if pc then
			GM.Ledger.Record("buy", { itemID = pc.itemID, qty = pc.qty,
				unit = pc.quote and math.floor(pc.quote / pc.qty) or nil })
		end
		GM.AH.pendingConfirm = nil
		GM.Print("purchase complete")
		RefreshUIs()
	elseif event == "AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION" then
		local notification, _, auctionID = ...
		local bid = auctionID and pendingBids[auctionID]
		if bid and BID_PLACED ~= nil and notification == BID_PLACED then
			pendingBids[auctionID] = nil
			GM.Ledger.Record("bid", { itemID = bid.itemID, qty = bid.qty,
				unit = bid.total / bid.qty, cost = bid.total, auctionID = auctionID })
		end
	elseif event == "BIDS_UPDATED" then
		local pb = GM.AH.pendingBuy
		if pb then
			GM.AH.pendingBuy = nil
			GM.Ledger.Record("buy", { itemID = pb.itemID, qty = pb.qty,
				unit = math.floor(pb.total / pb.qty) })
			GM.Print(GM.CC("pos") .. "buyout confirmed|r")
		end
	elseif event == "AUCTION_CANCELED" then
		-- a replicate stream fires this once per listing it replaces —
		-- thousands of lines of churn noise during a scan we asked
		-- for. Suppress while a book build is in flight plus a short
		-- tail so lagging events after Finish() don't leak through.
		if GM.AH.open and not GM.AH.Busy()
			and GetTime() >= (GM.AH.cancelMute or 0) then
			GM.Print(GM.CC("textDim") .. "auction canceled|r")
		end
	elseif event == "UI_ERROR_MESSAGE" then
		-- only surface errors at the AH — combat/gameplay errors like
		-- "target too close" aren't ours to echo
		local msg = select(2, ...) or ...
		if msg and GM.AH.open then
			GM.Print(GM.CC("err") .. tostring(msg) .. "|r")
		end
	elseif event == "CHAT_MSG_SYSTEM" then
		local msg = ...
		if msg then
			-- buyer-found: the message carries only the item name —
			-- mark the owned row SOLD and pull a fresh snapshot so the
			-- delta engine ledgers it. Deformat the client string so
			-- non-enUS clients still match.
			local pat = ERR_AUCTION_SOLD and ("^" ..
				ERR_AUCTION_SOLD:gsub("([%.%(%)%[%]%+%-%?%^%$%*%%])", "%%%1")
					:gsub("%%%%s", "(.+)"):gsub("%%%%d", "(%%d+)") .. "$")
			local nm = (pat and msg:match(pat))
				or msg:match("buyer has been found for your auction of (.+)")
			if nm then
				GM.Inventory.MarkSold((nm:gsub("%s*%.%s*$", "")))
			end
			if GM.AH.open and (msg:find("auction") or msg:find("bid")) then
				GM.Print(GM.CC("textDim") .. tostring(msg) .. "|r")
			end
		end
	elseif event == "AUCTION_HOUSE_POST_ERROR" or event == "AUCTION_MULTISELL_FAILURE" then
		pendingBatchPost = nil
		GM.Print(GM.CC("err") .. "post failed — check the item/stack and try again|r")
		RefreshUIs()
	elseif event == "AUCTION_HOUSE_AUCTION_CREATED" then
		local post = pendingBatchPost
		pendingBatchPost = nil
		if post then
			local step = post.step
			step.posted = (step.posted or 0) + post.qty
			GM.PlanQueue.OnPostConfirmed(step)
		end
		-- the owned-auction reconcile writes the post row — it attributes
		-- posts from ANY ui, not just our executor
		GM.Inventory.QueryOwned()
		GM.Print("auction posted")
	end
end)

local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

-- TSM semantics on Forever: commodity == stackable (maxStack > 1).
-- C_AuctionHouse.GetItemCommodityStatus needs a real ItemLocation, not an
-- Item mixin, so it can't classify an arbitrary itemID.
function GM.AH.IsCommodity(itemID)
	if not (itemID and GetInfo) then return false end
	local _, _, _, _, _, _, _, maxStack = GetInfo(itemID)
	return (maxStack or 1) > 1
end

-- ======== scan clock + query dispatcher ========
-- One authority for WHEN AH endpoint calls leave the client. The
-- server drops query bursts silently — a dropped query delivers an
-- empty collect that reads as "no asks" — so every call (search,
-- replicate, browse) funnels through one paced queue. The clock
-- half is deltaTime-style: QueryAge(kind)/ScanAge(itemID) answer
-- "how long since X" from a single place instead of every module
-- keeping its own GetTime()/time() snapshot.
local QT = {}          -- kind -> GetTime() of last dispatch
local lastDispatch = 0 -- GetTime() of last dispatch, any kind
local queryQ = {}      -- pending { kind, fn } jobs, FIFO
local pumpArmed = false
local throttleSince  -- GetTime() the server-throttle gate first held
local QGAP = 1.5       -- seconds between any two endpoint calls

function GM.AH.QueryAge(kind)
	return QT[kind] and (GetTime() - QT[kind]) or math.huge
end

local function PumpQ()
	pumpArmed = false
	local job = queryQ[1]
	if not job then return end
	-- targeted-search state is single-slot (scanItemID/onScanDone) —
	-- a search job can't run while another scan is still live or it
	-- clobbers its callback mid-flight. A fully-dropped query never
	-- fires an event, so PollResults never runs and scanConsumed
	-- stays nil — the 10s ceiling treats a silent scan as dead
	-- rather than letting it starve the queue
	if job.kind == "search" and GM.AH.scanItemID
		and not GM.AH.scanConsumed
		and GetTime() - (GM.AH.scanItemT or 0) < 10 then
		pumpArmed = true
		GM.Time.After(0.3, PumpQ)
		return
	end
	-- the server reports its own pipe readiness — the fixed gap is a
	-- floor between calls, this is the throttle's actual verdict. The
	-- flag can STICK after a silently-dropped send though — past 10s
	-- of continuous "not ready" the call is more likely to land than
	-- the wait is to end, so let it try (a drop just costs a retry)
	local throttled
	if C_AuctionHouse.IsThrottledMessageSystemReady then
		local ok, ready = pcall(C_AuctionHouse.IsThrottledMessageSystemReady)
		throttled = ok and not ready
	end
	if throttled then
		throttleSince = throttleSince or GetTime()
		if GetTime() - throttleSince < 10 then
			pumpArmed = true
			GM.Time.After(0.3, PumpQ)
			return
		end
	else
		throttleSince = nil
	end
	local wait = QGAP - (GetTime() - lastDispatch)
	if wait > 0 then
		pumpArmed = true
		GM.Time.After(wait, PumpQ)
		return
	end
	table.remove(queryQ, 1)
	QT[job.kind], lastDispatch = GetTime(), GetTime()
	local ok, err = pcall(job.fn)
	if not ok then
		GM.Print(GM.CC("err") .. "queue job failed: "
			.. tostring(err) .. "|r")
	end
	if queryQ[1] then
		pumpArmed = true
		GM.Time.After(QGAP, PumpQ)
	end
end

function GM.AH.Dispatch(kind, fn)
	queryQ[#queryQ + 1] = { kind = kind, fn = fn }
	if not pumpArmed then
		pumpArmed = true
		PumpQ()
	end
end

-- freshness registry — epoch time() so it composes with bookT/
-- bookLotsT (which persist across sessions); the query-side clock
-- stays GetTime() for the sub-second resolution QGAP needs
GM.AH.scanT = {} -- itemID -> time() of last delivered targeted scan
GM.AH.scanN = {} -- itemID -> rows that scan delivered
local BOOK_ASK_TTL = 900

function GM.AH.ScanAge(itemID)
	local t = itemID and GM.AH.scanT[itemID]
	return t and (time() - t) or math.huge
end

-- one answer to "where do I read this item's ask picture" — the
-- freshest of targeted scan vs book lots; past the ~15m throttle
-- horizon it's the emitted row's job (ItemEntry owns that tier)
function GM.AH.FreshSource(itemID)
	local s = GM.AH.ScanAge(itemID)
	local l = GM.AH.bookLotsT and (time() - GM.AH.bookLotsT) or math.huge
	if s <= l then return "scan", s end
	if l <= BOOK_ASK_TTL then return "book", l end
	return "emit", math.huge
end

function GM.AH.BookSnapshotFresh(t)
	return t and t > 0 and t == GM.AH.bookT
		and GM.Time.Since(t) <= BOOK_ASK_TTL
end

-- === Scans (read-only; safe to call from UI, no protection on queries) ===

function GM.AH.ScanItem(itemID, itemName, done, key)
	if not C_AuctionHouse then return done({}) end
	-- state setup rides INSIDE the job — a queued scan must not
	-- clobber the single-slot scanItemID/onScanDone of one still
	-- in flight (the pump already holds it back, this is belt)
	GM.AH.Dispatch("search", function()
		-- Forever's SendSearchQuery only accepts an ItemKey — no bare
		-- itemID path; stackables are searched the same way. Browse
		-- rows carry the exact key (itemID+suffix) — pass it through
		-- so suffixed variants ("of the Bear") resolve their own
		-- listings instead of querying the suffix-0 base item, which
		-- returns none.
		GM.AH.scanItemID = itemID
		GM.AH.scanItemKey = key or C_AuctionHouse.MakeItemKey(itemID, 0, 0, nil)
		GM.AH.scanItemT = GetTime()
		GM.AH.onScanDone = done
		GM.AH.asks = nil
		GM.AH.itemEvtSeen, GM.AH.commEvtSeen, GM.AH.scanConsumed = nil, nil, nil
		C_AuctionHouse.SendSearchQuery(GM.AH.scanItemKey, EMPTY_SORTS, true)
	end)
end

-- a chat/bag/tooltip link carries the variant in itemString field 8
-- (itemID:enchant:gem1:gem2:gem3:gem4:suffixID) — the only key source
-- when the caller didn't drill in through a browse/search row. A
-- suffix-0 key returns no listings when every posting is a variant,
-- so suffixed links MUST come through here.
function GM.AH.ItemKeyFromLink(link)
	local s = link and link:match("item:([^|h]+)")
	if not s or not (C_AuctionHouse and C_AuctionHouse.MakeItemKey) then
		return nil
	end
	local id, _, _, _, _, _, suffix = strsplit(":", s)
	id, suffix = tonumber(id), tonumber(suffix)
	if id and suffix and suffix ~= 0 then
		-- the itemString carries no itemLevel, but Forever keys do
		-- (owndump: Banded Girdle of Spirit = lvl 31) — a level-0 key
		-- can miss a strict server-side match where the real key hits
		local ilvl = GM.ItemILevel and GM.ItemILevel(id) or 0
		return C_AuctionHouse.MakeItemKey(id, ilvl or 0, suffix, nil)
	end
end

-- Forever's owned-row links can carry the display name but a bare
-- itemString — pasting one renders the base item. Splice the
-- itemKey's suffix into itemString field 7 (after "item"): links
-- that already carry it pass through unchanged
function GM.AH.LinkWithKey(link, key, name)
	if name and link then
		-- the bracket text is what a paste renders — a caller that
		-- resolved the variant name elsewhere (owned rows carry it
		-- outside the link) can correct a base-name bracket
		link = link:gsub("%[.-%]|h", "[" .. name .. "]|h", 1)
	end
	if not (link and type(key) == "table"
			and (key.itemSuffix or 0) ~= 0) then
		return link
	end
	local s = link:match("item:([^|h]+)")
	if not s then return link end
	if tonumber(select(7, strsplit(":", s)) or 0) ~= 0 then
		return link -- already carries a suffix
	end
	local f = { strsplit(":", s) }
	for i = 2, 6 do f[i] = f[i] or "0" end
	f[7] = key.itemSuffix
	return link:gsub("item:[^|h]+",
		"item:" .. table.concat(f, ":"), 1)
end

-- variant book key: a suffixed item gets a composite
-- "v<id>:<sfx>:<lvl>" string so its market stops conflating into
-- the base item's mb/mbx/sup/n (another variant's cheap ask
-- produced false undercuts). Base and commodity items keep the
-- plain numeric id — string keys never collide with them and the
-- SV/brain merge passes both through transparently
function GM.AH.BookKey(itemID, key)
	if key and (key.itemSuffix or 0) ~= 0 then
		return "v" .. key.itemID .. ":" .. key.itemSuffix
			.. ":" .. (key.itemLevel or 0)
	end
	return itemID
end

-- bookKey -> base itemID, for consumers that need item-level data
-- (names, ilvls, recipes) regardless of which variant priced it
function GM.AH.BookID(bookKey)
	return tonumber(tostring(bookKey):match("^v?(%d+)"))
end

-- Time-left arrives in two shapes on Forever: real seconds on
-- item-search results (timeLeftSeconds) and a 0–3 bucket enum on
-- replicate rows (Short/Medium/Long/VeryLong — the same field
-- GetReplicateItemTimeLeft echoes). Small whole numbers are buckets;
-- map them to representative seconds so every consumer formats
-- seconds only. Anything past the 48h duration cap is a misread
-- field, not a time — nil it rather than show nonsense.
local TL_BUCKETS = { 1800, 7200, 43200, 172800, 172800 }
local function NormTl(v)
	if type(v) == "number" then
		if v >= 0 and v <= 4 and v % 1 == 0 then
			return TL_BUCKETS[v + 1] -- 30m / 2h / 12h / 48h
		end
		return v > 0 and v <= 172800 and v or nil
	end
	if type(v) == "table" then
		return NormTl(v.seconds or v.timeLeftSeconds or v.timeLeft)
	end
end

-- expiry estimation: the bucket enum is coarse, but a listing that
-- CROSSES a bucket boundary between scans pins its expiry exactly
-- (flipping to Long = 12h left at that moment); each later crossing
-- refines the countdown. Until a transition lands, a bucket midpoint
-- stands in — the UI marks estimated times with '~'.
-- key -> { lastB, seen, exp, est } — absolute GetTime expiry guesses
local TL_MID = { 900, 4500, 25200, 108000 } -- 15m / 75m / 7h / 30h
GM.AH.tlEst = GM.AH.tlEst or {}

function GM.AH.CollectCommodityAsks(itemID)
	local asks = {}
	for i = 1, C_AuctionHouse.GetNumCommoditySearchResults(itemID) do
		local r = C_AuctionHouse.GetCommoditySearchResultInfo(itemID, i)
		if r and r.unitPrice and r.quantity and r.quantity > 0 then
			-- commodity rows carry no seller names on Forever
			-- (owners table is empty) — totalNumberOfOwners is the
			-- only seller signal the API gives back
			tinsert(asks, { qty = r.quantity, unit = r.unitPrice,
				nOwners = r.totalNumberOfOwners,
				own = (r.containsOwnerItem or r.isOwned) or nil })
		end
	end
	local apiOwn, cand, merged =
		GM.AH.MergeOwnAsks(asks, GM.AH.scanItemKey)
	table.sort(asks, function(a, b) return a.unit < b.unit end)
	-- flag rows before delivery — solver/sniper consumers price off
	-- bait/step marks; unflagged rows feed the drag. Variant scans
	-- mint marks under their own bookKey — the suffix-0 gate died
	-- with per-variant marks (the itemID-wide mark stays intact)
	if GM.Intel and GM.Intel.AnalyzeItem then
		GM.Intel.AnalyzeItem(itemID, asks, time(), GM.AH.scanItemKey)
	end
	GM.AH.asks = asks
	GM.AH.scanConsumed = true
	-- diagnostic trail: ahdump surfaces why a scan delivered what it
	-- did (throttle drop reads as both counts zero + no events)
	GM.AH.lastScanDiag = { id = itemID, n = #asks, src = "comm",
		itemEvt = GM.AH.itemEvtSeen or false,
		commEvt = GM.AH.commEvtSeen or false, t = time(),
		-- own-merge trail: apiOwn rows flagged by the API, cand
		-- owned-cache lots matching the scan, merged appended
		apiOwn = apiOwn, ownCand = cand, ownMerged = merged }
	GM.AH.scanT[itemID], GM.AH.scanN[itemID] = time(), #asks
	if GM.AH.onScanDone then GM.AH.onScanDone(asks) end
end

function GM.AH.CollectItemAsks()
	local key = GM.AH.scanItemKey
	local asks = {}
	local me, meGUID = (GM.OwnName and GM.OwnName())
		or UnitName("player"),
		UnitGUID and UnitGUID("player")
	for i = 1, C_AuctionHouse.GetNumItemSearchResults(key) do
		local r = C_AuctionHouse.GetItemSearchResultInfo(key, i)
		if r and r.auctionID then
			local buyout = r.buyoutAmount or r.buyout
			local hasBuyout = buyout and buyout > 0
			local price = hasBuyout and buyout or r.minBid or r.minPrice
			local qty = r.quantity or r.totalQuantity or 1
			if price and qty > 0 then
				-- owners[] uses sentinels on Forever: "player" = our own
				-- listing, "" = redacted — TSM's wrapper translates the
				-- same way (player→UnitName, ""→"?")
				local seller = (r.owners and r.owners[1])
					or r.owner or r.ownerName or r.ownerFullName
					or r.seller or r.sellerName or r.posterName
				-- same leaked-constant guard as the replicate path —
				-- player names never carry underscores
				if type(seller) == "string" and seller:find("_") then
					seller = nil
				end
				local ownSeller = seller == "player"
				if ownSeller then seller = me
				elseif seller == "" then seller = "?" end
				-- Forever returns buyoutAmount PER ITEM, not the lot
				-- total (verified: qty=147 buyout=200 = 2s/bag lot 2g94s).
				-- unit is the price directly; total is the lot cost.
				tinsert(asks, { id = r.auctionID, qty = qty, unit = price, total = price * qty,
					bid = r.bidAmount, minBid = r.minBid,
					bidOnly = not hasBuyout or nil,
					-- timeLeftSeconds arrives 0 (unpopulated) on this
					-- client — 0 is truthy in Lua, so without the >0
					-- guard it shadows the real bucket/estimate with
					-- a fake "expires now" everywhere downstream
					tl = (r.timeLeftSeconds and r.timeLeftSeconds > 0
						and r.timeLeftSeconds) or NormTl(r.timeLeft),
					own = (r.containsOwnerItem or r.isOwned or ownSeller) or nil,
					highBidder = (meGUID and r.bidder == meGUID) or nil,
					nOwners = r.totalNumberOfOwners,
					seller = seller })
			end
		end
	end
	local apiOwn, cand, merged = GM.AH.MergeOwnAsks(asks, key)
	table.sort(asks, function(a, b) return a.unit < b.unit end)
	if GM.Intel and GM.Intel.AnalyzeItem then
		GM.Intel.AnalyzeItem(GM.AH.scanItemID, asks, time(),
			GM.AH.scanItemKey)
	end
	GM.AH.asks = asks
	GM.AH.scanConsumed = true
	GM.AH.lastScanDiag = { id = GM.AH.scanItemID, n = #asks, src = "item",
		itemEvt = GM.AH.itemEvtSeen or false,
		commEvt = GM.AH.commEvtSeen or false, t = time(),
		apiOwn = apiOwn, ownCand = cand, ownMerged = merged }
	if GM.AH.scanItemID then
		GM.AH.scanT[GM.AH.scanItemID], GM.AH.scanN[GM.AH.scanItemID] =
			time(), #asks
	end
	if GM.AH.onScanDone then GM.AH.onScanDone(asks) end
end

-- Forever's item search can omit our own listings — merge them back
-- from the owned snapshot (deduped by auctionID, no-op when the API
-- already returns them). Without this a sole-variant poster sees an
-- empty ladder and the solver reports "no asks listed" with their
-- own auction up. suffix match is exact: a variant scan must not
-- pull own listings of a different "of X".
function GM.AH.MergeOwnAsks(asks, key)
	if not (key and key.itemID and GM.Inventory
		and GM.Inventory.auctions) then return end
	local suffix = key.itemSuffix or 0
	-- house-scoped: the owned cache can still hold the OTHER market's
	-- listings (enum only refreshed when its house was last open) —
	-- merging those would plan a cancel+relist of auctions this book
	-- doesn't contain. Untagged rows are unprovenanced — skip them
	local openHouse = GM.AH.neutralHouse and "neutral" or "faction"
	-- pre-pass: the owned enum knows our auctionIDs even when the
	-- query never flagged them (search results on this client carry
	-- no owner fields — own posts land as plain asks). Flag the ask
	-- row own — just deduping the cache copy leaves it unflagged
	-- and the solver plans a buy of our own listing
	local ownSet, owned = {}, {}
	for _, a in pairs(GM.Inventory.auctions) do
		local k = a.itemKey
		if a.house == openHouse and a.itemID == key.itemID and a.buyout
			and (k and (k.itemSuffix or 0) or 0) == suffix then
			owned[#owned + 1] = a
			if a.aid then ownSet[a.aid] = true end
			for _, aid in ipairs(a.keys or {}) do ownSet[aid] = true end
		end
	end
	local have, priced, apiOwn = {}, {}, 0
	for _, a in ipairs(asks) do
		if a.id then
			if ownSet[a.id] then a.own = true end
			have[a.id] = true
		end
		-- an API-flagged own row already occupies its price/qty
		-- slot — the owned cache's matching lot must not duplicate
		-- it. The old any-own early return skipped the REST of our
		-- listings whenever one row was flagged, so a client that
		-- flags only the containing tier leaked our other lots in
		-- as foreign asks — the buy-your-own-listing plan
		if a.own then
			apiOwn = apiOwn + 1
			if a.qty and a.unit then
				priced[(a.qty or 1) .. ":" .. a.unit] = true
			end
		end
	end
	local cand, merged = 0, 0
	for _, a in ipairs(owned) do
		cand = cand + 1
		if not (a.aid and have[a.aid])
				and not priced[(a.qty or 1) .. ":" .. a.buyout] then
				-- identical listings fold into one cache entry with n
				-- count + a keys list — emit a row per lot so each
				-- keeps its own cancel target
				for j = 1, math.max(1, a.n or 1) do
					merged = merged + 1
					tinsert(asks, {
						id = (a.keys and a.keys[j]) or a.aid,
						qty = a.qty or 1,
						unit = a.buyout,
						total = a.buyout * (a.qty or 1),
						own = true, seller = (GM.OwnName
							and GM.OwnName()) or UnitName("player"),
						link = a.itemLink })
				end
		end
	end
	return apiOwn, cand, merged
end
-- book[itemID] = { mb = cheapest unit incl. ours, mbx = cheapest unit
-- excluding ours, sup = units listed, n = auctions }. Subscribers get
-- the raw per-listing rows too (sniper diffs those).

GM.AH.book = nil
GM.AH.bookT = 0
GM.AH.bookSubs = {}
GM.AH.bookLots = nil -- iid:qty:unit lot fingerprints (others' listings)

-- Yieldable version of Lua 5.1's median-of-three sort. Keep its
-- partition order: equal-weight records can straddle Mesh's wire cap.
function GM.AH.SortBookRows(rows, less, checkpoint, limit)
	if not checkpoint or #rows <= 128 then
		table.sort(rows, less)
		return
	end
	local function Sort(lo, hi)
		while lo < hi and (not limit or lo <= limit) do
			checkpoint()
			if less(rows[hi], rows[lo]) then
				rows[lo], rows[hi] = rows[hi], rows[lo]
			end
			if hi - lo == 1 then return end
			local mid = math.floor((lo + hi) / 2)
			if less(rows[mid], rows[lo]) then
				rows[mid], rows[lo] = rows[lo], rows[mid]
			elseif less(rows[hi], rows[mid]) then
				rows[mid], rows[hi] = rows[hi], rows[mid]
			end
			if hi - lo == 2 then return end
			local pivot = rows[mid]
			rows[mid], rows[hi - 1] = rows[hi - 1], pivot
			local i, j = lo, hi - 1
			while true do
				repeat i = i + 1; checkpoint() until not less(rows[i], pivot)
				repeat j = j - 1; checkpoint() until not less(pivot, rows[j])
				if j < i then break end
				rows[i], rows[j] = rows[j], rows[i]
			end
			rows[hi - 1], rows[i] = rows[i], pivot
			if i - lo < hi - i then
				Sort(lo, i - 1)
				lo = i + 1
			else
				Sort(i + 1, hi)
				hi = i - 1
			end
		end
	end
	Sort(1, #rows)
end

local function FinishBook(stages, canStart)
	local job = {}
	local index, worker, deadline, checks = 1, nil, 0, 0
	local function Checkpoint()
		checks = checks + 1
		if checks == 32 then
			checks = 0
			if Now() >= deadline then coroutine.yield() end
		end
	end
	function job.slice()
		if activeFinish ~= job then return end
		if canStart and not canStart() then
			index = #stages + 1
		else
			canStart = nil
			deadline = Now() + 8
			repeat
				worker = worker or coroutine.create(stages[index])
				local ok = coroutine.resume(worker, Checkpoint, job)
				if activeFinish ~= job then return end
				-- Each stage used to be a protected callback; keep a
				-- failing subscriber from swallowing the rest.
				if ok and coroutine.status(worker) ~= "dead" then break end
				worker, index = nil, index + 1
			until not stages[index] or Now() >= deadline
		end
		if stages[index] then
			GM.Time.After(0, job.slice)
		else
			activeFinish, queuedFinish = queuedFinish, nil
			if activeFinish then GM.Time.After(0, activeFinish.slice) end
		end
	end
	if activeFinish and activeFinish.committed then
		queuedFinish = job
	else
		activeFinish = job
		GM.Time.After(0, job.slice)
	end
end

local function PublishBook(job, book, scanT, kind)
	job.committed = true
	GM.AH.book, GM.AH.bookT, GM.AH.bookKind = book, scanT, kind
	if GM.Intel then GM.Intel.marks = {} end
end

local function AppendBookSubscribers(stages, rows, book)
	for _, cb in ipairs(GM.AH.bookSubs) do
		stages[#stages + 1] = function(checkpoint)
			cb(rows, book, checkpoint)
		end
	end
end

-- rebuild a display ladder from the persisted book's lot
-- fingerprints when a targeted scan delivers empty — the replicate
-- endpoint and SendSearchQuery fail independently, so a fresh book
-- is often right where the item query got throttled to death.
-- Lots older than the server's own ~15m replicate throttle don't
-- count: a genuinely cleared market should show empty, not ghosts.
-- Rows carry no seller/auctionID — fromBook marks them so
-- consumers can downgrade buy/intel
function GM.AH.BookAsks(bookKey)
	if not (bookKey and GM.AH.bookLots and GM.AH.bookLotsT) then return end
	if time() - GM.AH.bookLotsT > BOOK_ASK_TTL then return end
	local asks = {}
	-- variant fps are "v<id>:<sfx>:<lvl>:qty:unit:tlb" — matching by
	-- prefix and splitting the remainder keeps both key shapes right
	local prefix = bookKey .. ":"
	for fp, n in pairs(GM.AH.bookLots) do
		if fp:sub(1, #prefix) == prefix then
			local qty, unit, tlb = strsplit(":", fp:sub(#prefix + 1))
			qty, unit = tonumber(qty), tonumber(unit)
			if qty and unit then
				for _ = 1, n do
					tinsert(asks, { qty = qty, unit = unit,
						tl = NormTl(tonumber(tlb)),
						fromBook = true })
				end
			end
		end
	end
	if #asks == 0 then return end
	table.sort(asks, function(a, b) return a.unit < b.unit end)
	return asks
end

-- ============ shop browse driver ============
-- One name/class browse query in flight at a time — the SHOP pane's
-- search and class-tree clicks, plus the shopping scan's hit rows.
-- SendBrowseQuery is silently DROPPED when the throttled message
-- pipe is busy (a book scan, TSM, rapid re-search): park on
-- IsThrottledMessageSystemReady, resend on SYSTEM_READY/DROPPED, a
-- per-send watchdog clears hopeless queries. Views read ShopState()
-- and repaint on shopSubs — they never touch the query array.
GM.AH.shop = GM.AH.shop or {}
GM.AH.shopSubs = GM.AH.shopSubs or {}

local function NotifyShop()
	for _, cb in ipairs(GM.AH.shopSubs) do pcall(cb) end
end

local SEARCH_SORTS = Enum and Enum.AuctionHouseSortOrder and {
	{ sortOrder = Enum.AuctionHouseSortOrder.Price, reverseSort = false },
	{ sortOrder = Enum.AuctionHouseSortOrder.Name, reverseSort = false },
} or nil

-- punctuation-blind matching for typed searches. The server does raw
-- substring matching, so a query can't forgive punctuation it didn't
-- ask for ("craftsmans writ" ⊄ "Craftsman's Writ") — or punctuation it
-- mis-typed ("craftman's" ⊄ "craftsman's"). A dead query resends on
-- its shortest word span for recall (ShopDelivered) and rows re-filter
-- here: normalized substring first, then a subsequence pass so a
-- dropped letter can't sink a real hit either.
local function NormText(s)
	return (s:lower():gsub("[%p%s]+", ""))
end
local function Subseq(q, s)
	local i = 1
	for j = 1, #s do
		if s:sub(j, j) == q:sub(i, i) then
			i = i + 1
			if i > #q then return true end
		end
	end
end
function GM.AH.NameMatch(name, qnorm)
	if not qnorm then return true end
	if not name then return true end -- unresolved — the recall span vouches
	local n = NormText(name)
	return n:find(qnorm, 1, true) ~= nil or Subseq(qnorm, n) or false
end

function GM.AH.ShopPump()
	local p = GM.AH.shop.pending
	if not p then return end
	if (p.sends or 0) >= 5 then
		GM.AH.shop.pending = nil
		GM.AH.shop.status = "server is busy — try again"
		NotifyShop()
		return
	end
	local throttled
	if C_AuctionHouse.IsThrottledMessageSystemReady then
		local ok, ready = pcall(C_AuctionHouse.IsThrottledMessageSystemReady)
		throttled = ok and not ready
	end
	if throttled then
		-- same stuck-flag guard as the pump gate — re-arm so the
		-- search isn't a dead end, and stop trusting the flag past
		-- 10s (the send is likelier to land than the wait is to end)
		p.throttleT = p.throttleT or GetTime()
		GM.AH.shop.status = "waiting for the server…"
		NotifyShop()
		if GetTime() - p.throttleT < 10 then
			GM.Time.After(0.3, GM.AH.ShopPump)
			return
		end
	else
		p.throttleT = nil
	end
	p.sends = (p.sends or 0) + 1
	p.gen = (p.gen or 0) + 1
	local gen = p.gen
	GM.AH.shop.status = "searching…"
	-- the send rides the shared query queue — it can't land inside
	-- a burst with the book/market scans and get dropped
	GM.AH.Dispatch("browse", function()
		local ok, err = pcall(C_AuctionHouse.SendBrowseQuery, {
			searchString = p.str, sorts = SEARCH_SORTS,
			filters = {}, itemClassFilters = p.classFilters or {},
		})
		if not ok then
			GM.AH.shop.pending = nil
			GM.AH.shop.status = "query error: " .. tostring(err)
		else
			GM.AH.shop.status = "waiting for results…"
			GM.Time.After(8, function()
				if GM.AH.shop.pending == p and p.gen == gen then
					GM.AH.shop.pending = nil
					GM.AH.shop.status = "query went unanswered — try again"
					NotifyShop()
				end
			end)
		end
		NotifyShop()
	end)
	NotifyShop()
end

function GM.AH.ShopSearch(str, classFilters, label)
	GM.AH.shop.searchedAt = time()
	GM.AH.shop.label = label
	GM.AH.shop.paging = nil
	GM.AH.shop.match = nil
	-- dead-query fallback: if the literal send finds nothing, resend on
	-- the query's shortest word span (still a real substring of the
	-- target when punctuation or a typo splits the full string) and
	-- let NameMatch pick the hits out — see ShopDelivered
	local span
	for w in (str or ""):gmatch("[%w]+") do
		if #w >= 3 and (not span or #w < #span) then span = w end
	end
	GM.AH.shop.pending = { str = str, classFilters = classFilters,
		fallback = span and { span = span, match = NormText(str) } }
	GM.AH.ShopPump()
end

-- a finished shopping scan posts its hits to the results pane —
-- same precedence rules as browse results: a newer name search or
-- book scan wins
function GM.AH.PostShopRows(rows)
	GM.AH.shop.rows = rows
	GM.AH.shop.rowsT = time()
	GM.AH.shop.label = "shopping scan"
	NotifyShop()
end

-- result events: UPDATED = OUR query answered (paging begins),
-- ADDED pulls the next page like the native UI does — gated on
-- !Busy so a book build's own pagination isn't double-driven
function GM.AH.ShopDelivered()
	local p = GM.AH.shop.pending
	if not p then return end
	local n = C_AuctionHouse.GetBrowseResults
		and #C_AuctionHouse.GetBrowseResults() or 0
	if n == 0 and p.fallback then
		-- literal substring found nothing — resend broad and let the
		-- view's punctuation-blind match pick the real hits out
		GM.AH.shop.match = p.fallback.match
		GM.AH.shop.pending = { str = p.fallback.span,
			classFilters = p.classFilters }
		GM.AH.ShopPump()
		return
	end
	GM.AH.shop.pending = nil
	GM.AH.shop.paging = true
	GM.AH.shop.status = nil
	NotifyShop()
end

function GM.AH.ShopMore()
	if not GM.AH.shop.paging or GM.AH.Busy() then return end
	if C_AuctionHouse.HasFullBrowseResults
		and C_AuctionHouse.HasFullBrowseResults() then
		GM.AH.shop.paging = nil
	else
		GM.AH.Dispatch("browse", function()
			if not GM.AH.shop.paging
				or GM.AH.wantBook or GM.AH.collecting or GM.AH.browse then
				return
			end
			if C_AuctionHouse.HasFullBrowseResults
				and C_AuctionHouse.HasFullBrowseResults() then
				GM.AH.shop.paging = nil
				return
			end
			pcall(C_AuctionHouse.RequestMoreBrowseResults)
		end)
	end
end

-- a dropped query never produces a results event — resend once the
-- pipe reports ready
function GM.AH.ShopRetry()
	if GM.AH.shop.pending then GM.AH.ShopPump() end
end

-- the pane's whole query lifecycle in one read. kind:
--   "busy"    a book pass owns the array — show the scan line
--   "shop"    posted shopping-scan rows outrank everything stale
--   "none"    no query outstanding — pane empty-state
--   "stale"   a book scan clobbered our results — search again
--   "results" raw aggregate rows are ours to paint (cap applies)
local RESULT_CAP = 2000
function GM.AH.ShopState()
	local s = GM.AH.shop
	if GM.AH.wantBook or GM.AH.collecting or GM.AH.browse then
		return { kind = "busy" }
	end
	if s.rows then
		if (s.searchedAt or 0) > s.rowsT
			or (GM.AH.bookT or 0) > s.rowsT then
			s.rows = nil
		else
			return { kind = "shop", rows = s.rows }
		end
	end
	if not s.searchedAt then
		return { kind = "none", status = s.status }
	end
	if (GM.AH.bookT or 0) > s.searchedAt then
		s.searchedAt = nil
		return { kind = "stale",
			status = "results cleared by a book scan — search again" }
	end
	local rs = C_AuctionHouse and C_AuctionHouse.GetBrowseResults
		and C_AuctionHouse.GetBrowseResults() or {}
	return { kind = "results", rows = rs, cap = RESULT_CAP,
		truncated = #rs > RESULT_CAP, status = s.status,
		match = s.match }
end

-- The aggregate book persists in SavedVariables across sessions so a
-- login doesn't force a fresh full scan. Per-auction rows are
-- session-only — the sniper diff wants live listings anyway.
-- math.huge (the "no non-own listing" sentinel) can't survive
-- serialization, so it round-trips through -1.
local function BookItems(book, checkpoint, keys)
	local items, count = {}, 0
	for id, e in pairs(book) do
		items[id] = { mb = e.mb,
			mbx = e.mbx == math.huge and -1 or e.mbx,
			mbx2 = e.mbx2 == math.huge and -1 or e.mbx2,
			sup = e.sup, n = e.n }
		count = count + 1
		if keys then keys[count] = id end
		if checkpoint then checkpoint() end
	end
	return items, count
end

function GM.AH.SaveBook(items)
	if not (GM.db and GM.AH.book) then return end
	items = items or BookItems(GM.AH.book)
	-- books are keyed by realm-faction scope — a char on another
	-- realm must not clobber this realm's AH picture
	GM.db.books = GM.db.books or {}
	local scope = GM.Scope()
	GM.db.books[scope] = { t = GM.AH.bookT,
		kind = GM.AH.bookKind, scope = scope, items = items,
		lots = GM.AH.bookLots, lotsT = GM.AH.bookLotsT }
	-- migrate legacy flat book once, then drop it
	GM.db.book = nil
end

-- Stored-book heal for the lot-total reader bug: pre-fix scans
-- recorded whole-lot prices as per-unit, so every stacked lot wrote
-- an inflated mb/mbx into items and an inflated unit into lots
-- fingerprints. A book predating the fix (s.t < BOOK_HEAL_T) proves
-- its own poisoned rows — any iid whose lots map carries a qty>1
-- fingerprint was stacked, so its price fields are lot totals, not
-- unit prices. Those rows + fps drop; qty-1-only rows (recorded
-- correctly) and post-fix books stay. Idempotent: the dropped rows
-- can only return via a new scan, which also rewrites s.t.
local BOOK_HEAL_T = 1797303600 -- 2026-12-14 ~21:40 — the fix's ship time

local function healBookRows(s)
	if not (s and s.items) or (s.t or 0) >= BOOK_HEAL_T then return end
	local lots = s.lots
	if not lots then return end
	local kill = {}
	for fp in pairs(lots) do
		local a, b, c, d = strsplit(":", fp)
		local qty, key
		if fp:sub(1, 1) == "v" then
			qty, key = tonumber(d), a .. ":" .. b .. ":" .. c
		else
			qty, key = tonumber(b), a
		end
		if qty and qty > 1 then kill[key] = true end
	end
	if not next(kill) then return end
	local n = 0
	for key in pairs(kill) do
		local nk = tonumber(key)
		if s.items[key] then s.items[key] = nil; n = n + 1
		elseif nk and s.items[nk] then s.items[nk] = nil; n = n + 1 end
	end
	for fp in pairs(lots) do
		local a, b, c = strsplit(":", fp)
		local key = (fp:sub(1, 1) == "v") and (a .. ":" .. b .. ":" .. c) or a
		if kill[key] then lots[fp] = nil end
	end
	if n > 0 and GM.Print then
		GM.Print("book healed: " .. n .. " stacked-lot rows dropped"
			.. (s.scope and (" in " .. s.scope) or ""))
	end
end

function GM.AH.RestoreBook()
	if GM.db and GM.db.books then
		-- anonymous-realm orphans (the dark-API window wrote
		-- "-Alliance" books) fold into the canonical scope —
		-- newest whole book wins so no fresh scan is lost
		GM.CanonicalizeScopes(GM.db.books, function(a, b)
			return ((a and a.t or 0) >= (b and b.t or 0)) and a or b
		end)
		for _, s in pairs(GM.db.books) do healBookRows(s) end
	end
	if GM.db and GM.db.book then healBookRows(GM.db.book) end
	local s = GM.db and (
		(GM.db.books and GM.db.books[GM.Scope()])
		or GM.db.book) -- legacy flat book: no scope = accept once
	if not (s and s.items) then
		-- multi-house: no book for THIS scope means clear, not keep —
		-- else a neutral book survives the walk back to the faction AH.
		-- bookT is a number-or-0 contract (BookAge compares blindly)
		GM.AH.book, GM.AH.bookT, GM.AH.bookKind = nil, 0, nil
		GM.AH.bookLots, GM.AH.bookLotsT = nil, nil
		return
	end
	local book = {}
	for id, e in pairs(s.items) do
		book[GM.ItemKey(id)] = { mb = e.mb,
			mbx = e.mbx == -1 and math.huge or e.mbx,
			mbx2 = e.mbx2 == -1 and math.huge or e.mbx2,
			sup = e.sup, n = e.n }
	end
	GM.AH.book, GM.AH.bookT, GM.AH.bookKind = book, s.t or time(), s.kind
	GM.AH.bookLots, GM.AH.bookLotsT = s.lots, s.lotsT
end

function GM.AH.FullScan()
	if not GM.AH.open then
		GM.Print("open the auction house first")
		return
	end
	if not (C_AuctionHouse and C_AuctionHouse.ReplicateItems) then return end
	-- never stack a second replicate pass on an in-flight collect —
	-- a parallel Poll chain doubles the frame work the loop below does
	if GM.AH.wantBook or GM.AH.collecting then
		-- self-heal: wantBook outlives its poll chain if the queue
		-- stalls or a tick throws — a stale stamp means the chain is
		-- dead, so clear it and let this click retry instead of
		-- reporting "already running" forever
		if not GM.AH.collecting and GM.AH.wantBook
			and GetTime() - (GM.AH.pollT or 0) > 5 then
			GM.AH.wantBook = nil
		elseif GM.AH.browse and not GM.AH.browse.sent
			and GetTime() - (GM.AH.browse.t0 or 0) > 10 then
			-- queued browse never dispatched (queue stall) — its
			-- watchdog arms inside the job so nothing can clear it
			GM.AH.browse = nil
		else
			GM.PlanQueue.ScanStatus(GM.CC("textDim")
				.. "a full scan is already running|r")
			return
		end
	end
	-- ReplicateItems is heavy: this client enforces a script execution
	-- limit AND TSM hook-processes every replicate scan too — 30s floor
	if GM.AH.BookAge() < 30 then
		GM.Print(GM.CC("textDim") .. "full scan ran a moment ago — give it a few seconds|r")
		return
	end
	-- the server throttles ReplicateItems (~15 min after the last
	-- successful replicate collect — calls inside the window come back
	-- silently empty and the book falls back to browse). Warn, don't
	-- block: a stale stamp is possible and a real scan is worth trying.
	local lastOK = GM.db and GM.db.lastReplicateOK or 0
	local ago = time() - lastOK
	if lastOK > 0 and ago < 900 then
		GM.Print(GM.CC("warn") .. format(
			"last full scan was %dm ago — the server usually throttles "
			.. "for ~15m; this may fall back to browse|r", ago / 60))
	end
	CancelFinish()
	local msg = GM.CC("textDim") .. "starting full scan…|r"
	GM.PlanQueue.ScanStatus(msg)
	if GM.Shopping and GM.Shopping.Status then GM.Shopping.Status(msg) end
	local prevT = GM.AH.bookT
	GM.AH.repRetry = 0 -- fresh retry budget per scan
	GM.AH.wantBook = true
	-- this client fires no completion event for replicate scans (neither
	-- REPLICATE_ITEM_LIST_UPDATE nor the legacy name) — poll the buffer
	-- instead: when the row count is nonzero and stable, data has landed
	local polls, lastN, stable = 0, -1, 0
	local eventsSeen = {}
	GM.AH.dbgEvents = eventsSeen
	local function Poll()
		if not GM.AH.wantBook then return end -- collect ran or gave up
		GM.AH.pollT = GetTime()
		polls = polls + 1
		local nOk, n = pcall(C_AuctionHouse.GetNumReplicateItems)
		if not nOk then n = 0 end
		n = n or 0
		if n > 0 then
			if n == lastN then
				stable = stable + 1
				-- this server trickles the buffer in bursts — a flat
				-- second is not "done". 4s stable (~8 polls) before
				-- declaring the stream complete; a premature collect
				-- still self-heals (the buffer keeps filling and the
				-- next click re-collects over it)
				if stable >= 8 then GM.AH.CollectBook(); return end
			else
				lastN, stable = n, 0
				GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
					format("receiving auctions — %d so far…|r", n))
			end
		else
			-- replicate is being silently dropped (server throttle) —
			-- after ~5s fall back to a browse-all book build in parallel
			if polls == 10 and not GM.AH.browse then
				local lastOK = GM.db and GM.db.lastReplicateOK or 0
				local left = lastOK > 0 and 900 - (time() - lastOK) or 0
				GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
					(left > 0 and format("full scan throttled — ~%dm left, browsing instead…|r",
						left / 60 + 1)
					or "full scan unanswered — switching to browse mode…|r"))
				GM.AH.BrowseBook()
			end
			-- debug surface stays in GM.AH.dbgEvents (poll count,
			-- buffer size, fired events) — the status line only needs
			-- to tell the player the server is slow to answer
			GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
				format("waiting for the auction house… (%ds)|r",
					floor(polls / 2)))
		end
		-- give-up while the buffer is EMPTY stays a flat timer (20s);
		-- once data is flowing, stable-count collect handles the end
		-- and the only bail left is a 4m absolute cap on a stream
		-- that never finishes trickling
		if polls < 480 and not (lastN <= 0 and polls >= 40) then
			GM.Time.After(0.5, Poll)
		else
			GM.AH.wantBook = nil
			if GM.AH.bookT == prevT and GM.AH.open and not GM.AH.browse then
				local warn = GM.CC("warn") .. (lastN > 0
					and format("stream paused at %d auctions — "
						.. "click FULL SCAN to resume|r", lastN)
					or "the auction house didn't answer — try again|r")
				GM.PlanQueue.ScanStatus(warn)
				if GM.Shopping and GM.Shopping.Status then GM.Shopping.Status(warn) end
				GM.PlanQueue.Progress(nil)
			end
			GM.View.Refresh("planner")
		end
	end
	-- ReplicateItems goes out on the shared queue — a search/browse
	-- still in flight can't make it arrive inside a burst
	GM.AH.Dispatch("replicate", function()
		local ok, err = pcall(C_AuctionHouse.ReplicateItems)
		if not ok then
			GM.AH.wantBook = nil
			GM.PlanQueue.ScanStatus(GM.CC("warn") .. "full scan failed: " .. tostring(err) .. "|r")
			GM.View.Refresh("planner")
			return
		end
		GM.AH.pollT = GetTime()
		GM.Time.After(0.5, Poll)
	end)
	GM.View.Refresh("planner")
end

function GM.AH.BookAge()
	return (GM.AH.bookT or 0) > 0 and (time() - GM.AH.bookT) or math.huge
end

-- freshest source wins: the live book is the authority only while
-- its snapshot is newer than the backend's upstream data. No DB →
-- the book always wins; no book → never live.
function GM.AH.BookLive()
	-- +2s epsilon: when the emit folded this very book snapshot in
	-- (scope dataAge == book_t), the two ages differ by a tick and a
	-- strict < would let the book beat the emit that already holds it
	return GM.AH.BookAge() + 2 < (GM.DataAge() or math.huge)
end

-- Stored-book age for any scope: the active scope's answer is the
-- live book's; other scopes read GM.db.books[scope].t — the snapshot
-- RestoreBook would load if that house opened. math.huge when the
-- scope has no stored book (a 0-age never wins a freshness race).
function GM.AH.BookAgeFor(scope)
	if not scope or scope == GM.Scope() then
		return GM.AH.BookAge()
	end
	local s = GM.db and GM.db.books and GM.db.books[scope]
	return (s and s.t or 0) > 0 and (time() - s.t) or math.huge
end

-- BookLive generalized per scope: that scope's stored snapshot vs
-- THAT scope's emitted dataAge — never the active scope's clock.
function GM.BookLiveFor(scope)
	if not scope then return false end
	return GM.AH.BookAgeFor(scope) + 2
		< (GM.DataAgeFor(scope) or math.huge)
end

-- a full scan of either kind is in flight — used to disable the button
function GM.AH.Busy()
	-- an in-flight targeted search counts too: its job leaves queryQ
	-- at dispatch but the single-slot scan state stays live until
	-- results land — the 10s ceiling writes off a silent scan so a
	-- dead query can't latch the busy flag forever
	local searching = GM.AH.scanItemID and not GM.AH.scanConsumed
		and GetTime() - (GM.AH.scanItemT or 0) < 10
	return GM.AH.wantBook or GM.AH.collecting or GM.AH.browse
		or (#queryQ > 0 and true) or searching or nil
end

-- cheapest unit excluding our own listings (decisions use this). A
-- bait-flagged drag lot isn't the market — when intel marks the
-- cheapest ask, answer the price behind it instead
-- the id-or-bookKey params below take a BOOK KEY: plain itemID for
-- base items, "v<id>:<sfx>:<lvl>" for variants (GM.AH.BookKey).
-- intel marks key per variant too — I.Mark falls back to the
-- itemID-wide row for ladders that never minted their own
function GM.AH.BookCheapest(bookKey)
	local e = GM.AH.book and GM.AH.book[bookKey]
	if not e or e.mbx == math.huge then return nil end
	local m = GM.Intel and GM.Intel.Mark
		and GM.Intel.Mark(bookKey)
	if m and m.bait and (e.mbx2 or math.huge) < math.huge then
		return e.mbx2
	end
	return e.mbx
end

-- cheapest unit including ours (display)
function GM.AH.BookMin(bookKey)
	local e = GM.AH.book and GM.AH.book[bookKey]
	return e and e.mb
end

function GM.AH.BookSupply(bookKey)
	local e = GM.AH.book and GM.AH.book[bookKey]
	return e and e.sup
end

-- ladder → obs fields for ONE bookKey — the same derivation
-- CollectBook/FinishBrowse run incrementally over a whole scan:
-- mb = lowest ask incl own, mbx/mbx2 = two cheapest non-own units
-- (a flagged bait lot poisons mbx; mbx2 is the price behind the
-- drag), sup = summed quantities, n = lots. Page-scoped ask scans
-- call this so the chips/NUMBERS row stays live between full scans;
-- the key is the caller's — a variant ladder writes its own bookKey
-- row and never touches the itemID-wide one.
function GM.AH.FreshenBook(bookKey, asks)
	if not (bookKey and asks and asks[1]) then return end
	GM.AH.book = GM.AH.book or {}
	local e = { mb = math.huge, mbx = math.huge, mbx2 = math.huge,
		sup = 0, n = #asks }
	for _, a in ipairs(asks) do
		e.sup = e.sup + (a.qty or 1)
		if a.unit then
			if a.unit < e.mb then e.mb = a.unit end
			if not a.own then
				if a.unit < e.mbx then
					e.mbx2, e.mbx = e.mbx, a.unit
				elseif a.unit < e.mbx2 then
					e.mbx2 = a.unit
				end
			end
		end
	end
	GM.AH.book[bookKey] = e
	return e
end

-- a landed buyout shrinks the stored row NOW — between our purchase
-- and the next live scan, the book would keep advertising the lots
-- we just took as live supply (ItemEntry/solver/X-Scan all read it).
-- The cached ladder (GM.AH.asks) still holds the sibling lots, so
-- dropping the bought qty off the front — buys take cheapest first —
-- re-derives the row exactly. A stale ladder (scanItemID moved on)
-- just sheds the supply counts.
function GM.AH.BookBuyout(itemID, qty, key)
	if not (itemID and qty and qty > 0 and GM.AH.book) then return end
	local sameScan = GM.AH.scanItemID == itemID
	-- variant rows live under their own bookKey — prefer the scan's
	-- key (it's this item's ladder), else the plan's; a bare itemID
	-- fallback would decrement the itemID-wide row a variant never
	-- wrote
	local bk = GM.AH.BookKey(itemID,
		(sameScan and GM.AH.scanItemKey) or key)
	local e = bk and GM.AH.book[bk]
	if not e then return end
	local asks = sameScan and GM.AH.asks
	if asks then
		local left, kept = qty, {}
		for _, a in ipairs(asks) do
			if left > 0 then left = left - (a.qty or 1)
			else kept[#kept + 1] = a end
		end
		if kept[1] then
			GM.AH.FreshenBook(bk, kept)
		else
			e.mb, e.mbx, e.mbx2, e.sup, e.n = nil, nil, nil, 0, 0
		end
	else
		e.sup = math.max(0, (e.sup or 0) - qty)
		e.n = math.max(0, (e.n or 0) - 1)
	end
end

local collectGen = 0

-- Diagnostic: dump raw ask/book data so field meanings can be verified
-- against the client's actual API contract. Three sources:
--   item-search asks  — named-field tables (the plan's ask list)
--   replicate rows    — positional tuples (the full-scan book)
--   book aggregate    — what we actually stored
local function DumpReplicate(itemID, maxRows)
	local n = C_AuctionHouse.GetNumReplicateItems and C_AuctionHouse.GetNumReplicateItems() or 0
	GM.Print(format("replicate rows: %d%s", n, itemID and (" — dumping id " .. itemID) or ""))
	local shown = 0
	for i = 0, n - 1 do
		local link = C_AuctionHouse.GetReplicateItemLink(i)
		local id = GM.LinkID(link)
		if not itemID or id == itemID then
			local t = { C_AuctionHouse.GetReplicateItemInfo(i) }
			local o = {}
			for j = 1, math.min(#t, 20) do o[j] = tostring(t[j]) end
			GM.Print(format("row %d · linkid=%s · %s", i, tostring(id),
				link and (link:match("%[(.-)%]") or "?") or "no-link"))
			GM.Print("  fields(" .. #t .. "): " .. table.concat(o, " | "))
			shown = shown + 1
			if shown >= (maxRows or 10) then break end
		end
	end
	if itemID and shown == 0 then
		GM.Print("no matching rows — item not in this snapshot")
	end
	return n
end

function GM.AH.DumpRows(itemID, maxRows)
	maxRows = maxRows or 10
	-- part 1: live item-search asks — the same call the plan consumes.
	-- fire a real query so results are guaranteed fresh, then dump the
	-- raw named-field tables the API hands back.
	if itemID and C_AuctionHouse.MakeItemKey and C_AuctionHouse.GetItemSearchResultInfo
		and C_AuctionHouse.SendSearchQuery then
		local key = C_AuctionHouse.MakeItemKey(itemID, 0, 0, nil)
		local function dumpDone()
			local n = C_AuctionHouse.GetNumItemSearchResults(key) or 0
			GM.Print(format("item-search results: %d", n))
			for i = 1, math.min(n, 2) do
				local r = C_AuctionHouse.GetItemSearchResultInfo(key, i)
				if r then
					local o = {}
					for k, v in pairs(r) do
						if type(v) == "table" then v = "n=" .. #v end
						o[#o + 1] = k .. "=" .. tostring(v)
					end
					table.sort(o)
					GM.Print("  ask[" .. i .. "] " .. table.concat(o, " · "))
				end
			end
			-- compact sweep of every row — the buyout/qty relationship
			-- is what we're verifying (per-item vs lot total)
			for i = 1, n do
				local r = C_AuctionHouse.GetItemSearchResultInfo(key, i)
				if r then
					GM.Print(format("  [%d] qty=%s buyout=%s bid=%s minBid=%s",
						i, tostring(r.quantity), tostring(r.buyoutAmount),
						tostring(r.bidAmount), tostring(r.minBid)))
				end
			end
			GM.AH.onScanDone = nil
			GM.AH.scanItemKey = nil
			GM.AH.scanConsumed = true -- release the dispatch queue
		end
		GM.AH.Dispatch("search", function()
			GM.AH.scanItemID = itemID
			GM.AH.scanItemKey = key
			GM.AH.itemEvtSeen, GM.AH.commEvtSeen, GM.AH.scanConsumed = nil, nil, nil
			GM.AH.onScanDone = dumpDone
			C_AuctionHouse.SendSearchQuery(key, EMPTY_SORTS, true)
		end)
		-- commodity side of the same item — what CollectCommodityAsks
		-- would have consumed if the event fired
		if C_AuctionHouse.GetCommoditySearchResultInfo then
			GM.Time.After(1.5, function()
				local n = C_AuctionHouse.GetNumCommoditySearchResults
					and C_AuctionHouse.GetNumCommoditySearchResults(itemID) or 0
				GM.Print(format("commodity-search results: %d (maxStack check: %s)",
					n, tostring(GM.AH.IsCommodity(itemID))))
				for i = 1, math.min(n, maxRows) do
					local r = C_AuctionHouse.GetCommoditySearchResultInfo(itemID, i)
					if r then
						local o = {}
						for k, v in pairs(r) do
							if type(v) == "table" then v = "n=" .. #v end
							o[#o + 1] = k .. "=" .. tostring(v)
						end
						table.sort(o)
						GM.Print("  cask[" .. i .. "] " .. table.concat(o, " · "))
					end
				end
			end)
		end
	end
	-- part 2: replicate snapshot; if empty, kick ReplicateItems and retry
	if not (C_AuctionHouse and C_AuctionHouse.GetReplicateItemInfo) then
		GM.Print("replicate API unavailable")
	else
		local n = C_AuctionHouse.GetNumReplicateItems() or 0
		if n == 0 and GM.AH.open and C_AuctionHouse.ReplicateItems then
			GM.Print("snapshot empty — queueing ReplicateItems, retrying in 4s…")
			GM.AH.Dispatch("replicate", function()
				if not GM.AH.open then return end
				pcall(C_AuctionHouse.ReplicateItems)
				GM.Time.After(4, function() DumpReplicate(itemID, maxRows) end)
			end)
		else
			DumpReplicate(itemID, maxRows)
		end
	end
	-- part 3: what we actually stored
	if itemID and GM.AH.book and GM.AH.book[itemID] then
		local e = GM.AH.book[itemID]
		GM.Print(format("book[%d]: mb=%s mbx=%s sup=%d n=%d", itemID,
			GM.Money(e.mb), e.mbx == math.huge and "—" or GM.Money(e.mbx), e.sup, e.n))
	end
	-- part 4: how the last targeted scan actually delivered — a
	-- dropped/throttled query reads as n=0 with both events false
	local d = GM.AH.lastScanDiag
	if d then
		GM.Print(format("last scan: id=%s n=%d src=%s itemEvt=%s commEvt=%s · %ds ago",
			tostring(d.id), d.n, d.src, tostring(d.itemEvt),
			tostring(d.commEvt), time() - d.t))
		if d.apiOwn or d.ownCand or d.ownMerged then
			GM.Print(format("own merge: apiFlagged=%s cacheCand=%s merged=%s",
				tostring(d.apiOwn), tostring(d.ownCand),
				tostring(d.ownMerged)))
		end
	end
	if itemID and GM.AH.bookLots and GM.AH.bookLotsT then
		local n = 0
		-- base lots prefix "id:"; variant lots "vid:sfx:lvl:" —
		-- the item's id still leads the key body
		local prefix, vprefix = itemID .. ":", "v" .. itemID .. ":"
		for fp in pairs(GM.AH.bookLots) do
			if fp:sub(1, #prefix) == prefix
				or fp:sub(1, #vprefix) == vprefix then n = n + 1 end
		end
		GM.Print(format("bookLots[%d]: %d fingerprints · %ds old",
			itemID, n, time() - GM.AH.bookLotsT))
	end
end

function GM.AH.CollectBook()
	if not (C_AuctionHouse and C_AuctionHouse.GetNumReplicateItems) then return end
	local n = C_AuctionHouse.GetNumReplicateItems() or 0
	if n == 0 then return end
	-- same snapshot size as the book we just built — a duplicate update,
	-- not new data
	if n == GM.AH.lastBookN and GM.AH.BookAge() < 30 then return end
	GM.AH.collecting = true
	GM.AH.browse = nil -- replicate data wins over an in-flight browse build
	CancelFinish()
	collectGen = collectGen + 1
	local gen = collectGen
	-- own-listing keys so "cheapest" never counts ourselves
	local ownSet = {}
	for _, a in pairs(GM.Inventory.auctions or {}) do
		if a.itemID and a.qty and a.buyout then
			-- variant-keyed like the book: an own listing only
			-- excludes from its own variant's mb/mbx. The replicate
			-- key carries the LOT total — the owned enum's buyout is
			-- per-item, so multiply through qty to land in the same
			-- keyspace (was per-item, never matched for stackSize>1)
			ownSet[GM.AH.BookKey(a.itemID, a.itemKey) .. ":"
				.. a.qty .. ":" .. (a.buyout * a.qty)] = true
		end
	end
	local rows, book, lots = {}, {}, {}
	local i = 1 -- replicate indices are 1..n; 0-based iteration
	-- pcall-swallows row 0 and silently drops the LAST row
	local lastReport = 0
	local buyIdx -- field position of buyoutPrice; detected once below
	local function Finish()
		GM.AH.collecting = nil
		GM.AH.wantBook = nil
		-- a collect that comes back materially SMALLER than the book it
		-- replaces is a dropped-stream signature, not the market
		-- shrinking — the server trickles the buffer and the stable
		-- window can fire inside a pause. Give the buffer one beat:
		-- if rows kept landing, re-collect the fuller snapshot; if
		-- flat, publish the partial anyway (the emit's coverage fill
		-- regresses the holes from history — a stale estimate beats a
		-- blank market)
		local prevN = 0
		for _ in pairs(GM.AH.book or {}) do prevN = prevN + 1 end
		local newN = 0
		for _ in pairs(book) do newN = newN + 1 end
		if newN < prevN * 0.6 and prevN >= 100
			and (GM.AH.repRetry or 0) < 1 then
			GM.AH.repRetry = 1
			GM.AH.collecting = true -- keep FullScan's "already running" guard
			GM.PlanQueue.ScanStatus(GM.CC("warn") .. format(
				"scan looks partial — %d items vs %d, re-checking…|r",
				newN, prevN))
			GM.Time.After(8, function()
				GM.AH.collecting = nil
				local nOk, nNow = pcall(C_AuctionHouse.GetNumReplicateItems)
				nNow = (nOk and nNow) or 0
				if GM.AH.open and nNow > n then
					GM.AH.CollectBook()
				elseif GM.AH.open then
					Finish() -- stream really ended — publish the partial
				end
			end)
			return
		end
		GM.AH.repRetry = 0
		local scanT = time()
		local prevBook, prevLots, prevT, items
		local keys = GM.Mesh and GM.Mesh.OnBook and {}
		local stages = { function(checkpoint, job)
			local count
			items, count = BookItems(book, checkpoint, keys)
			for k, e in pairs(GM.AH.tlEst) do
				if (e.seen or 0) < gen then GM.AH.tlEst[k] = nil end
				checkpoint()
			end
			GM.AH.cancelMute = GetTime() + 8
			GM.AH.lastBookN = n
			prevBook, prevLots, prevT = GM.AH.book, GM.AH.bookLots, GM.AH.bookT
			PublishBook(job, book, scanT, "replicate")
			GM.AH.bookLots, GM.AH.bookLotsT = lots, scanT
			if GM.db then GM.db.lastReplicateOK = scanT end
			pcall(GM.AH.SaveBook, items)
			GM.PlanQueue.Progress(nil)
			local msg = GM.CC("textDim") .. format(
				"full scan complete — %d auctions · %d items priced|r", n, count)
			GM.PlanQueue.ScanStatus(msg)
			GM.Print(msg)
		end }
		AppendBookSubscribers(stages, rows, book)
		if keys then
			stages[#stages + 1] = function(checkpoint)
				GM.Mesh.OnBook(items, lots, prevBook, prevLots, prevT, checkpoint, scanT, keys)
			end
		end
		stages[#stages + 1] = function() GM.View.Refresh("planner") end
		stages[#stages + 1] = function() GM.View.Refresh("ah") end
		FinishBook(stages)
	end
	local function ProcessRow(idx)
		local link = C_AuctionHouse.GetReplicateItemLink(idx)
		-- one API call per row — the tuple serves stackSize, buyout
		-- AND the field-map detection (was 3 calls/row before)
		local t = { C_AuctionHouse.GetReplicateItemInfo(idx) }
		local stackSize = t[3]
		if link and not buyIdx then
			-- Forever's tuple carries an extra field early on, so
			-- buyout sits one slot past the retail map (11 vs 10).
			-- Instead of hardcoding, find the itemID field — it is
			-- always buyoutIndex + 7 in both layouts.
			local id = GM.LinkID(link)
			for j = #t, 11, -1 do
				if id and t[j] == id then buyIdx = j - 7 break end
			end
			buyIdx = buyIdx or 10
			GM.Print(GM.CC("textDim") ..
				format("book field map: buyout at index %d|r", buyIdx))
		end
		local buyout = buyIdx and t[buyIdx] or nil
		if link and stackSize and stackSize > 0 and buyout and buyout > 0 then
			local id = GM.LinkID(link)
			-- replicate's buyout is the LOT total, not per-item like
			-- item-search's buyoutAmount (different field, same name —
			-- the old comment extrapolated the wrong convention).
			-- The lot fingerprints prove it: "10512:10000:70000" =
			-- 10k slugs for 700s = 7c/unit. Divide or every
			-- multi-stack item prices ×stackSize.
			local unit = math.floor(buyout / stackSize + 0.5)
			-- suffixed links aggregate under their variant key —
			-- the base item's book row never sees them
			local bk = id and GM.AH.BookKey(id,
				GM.AH.ItemKeyFromLink(link)) or id
			local own = id and ownSet[bk .. ":" .. stackSize .. ":" .. buyout] or false
			-- seller name for intel marks: scan ONLY the window
			-- between buyout and itemID — that's bidder/owner
			-- territory in both known layouts (retail owner =
			-- buyout+4, Forever's extra field moves it but stays
			-- inside the window). Whole-tuple scans picked up
			-- leaked localization keys ("REQ_LEVEL_ABBR") from
			-- unrelated fields. Reject any string with an
			-- underscore too — player names can't have them, so a
			-- constant token can never stand in for a seller
			local seller
			for j = buyIdx + 1, math.min(buyIdx + 6, #t) do
				local v = t[j]
				if type(v) == "string" and v ~= "" and v ~= link
					and not v:find("_") then
					seller = v
				end
			end
			-- bid sits right after buyout in the replicate tuple
			-- (retail map: buyoutPrice=10, bidAmount=11 — Forever's
			-- shift moves both). Number-typed only; a wrong index is
			-- a string/flag and fails the check. Same lot-total
			-- convention as buyout — consumers treat it per-unit.
			local bid = type(t[buyIdx + 1]) == "number" and t[buyIdx + 1] or nil
			if bid then bid = math.floor(bid / stackSize + 0.5) end
			local rawTl
			if type(C_AuctionHouse.GetReplicateItemTimeLeft) == "function" then
				local ok, s = pcall(C_AuctionHouse.GetReplicateItemTimeLeft, idx)
				if ok then rawTl = s end
			end
			if rawTl == nil and buyIdx and buyIdx > 3 then
				-- the replicate tuple itself carries timeLeft three
				-- slots before buyoutPrice in both known layouts
				-- (buyout 11→tl 8 on Forever, 10→7 on retail) —
				-- read it straight when the dedicated API is absent
				-- or returns nothing NormTl can use
				rawTl = t[buyIdx - 3]
			end
			local tl = NormTl(rawTl)
			local key = link .. ":" .. stackSize .. ":" .. buyout
			-- raw enum bucket (0-3) feeds the transition tracker —
			-- crossings between CONSECUTIVE scans pin the expiry;
			-- a gap means the row vanished and may be a relist
			local tlb = type(rawTl) == "number" and rawTl >= 0
				and rawTl <= 4 and rawTl % 1 == 0 and rawTl or nil
			local gennow = GetTime()
			local est = GM.AH.tlEst[key]
			if tlb and (not est or est.seen ~= gen) then
				if not est or est.seen ~= gen - 1 then
					local midpoint = TL_MID[tlb + 1]
					est = { lastB = tlb, seen = gen,
						est = midpoint and gennow + midpoint }
					GM.AH.tlEst[key] = est
				else
					if tlb < est.lastB then
						est.exp, est.est =
							gennow + TL_BUCKETS[tlb + 1], nil
					elseif tlb > est.lastB then
						est.exp, est.est = nil, nil -- relisted — reset
					end
					est.lastB, est.seen = tlb, gen
				end
			end
			rows[#rows + 1] = { id = id, bk = bk, link = link, qty = stackSize, unit = unit,
				buyout = buyout, bid = bid, tl = tl,
				tlex = est and (not tlb or est.lastB == tlb)
					and (est.exp or est.est) or nil,
				key = key, own = own, seller = seller }
			if id then
				local e = book[bk]
				if not e then
					book[bk] = { mb = unit, mbx = own and math.huge or unit,
						mbx2 = math.huge, sup = stackSize, n = 1 }
				else
					if unit < e.mb then e.mb = unit end
					-- two cheapest non-own units — a flagged bait lot
					-- poisons mbx; mbx2 is the price behind the drag
					if not own then
						if unit < e.mbx then
							e.mbx2, e.mbx = e.mbx, unit
						elseif unit < (e.mbx2 or math.huge) then
							e.mbx2 = unit
						end
					end
					e.sup = e.sup + stackSize
					e.n = e.n + 1
				end
				-- lot fingerprint for the brain's sale-delta engine —
				-- others' listings only; own cancels would read as sales.
				-- The time-left bucket rides as a 4th field: the brain
				-- diffs on the 3-field prefix (identity) and uses the
				-- bucket to classify disappearances — gone with time
				-- provably left = confident sale; else inconclusive.
				if not own then
					local fp = bk .. ":" .. stackSize .. ":" .. unit
						.. ":" .. (tlb or "x")
					lots[fp] = (lots[fp] or 0) + 1
				end
			end
		end
	end
	local lastI, stalled = 0, 0
	local function Chunk()
		if gen ~= collectGen then return end -- superseded by a newer collect
		-- time-budgeted, not row-budgeted: a fixed chunk either froze
		-- frames on fat books or crawled on thin ones. 5ms of Lua per
		-- tick with an inter-slice breather — After(0) chained the
		-- slices back-to-back and held ~half of every frame for tens
		-- of seconds under AUTO.
		local t0 = Now()
		while i <= n and Now() - t0 < 5 do
			-- a throwing row (bad index, transient buffer state) must
			-- not kill the chain — the next chunk only schedules at
			-- the bottom of this function
			pcall(ProcessRow, i)
			i = i + 1
		end
		if i <= n then
			-- status text is font work — ~2 updates/sec, not per chunk
			if Now() - lastReport > 400 then
				lastReport = Now()
				GM.PlanQueue.Progress(i / n)
				GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
					format("processing results — %d/%d|r", i, n))
			end
			GM.Time.After(0.03, Chunk)
		else
			Finish()
		end
	end
	Chunk()
	-- watchdog: if the chunk chain died silently (i stops advancing),
	-- restart it rather than leaving collect stuck forever
	GM.Time.After(3, function()
		if gen ~= collectGen or not GM.AH.collecting then return end
		local function Dog()
			if gen ~= collectGen or not GM.AH.collecting then return end
			if i == lastI then
				stalled = stalled + 1
				if stalled == 2 then
					-- 10s no progress — revive the chain where it
					-- stopped, and keep the dog alive: a second
					-- stall must not become permanent
					stalled = 0
					GM.Print(GM.CC("warn") ..
						format("book collect stalled at %d/%d — resuming|r", i, n))
					Chunk()
				end
			else
				lastI, stalled = i, 0
			end
			GM.Time.After(5, Dog)
		end
		lastI = i
		GM.Time.After(5, Dog)
	end)
end

-- Browse-all book build — the fallback when ReplicateItems is silently
-- dropped (server throttle, no completion event on this client).
-- SendBrowseQuery returns per-itemKey aggregates — {itemKey, minPrice,
-- totalQuantity} — so this book has mb/sup but no per-auction rows and
-- no own-listing exclusion (mbx ≈ mb).
local BROWSE_SORTS = Enum and Enum.AuctionHouseSortOrder and {
	{ sortOrder = Enum.AuctionHouseSortOrder.Price, reverseSort = false },
	{ sortOrder = Enum.AuctionHouseSortOrder.Name, reverseSort = false },
} or nil

function GM.AH.BrowseBook()
	if not (C_AuctionHouse.SendBrowseQuery and C_AuctionHouse.GetBrowseResults) then
		return false
	end
	local b = { seen = 0, book = {}, rows = {}, tries = 0,
		t0 = GetTime() }
	GM.AH.browse = b
	-- the query rides the shared queue — GM.AH.browse is set now so
	-- the wait is visible as busy, but the endpoint call + watchdog
	-- only arm when the job actually dispatches
	GM.AH.Dispatch("browse", function()
		b.sent = true
		local ok, err = pcall(C_AuctionHouse.SendBrowseQuery, {
			searchString = "", sorts = BROWSE_SORTS,
			filters = {}, itemClassFilters = {},
		})
		if not ok then
			GM.AH.browse = nil
			GM.PlanQueue.ScanStatus(GM.CC("warn") .. "browse query failed: " .. tostring(err) .. "|r")
			GM.View.Refresh("planner")
			return
		end
		-- stall watchdog: browse events should arrive promptly
		GM.Time.After(6, function()
			if GM.AH.browse == b and b.seen == 0 then
				GM.AH.browse = nil
				GM.PlanQueue.ScanStatus(GM.CC("warn") .. "the auction house isn't responding — try again later|r")
				GM.View.Refresh("planner")
			end
		end)
		GM.View.Refresh("planner")
	end)
	GM.View.Refresh("planner")
	return true
end

local function FinishBrowse(b)
	GM.AH.browse = nil
	GM.AH.cancelMute = GetTime() + 8
	-- a fresh replicate book beats aggregate data — don't clobber it
	local function CanPublish()
		return not (GM.AH.BookAge() < 60 and GM.AH.bookKind == "replicate")
	end
	if not CanPublish() then return end
	local scanT = time()
	local stages = { function(checkpoint, job)
		local items, count = BookItems(b.book, checkpoint)
		PublishBook(job, b.book, scanT, "browse")
		-- Keep the last replicate's fingerprints on their own timestamp.
		pcall(GM.AH.SaveBook, items)
		GM.PlanQueue.Progress(nil)
		local msg = GM.CC("textDim") .. format("scan complete — %d items priced (browse mode)|r", count)
		GM.PlanQueue.ScanStatus(msg)
		GM.Print(msg)
	end }
	AppendBookSubscribers(stages, b.rows, b.book)
	stages[#stages + 1] = function() GM.View.Refresh("planner") end
	FinishBook(stages, CanPublish)
end

function GM.AH.OnBrowseResults()
	local b = GM.AH.browse
	if not b then return end
	local results = C_AuctionHouse.GetBrowseResults() or {}
	-- the array resets when someone (TSM) sends a new browse query —
	-- rebuild rather than trust stale indexes
	if #results < b.seen then
		b.seen, b.book, b.rows = 0, {}, {}
	end
	b.tries = 0 -- any delivered page resets the retry budget —
	-- pauses between pages are normal on a slow server
	for i = b.seen + 1, #results do
		local r = results[i]
		local id = r.itemKey and r.itemKey.itemID
		if id and r.minPrice and r.minPrice > 0 then
			local bk = GM.AH.BookKey(id, r.itemKey)
			local e = b.book[bk]
			if not e then
				b.book[bk] = { mb = r.minPrice, mbx = r.minPrice,
					mbx2 = math.huge, sup = r.totalQuantity or 0, n = 1 }
			else
				if r.minPrice < e.mb then
					e.mbx2, e.mb, e.mbx = e.mbx, r.minPrice, r.minPrice
				elseif r.minPrice < (e.mbx2 or math.huge) then
					e.mbx2 = r.minPrice
				end
				e.sup = e.sup + (r.totalQuantity or 0)
				e.n = e.n + 1
			end
			-- key carries the price so a later min-price drop re-flags
			-- for the sniper diff
			b.rows[#b.rows + 1] = { id = id, bk = bk,
				qty = r.totalQuantity or 1,
				unit = r.minPrice, buyout = r.minPrice,
				key = "b:" .. tostring(bk) .. ":" .. r.minPrice }
		end
		b.seen = i
	end
	GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
		format("browsing the auction house — %d items…|r", b.seen))
	if C_AuctionHouse.HasFullBrowseResults and C_AuctionHouse.HasFullBrowseResults() then
		FinishBrowse(b)
	else
		-- request the next page through the FIFO dispatcher so the
		-- readiness check and 1.5s spacing apply; arm the 4s retry
		-- watchdog only once the request actually transmits
		local mySeen = b.seen
		local reqMore
		local function watch()
			if not GM.AH.open or GM.AH.browse ~= b or b.seen ~= mySeen then return end
			b.tries = b.tries + 1
			if b.tries <= 3 then
				reqMore()
			else
				-- keep the partial book — hundreds of priced items
				-- beat throwing the whole build away
				GM.PlanQueue.ScanStatus(GM.CC("warn") ..
					format("scan stalled at %d items — keeping partial book|r", mySeen))
				FinishBrowse(b)
			end
		end
		reqMore = function()
			GM.AH.Dispatch("browse", function()
				if not GM.AH.open or GM.AH.browse ~= b or b.seen ~= mySeen then return end
				if C_AuctionHouse.HasFullBrowseResults
					and C_AuctionHouse.HasFullBrowseResults() then
					FinishBrowse(b)
					return
				end
				pcall(C_AuctionHouse.RequestMoreBrowseResults)
				GM.Time.After(4, watch)
			end)
		end
		reqMore()
	end
end

-- Posting needs a real ItemLocation from the bags, not a link.
function GM.AH.FindInBags(itemID, auctionableOnly)
	if not ItemLocation then return end
	local loc, count
	local available = 0
	GM.EachBagSlot(GM.CarriedContainerList(),
		function(bag, slot, id, n, locked, bound)
			if id ~= itemID or locked then return end
			if auctionableOnly and bound then return end
			local candidate = ItemLocation:CreateFromBagAndSlot(bag, slot)
			if auctionableOnly and bound == nil and C_Item and C_Item.IsBound then
				local ok, isBound = pcall(C_Item.IsBound, candidate)
				if ok and isBound then return end
			end
			if not loc then loc, count = candidate, n end
			if not auctionableOnly then return true end
			available = available + n
		end)
	return loc, count, auctionableOnly and available or nil
end

-- Listing fee for posting `qty` of itemID (24h listing, duration=2).
-- Commodities resolve by itemID alone; items need a real bag stack, so a
-- pure flip falls back to a vendor-value estimate.
function GM.AH.DepositCost(itemID, qty, loc)
	if not (itemID and qty and C_AuctionHouse) then return 0 end
	if GM.AH.IsCommodity(itemID) and C_AuctionHouse.CalculateCommodityDeposit then
		local ok, cost = pcall(C_AuctionHouse.CalculateCommodityDeposit, itemID, 2, qty)
		if ok and cost then return cost end
	end
	loc = loc or GM.AH.FindInBags(itemID)
	if loc and C_AuctionHouse.CalculateItemDeposit then
		local ok, cost = pcall(C_AuctionHouse.CalculateItemDeposit, loc, 2, qty)
		if ok and cost then return cost end
	end
	local vendor = GM.VendorSellPrice(itemID)
	if vendor then
		return floor(vendor * qty * 0.30) -- ~15% MSV per 12h; verify against client
	end
	return 0
end

-- === Executors: ONE protected call per hardware click, nothing more ===

function GM.AH.CommodityQuoteBusy(marketAsk)
	local pc = GM.AH.pendingConfirm
	return pc and (pc.sent or pc.marketAsk or marketAsk)
end

function GM.AH.Execute(step)
	if not GM.AH.open then
		GM.Print("open the auction house first")
		return false
	end
	if step.kind == "buy" and step.commodity then
		if GM.AH.CommodityQuoteBusy(step.marketAsk) then
			GM.Print("resolve the current commodity purchase first")
			return false
		end
		-- StartCommoditiesPurchase(itemID, quantity, expectedUnitPrice)
		GM.Print(format("requesting quote for %d× @ %s ea…", step.qty, GM.Money(step.unit)))
		-- pc.unit rides for the quote-drift check on PRICE_UPDATED
		local pc = { itemID = step.itemID, qty = step.qty, unit = step.unit,
			marketAsk = step.marketAsk, maxUnit = step.maxUnit }
		GM.AH.pendingConfirm = pc
		C_AuctionHouse.StartCommoditiesPurchase(step.itemID, step.qty, step.unit)
		-- if no quote lands the staged flow is dead on this client —
		-- splice in per-lot buyouts automatically
		GM.Time.After(4, function()
			if GM.AH.pendingConfirm == pc and not pc.quote then
				if pc.marketAsk then
					GM.AH.CancelMarketQuote(pc, "Quote unavailable — try again")
					return
				end
				GM.AH.pendingConfirm = nil
				if GM.Ledger and GM.Ledger.Unexpect then
					GM.Ledger.Unexpect(pc.itemID, "buy") end
				GM.Print(GM.CC("warn") .. "no commodity quote — falling back to per-lot buyouts|r")
				if GM.PlanQueue.CommodityFallback then GM.PlanQueue.CommodityFallback() end
				if GM.Shopping and GM.Shopping.QuoteDied then
					GM.Shopping.QuoteDied(pc.itemID)
				end
				RefreshUIs()
			end
		end)
		return "confirm", pc
	elseif step.kind == "buy" then
		if not step.auctionID then
			GM.Print(GM.CC("err") .. "missing auction id — hit RESCAN|r")
			return false
		end
		-- bidBuyout is the lot total — the scanned total avoids copper drift
		local total = step.total or step.unit * step.qty
		GM.Print(format("buying %d× for %s…", step.qty, GM.Money(total)))
		GM.AH.pendingBuy = { itemID = step.itemID, qty = step.qty, total = total }
		C_AuctionHouse.PlaceBid(step.auctionID, total)
		return true
	elseif step.kind == "bid" then
		-- a real bid, not a buyout — total is the lot bid amount
		if not step.auctionID then
			GM.Print(GM.CC("err") .. "missing auction id — rescan first|r")
			return false
		end
		if step.buyout and step.buyout > 0 and step.total >= step.buyout then
			GM.Print(GM.CC("warn") .. "bid reaches the buyout price — bid not placed|r")
			return false
		end
		local aid = step.auctionID
		-- The acknowledgement identifies the auction, not the request.
		if pendingBids[aid] then
			GM.Print(GM.CC("warn") .. "bid still in flight…|r")
			return false
		end
		GM.Print(format("bidding %s…", GM.Money(step.total)))
		if GM.Ledger.SeedMoney then GM.Ledger.SeedMoney() end
		local bid = { itemID = step.itemID, qty = step.qty, total = step.total }
		pendingBids[aid] = bid
		GM.Time.After(BID_ACK_WINDOW, function()
			if pendingBids[aid] == bid then pendingBids[aid] = nil end
		end)
		C_AuctionHouse.PlaceBid(aid, bid.total)
		return true
	elseif step.kind == "confirm" then
		local pc = GM.AH.pendingConfirm
		if not pc or not pc.quote or pc.sent then return false end
		if pc.marketAsk then
			if step.quote ~= pc then return false end
			local remaining = C_AuctionHouse.GetQuoteDurationRemaining
			if (remaining and remaining() <= 0) or pc.expires <= GM.Time.Now() then
				GM.AH.CancelMarketQuote(pc, "Quote expired — try again")
				return false
			end
		end
		GM.Print("confirming purchase…")
		-- sent = awaiting the server: the success event books the buy
		-- from this stage, so nothing may drop it any more
		pc.sent = true
		C_AuctionHouse.ConfirmCommoditiesPurchase(pc.itemID, pc.qty)
		return true
	elseif step.kind == "post" then
		-- X.D venue guard: a step priced under one house's verdict
		-- posting at the other warns and falls back — it proceeds at
		-- the open house (the repriced/book path already self-corrects
		-- to the open market) but never silently
		local openHouse = GM.AH.neutralHouse and "neutral" or "faction"
		if step.house and step.house ~= openHouse then
			GM.Print(GM.CC("warn") .. format(
				"venue verdict was the %s AH — posting here anyway",
				step.house) .. "|r")
		end
		if pendingBatchPost then
			GM.Print("waiting for the previous listing to be confirmed")
			return false
		end
		local loc, stackCount, available = GM.AH.FindInBags(step.itemID, step.batchPost)
		if not loc then
			GM.Print(step.batchPost and "no unlocked, unbound stack of that item in bags"
				or "no unlocked stack of that item in bags")
			return false
		end
		-- post only what bags actually hold — bought lots sit in the mailbox
		-- until fetched, and skipped buys shrink the plan
		local left = step.qty - (step.posted or 0)
		local have = available or GM.BagCount(step.itemID)
		local qty = math.min(left, have)
		if qty < 1 then
			GM.Print("nothing in bags to post — collect the mailbox first")
			return false
		end
		if qty < left then
			GM.Print(format(step.batchPost and "posting %d of %d (unbound stock available)"
				or "posting %d of %d (rest still in mail/bank)", qty, left))
		end
		-- Ask the client itself: commodity status from the real ItemLocation,
		-- exactly like TSM's PostAuction. Fall back to the maxStack heuristic.
		local ok, status = pcall(C_AuctionHouse.GetItemCommodityStatus, loc)
		local isComm = (ok and Enum and Enum.ItemCommodityStatus
			and status == Enum.ItemCommodityStatus.Commodity)
			or (not ok and GM.AH.IsCommodity(step.itemID))
		-- bid below buyout only — a bid equal to buyout is rejected
		local bid = step.bid and step.bid < step.unit and step.bid or nil
		-- PostItem's qty is this auction's stack size — can't exceed
		-- the stack (commodities post the whole qty)
		local postQty = isComm and qty or math.min(qty, stackCount or qty)
		-- the client's real listing fee while the stack is still in
		-- bags: once listed, CalculateItemDeposit can't run and the
		-- enum would journal an estimate — hand the true number
		-- forward by fingerprint so post/sell/cancel legs close
		local dep = GM.AH.DepositCost
			and GM.AH.DepositCost(step.itemID, postQty, loc) or 0
		if dep > 0 and GM.Inventory.NotePostedDep then
			GM.Inventory.NotePostedDep(step.itemID .. ":" .. postQty
				.. ":" .. (step.unit or 0), dep)
		end
		if GM.Inventory.ArmPost then GM.Inventory.ArmPost(15) end
		if isComm then
			C_AuctionHouse.PostCommodity(loc, step.duration or 2, qty, step.unit)
		else
			local post
			if step.batchPost then
				post = { step = step, qty = postQty }
				pendingBatchPost = post
				GM.Time.After(15, function()
					if pendingBatchPost ~= post then return end
					pendingBatchPost = nil
					GM.Print("listing not confirmed — check your auctions before retrying")
				end)
			end
			-- bid/buyout are LOT prices (TSM: itemBid*stackSize — verified in
			-- LibTSMWoW AuctionHouseWrapper) — step.unit/bid are per-item, so
			-- scale by the posted stack or a multi-stack lists at 1 item's price
			C_AuctionHouse.PostItem(loc, step.duration or 2, postQty,
				bid and bid * postQty or nil, step.unit * postQty)
			if post then return false end
		end
		return true
	elseif step.kind == "cancel" then
		if not step.auctionID then
			GM.Print(GM.CC("err") .. "missing auction id — rescan first|r")
			return false
		end
		GM.Inventory.recentCancels[step.auctionID] = time()
		local a = GM.Inventory.OwnedByKey
			and GM.Inventory.OwnedByKey(step.auctionID)
		-- already gone (canceled in Blizzard's UI) and a live enum has
		-- answered this session — the step just completes
		if not a and GM.Inventory.OwnedPrimed
			and GM.Inventory.OwnedPrimed() then
			return true
		end
		local now = time()
		for k, c in pairs(cancelLedger) do
			if now - (c.t or 0) > 600 then cancelLedger[k] = nil end
		end
		-- a step already recorded for this key never records again —
		-- re-emitted steps and ghost rows resolving the same listing
		-- would otherwise mint a ledger line per click
		local dup = false
		local key = a and (step.auctionID
			or (a.fp and ("fp:" .. a.fp)))
		if key and cancelLedger[key] then dup = true end
		if a and not dup and a.fp then
			local fpk = "fp:" .. a.fp
			local f = cancelLedger[fpk]
			local cap = math.max((f and f.cap) or 0, a.n or 1)
			if f and f.count >= cap then
				dup = true
			else
				cancelLedger[fpk] = { count = (f and f.count or 0) + 1,
					cap = cap, t = now }
			end
		end
		if a and not dup then
			if key then
				cancelLedger[key] = { count = 1, cap = 1, t = now }
			end
			-- suppress by fingerprint too — the owned list can rekey
			-- the listing on the next snapshot
			if a.fp then GM.Inventory.recentCancels[a.fp] = now end
			GM.Ledger.Record("cancel", { itemID = a.itemID, qty = a.qty,
				unit = a.buyout, dep = a.dep,
				auctionID = step.auctionID, nm = a.name })
		end
		-- CancelAuction is PROTECTED on Forever — the call throws the
		-- client-side "Interface action failed" block, never reaches
		-- the server. Fire it anyway (some build may take it), then
		-- keep the step armed: the real completion is the listing
		-- vanishing from the owned snapshot — cancel it in the
		-- BLIZZARD UI auctions tab, the plan advances on the enum.
		local cancelFn = C_AuctionHouse.CancelAuction or CancelAuction
		if cancelFn then pcall(cancelFn, step.auctionID) end
		GM.Inventory.QueryOwned()
		GM.Print(GM.CC("warn") .. "cancel is protected here — cancel it "
			.. "in the BLIZZARD UI auctions tab; the plan advances when "
			.. "the listing clears|r")
		return false
	end
end

-- === Active scan — periodic book refresh while the AH is open ===
-- The intel layer (marks, wall history, suspects) is only as fresh
-- as the book; this keeps a scan cadence running during an AH
-- session the way the sniper's auto loop does, without needing the
-- sniper feed open. Cadence respects the server's ~15m replicate
-- throttle: a background feature doesn't get the browse fallback —
-- that's reserved for an explicit FULL SCAN click.
local AUTO_AGE = 300 -- refresh once the book is 5m stale
local autoAcc = 0
local autoF = CreateFrame("Frame")
autoF:SetScript("OnUpdate", function(_, dt)
	if not (GM.db and GM.db.autoscan and GM.AH.open) then
		autoAcc = 0
		return
	end
	autoAcc = autoAcc + dt
	if autoAcc < 20 then return end -- cheap 20s check cadence
	autoAcc = 0
	if GM.AH.Busy() then return end
	local lastOK = GM.db.lastReplicateOK or 0
	if GM.AH.BookAge() > AUTO_AGE
		and (lastOK == 0 or time() - lastOK >= 900) then
		GM.AH.FullScan()
	end
end)

function GM.AH.SetAutoScan(on)
	if not GM.db then return end
	GM.db.autoscan = on and true or false
end

function GM.AH.AutoScanOn()
	return GM.db and GM.db.autoscan and true or false
end

GM.Cmd({ "autoscan", "autosc" }, function(arg)
	local sub = (arg or ""):match("^%s*(%S*)") or ""
	if sub == "on" then GM.AH.SetAutoScan(true)
	elseif sub == "off" then GM.AH.SetAutoScan(false)
	else GM.AH.SetAutoScan(not GM.AH.AutoScanOn()) end
	GM.Print(format("auto-scan %s%s — book refreshes while the AH is open",
		GM.AH.AutoScanOn() and GM.CC("pos") .. "on" or GM.CC("textDim") .. "off",
		"|r"))
end, true)

-- ============ options ============
GM.Options.Register("general", {
	label = "Data stale after (sec)", kind = "num", order = 4,
	get = function() return GM.Model.Pref("dataMaxAge") or "" end,
	set = function(v)
		GM.Model.SetPref("dataMaxAge", max(60, floor(v)))
	end,
})
GM.Options.Register("general", {
	label = "Auto-scan while AH open", kind = "bool", order = 6,
	get = function() return GM.AH.AutoScanOn() end,
	set = function(v) GM.AH.SetAutoScan(v) end,
})
