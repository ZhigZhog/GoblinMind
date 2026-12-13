local _, GM = ...

-- Auction-house takeover — the same FramePark model as the crafting
-- and vendor windows: on AUCTION_HOUSE_SHOW the native frame is parked
-- offscreen (never Hide()n — C_AuctionHouse queries/posts/bids all
-- need the session open) and this window opens in its place.
--
-- Pages:
--   SHOP — name search → SendBrowseQuery aggregate results → click a
--          row → ScanItem drill-down into per-listing asks in the right
--          pane. BUY = one protected call per click: PlaceBid(lot) for
--          item auctions; commodities stage a StartCommoditiesPurchase
--          quote, then CONFIRM commits (the plan queue's two-click flow).
--   MINE — owned auctions from Inventory's cache, CANCEL per row.
--   MARKET — the targeted item's price history, live depth and intel.
--
-- Toolbar keeps the plan-queue surfaces one click away: FULL SCAN
-- (ReplicateItems book), POST SCAN, CANCEL SCAN. BLIZZARD UI hands the
-- frame back; GOBLINMIND on the native frame round-trips. ESC/X close
-- the AH session — close means close.

GM.AHUI = {}
local AU = GM.AHUI
local ui

local ROW_H = 24
local VISIBLE = 14
local ASK_VISIBLE = 12
local MINE_VISIBLE = 6
local MINE_PANE_H = 22 + MINE_VISIBLE * ROW_H + 8
local tinsert, sort = tinsert, table.sort
local format = format

local W = GM.Widgets
local Btn = W.Btn

local EditBox = GM.Widgets.EditBox

local Tip = GM.Widgets.Tip

local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

-- browse filters — all client-side post-filtering, so they apply
-- instantly to whatever the shared array holds and never depend on
-- the client's native filter support
local function PassFilters(id, unit)
	local flt = ui.filters
	if not flt then return true end
	if flt.minC and (not unit or unit < flt.minC) then return false end
	if flt.maxC and unit and unit > flt.maxC then return false end
	if flt.rarity or flt.classID or flt.minIlvl or flt.maxIlvl or flt.slot then
		if not GetInfo then return false end
		local _, _, q, ilvl, _, _, _, _, loc, _, _, classID = GetInfo(id)
		if not q then return false end -- uncached: can't verify
		if flt.rarity and q < flt.rarity then return false end
		if flt.classID and classID ~= flt.classID then return false end
		if flt.minIlvl and (not ilvl or ilvl < flt.minIlvl) then return false end
		if flt.maxIlvl and ilvl and ilvl > flt.maxIlvl then return false end
		if flt.slot and not flt.slot[loc] then return false end
	end
	return true
end

local function AHOpen()
	return C_AuctionHouse and GM.AH.open
end

-- true while any scan pipeline is moving: the book collect/browse
-- (GM.AH) or the serialized post/cancel scan queue (GM.Auctioning)
local function ScanBusy()
	return GM.AH.Busy()
		or (GM.Auctioning and GM.Auctioning.Busy
			and GM.Auctioning.Busy()) or nil
end

-- name search → per-itemKey aggregates {itemKey, minPrice, totalQuantity}
local function DoSearch()
	local q = strtrim(ui.search:GetText() or "")
	if q == "" or q == "search…" then return end
	local changedPage = ui.page ~= "shop"
	ui.page = "shop"
	if not (C_AuctionHouse.SendBrowseQuery and C_AuctionHouse.GetBrowseResults) then
		ui.status = "browse query unavailable on this client"
		AU.Refresh()
		return
	end
	GM.AH.ShopSearch(q)
	if changedPage then AU.Refresh() end
end

-- the SHOP pane's row source: GM.AH.ShopState() owns the whole query
-- lifecycle (pending send → paging → stale-clear → shop-rows
-- precedence); this function is the painter — view filters, ctx
-- identity, market flag, sort.
local function Results()
	local st = GM.AH.ShopState()
	local rows = {}
	if st.kind == "busy" then
		ui.status = ui.scanMsg or "book scan in progress…"
		return rows
	elseif st.kind == "shop" then
		ui.status = nil
		return st.rows
	elseif st.kind == "none" then
		-- a scan just finished shows its completion line briefly;
		-- anything older falls back to the pane's empty-state text
		ui.status = (ui.scanAt and time() - ui.scanAt < 15)
			and ui.scanMsg or st.status
		return rows
	elseif st.kind == "stale" then
		ui.status = st.status
		return rows
	end
	for i = 1, math.min(#st.rows, st.cap) do
		local r = st.rows[i]
		local id = r.itemKey and r.itemKey.itemID
		if id and PassFilters(id, r.minPrice) then
			local e = GM.ItemEntry(id, r.itemKey)
			local mkt = GM.Price("dbmarket", id)
			-- itemKey pins the suffix variant — the shared resolver
			-- gives "of the Bear" names where the bare id gives base
			local ctx = GM.Ctx(id, nil, r.itemKey)
			-- punctuation-blind name filter — only armed when the
			-- literal query found nothing and the driver resent on a
			-- recall span (GM.AH.NameMatch is pass-through otherwise)
			if GM.AH.NameMatch(ctx.name, st.match) then
				rows[#rows + 1] = {
					id = id, key = r.itemKey, ctx = ctx,
					name = ctx.name or ("item " .. id),
					qty = r.totalQuantity or 1, unit = r.minPrice,
					mkt = mkt,
					low = mkt and r.minPrice and r.minPrice < mkt * 0.9 or nil,
				}
			end
		end
	end
	sort(rows, function(a, b)
		if a.low ~= b.low then return a.low and true or false end
		return (a.name or "") < (b.name or "")
	end)
	if st.truncated then
		ui.status = format("%d results — first %d shown, refine the search",
			#st.rows, st.cap)
	else
		ui.status = st.status
	end
	return rows
end

-- row sources live in Inventory (shared with the MyAuctions window):
-- GM.Inventory.MineRows() = posted lots w/ market ref + undercut flag,
-- GM.Inventory.BidRows() = auctions we're in, outbid first.

-- Blizzard/TSM commodity multi-buy: N units fill cheapest-level-first,
-- capped at the unit price of the level that completes the fill.
-- One StartCommoditiesPurchase per click → CONFIRM commits.
function AU.BuyN()
	if ui.stagedBuy then
		local pc = GM.AH.pendingConfirm
		if pc and not pc.marketAsk and ui.sel and pc.itemID == ui.sel.id then
			GM.AH.Execute({ kind = "confirm" })
		else
			ui.status = "staged quote was replaced — stage the buy again"
		end
		ui.stagedBuy = nil
		ui.confirmAsk = nil
		AU.Refresh()
		return
	end
	local n = tonumber(ui.qty:GetText()) or 0
	if not (ui.sel and ui.asks and n > 0) then return end
	local cap, acc
	for _, a in ipairs(ui.asks) do -- asks sort cheapest-first already
		if not a.own then
			acc = (acc or 0) + (a.qty or 0)
			cap = a.unit
			if acc >= n then break end
		end
	end
	if not cap then return end
	local r = GM.Ops.Buy(ui.sel.ctx or ui.sel.id,
		{ commodity = true, qty = n, unit = cap })
	if r == "confirm" then ui.stagedBuy = true end
	AU.Refresh()
end

-- shift+click inside our AH = retarget the planner (TargetItem shows
-- it and rescans while the AH is open). A live chat editbox keeps
-- the native insert-link priority; other modifiers keep Blizzard's
-- chain (ctrl=dressup etc.) via ModifiedItemClick.
-- drill into a result: per-listing asks land in the right pane
local function ScanAsks(r)
	ui.sel = r
	ui.stagedBuy = nil
	ui.confirmAsk = nil
	if r.asks then
		-- shopping-scan rows carry the asks the scan already pulled —
		-- seconds old, and a stale buy fails server-side anyway
		ui.asks = r.asks
		ui.status = nil
		AU.Refresh()
		return
	end
	ui.asks = nil
	ui.status = "scanning " .. (r.name or "?") .. "…"
	AU.Refresh()
	-- a clicked result outranks a running group scan — abort the queue
	-- before it stomps this query's onScanDone slot
	GM.Auctioning.StopScan()
	GM.AH.ScanItem(r.id, r.name, function(asks)
		ui.asks = asks or {}
		ui.status = nil
		AU.Refresh()
	end, r.key)
end

local function BuyAsk(a)
	if a.own then return end
	-- a.id is the lot's auctionID — Ops normalizes commodity vs item
	local r = GM.Ops.Buy(ui.sel.ctx or ui.sel.id, a)
	if r == "confirm" and not a.id then ui.confirmAsk = a end
	AU.Refresh()
end

-- ============ row pools ============
-- Pools mint the starting count at Build and grow to the pane's live
-- fit in Refresh — the reset dock's height reflows the fill slots
-- under us, so a fixed row count both truncates a tall pane and
-- paints rows past a shrunken bottom edge (the panes don't clip).

local function MakeShopRow(i)
	local row = W.RowButton(ui.lp, { w = 396, h = ROW_H - 2,
		stripe = i, highlight = true, itemField = "tipID" })
	row:SetPoint("TOPLEFT", 8, -22 - ((i - 1) * ROW_H))
	row.icon = row:CreateTexture(nil, "ARTWORK")
	row.icon:SetSize(16, 16)
	row.icon:SetPoint("LEFT", 4, 0)
	row.name = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.name:SetPoint("LEFT", 26, 0)
	row.name:SetWidth(140)
	row.name:SetJustifyH("LEFT")
	row.c1 = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.c1:SetPoint("LEFT", 170, 0)
	row.c1:SetWidth(58)
	row.c1:SetJustifyH("LEFT")
	row.c1:SetWordWrap(false)
	row.c2 = GM.MakeFontString(row, GM.FONT, 10, "textDim")
	row.c2:SetPoint("LEFT", 234, 0)
	row.c2:SetWidth(104)
	row.c2:SetJustifyH("LEFT")
	row.c2:SetWordWrap(false)
	row.name:SetWordWrap(false)
	local act = W.Button(row, { w = 50, h = 16,
		size = 8, textColor = "warn", fill = "contHigh" })
	act:SetPoint("RIGHT", -4, 0)
	row.act = act
	ui.rows[i] = row
end

local function MakeAskRow(i)
	local row = W.RowButton(ui.rp, { h = ROW_H - 2, stripe = i,
		highlight = true })
	-- dual-anchored so rows always span pane-width minus the 8px
	-- inset each side, whatever the fill slot resolves to
	row:SetPoint("TOPLEFT", 8, -34 - ((i - 1) * ROW_H))
	row:SetPoint("TOPRIGHT", -8, -34 - ((i - 1) * ROW_H))
	row.c1 = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.c1:SetPoint("LEFT", 8, 0)
	row.c1:SetWidth(58)
	row.c1:SetJustifyH("LEFT")
	row.c1:SetWordWrap(false)
	row.c2 = GM.MakeFontString(row, GM.FONT, 10, "accent")
	row.c2:SetPoint("LEFT", 72, 0)
	row.c2:SetWidth(84)
	row.c2:SetJustifyH("LEFT")
	row.c2:SetWordWrap(false)
	row.c3 = GM.MakeFontString(row, GM.FONT, 9, "textDim")
	row.c3:SetPoint("LEFT", 162, 0)
	row.c3:SetWidth(104)
	row.c3:SetJustifyH("LEFT")
	row.c3:SetWordWrap(false)
	local act = W.Button(row, { w = 52, h = 16,
		size = 8, textColor = "accent", fill = "contHigh" })
	act:SetPoint("RIGHT", -4, 0)
	row.act = act
	ui.askRows[i] = row
end

local function MakeBidRow(i)
	local row = W.RowButton(ui.bp, { h = ROW_H - 2, stripe = i,
		highlight = true, itemField = "tipID" })
	row:SetPoint("TOPLEFT", 8, -22 - ((i - 1) * ROW_H))
	row:SetPoint("TOPRIGHT", -8, -22 - ((i - 1) * ROW_H))
	row.icon = row:CreateTexture(nil, "ARTWORK")
	row.icon:SetSize(16, 16)
	row.icon:SetPoint("LEFT", 4, 0)
	row.name = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.name:SetPoint("LEFT", 26, 0)
	row.name:SetWidth(184)
	row.name:SetJustifyH("LEFT")
	row.our = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.our:SetPoint("LEFT", 218, 0)
	row.our:SetWidth(78)
	row.our:SetJustifyH("LEFT")
	row.our:SetWordWrap(false)
	row.cur = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.cur:SetPoint("LEFT", 300, 0)
	row.cur:SetWidth(86)
	row.cur:SetJustifyH("LEFT")
	row.cur:SetWordWrap(false)
	row.bo = GM.MakeFontString(row, GM.FONT, 9, "textDim")
	row.bo:SetPoint("LEFT", 390, 0)
	row.bo:SetWidth(86)
	row.bo:SetJustifyH("LEFT")
	row.bo:SetWordWrap(false)
	row.name:SetWordWrap(false)
	row.time = GM.MakeFontString(row, GM.FONT, 9, "textDim")
	row.time:SetPoint("LEFT", 480, 0)
	row.time:SetWidth(76)
	row.time:SetJustifyH("LEFT")
	row.time:SetWordWrap(false)
	row.stat = GM.MakeFontString(row, GM.FONT_BOLD, 9, "textDim")
	row.stat:SetPoint("LEFT", 560, 0)
	row.stat:SetWidth(130)
	row.stat:SetJustifyH("LEFT")
	row.stat:SetWidth(40)
	row.stat:SetJustifyH("LEFT")
	row.stat:SetWordWrap(false)
	local act = W.Button(row, { w = 56, h = 16,
		size = 8, textColor = "accent", fill = "contHigh" })
	act:SetPoint("RIGHT", -4, 0)
	act.text:SetText("REBID")
	row.act = act
	ui.bRows[i] = row
end

-- how many rows fit a pane right now, counting down from its header
-- strip; the fallback count covers the read before the first arrange
local function ShopWant() return W.FitCount(ui.lp, 22, ROW_H, VISIBLE) end
local function AskWant() return W.FitCount(ui.rp, 34, ROW_H, ASK_VISIBLE) end
local function BidWant() return W.FitCount(ui.bp, 22, ROW_H, MINE_VISIBLE) end

-- ============ window ============

local function Build()
	if ui then return end
	ui = { page = "shop", scroll = 0, askScroll = 0 }
	-- close means close: restore the native frame quietly and end the
	-- AH session — unless the user asked for the Blizzard frame.
	-- Contextual takeover (AH session only) — no tab strip.
	local f = GM.Widgets.Window({
		name = "GoblinMindAH", title = "AUCTION HOUSE",
		-- the reset section docks under the page area
		w = 840, h = 470 + (GM.ResetUI and GM.ResetUI.HEIGHT + 8 or 0),
		x = -40, y = -10,
		onHide = function()
			GM.FramePark.Restore(AuctionHouseFrame)
			if not ui.wantDefault then
				pcall(C_AuctionHouse and C_AuctionHouse.CloseAuctionHouse
					or CloseAuctionHouse)
			end
		end,
	})
	ui.frame = f
	-- the browse driver lives in AH.lua now (ShopState/ShopPump own
	-- query state + events) — the pane repaints when the shop state
	-- changes via shopSubs, same pattern as bookSubs
	pcall(f.RegisterEvent, f, "BAG_UPDATE")
	f:SetScript("OnEvent", function(_, event)
		if f:IsShown() then GM.View.Coalesced("ah", AU.Refresh) end
	end)
	-- gold moves the reset section's exposure headroom (routed via Ledger)
	if GM.Ledger and GM.Ledger.OnMoney then
		GM.Ledger.OnMoney(function()
			if ui and ui.frame and ui.frame:IsShown() then
				GM.View.Coalesced("ah", AU.Refresh)
			end
		end)
	end
	GM.AH.shopSubs[#GM.AH.shopSubs + 1] = function()
		if ui and ui.frame and ui.frame:IsShown() then
			-- new posted rows land the user at the top of the list
			local s = GM.AH.shop
			if s.rowsT and s.rowsT ~= ui.seenShopT then
				ui.seenShopT = s.rowsT
				ui.scroll = 0
			end
			GM.View.Coalesced("ah", AU.Refresh)
		end
	end

	-- toolbar: search + page toggles + scan shortcuts — positions are
	-- owned by the layout row wired up at the end of Build
	ui.search = EditBox(f, 150, "search…")
	GM.Widgets.BindCommit(ui.search, function(self)
		self:ClearFocus()
		ui.scroll = 0
		DoSearch()
	end)
	local tabHost = CreateFrame("Frame", nil, f)
	tabHost:SetSize(186, 20)
	ui.pageTabs = W.PageTabs(tabHost,
		{ { "shop", "SHOP" }, { "mine", "MINE" }, { "market", "MARKET" } },
		function(key)
			ui.page = key
			ui.scroll = 0
			ui.bidScroll = 0
			if key == "mine" then
				GM.Inventory.QueryOwned()
				GM.Inventory.QueryBids()
			end
			AU.Refresh()
		end)
	Tip(ui.pageTabs.btns.shop, "Search and buy Auction House listings.")
	Tip(ui.pageTabs.btns.mine, "Manage your listings and active bids.")
	Tip(ui.pageTabs.btns.market, "Inspect price history, live depth and intel for the targeted item.")
	local full = Btn(f, 68, "FULL SCAN", function() GM.AH.FullScan() end)
	Tip(full, function()
		return { "Full book scan",
			"ReplicateItems → the shared price book (mb/mbx/sup).",
			"Feeds tooltips, sniper, and every market column." }
	end)
	local post = Btn(f, 76, "POST SCAN", function() GM.Auctioning.PostScan() end)
	Tip(post, function()
		return { "Post scan",
			"Plans posts for bag items (vendor-floor guarded).",
			"With GROUPS checked, only those items post." }
	end)
	local cancel = Btn(f, 82, "CANCEL SCAN", function() GM.Auctioning.CancelScan() end)
	Tip(cancel, function()
		return { "Cancel scan",
			"Cancels your undercut auctions (ops-gated).",
			"With GROUPS checked, only their listings scan." }
	end)
	local scope = CreateFrame("Frame", nil, f)
	ui.scanScope = GM.MakeFontString(scope, GM.FONT_MED, 9, "text")
	ui.scanScope:SetPoint("LEFT")
	local snip = Btn(f, 56, "SNIPER", function() GM.View.Toggle("sniper") end)
	Tip(snip, function()
		return { "Sniper",
			"Opens the deal panel — soon-expiring auctions priced",
			"under the book. Same as /goblin snip." }
	end)
	local blizz = Btn(f, 84, "BLIZZARD UI", function()
		ui.wantDefault = true
		f:Hide() -- OnHide → Restore: native frame returns, session stays
	end)
	Tip(blizz, function()
		return { "Blizzard default UI",
			"Brings the default auction frame back and hides this",
			"window. The GOBLINMIND button on that frame switches back." }
	end)

	-- left pane: results (SHOP) or owned auctions (MINE)
	local lp = W.Panel(f, { fill = "contLowest" })
	ui.lp = lp
	ui.lHead = GM.MakeFontString(lp, GM.FONT_BOLD, 9, "secondary")
	ui.lHead:SetPoint("TOPLEFT", 8, -6)
	-- browse labels + the scroll counter must stay left of the
	-- GROUPS/BROWSE/FILTER/SAVED buttons (start ~x180)
	ui.lHead:SetWidth(110)
	ui.lHead:SetJustifyH("LEFT")
	ui.lCount = GM.MakeFontString(lp, GM.FONT, 9, "textDim")
	-- follows the header text's right edge — never collides with the
	-- BROWSE/FILTER/SAVED buttons anchored at the pane's top-right
	ui.lCount:SetPoint("LEFT", ui.lHead, "RIGHT", 10, 0)
	-- BROWSE pops the item-class tree — the native UI's category
	-- browse, reissued as itemClassFilters on an empty search
	ui.browseBtn = Btn(lp, 56, "BROWSE", function()
		ui.filterBox:Hide()
		if ui.savedBox then ui.savedBox:Hide() end
		if ui.groupsBox then ui.groupsBox:Hide() end
		ui.browseBox:SetShown(not ui.browseBox:IsShown())
	end)
	ui.browseBtn:SetSize(56, 14)
	ui.browseBtn:SetPoint("TOPRIGHT", -108, -4)
	ui.fltBtn = Btn(lp, 48, "FILTER", function()
		ui.browseBox:Hide()
		if ui.savedBox then ui.savedBox:Hide() end
		if ui.groupsBox then ui.groupsBox:Hide() end
		ui.filterBox:SetShown(not ui.filterBox:IsShown())
	end)
	ui.fltBtn:SetSize(48, 14)
	ui.fltBtn:SetPoint("TOPRIGHT", -56, -4)
	ui.saveBtn = Btn(lp, 46, "SAVED", function()
		ui.browseBox:Hide()
		ui.filterBox:Hide()
		if ui.groupsBox then ui.groupsBox:Hide() end
		BuildSavedBox()
		ui.savedBox:SetShown(not ui.savedBox:IsShown())
	end)
	ui.saveBtn:SetSize(46, 14)
	ui.saveBtn:SetPoint("TOPRIGHT", -6, -4)
	-- GROUPS scopes POST/CANCEL/SHOPPING scans — checkbox multi-
	-- select persisted in GM.db.scanGroups; empty = POST/CANCEL
	-- unscoped, SHOPPING SCAN refuses to run
	ui.grpBtn = Btn(lp, 64, "GROUPS", function()
		ui.browseBox:Hide()
		ui.filterBox:Hide()
		if ui.savedBox then ui.savedBox:Hide() end
		BuildGroupsBox()
		ui.groupsBox:SetShown(not ui.groupsBox:IsShown())
	end)
	ui.grpBtn:SetSize(64, 14)
	ui.grpBtn:SetPoint("TOPRIGHT", -168, -4)
	Tip(ui.grpBtn, function()
		return { "Scan groups",
			"Check groups to scope POST, CANCEL, and",
			"SHOPPING scans to their items (subgroups",
			"included). With nothing checked, POST and",
			"CANCEL scan everything; SHOPPING SCAN",
			"needs at least one checked group." }
	end)
	lp:EnableMouseWheel(true)
	lp:SetScript("OnMouseWheel", function(_, d)
		ui.scroll = math.max(0, ui.scroll - d * 3)
		AU.Refresh()
	end)
	ui.rows = {}
	for i = 1, VISIBLE do MakeShopRow(i) end
	ui.lEmpty = GM.MakeFontString(lp, GM.FONT, 10, "textDim")
	ui.lEmpty:SetPoint("CENTER", 0, -10)

	-- right pane: per-listing asks for the selected SHOP row
	local rp = W.Panel(f, { fill = "contLowest" })
	ui.rHead = GM.MakeFontString(rp, GM.FONT_BOLD, 9, "secondary")
	ui.rHead:SetPoint("TOPLEFT", 8, -6)
	-- "LISTINGS — <long item name>" must clip before the scroll
	-- counter (~x150+) and the QTY box / BUY button on the right
	ui.rHead:SetWidth(130)
	ui.rHead:SetJustifyH("LEFT")
	ui.rCount = GM.MakeFontString(rp, GM.FONT, 9, "textDim")
	-- follows the header text's right edge, like lCount — the old
	-- TOPRIGHT anchor stranded it mid-pane once the pane filled
	ui.rCount:SetPoint("LEFT", ui.rHead, "RIGHT", 10, 0)
	ui.rHead:SetWordWrap(false)
	-- column labels on a second header line, aligned with the ask
	-- row columns below (qty / unit / total)
	for i, h in ipairs({ { "QTY", 8 }, { "UNIT", 72 }, { "TOTAL", 162 } }) do
		local fs = GM.MakeFontString(rp, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("TOPLEFT", h[2], -18)
		fs:SetText(h[1])
	end
	rp:EnableMouseWheel(true)
	rp:SetScript("OnMouseWheel", function(_, d)
		ui.askScroll = math.max(0, ui.askScroll - d * 3)
		AU.Refresh()
	end)
	ui.rp = rp
	ui.askRows = {}
	for i = 1, ASK_VISIBLE do MakeAskRow(i) end
	ui.rEmpty = GM.MakeFontString(rp, GM.FONT, 10, "textDim")
	ui.rEmpty:SetPoint("CENTER", 0, -10)

	-- commodity multi-buy controls in the right-pane header (Blizzard
	-- parity: enter N, buy through the ask levels → quote → CONFIRM)
	ui.qtyLbl = GM.MakeFontString(rp, GM.FONT_BOLD, 9, "secondary")
	ui.qtyLbl:SetText("QTY")
	ui.qty = EditBox(rp, 40, "qty", function()
		if ui.frame:IsShown() then AU.Refresh() end
	end)
	ui.qty:SetPoint("TOPRIGHT", -84, -4)
	-- label hugs the box — fixed TOPRIGHT offsets stranded it when
	-- the pane filled wider
	ui.qtyLbl:SetPoint("RIGHT", ui.qty, "LEFT", -6, 0)
	-- no SetNumeric — it strips the "qty" hint on this client and the
	-- empty dark box was invisible. tonumber() validates on use.
	GM.Panel(ui.qty, "contMedium")
	ui.buyN = Btn(rp, 76, "BUY", function() AU.BuyN() end)
	ui.buyN:SetPoint("TOPRIGHT", -8, -4)
	ui.buyN.text:SetTextColor(GM.RGB("accent"))

	-- MINE page splits top/bottom: POSTED (owned auctions) on top,
	-- BIDS (auctions we're in) underneath. POSTED is a fixed-height
	-- pane; BIDS fills and its pool refits like the shop rows.
	local fp = W.Panel(f, { fill = "contLowest" })
	fp:EnableMouseWheel(true)
	fp:SetScript("OnMouseWheel", function(_, d)
		ui.scroll = math.max(0, ui.scroll - d * 3)
		AU.Refresh()
	end)
	ui.fp = fp
	ui.mHead = {}
	for i, h in ipairs({
		{ "ITEM", 26 }, { "QTY", 218 }, { "UNIT", 260 }, { "LOT", 330 },
		{ "MARKET", 420 }, { "STATUS", 500 }, { "TIME", 640 },
	}) do
		local fs = GM.MakeFontString(fp, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("TOPLEFT", h[2], -6)
		fs:SetText(h[1])
		ui.mHead[i] = fs
	end
	ui.mHead[1]:SetText("POSTED — ITEM")
	ui.mCount = GM.MakeFontString(fp, GM.FONT, 9, "textDim")
	ui.mCount:SetPoint("TOPRIGHT", -8, -7)
	ui.mRows = {}
	for i = 1, MINE_VISIBLE do
		local row = W.RowButton(fp, { h = ROW_H - 2, stripe = i, highlight = true, itemField = "tipID" })
		row:SetPoint("TOPLEFT", 8, -22 - ((i - 1) * ROW_H))
		row:SetPoint("TOPRIGHT", -8, -22 - ((i - 1) * ROW_H))
		row.icon = row:CreateTexture(nil, "ARTWORK")
		row.icon:SetSize(16, 16)
		row.icon:SetPoint("LEFT", 4, 0)
		row.name = GM.MakeFontString(row, GM.FONT, 10, "text")
		row.name:SetPoint("LEFT", 26, 0)
		row.name:SetWidth(184)
		row.name:SetJustifyH("LEFT")
		row.qty = GM.MakeFontString(row, GM.FONT, 10, "text")
		row.qty:SetPoint("LEFT", 218, 0)
		row.qty:SetWidth(36)
		row.qty:SetJustifyH("LEFT")
		row.qty:SetWordWrap(false)
		row.unit = GM.MakeFontString(row, GM.FONT, 10, "text")
		row.unit:SetPoint("LEFT", 260, 0)
		row.unit:SetWidth(64)
		row.unit:SetJustifyH("LEFT")
		row.unit:SetWordWrap(false)
		row.lot = GM.MakeFontString(row, GM.FONT, 10, "text")
		row.lot:SetPoint("LEFT", 330, 0)
		row.lot:SetWidth(86)
		row.lot:SetJustifyH("LEFT")
		row.lot:SetWordWrap(false)
		row.name:SetWordWrap(false)
		row.mkt = GM.MakeFontString(row, GM.FONT, 9, "textDim")
		row.mkt:SetPoint("LEFT", 420, 0)
		row.mkt:SetWidth(74)
		row.mkt:SetJustifyH("LEFT")
		row.mkt:SetWordWrap(false)
		row.stat = GM.MakeFontString(row, GM.FONT_BOLD, 9, "textDim")
		row.stat:SetPoint("LEFT", 500, 0)
		row.stat:SetWidth(136)
		row.stat:SetJustifyH("LEFT")
		row.stat:SetWidth(134)
		row.stat:SetJustifyH("LEFT")
		row.stat:SetWordWrap(false)
		row.time = GM.MakeFontString(row, GM.FONT, 9, "textDim")
		row.time:SetPoint("LEFT", 640, 0)
		row.time:SetWidth(64)
		row.time:SetJustifyH("LEFT")
		row.time:SetWordWrap(false)
		local act = W.Button(row, { w = 56, h = 16,
			size = 8, textColor = "warn", fill = "contHigh" })
		act:SetPoint("RIGHT", -4, 0)
		act.text:SetText("CANCEL")
		row.act = act
		ui.mRows[i] = row
	end
	ui.fEmpty = GM.MakeFontString(fp, GM.FONT, 10, "textDim")
	ui.fEmpty:SetPoint("CENTER", 0, -10)

	-- bottom half: auctions we've bid on — our bid, current bid,
	-- buyout, time left, and winning/outbid status; REBID = +1c
	local bp = W.Panel(f, { fill = "contLowest" })
	bp:EnableMouseWheel(true)
	bp:SetScript("OnMouseWheel", function(_, d)
		ui.bidScroll = math.max(0, (ui.bidScroll or 0) - d * 3)
		AU.Refresh()
	end)
	ui.bp = bp
	for i, h in ipairs({
		{ "BIDS — ITEM", 26 }, { "OUR BID", 218 }, { "CURRENT", 300 },
		{ "BUYOUT", 390 }, { "TIME", 480 }, { "STATUS", 560 },
	}) do
		local fs = GM.MakeFontString(bp, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("TOPLEFT", h[2], -6)
		fs:SetText(h[1])
	end
	ui.bCount = GM.MakeFontString(bp, GM.FONT, 9, "textDim")
	ui.bCount:SetPoint("TOPRIGHT", -8, -7)
	ui.bRows = {}
	for i = 1, MINE_VISIBLE do MakeBidRow(i) end
	ui.bEmpty = GM.MakeFontString(bp, GM.FONT, 10, "textDim")
	ui.bEmpty:SetPoint("CENTER", 0, -10)

	-- MARKET page: MarketUI owns the pane; we hand it the frame + ui
	if GM.MarketUI and GM.MarketUI.Build then
		ui.mp = GM.MarketUI.Build(f, ui)
	end
	-- reset section: ResetUI owns the pane; it docks on every page
	if GM.ResetUI then ui.rs = GM.ResetUI.Build(f) end

	ui.foot = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.foot:SetPoint("BOTTOMLEFT", 14, 10)
	-- cap the footer so long status lines clip in-window instead of
	-- drawing past the frame edge
	ui.foot:SetWidth(772)
	ui.foot:SetJustifyH("LEFT")
	ui.foot:SetWordWrap(false)

	-- ============ layout wiring ============
	-- the window chrome and page grid live in one managed tree —
	-- toolbar row on top, page area filling the rest, footer anchored
	-- outside the padded region. Panes are adopted frames: the layout
	-- owns their slots, their internals keep hand-anchored row pools.
	local u = GM.ui
	local root = u:AttachRoot(f, {
		direction = "column", gap = "sm",
		pad = { top = 34, right = 12, bottom = 34, left = 12 },
	})
	local bar = u:Row(root, { gap = "sm" })
	root:Add(bar, { height = 24 })
	local function AdoptBar(fr, w, h, row)
		row = row or bar
		row:Add(u:Adopt(fr, { width = w, height = h or 20 }),
			{ width = w, height = h or 20, align = "center" })
	end
	AdoptBar(ui.search, 150, 18)
	AdoptBar(tabHost, 186, 20)
	AdoptBar(full, 68)
	local scopedScans = u:Row(bar, { gap = "xs" })
	bar:Add(scopedScans, { height = 20 })
	AdoptBar(post, 76, 20, scopedScans)
	AdoptBar(cancel, 82, 20, scopedScans)
	AdoptBar(scope, 58, 20, scopedScans)
	AdoptBar(snip, 56)
	bar:Add(u:Leaf(bar), { width = "fill" }) -- spacer → BLIZZARD UI right
	AdoptBar(blizz, 84)

	-- SHOP = results + listings side by side
	local shopRow = u:Row(root, { gap = "sm" })
	root:Add(shopRow, { height = "fill" })
	ui.lpLeaf = shopRow:Add(u:Adopt(lp, { width = 412 }),
		{ width = 412, height = "fill" })
	ui.rpLeaf = shopRow:Add(u:Adopt(rp, { width = 344 }),
		{ width = "fill", height = "fill" })
	-- MINE = posted over bids, full width
	ui.mineCol = u:Column(root, { gap = "sm" })
	root:Add(ui.mineCol, { height = "fill" })
	ui.fpLeaf = ui.mineCol:Add(u:Adopt(fp, { height = MINE_PANE_H }),
		{ height = MINE_PANE_H })
	ui.bpLeaf = ui.mineCol:Add(u:Adopt(bp, { height = MINE_PANE_H }),
		{ height = "fill" })
	-- MARKET = the terminal page's own layout root inside our slot
	if ui.mp then
		ui.mpLeaf = root:Add(u:Adopt(ui.mp, {}),
			{ width = "fill", height = "fill" })
	end
	if ui.rs then
		ui.rsHeight = ui.rs:GetHeight()
		ui.rsLeaf = root:Add(u:Adopt(ui.rs, {}),
			{ width = "fill", height = ui.rsHeight })
	end
	ui.shopRow = shopRow
	-- pin the starting page before the first arrange — Refresh owns
	-- it from then on
	ui.mineCol:SetVisible(false)
	if ui.mpLeaf then ui.mpLeaf:SetVisible(false) end

	-- ============ filter popover ============
	-- client-side filters over the shared browse array — changes
	-- re-render instantly, no re-query
	local fb = W.Panel(f, { fill = "contHigh", border = "outlineVar" })
	-- 166: CLEAR's top edge used to shave the max-price copper box
	fb:SetSize(216, 166)
	-- pops under its button — a fixed frame offset put it over the
	-- pane header and buried the toggle that closes it
	fb:SetPoint("TOPRIGHT", ui.fltBtn, "BOTTOMRIGHT", 0, -4)
	fb:SetFrameStrata("DIALOG")
	fb:Hide()
	ui.filterBox = fb
	ui.filters = ui.filters or {}
	local fltT = GM.MakeFontString(fb, GM.FONT_BOLD, 9, "accent")
	fltT:SetPoint("TOPLEFT", 8, -6)
	fltT:SetText("FILTERS (apply to results)")

	-- dropdown popover — picking an option sets the filter and
	-- repaints (replaces the cycle buttons whose labels never
	-- updated, so the applied value was invisible). Frame level is
	-- bumped hard: siblings created later draw over a child popover,
	-- which was rendering the list with no backing panel
	local db = W.Panel(fb, { fill = "contHigh", border = "outlineVar" })
	db:SetFrameStrata("DIALOG")
	db:SetFrameLevel(fb:GetFrameLevel() + 10)
	db:Hide()
	ui.dropBox = db
	local dbT = GM.MakeFontString(db, GM.FONT_BOLD, 9, "accent")
	dbT:SetPoint("TOPLEFT", 8, -6)
	local dbRows = {}
	for i = 1, 10 do
		local b = Btn(db, 136, "", function() end)
		b:SetSize(136, 17)
		b:SetPoint("TOPLEFT", 8, -24 - (i - 1) * 18)
		b:SetFrameLevel(db:GetFrameLevel() + 1)
		b:Hide()
		dbRows[i] = b
	end
	local function OpenDrop(anchor, title, options, selIx, onPick)
		-- clicking the owning button again closes without changing
		if db:IsShown() and db.anchor == anchor then
			db:Hide()
			db.anchor = nil
			return
		end
		db.anchor = anchor
		dbT:SetText(title)
		for i, b in ipairs(dbRows) do
			local opt = options[i]
			if opt then
				b:Show()
				-- selected option carries a marker — embedded quality
				-- colors would hide a text-color highlight
				b.text:SetText((i == selIx
					and GM.CC("accent") .. "» |r" or "") .. opt)
				b:SetAction(function()
					onPick(i)
					db:Hide()
					db.anchor = nil
				end)
			else
				b:Hide()
			end
		end
		db:SetSize(152, 24 + #options * 18 + 8)
		db:ClearAllPoints()
		db:SetPoint("TOPLEFT", anchor, "BOTTOMLEFT", 0, -2)
		db:Show()
	end

	-- item-quality hexes — embedded in the label so Btn's hover/leave
	-- SetTextColor can't stomp the rarity color
	local QUAL_HEX = { [2] = "1eff00", [3] = "0070dd", [4] = "a335ee" }
	local RARITIES = { "any", "uncommon+", "rare+", "epic+" }
	local RARITY_VAL = { nil, 2, 3, 4 }
	local RAR_OPT = {}
	for i, name in ipairs(RARITIES) do
		local hex = QUAL_HEX[RARITY_VAL[i]]
		RAR_OPT[i] = hex and ("|cff" .. hex .. name .. "|r") or name
	end
	local FCLASSES = { "any", "weapons", "armor", "containers",
		"consumables", "trade goods", "ammo", "recipes",
		"quest", "miscellaneous" }
	local FCLASS_VAL = { nil, 2, 4, 1, 0, 7, 6, 9, 12, 15 }
	-- armor-slot filter — equipLoc sets per slot (chest also covers
	-- robe; back is INVTYPE_CLOAK). Checked client-side in PassFilters
	local SLOTS = { "any", "head", "shoulder", "back", "chest",
		"wrist", "hands", "waist", "legs", "feet" }
	local SLOT_VAL = { nil,
		{ INVTYPE_HEAD = true }, { INVTYPE_SHOULDER = true },
		{ INVTYPE_CLOAK = true },
		{ INVTYPE_CHEST = true, INVTYPE_ROBE = true },
		{ INVTYPE_WRIST = true }, { INVTYPE_HAND = true },
		{ INVTYPE_WAIST = true }, { INVTYPE_LEGS = true },
		{ INVTYPE_FEET = true } }
	ui.rarIx, ui.clsIx, ui.slotIx = 1, 1, 1
	local rar = Btn(fb, 96, "rarity: any", function(self)
		OpenDrop(self, "RARITY", RAR_OPT, ui.rarIx, function(i)
			ui.rarIx = i
			ui.filters.rarity = RARITY_VAL[i]
			self.text:SetText("rarity: " .. RAR_OPT[i])
			AU.Refresh()
		end)
	end)
	rar:SetSize(96, 18)
	rar:SetPoint("TOPLEFT", 8, -24)
	local slot = Btn(fb, 100, "slot: any", function(self)
		OpenDrop(self, "SLOT", SLOTS, ui.slotIx, function(i)
			ui.slotIx = i
			ui.filters.slot = SLOT_VAL[i]
			self.text:SetText("slot: " .. SLOTS[i])
			AU.Refresh()
		end)
	end)
	slot:SetSize(100, 18)
	slot:SetPoint("TOPLEFT", 108, -24)
	local cls = Btn(fb, 108, "class: any", function(self)
		OpenDrop(self, "CLASS", FCLASSES, ui.clsIx, function(i)
			ui.clsIx = i
			ui.filters.classID = FCLASS_VAL[i]
			self.text:SetText("class: " .. FCLASSES[i])
			AU.Refresh()
		end)
	end)
	cls:SetSize(108, 18)
	cls:SetPoint("TOPLEFT", 8, -46)
	ui.fltBtns = { rar, cls, slot }

	local function Lab(txt, y)
		local fs = GM.MakeFontString(fb, GM.FONT, 9, "textDim")
		fs:SetPoint("TOPLEFT", 8, y)
		fs:SetText(txt)
	end
	Lab("ilvl", -70)
	ui.minIlvl = EditBox(fb, 36, "")
	ui.minIlvl:SetPoint("TOPLEFT", 34, -68)
	ui.maxIlvl = EditBox(fb, 36, "")
	ui.maxIlvl:SetPoint("LEFT", ui.minIlvl, "RIGHT", 6, 0)
	Lab("min price", -92)
	-- 216px panel: GoldEdit paints ~10px past its declared width —
	-- 160 keeps the trailing "c" label inside the box edge
	ui.minC = W.GoldEdit(fb, 160)
	ui.minC:SetPoint("TOPLEFT", 42, -90)
	Lab("max price", -114)
	ui.maxC = W.GoldEdit(fb, 160)
	ui.maxC:SetPoint("TOPLEFT", 42, -112)
	local function ApplyTextFilters()
		ui.filters.minIlvl = tonumber(ui.minIlvl:GetText())
		ui.filters.maxIlvl = tonumber(ui.maxIlvl:GetText())
		ui.filters.minC = ui.minC:GetCopper()
		ui.filters.maxC = ui.maxC:GetCopper()
		AU.Refresh()
	end
	for _, eb in ipairs({ ui.minIlvl, ui.maxIlvl, ui.minC.g,
		ui.minC.s, ui.minC.c, ui.maxC.g, ui.maxC.s, ui.maxC.c }) do
		GM.Widgets.BindCommit(eb, function(self)
			self:ClearFocus()
			ApplyTextFilters()
		end)
	end
	local clr = Btn(fb, 60, "CLEAR", function()
		ui.filters = {}
		ui.rarIx, ui.clsIx, ui.slotIx = 1, 1, 1
		rar.text:SetText("rarity: any")
		slot.text:SetText("slot: any")
		cls.text:SetText("class: any")
		ui.minIlvl:SetText("") ui.maxIlvl:SetText("")
		ui.minC:SetCopper(nil) ui.maxC:SetCopper(nil)
		AU.Refresh()
	end)
	clr:SetSize(60, 18)
	clr:SetPoint("BOTTOMRIGHT", -8, 8)

	-- ============ saved searches ============
	-- name prompt — {name, q, f} goes into GM.db.ahSearches
	local nb = W.Panel(f, { fill = "contHigh", border = "outlineVar" })
	nb:SetSize(216, 44)
	-- right of the saved-searches popover and well above it in level —
	-- it used to open exactly beneath sb and look dead. The add
	-- button re-anchors it flush to sb at show time.
	nb:SetPoint("TOPLEFT", lp, "TOPLEFT", 232, -20)
	nb:SetFrameStrata("DIALOG")
	nb:SetFrameLevel(500)
	nb:Hide()
	ui.nameBox = nb
	local nbT = GM.MakeFontString(nb, GM.FONT_BOLD, 9, "accent")
	nbT:SetPoint("TOPLEFT", 8, -6)
	nbT:SetText("SAVE SEARCH AS")
	nb.eb = EditBox(nb, 140, "name…")
	nb.eb:SetPoint("TOPLEFT", 8, -20)
	nb.ok = Btn(nb, 40, "OK", function()
		local name = strtrim(nb.eb:GetText() or "")
		if name ~= "" and name ~= "name…" then
			local svs = GM.Model.Pref("ahSearches", {})
			local flt = {}
			for k, v in pairs(ui.filters or {}) do flt[k] = v end
			tinsert(svs, {
				name = name,
				q = strtrim(ui.search:GetText() or ""),
				f = flt,
			})
		end
		nb.eb:SetText("")
		nb:Hide()
		BuildSavedBox()
	end)
	nb.ok:SetSize(40, 16)
	nb.ok:SetPoint("LEFT", nb.eb, "RIGHT", 6, 0)
	GM.Widgets.BindCommit(nb.eb, function()
		nb.ok:GetScript("OnClick")(nb.ok)
		nb.eb:ClearFocus()
	end)

	-- ============ class browse popover ============
	-- the native tree's roots + subclasses — a pick issues an
	-- itemClassFilters query on an empty search string, which is what
	-- Blizzard's own tree clicks send. classID/subClassID = Blizzard's
	-- stable itemClass/itemSubClass enum values (1.60 taxonomy).
	local L = GM.L or function(s) return s end
	local BROWSE_TREE = {
		{ L("All Items") },
		{ L("Weapons"), 2, {
			{ L("1H Axes"), 0 }, { L("2H Axes"), 1 }, { L("Bows"), 2 },
			{ L("Guns"), 3 }, { L("1H Maces"), 4 }, { L("2H Maces"), 5 },
			{ L("Polearms"), 6 }, { L("1H Swords"), 7 }, { L("2H Swords"), 8 },
			{ L("Staves"), 10 }, { L("Fist"), 13 }, { L("Daggers"), 15 },
			{ L("Thrown"), 16 }, { L("Crossbows"), 18 }, { L("Wands"), 19 },
			{ L("Fishing"), 20 }, { L("Other"), 14 } } },
		{ L("Armor"), 4, {
			{ L("Cloth"), 1 }, { L("Leather"), 2 }, { L("Mail"), 3 },
			{ L("Shields"), 4 }, { L("Librams"), 5 }, { L("Idols"), 6 },
			{ L("Totems"), 7 }, { L("Misc"), 0 } } },
		{ L("Containers"), 1, {
			{ L("Bags"), 0 }, { L("Soul"), 1 }, { L("Herb"), 2 },
			{ L("Enchanting"), 3 }, { L("Engineering"), 4 }, { L("Gem"), 5 },
			{ L("Mining"), 6 }, { L("Leatherworking"), 7 } } },
		{ L("Consumables"), 0, {
			{ L("Potions"), 1 }, { L("Elixirs"), 2 }, { L("Flasks"), 3 },
			{ L("Scrolls"), 4 }, { L("Food & Drink"), 5 },
			{ L("Item Enhancements"), 6 }, { L("Bandages"), 7 },
			{ L("Other"), 8 } } },
		{ L("Trade Goods"), 7, {
			{ L("Parts"), 1 }, { L("Explosives"), 2 }, { L("Devices"), 3 },
			{ L("Cloth"), 5 }, { L("Leather"), 6 }, { L("Metal & Stone"), 7 },
			{ L("Meat"), 8 }, { L("Herbs"), 9 }, { L("Elemental"), 10 },
			{ L("Enchanting"), 12 }, { L("Other"), 11 } } },
		{ L("Ammo"), 6, {
			{ L("Arrows"), 2 }, { L("Bullets"), 3 } } },
		{ L("Recipes"), 9, {
			{ L("Books"), 0 }, { L("Leatherworking"), 1 }, { L("Tailoring"), 2 },
			{ L("Engineering"), 3 }, { L("Blacksmithing"), 4 },
			{ L("Cooking"), 5 }, { L("Alchemy"), 6 }, { L("First Aid"), 7 },
			{ L("Enchanting"), 8 }, { L("Fishing"), 9 },
			{ L("Jewelcrafting"), 10 } } },
		{ L("Quest Items"), 12 },
		{ L("Miscellaneous"), 15, {
			{ L("Junk"), 0 }, { L("Reagents"), 1 }, { L("Pets"), 2 },
			{ L("Holiday"), 3 }, { L("Mounts"), 5 }, { L("Other"), 4 } } },
	}
	local bb = W.Panel(f, { fill = "contHigh", border = "outlineVar" })
	bb:SetSize(336, 24 + 17 * 18 + 8)
	-- too wide to drop under BROWSE without clipping off-window —
	-- left-aligns inside the pane, below the header so the toggle
	-- buttons stay clickable
	bb:SetPoint("TOPLEFT", lp, "TOPLEFT", 8, -20)
	bb:SetFrameStrata("DIALOG")
	bb:Hide()
	ui.browseBox = bb
	local bbT = GM.MakeFontString(bb, GM.FONT_BOLD, 9, "accent")
	bbT:SetPoint("TOPLEFT", 8, -6)
	bbT:SetText("BROWSE")
	local bbSub = GM.MakeFontString(bb, GM.FONT_BOLD, 9, "secondary")
	bbSub:SetPoint("TOPLEFT", 176, -6)
	ui.browseRoots = {}
	ui.browseSubs = {}
	for i, c in ipairs(BROWSE_TREE) do
		local b = Btn(bb, 156, c[1], function()
			ui.browseSel = i
			ui.search:SetText("")
			GM.AH.ShopSearch("",
				c[2] and { { classID = c[2] } } or nil, c[1])
			AU.BuildBrowseSubs()
			AU.Refresh()
		end)
		b:SetSize(156, 17)
		b:SetPoint("TOPLEFT", 8, -24 - (i - 1) * 18)
		ui.browseRoots[i] = b
	end
	for i = 1, 17 do
		local b = Btn(bb, 156, "", function() end)
		b:SetSize(156, 17)
		b:SetPoint("TOPLEFT", 172, -24 - (i - 1) * 18)
		b:Hide()
		ui.browseSubs[i] = b
	end
	-- right column repaints for the selected root's subclasses
	function AU.BuildBrowseSubs()
		local root = ui.browseSel and BROWSE_TREE[ui.browseSel]
		bbSub:SetText(root and root[3] and strupper(root[1]) or "")
		for i, b in ipairs(ui.browseSubs) do
			local s = root and root[3] and root[3][i]
			if s then
				b:Show()
				b.text:SetText(s[1])
				local cls, sub, label =
					root[2], s[2], root[1] .. " / " .. s[1]
				b:SetAction(function()
					ui.search:SetText("")
					GM.AH.ShopSearch("",
						{ { classID = cls, subClassID = sub } }, label)
					bb:Hide()
				end)
			else
				b:Hide()
			end
		end
		-- selected root highlights; the rest dim
		for i, b in ipairs(ui.browseRoots) do
			b.text:SetTextColor(GM.RGB(
				i == ui.browseSel and "accent" or "text"))
		end
	end
	AU.BuildBrowseSubs()

	-- ============ post dialog ============
	local pd = W.Panel(f, { fill = "contHigh", border = "outlineVar" })
	-- 290: the price GoldEdit paints ~26px past its declared width —
	-- at 250 the trailing "c" label spilled off the dialog edge
	pd:SetSize(290, 176)
	pd:SetPoint("CENTER", 0, 30)
	pd:SetFrameStrata("FULLSCREEN_DIALOG")
	pd:Hide()
	ui.postD = pd
	local pdT = GM.MakeFontString(pd, GM.FONT_BOLD, 11, "accent")
	pdT:SetPoint("TOPLEFT", 10, -8)
	pdT:SetText("POST")
	pd.name = GM.MakeFontString(pd, GM.FONT_BOLD, 10, "text")
	pd.name:SetPoint("TOPLEFT", 10, -28)
	pd.name:SetWidth(230)
	pd.name:SetJustifyH("LEFT")
	pd.have = GM.MakeFontString(pd, GM.FONT, 9, "textDim")
	pd.have:SetPoint("TOPLEFT", 10, -44)
	local qtyL = GM.MakeFontString(pd, GM.FONT, 9, "textDim")
	qtyL:SetPoint("TOPLEFT", 10, -66)
	pd.have:SetWidth(230)
	pd.have:SetJustifyH("LEFT")
	pd.have:SetWordWrap(false)
	pd.name:SetWordWrap(false)
	qtyL:SetText("qty")
	pd.qty = EditBox(pd, 48, "")
	pd.qty:SetPoint("TOPLEFT", 34, -64)
	local prL = GM.MakeFontString(pd, GM.FONT, 9, "textDim")
	prL:SetPoint("TOPLEFT", 92, -66)
	prL:SetText("unit price")
	pd.price = W.GoldEdit(pd, 96)
	pd.price:SetPoint("TOPLEFT", 148, -64)
	local durL = GM.MakeFontString(pd, GM.FONT, 9, "textDim")
	durL:SetPoint("TOPLEFT", 10, -92)
	durL:SetText("duration")
	local DURS = { "12h", "24h", "48h" }
	pd.durIx = 2
	pd.dur = Btn(pd, 56, "24h", function()
		pd.durIx = pd.durIx % 3 + 1
		pd.dur.text:SetText(DURS[pd.durIx])
	end)
	pd.dur:SetSize(56, 18)
	pd.dur:SetPoint("TOPLEFT", 64, -90)
	pd.msg = GM.MakeFontString(pd, GM.FONT, 9, "textDim")
	pd.msg:SetPoint("TOPLEFT", 10, -116)
	pd.msg:SetWidth(230)
	pd.msg:SetJustifyH("LEFT")
	pd.msg:SetWidth(230)
	pd.msg:SetJustifyH("LEFT")
	pd.msg:SetWordWrap(false)
	pd.post = Btn(pd, 70, "POST", function()
		local id = pd.itemID
		local qty = tonumber(pd.qty:GetText()) or 1
		local unit = pd.price:GetCopper()
		if not (id and unit and unit > 0) then
			pd.msg:SetText(GM.CC("warn") .. "need a valid price|r")
			return
		end
		GM.Ops.Post(pd.ctx or id, { qty = qty,
			unit = unit, dur = pd.durIx })
		GM.Time.After(0.3, function()
			local bags = pd.ctx and pd.ctx.bags
				or GM.BagCount(id) or 0
			pd.have:SetText(format("%d in bags", bags))
			if bags < 1 then pd:Hide() end
		end)
	end)
	pd.post:SetSize(70, 20)
	pd.post:SetPoint("BOTTOMRIGHT", -10, 10)
	pd.close = Btn(pd, 60, "DONE", function() pd:Hide() end)
	pd.close:SetSize(60, 20)
	pd.close:SetPoint("RIGHT", pd.post, "LEFT", -6, 0)
end

-- open the post dialog for a result item — PreviewPost fills the
-- suggested unit; qty defaults to the first stack in bags
function AU.OpenPost(id)
	Build()
	-- accepts a bare id or a ctx — variant rows post their variant.
	-- bare ids get one built: the dialog answers every count through
	-- the same spine the row that opened it used
	local ctx = type(id) == "table" and id.id and id
		or GM.Ctx and GM.Ctx(id) or nil
	id = ctx and ctx.id or id
	local pd = ui.postD
	pd.itemID, pd.ctx = id, ctx
	pd.name:SetText((ctx and ctx.name)
		or (GM.ItemName and GM.ItemName(id)) or ("item " .. id))
	pd.name:SetTextColor(GM.NameColor(id))
	local loc, stack = GM.AH.FindInBags(id)
	pd.have:SetText(format("%d in bags%s",
		(ctx and ctx.bags) or GM.BagCount(id) or 0,
		not loc and " (none unlocked)" or ""))
	pd.qty:SetText(tostring(stack or 1))
	local unit = GM.Auctioning and GM.Auctioning.PreviewPost
		and GM.Auctioning.PreviewPost(id)
	pd.price:SetCopper(unit or 0)
	pd.msg:SetText(unit and ""
		or GM.CC("warn") .. "no price verdict — set one manually|r")
	pd:Show()
end

-- saved-searches dropdown — rebuilt each open so deletions vanish
function BuildSavedBox()
	if not ui.savedBox then
		local sb = W.Panel(ui.frame, { fill = "contHigh", border = "outlineVar" })
		sb:SetSize(216, 8 + 8 * 18 + 22)
		sb:SetPoint("TOPRIGHT", ui.saveBtn, "BOTTOMRIGHT", 0, -4)
		sb:SetFrameStrata("DIALOG")
		sb.rows = {}
		for i = 1, 8 do
			local b = Btn(sb, 168, "", nil)
			b:SetPoint("TOPLEFT", 6, -6 - (i - 1) * 18)
			b.text:SetJustifyH("LEFT")
			b.text:SetWidth(160)
			local x = W.XBtn(sb, 15)
			x:SetPoint("LEFT", b, "RIGHT", 4, 0)
			sb.rows[i] = { b = b, x = x }
		end
		local add = Btn(sb, 120, "+ SAVE CURRENT", function()
			ui.nameBox:ClearAllPoints()
			ui.nameBox:SetPoint("TOPLEFT", sb, "TOPRIGHT", 4, 0)
			ui.nameBox:Show()
		end)
		add:SetSize(120, 16)
		add:SetPoint("BOTTOMLEFT", 6, 6)
		sb.empty = GM.MakeFontString(sb, GM.FONT, 9, "textDim")
		sb.empty:SetPoint("TOPLEFT", 8, -8)
		sb.empty:SetText("no saved searches")
		ui.savedBox = sb
	end
	local sb = ui.savedBox
	local list = GM.Model.Pref("ahSearches") or {}
	sb.empty:SetShown(#list == 0)
	for i, r in ipairs(sb.rows) do
		local sv = list[i]
		if sv then
			r.b:Show() r.x:Show()
			r.b.text:SetText(sv.name or "?")
			local q, f = sv.q, sv.f
			r.b:SetAction(function()
				ui.search:SetText(q or "")
				ui.filters = {}
				for k, v in pairs(f or {}) do ui.filters[k] = v end
				ui.scroll = 0
				sb:Hide()
				DoSearch()
			end)
			local ix = i
			r.x:SetAction(function()
				tremove(GM.Model.Pref("ahSearches") or {}, ix)
				BuildSavedBox()
			end)
		else
			r.b:Hide() r.x:Hide()
		end
	end
end

-- group scope for POST/CANCEL/SHOPPING scans — checkbox rows per
-- group persisted in GM.db.scanGroups; empty = POST/CANCEL stay
-- unscoped, SHOPPING SCAN refuses to run
function BuildGroupsBox()
	if not ui.groupsBox then
		local gb = W.Panel(ui.frame, { fill = "contHigh", border = "outlineVar" })
		gb:SetSize(240, 22 + 14 * 18 + 28)
		gb:SetPoint("TOPRIGHT", ui.grpBtn, "BOTTOMRIGHT", 0, -4)
		gb:SetFrameStrata("DIALOG")
		local t = GM.MakeFontString(gb, GM.FONT_BOLD, 9, "accent")
		t:SetPoint("TOPLEFT", 8, -6)
		t:SetText("SCAN GROUPS")
		gb.rows = {}
		for i = 1, 14 do
			local b = Btn(gb, 226, "", nil)
			b:SetSize(226, 18)
			b:SetPoint("TOPLEFT", 6, -22 - (i - 1) * 18)
			b.text:SetJustifyH("LEFT")
			b.text:SetWidth(218)
			b.text:SetWordWrap(false)
			gb.rows[i] = b
		end
		gb:EnableMouseWheel(true)
		gb:SetScript("OnMouseWheel", function(_, d)
			ui.grpOff = math.max(0, (ui.grpOff or 0) - d * 2)
			BuildGroupsBox()
		end)
		local clear = Btn(gb, 48, "CLEAR", function()
			GM.Model.SetPref("scanGroups", nil)
			BuildGroupsBox()
			AU.Refresh()
		end)
		clear:SetSize(48, 16)
		clear:SetPoint("BOTTOMLEFT", 6, 6)
		local shop = Btn(gb, 124, "SHOPPING SCAN", function()
			gb:Hide()
			GM.Auctioning.ShoppingScan()
		end)
		shop:SetSize(124, 16)
		shop:SetPoint("BOTTOMRIGHT", -6, 6)
		Tip(shop, function()
			return { "Shopping scan",
				"Queries every item in the checked groups and",
				"plans a BUY step per listing at/under the",
				"group's shopping max price." }
		end)
		ui.groupsBox = gb
	end
	local gb = ui.groupsBox
	local list = GM.Groups.List()
	local maxOff = math.max(0, #list - 14)
	if (ui.grpOff or 0) > maxOff then ui.grpOff = maxOff end
	local off = ui.grpOff or 0
	for i, b in ipairs(gb.rows) do
		local g = list[i + off]
		if g then
			b:Show()
			local sg = GM.Model.Pref("scanGroups")
			local sel = sg and sg[g.path]
			local depth = select(2, g.path:gsub("/", ""))
			b.text:SetText((sel and GM.CC("accent") .. "[x] |r"
				or GM.CC("textDim") .. "[ ] |r")
				.. strrep("  ", depth) .. GM.Groups.Leaf(g.path)
				.. GM.CC("secondary") .. "  ×" .. g.n .. "|r")
			b:SetAction(function()
				local sg = GM.Model.Pref("scanGroups", {})
				sg[g.path] = (not sg[g.path]) or nil
				if not next(sg) then
					GM.Model.SetPref("scanGroups", nil)
				end
				BuildGroupsBox()
				AU.Refresh()
			end)
		else
			b:Hide()
		end
	end
end

-- ============ refresh ============

local function Prepare()
	if GM.ResetUI then GM.Reset.SyncAll() end
end

-- view-model for the registry's Data() pass — shop results +
-- listings, mine's posted/bid rows, AH-open + pending-confirm
-- state. Per-row icon/name/BagCount enrichment stays per-VISIBLE-
-- row in the painters (lazy virtualization — see GroupsUI); the
-- pendingConfirm re-read inside row OnClick stays live — a vm
-- frozen at refresh time would be stale by the click
local function Data()
	local scanGroups = 0
	for _ in pairs(GM.Model.Pref("scanGroups") or {}) do
		scanGroups = scanGroups + 1
	end
	local vm = {
		open = AHOpen(),
		scanGroups = scanGroups,
		pendingConfirm = GM.AH.pendingConfirm,
	}
	if ui.page == "shop" then
		vm.rows = vm.open and Results() or {}
		vm.asks = ui.asks or {}
		vm.isComm = vm.asks[1] and vm.asks[1].id == nil
		for _, a in ipairs(vm.asks) do
			if not a.own and a.unit then
				vm.cheapest = a break
			end
		end
	elseif ui.page == "mine" then
		vm.rows = vm.open and GM.Inventory.MineRows() or {}
		vm.bids = vm.open and GM.Inventory.BidRows() or {}
	end
	vm.reset = GM.ResetUI and GM.ResetUI.Data()
	return vm
end

function AU.Refresh(vm)
	if not ui then return end
	if not vm then
		Prepare()
		vm = Data()
	end
	local open = vm.open
	ui.pageTabs.set(ui.page)
	-- Post/Cancel share the selection; Full Scan always scans the book.
	if ui.grpBtn and ui.grpBtn.text then
		local scoped = vm.scanGroups > 0
		ui.grpBtn.text:SetTextColor(GM.RGB(scoped and "accent" or "text"))
		ui.scanScope:SetText(scoped and format("%d group%s", vm.scanGroups,
			vm.scanGroups == 1 and "" or "s") or "All items")
	end

	-- page visibility: exactly one host occupies the fill slot —
	-- SHOP's side-by-side row, MINE's stacked column, or MARKET's
	-- adopted terminal pane (hidden nodes collapse in the layout)
	ui.shopRow:SetVisible(ui.page == "shop")
	ui.mineCol:SetVisible(ui.page == "mine")
	if ui.mpLeaf then ui.mpLeaf:SetVisible(ui.page == "market") end
	if ui.rsLeaf then
		local h = GM.ResetUI.Refresh(vm.reset)
		if h and h ~= ui.rsHeight then
			ui.rsHeight = h
			ui.rsLeaf:SetLayout({ width = "fill", height = h })
		end
	end

	if ui.page == "shop" then
		ui.lHead:SetText(GM.AH.shop.label
			and strupper(GM.AH.shop.label) or "RESULTS")
		local rows = vm.rows
		ui.lEmpty:SetText(not open and "open the auction house"
			or ui.status
			or (#rows == 0 and (GM.AH.shop.searchedAt
				and "no matches" or "search for an item") or ""))
		ui.lEmpty:SetShown(#rows == 0)
		local want = ShopWant()
		for i = #ui.rows + 1, want do MakeShopRow(i) end
		local maxScroll = math.max(0, #rows - want)
		ui.scroll = math.min(ui.scroll or 0, maxScroll)
		W.ScrollText(ui.lCount, ui.scroll, want, #rows)
		for i = 1, #ui.rows do
			local row, r = ui.rows[i],
				i <= want and rows[i + ui.scroll] or nil
			if r then
				row:Show()
				row.tipID = r.id
				row.icon:SetTexture(r.id and GM.ItemIcon(r.id) or 134400)
				row.name:SetText((r.low and GM.CC("pos") .. "▶ |r" or "")
					.. (r.name or "?"))
				row.name:SetTextColor(GM.NameColor(r.id))
				row.c1:SetText(r.unit and GM.Money(r.unit) or "—")
				row.c2:SetText("×" .. (r.qty or 1)
					.. (r.mkt and " · mkt " .. GM.Money(r.mkt) or ""))
				-- POST appears when the op could commit — Ops.Can
				-- runs CHECKS.post (bags + AH open), the same rule
				-- the dialog's click re-validates
				if r.id and GM.Ops.Can(r.ctx or r.id,
						"post", { unit = 1 }) then
					row.act:Show()
					row.act.text:SetText("POST")
					row.act.text:SetTextColor(GM.RGB("accent"))
					local pctx = r.ctx or r.id
					row.act:SetAction(function()
						AU.OpenPost(pctx)
					end)
				else
					row.act:Hide()
				end
				local sel = r
				row:SetAction(function()
					if IsModifiedClick() then
						if sel.id then GM.Ops.Click(sel) end
						return
					end
					ui.askScroll = 0
					ScanAsks(sel)
				end)
			else
				row:Hide()
			end
		end

		-- right pane: per-listing asks
		local asks = vm.asks
		ui.rHead:SetText(ui.sel and ("LISTINGS — " .. (ui.sel.name or "?"))
			or "LISTINGS")
		-- commodity asks (no auctionID) get the Blizzard-style qty buy
		local isComm = vm.isComm
		ui.qty:SetShown(isComm and true or false)
		ui.qtyLbl:SetShown(isComm and true or false)
		ui.buyN:SetShown(isComm and true or false)
		if isComm then
			local n = tonumber(ui.qty:GetText())
			local pending = ui.stagedBuy or ui.confirmAsk
			local pc = vm.pendingConfirm
			ui.buyN.text:SetText(pending and (pc and pc.quote
				and ("CONFIRM " .. GM.Money(pc.quote)) or "CONFIRM")
				or ("BUY" .. (n and n > 0 and (" ×" .. n) or "")))
			ui.buyN.text:SetTextColor(GM.RGB(pending and "warn" or "accent"))
		else
			ui.stagedBuy = nil
		end
		ui.rEmpty:SetText(not open and ""
			or not ui.sel and "pick a result to list asks"
			or ui.status or (#asks == 0 and "no listings" or ""))
		ui.rEmpty:SetShown(#asks == 0)
		local want = AskWant()
		for i = #ui.askRows + 1, want do MakeAskRow(i) end
		local askMax = math.max(0, #asks - want)
		ui.askScroll = math.min(ui.askScroll or 0, askMax)
		W.ScrollText(ui.rCount, ui.askScroll, want, #asks)
		-- cheapest non-own level gets the pos flag — that's the buy point
		local cheapest = vm.cheapest
		for i = 1, #ui.askRows do
			local row, a = ui.askRows[i],
				i <= want and asks[i + ui.askScroll] or nil
			if a then
				row:Show()
				row.c1:SetText("×" .. (a.qty or 1))
				-- unit price is the comparator — lot total goes dim beside it
				row.c2:SetText(a.unit and (GM.Money(a.unit) .. "/ea") or "—")
				row.c2:SetTextColor(GM.RGB(a.own and "textDim"
					or a == cheapest and "pos"
					or (ui.sel and ui.sel.mkt and a.unit and a.unit < ui.sel.mkt * 0.9)
						and "pos" or "accent"))
				local lot = a.total or (a.unit or 0) * (a.qty or 1)
				row.c3:SetText((a.bidOnly and "bid "
					or a.id and "lot " or "tot ") .. GM.Money(lot)
					.. (a.own and " · yours"
						or a.seller and (" · " .. (GM.NameColored
							and GM.NameColored(a.seller) or a.seller))
						or (a.id and "" or " · comm")))
				row.act:Show()
				local confirming = ui.confirmAsk == a
				row.act.text:SetText(a.own and "OWN"
					or confirming and "CONFIRM"
					or (a.bidOnly and "BID" or "BUY"))
				row.act.text:SetTextColor(GM.RGB(a.own and "textDim"
					or confirming and "warn"
					or a.bidOnly and "secondary" or "accent"))
				local ask = a
				row.act:SetAction(function()
					if confirming then
						local pc = GM.AH.pendingConfirm
						if pc and not pc.marketAsk and ui.sel and pc.itemID == ui.sel.id then
							GM.AH.Execute({ kind = "confirm" })
						else
							ui.status = "staged quote was replaced — stage the buy again"
						end
						ui.confirmAsk = nil
						AU.Refresh()
					elseif ask.bidOnly then
						-- no buyout on this lot — BID routes the real
						-- bid verb (escrow) instead of the buyout path
						if not ask.own then
							GM.Ops.Bid(ui.sel.ctx or ui.sel.id, ask)
							AU.Refresh()
						end
					else
						BuyAsk(ask)
					end
				end)
			else
				row:Hide()
			end
		end
		ui.foot:SetText("one protected call per click · item BUY = lot buyout · "
			.. "no-buyout lots show BID · commodity BUY stages a quote → CONFIRM")
	elseif ui.page == "mine" then
		-- MINE page: posted auctions on top, our bids underneath
		local rows = vm.rows
		ui.fEmpty:SetText(not open and "open the auction house"
			or (#rows == 0 and "no auctions up" or ""))
		ui.fEmpty:SetShown(#rows == 0)
		local maxScroll = math.max(0, #rows - #ui.mRows)
		ui.scroll = math.min(ui.scroll or 0, maxScroll)
		W.ScrollText(ui.mCount, ui.scroll, #ui.mRows, #rows)
		local uc = 0
		for _, r in ipairs(rows) do uc = uc + (r.undercut and 1 or 0) end
		for i = 1, #ui.mRows do
			local row, r = ui.mRows[i], rows[i + ui.scroll]
			if r then
				row:Show()
				row.tipID = r.id
				row.icon:SetTexture(r.id and GM.ItemIcon(r.id) or 134400)
				row.name:SetText(r.name or "?")
				row.name:SetTextColor(GM.NameColor(r.id))
				row.qty:SetText("×" .. (r.qty or 1))
				row.unit:SetText(r.unit and GM.Money(r.unit) .. "/ea" or "—")
				row.lot:SetText(r.proceeds and GM.Money(r.proceeds)
					or (r.unit and GM.Money(r.unit * (r.qty or 1)) or "—"))
				row.mkt:SetText(r.proceeds and "incoming"
					or (r.mkt and (GM.Money(r.mkt) .. "/ea") or "no market"))
				if r.sold then
					row.stat:SetText(GM.CC("pos") .. "SOLD|r")
				elseif r.undercut then
					row.stat:SetText(GM.CC("warn") .. "UNDERCUT|r"
						.. (r.cheap and (" @ " .. GM.Money(r.cheap)) or ""))
				elseif r.cheap == nil then
					row.stat:SetText(GM.CC("textDim") .. "no book data|r")
				else
					row.stat:SetText(GM.CC("pos") .. "lowest|r")
				end
				-- a sold lot's expiry is moot — proceeds land by mail
				-- ~1h after the mark; count that down instead
				local soldT = type(r.sold) == "number" and r.sold or nil
				local tl = soldT and (soldT + 3600 - time()) or r.tLeft
				row.time:SetText(soldT and tl <= 0 and "due" or tl and (tl >= 3600
					and format("%dh%02dm", floor(tl / 3600), floor(tl % 3600 / 60))
					or tl >= 60 and format("%dm", floor(tl / 60))
					or "<1m") or "—")
				row.act:SetShown(not r.paidOut) -- sold can't be canceled
				local aid = r.aid
				row.act:SetAction(function()
					GM.Ops.Cancel(r.ctx or r.id,
						{ aid = aid, qty = r.qty })
					AU.Refresh()
				end)
				row:SetAction(function()
					if not r.id then return end
					if IsModifiedClick() then GM.Ops.Click(r)
					else GM.TargetItem(r.id, r.link, r.key) end
				end)
			else
				row:Hide()
			end
		end
		-- bids pane: outbid rows sort first, REBID = current + 1c
		local bids = vm.bids
		ui.bEmpty:SetText(not open and ""
			or (#bids == 0 and "no bids placed this session" or ""))
		ui.bEmpty:SetShown(#bids == 0)
		local want = BidWant()
		for i = #ui.bRows + 1, want do MakeBidRow(i) end
		local bMax = math.max(0, #bids - want)
		ui.bidScroll = math.min(ui.bidScroll or 0, bMax)
		W.ScrollText(ui.bCount, ui.bidScroll, want, #bids)
		for i = 1, #ui.bRows do
			local row, r = ui.bRows[i],
				i <= want and bids[i + ui.bidScroll] or nil
			if r then
				row:Show()
				row.tipID = r.id
				row.icon:SetTexture(r.id and GM.ItemIcon(r.id) or 134400)
				row.name:SetText(r.name or "?")
				row.name:SetTextColor(GM.NameColor(r.id))
				row.our:SetText(r.ourBid and GM.Money(r.ourBid) or "—")
				row.cur:SetText(r.curBid and GM.Money(r.curBid) or "—")
				row.bo:SetText(r.buyout and GM.Money(r.buyout) or "—")
				local st = r.status
				-- a won lot lands by mail within ~1h — count the
				-- delivery down instead of the moot auction expiry
				local tl = (st == "won" and r.wonAt)
					and (r.wonAt + 3600 - time()) or r.remain
				row.time:SetText(st == "won" and r.wonAt and tl and tl <= 0
					and "due" or tl and tl > 0 and (tl >= 3600
					and format("%dh%02dm", floor(tl / 3600), floor(tl % 3600 / 60))
					or tl >= 60 and format("%dm", floor(tl / 60))
					or "<1m") or "—")
				row.stat:SetText(st == "outbid"
					and (GM.CC("warn") .. "OUTBID|r")
					or st == "won" and (GM.CC("pos") .. "won|r")
					or st == "lost" and (GM.CC("textDim") .. "lost|r")
					or (GM.CC("pos") .. "winning|r"))
				local aid, id, cur = r.aid, r.id, r.curBid
				if st == "outbid" and cur then
					row.act:Show()
					row.act:SetAction(function()
						GM.Ops.Bid(r.ctx or id,
							{ aid = aid, qty = r.qty, total = cur + 1, buyout = r.buyout })
						GM.Time.After(0.5, AU.Refresh)
					end)
				else
					row.act:Hide()
				end
				row:SetAction(function()
					if not r.id then return end
					if IsModifiedClick() then GM.Ops.Click(r)
					else GM.TargetItem(r.id, r.link, r.key) end
				end)
			else
				row:Hide()
			end
		end
		ui.foot:SetText(format("%d auction%s%s — cancels are one click each · "
			.. "undercuts sort first (book mbx < your price)",
			#rows, #rows == 1 and "" or "s",
			uc > 0 and format(" · %s%d undercut|r", GM.CC("warn"), uc) or ""))
	elseif ui.page == "market" then
		ui.foot:SetText("MARKET — price history, live listings and intel for the selected item")
		if GM.MarketUI then GM.MarketUI.Refresh() end
	end
	-- scan progress mirrors into the footer on all pages — live while
	-- a scan is moving, then the completion line for ~15s (it arrives
	-- after the busy flag drops, so gating on busy alone never shows it)
	if ui.scanMsg and (ScanBusy()
		or (ui.scanAt and time() - ui.scanAt < 15)) then
		ui.foot:SetText(ui.scanMsg)
	end
end

-- progress fan-out: book/post/cancel scans all report through the
-- planner's status line — mirror each message so the AH window's
-- footer (and the empty results pane) shows the same live text
do
	local pqStatus = GM.PlanQueue.ScanStatus
	function GM.PlanQueue.ScanStatus(msg)
		if pqStatus then pqStatus(msg) end
		ui.scanMsg = msg
		ui.scanAt = time()
		-- revert the footer to its hints once the freshness window
		-- lapses — one armed timer per burst, not per message
		if not ui.scanRevert then
			ui.scanRevert = true
			GM.Time.After(15, function()
				ui.scanRevert = nil
				if ui.frame and ui.frame:IsShown() then AU.Refresh() end
			end)
		end
		if ui.frame and ui.frame:IsShown() then AU.Refresh() end
	end
end

-- ============ takeover ============

local function EnsureSwitchBtn()
	W.EnsureSwitchBtn(ui, AuctionHouseFrame, AU.OnAHOpen)
end

function AU.OnAHOpen()
	Build()
	EnsureSwitchBtn()
	if ui.wantDefault then return end
	ui.frame:Show()
	GM.Inventory.QueryOwned()
	GM.Inventory.QueryBids()
	AU.Refresh()
	-- the panel manager may still be positioning it; park now + retry
	GM.FramePark.Park(AuctionHouseFrame)
	GM.Time.After(0.3, function() GM.FramePark.Park(AuctionHouseFrame) end)
end

-- bring the session window back over the native frame — undoes a
-- BLIZZARD UI switch (the same path the GOBLINMIND button takes)
local function ShowSession()
	if not GM.AH.open then
		GM.Print(GM.CC("warn") .. GM.L("open the auction house — resets dock at the bottom of its window") .. "|r")
		return
	end
	Build()
	ui.wantDefault = nil
	AU.OnAHOpen()
end

GM.Cmd("reset", function()
	GM.View.Show("ah")
end, { help = "reset planner: opens the AH window's reset section" })

-- /goblin ladder <price> [qty]: buy out the planner item's ask
-- ladder up to a unit price, from a fresh scan of the item
GM.Cmd("ladder", function(arg)
	local price, qty = (arg or ""):match("^(%S+)%s*(%d*)$")
	local cap = price and GM.Budget.ParseMoney(price)
	if not (cap and cap > 0) then
		GM.Print(GM.L("usage: /goblin ladder <max unit price, e.g. 12g50s> [qty]"))
		return
	end
	local id = GM.PlanQueue.itemID
	if not id then
		GM.Print(GM.CC("warn") .. GM.L("pick an item in the planner first") .. "|r")
		return
	end
	if not GM.AH.open then
		GM.Print(GM.CC("warn") .. GM.L("open the auction house first") .. "|r")
		return
	end
	GM.AH.ScanItem(id, GM.ItemName(id), function(asks)
		local ok, err = GM.Ladder.Emit(id, asks,
			{ maxUnit = cap, maxQty = tonumber(qty), key = GM.PlanQueue.itemKey })
		if not ok then GM.Print(GM.CC("warn") .. err .. "|r") end
	end, GM.PlanQueue.itemKey)
end, { prefix = true, help = "buyout ladder: buy the planner item's asks up to a unit price" })

GM.Cmd("reset dump", function()
	local counts, reasons = {}, {}
	for _, why in pairs(GM.Reset.rejects) do
		if not counts[why] then reasons[#reasons + 1] = why end
		counts[why] = (counts[why] or 0) + 1
	end
	table.sort(reasons)
	if #reasons == 0 then GM.Print("reset: no ladder rejections recorded") end
	for _, why in ipairs(reasons) do GM.Print(format("reset: %s (%d)", why, counts[why])) end
end, { help = "reset diagnostics: counts ladder rejections by reason" })

function AU.Show()
	Build()
	ui.frame:Show()
	AU.Refresh()
end

function AU.Hide()
	if ui then ui.frame:Hide() end
end

function AU.Toggle()
	Build()
	if ui.frame:IsShown() then ui.frame:Hide() else AU.Show() end
end

function AU.IsOpen()
	return ui and ui.frame:IsShown() or false
end

-- repaint when item names/icons resolve asynchronously
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if ui and ui.frame and ui.frame:IsShown() then AU.Refresh() end
	end)
end

-- repaint the MINE page as the owned-auction cache updates
local baseRefreshOwned = GM.Inventory.RefreshOwned
function GM.Inventory.RefreshOwned(...)
	baseRefreshOwned(...)
	if ui and ui.frame and ui.frame:IsShown() then AU.Refresh() end
end
-- same for the bids half — RefreshBids runs on timers/events too
local baseRefreshBids = GM.Inventory.RefreshBids
function GM.Inventory.RefreshBids(...)
	baseRefreshBids(...)
	if ui and ui.frame and ui.frame:IsShown() then AU.Refresh() end
end

-- AH session drives the takeover (AH.lua's own frame owns GM.AH.open)
local f = CreateFrame("Frame")
pcall(f.RegisterEvent, f, "AUCTION_HOUSE_SHOW")
pcall(f.RegisterEvent, f, "AUCTION_HOUSE_CLOSED")
f:SetScript("OnEvent", function(_, e)
	if e == "AUCTION_HOUSE_SHOW" then
		AU.OnAHOpen()
	elseif ui and ui.frame then
		ui.frame:Hide()
	end
end)

-- shift-click an item with our AH window open → fill the search box
-- and run it (Blizzard/TSM behavior). Same two hooks TSM's
-- Item.HookLink uses — bag/button clicks go through
-- HandleModifiedItemClick, chat links through ChatEdit_InsertLink.
-- Runs AFTER the originals: a focused chat editbox keeps its
-- insert-link priority; if TSM consumed the click for its own UI it
-- wins too. Returns true to consume only when we actually searched.
local function LinkHook(link)
	if not (ui and ui.frame and ui.frame:IsShown()) then return false end
	if not IsShiftKeyDown() then return false end
	local id = GM.LinkID(link)
	if not id then return false end
	local name = GM.ItemDisplayName(id, link)
	if not name then return false end
	ui.search:SetText(name)
	ui.search:SetTextColor(GM.RGB("text"))
	ui.scroll = 0
	DoSearch()
	return true -- consumed — don't drop the link into chat
end

if type(HandleModifiedItemClick) == "function" then
	local orig = HandleModifiedItemClick
	local in_orig = false
	HandleModifiedItemClick = function(link, ...)
		-- the client impl (or another addon's hook) can re-enter the
		-- global internally — returning false for inner calls bounds
		-- the recursion at depth 1 instead of a C stack overflow
		if in_orig then return false end
		in_orig = true
		local r = orig(link, ...)
		in_orig = false
		return r or LinkHook(link)
	end
end
if type(ChatEdit_InsertLink) == "function" then
	local orig = ChatEdit_InsertLink
	local in_orig = false
	ChatEdit_InsertLink = function(link, ...)
		if in_orig then return false end
		in_orig = true
		local r = orig(link, ...)
		in_orig = false
		return r or LinkHook(link)
	end
end

-- view registry: contextual takeover window — bound to the native
-- AH session, never touched by tab switches
GM.View.Register("ah", { class = "contextual",
	Show = ShowSession, Hide = AU.Hide, Toggle = AU.Toggle,
	Prepare = Prepare, Data = Data,
	Refresh = AU.Refresh, IsShown = AU.IsOpen })
