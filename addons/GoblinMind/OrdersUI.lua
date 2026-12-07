local _, GM = ...

-- Writ board window — orders + commits + inbound CODs. All writes
-- stage through GM.Orders into the SV queue (watcher POSTs them);
-- the visible board merges the pulled GoblinMindDB.boards snapshot
-- with the volatile mesh overlay (GM.Orders.live), so peers' posts
-- and claims show in real time and the next pull reconciles them.

GM.OrdersUI = {}
local OU = GM.OrdersUI
local OR = GM.Orders
local W = GM.Writs
local ui

local ROWS = 26    -- spine row pool (variable-y flow)
local BROWSEROWS = 12
local BROWSE_MAX = 600
local DET_MAX = 3  -- tall detail/batch frames
local DET_H = 46
local SEC_H = 16
local ROW_H = 15

local TitledPanel = GM.Widgets.TitledPanel
local MkBtn = GM.Widgets.ActionBtn
local MkEdit = GM.Widgets.HintEdit

local GoldText = GM.MoneyShort

-- list views: orders (board list / MY BUY ORDERS) -> find (item
-- browser for posting) -> search (distributed mesh item query)
local VIEW_NEXT = { orders = "find", find = "search",
	search = "orders" }
local VIEW_LBL = { orders = "FIND ITEM", find = "SEARCH",
	search = "« BOARD" }

local function has(t, v)
	for _, x in ipairs(t) do if x == v then return true end end
	return false
end

-- intent cycle (D2): off -> buy -> prepaid -> craft -> sell -> off.
-- buy/prepaid are TRIGGERS — the click posts the real order;
-- craft/sell are STANDING — they stage terms until PUBLISH.
local INT_NEXT = { off = "buy", buy = "prepaid", prepaid = "craft",
	craft = "sell", sell = "off" }
local INT_LBL = { off = "—", buy = "BUY", prepaid = "PREPAID",
	craft = "CRAFT", sell = "SELL" }
local INT_COL = { off = "textDim", buy = "secondary",
	prepaid = "accent", craft = "pos", sell = "warn" }

local function ItemRef(id) return "i:" .. (tonumber(id) or id) end

-- browse row pool grows to fit the pane — MkBrowseRow is called
-- by Build (warm pool) and by paint (BrowseWant beyond the warm
-- size); click behavior differs per ui.view at paint time
local function MkBrowseRow(i)
	local r = CreateFrame("Button", nil, ui.listP)
	r:SetSize(684, 15)
	r:SetPoint("TOPLEFT", 8, -40 - (i - 1) * 15)
	r.icon = r:CreateTexture(nil, "ARTWORK")
	r.icon:SetSize(13, 13)
	r.icon:SetPoint("LEFT", 0, 0)
	r.name = GM.MakeFontString(r, GM.FONT, 10, "text")
	r.name:SetPoint("LEFT", 18, 0)
	r.name:SetWidth(330)
	r.name:SetWordWrap(false)
	r.name:SetJustifyH("LEFT")
	r.price = GM.MakeFontString(r, GM.FONT, 10, "textDim")
	r.price:SetPoint("LEFT", 356, 0)
	r.price:SetWidth(110)
	r.price:SetJustifyH("LEFT")
	r.idfs = GM.MakeFontString(r, GM.FONT, 9, "textDim")
	r.idfs:SetPoint("RIGHT", -4, 0)
	r:SetScript("OnEnter", function(s)
		if not s.itemID then return end
		GameTooltip:SetOwner(s, "ANCHOR_RIGHT")
		if GameTooltip.SetItemByID then
			GameTooltip:SetItemByID(s.itemID)
		else
			GameTooltip:SetHyperlink("item:" .. s.itemID)
		end
		GameTooltip:Show()
	end)
	r:SetScript("OnLeave", function() GameTooltip:Hide() end)
	r:SetScript("OnClick", function(s)
		if not s.itemID then return end
		if IsModifiedClick() then
			GM.Ops.Click(s.itemID)
			return
		end
		if ui.view == "search" then
			ui.searchItem = s.itemID
			OR.SearchItem(s.itemID)
			ui.browseScroll = 0
			OU.Refresh()
			return
		end
		local _, link = GetItemInfo and GetItemInfo(s.itemID)
		GM.PlanQueue.SetItem(s.itemID, link)
		OU.SetItem(s.itemID)
	end)
	ui.browseRows[i] = r
	return r
end

-- how many browse rows fit the pane right now (15px rows under a
-- 40px header — the pool grows to this on demand in paint)
local function BrowseWant()
	return math.max(6, math.floor(
		((ui.listP:GetHeight() or 368) - 44) / 15))
end

