local _, GM = ...

-- Reset section (/goblin reset), docked at the bottom of the AH window.
-- Qualified opportunities above, tracked positions below. Every button
-- emits a plan into the planner; the clicks that spend happen there,
-- one step at a time. AHUI builds the frame into its layout and paints
-- it from its own Refresh — the section has no lifecycle of its own.

GM.ResetUI = {}
local RU = GM.ResetUI
local ui
local W = GM.Widgets
local Btn = W.Btn
local MAX_ROWS = 3
local ROW_H = 20
local HEAD_H = 18
local SUMMARY_H = 24
local floor = math.floor

-- section height AHUI reserves in its layout
RU.HEIGHT = 2 * (HEAD_H + MAX_ROWS * ROW_H) + 12

local function Money(c) return c and GM.Money(floor(c)) or "-" end
local function Names(rows, colored)
	local names = {}
	for i = 1, math.min(MAX_ROWS, #rows) do
		local id = rows[i].itemID
		local hex = colored and GM.QHex and GM.QHex(id)
		local name = GM.Ctx(id).name or ("item " .. tostring(id))
		names[i] = colored and ((hex or "") .. name .. "|r") or name
	end
	return names
end

function RU.Data()
	local vm = GM.Model.Resets()
	vm.hasActions = #vm.opps > 0 or #vm.positions > 0
	vm.expanded = vm.hasActions or GM.Model.Pref("resetDockExpanded")
	vm.stale = GM.Model.Pref("resetStaleDays")
	vm.defend = GM.Model.Pref("resetDefendPct")
	if ui and ui.frame:IsVisible() then
		vm.oppNames = Names(vm.opps, true)
		vm.posNames = Names(vm.positions)
	end
	return vm
end

-- a plan landing reshapes the AH window too: the consumed opportunity
-- row, the position, and the market page the planner opens on
local function Report(ok, err)
	if not ok and err then GM.Print(GM.CC("warn") .. err .. "|r") end
	GM.View.Refresh("ah")
end

local function Row(parent, i, y0, opportunity)
	local row = CreateFrame("Frame", nil, parent)
	row:SetHeight(ROW_H)
	row:SetPoint("TOPLEFT", 0, y0 - (i - 1) * ROW_H)
	row:SetPoint("TOPRIGHT", 0, y0 - (i - 1) * ROW_H)
	row.name = GM.MakeFontString(row, GM.FONT, 10, "text")
	row.name:SetPoint("LEFT", 8, 0)
	row.name:SetWidth(200)
	row.name:SetJustifyH("LEFT")
	row.name:SetWordWrap(false)
	row.math = GM.MakeFontString(row, GM.FONT, 10, "textDim")
	row.math:SetPoint("LEFT", 216, 0)
	row.math:SetPoint("RIGHT", -128, 0)
	row.math:SetJustifyH("LEFT")
	row.math:SetWordWrap(false)
	row.a = W.Button(row, { w = 56, h = 16, fill = "contHigh",
		hoverFill = "contHighest", hoverColor = "text", textWidth = 48, wrap = false,
		clickPulse = opportunity })
	row.a:SetPoint("RIGHT", -66, 0)
	row.b = W.Button(row, { w = 56, h = 16, fill = "contHigh",
		hoverFill = "contHighest", hoverColor = "text", textWidth = 48, wrap = false })
	row.b:SetPoint("RIGHT", -6, 0)
	return row
end

local function Header(parent, y, text)
	local fs = GM.MakeFontString(parent, GM.FONT_BOLD, 9, "secondary")
	fs:SetPoint("TOPLEFT", 8, y)
	fs:SetText(text)
	return fs
end

local function Empty(parent, y, text)
	local fs = GM.MakeFontString(parent, GM.FONT, 10, "textDim")
	fs:SetPoint("TOPLEFT", 16, y)
	fs:SetText(text)
	return fs
end

-- pref box on a header line, right-aligned: label then edit box
local function PrefBox(parent, right, y, label, key, scale, lo)
	local eb = W.EditBox(parent, 36)
	eb:SetPoint("TOPRIGHT", right, y + 2)
	local fs = GM.MakeFontString(parent, GM.FONT, 9, "textDim")
	fs:SetPoint("RIGHT", eb, "LEFT", -6, 0)
	fs:SetText(label)
	eb:SetScript("OnEnterPressed", function(self)
		local v = tonumber(self:GetText())
		if v then GM.Model.SetPref(key, math.max(lo, v / scale)) end
		self:ClearFocus()
		GM.View.Refresh("ah")
	end)
	return eb
end

-- AHUI calls this once inside its Build and adopts the frame
function RU.Build(parent)
	if ui then return ui.frame end
	ui = {}
	local f = CreateFrame("Frame", nil, parent)
	GM.Panel(f, "contLowest")
	f:SetHeight(SUMMARY_H)
	ui.frame = f
	ui.summary = GM.MakeFontString(f, GM.FONT, 10, "textDim")
	ui.summary:SetPoint("TOPLEFT", 8, -6)
	ui.summary:SetText(GM.L("Reset planner · nothing to act on"))
	ui.toggle = Btn(f, 76, "EXPAND", function()
		GM.Model.SetPref("resetDockExpanded", not GM.Model.Pref("resetDockExpanded"))
		GM.View.Refresh("ah")
	end)
	ui.toggle:SetSize(76, 16)
	ui.toggle:SetPoint("TOPRIGHT", -4, -4)
	f = W.Panel(f, { fill = false, animate = true })
	f:SetAllPoints()
	f:Hide()
	ui.details = f
	local posY = -6 - HEAD_H - MAX_ROWS * ROW_H
	ui.oppHead = Header(f, -6, GM.L("RESET OPPORTUNITIES"))
	ui.room = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.room:SetPoint("TOPRIGHT", -8, -6)
	ui.posHead = Header(f, posY, GM.L("TRACKED RESETS"))
	ui.defend = PrefBox(f, -8, posY, GM.L("defend under (%)"),
		"resetDefendPct", 100, 0)
	ui.stale = PrefBox(f, -150, posY, GM.L("stale after (days)"),
		"resetStaleDays", 1, 1)
	ui.opp, ui.pos = {}, {}
	for i = 1, MAX_ROWS do
		ui.opp[i] = Row(f, i, -6 - HEAD_H, true)
		ui.pos[i] = Row(f, i, posY - HEAD_H)
	end
	ui.emptyOpp = Empty(f, -6 - HEAD_H - 4,
		GM.L("none qualified — scans fill this in"))
	ui.emptyPos = Empty(f, posY - HEAD_H - 4, GM.L("no resets tracked"))
	return ui.frame
end

local function PaintOpp(row, o, name)
	row.name:SetText(name)
	row.math:SetText(format("%d @ %s = %s  →  %s  ·  %+.0f%%  ·  +%s",
		o.qty, Money(o.avg), Money(o.cost), Money(o.target),
		o.margin * 100, Money(o.profit)))
	row.a.text:SetText(GM.L("PLAN"))
	row.a:SetAction(function() Report(GM.Reset.Emit(o.itemID)) end)
	row.a:Show()
	row.b:Hide()
end

local function PaintPos(row, p, name)
	local flag = p.threat and (GM.CC("warn") .. GM.L("undercut") .. "|r")
		or p.stale and (GM.CC("err") .. GM.L("stale") .. "|r") or ""
	row.name:SetText(name)
	local unit = (p.basis or 0) > 0 and p.basis or p.avg
	local m = unit and unit > 0 and (p.target - unit) / unit or 0
	row.math:SetText(format("%d/%d/%d  ·  %s → %s  ·  %+.0f%%  ·  risk %s  %s",
		p.bought or 0, p.posted or 0, p.sold or 0, Money(p.basis),
		Money(p.target), m * 100, Money(p.exposure), flag))
	row.a.text:SetText(GM.L("DEFEND"))
	row.a:SetAction(function() Report(GM.Reset.Defend(p.itemID)) end)
	row.a:SetShown(p.threat ~= nil)
	W.NewAppearance(row.a, p.threat ~= nil and p.itemID or nil)
	row.b.text:SetText(GM.L("ABORT"))
	row.b:SetAction(function() Report(GM.Reset.Abort(p.itemID)) end)
	row.b:Show()
end

-- a list longer than the rows says how many sit below the fold
local function Count(head, label, n)
	head:SetText(n > MAX_ROWS and format("%s · %d", label, n) or label)
end

function RU.Refresh(vm)
	if not (ui and ui.frame:IsVisible()) then return end
	vm = vm or RU.Data()
	ui.summary:SetShown(not vm.expanded)
	W.SetPanelShown(ui.details, vm.expanded)
	ui.toggle:SetShown(not vm.hasActions)
	ui.toggle.text:SetText(vm.expanded and GM.L("COLLAPSE") or GM.L("EXPAND"))
	if not vm.expanded then return SUMMARY_H end

	ui.room:ClearAllPoints()
	ui.room:SetPoint("TOPRIGHT", vm.hasActions and -8 or -88, -6)
	ui.room:SetText(format(GM.L("headroom %s · at risk %s"),
		Money(vm.headroom), Money(vm.exposure)))
	Count(ui.oppHead, GM.L("RESET OPPORTUNITIES"), #vm.opps)
	Count(ui.posHead, GM.L("TRACKED RESETS"), #vm.positions)
	for i, row in ipairs(ui.opp) do
		local o = vm.opps[i]
		if o then PaintOpp(row, o, vm.oppNames[i]) row:Show() else row:Hide() end
	end
	for i, row in ipairs(ui.pos) do
		local p = vm.positions[i]
		if p then
			row:Show()
			PaintPos(row, p, vm.posNames[i])
		else
			W.NewAppearance(row.a, nil)
			row:Hide()
		end
	end
	ui.emptyOpp:SetShown(#vm.opps == 0)
	ui.emptyPos:SetShown(#vm.positions == 0)
	if not ui.stale:HasFocus() then ui.stale:SetText(tostring(vm.stale or "")) end
	if not ui.defend:HasFocus() then
		ui.defend:SetText(tostring(floor((vm.defend or 0) * 100 + 0.5)))
	end
	return RU.HEIGHT
end
