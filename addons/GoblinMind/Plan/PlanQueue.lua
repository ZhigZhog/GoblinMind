local _, GM = ...

-- TSM-styled plan window: item header, verbose stats column, trend
-- region, and the click-per-step queue. Every protected auction call is
-- still one hardware click — this file only arranges information.

GM.PlanQueue = { plan = nil, stepIndex = 1, itemID = nil, item = nil }

local PQ = GM.PlanQueue
local pendingVendorBuy
local ROWS = 6
local ui = { art = {} }
-- forward declarations: Build's OnUpdate tick and Refresh both call
-- these, but the definitions sit below Build in source order
local PlanFrac, ApplyProg, protD
PQ.protectedOk = PQ.protectedOk or {}
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

local sqrt = sqrt or math.sqrt

-- Segments are drawn as interpolated dots — no SetRotation dependency
-- and the plot can never overshoot the chart's bounds.
local function Dot(parent, x, y, size, rgbKey)
	local t = parent:CreateTexture(nil, "OVERLAY")
	tinsert(ui.art, t)
	local r, g, b = GM.RGB(rgbKey or "text")
	t:SetColorTexture(r, g, b, 1)
	t:SetSize(size, size)
	t:SetPoint("CENTER", parent, "BOTTOMLEFT", x, y)
	return t
end

local function Segment(parent, x1, y1, x2, y2, key)
	local dx, dy = x2 - x1, y2 - y1
	local steps = math.max(1, floor(sqrt(dx * dx + dy * dy) / 2))
	for i = 0, steps do
		Dot(parent, x1 + dx * i / steps, y1 + dy * i / steps, 2, key or "accent")
	end
end

local function BuildRow(parent, i)
	local row = GM.Widgets.TextRow(parent, { h = 22,
		fill = i % 2 == 0 and "contLow" or "contLowest", border = "contLowest",
		cols = {
			{ key = "num", left = 10, w = 18, font = GM.FONT_MED, size = 11, color = "textDim", align = "LEFT" },
			{ key = "act", left = 34, w = 100, font = GM.FONT_MED, size = 11, align = "LEFT" },
			{ key = "qty", left = 140, right = -176, size = 11, color = "textDim" },
			{ key = "price", left = 288, right = -10, rightFirst = true, font = GM.FONT_MED, size = 11, align = "RIGHT" },
		},
	})
	row:SetPoint("TOPLEFT", 4, -4 - (i - 1) * 22)
	row:SetPoint("TOPRIGHT", -4, -4 - (i - 1) * 22)
	row.edge = row:CreateTexture(nil, "ARTWORK")
	row.edge:SetPoint("TOPLEFT")
	row.edge:SetPoint("BOTTOMLEFT")
	row.edge:SetWidth(3)
	row.edge:SetColorTexture(GM.RGB("accent"))
	row.edge:Hide()
	return row
end

-- the list fills the column's slack between the fixed panes and the
-- pinned summary/buttons — rows fit the pane's live height and the
-- pool grows to it in paint; ROWS is the pre-arrange fallback
local function ListWant()
	return math.max(1, GM.Widgets.FitCount(ui.list, 0, 22, ROWS))
end

-- grouped label/value rows for the stats column. First element is the
-- internal English key (indexes ui.statText/statLabel); second is the
-- literal L() display label so the extractor registers it. The source
-- label still flips dynamically — see ui.statLabel["listed"].
local L = GM.L or function(s) return s end
local STAT_SECTIONS = {
	{ L("PRICE"),   { { "fair price",    L("fair price") },
		{ "fair range",   L("fair range") } } },
	{ L("TREND"),   { { "long-run avg",  L("long-run avg") },
		{ "recent change", L("recent change") } } },
	{ L("MARKET"),  { { "lowest ask",    L("lowest ask") },
		{ "sells/day",    L("sells/day") },
		{ "listed",       L("listed") } } },
	{ L("SIGNAL"),  { { "reset signal",  L("reset signal") } } },
	{ L("ACCOUNT"), { { "gold",          L("gold") },
		{ "spend limit",  L("spend limit") },
		{ "min profit",   L("min profit") } } },
}
local PAD, GAP = 10, 8
local WIN_W = 768
local LEFT_W = 464
local STATS_W = WIN_W - 2 * PAD - GAP - LEFT_W
local STAT_ROW_W = STATS_W - 20 - GAP

local function SetStatLabel(label, value, text)
	local W = GM.Widgets
	label:SetText(text)
	local width = math.max(105, math.ceil(W.TextWidth(label)))
	width = math.min(width, math.floor(STAT_ROW_W * 2 / 3))
	label:SetWidth(width)
	value:SetWidth(STAT_ROW_W - width)
	W.FitText(label, text, width)
end

local function BuildStats(parent)
	ui.statText = {}
	ui.statLabel = {}
	local y, rowH = -28, 18
	for _, sec in ipairs(STAT_SECTIONS) do
		local h = GM.MakeFontString(parent, GM.FONT_MED, 10, "primary")
		h:SetPoint("TOPLEFT", 8, y)
		h:SetWidth(STATS_W - 16)
		h:SetJustifyH("LEFT")
		h:SetWordWrap(false)
		GM.Widgets.FitText(h, sec[1])
		y = y - 15
		for i, rowDef in ipairs(sec[2]) do
			local key = rowDef[1]
			if i % 2 == 1 then
				local bg = parent:CreateTexture(nil, "BACKGROUND")
				bg:SetPoint("TOPLEFT", 4, y)
				bg:SetPoint("TOPRIGHT", -4, y)
				bg:SetHeight(rowH)
				bg:SetColorTexture(GM.RGB("contLowest"))
			end
			local lab = GM.MakeFontString(parent, GM.FONT, 11, "textDim")
			lab:SetPoint("TOPLEFT", 10, y - 4)
			lab:SetJustifyH("LEFT")
			lab:SetWordWrap(false)
			ui.statLabel[key] = lab
			local val = GM.MakeFontString(parent, GM.FONT_MED, 11, "text")
			val:SetPoint("TOPRIGHT", -10, y - 4)
			val:SetJustifyH("RIGHT")
			val:SetWordWrap(false)
			ui.statText[key] = val
			SetStatLabel(lab, val, rowDef[2])
			y = y - rowH
		end
		y = y - 9
	end
	local hint = GM.MakeFontString(parent, GM.FONT, 10, "textDim")
	hint:SetPoint("BOTTOMLEFT", 10, 8)
	hint:SetWidth(STATS_W - 20)
	hint:SetJustifyH("LEFT")
	hint:SetWordWrap(false)
	GM.Widgets.FitText(hint, GM.L("drop · shift-click · /goblin [link]"))
	ui.statHint = hint
end

-- step-table column labels per plan kind — mode'd plans put the item
-- name in col 3 and step.desc/source detail in col 4, so the headers
-- say what the function actually shows instead of always "QTY/PRICE"
local HEAD_COLS = {
	postscan     = { "ITEM", "POST @" },
	cancelscan   = { "ITEM", "UNDER @" },
	shopscan     = { "ITEM", "BUY @" },
	craft        = { "ITEM", "SOURCE" },
	vendoring    = { "ITEM", "VENDOR" },
	warehousing  = { "ITEM", "WHERE" },
	mailing      = { "ITEM", "TO" },
	destroying   = { "ITEM", "VALUE" },
	reset        = { "ITEM", "PRICE" },
	ladder       = { "QTY", "UNIT PRICE" },
}