local function Build()
	if ui then return end
	ui = {}   -- fold[sec] batch[sec] open=ref scroll/arm
	local f = GM.Widgets.Window({
		name = "GoblinMindOrders", title = "WRITS",
		w = 720, h = 540, tab = "orders",
	})
	ui.frame = f

	-- board switcher
	ui.boardBar = GM.MakeFontString(f, GM.FONT_BOLD, 10, "secondary")
	ui.boardBar:SetPoint("TOPLEFT", 12, -30)
	ui.boardBtns = {}
	ui.board = nil

	-- live board refresh — the file copy only moves at /reload;
	-- this asks a peer on the same tracker for its newest pull.
	-- Fixed anchor: ui.hint's left edge slides with text length.
	ui.refreshBtn = MkBtn(f, "REFRESH", 66, 15)
	ui.refreshBtn:SetPoint("TOPRIGHT", -12, -30)
	ui.refreshBtn:SetScript("OnClick", function()
		ui.hint:SetText(OR.RefreshBoard(ui.board))
	end)

	-- hint line: flush cadence + reserve warning (right of REFRESH)
	ui.hint = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.hint:SetPoint("RIGHT", ui.refreshBtn, "LEFT", -8, 0)

	-- craft tabs: SHOPS / MY WRITS are WritsUI panes covering the
	-- orders content rect; ORDERS is this window's original content
	ui.tabHost = CreateFrame("Frame", nil, f)
	ui.tabHost:SetSize(3 * 62, 20)
	ui.craftTabs = GM.Widgets.PageTabs(ui.tabHost, {
		{ "shops", "SHOPS" }, { "writs", "MY WRITS" },
		{ "orders", "ORDERS" } }, function(key)
		OU.SetTab(key)
	end)
	ui.tab = GM.db.craftTab or "auto"
	ui.ordNodes = {}

	-- ===== POST bar: item strip on top, inputs below =====
	local post = TitledPanel(f, "POST BUY ORDER", 10, -76, 700, 84)
	ui.post = post

	-- shared slot widget — drop retargets the shared item channel
	-- (planner stats show the market price) and this order
	local strip = GM.Widgets.ItemSlot(post, {
		w = 684, h = 36, icon = 32,
		nameSize = 11, subSize = 9,
		hint = "drop an item — or FIND ITEM below to browse",
		onItem = function(id, link)
			GM.PlanQueue.SetItem(id, link)
			OU.SetItem(id)
			-- the item box is the picker: filter the spine to just
			-- this item so the row can be opened and acted on
			if id and ui.filter then
				ui.filter:SetText(tostring(id))
				ui.scroll = 0
			end
		end,
	})
	strip:SetPoint("TOPLEFT", 8, -14)
	-- the paint path in OU.SetItem writes these fields directly
	ui.icon, ui.iconBtn = strip.icon, strip.iconBtn
	ui.itemName, ui.itemSub = strip.name, strip.sub

	-- one push row: POST posts the dropped item's buy order from its
	-- row terms AND publishes the standing craft/sell intents — the
	-- term fields live in the item's expanded row, not here
	ui.postBtn = MkBtn(post, "POST", 56)
	ui.postBtn:SetPoint("BOTTOMLEFT", 10, 8)
	ui.dirty = GM.MakeFontString(post, GM.FONT, 9, "warn")
	ui.dirty:SetPoint("LEFT", ui.postBtn, "RIGHT", 6, 0)
	ui.dirty:SetText("· unpublished")
	ui.filter = MkEdit(post, 110, "filter…")
	ui.filter:SetPoint("LEFT", ui.dirty, "RIGHT", 14, 0)
	ui.filter:SetScript("OnTextChanged", function(s)
		s.hint:SetShown(s:GetText() == "")
		ui.scroll = 0
		OU.Refresh()
	end)
	ui.postMsg = GM.MakeFontString(post, GM.FONT, 9, "textDim")
	ui.postMsg:SetPoint("LEFT", ui.filter, "RIGHT", 8, 0)
	ui.postMsg:SetPoint("RIGHT", post, "RIGHT", -8, 0)
	ui.postMsg:SetJustifyH("LEFT")
	ui.postMsg:SetWordWrap(false)
	ui.postBtn:SetScript("OnClick", function() OU.Post() end)
	OU.SetItem(nil)

	-- ===== storefront spine =====
	-- sections (OPEN, SERVICES, groups) -> item rows (intent cycle
	-- + icon + name + status) -> expanded: detail frame (term
	-- fields + action buttons) + every open want on the item
	-- (claimable inline) + commits + my claims + inbound CODs.
	local list = TitledPanel(f, "TRADE", 10, -166, 700, 368)
	ui.listP = list
	list:SetClipsChildren(true)
	list:EnableMouseWheel(true)
	list:SetScript("OnMouseWheel", function(_, d)
		if ui.view ~= "orders" then
			ui.browseScroll = math.max(0,
				(ui.browseScroll or 0) - d * 3)
		else
			ui.scroll = math.max(0, (ui.scroll or 0) - d * 45)
		end
		OU.Refresh()
	end)
	ui.scroll = 0
	ui.browseScroll = 0
	ui.view = "orders"
	ui.searchItem = nil
	ui.open = nil     -- expanded ref ("i:<id>" | "s:<id>" | custom)
	ui.fold = {}      -- section key -> collapsed
	ui.batch = {}     -- section key -> batch row open
	ui.arm = nil      -- {key=, t=} two-tap confirm for batch posts

	ui.modeBtn = MkBtn(list, "FIND ITEM", 74, 13)
	ui.modeBtn:SetPoint("TOPRIGHT", -4, -2)
	ui.modeBtn:SetScript("OnClick", function()
		ui.view = VIEW_NEXT[ui.view] or "orders"
		ui.browseScroll = 0
		if ui.view ~= "search" then ui.searchItem = nil end
		OU.Refresh()
	end)
	-- claim-units box feeds the CLAIM buttons on want rows
	ui.claimQty = MkEdit(list, 40, "units")
	ui.claimQty:SetPoint("TOPRIGHT", ui.modeBtn, "TOPLEFT", -8, -1)
	ui.claimQty:SetText("1")
	ui.claimLbl = GM.MakeFontString(list, GM.FONT, 9, "textDim")
	ui.claimLbl:SetPoint("RIGHT", ui.claimQty, "LEFT", -4, -1)
	ui.claimLbl:SetText("claim")
	ui.listP.title:SetWidth(268)
	ui.listP.title:SetWordWrap(false)

	-- browser search box + rows (find/search views only)
	ui.search = MkEdit(list, 220, "filter by name or item id")
	ui.search:SetPoint("TOPLEFT", 8, -16)
	ui.search:SetScript("OnTextChanged", function(s)
		s.hint:SetShown(s:GetText() == "")
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.search:Hide()
	ui.searchBack = MkBtn(list, "« ITEMS", 60, 13)
	ui.searchBack:SetPoint("BOTTOMLEFT", 6, 3)
	ui.searchBack:SetScript("OnClick", function()
		ui.searchItem = nil
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.searchBack:Hide()
	ui.browseRows = {}
	for i = 1, BROWSEROWS do MkBrowseRow(i):Hide() end

	-- shared 15px row pool: every spine row type paints onto the
	-- same element set (fold/icon/name/intent/status/claim for
	-- headers+items; cbg/ctxt/cacc/cdeny/cforce/cmats for sub-rows)
	ui.rows = {}
	for i = 1, ROWS do
		local r = CreateFrame("Frame", nil, list)
		r:SetSize(684, 15)
		r.cbg = r:CreateTexture(nil, "BACKGROUND")
		r.cbg:SetAllPoints()
		r.cbg:SetColorTexture(GM.RGB("contLow"))
		r.cbg:Hide()
		r.fold = MkBtn(r, "+", 14, 13)
		r.fold:SetPoint("LEFT", 0, 0)
		r.icon = r:CreateTexture(nil, "ARTWORK")
		r.icon:SetSize(13, 13)
		r.icon:SetPoint("LEFT", 18, 0)
		r.item = GM.MakeFontString(r, GM.FONT, 10, "text")
		r.item:SetPoint("LEFT", 36, 0)
		r.item:SetWidth(188)
		r.item:SetWordWrap(false)
		r.item:SetJustifyH("LEFT")
		-- bare text badge, no panel bg: a MkBtn here fused into a
		-- continuous button column at 15px row pitch (the "overlapping
		-- buttons" report)
		r.intent = CreateFrame("Button", nil, r)
		r.intent:SetSize(60, 14)
		r.intent.text = GM.MakeFontString(r.intent, GM.FONT_BOLD, 10, "textDim")
		r.intent.text:SetPoint("CENTER")
		r.intent.text:SetWidth(56)
		r.intent.text:SetWordWrap(false)
		r.intent.text:SetText("—")
		r.intent:SetPoint("LEFT", 230, 0)
		r.status = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.status:SetPoint("LEFT", 300, 0)
		r.status:SetWidth(296)
		r.status:SetWordWrap(false)
		r.status:SetJustifyH("LEFT")
		r.claim = MkBtn(r, "CLAIM", 48, 13)
		r.claim:SetPoint("RIGHT", -4, 0)
		-- section-header pieces
		r.sec = GM.MakeFontString(r, GM.FONT_BOLD, 10, "secondary")
		r.sec:SetPoint("LEFT", 20, 0)
		r.gact = MkBtn(r, "BATCH", 48, 13)
		r.gact:SetPoint("RIGHT", -4, 0)
		-- nested sub-row elements
		r.ctxt = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.ctxt:SetPoint("LEFT", 36, 0)
		r.ctxt:SetWidth(390)
		r.ctxt:SetWordWrap(false)
		r.ctxt:SetJustifyH("LEFT")
		r.cforce = MkBtn(r, "FORCE", 46, 13)
		r.cdeny = MkBtn(r, "DENY", 42, 13)
		r.cacc = MkBtn(r, "ACC", 34, 13)
		r.cmats = MkBtn(r, "MATS", 40, 13)
		ui.rows[i] = r
	end

	-- tall detail frames: term fields + action buttons. They sit in
	-- the scroll flow under the expanded item (or as a section's
	-- batch row), consuming 46px of flow height.
	ui.det = {}
	for i = 1, DET_MAX do
		local r = CreateFrame("Frame", nil, list)
		r:SetSize(684, DET_H)
		r.bg = r:CreateTexture(nil, "BACKGROUND")
		r.bg:SetAllPoints()
		r.bg:SetColorTexture(GM.RGB("contLowest"))
		r.qty = MkEdit(r, 44, "qty")
		r.qty:SetPoint("TOPLEFT", 36, -4)
		r.price = GM.Widgets.GoldEdit(r, 118)
		r.price:SetPoint("LEFT", r.qty, "RIGHT", 6, 0)
		r.ttl = MkEdit(r, 44, "hrs")
		-- GoldEdit paints wider than its declared w — anchor off
		-- effW or the next field overlaps the copper box
		r.ttl:SetPoint("LEFT", r.price, "LEFT",
			(r.price.effW or 118) + 6, 0)
		r.mats = MkBtn(r, "mats:buyer", 88, 13, true)
		r.mats:SetPoint("LEFT", r.ttl, "RIGHT", 6, 0)
		r.note = MkEdit(r, 140, "note…")
		r.note:SetPoint("LEFT", r.mats, "RIGHT", 6, 0)
		r.sug = MkBtn(r, "SUGGEST", 60, 13)
		r.sug:SetPoint("LEFT", r.note, "RIGHT", 6, 0)
		r.b = {}
		for j = 1, 5 do
			local b = MkBtn(r, "", 72, 13)
			b:SetPoint("BOTTOMLEFT", 36 + (j - 1) * 78, 4)
			r.b[j] = b
		end
		r.hint = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.hint:SetPoint("BOTTOMLEFT", 36 + 5 * 78 + 6, 4)
		r.hint:SetWidth(190)
		r.hint:SetWordWrap(false)
		r.hint:SetJustifyH("LEFT")
		ui.det[i] = r
	end


	-- WritsUI builds its two panes into the same content rect —
	-- hand anchors below cover the post+list+pair union; under the
	-- managed layout they're sibling fill nodes shown instead of
	-- the orders nodes
	if GM.WritsUI then
		ui.shopsP, ui.writsP = GM.WritsUI.Build(f)
	end

	-- ============ GoblinUI managed layout ============
	-- the window was a hand-laid column: header strip (board label +
	-- dynamic board btns + REFRESH), POST panel, BOARD list, then a
	-- bottom pair. The header strip moves into a managed host frame
	-- (its pieces re-anchor to the host, dynamic btns anchor off it),
	-- the panels adopt as column leaves — the BOARD list fills slack,
	-- the bottom pair rows COMMITS fixed / INBOUND fill. Craft tabs
	-- add a strip row under the header and toggle node visibility:
	-- orders nodes collapse, the active writs pane fills the slack.
	local u = GM.ui
	if u then
		local head = CreateFrame("Frame", nil, f)
		ui.headHost = head
		ui.boardBar:ClearAllPoints()
		ui.boardBar:SetPoint("TOPLEFT", head, "TOPLEFT", 2, -4)
		ui.refreshBtn:ClearAllPoints()
		ui.refreshBtn:SetPoint("TOPRIGHT", head, "TOPRIGHT", -2, -3)
		ui.hint:ClearAllPoints()
		ui.hint:SetPoint("RIGHT", ui.refreshBtn, "LEFT", -8, 0)
		local root = u:AttachRoot(f, { direction = "column", gap = 6,
			pad = { top = 26, left = 10, right = 10, bottom = 8 } })
		root:Add(u:Adopt(head), { width = "fill", height = 20 })
		root:Add(u:Adopt(ui.tabHost), { width = "fill", height = 18 })
		local postN = u:Adopt(post)
		root:Add(postN, { width = 700, height = 84 })
		local listN = u:Adopt(list)
		root:Add(listN, { width = "fill", height = "fill" })
		ui.ordNodes = { postN, listN }
		ui.ordNodes = { postN, listN, pair }
		if ui.shopsP then
			local sp = u:Adopt(ui.shopsP)
			root:Add(sp, { width = "fill", height = "fill" })
			ui.shopsN = sp
		end
		if ui.writsP then
			local wp = u:Adopt(ui.writsP)
			root:Add(wp, { width = "fill", height = "fill" })
			ui.writsN = wp
		end
	else
		-- hand-laid fallback: tab strip under the header, writs
		-- panes sit on the same rect the panels already occupy
		ui.tabHost:SetPoint("TOPLEFT", 12, -50)
		ui.ordPanels = { post, list }
	end
	-- panes adopt into the managed tree as hidden siblings; SetTab
	-- resolves which one shows
	ui.tab = ui.tab or "auto"
	if GM.WritsUI and GM.WritsUI.Bind then
		GM.WritsUI.Bind(ui)
	end
end

-- tab switch: user picks persist, "auto" resolves at refresh —
-- shops when the board has rosters, orders otherwise
function OU.SetTab(key)
	ui.tab = key
	GM.db.craftTab = key
	OU.Refresh()
end

local function ResolvedTab(vm)
	if ui.tab ~= "auto" then return ui.tab end
	if GM.Writs and vm and vm.board then
		local ok, ros = pcall(GM.Writs.Rosters, vm.board)
		if ok and ros and next(ros) then return "shops" end
	end
	return "orders"
end

function OU.SetItem(itemID)
	ui.itemID = itemID
	ui.iconBtn.itemID = itemID
	if not itemID then
		ui.icon:Hide()
		ui.itemName:SetText(GM.CC("textDim")
			.. "drop an item — or FIND ITEM below to browse|r")
		ui.itemSub:SetText("")
		return
	end
	-- planner's icon path: instant icon first, GetItemInfo fallback
	local icon = C_Item and C_Item.GetItemIconByID
		and C_Item.GetItemIconByID(itemID)
	if not icon and GetItemInfo then
		icon = select(10, GetItemInfo(itemID))
	end
	if icon then ui.icon:SetTexture(icon) ui.icon:Show()
	else ui.icon:Hide() end
	ui.itemName:SetText(GM.ItemName(itemID))
	ui.itemName:SetTextColor(GM.NameColor(itemID))
	-- market value from the universal source pipeline — same number
	-- the planner/tooltip show
	local row = GM.ItemEntry and GM.ItemEntry(itemID)
	local mkt = row and (row.mkt or row.mb or row.p)
	ui.itemSub:SetText(mkt
		and ("market " .. GoldText(mkt) .. " ea")
		or "no market data for this item")
end

local PostItem   -- fwd: defined with the term helpers below,
                 -- OU.Post + the intent badges call it

-- POST is the single "go live" button (D13): a dropped item posts
-- its buy order from the row's stored terms (suggest → market
-- fallback, blocks unpriced), and a dirty roster publishes the
-- standing craft/sell intents — both in one push.
function OU.Post()
	if not ui.board then
		ui.postMsg:SetText("no board — join one first (/goblin board <name>)")
		return
	end
	local parts = {}
	if ui.itemID then
		local _, m = PostItem(ui.itemID, "buyer")
		parts[#parts + 1] = m or "post failed"
	end
	if W.ShopDirty() then
		local rid = W.Publish(ui.board)
		parts[#parts + 1] = rid and ("publish staged " .. rid
			.. " — live on mesh + next flush") or "publish failed"
	end
	ui.postMsg:SetText(#parts > 0 and table.concat(parts, " · ")
		or "drop an item, or set a standing intent first")
	OU.Refresh()
end

-- ============ storefront spine ============

-- my open order on an item on this board — the live buy/prepaid
-- intent the row reports. Others' orders are wants, not intent.
local function LiveOrder(id, vm)
	local want = tonumber(id) or id
	for _, o in ipairs(vm.orders) do
		if (tonumber(o.itemID) or o.itemID) == want
				and o.posterUUID == vm.me then return o end
	end
end

local function RowIntent(id, vm)
	local o = LiveOrder(id, vm)
	if o then
		return (o.mats == "prepaid") and "prepaid" or "buy", o
	end
	return W.Intent(ItemRef(id)) or "off"
end

-- posting terms: stored fields first, then suggested/market price —
-- a buy order without a price is meaningless, so callers gate on 0
local function ItemPpu(id, ref, qty)
	local ppu = tonumber(W.Terms(ref).price) or 0
	if ppu <= 0 then
		local sug = W.Suggest(ref, qty)
		ppu = sug and sug.price
			and math.floor(sug.price / qty + 0.5) or 0
	end
	if ppu <= 0 then
		local e = GM.ItemEntry and GM.ItemEntry(id)
		ppu = e and (e.mkt or e.mb or e.p) or 0
	end
	return ppu
end

PostItem = function(id, mats, qty, ppu, ttl)
	local ref = ItemRef(id)
	local t = W.Terms(ref)
	qty = qty or math.max(1, math.floor(tonumber(t.qty) or 1))
	ppu = ppu or ItemPpu(id, ref, qty)
	if ppu <= 0 then
		ui.open = ref
		return nil, GM.CC("warn") .. GM.ItemNameOr(id)
			.. ": set a price first — expand the row|r"
	end
	if not ui.board then
		return nil, "no board — join one first"
	end
	ttl = ttl or (tonumber(t.ttl) or 24) * 3600
	local rid = OR.Post(ui.board, id, qty, ppu, ttl, nil, mats)
	if rid and not OR.PurseCovers(0) then
		return rid, GM.CC("warn") .. "posted " .. rid
			.. " — UNDERFUNDED (purse < reserves)|r"
	end
	return rid, rid and ("posted " .. rid
		.. " — live on mesh + next flush") or "post failed"
end

-- intent-badge click (D8): live order opens the detail instead of
-- cycling; otherwise advance the cycle — buy/prepaid trigger a post,
-- craft/sell stage a standing intent, back to off clears it.
local function CycleItem(id, vm)
	local ref = ItemRef(id)
	local o = LiveOrder(id, vm)
	if o then
		ui.open = (ui.open == ref) and nil or ref
		OU.Refresh()
		return
	end
	local nx = INT_NEXT[W.Intent(ref) or "off"]
	if nx == "buy" then
		local _, m = PostItem(id, "crafter")
		ui.postMsg:SetText(m)
		return
	elseif nx == "prepaid" then
		local _, m = PostItem(id, "prepaid")
		ui.postMsg:SetText(m)
		return
	elseif nx == "off" then
		W.SetIntent(ref, nil)
	else
		local t = W.Terms(ref)
		local opts = {}
		if not t.price then
			local sug = W.Suggest(ref, 1)
			opts.price = sug and sug.price
		end
		W.SetIntent(ref, nx, opts)
		ui.postMsg:SetText(nx .. " listed — POST to go live")
	end
	OU.Refresh()
end

-- batch apply (D9/D10): shared qty/ttl, per-item suggested prices.
-- buy/prepaid are real posts → two-tap confirm arms then executes.
local function BatchPost(e, mats, qty, ttl, vm)
	local key = e.batch .. "|" .. mats
	if not (ui.arm and ui.arm.key == key and time() - ui.arm.t < 5) then
		ui.arm = { key = key, t = time() }
		ui.postMsg:SetText(GM.CC("warn") .. "click again to post "
			.. #e.secItems .. " orders|r")
		return
	end
	ui.arm = nil
	if not ui.board then
		ui.postMsg:SetText("no board — join one first")
		return
	end
	local posted, skipped = 0, 0
	for _, id in ipairs(e.secItems) do
		local ref = ItemRef(id)
		if not LiveOrder(id, vm) and not W.Intent(ref) then
			local ppu = ItemPpu(id, ref, qty)
			if ppu > 0 then
				OR.Post(ui.board, id, qty, ppu, ttl, nil, mats)
				posted = posted + 1
			else skipped = skipped + 1 end
		else skipped = skipped + 1 end
	end
	ui.postMsg:SetText(string.format(
		"posted %d orders (%d skipped — live/listed/unpriced)",
		posted, skipped))
	OU.Refresh()
end

local function BatchStand(e, kind, vm)
	local n = 0
	for _, id in ipairs(e.secItems) do
		local ref = ItemRef(id)
		if not LiveOrder(id, vm) then
			local t = W.Terms(ref)
			local opts = {}
			if not t.price then
				local sug = W.Suggest(ref, 1)
				opts.price = sug and sug.price
			end
			W.SetIntent(ref, kind, opts)
			n = n + 1
		end
	end
	ui.postMsg:SetText(string.format(
		"%s listed on %d items — POST to go live", kind, n))
	OU.Refresh()
end

-- collapsed-row status line: order progress, wants, owed work, price
local function ItemStatus(id, vm)
	local parts = {}
	local o = LiveOrder(id, vm)
	if o then
		parts[#parts + 1] = string.format("%d/%d +%d",
			o.qtyFilled or 0, o.qtyTotal or 0, o.remaining or 0)
		local ncm = #(o.commits or {})
		if ncm > 0 then parts[#parts + 1] = ncm .. " claims" end
	end
	local nw = 0
	for _, w in ipairs(vm.wantsByItem[id] or {}) do
		if w.posterUUID ~= vm.me then nw = nw + 1 end
	end
	if nw > 0 then parts[#parts + 1] = nw .. " wants" end
	local owe = vm.oweByItem[id]
	if owe then parts[#parts + 1] = "you owe x" .. owe end
	if not o and W.Intent(ItemRef(id)) then
		local p = W.Terms(ItemRef(id)).price
		parts[#parts + 1] = (p and p > 0)
			and ("@" .. GoldText(p)) or "unpriced"
	end
	return table.concat(parts, " · ")
end

-- display list: sections -> item rows -> expanded detail + wants +
-- commits + claims + CODs, all variable-height in one flow
local function SpineDisp(vm)
	local disp = {}
	-- GM.names is the shared pinned cache (Core) — sort comparators
	-- hit a Lua table, not ~n·log n pcall'd GetItemInfos; pending ids
	-- re-check next refresh via the coalesced item-load repaint
	local function nameOf(id) return GM.ItemNameOr(id) end
	local filter = (ui.filter:GetText() or ""):lower()
	local function matchItem(id)
		if filter == "" then return true end
		return nameOf(id):lower():find(filter, 1, true)
			or tostring(id) == filter
	end
	local function matchName(n)
		return filter == "" or tostring(n):lower()
			:find(filter, 1, true) ~= nil
	end
	local emitted = {}
	local function emitItem(id)
		id = tonumber(id) or id
		if emitted[id] then return end
		emitted[id] = true
		local ref = ItemRef(id)
		disp[#disp + 1] = { item = id, ref = ref }
		if ui.open ~= ref then return end
		disp[#disp + 1] = { det = ref, item = id }
		for _, o in ipairs(vm.wantsByItem[id] or {}) do
			disp[#disp + 1] = { want = o }
			if o.posterUUID == vm.me then
				for _, c in ipairs(o.commits or {}) do
					disp[#disp + 1] = { commit = { o, c } }
				end
			end
		end
		for _, mc in ipairs(vm.mineByItem[id] or {}) do
			disp[#disp + 1] = { mine = mc }
		end
		for _, hit in ipairs(vm.codByItem[id] or {}) do
			disp[#disp + 1] = { cod = hit }
		end
	end
	local function emitSec(key, label, items, depth, batchable)
		local vis, seenIt = {}, {}
		for _, id in ipairs(items) do
			id = tonumber(id) or id
			if not seenIt[id] and matchItem(id) then
				seenIt[id] = true
				vis[#vis + 1] = id
			end
		end
		if filter ~= "" and #vis == 0 then return end
		disp[#disp + 1] = { sec = key, label = label, n = #vis,
			depth = depth or 0, batchable = batchable }
		if ui.fold[key] then return end
		if batchable and ui.batch[key] then
			disp[#disp + 1] = { batch = key, secItems = vis }
		end
		table.sort(vis, function(a, b) return nameOf(a) < nameOf(b) end)
		for _, id in ipairs(vis) do emitItem(id) end
	end

	-- OPEN: ungrouped items with wants, my claims, a standing intent
	local open, seen = {}, {}
	local function openAdd(id)
		id = id and (tonumber(id) or id)
		if id and not seen[id]
			and not GM.Groups.GroupForItem(id) then
			seen[id] = true
			open[#open + 1] = id
		end
	end
	for id in pairs(vm.wantsByItem) do openAdd(id) end
	for id in pairs(vm.mineByItem) do openAdd(id) end
	for ref in pairs(GM.db and GM.db.shopTerms or {}) do
		local id = tonumber(tostring(ref):match("^i:(%d+)$") or "")
		if id and W.Intent(ref) then openAdd(id) end
	end
	if #open > 0 or #vm.ucods > 0 then
		emitSec("open", "OPEN · ungrouped live items", open)
		if not ui.fold.open then
			for _, hit in ipairs(vm.ucods) do
				disp[#disp + 1] = { cod = hit }
			end
		end
	end

	-- SERVICES: scanned services + hand-entered offers (craft only)
	local svcs = {}
	for id, r in pairs(GoblinMindCrafting
			and GoblinMindCrafting.services or {}) do
		if r and r.name then
			svcs[#svcs + 1] = { ref = "s:" .. id,
				name = r.name, prof = r.prof }
		end
	end
	for _, e in ipairs(GM.db and GM.db.shopOffers or {}) do
		if e.ref and e.name then
			svcs[#svcs + 1] = { ref = e.ref,
				name = e.name, prof = e.prof }
		end
	end
	local svis = {}
	for _, s in ipairs(svcs) do
		if matchName(s.name) then svis[#svis + 1] = s end
	end
	-- nothing scanned or hand-entered → hide the header outright;
	-- an empty SERVICES 0 reads as broken, not as empty
	if #svis > 0 then
		disp[#disp + 1] = { sec = "svc", label = "SERVICES",
			n = #svis, depth = 0 }
		if not ui.fold.svc then
			table.sort(svis, function(a, b)
				return tostring(a.name) < tostring(b.name)
			end)
			for _, s in ipairs(svis) do
				disp[#disp + 1] = { svc = s, ref = s.ref }
				if ui.open == s.ref then
					disp[#disp + 1] = { det = s.ref, svc = s }
				end
			end
		end
	end

	-- real groups (Base Group never renders — it's the catalogue)
	local paths = {}
	for path in pairs(GM.Groups.db.groups) do
		if path ~= "Base Group" then paths[#paths + 1] = path end
	end
	table.sort(paths)
	for _, path in ipairs(paths) do
		local items = {}
		for id in GM.Groups.IterateItems(path) do
			items[#items + 1] = id
		end
		local _, depth = path:gsub("/", "")
		emitSec("g:" .. path, GM.Groups.Leaf(path), items, depth, true)
	end
	return disp
end

-- ---- painters: every kind onto the shared element set ----
local function HideAll(r)
	r.cbg:Hide(); r.fold:Hide(); r.icon:Hide(); r.item:Hide()
	r.intent:Hide(); r.status:Hide(); r.claim:Hide()
	r.sec:Hide(); r.gact:Hide()
	r.ctxt:Hide(); r.cacc:Hide(); r.cdeny:Hide()
	r.cforce:Hide(); r.cmats:Hide()
end

local function SecRow(r, e)
	r.cbg:Show()
	r.fold:SetText(ui.fold[e.sec] and "+" or "-")
	r.fold:Show()
	r.fold:SetScript("OnClick", function()
		ui.fold[e.sec] = not ui.fold[e.sec] or nil
		OU.Refresh()
	end)
	r.sec:SetText(string.rep("  ", e.depth or 0) .. e.label)
	r.sec:Show()
	r.status:SetText(tostring(e.n))
	r.status:Show()
	r.gact:SetShown(e.batchable and not ui.fold[e.sec])
	r.gact.text:SetText(ui.batch[e.sec] and "BATCH ▾" or "BATCH")
	r.gact:SetScript("OnClick", function()
		ui.batch[e.sec] = not ui.batch[e.sec] or nil
		OU.Refresh()
	end)
	r:Show()
end

local function ItemRow(r, e, vm)
	local id, ref = e.item, e.ref
	local int, live = RowIntent(id, vm)
	local open = ui.open == ref
	r.fold:SetText(open and "-" or "+")
	r.fold:Show()
	r.fold:SetScript("OnClick", function()
		ui.open = open and nil or ref
		OU.Refresh()
	end)
	local icon = GM.ItemIcon(id)
	if icon then
		r.icon:SetTexture(icon)
		r.icon:SetDesaturated(live and live._pendOp and true or false)
		r.icon:SetAlpha(live and live._pendOp and 0.5 or 1)
		r.icon:Show()
	end
	r.item:SetText(GM.ItemNameOr(id))
	-- and/or truncates the r,g,b multi-return to one value — keep
	-- the calls at tail position per branch (SetTextColor needs 3)
	if live and live._pendOp then
		r.item:SetTextColor(GM.RGB("textDim"))
	else
		r.item:SetTextColor(GM.NameColor(id))
	end
	r.item:Show()
	r.intent.text:SetText(INT_LBL[int])
	r.intent.text:SetTextColor(GM.RGB(INT_COL[int]))
	r.intent:Show()
	r.intent:SetScript("OnClick", function() CycleItem(id, vm) end)
	r.status:SetText(ItemStatus(id, vm))
	r.status:Show()
	r:Show()
end

local function SvcRow(r, e, vm)
	local ref = e.ref
	local open = ui.open == ref
	r.fold:SetText(open and "-" or "+")
	r.fold:Show()
	r.fold:SetScript("OnClick", function()
		ui.open = open and nil or ref
		OU.Refresh()
	end)
	r.item:SetText(tostring(e.svc.name))
	r.item:SetTextColor(GM.RGB("text"))
	r.item:Show()
	local on = W.Intent(ref) == "craft"
	r.intent.text:SetText(on and "CRAFT" or "—")
	r.intent.text:SetTextColor(GM.RGB(on and "pos" or "textDim"))
	r.intent:Show()
	r.intent:SetScript("OnClick", function()
		W.SetIntent(ref, on and nil or "craft")
		ui.postMsg:SetText(on and "unlisted"
			or "craft listed — POST to go live")
		OU.Refresh()
	end)
	local t = W.Terms(ref)
	local st = e.svc.prof or ""
	if on then
		local p = tonumber(t.price) or 0
		st = st .. (st ~= "" and " · " or "")
			.. (p > 0 and ("@" .. GoldText(p)) or "unpriced")
	end
	r.status:SetText(st)
	r.status:Show()
	r:Show()
end

local function ClaimUnits()
	return math.max(1, math.floor(tonumber(ui.claimQty:GetText()) or 1))
end

-- PLAN: the board→plan deep link — queues the craft plan for the
-- row's units in the planner; shown only when a learned recipe
-- makes the item. Rides the cacc slot (free on want/mine rows).
local function PlanBtn(r, itemID, units, right)
	local on = itemID and OR.FillRecipe(itemID) ~= nil
	r.cacc:SetShown(on)
	if not on then return end
	r.cacc.text:SetText("PLAN")
	r.cacc:ClearAllPoints()
	r.cacc:SetPoint("RIGHT", right or -56, 0)
	r.cacc:SetScript("OnClick", function()
		local n = units()
		OR.PlanFill(itemID, n)
		ui.postMsg:SetText(string.format(
			"craft plan queued for x%d — see the planner", n))
	end)
end

local function WantRow(r, e, vm)
	local o = e.want
	r.cbg:Show()
	local flags = {}
	if o._pendOp then flags[#flags + 1] = "pend:" .. o._pendOp end
	if o.mats and o.mats ~= "buyer" then
		flags[#flags + 1] = "mats:" .. o.mats end
	if not o.backed then flags[#flags + 1] = "unfunded" end
	if o.edited then flags[#flags + 1] = "edited" end
	local tag = o.poster or "?"
	if o.posterUUID == vm.me then tag = tag .. " |cff5fd35f(you)|r" end
	local left = (o.expires or 0) - time()
	if left > 0 then
		flags[#flags + 1] = string.format("%dh left",
			math.ceil(left / 3600))
	end
	r.ctxt:SetText(string.format("» %s  x%d/%d @%s ea  %s",
		tag, o.qtyFilled or 0, o.qtyTotal or 0,
		GoldText(o.pricePerUnit or 0),
		table.concat(flags, " ")))
	r.ctxt:Show()
	local mine = o.posterUUID == vm.me
	PlanBtn(r, not mine and o.itemID, function()
		return math.min(ClaimUnits(), o.remaining or ClaimUnits())
	end)
	r.claim.text:SetText(mine and "CANCEL" or "CLAIM")
	r.claim:SetWidth(48)
	r.claim:SetShown(o._pendOp ~= "cancel")
	r.claim:SetScript("OnClick", function()
		if mine then
			OR.Cancel(o.board, o.id, nil)
			OR.ReserveRelease(o.id)
			ui.postMsg:SetText("cancel staged (flush to apply)")
		else
			OR.Claim(o.board, o.id, ClaimUnits())
			ui.postMsg:SetText("claim staged (flush to apply)")
		end
		OU.Refresh()
	end)
	r:Show()
end

local function CommitRow(r, e, vm)
	local o, c = e.commit[1], e.commit[2]
	r.cbg:Show()
	local flag = c._pendOp and ("· pending " .. c._pendOp)
		or (c.accepted and "· accepted") or ""
	local mstat = OR.MatsStatus and OR.MatsStatus(c)
	if mstat then flag = flag .. " ·mats:" .. mstat end
	local stat = c.crafterStats or {}
	local res = (stat.commits_filled or 0) + (stat.commits_forced or 0)
		+ (stat.commits_expired or 0)
	local rating, rkey
	if res >= 3 then
		local pct = math.floor(
			(stat.commits_filled or 0) * 100 / res + 0.5)
		rating = pct .. "%"
		rkey = pct >= 80 and "pos" or (pct >= 50 and "warn" or "err")
	else
		rating, rkey = "new", "textDim"
	end
	rating = GM.CC(rkey) .. rating .. "|r"
	local left = (c.expires or 0) - time()
	r.ctxt:SetText(string.format("» %s%s  x%d/%d  %s  %s  %s%s",
		(GM.NameColored and GM.NameColored(c.crafter))
			or c.crafter or "?",
		c.crafterUUID == vm.me and " |cff5fd35f(you)|r" or "",
		c.unitsFilled or 0, c.units or 0, rating,
		left > 0 and string.format("%dh left",
			math.ceil(left / 3600)) or "expired",
		c.state ~= "active" and (c.state .. "  ") or "", flag))
	r.ctxt:Show()
	local mine = o.posterUUID == vm.me and c.state == "active"
		and not c._pendOp
	r.cacc:ClearAllPoints()
	r.cacc:SetPoint("RIGHT", -94, 0)
	r.cdeny:ClearAllPoints()
	r.cdeny:SetPoint("RIGHT", -50, 0)
	r.cforce:ClearAllPoints()
	r.cforce:SetPoint("RIGHT", -2, 0)
	r.cmats:ClearAllPoints()
	r.cmats:SetPoint("RIGHT", -132, 0)
	r.cacc.text:SetText("ACC")
	r.cdeny.text:SetText("DENY")
	r.cacc:SetShown(mine and not c.accepted)
	r.cdeny:SetShown(mine)
	r.cforce:SetShown(mine)
	r.cmats:SetShown(mine and o.mats == "prepaid"
		and not c.matsGot and c._pendOp ~= "mrecv")
	r.cmats:SetScript("OnClick", function()
		local ok = OR.MailMats and OR.MailMats(o, c)
		ui.postMsg:SetText(ok
			and "mats mailed — fingerprint staged on accept"
			or "mats send failed — attach items at a mailbox")
		OU.Refresh()
	end)
	r.cacc:SetScript("OnClick", function()
		OR.Accept(o.board, o.id, c.id)
		ui.postMsg:SetText("accept staged (flush to apply)")
		OU.Refresh()
	end)
	r.cdeny:SetScript("OnClick", function()
		OR.Deny(o.board, o.id, c.id)
		ui.postMsg:SetText("deny staged — no stat hit")
		OU.Refresh()
	end)
	r.cforce:SetScript("OnClick", function()
		OR.Force(o.board, o.id, c.id)
		ui.postMsg:SetText("force cancel staged — counts against vendor")
		OU.Refresh()
	end)
	r:Show()
end

local function MineRow(r, e, vm)
	local o, c = e.mine.order, e.mine.commit
	r.cbg:Show()
	local left = (c.expires or 0) - time()
	local flag = c._pendOp and ("· pending " .. c._pendOp)
		or (c.accepted and "· accepted") or ""
	local mst = OR.MatsStatus and OR.MatsStatus(c)
	if mst then flag = flag .. " ·mats:" .. mst end
	r.ctxt:SetText(string.format("» you owe x%d/%d → %s  %s  %s%s",
		c.unitsFilled or 0, c.units or 0, o.poster or "?",
		GoldText((c.unitPrice or 0) * (c.units or 0)),
		left > 0 and string.format("%dh left",
			math.ceil(left / 3600)) or "expired", flag))
	r.ctxt:Show()
	PlanBtn(r, o.itemID, function()
		return (c.units or 1) - (c.unitsFilled or 0)
	end, -72)
	r.claim.text:SetText("SEND COD")
	r.claim:SetWidth(64)
	r.claim.text:SetWidth(56)
	r.claim:Show()
	r.claim:SetScript("OnClick", function()
		if GM.MailUI and GM.MailUI.PrepareWrit then
			GM.MailUI.PrepareWrit(o.poster, o.itemID,
				(c.units or 1) - (c.unitsFilled or 0),
				c.unitPrice or 0)
		else
			GM.Print("MailUI unavailable")
		end
	end)
	r:Show()
end

local function CodRow(r, e, vm)
	local hit = e.cod
	r.cbg:Show()
	r.ctxt:SetText(string.format("» cod: %s — %s  %s%s",
		hit.sender or "?", GoldText(hit.cod or 0),
		hit.subject or "",
		hit.order and "" or "  |cffd35f5f(unmatched)|r"))
	r.ctxt:Show()
	r.cacc.text:SetText("PAY")
	r.cacc:ClearAllPoints()
	r.cacc:SetPoint("RIGHT", -46, 0)
	r.cacc:SetShown(hit.order ~= nil)
	r.cdeny.text:SetText("REJ")
	r.cdeny:ClearAllPoints()
	r.cdeny:SetPoint("RIGHT", -2, 0)
	r.cdeny:SetShown(hit.order ~= nil)
	r.cacc:SetScript("OnClick", function()
		if hit.order and OR.AcceptCOD(hit) then
			ui.postMsg:SetText("fill staged (flush to apply)")
			OR.ReserveRetire(hit.order.id, hit.cod)
		end
		OU.Refresh()
	end)
	r.cdeny:SetScript("OnClick", function()
		if hit.order and OR.RejectCOD(hit) then
			ui.postMsg:SetText("reject staged (flush to apply)")
		end
		OU.Refresh()
	end)
	r:Show()
end

local function PaintRow(r, e, vm)
	HideAll(r)
	-- specific kinds before e.item: det entries legitimately carry
	-- item for context and any future sub-row may too
	if e.sec then SecRow(r, e)
	elseif e.want then WantRow(r, e, vm)
	elseif e.commit then CommitRow(r, e, vm)
	elseif e.mine then MineRow(r, e, vm)
	elseif e.cod then CodRow(r, e, vm)
	elseif e.item then ItemRow(r, e, vm)
	elseif e.svc then SvcRow(r, e, vm) end
end

-- ---- tall detail/batch frames ----
local function DetBtn(r, j, lbl, key, fn)
	local b = r.b[j]
	b.text:SetText(lbl)
	b.text:SetTextColor(GM.RGB(key or "text"))
	b:SetScript("OnClick", fn)
	b:Show()
end

local function DetRow(r, e, vm)
	local ref = e.det
	local id = e.item
	local isSvc = not id
	local t = W.Terms(ref)
	local live = id and LiveOrder(id, vm)
	-- keyed by the live order too: the same item on another board
	-- is a different order with its own terms
	local key = live and live.id or ref
	if r._ref ~= key then
		r._ref = key
		-- a live order edits its real terms, not the staged ones
		local q = live and live.qtyTotal or t.qty
		r.qty:SetText(q and tostring(q) or "")
		r.price:SetCopper(live and live.pricePerUnit or t.price)
		r.mats.text:SetText("mats:" .. (t.mats or "buyer"))
		r.ttl:SetText(t.ttl and tostring(t.ttl) or "")
		r.note:SetText(t.note or "")
	end
	local function dirtyIfListed()
		if W.Intent(ref) then GM.db.shopDirty = true end
	end
	r.qty:SetShown(not isSvc)
	r.ttl:SetShown(not isSvc)
	r.price:Show()
	r.note:Show()
	r.qty:SetScript("OnEnterPressed", function(s)
		local v = tonumber(s:GetText())
		W.SetTerms(ref, "qty", v and v > 0 and math.floor(v) or nil)
		s:ClearFocus()
	end)
	r.ttl:SetScript("OnEnterPressed", function(s)
		local v = tonumber(s:GetText())
		W.SetTerms(ref, "ttl", v and v > 0 and v or nil)
		s:ClearFocus()
	end)
	if r.price._ref ~= ref then
		r.price._ref = ref
		for _, ge in ipairs({ r.price.g, r.price.s, r.price.c }) do
			if ge then
				ge:SetScript("OnEnterPressed", function()
					W.SetTerms(ref, "price", r.price:GetCopper())
					dirtyIfListed()
					ge:ClearFocus()
				end)
			end
		end
	end
	r.mats:SetShown(not live)
	r.mats:SetScript("OnClick", function()
		local nx = { buyer = "crafter", crafter = "prepaid",
			prepaid = "buyer" }
		local v = nx[(r.mats.text:GetText() or "")
			:gsub("^mats:", "")] or "buyer"
		r.mats.text:SetText("mats:" .. v)
		W.SetTerms(ref, "mats", v)
		dirtyIfListed()
	end)
	r.note:SetScript("OnEnterPressed", function(s)
		local v = s:GetText()
		W.SetTerms(ref, "note", v ~= "" and v or nil)
		dirtyIfListed()
		s:ClearFocus()
	end)
	r.sug:Show()
	r.sug:SetScript("OnClick", function()
		local n = tonumber(r.qty:GetText()) or tonumber(t.qty) or 1
		local sug = W.Suggest(ref, n)
		if sug and sug.price then
			if live then
				-- a live order's price field is per unit; Suggest
				-- prices the whole stack
				r.price:SetCopper(math.floor(sug.price
					/ math.max(1, n) + 0.5))
			else
				r.price:SetCopper(sug.price)
				W.SetTerms(ref, "price", sug.price)
				dirtyIfListed()
			end
			ui.postMsg:SetText(string.format(
				"suggest %s (mats %s · market %s)",
				GoldText(sug.price),
				sug.mats and GoldText(sug.mats) or "—",
				sug.market and GoldText(sug.market) or "—"))
		else
			ui.postMsg:SetText("no suggestion — no mat or market data")
		end
		OU.Refresh()
	end)
	local function fields()
		return math.max(1, math.floor(tonumber(r.qty:GetText())
				or tonumber(t.qty) or 1)),
			r.price:GetCopper() or tonumber(t.price) or 0,
			(tonumber(r.ttl:GetText()) or tonumber(t.ttl) or 24) * 3600
	end
	for j = 1, 5 do r.b[j]:Hide() end
	if live then
		r.hint:SetText(string.format("order live: %d/%d filled%s",
			live.qtyFilled or 0, live.qtyTotal or 0,
			live._pendOp and (" · pending " .. live._pendOp) or ""))
		DetBtn(r, 4, "UPDATE", "accent", function()
			local q, p = fields()
			q = q ~= live.qtyTotal and q or nil
			p = p > 0 and p ~= live.pricePerUnit and p or nil
			if q or p then
				OR.Edit(live, q, p)
				ui.postMsg:SetText("edit staged (flush to apply)")
			else
				ui.postMsg:SetText("terms unchanged")
			end
			OU.Refresh()
		end)
		DetBtn(r, 5, "CANCEL", "warn", function()
			OR.Cancel(live.board, live.id, nil)
			OR.ReserveRelease(live.id)
			ui.postMsg:SetText("cancel staged (flush to apply)")
			OU.Refresh()
		end)
	else
		local int = W.Intent(ref)
		r.hint:SetText(int and (int .. " listed — POST to go live")
			or "pick an intent")
		if not isSvc then
			DetBtn(r, 1, "BUY", "secondary", function()
				local q, p, tl = fields()
				local _, m = PostItem(id, "crafter", q, p, tl)
				ui.postMsg:SetText(m)
				OU.Refresh()
			end)
			DetBtn(r, 2, "PREPAID", "accent", function()
				local q, p, tl = fields()
				local _, m = PostItem(id, "prepaid", q, p, tl)
				ui.postMsg:SetText(m)
				OU.Refresh()
			end)
		end
		DetBtn(r, 3, "CRAFT", "pos", function()
			local _, p = fields()
			W.SetIntent(ref, "craft", {
				price = p > 0 and p or nil,
				mats = t.mats,
				note = r.note:GetText() ~= "" and r.note:GetText() or nil })
			ui.postMsg:SetText("craft listed — POST to go live")
			OU.Refresh()
		end)
		if not isSvc then
			DetBtn(r, 4, "SELL", "warn", function()
				local q, p = fields()
				W.SetIntent(ref, "sell", {
					price = p > 0 and p or nil,
					qty = q,
					note = r.note:GetText() ~= "" and r.note:GetText() or nil })
				ui.postMsg:SetText("sell listed — POST to go live")
				OU.Refresh()
			end)
		end
		if int then
			DetBtn(r, 5, "UNLIST", "textDim", function()
				W.SetIntent(ref, nil)
				ui.postMsg:SetText("unlisted — POST to push")
				OU.Refresh()
			end)
		end
	end
	r:Show()
end

local function BatchRow(r, e, vm)
	local key = e.batch
	if r._ref ~= key then
		r._ref = key
		r.qty:SetText("")
		r.ttl:SetText("")
	end
	r.qty:Show(); r.ttl:Show()
	r.price:Hide(); r.mats:Hide(); r.note:Hide(); r.sug:Hide()
	local function shared()
		return math.max(1, math.floor(tonumber(r.qty:GetText()) or 1)),
			(tonumber(r.ttl:GetText()) or 24) * 3600
	end
	local function armed(m)
		return ui.arm and time() - ui.arm.t < 5
			and ui.arm.key == key .. "|" .. m
	end
	for j = 1, 5 do r.b[j]:Hide() end
	DetBtn(r, 1, armed("crafter") and "CONFIRM?" or "ALL BUY",
		"secondary", function()
			local q, tl = shared()
			BatchPost(e, "crafter", q, tl, vm)
		end)
	DetBtn(r, 2, armed("prepaid") and "CONFIRM?" or "ALL PREPAID",
		"accent", function()
			local q, tl = shared()
			BatchPost(e, "prepaid", q, tl, vm)
		end)
	DetBtn(r, 3, "ALL CRAFT", "pos", function()
		BatchStand(e, "craft", vm)
	end)
	DetBtn(r, 4, "ALL SELL", "warn", function()
		BatchStand(e, "sell", vm)
	end)
	r.hint:SetText(#e.secItems
		.. " items · per-item suggested prices")
	r:Show()
end

local function SpinePaint(vm)
	local disp = SpineDisp(vm)
	local viewH = (ui.listP:GetHeight() or 368) - 32
	local total = 0
	for _, e in ipairs(disp) do
		total = total + ((e.det or e.batch) and DET_H
			or e.sec and SEC_H or ROW_H)
	end
	ui.scroll = math.max(0, math.min(ui.scroll or 0,
		math.max(0, total - viewH)))
	local y, ri, di = 0, 0, 0
	for _, e in ipairs(disp) do
		local h = (e.det or e.batch) and DET_H
			or e.sec and SEC_H or ROW_H
		if y + h > ui.scroll and y < ui.scroll + viewH then
			if e.det or e.batch then
				if di < DET_MAX then
					di = di + 1
					local r = ui.det[di]
					r:ClearAllPoints()
					r:SetPoint("TOPLEFT", 8, -28 - (y - ui.scroll))
					if e.det then DetRow(r, e, vm)
					else BatchRow(r, e, vm) end
				end
			elseif ri < ROWS then
				ri = ri + 1
				local r = ui.rows[ri]
				r:ClearAllPoints()
				r:SetPoint("TOPLEFT", 8, -28 - (y - ui.scroll))
				PaintRow(r, e, vm)
			end
		end
		y = y + h
		if y - ui.scroll > viewH + 60 then break end
	end
	for i = ri + 1, ROWS do ui.rows[i]:Hide() end
	for i = di + 1, DET_MAX do ui.det[i]:Hide() end
	local n = 0
	for _, e in ipairs(disp) do
		-- det entries carry item/svc for context but are not rows
		if (e.item or e.svc) and not e.det then n = n + 1 end
	end
	ui.listP.title:SetText("TRADE — " .. tostring(ui.board or "no board")
		.. " · " .. n .. " items")
	-- count corner is where the header buttons live — stay out
	ui.listP.count:SetText("")
end


local function idxSort(a, b)
	if (a.name ~= nil) ~= (b.name ~= nil) then
		return a.name ~= nil
	end
	if a.name and b.name and a.name ~= b.name then
		return a.name < b.name
	end
	-- ids can still be non-numeric strings — never let a type
	-- mismatch inside the comparator kill the whole refresh
	local an, bn = tonumber(a.id), tonumber(b.id)
	if an and bn then return an < bn end
	return tostring(a.id) < tostring(b.id)
end

-- names land async; fill unresolved entries and resort so named
-- items float above the unnamed tail.
local function FillBrowseNames(idx)
	local filled = false
	for _, e in ipairs(idx) do
		if e.lname == "" then
			local n = GM.ItemName(e.id)
			if n then
				e.name, e.lname = n, n:lower()
				filled = true
			end
		end
	end
	if filled then table.sort(idx, idxSort) end
	ui.idxNamesDirty = nil
	return filled
end

local function BrowseIndex()
	local gen = OR.Generated()
	if ui.idxGen == gen and ui.idx then
		if ui.idxNamesDirty and ui.frame:IsShown() then
			FillBrowseNames(ui.idx)
		end
		return ui.idx
	end
	local items = OR.Catalog() or {}
	local idx = {}
	for rid in pairs(items) do
		-- emits quote some numeric ids — string keys poison the
		-- sort's a.id < b.id and downstream ItemIcon calls
		local id = tonumber(rid) or rid
		local n = GM.ItemName(id)
		idx[#idx + 1] = { id = id, name = n,
			lname = (n or ""):lower() }
	end
	table.sort(idx, idxSort)
	ui.idx, ui.idxGen = idx, gen
	ui.idxNamesDirty = nil
	return idx
end

if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if not (ui and ui.idx) then return end
		if not ui.frame:IsShown() then
			ui.idxNamesDirty = true
			return
		end
		if FillBrowseNames(ui.idx) then OU.Refresh() end
	end)
end

local function PickerPaint()
	local search = ui.view == "search"
	local q = (ui.search:GetText() or ""):lower():gsub("^%s+", "")
		:gsub("%s+$", "")
	local qid = tonumber(q)
	local idx = BrowseIndex()
	local hits, matched = idx, #idx
	if q ~= "" then
		hits, matched = {}, 0
		for _, e in ipairs(idx) do
			if (e.lname ~= "" and e.lname:find(q, 1, true))
				or (qid and tostring(e.id):find(q, 1, true)) then
				matched = matched + 1
				if matched <= BROWSE_MAX then hits[matched] = e end
				if search and matched == BROWSE_MAX then break end
			end
		end
	end
	local limit = not search and q == "" and matched
		or math.min(matched, BROWSE_MAX)
	if search then
		ui.listP.title:SetText("SEARCH — pick an item"
			.. (limit > 0 and (" · " .. limit .. " match") or ""))
	else
		ui.listP.title:SetText("FIND ITEM — " .. matched
			.. (q == "" and " items" or " match"))
	end
	ui.listP.count:SetText("")
	local visible = BrowseWant()
	ui.browseScroll = math.min(ui.browseScroll, math.max(0, limit - visible))
	for i = 1, visible do
		local r = ui.browseRows[i] or MkBrowseRow(i)
		local pos = i + ui.browseScroll
		local e = pos <= limit and hits[pos]
		if e then
			r.itemID = e.id
			local icon = GM.ItemIcon(e.id)
			if icon then r.icon:SetTexture(icon) r.icon:Show()
			else r.icon:Hide() end
			r.name:SetText(e.name or ("item " .. e.id))
			r.name:SetTextColor(GM.NameColor(e.id))
			local row = GM.ItemEntry and GM.ItemEntry(e.id)
			local mkt = row and (row.mkt or row.mb or row.p)
			r.price:SetText(mkt and GoldText(mkt) .. " ea" or "—")
			r.idfs:SetText("#" .. e.id)
			r:Show()
		else r:Hide() end
	end
end

-- SEARCH view: picker state = the same catalog browse but clicks
-- fire the mesh query; results state = matched open buy orders
-- from every tracker in earshot, rendered as order rows (CLAIM
-- works — each row carries its own board)
local function SearchPaint()
	ui.searchBack:SetShown(ui.searchItem ~= nil)
	ui.search:SetShown(ui.searchItem == nil)
	if not ui.searchItem then
		PickerPaint()
		return
	end
	-- results state
	for i = 1, #ui.browseRows do ui.browseRows[i]:Hide() end
	local rows, _, age = OR.SearchRows()
	rows = rows or {}
	local name = GM.ItemNameOr(ui.searchItem)
	ui.listP.title:SetText(("SEARCH — %s · %d listings · %ds")
		:format(name, #rows, age or 0))
	ui.listP.count:SetText("")
	local visible = math.min(ROWS, BrowseWant())
	ui.browseScroll = math.min(ui.browseScroll, math.max(0, #rows - visible))
	for i = 1, visible do
		local r = ui.rows[i]
		local e = rows[i + ui.browseScroll]
		if not e then
			r:Hide()
		else
			HideAll(r)
			r:ClearAllPoints()
			r:SetPoint("TOPLEFT", 8, -44 - (i - 1) * ROW_H)
			local icon = GM.ItemIcon(ui.searchItem)
			if icon then
				r.icon:SetTexture(icon)
				r.icon:Show()
			end
			r.item:SetText("[" .. (e.board or "?") .. "] "
				.. name)
			r.item:SetTextColor(GM.NameColor(ui.searchItem))
			r.item:Show()
			local flags = {}
			if e.backed == false then flags[#flags + 1] = "unfunded" end
			r.status:SetText(string.format("x%d @%s · %s  %s",
				e.rem or 0, GoldText(e.ppu or 0),
				e.poster or "?", table.concat(flags, " ")))
			r.status:Show()
			r.claim.text:SetText("CLAIM")
			r.claim:SetWidth(48)
			r.claim:Show()
			r.claim:SetScript("OnClick", function()
				local units = math.max(1, math.floor(
					tonumber(ui.claimQty:GetText()) or 1))
				OR.Claim(e.board, e.oid, units)
				ui.postMsg:SetText("claim staged (flush to apply)")
				OU.Refresh()
			end)
			r:Show()
		end
	end
end

-- view-model for the registry's Data() pass — boards, the active
-- board's order rows (mine-aggregated when toggled), the expanded
-- flatten, reserve/inbox state. ClearAcked/ReserveSync reconcile
-- the model itself; they run HERE so the vm never reads pre-sync
-- state (the registry computes Data before Refresh)
local function Data()
	OR.ClearAcked()
	OR.ReserveSync()
	local boards = OR.Boards()
	local board = ui.board
	if not board or not has(boards, board) then
		board = boards[1]
	end
	local remote = board and OR.IsRemote(board)
	local me = OR.MyUUID()
	local orders = board and OR.Orders(board) or {}
	-- index the board by item for the spine: wants = every open
	-- order (any poster — claimable inline), mineByItem = my
	-- claims as crafter, owe = outstanding units I owe
	local wantsByItem, mineByItem, oweByItem = {}, {}, {}
	local function ikey(id) return tonumber(id) or id end
	for _, o in ipairs(orders) do
		if o.itemID then
			local w = wantsByItem[ikey(o.itemID)] or {}
			w[#w + 1] = o
			wantsByItem[ikey(o.itemID)] = w
		end
		for _, c in ipairs(o.commits or {}) do
			if c.crafterUUID == me and c.state == "active" then
				local m = mineByItem[ikey(o.itemID)] or {}
				m[#m + 1] = { order = o, commit = c }
				mineByItem[ikey(o.itemID)] = m
				oweByItem[ikey(o.itemID)] = (oweByItem[ikey(o.itemID)] or 0)
					+ ((c.units or 0) - (c.unitsFilled or 0))
			end
		end
	end
	-- mine first inside a wants list — the owner sees their own
	-- order (and its commits) before competitors
	for _, w in pairs(wantsByItem) do
		table.sort(w, function(a, b)
			local am = a.posterUUID == me and 0 or 1
			local bm = b.posterUUID == me and 0 or 1
			if am ~= bm then return am < bm end
			return tostring(a.poster) < tostring(b.poster)
		end)
	end
	local cods = OR.InboxCODs()
	local codByItem, ucods = {}, {}
	for _, hit in ipairs(cods) do
		local id = hit.order and hit.order.itemID
		if id then
			local t = codByItem[ikey(id)] or {}
			t[#t + 1] = hit
			codByItem[ikey(id)] = t
		else
			ucods[#ucods + 1] = hit
		end
	end
	return {
		boards = boards, board = board, remote = remote,
		reserve = OR.ReserveTotal(), underfunded = OR.Underfunded(),
		orders = orders, me = me,
		wantsByItem = wantsByItem, mineByItem = mineByItem,
		oweByItem = oweByItem, codByItem = codByItem,
		cods = cods, ucods = ucods,
	}
end


function OU.Refresh(vm)
	if not ui then return end
	vm = vm or Data()

	-- board buttons
	local boards = vm.boards
	ui.board = vm.board
	-- a remote board needs its snapshot asked over the tunnel —
	-- throttled inside RelayAsk (60s per board)
	if vm.remote then OR.RelayAsk(ui.board) end
	for i, b in ipairs(ui.boardBtns) do b:Hide() end
	ui.boardBtns = {}
	ui.boardBar:SetText("boards:")
	local bx = 62
	for i, b in ipairs(boards) do
		local lbl = OR.IsRemote(b) and (b .. "·") or b
		local w = 10 + #lbl * 8
		local btn = MkBtn(ui.frame, lbl, w, nil, true)
		if ui.headHost then
			btn:SetPoint("TOPLEFT", ui.headHost, "TOPLEFT", bx - 10, -4)
		else
			btn:SetPoint("TOPLEFT", bx, -27)
		end
		bx = bx + w + 6
		if b ~= ui.board then
			btn.text:SetTextColor(GM.RGB("textDim"))
		end
		local bn = b
		btn:SetScript("OnClick", function()
			ui.board = bn; ui.scroll = 0; OU.Refresh()
		end)
		ui.boardBtns[i] = btn
	end

	-- hint: reserve state + refresh semantics
	local res = vm.reserve
	local h = "live via mesh · pull reconciles"
	if res > 0 then
		h = ("reserved %s — "):format(GoldText(res)) .. h
	end
	if vm.underfunded then
		h = GM.CC("warn") .. "UNDERFUNDED RESERVES — " .. h .. "|r"
	end
	ui.hint:SetText(h)

	-- craft tabs: orders nodes vs the WritsUI panes — visibility
	-- only moves on tab change (SetVisible re-lays the tree out)
	ui.shownTab = ResolvedTab(vm)
	if ui.craftTabs then ui.craftTabs.set(ui.shownTab) end
	if ui.shownTab ~= ui.lastShownTab then
		ui.lastShownTab = ui.shownTab
		local isOrd = ui.shownTab == "orders"
		if ui.ordNodes and next(ui.ordNodes) then
			for _, n in ipairs(ui.ordNodes) do
				n:SetVisible(isOrd)
			end
		elseif ui.ordPanels then
			for _, p in ipairs(ui.ordPanels) do
				p:SetShown(isOrd)
			end
		end
		if GM.WritsUI and GM.WritsUI.SetTab then
			GM.WritsUI.SetTab(ui.shownTab)
		end
	end
	if ui.shownTab ~= "orders" then
		if GM.WritsUI and GM.WritsUI.Paint then
			GM.WritsUI.Paint(ui.shownTab, vm)
		end
		return
	end

	-- storefront spine / item browser / mesh search
	ui.modeBtn.text:SetText(VIEW_LBL[ui.view] or "BOARD")
	ui.search:SetShown(ui.view ~= "orders")
	ui.searchBack:SetShown(ui.view == "search"
		and ui.searchItem ~= nil)
	local showOrders = ui.view == "orders"
	ui.dirty:SetShown(W.ShopDirty())
	ui.claimQty:SetShown(showOrders or ui.searchItem ~= nil)
	ui.claimLbl:SetShown(showOrders or ui.searchItem ~= nil)
	if ui.view == "find" then
		for i = 1, ROWS do ui.rows[i]:Hide() end
		for i = 1, DET_MAX do ui.det[i]:Hide() end
		PickerPaint()
	elseif ui.view == "search" then
		for i = 1, ROWS do ui.rows[i]:Hide() end
		for i = 1, DET_MAX do ui.det[i]:Hide() end
		SearchPaint()
	else
		for i = 1, #ui.browseRows do ui.browseRows[i]:Hide() end
		SpinePaint(vm)
	end
end


function OU.Show()
	Build()
	ui.frame:Show()
	OU.Refresh()
end

function OU.Hide()
	if ui and ui.frame then ui.frame:Hide() end
end

function OU.Toggle()
	if ui and ui.frame and ui.frame:IsShown() then OU.Hide()
	else OU.Show() end
end

-- names/icons resolve async — repaint when a requested item lands.
-- A bulk cache-warm produces hundreds of bursts in seconds; an
-- uncoalesced refresh per burst rebuilds the whole spine each time
-- (that loop pegged the client) — collapse to one pass per window
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		GM.View.Coalesced("orders", function()
			if ui and ui.frame and ui.frame:IsShown() then
				OU.Refresh()
			end
		end)
	end)
end

GM.View.Register("orders", {
	Show = OU.Show, Hide = OU.Hide, Toggle = OU.Toggle,
	Data = Data,
	Refresh = OU.Refresh,
	IsShown = function() return ui and ui.frame and ui.frame:IsShown() end })
