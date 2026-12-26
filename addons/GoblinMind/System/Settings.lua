local _, GM = ...

-- Part 12: in-game settings. GENERAL edits the scalar GM.db keys;
-- TOOLTIP LINES is generated from the tooltip module's option
-- registry (deduped entries, bool = On/Off, enum = click-to-cycle);
-- PROFILE exports/imports settings as a paste-able hex string.

GM.Settings = {}
local S = GM.Settings
local W = GM.Widgets
local ui

-- options that only take effect at load — toggling them queues a
-- "reload required" prompt rather than pretending they're live
local RELOAD_KEYS = { embeddedTooltip = true, minimapAngle = true }

local ShowProfDialog

function S.FlagReload()
	S.needReload = true
	if ui then
		ui.reloadBar:Show()
		S.Relayout()
	end
end

-- sections slide down to make room for the reload banner
function S.Relayout()
	if not ui or not ui.barLeaf then return end
	-- the banner is a layout node now — toggling it reflows the
	-- stack and the tooltip panel's fill height absorbs the shift
	ui.barLeaf:SetVisible(S.needReload and true or false)
end

local EditBox = W.EditBox

local function Refresh()
	S.Refresh()
end

function S.RefreshTuningTab(rows, vm)
	for _, row in ipairs(rows or {}) do
		row.edit:SetText(tostring(vm.tuning[row.key]))
	end
end

local function PlainNumber(value)
	local text = tostring(value)
	local sign, whole, frac, exponent = text:match("^([%-]?)(%d+)%.?(%d*)[eE]([%+%-]?%d+)$")
	if not exponent then return text end
	local digits = whole .. frac
	local point = #whole + tonumber(exponent)
	if point <= 0 then return sign .. "0." .. string.rep("0", -point) .. digits end
	if point >= #digits then return sign .. digits .. string.rep("0", point - #digits) end
	return sign .. digits:sub(1, point) .. "." .. digits:sub(point + 1)
end