local function Build()
	if ui.frame then return end

	-- strata/raise convention lives in W.Window: HIGH + Toplevel +
	-- manual raise = stack WITH TSM/Ellesmere panels, last-clicked wins
	local frame = GM.Widgets.Window({
		name = "GoblinMindPlanFrame", w = WIN_W, h = 542,
		noChrome = true, -- title strip/close here are bespoke
	})
	-- the bar animates within a step (cast progress) — Refresh is
	-- event-driven so a 4s cast would sit still between events; a
	-- 0.1s tick on the window keeps it moving while a plan is armed
	local tick = 0
	frame:SetScript("OnUpdate", function(_, dt)
		tick = tick + dt
		if tick < 0.1 then return end
		tick = 0
		if ui.scanFrac or not ui.planFrac then return end
		ui.planFrac = PlanFrac()
		ApplyProg()
	end)

	local title = GM.MakeFontString(frame, GM.FONT_BOLD, 13, "accent")
	title:SetPoint("TOPLEFT", 14, -10)
	title:SetText("GOBLINMIND")
	ui.titleFs = title
	-- module tab strip rides the title row like every other window —
	-- dash↔plan is a mode of this window, so the strip rebuilds on
	-- Refresh when the current key flips
	if GM.Dashboard and GM.Dashboard.AddTabs then
		GM.Dashboard.AddTabs(frame, title,
			PQ.homeMode and "dash" or "plan")
	end
	-- first-show font heal: the window builds HIDDEN at login (Prewarm)
	-- and fontstrings on a hidden frame may never rasterize — the
	-- one-shot login FixupFonts can't reach text that only exists after
	-- that. Re-applying on show covers whatever shape the first-load
	-- failure takes; cheap no-op once fonts are live.
	frame:HookScript("OnShow", function()
		if GM.FixupFonts then GM.FixupFonts() end
	end)

	-- scan buttons ride the title strip — subtle button rects so they
	-- read as actions, not navigation tabs
	local function TitleBtn(label, w, onclick, tip)
		return GM.Widgets.Button(frame, {
			w = w, h = 22, label = label, raw = true, onClick = onclick,
			font = GM.FONT_MED, size = 11, wrap = false, tip = tip,
			fill = "contHigh", border = "outlineVar", textColor = "text",
			hoverFill = "contHighest", hoverColor = "accent", busyColor = "textDim",
		})
	end
	-- action buttons ride a dedicated strip under the title bar —
	-- navigation lives in the shared tab strip; these are the
	-- window-specific actions only
	ui.postScan = TitleBtn("POST SCAN", 84, function() GM.Auctioning.PostScan() end,
		"Scan bag items for posting")
	ui.cancelScan = TitleBtn("CANCEL SCAN", 104, function() GM.Auctioning.CancelScan() end,
		"Scan own auctions for undercuts")
	ui.fullScan = TitleBtn("FULL SCAN", 84, function() GM.AH.FullScan() end,
		"Refresh the full AH book")
	-- appears only when the targeted item was captured from ANOTHER
	-- player's chat link — click → writ compose to that poster
	ui.writBtn = TitleBtn("WRIT", 130, function() PQ.OpenWrit() end,
		"Request this craft from the player who linked it")

	ui.age = GM.MakeFontString(frame, GM.FONT, 10, "textDim")
	-- box spans the strip to the scan buttons; RIGHT-justified so a
	-- long age string grows left — a left-justified box overflows
	-- rightward and clips at the window edge (wider adopted fonts
	-- pushed the string over)
	ui.age:SetWidth(330)
	ui.age:SetJustifyH("RIGHT")
	ui.age:SetWordWrap(false)

	-- close X rides the title corner like every other window —
	-- frame.closeBtn also gives the module tab strip its right bound
	local close = GM.Widgets.XBtn(frame, 16)
	close:SetPoint("TOPRIGHT", -6, -6)
	close:SetAction(function() GM.Widgets.CloseWindow(frame) end)
	frame.closeBtn = close
	-- freshness text lives on the action-strip row's right edge —
	-- the title row is title + module tabs now and a long age string
	-- collides with the last tabs
	ui.age:SetPoint("TOPRIGHT", -14, -33)

	local rule = frame:CreateTexture(nil, "BORDER")
	rule:SetColorTexture(GM.RGB("outlineVar"))
	rule:SetPoint("TOPLEFT", PAD, -56)
	rule:SetPoint("TOPRIGHT", -PAD, -56)
	rule:SetHeight(1)

	-- ===== left column =====

	-- Item header: the shared slot widget — RefreshItemText owns
	-- name/sub content (scan state, step display, soulbound flags)
	ui.item = GM.Widgets.ItemSlot(frame, {
		icon = 44, w = LEFT_W,
		hint = "drop item here · shift-click one · /goblin [link]",
		onItem = function(id, link) GM.TargetItem(id, link) end,
	})
	ui.icon, ui.iconBtn = ui.item.icon, ui.item.iconBtn

	-- Trend chart region
	ui.chart = GM.Widgets.Panel(frame, { fill = "contLowest" })
	if GM.ChromePanel then GM.ChromePanel(ui.chart) end
	ui.chart.title = GM.MakeFontString(ui.chart, GM.FONT_MED, 10, "primary")
	ui.chart.title:SetPoint("TOPLEFT", 8, -5)
	ui.chart.title:SetText("PRICE · VOLUME")
	ui.chart.msg = GM.MakeFontString(ui.chart, GM.FONT, 10, "textDim")
	ui.chart.msg:SetPoint("CENTER", 0, -8)
	-- nothing drawn may escape the chart region
	if ui.chart.SetClipsChildren then ui.chart:SetClipsChildren(true) end
	-- hover surfaces: the chart explains its coverage; the lower band
	-- explains the derived-metric readouts (armed only when drawn)
	ui.chart:EnableMouse(true)
	GM.Widgets.Tip(ui.chart, function() return ui.chart.tipLines end)
	ui.chart.readsHover = CreateFrame("Frame", nil, ui.chart)
	ui.chart.readsHover:SetPoint("BOTTOMLEFT", 8, 8)
	ui.chart.readsHover:SetPoint("BOTTOMRIGHT", -80, 8)
	ui.chart.readsHover:SetHeight(48)
	ui.chart.readsHover:EnableMouse(false)
	GM.Widgets.Tip(ui.chart.readsHover,
		"Derived at reference price — not realized sales")

	-- Steps header
	ui.header = GM.Widgets.Panel(frame, { fill = "contHigh" })
	local header = ui.header
	if GM.ChromePanel then GM.ChromePanel(header, { l = 6, t = 6, r = 6, b = 6 }) end
	ui.headerCols = {}
	for _, h in ipairs({ { "#", "LEFT", 10 }, { "ACTION", "LEFT", 34 }, { "QTY", "LEFT", 140 }, { "UNIT PRICE", "RIGHT", -10 } }) do
		local fs = GM.MakeFontString(header, GM.FONT_MED, 10, "primary")
		fs:SetPoint(h[2], h[3], 0)
		fs:SetText(h[1])
		ui.headerCols[h[1]] = fs
	end
	ui.stepRange = GM.MakeFontString(header, GM.FONT, 10, "textDim")
	ui.stepRange:SetPoint("LEFT", 224, 0)
	ui.stepRange:SetWidth(130)
	ui.stepRange:SetJustifyH("CENTER")
	ui.stepRange:SetWordWrap(false)

	-- Step rows
	ui.list = GM.Widgets.Panel(frame, { fill = "contLowest" })
	if GM.ChromePanel then GM.ChromePanel(ui.list) end
	ui.list:EnableMouseWheel(true)
	ui.list:SetScript("OnMouseWheel", function(_, d)
		local maxOff = math.max(0,
			(PQ.plan and #PQ.plan.steps or 0) - ListWant())
		ui.manualOff = math.min(math.max(
			(ui.stepOff or 0) - d * 2, 0), maxOff)
		PQ.Refresh()
	end)
	ui.rows = {}
	for i = 1, ROWS do ui.rows[i] = BuildRow(ui.list, i) end

	-- ===== right column: grouped stats, full height =====
	ui.stats = GM.Widgets.Panel(frame, { fill = "contLow" })
	local stats = ui.stats
	if GM.ChromePanel then GM.ChromePanel(stats) end
	local stTitle = GM.MakeFontString(stats, GM.FONT_MED, 10, "primary")
	stTitle:SetPoint("TOPLEFT", 8, -6)
	stTitle:SetText("ITEM & ACCOUNT")
	BuildStats(stats)

	-- Summary strip: verdict-colored left edge + wrapped text
	ui.sumBar = GM.Widgets.Panel(frame, { fill = "contLowest" })
	if GM.ChromePanel then GM.ChromePanel(ui.sumBar, { l = 6, t = 6, r = 6, b = 6 }) end
	ui.sumEdge = ui.sumBar:CreateTexture(nil, "ARTWORK")
	ui.sumEdge:SetPoint("TOPLEFT")
	ui.sumEdge:SetPoint("BOTTOMLEFT")
	ui.sumEdge:SetWidth(3)
	ui.sumEdge:SetColorTexture(GM.RGB("accent"))
	-- two controlled lines: verdict/status on top, costs/result below
	ui.summary = GM.MakeFontString(ui.sumBar, GM.FONT_MED, 11, "text")
	ui.summary:SetPoint("TOPLEFT", 10, -6)
	ui.summary:SetPoint("TOPRIGHT", -6, -6)
	ui.summary:SetJustifyH("LEFT")
	ui.summary2 = GM.MakeFontString(ui.sumBar, GM.FONT, 10, "textDim")
	ui.summary2:SetPoint("TOPLEFT", ui.summary, "BOTTOMLEFT", 0, -3)
	ui.summary2:SetPoint("TOPRIGHT", ui.summary, "BOTTOMRIGHT", 0, -3)
	ui.summary2:SetJustifyH("LEFT")
	ui.summary:SetWordWrap(false)
	-- thin progress bar along the bottom edge of the summary strip
	ui.prog = GM.Widgets.Progress(ui.sumBar, { height = 2 })
	ui.summary2:SetWordWrap(false)
	ui.prog:Hide()

	-- buttons align under the left column (the plan table's edge)
	ui.exec = GM.Widgets.Button(frame, {
		w = 190, h = 30, size = 12, wrap = false, raw = true, label = "EXECUTE NEXT STEP",
		fill = "accent", textColor = "contLowest",
		hoverFill = "contHighest", hoverColor = "accent",
		disabledFill = "contHigh", disabledColor = "textDim",
		onClick = function() PQ.ExecuteNext() end,
	})
	-- the exec label stays imperative-short — the WHY (venue net %,
	-- budget deficit) hovers instead of bleeding past a 190px button
	GM.Widgets.Tip(ui.exec, function()
		if PQ.venueWarnTip then
			return { PQ.venueWarn .. " · CONFIRM", PQ.venueWarnTip }
		end
		if PQ.budgetWarn then
			return { "OVER BUDGET · CONFIRM",
				"spend exceeds the account by "
					.. GM.Money(PQ.budgetWarn) }
		end
	end)
	ui.rescan = GM.Widgets.Button(frame, {
		w = 104, h = 30, font = GM.FONT_MED, size = 11, wrap = false, raw = true, label = "RESCAN",
		fill = "contHigh", textColor = "text", hoverFill = "contHighest", busyColor = "textDim",
		onClick = function() PQ.Rescan() end,
	})
	ui.skip = GM.Widgets.Button(frame, {
		w = 80, h = 30, font = GM.FONT_MED, size = 11, wrap = false, raw = true, label = "SKIP",
		fill = "contMedium", hoverFill = "contHigh", disabledFill = "contLowest",
		onClick = function() PQ.SkipStep() end,
	})
	-- manual CLEAR abandons the scan context too — 0-hit scan
	-- finishes also call ClearPlan but keep scanMode for RESCAN
	ui.clear = GM.Widgets.Button(frame, {
		w = 64, h = 30, font = GM.FONT_MED, size = 11, wrap = false, raw = true, label = "CLEAR",
		fill = "contMedium", hoverFill = "contHigh", disabledFill = "contLowest",
		onClick = function()
			PQ.scanMode = nil
			PQ.ClearPlan()
		end,
	})

	-- home overlay: the dashboard lives INSIDE this window — covers
	-- the whole content region when home mode is on
	ui.home = CreateFrame("Frame", nil, frame)
	ui.home:SetPoint("TOPLEFT", PAD, -64)
	ui.home:SetPoint("BOTTOMRIGHT", -PAD, 8)
	if GM.Dashboard and GM.Dashboard.MountHome then
		ui.homeRefresh = GM.Dashboard.MountHome(ui.home)
	end
	ui.home:Hide()

	-- ============ layout wiring ============
	-- the title strip, close ×, age text, and rule stay hand-anchored
	-- chrome; everything below the rule is one managed tree — action
	-- strip over a main row: left column (item → chart → header →
	-- list → summary → buttons) + the full-height stats pane
	local u = GM.ui
	local root = u:AttachRoot(frame, {
		direction = "column", gap = "sm",
		pad = { top = 34, right = PAD, bottom = 8, left = PAD },
	})
	local act = u:Row(root, { gap = "sm" })
	root:Add(act, { height = 22 })
	ui.actRow = act
	local function ActBtn(fr, w)
		local nd = u:Adopt(fr, { width = w, height = 22 })
		act:Add(nd, { width = w, height = 22 })
		return nd
	end
	ui.postScanNode = ActBtn(ui.postScan, 84)
	ui.cancelScanNode = ActBtn(ui.cancelScan, 104)
	ui.fullScanNode = ActBtn(ui.fullScan, 84)
	-- conditional node: SetVisible(false) collapses its slot so the
	-- strip doesn't carry a dead gap when there is no poster
	ui.writNode = u:Adopt(ui.writBtn)
	act:Add(ui.writNode, { width = 130, height = 22 })
	ui.writNode:SetVisible(false)

	local main = u:Row(root, { gap = "sm" })
	root:Add(main, { height = "fill" })
	ui.planBody = main
	local left = u:Column(main, { gap = "xs" })
	main:Add(left, { width = LEFT_W, height = "fill" })
	local function LeftPanel(fr, h)
		left:Add(u:Adopt(fr, { width = LEFT_W, height = h }),
			{ height = h })
	end
	LeftPanel(ui.item, 56)
	LeftPanel(ui.chart, 150)
	LeftPanel(ui.header, 18)
	-- the list takes the column's slack and its row pool refits to it —
	-- the summary strip + action buttons stay pinned to the bottom edge
	left:Add(u:Adopt(ui.list, { width = LEFT_W }), { height = "fill" })
	LeftPanel(ui.sumBar, 42)
	local btns = u:Row(left, { gap = "sm", justify = "end" })
	left:Add(btns, { height = 30 })
	local function BtmBtn(fr, w)
		btns:Add(u:Adopt(fr, { width = w, height = 30 }),
			{ width = w, height = 30 })
	end
	BtmBtn(ui.clear, 64) BtmBtn(ui.skip, 80)
	BtmBtn(ui.rescan, 104) BtmBtn(ui.exec, 190)
	main:Add(u:Adopt(stats, { width = STATS_W }),
		{ width = "fill", height = "fill" })
	-- the managed subtree was created after the home overlay — it
	-- wins sibling ordering unless the overlay's level climbs past it
	ui.home:SetFrameLevel(frame:GetFrameLevel() + 200)

	-- ===== writ compose popover =====
	-- the action-strip WRIT button opens this when the target was
	-- captured from another player's chat link — a GMW1 mail request
	-- to that poster. Fielded by hand on purpose: barks have no
	-- protocol, so the user confirms every field before it mails
	local pop = GM.Widgets.Panel(frame, { fill = "contHigh" })
	pop:SetSize(400, 96)
	pop:SetFrameLevel(frame:GetFrameLevel() + 60)
	pop.title = GM.MakeFontString(pop, GM.FONT_BOLD, 9, "secondary")
	pop.title:SetPoint("TOPLEFT", 8, -5)
	pop.to = GM.Widgets.EditBox(pop, 130, "recipient…")
	pop.to:SetPoint("TOPLEFT", 8, -24)
	pop.qty = GM.Widgets.EditBox(pop, 40, "qty")
	pop.qty:SetPoint("LEFT", pop.to, "RIGHT", 6, 0)
	pop.gold = GM.Widgets.GoldEdit(pop, 108)
	pop.gold:SetPoint("LEFT", pop.qty, "RIGHT", 6, 0)
	-- GoldEdit paints ~30px past its declared width — mats clears
	-- the trailing "c" label, not the frame edge
	pop.mats = GM.Widgets.Btn(pop, 66, "buyer", function()
		local nx = { buyer = "crafter", crafter = "prepaid",
			prepaid = "buyer" }
		pop.mats.text:SetText(nx[pop.mats.text:GetText()] or "buyer")
	end)
	pop.mats:SetPoint("LEFT", pop.gold, "RIGHT", 32, 0)
	pop.note = GM.Widgets.EditBox(pop, 300, "note…")
	pop.note:SetPoint("TOPLEFT", 8, -46)
	pop.send = GM.Widgets.Btn(pop, 64, "SEND", function()
		local char = strtrim(pop.to:GetText() or "")
		if char == "" then return end
		local qty = math.max(1, math.floor(
			tonumber(pop.qty:GetText()) or 1))
		local wid = GM.Writs and GM.Writs.MailRequest(char, {
			name = pop.itemName or "work request",
			ref = pop.itemID and tostring(pop.itemID),
			itemID = pop.itemID, qty = qty,
			offer = pop.gold:GetCopper(),
			mats = pop.mats.text:GetText() or "buyer",
			deliver = "cod",
			note = pop.note:GetText() })
		GM.Print(wid and (GM.CC("accent") ..
			"mail-writ sent to " .. char .. "|r")
			or "writ send failed")
		pop:Hide()
	end)
	pop.send:SetPoint("TOPRIGHT", -8, -46)
	pop.hint = GM.MakeFontString(pop, GM.FONT, 9, "textDim")
	pop.hint:SetPoint("TOPLEFT", 8, -70)
	pop.hint:SetText("sends a [GM Writ] letter — the recipient " ..
		"needs no addon; you track it under MY WRITS")
	pop:Hide()
	ui.writPop = pop

	ui.frame = frame
	-- CreateFrame defaults to visible — Build is called from scan
	-- paths (ScanStatus etc.) that must NOT pop the window; visibility
	-- is driven by Toggle/Show and the AH window's lifecycle
	frame:Hide()
	-- repaint when async item names resolve so bare-id targets
	-- (/goblin 4238) flip to real names without a rescan — gated on
	-- visibility like every other subscriber: an unguarded refresh
	-- here re-renders (and re-requests) unresolved ids while hidden,
	-- feeding the same event bursts that triggered it
	GM.OnItemInfoLoaded(function()
		if ui and ui.frame and ui.frame:IsShown() then PQ.Refresh() end
	end)
end

function PQ.Toggle()
	Build()
	ui.frame:SetShown(not ui.frame:IsShown())
end

-- plans the expected-loss verdict judges: solved item plans and reset
-- buys. Scan plans carry no ev; an unwind is a loss on purpose (abort
-- recovers capital) — gating it would block the way out
local function Verdicted(plan)
	return plan and (not plan.mode
		or plan.mode == "reset" and plan.name ~= "unwind") or false
end

function PQ.Show()
	Build()
	-- AH-context plans render inside the market terminal when the AH
	-- session window is open — the standalone window keeps non-AH
	-- modes (warehousing/mailing/craft/destroying) and everything
	-- when the session window is down
	if GM.View.IsShown("ah")
		and (PQ.itemID or PQ.plan)
		and (not PQ.plan or not PQ.plan.mode
			or PQ.plan.mode == "postscan" or PQ.plan.mode == "cancelscan"
			or PQ.plan.mode == "shopscan" or PQ.plan.mode == "reset"
			or PQ.plan.mode == "ladder") then
		local oid = PQ.plan and PQ.plan.itemID or PQ.itemID
		GM.AHUI.OpenMarket(oid, nil,
			(oid == PQ.itemID and PQ.itemKey)
				or (PQ.plan and PQ.plan.itemKey) or nil)
		return
	end
	ui.frame:Show()
	PQ.Refresh()
end

function PQ.Hide()
	if ui.frame then ui.frame:Hide() end
end

function PQ.IsShown()
	return ui and ui.frame and ui.frame:IsShown() or false
end

-- build at login so the first AH visit doesn't pay widget-creation
-- cost live
function PQ.Prewarm()
	Build()
end

function PQ.GetFrame()
	Build()
	return ui.frame
end

-- transient scan-progress line (post/cancel scans write here while
-- their serialized book queries work through the queue)
function PQ.ScanStatus(text)
	Build()
	ui.summary:SetText(text)
end

-- live fraction through the armed craft's current cast — fills the
-- bar WHILE the spell is channeling instead of only on completion.
-- spellID (return 9) confirms it's our recipe; clients without it
-- fall back to any tradeskill cast matching the step's name.
local function CastFrac(armed)
	if not (UnitCastingInfo and armed) then return 0 end
	local ok, name, startMS, endMS, tradeSkill, spellID =
		pcall(function()
			local n, _, _, s, e, t, _, _, sp =
				UnitCastingInfo("player")
			return n, s, e, t, sp
		end)
	if not ok or not (startMS and endMS and endMS > startMS) then
		return 0
	end
	if spellID and armed.recipeID and spellID ~= armed.recipeID then
		return 0
	end
	if not spellID and armed.name and name and name ~= armed.name then
		return 0
	end
	return math.min((GetTime() * 1000 - startMS) / (endMS - startMS), 1)
end

-- plan completion: finished steps + the armed step's own progress
-- (craft casts tick crafted + live cast time, fetches tick bag
-- delta, collects tick mails looted) so the bar moves within a
-- long step, not just between steps
PlanFrac = function()
	local plan = PQ.plan
	local total = plan and #plan.steps or 0
	if total == 0 then return nil end
	local done = math.min(PQ.stepIndex - 1, total)
	local part = 0
	local armed = plan.steps[PQ.stepIndex]
	if armed then
		local qty = math.max(armed.qty or 1, 1)
		if armed.kind == "note" and armed.recipeID then
			part = math.min(
				((armed.crafted or 0) + CastFrac(armed)) / qty, 0.98)
		elseif armed.kind == "fetch"
			and GM.Banking and GM.Banking.FetchDone then
			part = math.min(GM.Banking.FetchDone(armed) / qty, 0.98)
		elseif armed.kind == "mailcollect" then
			part = math.min((armed.got or 0) / qty, 0.98)
		end
	end
	return (done + part) / total
end

-- progress bar arbitration: scans write a live frac, an active plan
-- reports step progress through Refresh — a live scan wins. Both
-- render on the same accent strip under the summary panel.
ApplyProg = function()
	if not ui.prog then return end
	GM.Widgets.SetProgress(ui.prog, LEFT_W, ui.scanFrac or ui.planFrac, true)
end

-- scan progress bar: frac in (0,1) shows it, anything else hides it
function PQ.Progress(frac)
	Build()
	ui.scanFrac = (frac and frac > 0 and frac < 1) and frac or nil
	ApplyProg()
end

-- a scan that produced no steps drops the stale plan so the window
-- isn't left showing rows/buttons for something already finished
-- ============ standardized planner output ============
-- ONE dequeue path. Every way a step (or the whole plan) leaves the
-- itinerary funnels through Dequeue so the state transition — index
-- advance or full clear plus per-exit guard resets — exists exactly
-- once. how: "exec" (executed click-through), "event" (external
-- completion — a finished craft cast), "ack" (manual note/skip
-- acknowledge), "clear" (user wipe), "invalidate" (scan supersedes).
function PQ.Dequeue(how)
	local done = how == "exec" and PQ.plan and PQ.plan.steps[PQ.stepIndex]
	if done and done.reset and GM.Reset then GM.Reset.OnStepDone(done) end
	if how == "clear" or how == "invalidate" then
		PQ.plan = nil
		PQ.stepIndex = 1
	elseif PQ.plan and PQ.stepIndex <= #PQ.plan.steps then
		PQ.stepIndex = PQ.stepIndex + 1
		if PQ.stepIndex > #PQ.plan.steps then
			PQ.mule = nil -- route finished — don't re-pin stale solves
		end
	end
	-- per-exit guard reset: confirms are per-step intent — a step
	-- leaving must never spend them on its successor
	PQ.lossConfirm = nil
	PQ.budgetConfirm = nil
	PQ.budgetWarn = nil
	PQ.venueConfirm = nil
	PQ.venueWarn, PQ.venueWarnTip = nil, nil
	PQ.venueBlock = nil
	if how == "clear" then
		PQ.protectedOk = {}
		PQ.itemFresh = nil
		PQ.mule = nil
	elseif how == "invalidate" then
		PQ.protectedOk = {}
	end
	PQ.Refresh()
end

function PQ.ClearPlan()
	PQ.Dequeue("clear")
end

-- a scan starting invalidates the armed plan — its asks/undercuts
-- predate the query. Clear at START (not at finish) so no stale
-- step stays clickable mid-scan; the new plan lands via SetScanPlan.
-- pendingBuy lives on PQ so the mail-transit dedupe survives, and
-- scanMode records which scan ran so RESCAN still works on the
-- cleared/nil plan (0-hit scans leave nothing to read mode from).
function PQ.ScanStart(mode)
	-- scanMode survives the invalidation — RESCAN reads it off the
	-- cleared planner (0-hit scans leave nothing else to read)
	PQ.scanMode = mode
	PQ.Dequeue("invalidate")
end

-- the step the executor is sitting on — the craft cast listener ticks
-- progress into it
function PQ.ActiveStep()
	return PQ.plan and PQ.plan.steps[PQ.stepIndex]
end

-- advance without executing — for steps driven by an external event
-- (a completed craft cast) rather than a button click
function PQ.Advance()
	PQ.Dequeue("event")
end

-- ============ standardized planner input ============
-- ONE enqueue path. Every plan — scan results, warehousing runs,
-- craft emissions — enters through PQ.Enqueue, which validates step
-- shape against the kind spec BEFORE arming. A malformed step fails
-- loudly here, at the producer's call site, instead of mysteriously
-- mid-execution when the executor reads a field that never existed.
-- STEP_SPEC[kind] = required fields; every step also gets qty
-- normalized to a positive number (default 1).
local STEP_SPEC = {
	buy         = { "itemID" },
	vendbuy     = { "itemID" },
	vendsell    = { "itemID" },
	post        = { "itemID" },
	destroy     = { "itemID" },
	fetch       = { "itemID" },
	move        = { "itemID" },
	mail        = { "itemID" },
	mailcollect = {},
	cancel      = {},
	note        = {},
	skip        = {},
}

-- item-bearing kinds inherit the plan's target itemID when the step
-- doesn't carry one — single-item solver plans construct buy/post
-- steps bare and the executors read the step field; normalization
-- makes that contract explicit instead of ambient
local ITEM_KINDS = { buy = true, vendbuy = true, vendsell = true,
	post = true, destroy = true, fetch = true, move = true,
	mail = true, cancel = true }

function PQ.ValidateStep(step)
	if type(step) ~= "table" then return nil, "step is not a table" end
	local spec = STEP_SPEC[step.kind]
	if not spec then
		return nil, "unknown step kind: " .. tostring(step.kind)
	end
	for _, f in ipairs(spec) do
		if step[f] == nil then
			return nil, step.kind .. " step missing " .. f
		end
	end
	if step.qty ~= nil and type(step.qty) ~= "number" then
		return nil, "qty must be numeric"
	end
	return true
end

-- the single entry point. Returns true | nil, err — producers that
-- hand-build steps (Auctioning/Banking/Crafting) see malformed output
-- immediately rather than after the user clicks EXECUTE.
function PQ.Enqueue(plan)
	if type(plan) ~= "table" or type(plan.steps) ~= "table"
		or #plan.steps == 0 then
		return nil, "plan has no steps"
	end
	for i, step in ipairs(plan.steps) do
		if type(step) == "table" and step.itemID == nil
			and plan.itemID and ITEM_KINDS[step.kind] then
			step.itemID = plan.itemID
		end
		local ok, err = PQ.ValidateStep(step)
		if not ok then
			return nil, "step " .. i .. ": " .. err
		end
		if not step.qty then step.qty = 1 end
	end
	Build()
	-- a plan for a different item supersedes the route pin — it
	-- belongs to the item it was clicked for
	if PQ.mule and plan.itemID and plan.itemID ~= PQ.itemID then
		PQ.mule = nil
	end
	-- book binding: scan plans' buy legs price off the open house's
	-- book — bind them so a different market can't execute them
	if GM.AH.open then
		plan.house = plan.house
			or (GM.AH.neutralHouse and "neutral" or "faction")
	end
	PQ.plan = plan
	PQ.scanMode = (plan.mode == "postscan" or plan.mode == "cancelscan"
		or plan.mode == "shopscan") and plan.mode or nil
	PQ.itemFresh = nil -- a landing plan supersedes the retarget flag
	PQ.stepIndex = 1
	PQ.homeMode = false
	PQ.budgetConfirm = nil
	PQ.budgetWarn = nil
	PQ.lossConfirm = nil
	PQ.venueConfirm = nil
	PQ.venueWarn, PQ.venueWarnTip = nil, nil
	PQ.venueBlock = nil
	PQ.protectedOk = {}
	-- scroll state is per-plan: stepIndex matching the old plan's by
	-- coincidence must not keep the old view offset
	ui.lastStep = nil
	ui.stepOff, ui.manualOff = nil, nil
	-- a landing plan supersedes any live scan fraction — a scan that
	-- never sent its Progress(nil) would mask plan progress forever
	ui.scanFrac = nil
	-- an open protect dialog still points at the replaced plan's step —
	-- its POST ANYWAY would spend the confirm on the new plan's step
	if protD then protD._step = nil protD:Hide() end
	-- surface on emit: the user just produced this plan — the planner
	-- must never stay hidden behind whatever they were looking at.
	-- Show routes AH-context plans into the market terminal; the
	-- standalone frame additionally raises above same-strata windows
	-- (Show alone doesn't reorder an already-visible frame)
	-- pcall: surfacing is best-effort — a fault in the window
	-- routing must never break the arm itself
	pcall(PQ.Show)
	if ui and ui.frame and ui.frame.Raise then
		pcall(ui.frame.Raise, ui.frame)
	end
	PQ.Refresh()
	return true
end

-- legacy alias — every existing producer routes through validation
function PQ.SetScanPlan(plan)
	local ok, err = PQ.Enqueue(plan)
	if not ok then
		GM.Print(GM.CC("err") .. "plan rejected: "
			.. tostring(err) .. "|r")
	end
	return ok, err
end

function PQ.SetItem(itemID, itemLink, key, mule)
	Build()
	local ctx = GM.Ctx(itemID, itemLink, key)
	if not ctx then return end
	PQ.homeMode = false
	local sameItem = ctx.id == PQ.itemID
	PQ.itemID = ctx.id
	PQ.ctx = ctx
	-- ctx owns normalization: the key resolves (suffix-0 scans
	-- return zero listings), PQ.item is the corrected link — pill,
	-- header and pastes all read the same shape
	PQ.itemKey = ctx.key
	PQ.item = ctx.link
	PQ.scan = nil
	PQ.scanMode = nil -- retargeting supersedes "rerun last scan"
	-- X-Scan route pin: {buyHouse, house, postUnit} — survives
	-- retargets to the SAME item (inspecting it in a tooltip or the
	-- market pane isn't a new intent); a different item drops it
	PQ.mule = mule or (sameItem and PQ.mule) or nil
	PQ.itemFresh = true -- and outranks the armed plan's mode on rescan
	-- inspecting an item must not erase work: a plan with unfinished
	-- steps survives — the step list keeps running while the stats
	-- pane shows the inspected item. A mule pin is new work though —
	-- the armed plan was solved without the route's house tags and
	-- advertised price, so it must NOT survive the pin.
	if mule or not (PQ.plan and PQ.stepIndex <= #PQ.plan.steps) then
		PQ.plan = nil
		PQ.stepIndex = 1
		PQ.lossConfirm = nil
		PQ.venueConfirm = nil
		PQ.venueWarn, PQ.venueWarnTip = nil, nil
		PQ.venueBlock = nil
		PQ.protectedOk = {}
	end
	PQ.Refresh()
	if GM.GroupsUI and GM.GroupsUI.Retarget then GM.GroupsUI.Retarget() end
end

-- a gold figure in the bark wins the prefill ("LFW 5g"), else the
-- market anchor — either way the field is user-editable before send
local function barkCopper(msg, itemID)
	local m = msg and msg:lower() or ""
	local g = m:match("(%d+)%s*g")
	if g then return tonumber(g) * 10000 end
	local s = m:match("(%d+)%s*s")
	if s then return tonumber(s) * 100 end
	if itemID and GM.ItemEntry then
		local e = GM.ItemEntry(itemID)
		if e then return e.p or e.mkt or e.mb end
	end
end

function PQ.OpenWrit()
	Build()
	local lf = GM.LinkFrom
	if not (lf and lf.char and PQ.itemID) then return end
	local pop = ui.writPop
	local name = GetInfo and GetInfo(PQ.itemID)
	pop.itemName, pop.itemID = name, PQ.itemID
	pop.title:SetText("WRIT » "
		.. (lf.char:match("^[^-]+") or lf.char) .. " — "
		.. (name or ("item " .. tostring(PQ.itemID))))
	pop.to:SetText(lf.char)
	pop.qty:SetText("1")
	pop.gold:SetCopper(barkCopper(lf.msg, PQ.itemID))
	pop.note:SetText("")
	pop.mats.text:SetText("buyer")
	pop:ClearAllPoints()
	pop:SetPoint("TOPLEFT", ui.item, "BOTTOMLEFT", 20, -6)
	pop:Show()
end

function PQ.Rescan()
	-- a reset plan is the user's pick, not a solve — rescan re-reads
	-- the ladder (repricing happens per click) and keeps the plan.
	-- Opening it in the market pane retargets its own item, so that
	-- freshness must not demote it to a re-solve
	if PQ.plan and PQ.plan.mode == "reset" and GM.Reset
		and (not PQ.itemFresh or PQ.itemID == PQ.plan.itemID) then
		if not GM.AH.open then
			ui.summary:SetText(GM.CC("warn") .. "auction house is not open|r")
			return
		end
		GM.Reset.Rescan(PQ.plan, function() GM.View.Refresh("ah") end)
		return
	end
	-- a buyout ladder re-reads its item and re-emits what is still
	-- listed under its ceiling
	if PQ.plan and PQ.plan.mode == "ladder" and GM.Ladder
		and (not PQ.itemFresh or PQ.itemID == PQ.plan.itemID) then
		if not GM.AH.open then
			ui.summary:SetText(GM.CC("warn") .. "auction house is not open|r")
			return
		end
		local ok, err = GM.Ladder.Rescan(PQ.plan, function(_, why)
			if why then ui.summary:SetText(GM.CC("warn") .. why .. "|r") end
		end)
		ui.summary:SetText(ok and (GM.CC("textDim") .. "scanning…|r")
			or (GM.CC("warn") .. err .. "|r"))
		return
	end
	-- a retargeted item outranks the armed plan's mode — shift+click
	-- says "look at THIS", so RESCAN re-solves it instead of firing
	-- the shop/post scan the still-armed plan came from
	if PQ.itemFresh and PQ.itemID and GM.AH.open then
		local workID = PQ.itemID
		local name = GetInfo and GetInfo(workID)
		GM.Auctioning.StopScan()
		-- a same-item re-solve REFRESHES the armed itinerary — the
		-- invalidate would clear it while the query is still out, and
		-- a failed solve would then leave nothing armed at all
		if not (PQ.plan and PQ.plan.itemID == workID
				and PQ.stepIndex <= #PQ.plan.steps) then
			PQ.ScanStart()
		end
		GM.AH.ScanItem(workID, name, function(asks)
			PQ.Solve(asks, workID)
		end, workID == PQ.itemID and PQ.itemKey or nil)
		return
	end
	-- craft plans re-emit, not re-solve: fresh inventory + prices
	-- re-evaluate fetch/alt/buy and sub-craft choices — no AH needed
	if PQ.plan and PQ.plan.mode == "craft" then
		if PQ.plan.recipeID then
			GM.Crafting.Queue(PQ.plan.recipeID, PQ.plan.qty)
		else
			local ok, err = GM.Crafting.QueueEmit()
			if not ok then
				ui.summary:SetText(GM.CC("warn") .. (err or "queue is empty") .. "|r")
			end
		end
		return
	end
	if not GM.AH.open then
		ui.summary:SetText(GM.CC("warn") .. "auction house is not open|r")
		return
	end
	-- an armed ITEM itinerary outranks a stale scanMode — replaying
	-- postscan/cancelscan/shopscan would stomp the mid-route plan the
	-- rescan was meant to refresh (scan plans refresh through their
	-- own plan.mode, which still wins here)
	local mode = PQ.plan and PQ.plan.mode
	if not mode and not (PQ.plan and PQ.plan.itemID
			and PQ.stepIndex <= #PQ.plan.steps) then
		mode = PQ.scanMode
	end
	if mode == "postscan" then GM.Auctioning.PostScan() return end
	if mode == "cancelscan" then GM.Auctioning.CancelScan() return end
	if mode == "shopscan" then GM.Auctioning.ShoppingScan() return end
	-- rescan always re-solves the DISPLAYED target — a retargeted item
	-- gets its own fresh plan (a live plan only wins by default when
	-- nothing else is targeted)
	local workID = PQ.itemID
		or (PQ.plan and PQ.stepIndex <= #PQ.plan.steps
			and PQ.plan.itemID)
	if not workID then
		ui.summary:SetText(GM.CC("textDim") .. "pick an item first — drop one in the header|r")
		return
	end
	local name = GetInfo and GetInfo(workID)
	-- a targeted solve outranks any group scan still pumping — abort
	-- it or its finish lands over this plan (and it would stomp our
	-- onScanDone slot mid-flight anyway)
	GM.Auctioning.StopScan()
	-- a same-item re-solve REFRESHES the armed itinerary — invalidating
	-- clears it while the query is out, and a failed/throttled solve
	-- then leaves the player with nothing armed at all
	if not (PQ.plan and PQ.plan.itemID == workID
			and PQ.stepIndex <= #PQ.plan.steps) then
		PQ.ScanStart()
	end
	GM.AH.ScanItem(workID, name, function(asks)
		PQ.Solve(asks, workID)
	end, (workID == PQ.itemID and PQ.itemKey)
		or (PQ.plan and PQ.plan.itemID == workID and PQ.plan.itemKey)
		or nil)
	ui.summary:SetText(GM.CC("textDim") .. "scanning…|r")
end

function PQ.Solve(asks, workID)
	workID = workID or PQ.itemID
	local pc = GM.AH.pendingConfirm
	if pc and not pc.marketAsk and not pc.sent then GM.AH.pendingConfirm = nil end
	-- cheapest = raw book minimum (display); postRef = first ask that
	-- isn't ours and isn't bait-flagged — repricing off a drag lot
	-- gifts the manipulator an underpriced stack
	PQ.scan = { n = #asks, cheapest = asks[1] and asks[1].unit,
		postRef = GM.Auctioning.Cheapest(asks) }
	local entry = workID and GM.ItemEntry(workID)
	local p50 = entry and (entry.p50 or entry.p) or (workID and GM.TSMMarket(workID))
	if not p50 then
		ui.summary:SetText(GM.CC("err") .. "no price estimate for this item yet|r")
		PQ.Refresh()
		return
	end
	local gold = GetMoney()
	local vel = entry and entry.vel
	local isCommodity = GM.AH.IsCommodity(workID)
	-- group ops: auctioning drives post price/cap/stack/undercut,
	-- shopping.belowPct is the buy-margin gate (replaces minProfitMargin)
	local aOps = GM.Groups.GetOps(workID, "auctioning")
	local sOps = GM.Groups.GetOps(workID, "shopping")
	local function ev(f) return GM.Groups.EvalOp(aOps, f, workID) end
	-- a just-bought lot sits in mail transit — invisible to BagCount
	-- for the delivery window. PQ.pendingBuy records purchases so
	-- the post-step rescan's re-solve doesn't re-emit the same buys
	-- forever (the "loops from the top" report). It lives on PQ, not
	-- the plan — scans clear/replace plans freely without losing the
	-- ledger. Delivered units rebase into the bag count itself.
	local pend = PQ.pendingBuy and PQ.pendingBuy[workID]
	local pending = 0
	if pend then
		pending = math.max(0, pend.qty
			- math.max(0, GM.BagCount(workID) - pend.base))
		pend.qty, pend.base = pending, GM.BagCount(workID)
	end
	-- the inbox mirror is ground truth for arrived goods (bought,
	-- canceled, mailed — pendingBuy only sees buys). max() not sum:
	-- a delivered buy shows in BOTH until bags absorb it.
	local inMail = (GM.Inventory and GM.Inventory.Count
		and GM.Inventory.Count(workID) or {}).mail or 0
	local transit = math.max(pending, inMail)
	-- the solver strips own asks from buys itself; hand them back
	-- separately so the cancel-merge can repost off-target listings
	local ownAsks
	for _, a in ipairs(asks) do
		if a.own then
			ownAsks = ownAsks or {}
			tinsert(ownAsks, a)
		end
	end
	local plan, err = GM.Solver.Plan(asks, p50, entry and entry.p90, gold, vel, {
		riskBudget = GM.Model.Pref("riskBudget"),
		minProfitMargin = (tonumber(sOps.belowPct) or 10) / 100,
		commodity = isCommodity,
		owned = GM.BagCount(workID) + transit,
		normal = (PQ.mule and PQ.mule.postUnit) or ev("normal"),
		-- a mule post prices to the OTHER market — the local ops'
		-- min/max clamps and the faction cut don't apply there
		minP = not PQ.mule and ev("min") or nil,
		maxP = not PQ.mule and ev("max") or nil,
		ahCut = PQ.mule and GM.Venue
			and GM.Venue.Cut(PQ.mule.house) or nil,
		fixedPost = PQ.mule ~= nil,
		postCap = tonumber(aOps.postCap),
		stackSize = tonumber(aOps.stackSize),
		undercut = tonumber(ev("undercut")),
		ownAsks = ownAsks,
		cancelUndercut = aOps.cancelUndercut,
	})
	if plan then
		plan.undercut = ev("undercut") or 0
	end
	if not plan then
		ui.summary:SetText(GM.CC("warn") .. err .. "|r")
		-- an armed itinerary survives a failed re-solve — its steps
		-- were already priced and remain the work in flight
		PQ.Refresh()
		return
	end
	-- the work item's own link — PQ.item is the *inspected* link and
	-- can belong to a different item when a plan outlives inspection
	local workLink = (GM.ItemLink and GM.ItemLink(workID)) or PQ.item
	for _, step in ipairs(plan.steps) do
		step.itemID = workID
		step.item = workLink
		step.commodity = isCommodity
	end
	-- X.D venue tag: a mule plan (X-Scan row) is authoritative — buy
	-- at the route's house, post the advertised price at the other.
	-- Otherwise a confident verdict rides the post steps — the
	-- Execute guard warns when the open house disagrees. Advisory
	-- verdicts stay untagged (they can't carry a verdict)
	local mule = PQ.mule
	local venue = GM.Venue and GM.Venue.Best(workID)
	for _, step in ipairs(plan.steps) do
		if step.kind == "post" then
			step.house = (mule and mule.house)
				or (venue and venue.conf == "high" and venue.house)
		elseif step.kind == "buy" and mule then
			step.house = mule.buyHouse
		end
	end
	-- book binding: the plan's asks came from THIS market's book —
	-- buy legs are only executable while it's the open one
	plan.house = GM.AH.open
		and (GM.AH.neutralHouse and "neutral" or "faction") or nil
	-- wrong-book buys: when the route's buy leg lives at the OTHER
	-- house, this book's asks can't produce honest buy steps for it —
	-- they'd execute stale or block on the binding. Strip them and
	-- gate on travel; rescans at the buy house emit the real legs.
	local openHouse = GM.AH.open
		and (GM.AH.neutralHouse and "neutral" or "faction")
	if mule and openHouse and mule.buyHouse
		and mule.buyHouse ~= openHouse then
		local kept, dropped = {}, false
		for _, s in ipairs(plan.steps) do
			if s.kind == "buy" then dropped = true
			else tinsert(kept, s) end
		end
		if dropped then
			tinsert(kept, 1, { kind = "note", verb = "TRAVEL",
				itemID = workID, item = workLink, house = mule.buyHouse,
				name = "buy leg is at the "
					.. (mule.buyHouse == "neutral" and "Blackwater"
						or "faction") .. " AH — travel and rescan" })
			plan.steps = kept
		end
	end
	-- mail-mode mule: the neutral leg belongs to a 40+ alt — the
	-- post/cancel legs become a mail send to them, and their listing
	-- stays as advisory text on the terminal note. The pin carries
	-- mailTo for X-Scan routes; a plain venue verdict reaches it
	-- through venue.mailTo. Collect-first ordering comes free from
	-- the transit block below.
	local mailAlt = (mule and mule.mailTo)
		or (venue and venue.mailTo)
	if mailAlt then
		local kept, mailed, postQty = {}, 0, 0
		for _, s in ipairs(plan.steps) do
			if s.kind == "post" or s.kind == "cancel" then
				mailed = mailed + (s.qty or 0)
				if s.kind == "post" then postQty = postQty + s.qty end
			else tinsert(kept, s) end
		end
		if mailed > 0 then
			tinsert(kept, { kind = "mail", itemID = workID,
				item = workLink, qty = mailed, to = mailAlt, postQty = postQty,
				name = "mail to " .. mailAlt })
			tinsert(kept, { kind = "note", itemID = workID, mailAdvice = true,
				name = mailAlt .. " posts at the "
					.. (((mule and mule.house) or "neutral") == "neutral"
						and "Blackwater" or "faction") .. " AH · "
					.. ((mule and mule.postUnit
						and GM.Money(mule.postUnit))
						or "advertised price") })
			plan.steps = kept
		end
	end
	-- goods owed to the bags ride the mailbox — insert a collect step
	-- before the post leg whenever transit is expected (buys in this
	-- plan OR the mirror already shows mail for the work item), so a
	-- post-only plan still routes through the inbox first
	do
		local firstPost
		for i, s in ipairs(plan.steps) do
			if (s.kind == "post" or s.kind == "mail")
				and not firstPost then firstPost = i end
		end
		if firstPost and (firstPost > 1 or transit > 0) then
			tinsert(plan.steps, firstPost,
				{ kind = "mailcollect", itemID = workID, item = workLink,
					qty = transit > 0 and transit or 1,
					bagBase = GM.BagCount(workID),
					name = "collect from mail" })
		end
	end
	for _, lot in ipairs(plan.buyLots or {}) do
		lot.itemID = workID
		lot.item = workLink
	end
	plan.itemID = workID
	-- keep the variant's key on the plan — re-solves target the exact
	-- suffixed listing set, never the suffix-0 base that scans empty
	plan.itemKey = (workID == PQ.itemID) and PQ.itemKey or nil
	plan.bank = GM.BankCount(workID)
	plan.deposit = GM.AH.DepositCost(workID,
		plan.qty + (plan.owned or 0) + (plan.relisted or 0)) or 0
	plan.ev = plan.ev - plan.deposit
	plan.mode = nil -- a solved item plan supersedes the last scan
	PQ.Enqueue(plan)
end

-- protected-group confirm: a small modal warning that this plan step
-- would sell or post an item the user flagged protected via its group.
-- One confirm per item per plan — HOLD leaves the step armed.
local function BuildProtDialog()
	if protD then return protD end
	local d = GM.Widgets.Modal({ name = "GoblinMindProtectDialog",
		w = 360, h = 170, movable = true, clamp = true, escape = true })
	d.title = GM.MakeFontString(d, GM.FONT_MED, 11, "warn")
	d.title:SetPoint("TOPLEFT", 14, -12)
	d.title:SetText("PROTECTED ITEM")
	d.item = GM.MakeFontString(d, GM.FONT, 11, "text")
	d.item:SetPoint("TOPLEFT", 14, -34)
	d.item:SetWidth(332)
	d.item:SetJustifyH("LEFT")
	d.warn = GM.MakeFontString(d, GM.FONT, 10, "textDim")
	d.warn:SetPoint("TOPLEFT", 14, -56)
	d.warn:SetWidth(332)
	d.warn:SetJustifyH("LEFT")
	d.item:SetWordWrap(false)
	d.warn:SetText("its group is flagged protected — this plan step would "
		.. "sell it. Confirm posts it anyway (once per plan); hold "
		.. "keeps it in the queue untouched.")
	d.act = GM.Widgets.Btn(d, 130, "POST ANYWAY", function()
		if d._step then
			PQ.protectedOk[d._step.itemID] = true
			d:Hide()
			PQ.ExecuteNext()
		end
	end)
	d.act:SetPoint("BOTTOMRIGHT", -14, 12)
	local hold = GM.Widgets.Btn(d, 70, "HOLD", function() GM.Widgets.CloseWindow(d) end)
	hold:SetPoint("RIGHT", d.act, "LEFT", -8, 0)
	protD = d
	return d
end

function PQ.ProtectedConfirm(step)
	local d = BuildProtDialog()
	d._step = step
	local stepKey = (PQ.plan and PQ.plan.itemKey
		and step.itemID == PQ.plan.itemID and PQ.plan.itemKey) or nil
	d.item:SetText((GM.ItemDisplayName(step.itemID, nil, stepKey)
		or "item") .. GM.CC("textDim") .. "  (protected group)|r")
	d.item:SetTextColor(GM.NameColor(step.itemID))
	d.act.text:SetText(step.kind == "post" and "POST ANYWAY"
		or step.kind == "vendsell" and "SELL ANYWAY"
		or "VENDOR ANYWAY")
	d:Show()
	d:Raise()
end

local function AdvanceExecutedStep(step)
	-- The journal is the sole envelope mutator for purchases.
	PQ.submitFlash = GetTime()
	if step.kind == "buy" and step.itemID then
		PQ.pendingBuy = PQ.pendingBuy or {}
		local pb = PQ.pendingBuy[step.itemID]
			or { qty = 0, base = GM.BagCount(step.itemID) }
		pb.qty = pb.qty + (step.qty or 1)
		PQ.pendingBuy[step.itemID] = pb
		-- take the bought lots off the stored book NOW — until the
		-- next scan rebuilds it, sup/mb still advertise asks we just
		-- took, and a re-solve reads them as live supply
		if GM.AH.BookBuyout then
			GM.AH.BookBuyout(step.itemID, step.qty or 1,
				PQ.plan and PQ.plan.itemKey)
		end
	end
	PQ.Dequeue("exec")
	-- Scan-mode plans don't re-query the book between clicks.
	local plan = PQ.plan
	if plan and not plan.mode then
		GM.Time.After(1.0, function()
			if PQ.plan == plan then PQ.Rescan() end
		end)
	end
end

local function CurrentVendorBuy()
	local buy = pendingVendorBuy
	if buy and PQ.plan == buy.plan and PQ.stepIndex == buy.index
		and PQ.ActiveStep() == buy.step then
		return buy
	end
	pendingVendorBuy = nil
end

function PQ.OnPostConfirmed(step)
	if PQ.ActiveStep() == step and step.posted >= step.qty then
		AdvanceExecutedStep(step)
	end
end

local function CheckVendorBuy(buy, expired)
	if not buy or CurrentVendorBuy() ~= buy then return end
	local step = buy.step
	if GM.Vendoring.BuyCount(step.itemID) >= step.vendorTarget then
		pendingVendorBuy = nil
		AdvanceExecutedStep(step)
	elseif expired then
		pendingVendorBuy = nil
		GM.Print(GM.CC("err")
			.. "vendor purchase incomplete — check gold and bag space, then retry|r")
	else
		return
	end
	PQ.Refresh()
end

-- plan scan: when the AH opens, targeted-scan every buy leg's item
-- so the itinerary prices off live asks, not the last emit — a moved
-- market otherwise dead-ends steps at emit-time ceilings. The
-- cheapest honest unit refreshes the step's displayed price.
function PQ.ScanPlan()
	local plan = PQ.plan
	if not (plan and plan.steps and GM.AH and GM.AH.open
		and GM.AH.ScanItem) then return end
	local ids, seen = {}, {}
	for _, s in ipairs(plan.steps) do
		if s.kind == "buy" and s.itemID and not seen[s.itemID] then
			seen[s.itemID] = true
			ids[#ids + 1] = s.itemID
		end
	end
	if #ids == 0 then return end
	plan.scanCache = plan.scanCache or {}
	for _, id in ipairs(ids) do
		GM.AH.ScanItem(id, GetInfo and GetInfo(id), function(asks)
			if PQ.plan ~= plan then return end
			plan.scanCache[id] = { asks = asks, t = GetTime() }
			local cheapest
			for _, a in ipairs(asks or {}) do
				if a.unit and (not cheapest or a.unit < cheapest) then
					cheapest = a.unit
				end
			end
			if not cheapest then return end
			for _, s in ipairs(plan.steps) do
				if s.kind == "buy" and s.itemID == id
					and not s.auctionID then
					s.unit = cheapest
				end
			end
			PQ.Refresh()
		end)
	end
end

-- an unstackable buy arrives as one aggregate step ("BUY belt ×4") —
-- no commodity quote exists for it. Scan the item and splice the real
-- per-lot buys (auctionID'd PlaceBid calls) in its place, cheapest
-- first up to the needed qty. The emit-time unit price is the
-- preferred ceiling — when the market moved past it the ceiling
-- steps upward through the ask ladder until lots resolve.
local function ResolveBuyLots(step)
	if not (GM.AH.open and GM.AH.ScanItem and GM.Ladder) then
		GM.Print("open the auction house first")
		return
	end
	local function haveAsks(asks)
		local cap0 = (step.unit and step.unit > 0) and step.unit
			or math.huge
		local function select(cap)
			return GM.Ladder.Select(step.itemID, asks, {
				maxUnit = cap, maxQty = step.qty or 1,
				slots = GM.Reset and GM.Reset.FreeCarry
					and GM.Reset.FreeCarry() })
		end
		local lots, qty, cost, comm, skipped = select(cap0)
		local drift
		if qty == 0 and cap0 ~= math.huge then
			-- nothing at or under the emit price — walk the ceiling
			-- up the honest ladder, cheapest ask first
			local honest = GM.Reset.Honest(asks or {})
			table.sort(honest, function(a, b) return a.unit < b.unit end)
			for _, a in ipairs(honest) do
				lots, qty, cost, comm, skipped = select(a.unit)
				if qty > 0 then drift = a.unit break end
			end
		end
		if qty == 0 then
			GM.Print(GM.CC("warn") .. tostring(step.name or step.itemID)
				.. (skipped and skipped > 0
					and " — lots up but none buyable — rescan"
					or " — nothing buyable listed") .. "|r")
			PQ.Refresh()
			return
		end
		if drift then
			GM.Print(GM.CC("warn") .. tostring(step.name or step.itemID)
				.. " moved — cheapest " .. GM.Money(drift) .. "/ea"
				.. " (plan price " .. GM.Money(cap0) .. ")|r")
		end
		-- each lot's bagBase rides cumulative — the bags-delta
		-- check counts units already bought by earlier lots
		-- against the next one's need
		local prior = 0
		local base = step.bagBase or GM.BagCount(step.itemID)
		local newSteps = {}
		for i, s in ipairs(PQ.plan.steps) do
			if i == PQ.stepIndex then
				for _, lot in ipairs(lots) do
					tinsert(newSteps, { kind = "buy",
						itemID = step.itemID, name = step.name,
						qty = lot.qty, unit = lot.unit,
						total = lot.total, auctionID = lot.id,
						btag = step.btag,
						bagBase = base + prior })
					prior = prior + lot.qty
				end
			else
				tinsert(newSteps, s)
			end
		end
		PQ.plan.steps = newSteps
		PQ.Refresh()
	end
	-- a fresh scan from the AH-open pass is good enough to buy from
	local cached = PQ.plan and PQ.plan.scanCache
		and PQ.plan.scanCache[step.itemID]
	if cached and GetTime() - cached.t < 120 then
		haveAsks(cached.asks)
		return
	end
	ui.summary:SetText(GM.CC("textDim") .. "scanning "
		.. (step.name or "item") .. "…|r")
	GM.AH.ScanItem(step.itemID, GetInfo and GetInfo(step.itemID),
		function(asks)
			-- the armed step may have moved under us mid-scan
			if not (PQ.plan and PQ.plan.steps[PQ.stepIndex] == step) then
				return
			end
			PQ.plan.scanCache = PQ.plan.scanCache or {}
			PQ.plan.scanCache[step.itemID] =
				{ asks = asks, t = GetTime() }
			haveAsks(asks)
		end)
	PQ.Refresh()
end

local function ExternalQuoteText(pc)
	local name = GM.ItemName(pc.itemID) or ("item " .. pc.itemID)
	return (pc.sent and "Purchase pending for "
		or pc.quote and "Quote ready for " or "Requesting quote for ") .. name
		.. (pc.sent and "" or pc.marketAsk and " — resolve it in the Ask Book"
			or " — resolve it in the AH window")
end

function PQ.ExecuteNext()
	if CurrentVendorBuy() then return end
	-- a staged commodity buy: this click is the ConfirmCommoditiesPurchase
	if GM.AH.pendingConfirm then
		local pc = GM.AH.pendingConfirm
		local cur = PQ.plan and PQ.plan.steps[PQ.stepIndex]
		-- one quote has one owner: only the step that staged it may
		-- confirm. A quote staged from the AH window for a different
		-- item must not be spent under this plan's context
		if not pc.marketAsk and cur and cur.itemID == pc.itemID then
			if GM.AH.Execute({ kind = "confirm" }) then
				PQ.submitFlash = GetTime()
				if cur.itemID then
					PQ.pendingBuy = PQ.pendingBuy or {}
					local pb = PQ.pendingBuy[cur.itemID]
						or { qty = 0,
							base = GM.BagCount(cur.itemID) }
					pb.qty = pb.qty + (cur.qty or 1)
					PQ.pendingBuy[cur.itemID] = pb
				end
				PQ.Dequeue("exec")
				-- craft plans re-EMIT on rescan (QueueEmit re-derives
				-- coverage from Inventory.Count) — a just-won item is
				-- still in transit to the mailbox, invisible to the
				-- count, so the re-emit produced the same buy step
				-- again: the duplicate-quote bounce. Scan-mode plans
				-- skip rescan by design; this matches that.
				if not (PQ.plan and PQ.plan.mode) then
					local p = PQ.plan
					GM.Time.After(1.0, function()
						-- a plan loaded in the gap must not eat a rescan
						-- fired under the old one — identity, not presence
						if PQ.plan == p then PQ.Rescan() end
					end)
				end
			end
		else
			ui.summary:SetText(GM.CC("warn") .. ExternalQuoteText(pc) .. "|r")
		end
		PQ.Refresh()
		return
	end
	local step = PQ.plan and PQ.plan.steps[PQ.stepIndex]
	if not step then return end
	-- book binding: a buy leg prices off the book it was scanned
	-- from — the other market's asks don't exist here, so this is a
	-- hard block, not a bypassable warn (a post can always post your
	-- own price "here anyway"; a buy can't buy asks that aren't here)
	local legHouse = step.house or (PQ.plan and PQ.plan.house)
	local openHouse = GM.AH.open
		and (GM.AH.neutralHouse and "neutral" or "faction")
	if step.kind == "buy" and openHouse and legHouse
		and legHouse ~= openHouse then
		GM.Print(GM.CC("warn") .. format(
			"this leg buys at the %s AH — travel first",
			legHouse) .. "|r")
		PQ.venueBlock = format("BUY AT %s",
			legHouse == "neutral" and "BLACKWATER" or "FACTION")
		PQ.Refresh()
		return
	end
	PQ.venueBlock = nil
	-- venue gate: the X.D verdict (post) or the cross-market ask (buy)
	-- says the OTHER house is the better venue — arm a confirm, the
	-- second click falls through to the normal loss/budget checks.
	-- Only fires with the AH open (a house you can't see can't be
	-- wrong) and only on confident verdicts — advisory reads inform
	-- the sub-line, they don't hold the button.
	local vw, vwTip = GM.Venue and GM.Venue.Warn
		and GM.Venue.Warn(step,
		(PQ.plan and PQ.plan.itemKey
			and step.itemID == PQ.plan.itemID and PQ.plan.itemKey)
			or nil)
	if vw and PQ.venueConfirm ~= PQ.stepIndex then
		PQ.venueConfirm = PQ.stepIndex
		PQ.venueWarn, PQ.venueWarnTip = vw, vwTip
		PQ.Refresh()
		return
	end
	PQ.venueWarn, PQ.venueWarnTip = nil, nil
	PQ.venueBlock = nil
	-- expected-loss gate: a "bad" verdict holds the plan until one
	-- explicit confirm click. Single-item plans only — scan plans have
	-- their own economics (a cancelscan's ev is 0 by design) and would
	-- flag constantly. One confirm covers the plan; skip/rescan is the
	-- way out of a plan you don't want.
	if Verdicted(PQ.plan) and not PQ.lossConfirm
			and GM.Solver.Verdict(PQ.plan, GM.db) == "bad" then
		PQ.lossConfirm = true
		PQ.Refresh()
		return
	end
	-- envelope check: warn once per step, second click confirms
	if (step.kind == "buy" or step.kind == "vendbuy") and GM.Budget then
		local cost = step.cost or (step.unit or 0) * (step.qty or 1)
		local over, _, deficit = GM.Budget.Check(step, cost)
		if over and PQ.budgetConfirm ~= PQ.stepIndex then
			PQ.budgetConfirm = PQ.stepIndex
			PQ.budgetWarn = deficit
			PQ.Refresh()
			return
		end
	end
	-- protected-group gate: sell/post steps on flagged items need one
	-- explicit confirm per item per session — the step stays armed
	if (step.kind == "post" or step.kind == "vendsell"
			or step.kind == "destroy")
			and step.itemID and GM.Groups
			and GM.Groups.IsProtected(step.itemID)
			and not PQ.protectedOk[step.itemID] then
		PQ.ProtectedConfirm(step)
		return
	end
	if step.kind == "note" and step.recipeID then
		-- a real craft step: fire the remaining count — Blizzard's own
		-- multicraft call, one protected call per click. Completed
		-- casts tick step.crafted via UNIT_SPELLCAST_SUCCEEDED and the
		-- plan advances itself at qty; a dead call (tradeskill closed,
		-- unsupported batch) just stays armed for the next click.
		local left = (step.qty or 1) - (step.crafted or 0)
		local ok, err = GM.Crafting.Craft(step.recipeID, left)
		if not ok then
			GM.Print(GM.CC("err") .. tostring(err) .. "|r")
		end
		PQ.Refresh()
		return
	end
	if step.kind == "note" or step.kind == "skip" then
		-- manual step (fetch mail, …) or scan-skip info row:
		-- the click acknowledges it, no protected call involved
		PQ.Dequeue("ack")
		return
	end
	-- "bounce" from any executor = its location is unreachable (bank/
	-- mailbox/merchant closed, item absent). Rotate the step to the
	-- plan tail so the itinerary continues — after 3 bounces it skips
	-- outright (at the tail the bounce would loop forever).
	local result, reason
	if (step.kind == "buy" or step.kind == "vendbuy") and step.bagBase
		and GM.BagDelta(step) >= (step.qty or 1) then
		-- bags gained since emit already cover this buy — stock the
		-- player grabbed by hand or another leg. Don't spend again.
		result = true
	elseif step.kind == "fetch" and GM.Banking and GM.Banking.FetchBank then
		result, reason = GM.Banking.FetchBank(step)
	elseif step.kind == "move" or step.kind == "mail"
			or step.kind == "mailcollect" then
		result, reason = GM.Banking.Execute(step)
	elseif step.kind == "destroy" then
		result, reason = GM.Destroying.Execute(step)
	elseif step.kind == "vendbuy" then
		local count = GM.Vendoring.BuyCount(step.itemID)
		local target = step.vendorTarget or count + (step.qty or 1)
		if count >= target then
			result = true
		else
			result, reason = GM.Vendoring.Execute(step, target - count)
		end
		if result == "submitted" then
			step.vendorTarget = target
			local buy = { plan = PQ.plan, index = PQ.stepIndex, step = step }
			pendingVendorBuy = buy
			-- Submitting the call doesn't mean items arrived. Check the
			-- bags now, on updates, and once more before allowing a retry.
			CheckVendorBuy(buy)
			if pendingVendorBuy == buy then
				GM.Time.After(3, function() CheckVendorBuy(buy, true) end)
				PQ.Refresh()
			end
			return
		end
	elseif step.kind == "vendsell" then
		result, reason = GM.Vendoring.Execute(step)
		if not result and reason then
			GM.Print(GM.CC("warn") .. reason .. "|r")
		end
	else
		-- an unstackable buy has no aggregate call — scan it and
		-- splice per-lot buys; the next click buys the first lot
		if step.kind == "buy" and not step.commodity
			and not step.auctionID then
			ResolveBuyLots(step)
			return
		end
		-- emitted post steps (level-plan segments) were priced at emit,
		-- possibly hours ago — price the listing off the market now,
		-- the same decision a post scan makes
		if step.kind == "post" and step.reprice and GM.Auctioning then
			local unit, why
			if step.reset and GM.Reset then
				unit, why = GM.Reset.RepriceStep(step)
			else
				unit, why = GM.Auctioning.RepriceStep(step)
			end
			if not unit then
				GM.Print(GM.CC("warn") .. "post held — " .. tostring(why)
					.. " — skip it or rescan|r")
				PQ.Refresh()
				return
			end
		end
		result = GM.AH.Execute(step)
	end
	if result == "bounce" then
		-- a producer step a later craft consumes can't move past
		-- its dependents or auto-skip — the plan would try to
		-- craft with nothing. Park it in place and say what's
		-- needed; SKIP is still the deliberate way out
		local needed
		if step.itemID and GoblinMindCrafting
			and GoblinMindCrafting.recipes then
			for i = PQ.stepIndex + 1, #PQ.plan.steps do
				local s = PQ.plan.steps[i]
				local r = s.recipeID
					and GoblinMindCrafting.recipes[s.recipeID]
				for _, m in ipairs(r and r.mats or {}) do
					if m.id == step.itemID then needed = true break end
				end
				if needed then break end
			end
		end
		if needed then
			GM.Print(GM.CC("warn")
				.. tostring(step.verb or step.kind) .. " "
				.. tostring(step.name or step.itemID) .. " — "
				.. tostring(reason)
				.. " — a later craft needs it|r")
			PQ.Refresh()
			return
		end
		step.bounces = (step.bounces or 0) + 1
		if step.bounces >= 3 then
			GM.Print(GM.CC("warn")
				.. tostring(step.verb or step.kind) .. " "
				.. tostring(step.name or step.itemID) .. " — "
				.. tostring(reason) .. " — skipped|r")
			PQ.Dequeue("exec")
		else
			tremove(PQ.plan.steps, PQ.stepIndex)
			tinsert(PQ.plan.steps, step)
			GM.Print(GM.CC("warn")
				.. tostring(step.verb or step.kind) .. " "
				.. tostring(step.name or step.itemID) .. " — "
				.. tostring(reason) .. " — bounced to end of plan|r")
		end
		PQ.Refresh()
		return
	end
	if result == "confirm" then
		PQ.Refresh()
		return
	end
	if result then AdvanceExecutedStep(step) end
	PQ.Refresh()
end

-- A cancel step armed against a protected CancelAuction completes
-- when the OWNED snapshot loses the listing — the user canceled in
-- Blizzard's UI (or a call landed anyway). Same advance + rescan as
-- a successful Execute; hooked from Inventory.RefreshOwned.
function PQ.OnOwnedRefresh()
	local plan = PQ.plan
	if not (plan and plan.steps) then return end
	local step = plan.steps[PQ.stepIndex]
	if not (step and step.kind == "cancel" and step.auctionID) then
		return
	end
	if GM.Inventory.OwnedByKey
		and GM.Inventory.OwnedByKey(step.auctionID) then
		return -- still listed
	end
	PQ.Dequeue("event")
	if not plan.mode then
		local p = plan
		GM.Time.After(1.0, function()
			if PQ.plan == p then PQ.Rescan() end
		end)
	end
	PQ.Refresh()
end

-- Skips the current step — for when the player decides not to do a buyout.
-- Aborts a staged commodity purchase (the quote expires server-side).
-- The staged-quote commodity flow produced nothing — splice the per-lot
-- buyout steps (auctionID'd PlaceBid calls) in place of the aggregate buy.
function PQ.CommodityFallback()
	if not (PQ.plan and PQ.plan.buyLots and #PQ.plan.buyLots > 0) then return end
	local steps = {}
	for _, s in ipairs(PQ.plan.steps) do
		if s.kind == "buy" and s.commodity then
			for _, lot in ipairs(PQ.plan.buyLots) do tinsert(steps, lot) end
		else
			tinsert(steps, s)
		end
	end
	PQ.plan.steps = steps
	PQ.plan.buyLots = nil
end

-- Skips the current step — always advances, never rewrites the plan.
-- A staged commodity purchase is dropped (the quote expires server-side).
function PQ.SkipStep()
	local pc = GM.AH.pendingConfirm
	if pc and not pc.marketAsk and not pc.sent then GM.AH.pendingConfirm = nil end
	PQ.budgetConfirm = nil
	PQ.budgetWarn = nil
	PQ.venueConfirm = nil
	PQ.venueWarn, PQ.venueWarnTip = nil, nil
	PQ.venueBlock = nil
	local plan = PQ.plan
	local step = plan and plan.steps[PQ.stepIndex]
	if step then step.skipped = true end
	if step and step.kind == "buy" and not plan.mode then
		local trim, trimmed = step.qty, 0
		for i = #plan.steps, PQ.stepIndex + 1, -1 do
			local s = plan.steps[i]
			local postQty = s.kind == "post" and s.qty or s.kind == "mail" and s.postQty
			if postQty and not s.skipped then
				local removed = math.min(postQty, trim)
				s.qty, trim = s.qty - removed, trim - removed
				trimmed = trimmed + removed
				if s.kind == "mail" then
					s.postQty = postQty - removed
					if s.qty == 0 then
						local advice = plan.steps[i + 1]
						if advice and advice.mailAdvice then
							table.remove(plan.steps, i + 1)
						end
						table.remove(plan.steps, i)
					end
				end
			end
			if trim == 0 then break end
		end
		local cheapest = PQ.scan and (PQ.scan.postRef or PQ.scan.cheapest)
		local revenue, postQty = 0, 0
		plan.qty, plan.spend = 0, 0
		for _, s in ipairs(plan.steps) do
			if s.kind == "buy" and not s.skipped then
				plan.qty = plan.qty + s.qty
				plan.spend = plan.spend + (s.total or s.unit * s.qty)
			elseif s.kind == "post" and not s.skipped then
				-- reprice to the book, TSM-style: cheapest minus undercut.
				-- A mule post is priced to the OTHER market — the local
				-- book must not drag it back down
				local uc = plan.undercut or 0
				if cheapest and not PQ.mule and s.unit > cheapest - uc then
					s.unit = math.max(1, cheapest - uc)
				end
				revenue = revenue + floor(s.unit * 0.95) * s.qty
				postQty = postQty + s.qty
			elseif s.kind == "mail" and s.postQty and not s.skipped then
				revenue = revenue + (plan.resale or 0) * s.postQty
				postQty = postQty + s.postQty
			end
		end
		if plan.daysToClear and trimmed > 0 then
			plan.daysToClear = plan.daysToClear * postQty / (postQty + trimmed)
		end
		plan.deposit = postQty > 0 and GM.AH.DepositCost
			and GM.AH.DepositCost(plan.itemID or step.itemID, postQty) or 0
		plan.ev = floor(revenue - plan.spend - plan.deposit)
	elseif step and step.kind == "buy" and step.ladder and GM.Ladder then
		GM.Ladder.OnSkip(plan, PQ.stepIndex)
	elseif step and step.kind == "buy" and step.reset then
		-- a declined reset batch takes its collect + relist with it —
		-- the relist would post stock that was never bought
		local i = PQ.stepIndex + 1
		while plan.steps[i] and plan.steps[i].kind ~= "buy" do
			table.remove(plan.steps, i)
		end
		local old = plan.spend or 0
		plan.spend = math.max(0, old - (step.total or step.unit * step.qty))
		if old > 0 then plan.ev = floor((plan.ev or 0) * plan.spend / old) end
	end
	if plan and PQ.stepIndex <= #plan.steps then
		PQ.Dequeue("ack")
		-- a skipped buy can strand the collect leg: it waits on mail
		-- that only exists if goods were bought earlier, sit in the
		-- inbox already, or a later buy will still send them. With
		-- none of those it's a dead step — hop to the post leg
		local cur = plan.steps[PQ.stepIndex]
		if cur and cur.kind == "mailcollect" then
			local id = cur.itemID
			local waiting = ((GM.Inventory and GM.Inventory.Count
				and GM.Inventory.Count(id) or {}).mail or 0) > 0
			local pend = PQ.pendingBuy and PQ.pendingBuy[id]
			if pend and not waiting then
				-- same rebase as the plan build: delivered units fold
				-- into BagCount and stop counting as transit
				waiting = math.max(0, pend.qty
					- math.max(0, GM.BagCount(id) - pend.base)) > 0
			end
			for i = PQ.stepIndex + 1, #plan.steps do
				if waiting then break end
				if plan.steps[i].kind == "buy" then waiting = true end
			end
			if not waiting then
				PQ.Dequeue("event")
			end
		end
	end
	PQ.Refresh()
end

local function DrawChart(entry, itemID)
	for _, a in ipairs(ui.art) do a:Hide() end
	wipe(ui.art)
	ui.chart.msg:SetText("")
	ui.chart.tipLines = nil

	-- a real series from GoblinMindHistory once it has ≥2 points; until
	-- then the three data anchors (hist/recent/est) stand in. The x
	-- window fits the OBSERVED span — a fixed 7-day axis under a young
	-- series crams every point into the right edge and implies coverage
	-- that doesn't exist
	local WEEK = 7 * 86400
	local pts, seriesMode, window = {}, false, WEEK
	if entry and itemID and GM.History then
		local series = GM.History.Points(itemID, WEEK)
		if #series >= 2 then
			seriesMode = true
			local span = series[#series].t - series[1].t
			if span < 0.85 * WEEK then
				window = math.max(span * 1.25, 3600)
			end
			local t0 = time() - window
			for _, p in ipairs(series) do
				local x = (p.t - t0) / window
				tinsert(pts, { x = x < 0 and 0 or x > 1 and 1 or x, v = p.p })
			end
			tinsert(pts, { x = 1.0, v = entry.p }) -- live estimate at "now"
			ui.chart.tipLines = {
				format("%d snapshots over %s", #series,
					GM.FmtAge(window)),
				format("first sample %s ago · latest now",
					GM.FmtAge(time() - series[1].t)),
			}
		end
	end
	if not seriesMode and entry then
		if entry.hist then tinsert(pts, { x = 0.05, v = entry.hist, tag = "hist" }) end
		if entry.recent and entry.recent ~= (entry.hist or 0) then
			tinsert(pts, { x = 0.5, v = entry.recent, tag = "recent" })
		end
		tinsert(pts, { x = 0.95, v = entry.p, tag = "est" })
		ui.chart.tipLines = {
			"Price references — not a time series",
			"anchors: long-run · recent · live estimate",
		}
	end
	-- X.B second opinion: the neutral market's own series on the same
	-- axis — dimmed dots+segments so it reads as a sibling opinion,
	-- never the primary line. Series mode draws its snapshot series;
	-- anchor mode draws its own references at the same slots.
	local xscope = (not (GM.Venue and GM.Venue.Enabled)
		or GM.Venue.Enabled()) and GM.XScope and GM.XScope()
	local xent = xscope and itemID
		and GM.ItemEntryFor and GM.ItemEntryFor(xscope, itemID)
	local xpts = {}
	if seriesMode and xscope and itemID then
		local t0 = time() - window
		for _, p in ipairs(GM.History.PointsFor(xscope, itemID, window)) do
			local x = (p.t - t0) / window
			tinsert(xpts, { x = x < 0 and 0 or x > 1 and 1 or x, v = p.p })
		end
		if xent and xent.p then
			tinsert(xpts, { x = 1.0, v = xent.p })
		end
		if #xpts >= 2 and ui.chart.tipLines then
			tinsert(ui.chart.tipLines, "faint line: "
				.. (GM.XHouse and GM.XHouse() or "neutral")
				.. " market")
		end
	elseif not seriesMode and xent then
		if xent.hist then tinsert(xpts, { x = 0.05, v = xent.hist }) end
		if xent.recent and xent.recent ~= (xent.hist or 0) then
			tinsert(xpts, { x = 0.5, v = xent.recent })
		end
		if xent.p or xent.mkt or xent.mb then
			tinsert(xpts, { x = 0.95, v = xent.p or xent.mkt or xent.mb })
		end
	end
	local fullWeek = seriesMode and window >= WEEK
	ui.chart.title:SetText(
		fullWeek and "PRICE · VOLUME · 7D"
		or seriesMode and "Snapshots · " .. GM.FmtAge(window)
		or "PRICE REFERENCES")
	if #pts < 2 then
		ui.chart.msg:SetText("trend chart — building a 7-day series, check back tomorrow")
		return
	end
	local lo, hi = math.huge, 0
	for _, p in ipairs(pts) do
		lo = math.min(lo, p.v)
		hi = math.max(hi, p.v)
	end
	-- the neutral series shares the axis — a second opinion only
	-- means anything on a common scale
	for _, p in ipairs(xpts) do
		lo = math.min(lo, p.v)
		hi = math.max(hi, p.v)
	end
	if hi == lo then hi = lo + 1 end
	-- TradingView split: price line in the top region, metric readouts
	-- below. Right gutter reserved for price labels so they never
	-- collide with the plot.
	local pad, gutter = 10, 72
	local W = ui.chart:GetWidth() - pad - gutter
	local priceBase, priceTop = 62, ui.chart:GetHeight() - 18
	local volBase, volTop = 16, 52
	local function py(v) return priceBase + (v - lo) / (hi - lo) * (priceTop - priceBase) end
	for i, p in ipairs(pts) do
		p.px = pad + p.x * W
		p.py = py(p.v)
	end
	for i, p in ipairs(xpts) do
		p.px = pad + p.x * W
		p.py = py(p.v)
	end

	local function HRule(y, alpha)
		local t = ui.chart:CreateTexture(nil, "BACKGROUND")
		tinsert(ui.art, t)
		local r, g, b = GM.RGB("outlineVar")
		t:SetColorTexture(r, g, b, alpha or 0.8)
		t:SetSize(W, 1)
		t:SetPoint("LEFT", ui.chart, "BOTTOMLEFT", pad, y)
	end
	-- faint mid-grid + divider between price and volume regions
	HRule((priceBase + priceTop) / 2, 0.35)
	HRule(56)
	-- day-boundary gridlines only when the axis really spans a week
	if fullWeek then
		for d = 1, 6 do
			local gx = pad + d / 7 * W
			Segment(ui.chart, gx, volBase, gx, priceTop, "outlineVar")
		end
	end
	-- hi/lo scale labels right-aligned inside the gutter; suppress
	-- whichever collides (<14u) with the latest-price tag that shares
	-- the gutter — never two labels stacked in the same right region
	local gR = ui.chart:GetWidth() - 6
	local tagY = pts[#pts].py - 5
	if math.abs(priceTop + 2 - tagY) >= 14 then
		GM.Widgets.ChartLabel(ui.chart, ui.art, gR, priceTop + 2, GM.Money(hi), "textDim", 10, "RIGHT")
	end
	if math.abs(priceBase - 6 - tagY) >= 14 then
		GM.Widgets.ChartLabel(ui.chart, ui.art, gR, priceBase - 6, GM.Money(lo), "textDim", 10, "RIGHT")
	end
	-- neutral latest tag anchors in the gutter at its own y, dim —
	-- suppressed when it would stack on the primary tag or scales
	local xtagY = #xpts > 0 and xpts[#xpts].py - 5 or nil
	if xtagY and math.abs(tagY - xtagY) >= 14
		and math.abs(priceTop + 2 - xtagY) >= 14
		and math.abs(priceBase - 6 - xtagY) >= 14 then
		GM.Widgets.ChartLabel(ui.chart, ui.art, gR, xtagY,
			GM.Money(xpts[#xpts].v), "textDim", 10, "RIGHT")
	end

	-- faction colors: Blackwater is always goblin gold; a faction
	-- book carries the player's banner — Alliance blue, Horde red.
	-- Per-scope, not per-line: standing at a goblin house swaps
	-- which series is primary and which is the sibling opinion
	local function VenKey(house)
		if house == "neutral" then return "accent" end
		local f = GM.Faction()
		return (f == "Horde" and "horde")
			or (f == "Alliance" and "alliance") or "accent"
	end
	local priKey = VenKey(GM.MarketFaction() == "Neutral"
		and "neutral" or "faction")
	local xKey = VenKey(GM.XHouse and GM.XHouse() or "neutral")

	-- the second opinion paints UNDER the primary line
	for i = 2, #xpts do
		Segment(ui.chart, xpts[i - 1].px, xpts[i - 1].py,
			xpts[i].px, xpts[i].py, xKey)
	end
	for i, p in ipairs(xpts) do
		if not seriesMode or i == 1 or i == #xpts then
			Dot(ui.chart, p.px, p.py, 3, xKey)
		end
	end
	for i = 2, #pts do
		Segment(ui.chart, pts[i - 1].px, pts[i - 1].py, pts[i].px, pts[i].py,
			priKey)
	end
	for i, p in ipairs(pts) do
		local endpoint = i == 1 or i == #pts
		local hot = (seriesMode and i == #pts) or p.tag == "est"
		if not seriesMode or endpoint then
			Dot(ui.chart, p.px, p.py, hot and 5 or 4, hot and priKey or "textDim")
			-- the latest price anchors in the gutter at its own y —
			-- never centered on the dot, never bleeding the plot
			if hot then
				GM.Widgets.ChartLabel(ui.chart, ui.art, gR, tagY, GM.Money(p.v), "text", 11, "RIGHT")
			end
		end
	end
	-- time axis markers at the plot's true edges; the left label names
	-- the actual window, not a pretend week
	if seriesMode then
		GM.Widgets.ChartLabel(ui.chart, ui.art, pad, 4,
			(fullWeek and "7d ago" or GM.FmtAge(window) .. " ago"),
			"textDim", 10, "LEFT")
		GM.Widgets.ChartLabel(ui.chart, ui.art, pad + W, 4, "now", "textDim", 10, "RIGHT")
	end
	-- derived metrics as labeled readouts — region turnover and DB
	-- listed value are different units, not comparable bar heights
	if entry.p then
		local reads = {}
		if entry.vel and entry.vel > 0 then
			tinsert(reads, "region turnover " .. GM.Money(entry.vel * entry.p) .. "/day*")
		end
		if entry.sup and entry.sup > 0 then
			tinsert(reads, "DB listed " .. GM.Money(entry.sup * entry.p) .. "*")
		end
		-- neutral market's own mkt/vel — advisory second opinion, own
		-- provenance, never folded into the primary readouts
		local xm = xent and (xent.mkt or xent.mb)
		if xm then
			tinsert(reads, (GM.XHouse and GM.XHouse() or "neutral")
				.. " " .. GM.Money(xm)
				.. (xent.vel and xent.vel > 0
					and " · vel "
						.. (GM.VelRate and GM.VelRate(xent.vel)
							or xent.vel) .. "/d"
					or ""))
		end
		if #reads > 0 then
			GM.Widgets.ChartLabel(ui.chart, ui.art, pad, (volBase + volTop) / 2 - 4,
				table.concat(reads, "  ·  "), "textDim", 9, "LEFT")
		end
		ui.chart.readsHover:EnableMouse(#reads > 0)
	end
end

function PQ.SetHome(on)
	PQ.homeMode = on and true or false
	PQ.Refresh()
end

-- view-model for the registry's Data() pass — freshness clocks,
-- the resolved display item (scan plans follow the active step),
-- entry/market stats, the unsellable flags, and the plan-summary
-- verdict. Step rows and the mode summary keep reading PQ.plan —
-- that's the model's own structure, indexed lazily per row
local function Data()
	local sync, realm, region, scopeMissing
	if GM.ScopeDataAges then sync, realm, region, scopeMissing = GM.ScopeDataAges() end
	local vm = {
		sync = sync, realm = realm, region = region, scopeMissing = scopeMissing,
		maxAge = GM.Model.Pref("dataMaxAge"),
		bookAge = GM.AH.BookAge and GM.AH.BookAge(),
		ahBusy = GM.AH.Busy and GM.AH.Busy() and true or false,
		ahOpen = GM.AH.open and true or false,
		gold = GetMoney(),
		risk = GM.Model.Pref("riskBudget"),
		margin = GM.Model.Pref("minProfitMargin"),
		plan = PQ.plan,
		planFrac = PlanFrac(),
		nSteps = PQ.plan and #PQ.plan.steps or 0,
		stepIndex = PQ.stepIndex,
		pendingConfirm = GM.AH.pendingConfirm,
		lossConfirm = PQ.lossConfirm,
		health = GM.ScopeHealth and GM.ScopeHealth(),
	}
	-- home mode paints different panels — skip the plan vm
	if ui and ui.home and PQ.homeMode then return vm end
	local stepN = PQ.plan and math.min(PQ.stepIndex, #PQ.plan.steps)
	local curStep = PQ.plan and PQ.plan.steps[stepN]
	local scanMode = PQ.plan and PQ.plan.mode and curStep
	local dispID = scanMode and curStep.itemID or PQ.itemID
	local dispLink = scanMode and (curStep.item or curStep.name) or PQ.item
	vm.stepN, vm.curStep, vm.scanMode = stepN, curStep, scanMode
	vm.dispID, vm.dispLink = dispID, dispLink
	vm.entry = dispID and (dispID == PQ.itemID and PQ.ctx
		and PQ.ctx.entry
		or GM.ItemEntry(dispID,
			(dispID == PQ.itemID and PQ.itemKey) or nil))
	vm.market = dispID and GM.TSMMarket(dispID)
	vm.bookTxt = scanMode
		and format(" · step %d/%d", stepN, #PQ.plan.steps)
		or dispID and (PQ.scan
			and (PQ.scan.n > 0
				and format(" · book: %d asks · cheapest %s",
					PQ.scan.n, GM.Money(PQ.scan.cheapest))
				or " · book: empty")
			or (vm.ahBusy and " · scanning…"
				or " · RESCAN to read the book")) or ""
	-- a proper link renders its own name — bare "4238" targets fall
	-- back to the resolved item name
	vm.nameTxt = (dispLink and dispLink:find("%[") and dispLink)
		or (dispID == PQ.itemID and PQ.ctx and PQ.ctx.name)
		or (dispID and GM.ItemDisplayName(dispID, nil,
			(dispID == PQ.itemID and PQ.itemKey) or nil))
		or dispLink
		or (dispID and ("item " .. dispID))
	vm.icon = dispID and GM.ItemIcon and GM.ItemIcon(dispID)
	local sub = {}
	if dispID and GetInfo then
		local _, _, _, _, _, itemType = GetInfo(dispID)
		if itemType then tinsert(sub, itemType) end
	end
	if dispID then tinsert(sub, "id " .. dispID) end
	-- unsellable flag: soulbound by type (BoP/quest), or the bag
	-- stack fails the client's own sell check
	if dispID then
		local flag
		local bind = GM.ItemBind and GM.ItemBind(dispID)
		if bind == 1 or bind == 4 then flag = "soulbound" end
		local loc = not flag and GM.AH.FindInBags
			and GM.AH.FindInBags(dispID)
		if loc and C_AuctionHouse
			and C_AuctionHouse.IsSellItemValid then
			local ok, valid = pcall(C_AuctionHouse.IsSellItemValid, loc)
			if ok and valid == false then flag = "not sellable" end
		elseif loc and C_Item and C_Item.IsBound then
			local ok, bound = pcall(C_Item.IsBound, loc)
			if ok and bound then flag = "soulbound" end
		end
		if flag then
			tinsert(sub, GM.CC("err")
				.. "NOT AUCTIONABLE — " .. flag .. "|r")
		end
	end
	if vm.entry and vm.entry.vel then
		tinsert(sub, "sales ~" .. (GM.VelRate(vm.entry.vel)
			or "?") .. "/day")
	end
	-- X.D venue verdict — the second model's answer as a dimmed
	-- sub-line, only when a neutral market read actually exists
	local vqty = 0
	if PQ.plan and not scanMode then
		for _, s in ipairs(PQ.plan.steps) do
			if s.kind == "post"
				and (not s.itemID or s.itemID == dispID) then
				vqty = vqty + (s.qty or 0)
			end
		end
	end
	vm.venue = dispID and GM.Venue
		and GM.Venue.Best(dispID, vqty > 0 and vqty or 1)
	if vm.venue and vm.venue.hasX then
		tinsert(sub, GM.CC("textDim") .. "venue " .. vm.venue.why .. "|r")
	end
	if #vm.bookTxt > 0 then
		tinsert(sub, strtrim(vm.bookTxt:gsub("· ", "", 1)))
	end
	vm.sub = sub
	-- the summary's solver verdict — one call for both the edge
	-- color and the headline. Scan plans (mode set — vendoring,
	-- shopscan, cancelscan…) have no ev to verdict — the loss
	-- gate's own rule at the confirm path is the same check
	if Verdicted(PQ.plan) then
		vm.verdict, vm.verdictNote =
			GM.Solver.Verdict(PQ.plan, GM.db)
	end
	return vm
end

function PQ.Refresh(vm)
	PQ._refreshes = (PQ._refreshes or 0) + 1
	Build()
	if GM.View.Refresh then GM.View.Refresh("crafting") end
	vm = vm or Data()
	-- the WRIT action rides only captures that came from another
	-- player's chat link — id-match on the current target plus a
	-- freshness TTL, so a stale capture can't arm a later target
	local writArmed
	if ui.writNode then
		local lf = GM.LinkFrom
		writArmed = lf and lf.id == PQ.itemID
			and (time() - (lf.t or 0)) < 120
		ui.writNode:SetVisible(writArmed and true or false)
		if writArmed then
			ui.writBtn.text:SetText("WRIT » "
				.. (lf.char:match("^[^-]+") or lf.char))
		else
			ui.writPop:Hide()
		end
	end
	-- the scan buttons are AH-bound — all three gate on GM.AH.open
	-- and just print "open the auction house first" otherwise; the
	-- AH window's own toolbar carries the in-window copies. The
	-- whole strip collapses when neither an open house nor a writ
	-- target gives it anything to do
	local ahOpen = vm.ahOpen and true or false
	if ui.postScanNode then ui.postScanNode:SetVisible(ahOpen) end
	if ui.cancelScanNode then ui.cancelScanNode:SetVisible(ahOpen) end
	if ui.fullScanNode then ui.fullScanNode:SetVisible(ahOpen) end
	if ui.actRow then ui.actRow:SetVisible(ahOpen or writArmed) end
	-- home mode: dashboard panels replace the plan inspector
	if ui.home then
		local h = PQ.homeMode
		ui.home:SetShown(h)
		ui.planBody:SetVisible(not h)
		-- dash↔plan flips the current tab — rebuild the strip when it
		-- changes (AddTabs no-ops on an unchanged key)
		if GM.Dashboard and GM.Dashboard.AddTabs and ui.titleFs then
			GM.Dashboard.AddTabs(ui.frame, ui.titleFs,
				h and "dash" or "plan")
		end
		if h then
			if ui.homeRefresh then ui.homeRefresh() end
			return
		end
	end
	-- freshness has three clocks (same split TSM's desktop status shows):
	-- SYNC = our pipeline emit, DB = realm-data snapshot, RGN = region
	-- feed, BOOK = our own live scan. Each warns on its own threshold —
	-- a stale DB is upstream cadence, a stale SYNC means the pipeline died.
	local function AgeTxt(age, warnAt)
		if not age then return nil end
		return (warnAt and age > warnAt and GM.CC("warn") or GM.CC("textDim"))
			.. (age >= 3600 and format("%dh%dm", age / 3600, age % 3600 / 60)
				or age >= 60 and format("%dm", age / 60)
				or format("%ds", age)) .. "|r"
	end
	local sync = AgeTxt(vm.sync, 2100)
	local realm = AgeTxt(vm.realm, vm.maxAge or 7200)
	local region = AgeTxt(vm.region)
	local parts = {}
	if not (sync or realm) then
		tinsert(parts, GM.CC("warn")
			.. (vm.scopeMissing and GM.L("no data for this realm") or "no data file") .. "|r")
	else
		if realm then tinsert(parts, "DB " .. realm) end
		if sync then tinsert(parts, "sync " .. sync) end
	end
	if region then tinsert(parts, "rgn " .. region) end
	-- scope-health chip: the emit's own coverage verdict. A thin or
	-- shrinking book is silent data decay — the chip names it and
	-- FULL SCAN is the fix
	local h = vm.health
	if h and h.w and h.w > 0 then
		-- bit 1 = coverage thin (more actionable: rescan) — it wins
		-- over bit 2 (emit shrank) when both fire
		local chip = (h.w % 2 == 1)
			and format("book thin %d%%", h.k > 0 and (h.o / h.k * 100) or 0)
			or "emit shrank"
		tinsert(parts, GM.CC("warn") .. chip .. "|r")
	end
	local dbTxt = table.concat(parts, " ")
	local bAge = vm.bookAge
	local bookTxt = ""
	if bAge and bAge < math.huge then
		bookTxt = (bAge > 300 and GM.CC("warn") or GM.CC("textDim")) .. " · "
			.. (bAge >= 60 and format("Book %dm", bAge / 60) or format("Book %ds", bAge)) .. "|r"
	end
	ui.age:SetText(dbTxt .. bookTxt)

	-- FULL SCAN locks while any book build (replicate or browse) is live
	if ui.fullScan then
		ui.fullScan:SetControlBusy(vm.ahBusy)
	end
	-- RESCAN locks the same way — mid-scan the button reads the
	-- in-flight state instead of promising a read that can't land
	-- yet (the market page repaints on bookSubs while our solve is
	-- still queued, which reads as "the market beat the planner")
	if ui.rescan then
		ui.rescan:SetControlBusy(vm.ahBusy, "SCANNING")
	end

	-- header: icon, name, type/id, flow — the vm resolved the
	-- display item (scan plans follow the active step)
	local stepN, curStep, scanMode = vm.stepN, vm.curStep, vm.scanMode
	local dispID, dispLink = vm.dispID, vm.dispLink
	local entry = vm.entry
	local book = vm.bookTxt
	ui.item.name:SetText(vm.nameTxt or "no item")
	ui.item.name:SetTextColor(GM.NameColor(dispID))
	if not dispID then
		ui.item.name:SetText(GM.CC("textDim") .. "drop item here · shift-click one · /goblin [link]|r")
	end
	if vm.icon then ui.icon:SetTexture(vm.icon) ui.icon:Show() else ui.icon:Hide() end
	ui.iconBtn.itemID = dispID
	ui.item.sub:SetText(table.concat(vm.sub, " · "))

	-- stats column
	local market = vm.market
	local p = (entry and entry.p) or market
	local function set(k, v) GM.Widgets.FitText(ui.statText[k], v or "") end
	local function pct(a, b)
		if not (a and b and b > 0) then return nil end
		local d = (a - b) / b * 100
		if d > -0.5 and d < 0.5 then return nil end
		local key = d > 0 and "pos" or "err"
		return GM.CC(key) .. format("%+.0f%%", d) .. "|r"
	end
	set("fair price", p and GM.Money(p))
	set("fair range", (entry and entry.p10 and entry.p90) and (GM.Money(entry.p10) .. "–" .. GM.Money(entry.p90)))
	set("long-run avg", (entry and entry.hist)
		and (GM.Money(entry.hist) .. " " .. (pct(p, entry.hist) or "")))
	set("recent change", entry and pct(entry.recent, p))
	-- in-flight scan result is fresher than any stored source;
	-- entry.mb otherwise (book/mesh overlay already applied by ItemEntry)
	local minBuy = (scanMode and curStep.cheapest)
		or (PQ.scan and PQ.scan.cheapest)
		or (entry and entry.mb)
	set("lowest ask", minBuy and GM.Money(minBuy))
	-- velocity = sales/day from the freshest feed (realm book or
	-- region backend), not a sell-time promise
	set("sells/day", entry and entry.vel and (entry.vel >= 1000
		and format("%.0fk", entry.vel / 1000) or tostring(entry.vel)))
	local obsSrc = entry and entry._src
	SetStatLabel(ui.statLabel["listed"], ui.statText["listed"],
		obsSrc == "book" and GM.L("listed · live")
		or obsSrc == "mesh" and GM.L("listed · mesh") or GM.L("listed · saved"))
	set("listed", entry and entry.sup and tostring(entry.sup))
	local rs = entry and entry.reset
	set("reset signal", type(rs) == "table" and rs.below
		and (GM.Money(rs.below) .. (rs.gap
			and (" · +" .. GM.Money(rs.gap) .. "/ea") or ""))
		or type(rs) == "number" and rs > 0
		and GM.Money(rs) or nil)
	set("gold", GM.Money(vm.gold))
	-- the cap is a fraction of gold, not a currency amount
	set("spend limit", format("%.0f%%", (vm.risk or 0) * 100))
	set("min profit", format("%.0f%%", (vm.margin or 0) * 100))

	DrawChart(entry, dispID)

	-- plan rows — a window into steps. The active step recenters to
	-- row 3 (two finished steps of context above) whenever it changes;
	-- mousewheel scrolls manually until the next step advance
	local nSteps = vm.nSteps
	ui.planFrac = vm.planFrac
	ApplyProg()
	local want = ListWant()
	for i = #ui.rows + 1, want do ui.rows[i] = BuildRow(ui.list, i) end
	local maxOff = math.max(0, nSteps - want)
	if ui.lastStep ~= PQ.stepIndex then
		ui.lastStep = PQ.stepIndex
		ui.manualOff = nil
		ui.stepOff = math.min(math.max(PQ.stepIndex - 3, 0), maxOff)
	end
	local off = math.min(ui.manualOff or ui.stepOff or 0, maxOff)
	ui.stepOff = off
	GM.Widgets.ScrollText(ui.stepRange, off, want, nSteps)
	for i = 1, #ui.rows do
		local row = ui.rows[i]
		local n = i + off
		local step = i <= want and PQ.plan and PQ.plan.steps[n] or nil
		if step then
			row:Show()
			local active = n == PQ.stepIndex
			row.edge:SetShown(active)
			row.num:SetText(GM.CC("textDim") .. n .. "|r")
			local verb = step.skipped and GM.L("SKIPPED") or step.verb
				or (step.kind == "post" and "POST"
				or step.kind == "cancel" and "CANCEL"
				or step.kind == "skip" and "SKIP"
				or step.kind == "note" and (step.recipeID and "CRAFT" or "DONE")
				or step.kind == "fetch" and "FETCH"
				or step.kind == "move" and "MOVE"
				or step.kind == "mail" and "SEND"
				or step.kind == "mailcollect" and "COLLECT"
				or step.kind == "destroy" and "VENDOR"
				or step.kind == "vendsell" and "SELL"
				or step.kind == "vendbuy" and "VENDOR" or "BUY")
			-- venue tag: mule routes and confident verdicts name the
			-- house this leg belongs to — the plan reads "BUY ·
			-- FACTION / POST · BLACKWATER" instead of trusting memory
			local tag = step.house and (GM.CC("textDim") .. " · "
				.. (step.house == "neutral" and "BLACKWATER"
					or "FACTION") .. "|r") or ""
			if active then
				row.act:SetText(GM.CC("accent") .. verb .. " ▶|r" .. tag)
			else
				row.act:SetText(GM.CC(step.skipped and "textDim"
					or step.kind == "post" and "pos"
					or step.kind == "cancel" and "warn"
					or step.kind == "vendbuy" and "accent"
					or step.kind == "skip" and "textDim" or "text") .. verb .. "|r" .. tag)
			end
			if PQ.plan.mode then
				-- live lookup FIRST: the emit bakes "item N" into
				-- step.name when the data wasn't loaded yet — preferring
				-- it meant the row never called ItemName, never issued
				-- the load request, and could never resolve. Shopping
				-- rows already order it this way.
				local stepKey = (PQ.plan.itemKey and PQ.plan.itemID
					and step.itemID == PQ.plan.itemID
					and PQ.plan.itemKey) or nil
				local nm = (step.itemID and GM.ItemDisplayName
						and GM.ItemDisplayName(step.itemID, nil, stepKey))
					or step.name or ""
				if #nm > 16 then nm = nm:sub(1, 15) .. "…" end
				row.qty:SetText((GM.QHex(step.itemID) or "")
					.. nm .. "|r ×" .. step.qty)
			else
				row.qty:SetText(step.qty .. (step.kind == "post" and " (relist)" or ""))
			end
			-- a staged commodity quote outranks the book estimate the
			-- row was emitted with — while CONFIRM is armed the row
			-- shows what the click will actually pay
			local pc = vm.pendingConfirm
			local shownUnit = step.unit
			if pc and not pc.marketAsk and pc.quote and active
				and step.itemID == pc.itemID and step.qty == pc.qty then
				shownUnit = pc.quote / (step.qty or 1)
			end
			row.price:SetText(step.desc or step.text
				or (step.kind == "cancel" and GM.L("listed") .. " " .. GM.Money(shownUnit))
				or (GM.Money(shownUnit) .. (step.kind == "post" and "" or " /ea")))
		else
			row:Hide()
		end
	end

	if PQ.plan then
		-- the summary line is ours now — the no-plan branch clears it
		-- once on the transition so a mid-scan ScanStatus isn't
		-- clobbered but a finished plan's headline never goes stale
		ui.planHeadline = true
		if ui.headerCols then
			local hc = PQ.plan.mode
				and (HEAD_COLS[PQ.plan.mode] or { "ITEM", "DETAIL" })
				or { "QTY", "UNIT PRICE" }
			ui.headerCols.QTY:SetText(hc[1])
			ui.headerCols["UNIT PRICE"]:SetText(hc[2])
		end
		if PQ.plan.mode == "postscan" then
			ui.sumEdge:SetColorTexture(GM.RGB("accent"))
			local skipN = PQ.plan.skipCount or 0
			ui.summary:SetText(format("POST SCAN · %d posts across %d items%s",
				#PQ.plan.steps - skipN, PQ.plan.itemCount or 0,
				skipN > 0 and format(" · %d skipped", skipN) or ""))
			ui.summary2:SetText(format("est %s · dep %s",
				GM.Money(PQ.plan.ev or 0), GM.Money(PQ.plan.deposit or 0)))
		elseif PQ.plan.mode == "cancelscan" then
			ui.sumEdge:SetColorTexture(GM.RGB("warn"))
			ui.summary:SetText(format("CANCEL SCAN · %d undercut auction%s — one click each",
				#PQ.plan.steps, #PQ.plan.steps == 1 and "" or "s"))
			ui.summary2:SetText("")
		elseif PQ.plan.mode == "shopscan" then
			ui.sumEdge:SetColorTexture(GM.RGB("pos"))
			ui.summary:SetText(format("SHOP SCAN · %d buy%s across %d item%s — one click each",
				#PQ.plan.steps, #PQ.plan.steps == 1 and "" or "s",
				PQ.plan.itemCount or 0,
				(PQ.plan.itemCount or 0) == 1 and "" or "s"))
			ui.summary2:SetText(format("spend %s · worth %s",
				GM.Money(PQ.plan.spend or 0), GM.Money(PQ.plan.ev or 0)))
		elseif PQ.plan.mode == "ladder" then
			ui.sumEdge:SetColorTexture(GM.RGB("pos"))
			ui.summary:SetText(format("BUYOUT LADDER · %d units at or under %s",
				PQ.plan.qty or 0, GM.Money(PQ.plan.maxUnit or 0)))
			ui.summary2:SetText(format("spend %s · one click per buy",
				GM.Money(PQ.plan.spend or 0)))
		elseif PQ.plan.mode == "craft" then
			ui.sumEdge:SetColorTexture(GM.RGB("accent"))
			-- name the products, not just the step count
			local prods, seen = {}, {}
			for _, s in ipairs(PQ.plan.steps) do
				if s.kind == "note" and s.recipeID and s.name and not seen[s.name] then
					seen[s.name] = true
					prods[#prods + 1] = format("%s ×%d", s.name, s.qty or 1)
				end
			end
			ui.summary:SetText(format("CRAFT QUEUE · %d step%s — craft is manual",
				#PQ.plan.steps, #PQ.plan.steps == 1 and "" or "s"))
			ui.summary2:SetText(#prods > 0 and table.concat(prods, " · ")
				or "route: AH → bank → vendor → mail → craft")
		elseif PQ.plan.mode == "warehousing" or PQ.plan.mode == "mailing"
			or PQ.plan.mode == "destroying" or PQ.plan.mode == "vendoring" then
			ui.sumEdge:SetColorTexture(GM.RGB("accent"))
			ui.summary:SetText(format("%s · %d step%s",
				strupper(PQ.plan.mode), #PQ.plan.steps,
				#PQ.plan.steps == 1 and "" or "s"))
			ui.summary2:SetText(PQ.plan.mode == "warehousing"
				and "bank must stay open"
				or PQ.plan.mode == "mailing" and "mailbox must stay open"
				or "merchant must stay open")
		else
		local verdict, note = vm.verdict, vm.verdictNote
		local own = (PQ.plan.owned or 0) > 0 and ("own " .. PQ.plan.owned) or nil
		if (PQ.plan.bank or 0) > 0 then own = (own or "own 0") .. " +" .. PQ.plan.bank .. " bank" end
		-- headline the action, not the absence of alternatives
		local headline = PQ.plan.qty == 0 and (own and "RELIST OWNED STOCK · " .. own
				or "RELIST OWNED STOCK")
			or format("EXECUTE PLAN · %d steps", #PQ.plan.steps)
		ui.sumEdge:SetColorTexture(GM.RGB(verdict == "good" and "pos" or "warn"))
		ui.summary:SetText((verdict == "good" and "" or GM.CC("warn")) .. headline .. "|r")
		local dep = (PQ.plan.deposit or 0) > 0 and (" · dep " .. GM.Money(PQ.plan.deposit)) or ""
		local sub = PQ.submitFlash and (GetTime() - PQ.submitFlash < 3)
			and (GM.CC("textDim") .. " · submitted — verifying|r") or ""
		ui.summary2:SetText(format("spend %s%s · net %s · %s%s",
			GM.Money(PQ.plan.spend), dep, GM.Money(PQ.plan.ev),
			note or "", sub))
		end
		ui.exec:Show()
		local pcPending = vm.pendingConfirm
		local pcMatch = pcPending and curStep
			and not pcPending.marketAsk and curStep.itemID == pcPending.itemID
		local pcReady = pcMatch and pcPending.quote and not pcPending.sent
		local hasStep = PQ.stepIndex <= #PQ.plan.steps
		local badPlan = hasStep and Verdicted(PQ.plan) and not vm.lossConfirm
			and vm.verdict == "bad"
		if pcReady then
			ui.exec.text:SetText("CONFIRM " .. GM.Money(pcPending.quote))
		elseif pcPending then
			ui.exec.text:SetText(pcPending.sent and "PURCHASE PENDING"
				or pcPending.marketAsk and "QUOTE · ASK BOOK"
				or pcMatch and "REQUESTING QUOTE…" or "QUOTE · OTHER ITEM")
		elseif PQ.venueBlock then
			ui.exec.text:SetText(PQ.venueBlock)
		elseif PQ.venueWarn then
			ui.exec.text:SetText(PQ.venueWarn .. " · CONFIRM")
		elseif PQ.budgetWarn then
			ui.exec.text:SetText("OVER BUDGET · CONFIRM")
		elseif badPlan then
			ui.exec.text:SetText("EXPECTED LOSS · CONFIRM")
		else
			local kind = curStep and curStep.kind
			-- craft step with a closed line → the secure OPEN overlay
			-- takes the click (same gate as the crafting window); the
			-- spell cast opens the line and the gate flips to CRAFT
			local left = kind == "note" and curStep.recipeID
				and ((curStep.qty or 1) - (curStep.crafted or 0))
			local opening = GM.Crafting.GateButton
				and GM.Crafting.GateButton(ui.exec,
					curStep and curStep.recipeID, left or 1,
					kind == "note" and curStep ~= nil
					and curStep.recipeID ~= nil)
			local openProf = opening and GM.Crafting.Prof
				and GM.Crafting.Prof(curStep.recipeID)
			local verb = not hasStep and "PLAN DONE"
				or opening and ("OPEN "
					.. (openProf and openProf:upper() or "TRADESKILL"))
				or kind == "cancel" and "CANCEL NEXT"
				or kind == "post" and "POST NEXT"
				or kind == "skip" and "NEXT"
				or kind == "note" and (curStep.recipeID
					and format("CRAFT · %d/%d", curStep.crafted or 0,
						curStep.qty or 1)
					or (curStep.verb == "TRAVEL" and "ARRIVED" or "DONE"))
				or kind == "fetch" and format("FETCH · %d/%d",
					GM.Banking and GM.Banking.FetchDone
						and GM.Banking.FetchDone(curStep) or 0,
					curStep.qty or 1)
				or kind == "move" and "MOVE NEXT"
				or kind == "mail" and "SEND NEXT"
				or kind == "mailcollect" and "COLLECT NEXT"
				or kind == "destroy" and "VENDOR NEXT"
				or kind == "vendsell" and "SELL NEXT"
				or kind == "vendbuy" and "VENDOR NEXT"
				or kind == "buy" and "BUY NEXT" or "EXECUTE NEXT STEP"
			ui.exec.text:SetText(verb)
		end
		-- shrink a label that outruns the button: GetStringWidth
		-- under-measures Montserrat bold on this client (Dashboard's
		-- VerifyFit comment), so add headroom before trusting it.
		-- Shrink by real pt size, not SetTextHeight — rescaling the
		-- rasterized height pixelates; a smaller SetFont stays sharp.
		do
			local fs = ui.exec.text
			fs:SetFont(GM.FONT_BOLD, 12, "")
			local w = (fs.GetStringWidth and fs:GetStringWidth() or 0) * 1.08
			local pt = w > 182 and math.max(9, floor(12 * 182 / w)) or 12
			if pt ~= 12 then fs:SetFont(GM.FONT_BOLD, pt, "") end
			-- keep the login fixup spec in sync or FixupFonts puts the
			-- un-shrunk 12 back on the next pass
			local spec = GM._fontFixups and GM._fontFixups[fs]
			if spec then spec[2] = pt end
		end
		-- vendor steps (buy/sell/junk) gate on the merchant frame
		-- the same way buy/post/cancel gate on GM.AH.open
		local vendKind = curStep and (curStep.kind == "destroy"
			or curStep.kind == "vendbuy" or curStep.kind == "vendsell")
		local merchantOpen = GM.Vendoring and GM.Vendoring.MerchantOpen
			and GM.Vendoring.MerchantOpen()
		local moveKind = curStep and (curStep.kind == "note"
			or curStep.kind == "fetch"
			or curStep.kind == "move" or curStep.kind == "mail"
			or curStep.kind == "mailcollect")
		-- ExecuteNext handles the staged quote before any plan step.
		local canExec = pcReady
			or (not pcPending and hasStep
				and (moveKind or (vendKind and merchantOpen) or vm.ahOpen))
		local vendorWaiting = CurrentVendorBuy() ~= nil
		if vendorWaiting then canExec = false end
		ui.exec:SetControlEnabled(canExec)
		if pcPending and not pcMatch then
			ui.summary:SetText(GM.CC("warn") .. ExternalQuoteText(pcPending) .. "|r")
		elseif vendKind and not merchantOpen then
			ui.summary:SetText(GM.CC("warn")
				.. "open a merchant to execute|r")
		elseif not canExec and not vendorWaiting and not vm.ahOpen then
			ui.summary:SetText(GM.CC("warn") .. "open the auction house to execute|r")
		end
		ui.skip:Show()
		local canSkip = vm.pendingConfirm ~= nil or hasStep
		ui.skip:SetControlEnabled(canSkip)
		ui.clear:Show()
	else
		ui.sumEdge:SetColorTexture(GM.RGB("outlineVar"))
		if ui.planHeadline then
			ui.planHeadline = nil
			ui.summary:SetText(GM.CC("textDim")
				.. "no plan — run a scan or drop an item in the header|r")
		end
		ui.summary2:SetText("")
		ui.exec:Hide()
		ui.skip:Hide()
		ui.clear:Hide()
	end
end

-- the exec gate's merchant check needs a repaint when the vendor
-- frame opens/closes — the AH side gets the same refresh free
-- from AUCTION_HOUSE_SHOW flipping GM.AH.open
local mev = CreateFrame("Frame")
pcall(mev.RegisterEvent, mev, "MERCHANT_SHOW")
pcall(mev.RegisterEvent, mev, "MERCHANT_UPDATE")
pcall(mev.RegisterEvent, mev, "MERCHANT_CLOSED")
pcall(mev.RegisterEvent, mev, "AUCTION_HOUSE_SHOW")
pcall(mev.RegisterEvent, mev, "AUCTION_HOUSE_CLOSED")
pcall(mev.RegisterEvent, mev, "BAG_UPDATE_DELAYED")
pcall(mev.RegisterEvent, mev, "PLAYER_REGEN_DISABLED")
pcall(mev.RegisterEvent, mev, "PLAYER_REGEN_ENABLED")
mev:SetScript("OnEvent", function(_, e)
	if e == "BAG_UPDATE_DELAYED" then
		CheckVendorBuy(CurrentVendorBuy())
		return
	end
	if e == "AUCTION_HOUSE_SHOW" then
		-- a TRAVEL step completes itself when its destination house
		-- opens: the buy legs it gated re-emit from the right book on
		-- the rescan. Beat-delayed so AH.lua's open-house mirror
		-- lands first (its handler may run after ours on the event)
		GM.Time.After(0.3, function()
			local pl = PQ.plan
			local s = pl and pl.steps[PQ.stepIndex]
			if s and s.kind == "note" and s.verb == "TRAVEL" and s.house
				and PQ.itemID == pl.itemID and GM.AH.open
				and s.house == (GM.AH.IsNeutralHouse()
					and "neutral" or "faction")
			then PQ.Rescan() end
		end)
		return
	end
	if e == "AUCTION_HOUSE_CLOSED" then
		-- AH.lua flips GM.AH.open in its own handler — ordering vs
		-- ours isn't guaranteed, so re-check on a beat (the same
		-- race the merchant events carry below)
		PQ.Refresh()
		GM.Time.After(0.3, function() PQ.Refresh() end)
		return
	end
	-- combat locks input to addon frames on this client — a dead
	-- pinned window is worse than a hidden one; restore on regen
	if e == "PLAYER_REGEN_DISABLED" then
		if ui and ui.frame and ui.frame:IsShown() then
			ui._combatHidden = true
			ui.frame:Hide()
		end
		return
	elseif e == "PLAYER_REGEN_ENABLED" then
		if ui and ui._combatHidden then
			ui._combatHidden = nil
			if ui.frame then ui.frame:Show() end
		end
		return
	end
	PQ.Refresh()
	if e == "MERCHANT_SHOW" then
		-- the event precedes MerchantFrame:IsShown() — the instant
		-- repaint can still read the merchant as closed and gray the
		-- button; re-check on a beat (same race BANKFRAME_OPENED has)
		GM.Time.After(0.3, function() PQ.Refresh() end)
	end
end)

-- pinned: the planner never hides on Switch — the mode keys
-- (dash/plan) are the only navigation onto it, and tabbing to any
-- other window leaves it open by design. Refresh/Show resolve
-- PQ.* at CALL time, not registration — MarketUI wraps
-- GM.PlanQueue.Refresh after load to co-repaint its pane, and a
-- captured reference would bypass the hook
GM.Module.Register({
	id = "planner", class = "pinned",
	view = {
		Show = function(...) return PQ.Show(...) end,
		Hide = function(...) return PQ.Hide(...) end,
		Toggle = function(...) return PQ.Toggle(...) end,
		Data = function(...) return Data(...) end,
		Refresh = function(...) return PQ.Refresh(...) end,
		IsShown = function(...) return PQ.IsShown(...) end,
	},
	-- the solve's three knobs — the plan window owns the tuning that
	-- shapes its own steps (Reset reads the same prefs for its signal)
	options = {
		page = "general",
		fields = {
			{
				label = "Risk budget (% of gold)", kind = "num", order = 1,
				get = function()
					return floor((GM.Model.Pref("riskBudget") or 0) * 100 + 0.5)
				end,
				set = function(v)
					GM.Model.SetPref("riskBudget", max(0, min(1, v / 100)))
				end,
			},
			{
				label = "Min profit margin (%)", kind = "num", order = 2,
				get = function()
					return floor((GM.Model.Pref("minProfitMargin") or 0) * 100 + 0.5)
				end,
				set = function(v)
					GM.Model.SetPref("minProfitMargin", max(0, v / 100))
				end,
			},
			{
				label = "Max days to clear", kind = "num", order = 3,
				get = function() return GM.Model.Pref("maxDaysToClear") or "" end,
				set = function(v)
					GM.Model.SetPref("maxDaysToClear", max(1, floor(v)))
				end,
			},
		},
	},
})
