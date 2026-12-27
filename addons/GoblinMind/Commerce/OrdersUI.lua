local _, GM = ...

-- Writ board window — unified storefront spine, ad-hoc post strip,
-- standing shop publish bar, and cross-board mesh search. All writes
-- stage through GM.Orders / GM.Writs into the SV queue (watcher POSTs
-- them); the visible board merges the pulled GoblinMindDB.boards
-- snapshot with the volatile mesh overlay (GM.Orders.live).

GM.OrdersUI = {}
local OU = GM.OrdersUI
local OR = GM.Orders
local W = GM.Writs
local ui

local ROWS = 22        -- warm spine row pool (grows on demand)
local BROWSEROWS = 12  -- warm mesh picker row pool
local BROWSE_MAX = 600
local CATALOGUE_CAP = 50
local DET_MAX = 3      -- tall detail/batch frames
local DET_H = 58
local DET_OFF_H = 34
local SEC_H = 22
local ROW_H = 20
local SUB_H = 20
local BATCH_H = 64
local BATCH_LARGE = 15  -- confirm spells out pacing above this

local TitledPanel = GM.Widgets.TitledPanel
local MkBtn = GM.Widgets.ActionBtn
local MkEdit = GM.Widgets.HintEdit

local GoldText = GM.MoneyShort

local function PaintPanel(f, fill, border)
	if GM.Panel then GM.Panel(f, fill, border) end
end

local function has(t, v)
	for _, x in ipairs(t) do if x == v then return true end end
	return false
end

-- intent cycle (D2): off -> buy -> prepaid -> craft -> sell -> off.
-- buy/prepaid enter a draft state and expand the detail drawer for
-- explicit confirmation before posting; craft/sell stage standing
-- terms locally until PUBLISH.
local INT_NEXT = { off = "buy", buy = "prepaid", prepaid = "craft",
	craft = "sell", sell = "off" }
local INT_LBL = { off = "—", buy = "BUY", prepaid = "PREPAID",
	craft = "CRAFT", sell = "SELL" }
local INT_COL = { off = "textDim", buy = "secondary",
	prepaid = "accent", craft = "pos", sell = "warn" }

local function ItemRef(id) return "i:" .. GM.ItemKey(id) end

local function CharName()
	return (GM.OwnName and GM.OwnName())
		or (UnitName and UnitName("player")) or "?"
end

local function CleanQuery(raw)
	local q = (raw or ""):lower():gsub("^%s+", ""):gsub("%s+$", "")
	local num = q:match("^#?(%d+)$")
	return q, num
end

local function StandingCount()
	local n = 0
	for ref in pairs(GM.db and GM.db.shopTerms or {}) do
		if W.Intent and W.Intent(ref) then n = n + 1 end
	end
	return n
end

