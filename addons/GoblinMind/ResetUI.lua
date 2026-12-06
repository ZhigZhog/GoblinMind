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
local floor = math.floor

-- section height AHUI reserves in its layout
RU.HEIGHT = 2 * (HEAD_H + MAX_ROWS * ROW_H) + 12

local function Money(c) return c and GM.Money(floor(c)) or "-" end
local function Name(id)
	return GM.Model.ItemName(id) or ("item " .. tostring(id))
end

function RU.Data()
	local vm = GM.Model.Resets()
	vm.stale = GM.Model.Pref("resetStaleDays")
	vm.defend = GM.Model.Pref("resetDefendPct")
	return vm
end

-- a plan landing reshapes the AH window too: the consumed opportunity
-- row, the position, and the market page the planner opens on
local function Report(ok, err)
	if not ok and err then GM.Print(GM.CC("warn") .. err .. "|r") end
	GM.View.Refresh("ah")
end

local function Row(parent, i, y0)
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
	row.a = Btn(row, 56, "", function() end)
	row.a:SetSize(56, 16)
	row.a:SetPoint("RIGHT", -66, 0)
	row.b = Btn(row, 56, "", function() end)
	row.b:SetSize(56, 16)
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
	f:SetHeight(RU.HEIGHT)
	ui.frame = f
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
		ui.opp[i] = Row(f, i, -6 - HEAD_H)
		ui.pos[i] = Row(f, i, posY - HEAD_H)
	end
	ui.emptyOpp = Empty(f, -6 - HEAD_H - 4,
		GM.L("none qualified — scans fill this in"))
	ui.emptyPos = Empty(f, posY - HEAD_H - 4, GM.L("no resets tracked"))
	return f
end

local function PaintOpp(row, o)
	row.name:SetText((GM.QHex and GM.QHex(o.itemID) or "") .. Name(o.itemID) .. "|r")
	row.math:SetText(format("%d @ %s = %s  →  %s  ·  %+.0f%%  ·  +%s",
		o.qty, Money(o.avg), Money(o.cost), Money(o.target),
		o.margin * 100, Money(o.profit)))
	row.a.text:SetText(GM.L("PLAN"))
	row.a:SetScript("OnClick", function() Report(GM.Reset.Emit(o.itemID)) end)
	row.a:Show()
	row.b:Hide()
end

local function PaintPos(row, p)
	local flag = p.threat and (GM.CC("warn") .. GM.L("undercut") .. "|r")
		or p.stale and (GM.CC("err") .. GM.L("stale") .. "|r") or ""
	row.name:SetText(Name(p.itemID))
	local unit = (p.basis or 0) > 0 and p.basis or p.avg
	local m = unit and unit > 0 and (p.target - unit) / unit or 0
	row.math:SetText(format("%d/%d/%d  ·  %s → %s  ·  %+.0f%%  ·  risk %s  %s",
		p.bought or 0, p.posted or 0, p.sold or 0, Money(p.basis),
		Money(p.target), m * 100, Money(p.exposure), flag))
	row.a.text:SetText(GM.L("DEFEND"))
	row.a:SetScript("OnClick", function() Report(GM.Reset.Defend(p.itemID)) end)
	row.a:SetShown(p.threat ~= nil)
	row.b.text:SetText(GM.L("ABORT"))
	row.b:SetScript("OnClick", function() Report(GM.Reset.Abort(p.itemID)) end)
	row.b:Show()
end

-- a list longer than the rows says how many sit below the fold
local function Count(head, label, n)
	head:SetText(n > MAX_ROWS and format("%s · %d", label, n) or label)
end

function RU.Refresh(vm)
	if not (ui and ui.frame:IsVisible()) then return end
	vm = vm or RU.Data()
	ui.room:SetText(format(GM.L("headroom %s · at risk %s"),
		Money(vm.headroom), Money(vm.exposure)))
	Count(ui.oppHead, GM.L("RESET OPPORTUNITIES"), #vm.opps)
	Count(ui.posHead, GM.L("TRACKED RESETS"), #vm.positions)
	for i, row in ipairs(ui.opp) do
		local o = vm.opps[i]
		if o then PaintOpp(row, o) row:Show() else row:Hide() end
	end
	for i, row in ipairs(ui.pos) do
		local p = vm.positions[i]
		if p then PaintPos(row, p) row:Show() else row:Hide() end
	end
	ui.emptyOpp:SetShown(#vm.opps == 0)
	ui.emptyPos:SetShown(#vm.positions == 0)
	if not ui.stale:HasFocus() then ui.stale:SetText(tostring(vm.stale or "")) end
	if not ui.defend:HasFocus() then
		ui.defend:SetText(tostring(floor((vm.defend or 0) * 100 + 0.5)))
	end
end

-- the section lives in the AH window: bring that window up
function RU.Open()
	if not (GM.AH and GM.AH.open) then
		GM.Print(GM.CC("warn") .. GM.L("open the auction house — resets dock at the bottom of its window") .. "|r")
		return
	end
	GM.AHUI.ShowSession()
end

-- repaint when async item names land — opp rows snapshot before the
-- cache warms, so they need a refresh on GET_ITEM_INFO_RECEIVED
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function() RU.Refresh() end)
end

GM.Cmd("reset", function() RU.Open() end,
	{ help = "reset planner: opens the AH window's reset section" })