function S.BuildTuningTab(parent, host)
	local panel = W.Panel(parent, { w = 600, h = 150, title = "TUNING" })
	local u = GM.ui
	local scroll = u:Scroll({ frame = panel }, { gap = "none" })
	scroll.frame:SetPoint("TOPLEFT", 8, -24)
	scroll.frame:SetPoint("BOTTOMRIGHT", -8, 8)
	host.StackPanel(panel, 150, true)

	local groups, order = {}, {}
	for _, def in ipairs(GM.Options.For("tuning")) do
		local group = groups[def.group]
		if not group then
			group = {}
			groups[def.group] = group
			order[#order + 1] = def.group
		end
		group[#group + 1] = def
	end

	local function AddRow(height)
		local frame = CreateFrame("Frame", nil, scroll.content.frame)
		scroll.content:Add(u:Adopt(frame, { height = height }),
			{ width = "fill", height = height })
		return frame
	end

	local rows = {}
	for _, name in ipairs(order) do
		local heading = GM.MakeFontString(AddRow(28), GM.FONT_MED, 11, "accent")
		heading:SetPoint("BOTTOMLEFT", 4, 5)
		heading:SetText(GM.L(name))
		for _, def in ipairs(groups[name]) do
			local key = def.key
			local frame = AddRow(26)
			W.FieldLabel(frame, GM.L(def.label), 4, 7, 248)
			local edit = EditBox(frame, 80)
			edit:SetPoint("TOPRIGHT", -218, -4)
			local bounds = GM.MakeFontString(frame, GM.FONT, 9, "textDim")
			bounds:SetPoint("LEFT", edit, "RIGHT", 9, 0)
			bounds:SetPoint("RIGHT", frame, "RIGHT", -4, 0)
			bounds:SetJustifyH("LEFT")
			bounds:SetWordWrap(false)
			bounds:SetText(format(GM.L("%s–%s (default %s)"),
				PlainNumber(def.min), PlainNumber(def.max), PlainNumber(def.default)))
			W.BindCommit(edit, function(self)
				GM.Options.SetTuningValue(key, tonumber(self:GetText()))
				self:ClearFocus()
				self:SetText(tostring(GM.Options.TuningValue(key)))
			end)
			edit:SetText(tostring(GM.Options.TuningValue(key)))
			rows[#rows + 1] = { key = key, edit = edit }
		end
	end
	return rows
end

-- ============ profile codec ============

local function Ser(v, buf)
	local t = type(v)
	if t == "number" then
		buf[#buf + 1] = tostring(v)
	elseif t == "string" then
		buf[#buf + 1] = format("%q", v)
	elseif t == "boolean" then
		buf[#buf + 1] = tostring(v)
	elseif t == "table" then
		buf[#buf + 1] = "{"
		for k, x in pairs(v) do
			if type(k) == "string" and k:match("^[%a_][%w_]*$") then
				buf[#buf + 1] = k .. "="
				Ser(x, buf)
			elseif type(k) == "number" then
				buf[#buf + 1] = "[" .. k .. "]="
				Ser(x, buf)
			end
			buf[#buf + 1] = ","
		end
		buf[#buf + 1] = "}"
	end
end

-- hex encode — foolproof, survives any editbox/chat (shared codec)
local function HexEnc(s) return GM.Codec.Hex(s) end
local function HexDec(h) return GM.Codec.UnHex(h) end

local PROFILE_KEYS = {
	"riskBudget", "minProfitMargin", "maxDaysToClear", "dataMaxAge",
	"minimapAngle", "minimapHide", "tooltip",
	"resetStaleDays", "resetDefendPct",
}

local function ExportProfile()
	local t = {}
	for _, k in ipairs(PROFILE_KEYS) do
		if GM.db[k] ~= nil then t[k] = GM.db[k] end
	end
	local buf = {}
	Ser(t, buf)
	return HexEnc(table.concat(buf))
end

local function MergeInto(dst, src)
	for k, v in pairs(src) do
		if type(v) == "table" and type(dst[k]) == "table" then
			MergeInto(dst[k], v)
		elseif type(v) == "table" then
			dst[k] = v
		else
			dst[k] = v
		end
	end
end

-- shared import path — panel feedback goes to ui.profMsg when the
-- settings window exists; the dialog also shows inline errors
local ImportProfile -- forward-declared: defined below ApplyImport
local function ApplyImport(str)
	-- snapshot reload-gated values so an import that changes them
	-- surfaces the reload prompt
	local before = {
		embeddedTooltip = (GM.Model.Pref("tooltip") or {}).embeddedTooltip,
		minimapAngle = GM.Model.Pref("minimapAngle"),
	}
	local ok, err = ImportProfile(str)
	if ui and ui.profMsg then
		ui.profMsg:SetText(ok
			and GM.CC("pos") .. "applied — settings live now|r"
			or GM.CC("err") .. (err or "import failed") .. "|r")
	end
	if ok then
		S.Refresh()
		if GM.minimapBtn then
			GM.minimapBtn:SetShown(not GM.Model.Pref("minimapHide"))
		end
		for k, v in pairs(before) do
			local now = k == "embeddedTooltip"
				and (GM.Model.Pref("tooltip") or {}).embeddedTooltip
				or GM.Model.Pref(k)
			if now ~= v then S.FlagReload() break end
		end
	end
	return ok, err
end

-- profile string dialog — a real multiline box in a modal, not the
-- cramped inline field. mode "export" shows the string (copy out),
-- "import" evaluates the pasted text on IMPORT.
local profD
local function BuildProfDialog()
	if profD then return end
	local d = W.Modal({ name = "GoblinMindProfileDialog",
		w = 480, h = 330, y = 40, movable = true, escape = true })
	profD = d

	d.title = GM.MakeFontString(d, GM.FONT_BOLD, 13, "accent")
	d.title:SetPoint("TOPLEFT", 12, -10)

	local eb = W.Edit(d, { w = 456, h = 230, multiline = true, maxLetters = 0,
		rightInset = 6, verticalInset = 6, background = "contLowest",
		noFocusTint = true, nativeText = true, keepFocusOnEscape = true,
		onEscape = function() d:Hide() end })
	eb:SetPoint("TOPLEFT", 12, -34)
	d.eb = eb

	d.msg = GM.MakeFontString(d, GM.FONT, 9, "textDim")
	d.msg:SetPoint("TOPLEFT", eb, "BOTTOMLEFT", 2, -6)
	d.msg:SetWidth(456)
	d.msg:SetJustifyH("LEFT")

	local ok = W.Button(d, { w = 110, h = 22,
		size = 10, textColor = "contLowest", fill = "accent" })
	ok:SetPoint("BOTTOMRIGHT", -12, 10)
	d.ok = ok
	ok:SetAction(function()
		if d.mode == "export" then
			d.eb:HighlightText()
			d.eb:SetFocus()
			return
		end
		local good, err = ApplyImport(d.eb:GetText() or "")
		if good then
			d:Hide()
		else
			d.msg:SetText(GM.CC("err")
				.. (err or "import failed") .. "|r")
		end
	end)

	local cancel = W.Button(d, { w = 80, h = 22,
		size = 10, textColor = "text", fill = "contHigh" })
	cancel:SetPoint("BOTTOMRIGHT", ok, "BOTTOMLEFT", -8, 0)
	cancel.text:SetText("CANCEL")
	cancel:SetAction(function() d:Hide() end)
end

ShowProfDialog = function(mode)
	BuildProfDialog()
	local d = profD
	d.mode = mode
	if mode == "export" then
		d.title:SetText("EXPORT PROFILE")
		d.eb:SetText(ExportProfile())
		d.eb:HighlightText()
		d.ok.text:SetText("SELECT ALL")
		d.msg:SetText("Ctrl+C copies — share the whole string")
	else
		d.title:SetText("IMPORT PROFILE")
		d.eb:SetText("")
		d.ok.text:SetText("IMPORT")
		d.msg:SetText("paste a profile string, then IMPORT")
	end
	d:Show()
	d.eb:SetFocus()
end

ImportProfile = function(str)
	local raw = HexDec(str and str:gsub("%s", ""))
	if not raw or raw:sub(1, 1) ~= "{" or raw:find("[%(]") then
		return nil, "not a profile string"
	end
	local fn = loadstring("return " .. raw)
	if not fn then return nil, "corrupt data" end
	local ok, t = pcall(fn)
	if not ok or type(t) ~= "table" then return nil, "corrupt data" end
	for _, k in ipairs(PROFILE_KEYS) do
		if t[k] ~= nil then
			if type(t[k]) == "table" and type(GM.db[k]) == "table" then
				MergeInto(GM.db[k], t[k])
			else
				GM.db[k] = t[k]
			end
		end
	end
	return true
end

-- ============ window ============

-- friendly names for stored enum values (stored keys never change —
-- only the display). "none"→"off" is the tooltip-line sense; the
-- modifier control passes its own map ("none"→"always")
local ENUM_DISP = {
	withTrend = "with trend", noTrend = "price only", none = "off",
	full = "detailed", simple = "short",
}

local LABELS = {
	groupNameTooltip = "Group name",
	destroyTooltipFormat = "Destroy value",
	convertTooltipFormat = "Convert value",
	vendorBuyTooltip = "Vendor buy price",
	vendorSellTooltip = "Vendor sell price",
	inventoryTooltipFormat = "Inventory value",
	minBuyout = "Min buyout",
	marketValueRecent = "Recent market value",
	marketValue = "Market value",
	historical = "Historical price",
	altMinBuyout = "Alt-realm min buyout",
	altMarketValueRecent = "Alt-realm recent",
	altMarketValue = "Alt-realm market",
	altHistorical = "Alt-realm historical",
	regionMarketValue = "Region market value",
	regionHistorical = "Region historical",
	regionSale = "Region sale",
	regionSalePercent = "Region sale rate",
	regionSoldPerDay = "Region sold/day",
	band = "Price band",
	vsTSM = "vs TSM price",
	resetSignal = "Reset signal",
	liveBook = "Live book stats",
	purchase = "Purchase price",
	sale = "Sale price",
	saleRate = "Sale rate",
	expiredAuctions = "Expired auctions",
	cancelledAuctions = "Cancelled auctions",
	postQuantity = "Post quantity",
	operationPrices = "Operation prices",
	craftingCost = "Crafting cost",
	detailedMats = "Detailed mats",
	matPrice = "Material price",
	maxPrice = "Max shopping price",
	belowPrice = "Sniper threshold",
}
local function Label(d)
	-- registry is authoritative (tooltip-ux R1): the same label the
	-- tooltip row shows, so settings and tip can't drift apart
	if d.settingLabel then return d.settingLabel end
	if d.label then return d.label end
	if LABELS[d.key] then return LABELS[d.key] end
	local op = d.key:match("^operationTooltips%.(.+)$")
	if op then return "Ops: " .. op end
	local cs = d.key:match("^customPriceTooltips%.(.+)$")
	if cs then return "Source: " .. cs end
	return d.key
end

local function Build()
	if ui then return end
	ui = { rows = {}, genRows = {} }
	-- name must NOT collide with the GoblinMindSettings SavedVariable —
	-- SVs populate after file load and would overwrite the frame global,
	-- leaving UISpecialFrames pointing at a plain table (IsShown crash)
	local f = GM.Widgets.Window({
		name = "GoblinMindSettingsFrame", title = "SETTINGS",
		w = 748, h = 1124, x = -60, y = 10, tab = "settings",
	})
	ui.frame = f

	-- left rail tabs + right options host: every section panel is a
	-- leaf in the host's column root; a tab switch toggles leaf
	-- visibility — the same mechanism the reload banner uses, so the
	-- layout reflows itself
	local rail = W.Panel(f, { fill = "contLowest" })
	rail:SetPoint("TOPLEFT", 10, -34)
	rail:SetPoint("BOTTOMLEFT", 10, 10)
	rail:SetWidth(112)
	local host = CreateFrame("Frame", nil, f)
	host:SetPoint("TOPLEFT", 130, -34)
	host:SetPoint("BOTTOMRIGHT", -10, 10)

	ui.tabLeaves = {}
	ui.tabStates = {}
	function ui.SetTab(key)
		for _, l in ipairs(ui.tabLeaves) do
			local on = l.key == key
			l.leaf:SetVisible(on)
			l.frame:SetShown(on)
		end
		ui.tabs.set(key)
	end
	local regTabs = GM.Options and GM.Options.Tabs and GM.Options.Tabs() or {}
	local tabSpec = {
		{ "general", "GENERAL", 10 },
		{ "tooltips", "TOOLTIPS", 20 },
		{ "profile", "PROFILE", 30 },
		{ "ticker", "TICKER", 50 },
		{ "import", "IMPORT", 70 },
	}
	local seenTab = {}
	for _, t in ipairs(tabSpec) do seenTab[t[1]] = true end
	for _, t in ipairs(regTabs) do
		if not seenTab[t.key] then
			seenTab[t.key] = true
			tabSpec[#tabSpec + 1] = { t.key, t.label or strupper(t.key), t.order or 99 }
		end
	end
	sort(tabSpec, function(a, b) return a[3] < b[3] end)
	local railTabs = {}
	for i, t in ipairs(tabSpec) do railTabs[i] = { t[1], t[2] } end
	ui.tabs = W.VTabs(rail, railTabs, ui.SetTab)

	-- reload-required banner: appears when a flagged option changes
	local bar = W.Panel(f, { fill = "contHigh" })
	bar:SetSize(600, 24)
	local barEdge = bar:CreateTexture(nil, "ARTWORK")
	barEdge:SetPoint("TOPLEFT")
	barEdge:SetPoint("BOTTOMLEFT")
	barEdge:SetWidth(3)
	barEdge:SetColorTexture(GM.RGB("warn"))
	local barText = GM.MakeFontString(bar, GM.FONT, 10, "warn")
	barText:SetPoint("LEFT", 12, 0)
	barText:SetText("changes need a UI reload to fully apply")
	local rl = W.Button(bar, { w = 92, h = 18,
		size = 10, textColor = "contLowest", fill = "accent" })
	rl:SetPoint("RIGHT", -4, 0)
	rl.text:SetText("RELOAD UI")
	rl:SetAction(function() GM.ReloadUI() end)
	bar:Hide()
	ui.reloadBar = bar
	if S.needReload then bar:Show() end

	-- ===== GENERAL =====
	local gen = W.Panel(f, { w = 600, h = 232, title = "GENERAL" })
	ui.gen = gen
	-- every control on this page is registered by its owning feature
	-- file — see GM.Options (Model.lua). Settings renders the grid;
	-- owners own the get/set logic and whatever repaint a toggle
	-- needs, so a broken option reads at its own callsite.
	ui.genCtls = {}
	local ys = { 26, 26 }
	local opts = GM.Options.For("general")
	sort(opts, function(a, b)
		local oa, ob = a.order or 99, b.order or 99
		if oa ~= ob then return oa < ob end
		return (a._seq or 0) < (b._seq or 0)
	end)
	for _, d in ipairs(opts) do
		local col = (d.col == 2) and 2 or 1
		W.FieldLabel(gen, d.label,
			col == 2 and 320 or nil, ys[col], col == 2 and 170 or nil)
		local ctl
		if d.kind == "num" then
			ctl = EditBox(gen, d.w or 72)
			GM.Widgets.BindCommit(ctl, function(self)
				local v = tonumber(self:GetText())
				if v then d.set(v) end
				self:ClearFocus()
				S.Refresh()
			end)
		elseif d.kind == "cycle" then
			ctl = W.CycleButton(gen, Refresh, d.w or 76,
				d.get, d.set, d.domain, d.display)
		elseif d.kind == "dropdown" then
			-- domain -> searchable PopupMenu: cycle is blind past a
			-- handful of values, a menu shows the whole list and
			-- d.search filters it live
			ctl = W.Button(gen, { w = d.w or 92, h = 18,
				font = GM.FONT_MED, fill = "contHigh",
				textColor = "text" })
			function ctl.paint()
				ctl:SetControlText(d.display and d.display[d.get()]
					or tostring(d.get()))
			end
			ctl:SetAction(function()
				local entries = {}
				for _, v in ipairs(d.domain or {}) do
					local val = v
					entries[#entries + 1] = {
						label = d.display and d.display[v]
							or tostring(v),
						raw = true,
						checked = d.get() == val,
						cb = function()
							d.set(val)
							ctl.paint()
							S.Refresh()
						end,
					}
				end
				W.PopupMenu(ctl, entries,
					{ raw = true, search = d.search,
					  l10nExempt = d.l10nExempt })
			end)
			ctl.paint()
			if d.l10nExempt and GM.LangExemptTree then
				GM.LangExemptTree(ctl)
			end
		elseif d.kind == "action" then
			ctl = W.ActionBtn(gen, d.text or "run", d.w or 76, 18)
			ctl:SetAction(d.run)
		else
			ctl = W.BoolSegments(gen, Refresh, d.get, d.set)
		end
		ctl:SetPoint("TOPLEFT", col == 2 and 500 or 240,
			-ys[col] + (d.kind == "num" and 4 or 2))
		ui.genCtls[#ui.genCtls + 1] = { d = d, ctl = ctl }
		ys[col] = ys[col] + 24
	end
	ui.euiTheme = W.CheckButton(gen, {
		w = 18, h = 18,
		label = GM.L("Match EllesmereUI theme"),
		onClick = function(self)
			GM.Model.SetPref("ellesmereTheme", self:GetChecked() and true or false)
			if GM.EUI and GM.EUI.Apply then GM.EUI.Apply() end
			S.Refresh()
		end,
	})
	ui.euiTheme:SetPoint("BOTTOMLEFT", 12, 8)
	ui.euiTheme:SetShown(GM.EUI and GM.EUI.Detected() or false)

	ui.euiSync = W.ActionBtn(gen, "Match EllesmereUI to GoblinMind", 228, 20)
	ui.euiSync:SetPoint("BOTTOMRIGHT", -12, 7)
	ui.euiSync:SetAction(function()
		if GM.EUI and GM.EUI.SyncToEUI then GM.EUI.SyncToEUI() end
	end)
	ui.euiSync:SetShown(GM.EUI and GM.EUI.Enabled() or false)

	-- ===== TOOLTIP LINES =====
	local tt = W.Panel(f, { w = 600, h = 256, title = "TOOLTIP LINES" })
	ui.ttPanel = tt
	-- preset sits with the grid it presets; display is derived —
	-- any hand-toggled row reads "Custom"
	local dl = GM.MakeFontString(tt, GM.FONT, 9, "textDim")
	dl:SetPoint("TOPRIGHT", -96, -4)
	dl:SetText("Tooltip detail")
	ui.detail = W.CycleButton(tt, Refresh, 84,
		function() return GM.Tooltip.CurrentPreset() end,
		function(v) GM.Tooltip.ApplyPreset(v) end,
		{ "simple", "trader", "everything" },
		{ simple = "Simple", trader = "Trader",
		  everything = "Everything", custom = "Custom" })
	ui.detail:SetPoint("TOPRIGHT", -8, -2)
	-- clip host + sliding inner so extra rows scroll instead of
	-- spilling past the panel edge
	local ttScroll = CreateFrame("Frame", nil, tt)
	ttScroll:SetPoint("TOPLEFT", 4, -18)
	ttScroll:SetSize(592, 234)
	if ttScroll.SetClipsChildren then ttScroll:SetClipsChildren(true) end
	ui.ttScroll = ttScroll
	ui.ttInner = CreateFrame("Frame", nil, ttScroll)
	ui.ttInner:SetPoint("TOPLEFT")
	ui.ttInner:SetSize(592, 1000)
	ui.ttOff = 0
	ui.ttInnerH = 234
	local function Wheel(_, d)
		local clipH = ui.ttScroll:GetHeight()
		local maxOff = math.max(0, ui.ttInnerH - clipH)
		ui.ttOff = math.max(0, math.min(maxOff, ui.ttOff - d * 36))
		ui.ttInner:SetPoint("TOPLEFT", 0, ui.ttOff)
	end
	tt:EnableMouseWheel(true)
	tt:SetScript("OnMouseWheel", Wheel)
	ttScroll:EnableMouseWheel(true)
	ttScroll:SetScript("OnMouseWheel", Wheel)
	ui.ttHost = ui.ttInner

	-- ===== PROFILE =====
	local prof = W.Panel(f, { w = 600, h = 118, title = "PROFILE · EXPORT / IMPORT" })
	local expBtn = W.Button(prof, { w = 90, h = 22,
		size = 10, textColor = "contLowest", fill = "accent" })
	expBtn:SetPoint("TOPLEFT", 12, -24)
	expBtn.text:SetText("EXPORT")
	expBtn:SetAction(function()
		ShowProfDialog("export")
	end)
	local impBtn = W.Button(prof, { w = 90, h = 22,
		size = 10, textColor = "text", fill = "contHigh" })
	impBtn:SetPoint("TOPLEFT", expBtn, "BOTTOMLEFT", 0, -8)
	impBtn.text:SetText("IMPORT")
	ui.profMsg = GM.MakeFontString(prof, GM.FONT, 9, "textDim")
	ui.profMsg:SetPoint("TOPLEFT", impBtn, "TOPRIGHT", 10, -6)
	ui.profMsg:SetWidth(180)
	ui.profMsg:SetJustifyH("LEFT")
	impBtn:SetAction(function()
		ShowProfDialog("import")
	end)
	local hint = GM.MakeFontString(prof, GM.FONT, 9, "secondary")
	hint:SetPoint("BOTTOMLEFT", 12, 6)
	hint:SetText("export → opens the string · import → paste in the dialog")

	local bug = W.Button(prof, { w = 110, h = 22,
		size = 10, textColor = "accent", fill = "contHigh" })
	bug:SetPoint("BOTTOMRIGHT", -12, 6)
	bug.text:SetText("BUG REPORT")
	bug:SetAction(function()
		if GM.BugReport then GM.BugReport.Show() end
	end)

	-- ===== CUSTOM PRICE SOURCES =====
	-- GUI for what used to be slash-only (/goblin price set/unset):
	-- name + expression rows into GoblinMindPrices.customSources,
	-- validated through the real parser on add
	local src = W.Panel(f, { w = 600, h = 148, title = "CUSTOM PRICE SOURCES" })
	ui.srcName = EditBox(src, 110)
	ui.srcName:SetPoint("TOPLEFT", 12, -26)
	ui.srcExpr = EditBox(src, 300)
	ui.srcExpr:SetPoint("TOPLEFT", ui.srcName, "TOPRIGHT", 6, 0)
	local addBtn = W.Button(src, { w = 46, h = 20,
		size = 9, textColor = "accent", fill = "contHigh" })
	addBtn:SetPoint("TOPLEFT", ui.srcExpr, "TOPRIGHT", 6, 0)
	addBtn.text:SetText("ADD")
	ui.srcMsg = GM.MakeFontString(src, GM.FONT, 9, "textDim")
	ui.srcMsg:SetPoint("LEFT", addBtn, "RIGHT", 8, 0)
	ui.srcMsg:SetWidth(100)
	ui.srcMsg:SetJustifyH("LEFT")
	ui.srcMsg:SetWordWrap(false)
	W.Tooltip(addBtn, {
		show = function(btn)
			local msg = ui.srcMsg:GetText()
			if msg and msg ~= "" then GM.ui:HintShow(btn, msg) end
		end,
		hide = function() GM.ui:HintHide() end,
		hideOnHide = true,
	})
	local function AddSource()
		local name = strtrim(ui.srcName:GetText() or ""):lower()
		local expr = strtrim(ui.srcExpr:GetText() or "")
		if not name:match("^[%w]+$") then
			ui.srcMsg:SetText(GM.CC("warn") .. "name = letters/digits only|r")
			return
		end
		if expr == "" then
			ui.srcMsg:SetText(GM.CC("warn") .. "expression required|r")
			return
		end
		-- parse before storing: a syntax error lands here, not
		-- silently in every op field that later names it
		local _, err = GM.Pricing.Eval(expr, GM.PlanQueue.itemID)
		if err and err ~= "empty" then
			ui.srcMsg:SetText(GM.CC("err") .. tostring(err) .. "|r")
			return
		end
		GoblinMindPrices.customSources[name] = expr
		ui.srcName:SetText("")
		ui.srcExpr:SetText("")
		ui.srcMsg:SetText(GM.CC("pos") .. "saved|r")
		S.Refresh()
	end
	addBtn:SetAction(AddSource)
	GM.Widgets.BindCommit(ui.srcExpr, AddSource)
	-- pooled list rows — name · expression · DEL, sorted
	ui.srcRows = {}
	for i = 1, 5 do
		local row = W.TextRow(src, { w = 576, h = 18,
			act = { key = "del", w = 30, h = 14, size = 8,
				textColor = "err", text = "DEL", x = 0 },
			cols = {
				{ key = "n", left = 0, w = 110, align = "LEFT", font = GM.FONT_MED, color = "accent" },
				{ key = "e", left = 118, w = 398, align = "LEFT", size = 9 },
			} })
		row:SetPoint("TOPLEFT", 12, -52 - (i - 1) * 18)
		ui.srcRows[i] = row
	end
	local hint = GM.MakeFontString(src, GM.FONT, 9, "secondary")
	hint:SetPoint("BOTTOMLEFT", 12, 6)
	hint:SetText("usable in any op price field · builtins can't be "
		.. "shadowed · >5 manage via /goblin price set")

	-- ===== TICKER =====
	local tk = W.Panel(f, { w = 600, h = 680, title = "TICKER TAPE" })
	local function tkStore() return GM.Ticker.Opts() end
	W.FieldLabel(tk, "Width (px — blank = auto)", nil, 22)
	ui.tkW = EditBox(tk, 72)
	ui.tkW:SetPoint("TOPLEFT", 240, -20)
	GM.Widgets.BindCommit(ui.tkW, function(self)
		local v = tonumber(self:GetText())
		GM.Ticker.SetDims(v or 0, nil)
		self:ClearFocus()
		S.Refresh()
	end)
	W.FieldLabel(tk, "Height (px)", nil, 46)
	ui.tkH = EditBox(tk, 72)
	ui.tkH:SetPoint("TOPLEFT", 240, -44)
	GM.Widgets.BindCommit(ui.tkH, function(self)
		local v = tonumber(self:GetText())
		GM.Ticker.SetDims(nil, v or 0)
		self:ClearFocus()
		S.Refresh()
	end)
	W.FieldLabel(tk, "Font size (px)", nil, 70)
	ui.tkF = EditBox(tk, 72)
	ui.tkF:SetPoint("TOPLEFT", 240, -68)
	GM.Widgets.BindCommit(ui.tkF, function(self)
		local v = tonumber(self:GetText())
		GM.Ticker.SetFontSize(v or 0)
		self:ClearFocus()
		S.Refresh()
	end)
	W.FieldLabel(tk, "Locked (no drag)", 320, 22, 170)
	ui.tkLock = W.BoolSegments(tk, Refresh,
		function() return tkStore().locked end,
		function(v) tkStore().locked = v end)
	ui.tkLock:SetPoint("TOPLEFT", 500, -20)
	W.FieldLabel(tk, "Click-through", 320, 46, 170)
	ui.tkClick = W.BoolSegments(tk, Refresh,
		function() return tkStore().click end,
		function(v)
			tkStore().click = v
			GM.Ticker.Apply()
		end)
	ui.tkClick:SetPoint("TOPLEFT", 500, -44)
	W.FieldLabel(tk, "Show ticker", 320, 70, 170)
	ui.tkOn = W.BoolSegments(tk, Refresh,
		function() return tkStore().on and true or false end,
		function(v)
			tkStore().on = v
			GM.Ticker.Apply()
		end)
	ui.tkOn:SetPoint("TOPLEFT", 500, -68)
	W.FieldLabel(tk, "Dim idle %", nil, 94)
	ui.tkDimA = EditBox(tk, 60)
	ui.tkDimA:SetPoint("TOPLEFT", 240, -92)
	GM.Widgets.BindCommit(ui.tkDimA, function(self)
		local v = tonumber(self:GetText())
		if v then
			tkStore().alpha = max(0, min(100, floor(v)))
			GM.Ticker.Apply()
		end
		self:ClearFocus()
		S.Refresh()
	end)
	W.FieldLabel(tk, "Dim hover %", nil, 118)
	ui.tkDimH = EditBox(tk, 60)
	ui.tkDimH:SetPoint("TOPLEFT", 240, -116)
	GM.Widgets.BindCommit(ui.tkDimH, function(self)
		local v = tonumber(self:GetText())
		if v then
			tkStore().hover = max(0, min(100, floor(v)))
			GM.Ticker.Apply()
		end
		self:ClearFocus()
		S.Refresh()
	end)

	-- tape item manager: drop-add slot plus a removable row per
	-- taped item — the window-side surface for /goblin ticker add/del
	local itemsLbl = GM.MakeFontString(tk, GM.FONT, 10, "textDim")
	itemsLbl:SetPoint("TOPLEFT", 12, -148)
	itemsLbl:SetText("TAPE ITEMS — drop one on the slot, x removes")
	ui.tkSlot = W.ItemSlot(tk, { w = 300, h = 24, hint = "drop item here",
		onItem = function(id) GM.Ticker.Add(id) S.Refresh() end })
	ui.tkSlot:SetPoint("TOPLEFT", 12, -168)
	ui.tkItemRows = {}
	for i = 1, 24 do
		local r = W.TextRow(tk, { w = 576, h = 20,
			icon = { size = 14 },
			cols = { { key = "name", left = 26, w = 530, align = "LEFT", wrap = true } } })
		r:SetPoint("TOPLEFT", 12, -198 - (i - 1) * 20)
		W.Zebra(r, i)
		local x = W.XBtn(r, 14)
		x:SetPoint("RIGHT", -4, 0)
		x:SetAction(function()
			if r.id then GM.Ticker.Del(r.id) end
			S.Refresh()
		end)
		ui.tkItemRows[i] = r
	end

	-- ===== IMPORT FROM OTHER ADDONS =====
	local imp = W.Panel(f, { w = 600, h = 60, title = "IMPORT FROM OTHER ADDONS" })
	ui.impScan = W.Button(imp, { w = 110, h = 22, size = 10, fill = "accent",
		textColor = "contLowest", label = "OPEN IMPORTER", raw = true,
		onClick = function() if GM.Import then GM.Import.Show() end end })
	ui.impScan:SetPoint("TOPLEFT", 12, -24)
	ui.impCount = GM.MakeFontString(imp, GM.FONT, 9, "textDim")
	ui.impCount:SetPoint("TOPLEFT", ui.impScan, "TOPRIGHT", 10, -6)
	ui.impCount:SetWidth(300)
	ui.impCount:SetJustifyH("LEFT")
	local hint = GM.MakeFontString(imp, GM.FONT, 9, "secondary")
	hint:SetPoint("BOTTOMLEFT", 12, 6)
	hint:SetText("TSM groups/ops/searches · GatherLite nodes "
		.. "· merges into your setup, never deletes")

	-- ============ layout wiring ============
	-- the host is a vertical stack of titled panels — one managed
	-- Column owns their slots; the reload banner is a toggleable
	-- node, each panel carries a tab tag for rail visibility, and
	-- the tooltip panel fills whatever height remains
	local u = GM.ui
	local root = u:AttachRoot(host, {
		direction = "column", gap = 6,
	})
	ui.barLeaf = root:Add(u:Adopt(bar, { width = 600, height = 24 }),
		{ height = 24 })
	ui.barLeaf:SetVisible(S.needReload and true or false)
	-- one leaf per tab absorbs the whole host so every tab's panel
	-- runs top to bottom; the rest keep their natural height
	local function StackPanel(p, h, tab, fill)
		local leaf = root:Add(u:Adopt(p, { width = 600, height = h }),
			fill and { height = "fill", minHeight = h } or { height = h })
		tinsert(ui.tabLeaves, { key = tab, leaf = leaf, frame = p })
	end
	StackPanel(gen, 232, "general", true)
	tinsert(ui.tabLeaves, { key = "tooltips",
		leaf = root:Add(u:Adopt(tt, { width = 600, height = 256 }),
			{ height = "fill", minHeight = 256 }), frame = tt })
	StackPanel(prof, 118, "profile")
	StackPanel(src, 148, "profile", true)
	StackPanel(tk, 680, "ticker", true)
	StackPanel(imp, 60, "import", true)
	for _, t in ipairs(regTabs) do
		if type(t.build) == "function" then
			local key = t.key
			ui.tabStates[key] = t.build(f, {
				Refresh = Refresh,
				StackPanel = function(p, h, fill)
					StackPanel(p, h, key, fill)
				end,
			})
		end
	end
	ui.SetTab("general")
	-- the tooltip panel's height is layout-owned now — keep the clip
	-- viewport tracking it (Relayout used to resize it by hand)
	tt:HookScript("OnSizeChanged", function(_, _, th)
		ttScroll:SetHeight(math.max(40, th - 22))
	end)

	S.Relayout()
end

-- tooltip-line control rows are built once from the registry —
-- deduped entries in REGISTRY order with visible group headings
-- (R7): sorting alphabetically scattered related rows across
-- columns. Single column because headings can't span two.
local function BuildTooltipRows()
	if ui.ttRows then return end
	ui.ttRows = {}
	local opts = GM.Tooltip.OptionEntries()
	local rowH, y = 18, -24
	local lastHead
	for _, d in ipairs(opts) do
		if not d.hidden then
			if d.heading ~= lastHead then
				lastHead = d.heading
				if y < -24 then y = y - 6 end -- air above later groups
				local h = GM.MakeFontString(ui.ttHost,
					GM.FONT_BOLD, 9, "accent")
				h:SetPoint("TOPLEFT", 12, y)
				h:SetText(strupper(d.heading or ""))
				y = y - 16
			end
			local fs = GM.MakeFontString(ui.ttHost, GM.FONT, 9, "text")
			fs:SetPoint("TOPLEFT", 24, y)
			fs:SetWidth(440)
			fs:SetJustifyH("LEFT")
			fs:SetText(Label(d))
			-- invisible hover surface over the label — the ONLY place
			-- the entry's gloss can live (F10): GameTooltip on hover
			local hov = W.RowButton(ui.ttHost, { w = 468, h = rowH,
				onEnter = function(self)
					if d.gloss then W.HintShow(self, { Label(d), d.gloss }) end
				end, onLeave = W.HintHide })
			hov:SetPoint("TOPLEFT", 20, y + 4)
			local ctl
			if d.kind == "bool" then
				ctl = W.BoolSegments(ui.ttHost, Refresh, d.get, d.set)
			else
				ctl = W.CycleButton(ui.ttHost, Refresh, 84, d.get, d.set,
					d.domain, ENUM_DISP)
			end
			ctl:SetPoint("TOPLEFT", 496, y)
			tinsert(ui.ttRows, { d = d, ctl = ctl })
			y = y - rowH
		end
	end
	ui.ttInnerH = math.max(234, -y + 10)
end

-- view-model for the registry's Data() pass — prefs (facade),
-- ticker opts, the custom-source SV rows, the import scan. The
-- ticker/import reads are gated on their widgets existing —
-- Detect() is cheap but not free
local function Data()
	local names, cs = {}, nil
	if ui.srcRows then
		cs = GoblinMindPrices and GoblinMindPrices.customSources
		for n in pairs(cs or {}) do names[#names + 1] = n end
		sort(names)
	end
	local impItems, impPending = 0, 0
	if ui.impCount and GM.Import then
		local items = GM.Import.Detect()
		impItems = #items
		for _, it in ipairs(items) do
			if not it.done then impPending = impPending + 1 end
		end
	end
	local tuning = {}
	for _, def in ipairs(GM.Options.For("tuning")) do
		tuning[def.key] = GM.Options.TuningValue(def.key)
	end
	return {
		tk = ui.tkW and GM.Ticker.Opts(),
		srcNames = names, srcCs = cs,
		impItems = impItems, impPending = impPending,
		tuning = tuning,
	}
end

function S.Refresh(vm)
	if not ui then return end
	vm = vm or Data()
	-- registry-owned controls repaint through their descriptor —
	-- num rows SetText their display value, segments/cycles paint()
	for _, r in ipairs(ui.genCtls or {}) do
		if r.d.kind == "num" then
			r.ctl:SetText(tostring(r.d.get()))
		elseif r.ctl.paint then
			r.ctl.paint()
		end
	end
	if ui.euiTheme then
		local detected = GM.EUI and GM.EUI.Detected() or false
		ui.euiTheme:SetShown(detected)
		if detected then
			ui.euiTheme:SetChecked(GM.Model.Pref("ellesmereTheme") ~= false)
		end
	end
	if ui.euiSync then
		ui.euiSync:SetShown(GM.EUI and GM.EUI.Enabled() or false)
	end
	if ui.detail then ui.detail.paint() end
	if ui.tkW then
		local st = vm.tk
		ui.tkW:SetText(tostring(st.w or GM.Ticker.DEF_W))
		ui.tkH:SetText(tostring(st.h or GM.Ticker.DEF_H))
		ui.tkF:SetText(tostring(st.fs or GM.Ticker.DEF_FS))
		ui.tkLock.paint()
		ui.tkClick.paint()
		ui.tkOn.paint()
		ui.tkDimA:SetText(tostring(st.alpha or 70))
		ui.tkDimH:SetText(tostring(st.hover or 100))
		for i, r in ipairs(ui.tkItemRows or {}) do
			local id = st.items and st.items[i]
			if id then
				r:Show()
				r.id = id
				local icon = GM.ItemIcon and GM.ItemIcon(id)
				if icon then r.icon:SetTexture(icon) r.icon:Show()
				else r.icon:Hide() end
				r.name:SetText(GM.ItemNameOr(id))
			else
				r:Hide()
				r.id = nil
			end
		end
	end
	for _, r in ipairs(ui.ttRows or {}) do
		if r.ctl.paint then r.ctl.paint() end
	end
	for _, t in ipairs(GM.Options and GM.Options.Tabs and GM.Options.Tabs() or {}) do
		if type(t.refresh) == "function" then
			t.refresh(ui.tabStates and ui.tabStates[t.key], vm)
		end
	end
	-- custom price source rows
	if ui.srcRows then
		local names = vm.srcNames
		local cs = vm.srcCs
		for i, row in ipairs(ui.srcRows) do
			local n = names[i]
			if n then
				row:Show()
				row.n:SetText(n)
				row.e:SetText(cs[n])
				local key = n
				row.del:SetAction(function()
					GoblinMindPrices.customSources[key] = nil
					S.Refresh()
				end)
			else
				row:Hide()
			end
		end
	end
	-- addon-import detection count — cheap scan, same Detect() the
	-- importer window runs so the numbers always agree
	if ui.impCount and GM.Import then
		ui.impCount:SetText(vm.impItems == 0
			and "no compatible addon data found"
			or format("%d importable item%s (%d pending)",
				vm.impItems, vm.impItems == 1 and "" or "s",
				vm.impPending))
	end
end

function S.Show()
	Build()
	BuildTooltipRows()
	-- tooltips is the deepest tab — fit the window to its natural
	-- height; each tab's fill leaf stretches into the same space
	ui.frame:SetHeight(math.max(420,
		math.min(ui.ttInnerH + 96, 940)))
	S.Refresh()
	ui.frame:Show()
end

function S.Hide()
	if ui and ui.frame then ui.frame:Hide() end
end

function S.Toggle()
	Build()
	if ui.frame:IsShown() then ui.frame:Hide() else S.Show() end
end

GM.Module.Register({
	id = "settings", label = "SETTINGS", short = "SET", order = 110,
	hint = "Adjust GoblinMind preferences.",
	view = {
		Show = S.Show, Hide = S.Hide, Toggle = S.Toggle,
		Data = Data,
		Refresh = S.Refresh,
		IsShown = function() return ui and ui.frame and ui.frame:IsShown() end,
	},
	commands = {
		{ { "sett", "options" }, function() GM.View.Toggle("settings") end, true },
	},
})