-- mesh picker row pool grows to fit the pane — used only when the
-- [MESH] toggle is active for cross-board item queries.
local function MkBrowseRow(i)
	local r = GM.Widgets.TextRow(ui.listP, { interactive = true, w = 684, h = 18,
		itemField = "itemID",
		icon = { size = 14, x = 0 },
		cols = {
			{ key = "name", left = 20, w = 330, align = "LEFT" },
			{ key = "price", left = 358, w = 110, align = "LEFT", color = "textDim", wrap = true },
			{ key = "idfs", right = -4, size = 9, color = "textDim", wrap = true },
		} })
	r:SetPoint("TOPLEFT", 8, -28 - (i - 1) * 18)
	r:SetAction(function(s)
		if not s.itemID then return end
		if IsModifiedClick() then
			GM.Ops.Click(s.itemID)
			return
		end
		ui.searchItem = s.itemID
		OR.SearchItem(s.itemID)
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.browseRows[i] = r
	return r
end

local function BrowseWant()
	return math.max(6, GM.Widgets.FitCount(ui.listP, 28, 18, 18))
end

local function SetPostMats(val)
	ui.postMatsVal = val == "prepaid" and "prepaid" or "crafter"
	local pre = ui.postMatsVal == "prepaid"
	ui.postMats.text:SetText("mats:" .. ui.postMatsVal)
	ui.postMats.text:SetTextColor(GM.RGB(pre and "accent" or "textDim"))
	ui.postBtn.text:SetText(pre and "POST PREPAID" or "POST BUY")
end

local function Build()
	if ui then return end
	ui = {}
	local f = GM.Widgets.Window({
		name = "GoblinMindOrders", title = "WRITS",
		w = 720, h = 540, tab = "orders",
	})
	ui.frame = f

	-- ===== 1. Header Strip (20px) =====
	ui.boardBar = GM.MakeFontString(f, GM.FONT_BOLD, 10, "secondary")
	ui.boardBar:SetPoint("TOPLEFT", 12, -30)
	ui.boardBtns = {}
	ui.board = nil

	ui.refreshBtn = MkBtn(f, "REFRESH", 66, 16)
	ui.refreshBtn:SetPoint("TOPRIGHT", -12, -30)
	ui.refreshBtn:SetAction(function()
		ui.hint:SetText(OR.RefreshBoard(ui.board))
	end)

	ui.hint = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.hint:SetPoint("RIGHT", ui.refreshBtn, "LEFT", -8, 0)

	-- ===== 2. Tab Strip (18px) =====
	-- Tab key stays "orders" for saved-state compatibility; label is STOREFRONT.
	ui.tabHost = CreateFrame("Frame", nil, f)
	ui.tabHost:SetSize(210, 20)
	ui.craftTabs = GM.Widgets.PageTabs(ui.tabHost, {
		{ "shops", "SHOPS" }, { "writs", "MY WRITS" },
		{ "orders", "STOREFRONT" } }, function(key)
		OU.SetTab(key)
	end)
	local ob = ui.craftTabs and ui.craftTabs.btns and ui.craftTabs.btns.orders
	if ob then
		ob:SetWidth(84)
		if ob.text then ob.text:SetWidth(80) end
		if ob.line then ob.line:SetWidth(72) end
	end
	ui.tab = GM.db.craftTab or "auto"
	ui.ordNodes = {}

	-- ===== 3. Command & Publish Bar (30px, contMedium) =====
	local cmdBar = CreateFrame("Frame", nil, f)
	cmdBar:SetSize(700, 30)
	cmdBar:SetPoint("TOPLEFT", 10, -76)
	PaintPanel(cmdBar, "contMedium", "outlineVar")
	ui.cmdBar = cmdBar

	ui.filter = MkEdit(cmdBar, 234, "Search groups, items, or #itemID…", function()
		ui.scroll = 0
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.filter:SetPoint("LEFT", 8, 0)

	ui.filterClear = MkBtn(cmdBar, "×", 18, 16, true)
	ui.filterClear:SetPoint("LEFT", ui.filter, "RIGHT", 2, 0)
	ui.filterClear:SetAction(function()
		ui.filter:SetText("")
		ui.scroll = 0
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.filterClear:Hide()

	ui.meshBtn = MkBtn(cmdBar, "MESH", 52, 18)
	ui.meshBtn:SetPoint("LEFT", ui.filterClear, "RIGHT", 6, 0)
	ui.meshBtn:SetAction(function()
		ui.mesh = not ui.mesh
		ui.browseScroll = 0
		if not ui.mesh then ui.searchItem = nil end
		OU.Refresh()
	end)

	ui.publishBtn = MkBtn(cmdBar, "PUBLISH", 76, 20)
	ui.publishBtn:SetPoint("RIGHT", -8, 0)
	ui.publishBtn:SetAction(function() OU.Publish() end)

	ui.dirty = GM.MakeFontString(cmdBar, GM.FONT_MED, 9, "warn")
	ui.dirty:SetPoint("RIGHT", ui.publishBtn, "LEFT", -8, 0)
	ui.dirty:SetJustifyH("RIGHT")
	ui.dirty:SetWordWrap(false)
	ui.dirty:Hide()

	-- ===== 4. Ad-Hoc Post Strip (46px, contLow) =====
	local post = CreateFrame("Frame", nil, f)
	post:SetSize(700, 46)
	post:SetPoint("TOPLEFT", 10, -112)
	PaintPanel(post, "contLow", "outlineVar")
	ui.post = post

	local strip = GM.Widgets.ItemSlot(post, {
		w = 228, h = 34, icon = 26,
		nameSize = 10, subSize = 8,
		hint = "Drop item or search below…",
		onItem = function(id, link)
			GM.PlanQueue.SetItem(id, link)
			OU.SetItem(id)
		end,
	})
	strip:SetPoint("LEFT", 6, 0)
	ui.icon, ui.iconBtn = strip.icon, strip.iconBtn
	ui.itemName, ui.itemSub = strip.name, strip.sub

	ui.postQty = MkEdit(post, 38, "qty")
	ui.postQty:SetPoint("LEFT", 240, 0)
	ui.postQty:SetText("1")

	ui.postPrice = GM.Widgets.GoldEdit(post, 116)
	ui.postPrice:SetPoint("LEFT", ui.postQty, "RIGHT", 6, 0)

	ui.postTtl = MkEdit(post, 36, "hrs")
	ui.postTtl:SetPoint("LEFT", ui.postPrice, "LEFT",
		(ui.postPrice.effW or 116) + 6, 0)
	ui.postTtl:SetText("24")

	ui.postMatsVal = "crafter"
	ui.postMats = MkBtn(post, "mats:crafter", 82, 18, true)
	ui.postMats:SetPoint("LEFT", ui.postTtl, "RIGHT", 6, 0)
	ui.postMats:SetAction(function()
		SetPostMats(ui.postMatsVal == "prepaid" and "crafter" or "prepaid")
	end)

	ui.postClear = MkBtn(post, "×", 18, 18, true)
	ui.postClear:SetPoint("RIGHT", -6, 0)
	ui.postClear:SetAction(function()
		OU.SetItem(nil)
		ui.postQty:SetText("1")
		if ui.postPrice.SetCopper then ui.postPrice:SetCopper(nil) end
		ui.postTtl:SetText("24")
		SetPostMats("crafter")
		ui.postMsg:SetText("")
	end)

	ui.postBtn = MkBtn(post, "POST BUY", 86, 20)
	ui.postBtn:SetPoint("RIGHT", ui.postClear, "LEFT", -4, 0)
	ui.postBtn:SetAction(function() OU.Post() end)
	SetPostMats("crafter")
	OU.SetItem(nil)

	-- ===== 5. Storefront Spine Panel (fill) =====
	local list = TitledPanel(f, "STOREFRONT", 10, -164, 700, 354)
	ui.listP = list
	list:SetClipsChildren(true)
	list:EnableMouseWheel(true)
	list:SetScript("OnMouseWheel", function(_, d)
		if ui.mesh then
			ui.browseScroll = math.max(0,
				(ui.browseScroll or 0) - d * 3)
		else
			ui.scroll = math.max(0, (ui.scroll or 0) - d * 40)
		end
		OU.Refresh()
	end)
	ui.scroll = 0
	ui.browseScroll = 0
	ui.mesh = false
	ui.searchItem = nil
	ui.open = nil     -- expanded ref ("i:<id>" | "s:<id>" | custom)
	ui.fold = {}      -- section key -> collapsed
	ui.batch = {}     -- section key -> batch row open
	ui.batchTerms = {} -- section key -> { qty=, ttl= } shared field text
	ui.draft = {}     -- ref -> "buy" | "prepaid" (unconfirmed draft)
	ui.arm = nil      -- {key=, mats=, board=} batch post awaiting confirm
	ui.secKeys = {}   -- last rendered section keys for collapse-all

	ui.collapseBtn = MkBtn(list, "COLLAPSE", 62, 13)
	ui.collapseBtn:SetPoint("TOPRIGHT", -4, -2)
	ui.collapseBtn:SetAction(function()
		local anyOpen = false
		for _, k in ipairs(ui.secKeys or {}) do
			if not ui.fold[k] then anyOpen = true break end
		end
		for _, k in ipairs(ui.secKeys or {}) do
			ui.fold[k] = anyOpen or nil
		end
		if anyOpen then ui.arm = nil end
		ui.scroll = 0
		OU.Refresh()
	end)

	ui.claimQty = MkEdit(list, 34, "units")
	ui.claimQty:SetPoint("TOPRIGHT", ui.collapseBtn, "TOPLEFT", -8, -1)
	ui.claimQty:SetText("1")
	ui.claimLbl = GM.MakeFontString(list, GM.FONT, 9, "textDim")
	ui.claimLbl:SetPoint("RIGHT", ui.claimQty, "LEFT", -4, -1)
	ui.claimLbl:SetText("Claim qty:")
	ui.listP.title:SetWidth(360)
	ui.listP.title:SetWordWrap(false)

	ui.emptyHint = GM.MakeFontString(list, GM.FONT, 10, "textDim")
	ui.emptyHint:SetPoint("CENTER", list, "CENTER", 0, 0)
	ui.emptyHint:SetText("Drop an item above or search the catalogue to start trading.")
	ui.emptyHint:Hide()

	ui.searchBack = MkBtn(list, "« ITEMS", 60, 13)
	ui.searchBack:SetPoint("BOTTOMLEFT", 6, 3)
	ui.searchBack:SetAction(function()
		ui.searchItem = nil
		ui.browseScroll = 0
		OU.Refresh()
	end)
	ui.searchBack:Hide()
	ui.browseRows = {}
	for i = 1, BROWSEROWS do MkBrowseRow(i):Hide() end

	-- shared 684px spine row pool: section headers (22px), item/service
	-- rows (20px), nested sub-rows (20px), and overflow hint rows
	ui.rows = {}
	function ui.MakeRow(i)
		local r = GM.Widgets.Row(list, { w = 684, h = ROW_H })
		r.cbg = r:CreateTexture(nil, "BACKGROUND")
		r.cbg:SetAllPoints()
		r.cbg:SetColorTexture(GM.RGB("contLow"))
		r.cbg:Hide()
		r.div = r:CreateTexture(nil, "BORDER")
		r.div:SetHeight(1)
		r.div:SetPoint("BOTTOMLEFT", 0, 0)
		r.div:SetPoint("BOTTOMRIGHT", 0, 0)
		r.div:SetColorTexture(GM.RGB("outlineVar"))
		r.div:Hide()
		r.rail = r:CreateTexture(nil, "ARTWORK")
		r.rail:SetSize(2, SUB_H)
		r.rail:SetPoint("LEFT", 18, 0)
		r.rail:Hide()
		r.fold = MkBtn(r, "▸", 16, 16, true)
		r.fold:SetPoint("LEFT", 0, 0)
		-- bordered intent cycle pill (x=18..80, 62x16)
		r.intent = GM.Widgets.Button(r, { w = 62, h = 16,
			size = 9, textColor = "textDim" })
		PaintPanel(r.intent, "contLowest", "outlineVar")
		r.intent.text:SetWidth(58)
		r.intent.text:SetWordWrap(false)
		r.intent.text:SetText("—")
		r.intent:SetPoint("LEFT", 18, 0)
		-- item icon (x=86..100, 14x14)
		r.icon = r:CreateTexture(nil, "ARTWORK")
		r.icon:SetSize(14, 14)
		r.icon:SetPoint("LEFT", 86, 0)
		-- clickable name hit area (x=104..298, w=194)
		r.nameBtn = GM.Widgets.Button(r, { w = 194, h = ROW_H, size = 10 })
		r.nameBtn:SetPoint("LEFT", 104, 0)
		r.nameBtn.text:Hide()
		r.item = GM.MakeFontString(r, GM.FONT, 10, "text")
		r.item:SetPoint("LEFT", 104, 0)
		r.item:SetWidth(194)
		r.item:SetWordWrap(false)
		r.item:SetJustifyH("LEFT")
		-- one-line status (x=304..614, w=310)
		r.status = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.status:SetPoint("LEFT", 304, 0)
		r.status:SetWidth(310)
		r.status:SetWordWrap(false)
		r.status:SetJustifyH("LEFT")
		-- right activity pill (x=618..682, w=64)
		r.actPill = GM.MakeFontString(r, GM.FONT_MED, 9, "textDim")
		r.actPill:SetPoint("RIGHT", -4, 0)
		r.actPill:SetWidth(64)
		r.actPill:SetWordWrap(false)
		r.actPill:SetJustifyH("RIGHT")
		r.claim = MkBtn(r, "CLAIM", 52, 16)
		r.claim:SetPoint("RIGHT", -4, 0)
		-- section-header pieces (SEC_H = 22px)
		r.secBtn = GM.Widgets.Button(r, { w = 412, h = SEC_H, size = 10 })
		r.secBtn:SetPoint("LEFT", 18, 0)
		r.secBtn.text:Hide()
		r.sec = GM.MakeFontString(r, GM.FONT_BOLD, 10, "secondary")
		r.sec:SetPoint("LEFT", 18, 0)
		r.sec:SetWidth(412)
		r.sec:SetWordWrap(false)
		r.sec:SetJustifyH("LEFT")
		r.secSum = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.secSum:SetPoint("LEFT", 436, 0)
		r.secSum:SetWidth(172)
		r.secSum:SetWordWrap(false)
		r.secSum:SetJustifyH("RIGHT")
		r.gact = MkBtn(r, "BATCH", 66, 16)
		r.gact:SetPoint("RIGHT", -4, 0)
		-- nested sub-row elements (SUB_H = 20px)
		r.prefix = GM.MakeFontString(r, GM.FONT_BOLD, 9, "secondary")
		r.prefix:SetPoint("LEFT", 24, 0)
		r.prefix:SetWidth(40)
		r.prefix:SetWordWrap(false)
		r.prefix:SetJustifyH("LEFT")
		r.ctxt = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.ctxt:SetPoint("LEFT", 68, 0)
		r.ctxt:SetWidth(406)
		r.ctxt:SetWordWrap(false)
		r.ctxt:SetJustifyH("LEFT")
		r.cforce = MkBtn(r, "FORCE", 46, 16)
		r.cdeny = MkBtn(r, "DENY", 42, 16)
		r.cacc = MkBtn(r, "ACCEPT", 56, 16)
		r.cmats = MkBtn(r, "MAIL MATS", 74, 16)
		ui.rows[i] = r
	end
	for i = 1, ROWS do ui.MakeRow(i) end

	-- tall detail/batch frames (DET_H = 58px, BATCH_H = 64px)
	ui.det = {}
	function ui.MakeDet(i)
		local r = GM.Widgets.Row(list, { w = 684, h = DET_H })
		r.bg = r:CreateTexture(nil, "BACKGROUND")
		r.bg:SetAllPoints()
		r.bg:SetColorTexture(GM.RGB("contLowest"))
		r.rail = r:CreateTexture(nil, "ARTWORK")
		r.rail:SetSize(2, DET_H)
		r.rail:SetPoint("LEFT", 18, 0)
		r.rail:SetColorTexture(GM.RGB("outlineVar"))
		-- batch terms live per section, not in the pooled frame, so a
		-- scroll can't reset them; an open confirm re-quotes as you type
		local function batchChanged()
			local bt = r._batch
			if not bt then return end
			bt.qty, bt.ttl = r.qty:GetText(), r.ttl:GetText()
			if ui.arm then OU.Refresh() end
		end
		r.qty = MkEdit(r, 44, "qty", batchChanged)
		r.qty:SetPoint("TOPLEFT", 28, -6)
		r.price = GM.Widgets.GoldEdit(r, 116)
		r.price:SetPoint("LEFT", r.qty, "RIGHT", 6, 0)
		r.ttl = MkEdit(r, 40, "hrs", batchChanged)
		-- GoldEdit paints wider than its declared w — anchor off
		-- effW or the next field overlaps the copper box
		r.ttl:SetPoint("LEFT", r.price, "LEFT",
			(r.price.effW or 116) + 8, 0)
		r.mats = MkBtn(r, "mats:buyer", 92, 16, true)
		r.mats:SetPoint("LEFT", r.ttl, "RIGHT", 6, 0)
		r.note = MkEdit(r, 148, "note…")
		r.note:SetPoint("LEFT", r.mats, "RIGHT", 6, 0)
		r.sug = MkBtn(r, "SUGGEST", 62, 16)
		r.sug:SetPoint("LEFT", r.note, "RIGHT", 6, 0)
		r.b = {}
		for j = 1, 5 do
			local b = MkBtn(r, "", 76, 16)
			b:SetPoint("BOTTOMLEFT", 28 + (j - 1) * 82, 6)
			r.b[j] = b
		end
		r.hint = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.hint:SetPoint("BOTTOMLEFT", 28 + 5 * 82 + 6, 8)
		r.hint:SetWidth(236)
		r.hint:SetWordWrap(false)
		r.hint:SetJustifyH("LEFT")
		r.meta = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.meta:SetWordWrap(false)
		r.meta:SetJustifyH("LEFT")
		r.meta:Hide()
		r.qtyLbl = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.qtyLbl:SetPoint("TOPLEFT", 28, -10)
		r.qtyLbl:SetText("Qty")
		r.qtyLbl:Hide()
		r.ttlLbl = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.ttlLbl:SetPoint("TOPLEFT", 104, -10)
		r.ttlLbl:SetText("TTL hrs")
		r.ttlLbl:Hide()
		ui.det[i] = r
	end
	for i = 1, DET_MAX do ui.MakeDet(i) end

	-- ===== 6. Feedback Footer Strip (14px) =====
	local foot = CreateFrame("Frame", nil, f)
	foot:SetSize(700, 14)
	foot:SetPoint("BOTTOMLEFT", 10, 8)
	ui.footHost = foot
	ui.postMsg = GM.MakeFontString(foot, GM.FONT, 9, "textDim")
	ui.postMsg:SetPoint("LEFT", 2, 0)
	ui.postMsg:SetPoint("RIGHT", -2, 0)
	ui.postMsg:SetJustifyH("LEFT")
	ui.postMsg:SetWordWrap(false)

	if GM.WritsUI then
		ui.shopsP, ui.writsP = GM.WritsUI.Build(f)
	end

	-- ============ GoblinUI managed layout ============
	local u = GM.ui
	if u then
		local head = CreateFrame("Frame", nil, f)
		ui.headHost = head
		ui.boardBar:ClearAllPoints()
		ui.boardBar:SetPoint("TOPLEFT", head, "TOPLEFT", 2, -4)
		ui.refreshBtn:ClearAllPoints()
		ui.refreshBtn:SetPoint("TOPRIGHT", head, "TOPRIGHT", -2, -2)
		ui.hint:ClearAllPoints()
		ui.hint:SetPoint("RIGHT", ui.refreshBtn, "LEFT", -8, 0)
		local root = u:AttachRoot(f, { direction = "column", gap = 6,
			pad = { top = 26, left = 10, right = 10, bottom = 8 } })
		root:Add(u:Adopt(head), { width = "fill", height = 20 })
		root:Add(u:Adopt(ui.tabHost), { width = "fill", height = 18 })
		local cmdN = u:Adopt(cmdBar)
		root:Add(cmdN, { width = 700, height = 30 })
		local postN = u:Adopt(post)
		root:Add(postN, { width = 700, height = 46 })
		local listN = u:Adopt(list)
		root:Add(listN, { width = "fill", height = "fill" })
		local footN = u:Adopt(foot)
		root:Add(footN, { width = "fill", height = 14 })
		ui.ordNodes = { cmdN, postN, listN, footN }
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
		ui.tabHost:SetPoint("TOPLEFT", 12, -50)
		ui.ordPanels = { cmdBar, post, list, foot }
	end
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
	local prev = ui.itemID
	ui.itemID = itemID
	ui.iconBtn.itemID = itemID
	if not itemID then
		ui.icon:Hide()
		ui.itemName:SetText(GM.CC("textDim")
			.. "Drop item or search below…|r")
		ui.itemSub:SetText("")
		return
	end
	local icon = C_Item and C_Item.GetItemIconByID
		and C_Item.GetItemIconByID(itemID)
	if not icon and GetItemInfo then
		icon = select(10, GetItemInfo(itemID))
	end
	if icon then ui.icon:SetTexture(icon) ui.icon:Show()
	else ui.icon:Hide() end
	ui.itemName:SetText(GM.ItemNameOr(itemID))
	ui.itemName:SetTextColor(GM.NameColor(itemID))
	local row = GM.ItemEntry and GM.ItemEntry(itemID)
	local mkt = row and (row.mkt or row.mb or row.p)
	ui.itemSub:SetText(mkt
		and ("mkt " .. GoldText(mkt))
		or "no market data")
	if ui.postPrice and ui.postPrice.SetCopper then
		local cur = ui.postPrice.GetCopper and ui.postPrice:GetCopper()
		if itemID ~= prev then
			ui.postPrice:SetCopper(mkt and mkt > 0 and mkt or nil)
		elseif mkt and mkt > 0 and (not cur or cur <= 0) then
			ui.postPrice:SetCopper(mkt)
		end
	end
end

local PostItem   -- fwd: defined with the term helpers below

-- Ad-hoc Post Strip CTA: strictly posts a real buy/prepaid order for
-- the slotted item — never publishes standing craft/sell intents.
function OU.Post()
	if not ui.board then
		ui.postMsg:SetText("no board — join one first (/goblin board <name>)")
		return
	end
	if not ui.itemID then
		ui.postMsg:SetText("drop an item or pick a search match first")
		return
	end
	local qty = math.max(1, math.floor(tonumber(ui.postQty:GetText()) or 1))
	local ppu = ui.postPrice and ui.postPrice.GetCopper
		and ui.postPrice:GetCopper() or nil
	local hrs = tonumber(ui.postTtl:GetText()) or 24
	local ttl = math.max(1, hrs) * 3600
	local _, m = PostItem(ui.itemID, ui.postMatsVal or "crafter", qty, ppu, ttl)
	ui.postMsg:SetText(m or "post failed")
	OU.Refresh()
end

-- Flush only user-modified uncommitted edits in open Craft/Sell drawers
-- before publishing so clicking PUBLISH without pressing Enter never pushes
-- stale terms, while unedited drawers (and batch drawers) never overwrite
-- externally set values (e.g. bulk ALL SELL / ALL CRAFT prices).
local function FlushStandingDrawers()
	if not (ui.det and W.Intent and W.SetTerms) then return end
	for _, r in ipairs(ui.det) do
		local ref = r:IsShown() and r._itemRef
		local int = ref and W.Intent(ref)
		if (int == "craft" or int == "sell") and not ui.draft[ref] then
			if r.price and r.price:IsShown() then
				local p = r.price:GetCopper() or 0
				if p ~= (r._initP or 0) then
					W.SetTerms(ref, "price", p > 0 and p or nil)
					r._initP = p
				end
			end
			if r.qty and r.qty:IsShown() then
				local qt = r.qty:GetText() or ""
				if qt ~= (r._initQ or "") then
					local q = tonumber(qt)
					W.SetTerms(ref, "qty", q and q > 0 and math.floor(q) or nil)
					r._initQ = qt
				end
			end
			if r.note and r.note:IsShown() then
				local nt = r.note:GetText() or ""
				if nt ~= (r._initN or "") then
					W.SetTerms(ref, "note", nt ~= "" and nt or nil)
					r._initN = nt
				end
			end
		end
	end
end

-- Command Bar PUBLISH CTA: strictly publishes standing craft/sell
-- roster intents — never posts buy orders.
function OU.Publish()
	if not ui.board then
		ui.postMsg:SetText("no board — join one first (/goblin board <name>)")
		return
	end
	if ui.tab == "auto" then ui.tab = "orders" end
	FlushStandingDrawers()
	local rid = W.Publish(ui.board)
	ui.postMsg:SetText(rid and ("publish staged " .. rid
		.. " — live on mesh + next flush") or "publish failed")
	OU.Refresh()
end

-- ============ catalogue index (shared by inline tail + mesh) ============

local function idxSort(a, b)
	if (a.name ~= nil) ~= (b.name ~= nil) then
		return a.name ~= nil
	end
	if a.name and b.name and a.name ~= b.name then
		return a.name < b.name
	end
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
		local id = GM.ItemKey(rid)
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

-- ============ storefront spine ============

local function LiveOrder(id, vm)
	local want = GM.ItemKey(id)
	for _, o in ipairs(vm.orders) do
		if GM.ItemKey(o.itemID) == want
				and o.posterUUID == vm.me then return o end
	end
end

local function RowIntent(id, vm)
	local o = LiveOrder(id, vm)
	if o then
		return (o.mats == "prepaid") and "prepaid" or "buy", o, false
	end
	local ref = ItemRef(id)
	if ui and ui.draft and ui.draft[ref] then
		return ui.draft[ref], nil, true
	end
	return (W.Intent and W.Intent(ref)) or "off", nil, false
end

local function MarketPpu(id)
	local e = GM.ItemEntry and GM.ItemEntry(id)
	return e and (e.mkt or e.mb or e.p) or 0
end

-- suggested price first, then the market anchor; 0 = unpriced
local function AutoPpu(id, ref, qty)
	local sug = W.Suggest and W.Suggest(ref, qty)
	local ppu = sug and sug.price
		and math.floor(sug.price / qty + 0.5) or 0
	return ppu > 0 and ppu or MarketPpu(id)
end

-- posting terms: stored fields first, then the auto price —
-- a buy order without a price is meaningless, so callers gate on 0
local function ItemPpu(id, ref, qty)
	local t = W.Terms and W.Terms(ref) or {}
	local ppu = tonumber(t.price) or 0
	return ppu > 0 and ppu or AutoPpu(id, ref, qty)
end

PostItem = function(id, mats, qty, ppu, ttl)
	local ref = ItemRef(id)
	local t = W.Terms and W.Terms(ref) or {}
	qty = qty or math.max(1, math.floor(tonumber(t.qty) or 1))
	ppu = (ppu and ppu > 0) and ppu or ItemPpu(id, ref, qty)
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
	if rid then
		ui.draft[ref] = nil
		if OR.PurseCovers and not OR.PurseCovers(0) then
			return rid, GM.CC("warn") .. "posted " .. rid
				.. " — UNDERFUNDED (purse < reserves)|r"
		end
	end
	return rid, rid and ("posted " .. rid
		.. " — live on mesh + next flush") or "post failed"
end

-- Safe intent-badge click: stepping onto buy/prepaid enters a draft
-- state and opens the detail drawer without auto-posting a live order.
-- Continuing to click advances through craft/sell (staged) and back to off.
local function CycleItem(id, vm)
	local ref = ItemRef(id)
	local o = LiveOrder(id, vm)
	if o then
		if ui.open == ref then ui.open = nil else ui.open = ref end
		OU.Refresh()
		return
	end
	local cur = ui.draft[ref] or (W.Intent and W.Intent(ref)) or "off"
	local nx = INT_NEXT[cur] or "off"
	if nx == "buy" or nx == "prepaid" then
		ui.draft[ref] = nx
		ui.open = ref
		ui.postMsg:SetText(nx .. " draft — review terms and click POST "
			.. (nx == "prepaid" and "PREPAID" or "BUY"))
	elseif nx == "off" then
		ui.draft[ref] = nil
		W.SetIntent(ref, nil)
		ui.postMsg:SetText("unlisted — click PUBLISH to push")
	else
		ui.draft[ref] = nil
		local t = W.Terms and W.Terms(ref) or {}
		local opts = {}
		if not t.price and W.Suggest then
			local sug = W.Suggest(ref, 1)
			opts.price = sug and sug.price
		end
		W.SetIntent(ref, nx, opts)
		ui.postMsg:SetText(nx .. " staged — click PUBLISH to go live")
	end
	OU.Refresh()
end

-- batch eligibility for buy/prepaid (pure): live orders and standing
-- listings are never double-posted, unpriced items are skipped.
-- Prices are always auto — a stored price is the item's craft/sell
-- term, not a bid. quote = resolve real per-item prices and reserve;
-- without it any market anchor counts as priced, since Suggest walks
-- the recipe scan and the drawer repaints on every scroll tick.
local function BatchPlan(items, qty, vm, quote)
	local plan = { posts = {}, reserve = 0,
		live = 0, listed = 0, unpriced = 0 }
	local live = {}
	for _, o in ipairs(vm.orders) do
		if o.itemID and o.posterUUID == vm.me then
			live[GM.ItemKey(o.itemID)] = true
		end
	end
	for _, id in ipairs(items) do
		local ref = ItemRef(id)
		if live[GM.ItemKey(id)] then
			plan.live = plan.live + 1
		elseif W.Intent and W.Intent(ref) then
			plan.listed = plan.listed + 1
		else
			local ppu = quote and 0 or MarketPpu(id)
			if ppu <= 0 then ppu = AutoPpu(id, ref, qty) end
			if ppu > 0 then
				plan.posts[#plan.posts + 1] = { id = id, ref = ref, ppu = ppu }
				plan.reserve = plan.reserve + ppu * qty
			else
				plan.unpriced = plan.unpriced + 1
			end
		end
	end
	return plan
end

local function BatchBreakdown(plan)
	local parts = { #plan.posts .. " ready" }
	if plan.unpriced > 0 then
		parts[#parts + 1] = plan.unpriced .. " unpriced skipped"
	end
	if plan.live > 0 then
		parts[#parts + 1] = plan.live .. " already live skipped"
	end
	if plan.listed > 0 then
		parts[#parts + 1] = plan.listed .. " listed skipped"
	end
	return table.concat(parts, " · ")
end

-- ALL BUY / ALL PREPAID only open the inline confirm; nothing posts
-- until its CONFIRM button runs BatchPost with the quoted plan.
local function BatchArm(e, mats, qty, vm)
	if not ui.board then
		ui.postMsg:SetText("no board — join one first")
		return
	end
	local plan = BatchPlan(e.secItems, qty, vm, true)
	if #plan.posts == 0 then
		ui.postMsg:SetText("nothing to post — " .. BatchBreakdown(plan))
		return
	end
	ui.arm = { key = e.batch, mats = mats, board = ui.board }
	OU.Refresh()
end

local function BatchPost(plan, board, mats, qty, ttl)
	ui.arm = nil
	local posted, deferred = 0, 0
	-- every staged op refreshes the view; hold repaints for the loop
	ui.posting = true
	local ok, err = pcall(function()
		for _, p in ipairs(plan.posts) do
			ui.draft[p.ref] = nil
			if OR.Post(board, p.id, qty, p.ppu, ttl, nil, mats) then
				posted = posted + 1
			else
				deferred = deferred + 1
			end
		end
	end)
	ui.posting = nil
	local msg = string.format("posted %d %s order%s — live on mesh + next flush",
		posted, mats == "prepaid" and "PREPAID" or "BUY",
		posted == 1 and "" or "s")
	if deferred > 0 then
		-- a remote board without relay creds queues ops behind register
		msg = deferred .. " orders waiting on relay registration"
	elseif OR.Underfunded() then
		msg = GM.CC("warn") .. msg .. " — UNDERFUNDED (purse < reserves)|r"
	end
	ui.postMsg:SetText(msg)
	OU.Refresh()
	if not ok then error(err, 0) end
end

-- standing batch: stages locally, PUBLISH pushes. A price the player
-- already set on the item survives; items already at this intent keep
-- all their terms. No price found still lists, as negotiable.
local function BatchStand(e, kind, qty, vm)
	local n, skipped = 0, 0
	for _, id in ipairs(e.secItems) do
		local ref = ItemRef(id)
		local ppu = ItemPpu(id, ref, 1)
		if LiveOrder(id, vm) or W.Intent(ref) == kind then
			skipped = skipped + 1
		else
			ui.draft[ref] = nil
			W.SetIntent(ref, kind, { qty = kind == "sell" and qty or nil })
			-- set apart: a nil in opts would leave a stored 0 behind
			W.SetTerms(ref, "price", ppu > 0 and ppu or nil)
			n = n + 1
		end
	end
	local skip = skipped > 0
		and (" (" .. skipped .. " skipped — live or already listed)") or ""
	ui.postMsg:SetText(n > 0 and string.format(
		"%d item%s staged as %s — click PUBLISH to go live%s",
		n, n == 1 and "" or "s", kind:upper(), skip)
		or "nothing to stage" .. skip)
	OU.Refresh()
end

-- drops drafts and standing listings; live orders need their own cancel
local function BatchClear(e, vm)
	local n, live = 0, 0
	for _, id in ipairs(e.secItems) do
		local ref = ItemRef(id)
		if LiveOrder(id, vm) then live = live + 1 end
		ui.draft[ref] = nil
		if W.Intent(ref) then
			W.SetIntent(ref, nil)
			n = n + 1
		end
	end
	ui.postMsg:SetText((n > 0
		and (n .. " unlisted — click PUBLISH to push")
		or "drafts cleared — nothing was listed")
		.. (live > 0 and (" (" .. live .. " live kept)") or ""))
	OU.Refresh()
end

-- collapsed-row status line: order progress, price, owed work, claims
local function ItemStatus(id, vm, isCatalog)
	local parts = {}
	local o = LiveOrder(id, vm)
	if o then
		parts[#parts + 1] = string.format("%d/%d (+%d)",
			o.qtyFilled or 0, o.qtyTotal or 0, o.remaining or 0)
		if o.pricePerUnit and o.pricePerUnit > 0 then
			parts[#parts + 1] = "@" .. GoldText(o.pricePerUnit)
		end
		local ncm = #(o.commits or {})
		if ncm > 0 then parts[#parts + 1] = ncm .. " claims" end
	end
	local owe = vm.oweByItem[id]
	if owe then parts[#parts + 1] = "you owe x" .. owe end
	local ref = ItemRef(id)
	if not o and W.Intent and W.Intent(ref) then
		local p = (W.Terms and W.Terms(ref) or {}).price
		parts[#parts + 1] = (p and p > 0)
			and ("@" .. GoldText(p)) or "unpriced"
	elseif not o and isCatalog then
		local e = GM.ItemEntry and GM.ItemEntry(id)
		local mkt = e and (e.mkt or e.mb or e.p)
		parts[#parts + 1] = mkt and ("mkt " .. GoldText(mkt)) or "—"
		parts[#parts + 1] = "#" .. tostring(id)
	end
	return table.concat(parts, " · ")
end

local function ActivityPill(id, vm)
	local cods = vm.codByItem[id]
	if cods and #cods > 0 then
		return #cods > 1 and (#cods .. " COD") or "COD", "warn"
	end
	local nw = 0
	for _, w in ipairs(vm.wantsByItem[id] or {}) do
		if w.posterUUID ~= vm.me then nw = nw + 1 end
	end
	if nw > 0 then
		return nw .. (nw == 1 and " want" or " wants"), "secondary"
	end
	if LiveOrder(id, vm) then
		return "LIVE", "pos"
	end
	if W.Intent and W.Intent(ItemRef(id)) and not W.ShopDirty() then
		return "LIVE", "pos"
	end
	return "", "textDim"
end

-- format active-intent summary for a group section header
local function GroupSummary(vis, vm)
	local counts = { craft = 0, sell = 0, buy = 0, prepaid = 0 }
	for _, id in ipairs(vis) do
		local int, _, isDraft = RowIntent(id, vm)
		if not isDraft and counts[int] then
			counts[int] = counts[int] + 1
		end
	end
	local parts = { tostring(#vis) }
	if counts.craft > 0 then parts[#parts + 1] = counts.craft .. " craft" end
	if counts.sell > 0 then parts[#parts + 1] = counts.sell .. " sell" end
	if counts.buy > 0 then parts[#parts + 1] = counts.buy .. " buy" end
	if counts.prepaid > 0 then parts[#parts + 1] = counts.prepaid .. " prepaid" end
	return table.concat(parts, " · ")
end

-- pure display-list construction: sections -> item rows -> expanded
-- detail + wants + commits + claims + CODs + dynamic catalogue tail
local function SpineDisp(vm)
	local disp = {}
	local secKeys = {}
	local function nameOf(id) return GM.ItemNameOr(id) end
	local filter, filterNum = CleanQuery(ui.filter:GetText())
	local function matchItem(id)
		if filter == "" then return true end
		if nameOf(id):lower():find(filter, 1, true) then return true end
		if filterNum and tostring(id):find(filterNum, 1, true) then return true end
		return false
	end
	local function matchName(n)
		return filter == "" or tostring(n):lower()
			:find(filter, 1, true) ~= nil
	end
	local emitted = {}
	local function emitItem(id, isCatalog)
		id = GM.ItemKey(id)
		if emitted[id] then return end
		emitted[id] = true
		local ref = ItemRef(id)
		disp[#disp + 1] = { item = id, ref = ref, catalog = isCatalog }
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
	local function emitSec(key, label, items, depth, batchable, summary, groupMatch, extraN)
		local vis, seenIt = {}, {}
		for _, id in ipairs(items) do
			id = GM.ItemKey(id)
			if not seenIt[id] and (groupMatch or matchItem(id)) then
				seenIt[id] = true
				vis[#vis + 1] = id
			end
		end
		local total = #vis + (extraN or 0)
		if filter ~= "" and total == 0 and not groupMatch then return end
		secKeys[#secKeys + 1] = key
		disp[#disp + 1] = { sec = key, label = label, n = total,
			depth = depth or 0, batchable = batchable,
			summary = summary or GroupSummary(vis, vm) }
		if ui.fold[key] then return end
		if batchable and ui.batch[key] then
			disp[#disp + 1] = { batch = key, secItems = vis }
		end
		table.sort(vis, function(a, b) return nameOf(a) < nameOf(b) end)
		for _, id in ipairs(vis) do emitItem(id) end
	end

	-- 1. OPEN (Pinned Pseudo-Group #1): ungrouped items (incl. explicit
	-- Base Group members, since Base Group never renders) with live wants,
	-- active claims, inbound CODs, standing intents, or active drafts
	local function userGroup(id)
		local g = GM.Groups.GroupForItem and GM.Groups.GroupForItem(id)
		if g and g ~= "Base Group" then return g end
		return nil
	end
	local open, seen = {}, {}
	local function openAdd(id)
		id = id and GM.ItemKey(id)
		if id and not seen[id] and not userGroup(id) then
			seen[id] = true
			open[#open + 1] = id
		end
	end
	for id in pairs(vm.wantsByItem) do openAdd(id) end
	for id in pairs(vm.mineByItem) do openAdd(id) end
	for id in pairs(vm.codByItem) do openAdd(id) end
	for ref in pairs(GM.db and GM.db.shopTerms or {}) do
		local id = tonumber(tostring(ref):match("^i:(%d+)$") or "")
		if id and W.Intent and W.Intent(ref) then openAdd(id) end
	end
	for ref in pairs(ui.draft or {}) do
		local id = tonumber(tostring(ref):match("^i:(%d+)$") or "")
		if id then openAdd(id) end
	end
	if #open > 0 or #vm.ucods > 0 then
		local ucodVis = {}
		for _, hit in ipairs(vm.ucods) do
			if filter == "" or matchName(hit.sender)
					or matchName(hit.subject) then
				ucodVis[#ucodVis + 1] = hit
			end
		end
		local openWants, openCods = 0, #vm.ucods
		for _, id in ipairs(open) do
			openWants = openWants + #(vm.wantsByItem[id] or {})
			openCods = openCods + #(vm.codByItem[id] or {})
		end
		local sumParts = {}
		if openWants > 0 then
			sumParts[#sumParts + 1] = openWants
				.. (openWants == 1 and " want" or " wants")
		end
		if openCods > 0 then
			sumParts[#sumParts + 1] = openCods .. " COD"
		end
		if #sumParts == 0 then sumParts[1] = tostring(#open) end
		emitSec("open", "OPEN", open, 0, false,
			table.concat(sumParts, " · "), nil, #ucodVis)
		if not ui.fold.open then
			for _, hit in ipairs(ucodVis) do
				disp[#disp + 1] = { cod = hit }
			end
		end
	end

	-- 2. SERVICES (Pinned Pseudo-Group #2): scanned services + shopOffers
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
		if matchName(s.name) or matchName(s.prof) then
			svis[#svis + 1] = s
		end
	end
	if #svis > 0 then
		secKeys[#secKeys + 1] = "svc"
		local scraft = 0
		for _, s in ipairs(svis) do
			if W.Intent and W.Intent(s.ref) == "craft" then
				scraft = scraft + 1
			end
		end
		local ssum = tostring(#svis)
			.. (scraft > 0 and (" · " .. scraft .. " craft") or "")
		disp[#disp + 1] = { sec = "svc", label = "SERVICES",
			n = #svis, depth = 0, summary = ssum }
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

	-- 3. User Groups (Base Group NEVER renders as a section)
	local paths = {}
	for path in pairs(GM.Groups.db and GM.Groups.db.groups or {}) do
		if path ~= "Base Group" then paths[#paths + 1] = path end
	end
	table.sort(paths)
	for _, path in ipairs(paths) do
		local items = {}
		if GM.Groups.IterateItems then
			for id in GM.Groups.IterateItems(path) do
				items[#items + 1] = id
			end
		end
		local _, depth = path:gsub("/", "")
		local leaf = GM.Groups.Leaf and GM.Groups.Leaf(path) or path
		local gmatch = filter ~= "" and path:lower():find(filter, 1, true) ~= nil
		emitSec("g:" .. path, leaf, items, depth, true, nil, gmatch)
	end

	-- 4. CATALOGUE MATCHES (ungrouped): dynamic search tail when >= 2
	-- chars or numeric #itemID, capped at 50 rows
	if #filter >= 2 or filterNum then
		local idx = BrowseIndex()
		local hits, matched = {}, 0
		for _, e in ipairs(idx) do
			local id = e.id
			if not emitted[id] and not seen[id] and not userGroup(id) then
				local ok = (e.lname ~= "" and e.lname:find(filter, 1, true))
					or (filterNum and tostring(id):find(filterNum, 1, true))
				if ok then
					matched = matched + 1
					if matched <= CATALOGUE_CAP then
						hits[matched] = e
					end
				end
			end
		end
		if matched > 0 then
			secKeys[#secKeys + 1] = "cat"
			local csum = matched > CATALOGUE_CAP
				and (CATALOGUE_CAP .. " of " .. matched)
				or tostring(matched)
			disp[#disp + 1] = { sec = "cat",
				label = "CATALOGUE MATCHES (ungrouped)",
				n = matched, depth = 0, summary = csum }
			if not ui.fold.cat then
				for _, e in ipairs(hits) do emitItem(e.id, true) end
				if matched > CATALOGUE_CAP then
					disp[#disp + 1] = { more = matched, cap = CATALOGUE_CAP }
				end
			end
		end
	end

	ui.secKeys = secKeys
	return disp
end

-- expose pure helpers for deterministic sim verification
OU.SpineDisp = SpineDisp
OU.ItemStatus = ItemStatus
OU.BatchPlan = BatchPlan

-- ---- painters: every kind onto the shared element set ----
local function HideAll(r)
	r.cbg:Hide(); r.div:Hide(); r.rail:Hide()
	r.fold:Hide(); r.icon:Hide(); r.item:Hide(); r.nameBtn:Hide()
	r.intent:Hide(); r.status:Hide(); r.actPill:Hide(); r.claim:Hide()
	r.secBtn:Hide(); r.sec:Hide(); r.secSum:Hide(); r.gact:Hide()
	r.prefix:Hide(); r.ctxt:Hide()
	r.cacc:Hide(); r.cdeny:Hide(); r.cforce:Hide(); r.cmats:Hide()
end

local function SecRow(r, e)
	r:SetHeight(SEC_H)
	r.cbg:SetColorTexture(GM.RGB("contMedium"))
	r.cbg:Show()
	r.div:Show()
	local indent = (e.depth or 0) * 14
	local toggle = function()
		ui.fold[e.sec] = not ui.fold[e.sec] or nil
		if ui.fold[e.sec] and ui.arm and ui.arm.key == e.sec then
			ui.arm = nil
		end
		OU.Refresh()
	end
	r.fold:ClearAllPoints()
	r.fold:SetPoint("LEFT", indent, 0)
	r.fold.text:SetText(ui.fold[e.sec] and "▸" or "▾")
	r.fold:Show()
	r.fold:SetAction(toggle)
	local title = (e.depth and e.depth > 0 and "└ " or "") .. e.label
	r.sec:ClearAllPoints()
	r.sec:SetPoint("LEFT", indent + 18, 0)
	r.sec:SetWidth(math.max(120, 412 - indent))
	r.sec:SetText(title)
	local isPseudo = e.sec == "open" or e.sec == "svc" or e.sec == "cat"
	if isPseudo then
		r.sec:SetTextColor(GM.RGB("accent"))
	else
		r.sec:SetTextColor(GM.RGB("secondary"))
	end
	r.sec:Show()
	r.secBtn:ClearAllPoints()
	r.secBtn:SetPoint("LEFT", indent + 18, 0)
	r.secBtn:SetWidth(math.max(120, 412 - indent))
	r.secBtn:SetAction(toggle)
	r.secBtn:Show()
	r.secSum:SetText(e.summary or tostring(e.n))
	if e.sec == "open" then
		r.secSum:SetTextColor(GM.RGB("accent"))
	else
		r.secSum:SetTextColor(GM.RGB("textDim"))
	end
	r.secSum:Show()
	r.gact:SetShown(e.batchable and e.n > 0 and not ui.fold[e.sec])
	r.gact.text:SetText(ui.batch[e.sec] and "BATCH ▾" or "BATCH")
	r.gact:SetAction(function()
		ui.batch[e.sec] = not ui.batch[e.sec] or nil
		if ui.arm and ui.arm.key == e.sec then ui.arm = nil end
		OU.Refresh()
	end)
	r:Show()
end

local function ItemRow(r, e, vm, alt)
	r:SetHeight(ROW_H)
	if alt then
		r.cbg:SetColorTexture(GM.RGB("contLow"))
		r.cbg:Show()
	end
	local id, ref = e.item, e.ref
	local int, live, isDraft = RowIntent(id, vm)
	local open = ui.open == ref
	r.fold:ClearAllPoints()
	r.fold:SetPoint("LEFT", 0, 0)
	r.fold.text:SetText(open and "▾" or "▸")
	r.fold:Show()
	local toggle = function()
		if IsModifiedClick and IsModifiedClick() then
			if GM.Ops and GM.Ops.Click then GM.Ops.Click(id) end
			return
		end
		if e.catalog then
			local _, link = GetItemInfo and GetItemInfo(id)
			if GM.PlanQueue and GM.PlanQueue.SetItem then
				GM.PlanQueue.SetItem(id, link)
			end
			OU.SetItem(id)
		end
		if open then ui.open = nil else ui.open = ref end
		OU.Refresh()
	end
	r.fold:SetAction(toggle)
	r.nameBtn:SetAction(toggle)
	r.nameBtn:Show()
	local icon = GM.ItemIcon(id)
	if icon then
		r.icon:SetTexture(icon)
		if r.icon.SetDesaturated then
			r.icon:SetDesaturated(live and live._pendOp and true or false)
		end
		if r.icon.SetAlpha then
			r.icon:SetAlpha(live and live._pendOp and 0.5 or 1)
		end
		r.icon:Show()
	end
	r.item:SetText(GM.ItemNameOr(id))
	-- keep SetTextColor calls at tail position per branch (3 returns)
	if live and live._pendOp then
		r.item:SetTextColor(GM.RGB("textDim"))
	else
		r.item:SetTextColor(GM.NameColor(id))
	end
	r.item:Show()
	local lbl = INT_LBL[int] or "—"
	if isDraft then
		lbl = lbl .. "?"
	elseif live then
		lbl = lbl .. " ●"
	elseif (int == "craft" or int == "sell") and W.ShopDirty() then
		lbl = lbl .. " •"
	end
	r.intent.text:SetText(lbl)
	r.intent.text:SetTextColor(GM.RGB(INT_COL[int] or "textDim"))
	if isDraft then
		PaintPanel(r.intent, "contLow", INT_COL[int] or "outlineVar")
	elseif int == "off" then
		PaintPanel(r.intent, "contLowest", "outlineVar")
	else
		PaintPanel(r.intent, "contHigh", INT_COL[int] or "outlineVar")
	end
	r.intent:Show()
	r.intent:SetAction(function() CycleItem(id, vm) end)
	r.status:SetText(ItemStatus(id, vm, e.catalog))
	r.status:Show()
	local ptxt, pcol = ActivityPill(id, vm)
	if ptxt ~= "" then
		r.actPill:SetText(ptxt)
		r.actPill:SetTextColor(GM.RGB(pcol))
		r.actPill:Show()
	end
	r:Show()
end

local function SvcRow(r, e, vm, alt)
	r:SetHeight(ROW_H)
	if alt then
		r.cbg:SetColorTexture(GM.RGB("contLow"))
		r.cbg:Show()
	end
	local ref = e.ref
	local open = ui.open == ref
	r.fold:ClearAllPoints()
	r.fold:SetPoint("LEFT", 0, 0)
	r.fold.text:SetText(open and "▾" or "▸")
	r.fold:Show()
	local toggle = function()
		if open then ui.open = nil else ui.open = ref end
		OU.Refresh()
	end
	r.fold:SetAction(toggle)
	r.nameBtn:SetAction(toggle)
	r.nameBtn:Show()
	r.item:SetText(tostring(e.svc.name))
	r.item:SetTextColor(GM.RGB("text"))
	r.item:Show()
	local on = W.Intent and W.Intent(ref) == "craft"
	local lbl = on and (W.ShopDirty() and "CRAFT •" or "CRAFT") or "—"
	r.intent.text:SetText(lbl)
	r.intent.text:SetTextColor(GM.RGB(on and "pos" or "textDim"))
	PaintPanel(r.intent, on and "contHigh" or "contLowest",
		on and "pos" or "outlineVar")
	r.intent:Show()
	r.intent:SetAction(function()
		local nxt = nil
		if not on then nxt = "craft" end
		W.SetIntent(ref, nxt)
		ui.postMsg:SetText(on and "unlisted — click PUBLISH to push"
			or "craft staged — click PUBLISH to go live")
		OU.Refresh()
	end)
	local t = W.Terms and W.Terms(ref) or {}
	local st = e.svc.prof or ""
	if on then
		local p = tonumber(t.price) or 0
		st = st .. (st ~= "" and " · " or "")
			.. (p > 0 and ("@" .. GoldText(p)) or "unpriced")
	end
	r.status:SetText(st)
	r.status:Show()
	if on and not W.ShopDirty() then
		r.actPill:SetText("LIVE")
		r.actPill:SetTextColor(GM.RGB("pos"))
		r.actPill:Show()
	end
	r:Show()
end

local function MoreRow(r, e)
	r:SetHeight(ROW_H)
	r.ctxt:ClearAllPoints()
	r.ctxt:SetPoint("LEFT", 24, 0)
	r.ctxt:SetWidth(640)
	r.ctxt:SetText(string.format(
		"Showing %d of %d matches — refine search", e.cap, e.more))
	r.ctxt:SetTextColor(GM.RGB("textDim"))
	r.ctxt:Show()
	r:Show()
end

local function ClaimUnits()
	return math.max(1, math.floor(tonumber(ui.claimQty:GetText()) or 1))
end

-- PLAN: the board→plan deep link — queues the craft plan for the
-- row's units in the planner; shown only when a learned recipe
-- makes the item. Rides the cacc slot (free on want/mine rows).
local function PlanBtn(r, itemID, units, right)
	local on = itemID and OR.FillRecipe and OR.FillRecipe(itemID) ~= nil
	r.cacc:SetShown(on)
	if not on then return end
	r.cacc:SetWidth(46)
	if r.cacc.text and r.cacc.text.SetWidth then r.cacc.text:SetWidth(38) end
	r.cacc.text:SetText("PLAN")
	r.cacc.text:SetTextColor(GM.RGB("accent"))
	r.cacc:ClearAllPoints()
	r.cacc:SetPoint("RIGHT", right or -60, 0)
	r.cacc:SetAction(function()
		local n = units()
		OR.PlanFill(itemID, n)
		ui.postMsg:SetText(string.format(
			"craft plan queued for x%d — see the planner", n))
	end)
end

local function StyleSubRow(r, railColor, prefixText, prefixColor, indent)
	indent = indent or 0
	r:SetHeight(SUB_H)
	r.cbg:SetColorTexture(GM.RGB("contLow"))
	r.cbg:Show()
	r.rail:ClearAllPoints()
	r.rail:SetPoint("LEFT", 18 + indent, 0)
	r.rail:SetColorTexture(GM.RGB(railColor))
	r.rail:Show()
	r.prefix:ClearAllPoints()
	r.prefix:SetPoint("LEFT", 24 + indent, 0)
	r.prefix:SetText(prefixText)
	r.prefix:SetTextColor(GM.RGB(prefixColor))
	r.prefix:Show()
	r.ctxt:ClearAllPoints()
	r.ctxt:SetPoint("LEFT", 68 + indent, 0)
	r.ctxt:SetWidth(math.max(200, 406 - indent))
	r.ctxt:SetTextColor(GM.RGB("textDim"))
end

local function WantRow(r, e, vm)
	local o = e.want
	local mine = o.posterUUID == vm.me
	local pre = o.mats == "prepaid"
	StyleSubRow(r, pre and "accent" or "secondary",
		mine and "MINE" or "WANT",
		(mine or pre) and "accent" or "secondary", 0)
	local flags = {}
	if o._pendOp then flags[#flags + 1] = "pend:" .. o._pendOp end
	if o.mats and o.mats ~= "buyer" then
		flags[#flags + 1] = o.mats end
	if not o.backed then flags[#flags + 1] = "unfunded" end
	if o.edited then flags[#flags + 1] = "edited" end
	local left = (o.expires or 0) - time()
	if left > 0 then
		flags[#flags + 1] = string.format("%dh", math.ceil(left / 3600))
	end
	r.ctxt:SetText(string.format("%s x%d/%d @%s/ea%s",
		o.poster or "?", o.qtyFilled or 0, o.qtyTotal or 0,
		GoldText(o.pricePerUnit or 0),
		#flags > 0 and (" · " .. table.concat(flags, " · ")) or ""))
	r.ctxt:Show()
	PlanBtn(r, not mine and o.itemID, function()
		return math.min(ClaimUnits(), o.remaining or ClaimUnits())
	end)
	r.claim.text:SetText(mine and "CANCEL" or "CLAIM")
	r.claim:SetWidth(52)
	r.claim.text:SetWidth(44)
	r.claim:SetShown(o._pendOp ~= "cancel")
	r.claim:SetAction(function()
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

local function SetBtnStyle(b, lbl, col, w)
	b:SetWidth(w)
	if b.text and b.text.SetWidth then b.text:SetWidth(w - 8) end
	b.text:SetText(lbl)
	b.text:SetTextColor(GM.RGB(col))
end

local function CommitRow(r, e, vm)
	local o, c = e.commit[1], e.commit[2]
	StyleSubRow(r, "accent", "CLAIM", "accent", 12)
	local pre = o.mats == "prepaid"
	local mstat = OR.MatsStatus and OR.MatsStatus(c)
	local confirmed = c.matsGot or mstat == "arrived"
	local sent = (mstat == "sent" or mstat == "transit") and not confirmed
	local flag
	if pre then
		if confirmed then
			flag = "· " .. GM.CC("pos") .. "mats confirmed ✓ · awaiting COD|r"
			if c._pendOp then flag = flag .. " · pending " .. c._pendOp end
		elseif sent then
			flag = "· " .. GM.CC("warn") .. "step 3/3 · mats sent, awaiting receipt|r"
			if c._pendOp then flag = flag .. " · pending " .. c._pendOp end
		elseif c.accepted then
			flag = "· " .. GM.CC("accent") .. "step 2/3 · ship mats at mailbox|r"
			if c._pendOp then flag = flag .. " · pending " .. c._pendOp end
		elseif c._pendOp then
			flag = "· pending " .. c._pendOp
		else
			flag = "· step 1/3 · accept to unlock mats"
		end
	else
		flag = c._pendOp and ("· pending " .. c._pendOp)
			or (c.accepted and "· accepted") or ""
		if mstat then flag = flag .. " · mats:" .. mstat end
	end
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
	r.ctxt:SetText(string.format("%s (%s) x%d/%d · %s%s %s",
		(GM.NameColored and GM.NameColored(c.crafter))
			or c.crafter or "?",
		rating, c.unitsFilled or 0, c.units or 0,
		left > 0 and string.format("%dh", math.ceil(left / 3600))
			or "expired",
		c.state ~= "active" and (" · " .. c.state) or "", flag))
	r.ctxt:Show()
	local mine = o.posterUUID == vm.me and c.state == "active"
		and not c._pendOp
	local minePreStep2 = pre and o.posterUUID == vm.me and c.state == "active"
		and c.accepted and not sent and not confirmed
		and (not c._pendOp or c._pendOp == "accept")
	r.cacc:Hide(); r.cdeny:Hide(); r.cforce:Hide(); r.cmats:Hide()
	if pre and (mine or minePreStep2) then
		if confirmed or sent then
			SetBtnStyle(r.cforce, "FORCE", "err", 46)
			r.cforce:ClearAllPoints()
			r.cforce:SetPoint("RIGHT", -4, 0)
			r.cforce:Show()
			r.ctxt:SetWidth(544)
		elseif c.accepted then
			if mine then
				SetBtnStyle(r.cforce, "FORCE", "err", 46)
				r.cforce:ClearAllPoints()
				r.cforce:SetPoint("RIGHT", -4, 0)
				r.cforce:Show()
				SetBtnStyle(r.cdeny, "DENY", "textDim", 42)
				r.cdeny:ClearAllPoints()
				r.cdeny:SetPoint("RIGHT", -54, 0)
				r.cdeny:Show()
				SetBtnStyle(r.cmats, "MAIL MATS", "accent", 74)
				r.cmats:ClearAllPoints()
				r.cmats:SetPoint("RIGHT", -100, 0)
				r.cmats:Show()
				r.ctxt:SetWidth(420)
			else
				SetBtnStyle(r.cmats, "MAIL MATS", "accent", 74)
				r.cmats:ClearAllPoints()
				r.cmats:SetPoint("RIGHT", -4, 0)
				r.cmats:Show()
				r.ctxt:SetWidth(516)
			end
		else
			SetBtnStyle(r.cdeny, "DENY", "textDim", 42)
			r.cdeny:ClearAllPoints()
			r.cdeny:SetPoint("RIGHT", -4, 0)
			r.cdeny:Show()
			SetBtnStyle(r.cacc, "ACCEPT", "pos", 56)
			r.cacc:ClearAllPoints()
			r.cacc:SetPoint("RIGHT", -50, 0)
			r.cacc:Show()
			r.ctxt:SetWidth(486)
		end
	elseif mine then
		SetBtnStyle(r.cforce, "FORCE", "err", 46)
		r.cforce:ClearAllPoints()
		r.cforce:SetPoint("RIGHT", -4, 0)
		r.cforce:Show()
		SetBtnStyle(r.cdeny, "DENY", "textDim", 42)
		r.cdeny:ClearAllPoints()
		r.cdeny:SetPoint("RIGHT", -54, 0)
		r.cdeny:Show()
		if not c.accepted then
			SetBtnStyle(r.cacc, "ACCEPT", "pos", 56)
			r.cacc:ClearAllPoints()
			r.cacc:SetPoint("RIGHT", -100, 0)
			r.cacc:Show()
			r.ctxt:SetWidth(438)
		else
			r.ctxt:SetWidth(496)
		end
	else
		r.ctxt:SetWidth(586)
	end
	r.cmats:SetAction(function()
		local ok = OR.MailMats and OR.MailMats(o, c)
		ui.postMsg:SetText(ok
			and "mats mailed — fingerprint staged on accept"
			or "mats send failed — attach items at a mailbox")
		OU.Refresh()
	end)
	r.cacc:SetAction(function()
		OR.Accept(o.board, o.id, c.id)
		ui.postMsg:SetText("accept staged (flush to apply)")
		OU.Refresh()
	end)
	r.cdeny:SetAction(function()
		OR.Deny(o.board, o.id, c.id)
		ui.postMsg:SetText("deny staged — no stat hit")
		OU.Refresh()
	end)
	r.cforce:SetAction(function()
		OR.Force(o.board, o.id, c.id)
		ui.postMsg:SetText("force cancel staged — counts against vendor")
		OU.Refresh()
	end)
	r:Show()
end

local function MineRow(r, e, vm)
	local o, c = e.mine.order, e.mine.commit
	StyleSubRow(r, "pos", "OWE", "pos", 0)
	local left = (c.expires or 0) - time()
	local flag = c._pendOp and (" · pending " .. c._pendOp)
		or (c.accepted and " · accepted") or ""
	local mst = OR.MatsStatus and OR.MatsStatus(c)
	if mst then flag = flag .. " · mats:" .. mst end
	r.ctxt:SetText(string.format("You owe x%d/%d → %s · %s · %s%s",
		c.unitsFilled or 0, c.units or 0, o.poster or "?",
		GoldText((c.unitPrice or 0) * (c.units or 0)),
		left > 0 and string.format("%dh", math.ceil(left / 3600))
			or "expired", flag))
	r.ctxt:Show()
	PlanBtn(r, o.itemID, function()
		return (c.units or 1) - (c.unitsFilled or 0)
	end, -74)
	r.claim.text:SetText("SEND COD")
	r.claim:SetWidth(66)
	r.claim.text:SetWidth(58)
	r.claim:Show()
	r.claim:SetAction(function()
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
	StyleSubRow(r, "warn", "COD", "warn", 0)
	r.ctxt:SetText(string.format("%s — %s · %s%s",
		hit.sender or "?", GoldText(hit.cod or 0),
		hit.subject or "",
		hit.order and "" or ("  " .. GM.CC("err") .. "(unmatched)|r")))
	r.ctxt:Show()
	SetBtnStyle(r.cacc, "PAY", "pos", 40)
	r.cacc:ClearAllPoints()
	r.cacc:SetPoint("RIGHT", -48, 0)
	r.cacc:SetShown(hit.order ~= nil)
	SetBtnStyle(r.cdeny, "REJ", "err", 40)
	r.cdeny:ClearAllPoints()
	r.cdeny:SetPoint("RIGHT", -4, 0)
	r.cdeny:SetShown(hit.order ~= nil)
	r.cacc:SetAction(function()
		if hit.order and OR.AcceptCOD(hit) then
			ui.postMsg:SetText("fill staged (flush to apply)")
			OR.ReserveRetire(hit.order.id, hit.cod)
		end
		OU.Refresh()
	end)
	r.cdeny:SetAction(function()
		if hit.order and OR.RejectCOD(hit) then
			ui.postMsg:SetText("reject staged (flush to apply)")
		end
		OU.Refresh()
	end)
	r:Show()
end

local function PaintRow(r, e, vm, alt)
	HideAll(r)
	if e.sec then SecRow(r, e)
	elseif e.more then MoreRow(r, e)
	elseif e.want then WantRow(r, e, vm)
	elseif e.commit then CommitRow(r, e, vm)
	elseif e.mine then MineRow(r, e, vm)
	elseif e.cod then CodRow(r, e, vm)
	elseif e.item then ItemRow(r, e, vm, alt)
	elseif e.svc then SvcRow(r, e, vm, alt) end
end

-- ---- tall detail/batch frames ----
local function DetBtn(r, j, lbl, key, fn, w)
	local b = r.b[j]
	SetBtnStyle(b, lbl, key or "text", w or 76)
	b:SetAction(fn)
	b:Show()
	return b
end

local function MarketRefText(id, ref)
	local parts = {}
	local e = id and GM.ItemEntry and GM.ItemEntry(id)
	local mkt = e and (e.mkt or e.mb or e.p)
	local sug = W.Suggest and W.Suggest(ref, 1)
	if not mkt and sug and sug.market then mkt = sug.market end
	if mkt and mkt > 0 then parts[#parts + 1] = "mkt " .. GoldText(mkt) end
	if sug and sug.mats and sug.mats > 0 then
		parts[#parts + 1] = "mats " .. GoldText(sug.mats)
	end
	return #parts > 0 and table.concat(parts, " · ") or "no market data"
end

local function DetRow(r, e, vm)
	local ref = e.det
	local id = e.item
	local isSvc = not id
	local t = W.Terms and W.Terms(ref) or {}
	local live = id and LiveOrder(id, vm)
	local draft = not live and ui.draft[ref]
	local int = live and ((live.mats == "prepaid") and "prepaid" or "buy")
		or draft or (W.Intent and W.Intent(ref)) or "off"
	local h = (int == "off") and DET_OFF_H or DET_H
	r._batch = nil
	r.bg:SetColorTexture(GM.RGB("contLowest"))
	r.qtyLbl:Hide(); r.ttlLbl:Hide()
	r:SetHeight(h)
	r.rail:SetHeight(h)
	r.rail:SetColorTexture(GM.RGB(INT_COL[int] or "outlineVar"))

	-- hide all sub-elements before laying out only the active intent's fields
	r.qty:Hide(); r.price:Hide(); r.ttl:Hide()
	r.mats:Hide(); r.note:Hide(); r.sug:Hide()
	r.hint:Hide(); r.meta:Hide()
	for j = 1, 5 do r.b[j]:Hide() end

	local key = (live and live.id or ref) .. "|" .. (draft and "draft" or int)
	r._itemRef = ref
	if r._ref ~= key then
		r._ref = key
		local q = live and live.qtyTotal or t.qty or 1
		r.qty:SetText(q and tostring(q) or "")
		local p = live and live.pricePerUnit or t.price
		if (not p or p <= 0) and draft and id then
			p = ItemPpu(id, ref, q)
		end
		if r.price.SetCopper then r.price:SetCopper(p) end
		r.mats.text:SetText("mats:" .. (t.mats or "buyer"))
		r.ttl:SetText(t.ttl and tostring(t.ttl) or "24")
		r.note:SetText(t.note or "")
		r._initQ = r.qty:GetText() or ""
		r._initP = (r.price.GetCopper and r.price:GetCopper()) or 0
		r._initN = r.note:GetText() or ""
	end

	local function fields()
		return math.max(1, math.floor(tonumber(r.qty:GetText())
				or tonumber(t.qty) or 1)),
			(r.price.GetCopper and r.price:GetCopper())
				or tonumber(t.price) or 0,
			(tonumber(r.ttl:GetText()) or tonumber(t.ttl) or 24) * 3600
	end

	local function updateDraftTotal()
		local q, p = fields()
		r.meta:SetText(p > 0 and ("= " .. GoldText(q * p) .. " total") or "= —")
	end

	local function dirtyIfListed()
		if W.Intent and W.Intent(ref) then GM.db.shopDirty = true end
	end

	local function stageStanding(kind)
		ui.draft[ref] = nil
		local cur = W.Terms and W.Terms(ref) or {}
		local opts = {}
		if not cur.price and W.Suggest then
			local sug = W.Suggest(ref, 1)
			opts.price = sug and sug.price
		end
		W.SetIntent(ref, kind, opts)
		ui.postMsg:SetText(kind .. " staged — click PUBLISH to go live")
		OU.Refresh()
	end

	-- 1. OFF state (34px): quick-pick buttons + market reference
	if int == "off" then
		if isSvc then
			local b1 = DetBtn(r, 1, "CRAFT", "pos", function()
				stageStanding("craft")
			end, 62)
			b1:ClearAllPoints()
			b1:SetPoint("LEFT", 28, 0)
			r.meta:SetText(e.svc and e.svc.prof or "Service")
		else
			local b1 = DetBtn(r, 1, "BUY", "secondary", function()
				ui.draft[ref] = "buy"
				ui.postMsg:SetText("buy draft — review terms and click POST BUY")
				OU.Refresh()
			end, 56)
			b1:ClearAllPoints()
			b1:SetPoint("LEFT", 28, 0)
			local b2 = DetBtn(r, 2, "PREPAID", "accent", function()
				ui.draft[ref] = "prepaid"
				ui.postMsg:SetText("prepaid draft — review terms and click POST PREPAID")
				OU.Refresh()
			end, 74)
			b2:ClearAllPoints()
			b2:SetPoint("LEFT", 90, 0)
			local b3 = DetBtn(r, 3, "CRAFT", "pos", function()
				stageStanding("craft")
			end, 62)
			b3:ClearAllPoints()
			b3:SetPoint("LEFT", 170, 0)
			local b4 = DetBtn(r, 4, "SELL", "warn", function()
				stageStanding("sell")
			end, 56)
			b4:ClearAllPoints()
			b4:SetPoint("LEFT", 238, 0)
			r.meta:SetText(MarketRefText(id, ref))
		end
		r.meta:ClearAllPoints()
		r.meta:SetPoint("RIGHT", -8, 0)
		r.meta:SetWidth(360)
		r.meta:SetJustifyH("RIGHT")
		r.meta:SetTextColor(GM.RGB("textDim"))
		r.meta:Show()
		r:Show()
		return
	end

	-- Shared field commit bindings for active intents (never write
	-- shopTerms during a buy/prepaid draft)
	GM.Widgets.BindCommit(r.qty, function(s)
		local v = tonumber(s:GetText())
		if draft then
			updateDraftTotal()
		elseif not live then
			W.SetTerms(ref, "qty", v and v > 0 and math.floor(v) or nil)
			dirtyIfListed()
			OU.Refresh()
		end
		s:ClearFocus()
	end)
	GM.Widgets.BindCommit(r.ttl, function(s)
		local v = tonumber(s:GetText())
		if not draft and not live then
			W.SetTerms(ref, "ttl", v and v > 0 and v or nil)
		end
		s:ClearFocus()
	end)
	if r.price._ref ~= key then
		r.price._ref = key
		for _, ge in ipairs({ r.price.g, r.price.s, r.price.c }) do
			if ge then
				GM.Widgets.BindCommit(ge, function()
					if draft then
						updateDraftTotal()
					elseif not live then
						local cp = r.price.GetCopper and r.price:GetCopper()
						W.SetTerms(ref, "price", cp)
						dirtyIfListed()
						OU.Refresh()
					end
					ge:ClearFocus()
				end)
			end
		end
	end
	r.mats:SetAction(function()
		local nx = { buyer = "crafter", crafter = "prepaid",
			prepaid = "buyer" }
		local v = nx[(r.mats.text:GetText() or "")
			:gsub("^mats:", "")] or "buyer"
		r.mats.text:SetText("mats:" .. v)
		W.SetTerms(ref, "mats", v)
		dirtyIfListed()
		OU.Refresh()
	end)
	GM.Widgets.BindCommit(r.note, function(s)
		if not draft and not live then
			local v = s:GetText()
			W.SetTerms(ref, "note", v ~= "" and v or nil)
			dirtyIfListed()
			OU.Refresh()
		end
		s:ClearFocus()
	end)
	r.sug:SetAction(function()
		local n = (int == "craft") and 1
			or (tonumber(r.qty:GetText()) or tonumber(t.qty) or 1)
		local sug = W.Suggest and W.Suggest(ref, n)
		if sug and sug.price then
			if live or draft then
				local unitP = math.floor(sug.price / math.max(1, n) + 0.5)
				if r.price.SetCopper then r.price:SetCopper(unitP) end
				if draft then updateDraftTotal() end
			else
				local pVal = (int == "sell")
					and math.floor(sug.price / math.max(1, n) + 0.5)
					or sug.price
				if r.price.SetCopper then r.price:SetCopper(pVal) end
				W.SetTerms(ref, "price", pVal)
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

	local pw = (r.price.effW or 116) + 8

	-- 2. BUY / PREPAID (Live order)
	if live then
		r.qty:SetWidth(44)
		r.qty:ClearAllPoints(); r.qty:SetPoint("TOPLEFT", 28, -6); r.qty:Show()
		r.price:ClearAllPoints(); r.price:SetPoint("LEFT", r.qty, "RIGHT", 6, 0); r.price:Show()
		r.sug:ClearAllPoints(); r.sug:SetPoint("LEFT", r.price, "LEFT", pw, 0); r.sug:Show()
		local left = (live.expires or 0) - time()
		local ltxt = left > 0 and string.format("%dh left", math.ceil(left / 3600)) or "expired"
		r.meta:ClearAllPoints()
		r.meta:SetPoint("LEFT", r.sug, "RIGHT", 8, 0)
		r.meta:SetWidth(260)
		r.meta:SetJustifyH("LEFT")
		r.meta:SetTextColor(GM.RGB("textDim"))
		r.meta:SetText(string.format("%d/%d filled · %s%s",
			live.qtyFilled or 0, live.qtyTotal or 0, ltxt,
			live._pendOp and (" · pending " .. live._pendOp) or ""))
		r.meta:Show()

		r.hint:ClearAllPoints()
		r.hint:SetPoint("BOTTOMLEFT", 28, 8)
		r.hint:SetWidth(420)
		local funded = live.backed ~= false
		local fundTxt = funded and "backed" or "UNDERFUNDED"
		if live.mats == "prepaid" then fundTxt = fundTxt .. " · prepaid" end
		r.hint:SetText(fundTxt)
		r.hint:SetTextColor(GM.RGB(funded and "pos" or "err"))
		r.hint:Show()

		local bCancel = DetBtn(r, 5, "CANCEL ORDER", "err", function()
			OR.Cancel(live.board, live.id, nil)
			OR.ReserveRelease(live.id)
			ui.postMsg:SetText("cancel staged (flush to apply)")
			OU.Refresh()
		end, 98)
		bCancel:ClearAllPoints(); bCancel:SetPoint("BOTTOMRIGHT", -8, 6)
		local bUpd = DetBtn(r, 4, "UPDATE", "accent", function()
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
		end, 68)
		bUpd:ClearAllPoints(); bUpd:SetPoint("RIGHT", bCancel, "LEFT", -6, 0)

	-- 3. BUY / PREPAID (Draft — explicit confirmation before posting)
	elseif draft then
		local pre = draft == "prepaid"
		r.qty:SetWidth(44)
		r.qty:ClearAllPoints(); r.qty:SetPoint("TOPLEFT", 28, -6); r.qty:Show()
		r.price:ClearAllPoints(); r.price:SetPoint("LEFT", r.qty, "RIGHT", 6, 0); r.price:Show()
		r.ttl:ClearAllPoints(); r.ttl:SetPoint("LEFT", r.price, "LEFT", pw, 0); r.ttl:Show()
		r.sug:ClearAllPoints(); r.sug:SetPoint("LEFT", r.ttl, "RIGHT", 6, 0); r.sug:Show()
		r.meta:ClearAllPoints()
		r.meta:SetPoint("LEFT", r.sug, "RIGHT", 8, 0)
		r.meta:SetWidth(180)
		r.meta:SetJustifyH("LEFT")
		r.meta:SetTextColor(GM.RGB("textDim"))
		updateDraftTotal()
		r.meta:Show()

		r.hint:ClearAllPoints()
		r.hint:SetPoint("BOTTOMLEFT", 28, 8)
		r.hint:SetWidth(420)
		r.hint:SetText(pre and "mats: I ship prepaid" or "mats: crafter supplies")
		r.hint:SetTextColor(GM.RGB(pre and "accent" or "textDim"))
		r.hint:Show()

		local bPost = DetBtn(r, 1, pre and "POST PREPAID" or "POST BUY", "accent", function()
			local q, p, tl = fields()
			local _, m = PostItem(id, pre and "prepaid" or "crafter", q, p, tl)
			ui.postMsg:SetText(m)
			OU.Refresh()
		end, pre and 98 or 84)
		bPost:ClearAllPoints(); bPost:SetPoint("BOTTOMRIGHT", -8, 6)
		local bClr = DetBtn(r, 2, "CLEAR", "textDim", function()
			ui.draft[ref] = nil
			r._ref = nil
			ui.postMsg:SetText("draft cleared")
			OU.Refresh()
		end, 56)
		bClr:ClearAllPoints(); bClr:SetPoint("RIGHT", bPost, "LEFT", -6, 0)

	-- 4. CRAFT (Standing — item or service)
	elseif int == "craft" then
		r.price:ClearAllPoints(); r.price:SetPoint("TOPLEFT", 28, -6); r.price:Show()
		r.mats:ClearAllPoints(); r.mats:SetPoint("LEFT", r.price, "LEFT", pw, 0); r.mats:Show()
		r.note:SetWidth(180)
		r.note:ClearAllPoints(); r.note:SetPoint("LEFT", r.mats, "RIGHT", 6, 0); r.note:Show()
		r.sug:ClearAllPoints(); r.sug:SetPoint("LEFT", r.note, "RIGHT", 6, 0); r.sug:Show()

		local dirty = W.ShopDirty()
		r.hint:ClearAllPoints()
		r.hint:SetPoint("BOTTOMLEFT", 28, 8)
		r.hint:SetWidth(540)
		if isSvc then
			r.hint:SetText(dirty and "Service offer · Staged" or "Service offer · Live")
		else
			r.hint:SetText(dirty and "Staged · click PUBLISH"
				or ("Live · toon: " .. (t.toon or CharName())))
		end
		r.hint:SetTextColor(GM.RGB(dirty and "warn" or "pos"))
		r.hint:Show()

		local bUn = DetBtn(r, 5, "UNLIST", "textDim", function()
			W.SetIntent(ref, nil)
			ui.postMsg:SetText("unlisted — click PUBLISH to push")
			OU.Refresh()
		end, 66)
		bUn:ClearAllPoints(); bUn:SetPoint("BOTTOMRIGHT", -8, 6)

	-- 5. SELL (Standing — goods listing, no writ)
	elseif int == "sell" then
		r.price:ClearAllPoints(); r.price:SetPoint("TOPLEFT", 28, -6); r.price:Show()
		r.qty:SetWidth(48)
		r.qty:ClearAllPoints(); r.qty:SetPoint("LEFT", r.price, "LEFT", pw, 0); r.qty:Show()
		r.note:SetWidth(190)
		r.note:ClearAllPoints(); r.note:SetPoint("LEFT", r.qty, "RIGHT", 6, 0); r.note:Show()
		r.sug:ClearAllPoints(); r.sug:SetPoint("LEFT", r.note, "RIGHT", 6, 0); r.sug:Show()

		local dirty = W.ShopDirty()
		r.hint:ClearAllPoints()
		r.hint:SetPoint("BOTTOMLEFT", 28, 8)
		r.hint:SetWidth(540)
		r.hint:SetText("Goods listing (no writ — buyers whisper/mail) · "
			.. (dirty and "Staged" or "Live"))
		r.hint:SetTextColor(GM.RGB(dirty and "warn" or "pos"))
		r.hint:Show()

		local bUn = DetBtn(r, 5, "UNLIST", "textDim", function()
			W.SetIntent(ref, nil)
			ui.postMsg:SetText("unlisted — click PUBLISH to push")
			OU.Refresh()
		end, 66)
		bUn:ClearAllPoints(); bUn:SetPoint("BOTTOMRIGHT", -8, 6)
	end
	r:Show()
end

local function BatchRow(r, e, vm)
	local key = e.batch
	local bt = ui.batchTerms[key]
	if not bt then
		bt = { qty = "1", ttl = "24" }
		ui.batchTerms[key] = bt
	end
	r._itemRef, r._ref, r._batch = nil, "batch|" .. key, nil
	r:SetHeight(BATCH_H)
	r.bg:SetColorTexture(GM.RGB("contHigh"))
	r.rail:SetHeight(BATCH_H)
	r.rail:SetColorTexture(GM.RGB("accent"))
	if r.qty:GetText() ~= bt.qty then r.qty:SetText(bt.qty) end
	if r.ttl:GetText() ~= bt.ttl then r.ttl:SetText(bt.ttl) end
	r._batch = bt
	r.price:Hide(); r.mats:Hide(); r.note:Hide(); r.sug:Hide()
	for j = 1, 5 do r.b[j]:Hide() end
	GM.Widgets.BindCommit(r.qty, function(s) s:ClearFocus() end)
	GM.Widgets.BindCommit(r.ttl, function(s) s:ClearFocus() end)

	-- read at click time too: typing doesn't repaint the menu state
	local function batchQty()
		return math.max(1, math.floor(tonumber(bt.qty) or 1))
	end
	local qty = batchQty()
	local ttl = math.max(1, tonumber(bt.ttl) or 24) * 3600
	local arm = ui.arm
	if arm and (arm.key ~= key or arm.board ~= ui.board) then
		if arm.board ~= ui.board then ui.arm = nil end
		arm = nil
	end
	local plan = BatchPlan(e.secItems, qty, vm, arm ~= nil)
	local n = #plan.posts
	if arm and n == 0 then arm, ui.arm = nil, nil end

	-- Row 1: shared terms + pricing preview
	r.qtyLbl:Show(); r.ttlLbl:Show()
	r.qty:SetWidth(44)
	r.qty:ClearAllPoints(); r.qty:SetPoint("TOPLEFT", 52, -6); r.qty:Show()
	r.ttl:ClearAllPoints(); r.ttl:SetPoint("TOPLEFT", 148, -6); r.ttl:Show()
	r.meta:ClearAllPoints()
	r.meta:SetPoint("TOPLEFT", 200, -10)
	r.meta:SetWidth(476)
	r.meta:SetJustifyH("LEFT")
	r.meta:SetTextColor(GM.RGB("textDim"))
	r.meta:SetText("Prices: auto (suggest → market) · " .. BatchBreakdown(plan))
	r.meta:Show()

	-- Row 2: intent triggers, or the inline confirm once armed
	if not arm then
		r.hint:Hide()
		for j, d in ipairs({
			{ "ALL BUY", "secondary", function() BatchArm(e, "crafter", batchQty(), vm) end },
			{ "ALL PREPAID", "accent", function() BatchArm(e, "prepaid", batchQty(), vm) end },
			{ "ALL CRAFT", "pos", function() BatchStand(e, "craft", batchQty(), vm) end },
			{ "ALL SELL", "warn", function() BatchStand(e, "sell", batchQty(), vm) end },
			{ "CLEAR ALL", "textDim", function() BatchClear(e, vm) end },
		}) do
			local b = DetBtn(r, j, d[1], d[2], d[3], 84)
			b:ClearAllPoints()
			b:SetPoint("BOTTOMLEFT", 28 + (j - 1) * 90, 8)
		end
		r:Show()
		return
	end

	local large = n > BATCH_LARGE
	local kind = arm.mats == "prepaid" and "PREPAID" or "BUY"
	local covered = OR.PurseCovers(plan.reserve)
	local txt
	if large then
		txt = string.format("Large batch: %d %s orders (~%s reserve) — %s",
			n, kind, GoldText(plan.reserve), covered
				and "mesh throttle paces delivery"
				or "exceeds purse, will post underfunded")
	else
		txt = string.format("Post %d %s order%s (~%s est. reserve)?%s",
			n, kind, n == 1 and "" or "s", GoldText(plan.reserve),
			covered and "" or " Exceeds purse — will post underfunded")
	end
	r.hint:ClearAllPoints()
	r.hint:SetPoint("BOTTOMLEFT", 28, 11)
	r.hint:SetWidth(446)
	r.hint:SetText(txt)
	r.hint:SetTextColor(GM.RGB(not covered and "err"
		or large and "warn" or "text"))
	r.hint:Show()
	-- right-aligned, clear of ALL BUY/PREPAID: a double click on the
	-- trigger must never land on CONFIRM
	local bNo = DetBtn(r, 2, "CANCEL", "textDim", function()
		ui.arm = nil
		OU.Refresh()
	end, 60)
	bNo:ClearAllPoints(); bNo:SetPoint("BOTTOMRIGHT", -8, 8)
	local bYes = DetBtn(r, 1, "CONFIRM " .. n .. (large and " ORDERS" or ""),
		large and "warn" or "accent", function()
			BatchPost(plan, arm.board, arm.mats, qty, ttl)
		end, large and 128 or 92)
	bYes:ClearAllPoints(); bYes:SetPoint("RIGHT", bNo, "LEFT", -6, 0)
	r:Show()
end

local function EntryHeight(e, vm)
	if e.batch then return BATCH_H end
	if e.det then
		local int = e.item and RowIntent(e.item, vm)
			or (W.Intent and W.Intent(e.det)) or "off"
		return int == "off" and DET_OFF_H or DET_H
	end
	if e.sec then return SEC_H end
	if e.want or e.commit or e.mine or e.cod then return SUB_H end
	return ROW_H
end

local function SpinePaint(vm)
	local disp = SpineDisp(vm)
	ui.emptyHint:SetShown(#disp == 0)
	local viewH = (ui.listP:GetHeight() or 354) - 32
	local total = 0
	for _, e in ipairs(disp) do
		total = total + EntryHeight(e, vm)
	end
	ui.scroll = math.max(0, math.min(ui.scroll or 0,
		math.max(0, total - viewH)))
	local y, ri, di, itemIdx = 0, 0, 0, 0
	for _, e in ipairs(disp) do
		local h = EntryHeight(e, vm)
		if (e.item or e.svc) and not e.det then
			itemIdx = itemIdx + 1
		end
		if y + h > ui.scroll and y < ui.scroll + viewH then
			if e.det or e.batch then
				di = di + 1
				if di > #ui.det then ui.MakeDet(di) end
				local r = ui.det[di]
				r:ClearAllPoints()
				r:SetPoint("TOPLEFT", 8, -28 - (y - ui.scroll))
				if e.det then DetRow(r, e, vm)
				else BatchRow(r, e, vm) end
			else
				ri = ri + 1
				if ri > #ui.rows then ui.MakeRow(ri) end
				local r = ui.rows[ri]
				r:ClearAllPoints()
				r:SetPoint("TOPLEFT", 8, -28 - (y - ui.scroll))
				PaintRow(r, e, vm, itemIdx % 2 == 0)
			end
		end
		y = y + h
		if y - ui.scroll > viewH + 60 then break end
	end
	for i = ri + 1, #ui.rows do ui.rows[i]:Hide() end
	for i = di + 1, #ui.det do ui.det[i]:Hide() end
	local n = 0
	for _, e in ipairs(disp) do
		if (e.item or e.svc) and not e.det then n = n + 1 end
	end
	local anyOpen = false
	for _, k in ipairs(ui.secKeys or {}) do
		if not ui.fold[k] then anyOpen = true break end
	end
	ui.collapseBtn.text:SetText(anyOpen and "COLLAPSE" or "EXPAND")
	ui.collapseBtn:SetShown(#(ui.secKeys or {}) > 0)
	ui.listP.title:SetText("STOREFRONT — " .. tostring(ui.board or "no board")
		.. " · " .. n .. " items")
	-- count corner is where the header controls live — stay out
	ui.listP.count:SetText("")
end

-- ============ cross-board mesh search ([MESH] toggle) ============

local function MeshPickerPaint()
	local q, qnum = CleanQuery(ui.filter:GetText())
	local idx = BrowseIndex()
	local hits, matched = idx, #idx
	if q ~= "" then
		hits, matched = {}, 0
		for _, e in ipairs(idx) do
			if (e.lname ~= "" and e.lname:find(q, 1, true))
				or (qnum and tostring(e.id):find(qnum, 1, true)) then
				matched = matched + 1
				if matched <= BROWSE_MAX then hits[matched] = e end
				if matched == BROWSE_MAX then break end
			end
		end
	end
	local limit = math.min(matched, BROWSE_MAX)
	ui.listP.title:SetText("MESH SEARCH — pick an item"
		.. (limit > 0 and (" · " .. limit .. " match") or ""))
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
	for i = visible + 1, #ui.browseRows do ui.browseRows[i]:Hide() end
end

local function MeshSearchPaint()
	ui.emptyHint:Hide()
	ui.collapseBtn:Hide()
	ui.searchBack:SetShown(ui.searchItem ~= nil)
	if not ui.searchItem then
		for i = 1, #ui.rows do ui.rows[i]:Hide() end
		for i = 1, #ui.det do ui.det[i]:Hide() end
		MeshPickerPaint()
		return
	end
	for i = 1, #ui.browseRows do ui.browseRows[i]:Hide() end
	local rows, _, age = OR.SearchRows()
	rows = rows or {}
	local name = GM.ItemNameOr(ui.searchItem)
	ui.listP.title:SetText(("MESH SEARCH — %s · %d listings · %ds")
		:format(name, #rows, age or 0))
	ui.listP.count:SetText("")
	local visible = GM.Widgets.FitCount(ui.listP, 28, ROW_H, BROWSEROWS, 6)
	for i = #ui.rows + 1, visible do ui.MakeRow(i) end
	ui.browseScroll = math.min(ui.browseScroll, math.max(0, #rows - visible))
	for i = 1, visible do
		local r = ui.rows[i]
		local e = rows[i + ui.browseScroll]
		if not e then
			r:Hide()
		else
			HideAll(r)
			r:SetHeight(ROW_H)
			r:ClearAllPoints()
			r:SetPoint("TOPLEFT", 8, -28 - (i - 1) * ROW_H)
			local icon = GM.ItemIcon(ui.searchItem)
			if icon then
				r.icon:SetTexture(icon)
				r.icon:Show()
			end
			r.item:SetText("[" .. (e.board or "?") .. "] " .. name)
			r.item:SetTextColor(GM.NameColor(ui.searchItem))
			r.item:Show()
			local flags = {}
			if e.backed == false then flags[#flags + 1] = "unfunded" end
			r.status:SetText(string.format("x%d @%s · %s  %s",
				e.rem or 0, GoldText(e.ppu or 0),
				e.poster or "?", table.concat(flags, " ")))
			r.status:Show()
			r.claim.text:SetText("CLAIM")
			r.claim:SetWidth(52)
			r.claim.text:SetWidth(44)
			r.claim:Show()
			r.claim:SetAction(function()
				OR.Claim(e.board, e.oid, ClaimUnits())
				ui.postMsg:SetText("claim staged (flush to apply)")
				OU.Refresh()
			end)
			r:Show()
		end
	end
	for i = visible + 1, #ui.rows do ui.rows[i]:Hide() end
end

-- ============ View-Model & Refresh ============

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
	local wantsByItem, mineByItem, oweByItem = {}, {}, {}
	for _, o in ipairs(orders) do
		if o.itemID then
			local k = GM.ItemKey(o.itemID)
			local w = wantsByItem[k] or {}
			w[#w + 1] = o
			wantsByItem[k] = w
		end
		for _, c in ipairs(o.commits or {}) do
			if c.crafterUUID == me and c.state == "active" then
				local k = GM.ItemKey(o.itemID)
				local m = mineByItem[k] or {}
				m[#m + 1] = { order = o, commit = c }
				mineByItem[k] = m
				oweByItem[k] = (oweByItem[k] or 0)
					+ ((c.units or 0) - (c.unitsFilled or 0))
			end
		end
	end
	-- mine first inside a wants list — owner sees their own order
	-- (and its commits) before competitors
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
			local k = GM.ItemKey(id)
			local t = codByItem[k] or {}
			t[#t + 1] = hit
			codByItem[k] = t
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
	if not ui or ui.posting then return end
	vm = vm or Data()

	-- board buttons
	local boards = vm.boards
	ui.board = vm.board
	if vm.remote then OR.RelayAsk(ui.board) end
	for _, b in ipairs(ui.boardBtns) do b:Hide() end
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
		btn:SetAction(function()
			ui.board = bn; ui.arm = nil; ui.scroll = 0; OU.Refresh()
		end)
		ui.boardBtns[i] = btn
	end

	-- header reserve & mesh status pill
	local res = vm.reserve
	local h = "live via mesh"
	if res > 0 then
		h = ("reserved %s · "):format(GoldText(res)) .. h
	end
	if vm.underfunded then
		h = GM.CC("err") .. "UNDERFUNDED RESERVES · " .. h .. "|r"
	end
	ui.hint:SetText(h)

	-- craft tabs: storefront nodes vs WritsUI panes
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

	-- command & publish bar state
	local q = ui.filter:GetText() or ""
	ui.filterClear:SetShown(q ~= "")
	ui.meshBtn.text:SetTextColor(GM.RGB(ui.mesh and "accent" or "textDim"))
	PaintPanel(ui.meshBtn, ui.mesh and "contHighest" or "contHigh",
		ui.mesh and "accent" or "outlineVar")

	local dirty = W.ShopDirty()
	local nStand = StandingCount()
	if dirty then
		ui.dirty:SetText(nStand > 0
			and ("● " .. nStand .. " unpublished")
			or "● unpublished")
		ui.dirty:SetTextColor(GM.RGB("warn"))
		ui.dirty:Show()
		PaintPanel(ui.publishBtn, "accent")
		ui.publishBtn.text:SetTextColor(GM.RGB("onAccent"))
	elseif nStand > 0 then
		ui.dirty:SetText("● Roster live")
		ui.dirty:SetTextColor(GM.RGB("pos"))
		ui.dirty:Show()
		PaintPanel(ui.publishBtn, "contHigh")
		ui.publishBtn.text:SetTextColor(GM.RGB("textDim"))
	else
		ui.dirty:Hide()
		PaintPanel(ui.publishBtn, "contHigh")
		ui.publishBtn.text:SetTextColor(GM.RGB("textDim"))
	end

	-- spine vs cross-board mesh search
	ui.searchBack:SetShown(ui.mesh and ui.searchItem ~= nil)
	local showClaim = (not ui.mesh) or (ui.searchItem ~= nil)
	ui.claimQty:SetShown(showClaim)
	ui.claimLbl:SetShown(showClaim)
	if ui.mesh then
		MeshSearchPaint()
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

function OU.GetFrame()
	Build()
	return ui.frame
end

function OU.Toggle()
	if ui and ui.frame and ui.frame:IsShown() then OU.Hide()
	else OU.Show() end
end

if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		GM.View.Coalesced("orders", function()
			if ui and ui.frame and ui.frame:IsShown() then
				OU.Refresh()
			end
		end)
	end)
end

GM.Module.Register({
	id = "orders", label = "WRITS", short = "WRIT", order = 70,
	hint = "Post and fill buy orders or browse crafting services.",
	view = {
		Show = OU.Show, Hide = OU.Hide, Toggle = OU.Toggle,
		Data = Data,
		Refresh = OU.Refresh,
		IsShown = function() return ui and ui.frame and ui.frame:IsShown() end,
	},
	commands = {
		{ { "orders", "writs", "writ" }, function() GM.View.Toggle("orders") end },
	},
})
