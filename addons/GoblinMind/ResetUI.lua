local _, GM = ...

-- Reset panel (/goblin reset). Qualified opportunities above, tracked
-- positions below. Every button emits a plan into the planner; the
-- clicks that spend happen there, one step at a time.

GM.ResetUI = {}
local RU = GM.ResetUI
local ui
local W = GM.Widgets
local Btn, Tip = W.Btn, W.Tip
local MAX_ROWS = 6
local ROW_H = 22
local floor = math.floor

local function Money(c) return c and GM.Money(floor(c)) or "-" end
local function Name(id)
	return GM.Model.ItemName(id) or ("item " .. tostring(id))
end

local function Data()
	local vm = GM.Model.Resets()
	vm.stale = GM.Model.Pref("resetStaleDays")
	vm.defend = GM.Model.Pref("resetDefendPct")
	return vm
end

local function Report(ok, err)
	if not ok and err then GM.Print(GM.CC("warn") .. err .. "|r") end
	RU.Refresh()
end

local function Row(parent, i, y0)
	local row = CreateFrame("Frame", nil, parent)
	row:SetSize(556, ROW_H)
	row:SetPoint("TOPLEFT", 2, y0 - (i - 1) * ROW_H)
	row.name = GM.MakeFontString(row, GM.FONT, 11, "text")
	row.name:SetPoint("LEFT", 8, 0)
	row.name:SetWidth(150)
	row.name:SetWordWrap(false)
	row.math = GM.MakeFontString(row, GM.FONT, 11, "textDim")
	row.math:SetPoint("LEFT", 162, 0)
	row.math:SetWidth(270)
	row.math:SetWordWrap(false)
	row.a = Btn(row, 56, "", function() end)
	row.a:SetPoint("RIGHT", -64, 0)
	row.b = Btn(row, 56, "", function() end)
	row.b:SetPoint("RIGHT", -4, 0)
	return row
end

local function Header(parent, y, text)
	local fs = GM.MakeFontString(parent, GM.FONT, 11, "accent")
	fs:SetPoint("TOPLEFT", 10, y)
	fs:SetText(text)
	return fs
end

local function PrefBox(parent, x, label, key, scale, lo)
	local fs = GM.MakeFontString(parent, GM.FONT, 10, "textDim")
	fs:SetPoint("BOTTOMLEFT", x, 12)
	fs:SetText(GM.L(label))
	local eb = W.EditBox(parent, 40)
	eb:SetPoint("LEFT", fs, "RIGHT", 6, 0)
	eb:SetScript("OnEnterPressed", function(self)
		local v = tonumber(self:GetText())
		if v then GM.Model.SetPref(key, math.max(lo, v / scale)) end
		self:ClearFocus()
		RU.Refresh()
	end)
	return eb
end

local function Build()
	if ui then return end
	ui = {}
	local f = W.Window({ name = "GoblinMindReset", title = "RESETS",
		w = 560, h = 2 * MAX_ROWS * ROW_H + 132, x = -200 })
	ui.frame = f
	Tip(f.closeBtn, "close")
	ui.oppHead = Header(f, -30, GM.L("RESET OPPORTUNITIES"))
	ui.room = GM.MakeFontString(f, GM.FONT, 10, "textDim")
	ui.room:SetPoint("TOPRIGHT", -12, -32)
	ui.opp, ui.pos = {}, {}
	local posY = -50 - MAX_ROWS * ROW_H - 10
	for i = 1, MAX_ROWS do ui.opp[i] = Row(f, i, -48) end
	ui.posHead = Header(f, posY, GM.L("TRACKED RESETS"))
	for i = 1, MAX_ROWS do ui.pos[i] = Row(f, i, posY - 18) end
	ui.emptyOpp = GM.MakeFontString(f, GM.FONT, 11, "textDim")
	ui.emptyOpp:SetPoint("TOPLEFT", 18, -52)
	ui.emptyOpp:SetText(GM.L("none qualified — scans fill this in"))
	ui.emptyPos = GM.MakeFontString(f, GM.FONT, 11, "textDim")
	ui.emptyPos:SetPoint("TOPLEFT", 18, posY - 22)
	ui.emptyPos:SetText(GM.L("no resets tracked"))
	ui.stale = PrefBox(f, 12, "stale after (days)", "resetStaleDays", 1, 1)
	ui.defend = PrefBox(f, 200, "defend under (%)", "resetDefendPct", 100, 0)
	f:SetScript("OnShow", function() RU.Refresh() end)
end

local function PaintOpp(row, o)
	row.name:SetText(GM.QHex and ((GM.QHex(o.itemID) or "") .. Name(o.itemID) .. "|r")
		or Name(o.itemID))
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
		or p.stale and (GM.CC("err") .. GM.L("stale") .. "|r")
		or p.unwind and GM.L("unwinding") or ""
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

function RU.Refresh(vm)
	if not (ui and ui.frame:IsShown()) then return end
	vm = vm or Data()
	ui.room:SetText(format(GM.L("headroom %s · at risk %s"),
		Money(vm.headroom), Money(vm.exposure)))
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

function RU.IsShown() return ui and ui.frame:IsShown() end
function RU.Show() Build() ui.frame:Show() RU.Refresh() end
function RU.Hide() if ui then ui.frame:Hide() end end
function RU.Toggle()
	Build()
	if ui.frame:IsShown() then ui.frame:Hide() else RU.Show() end
end

-- repaint when async item names land — opp rows snapshot before the
-- cache warms, so they need a refresh on GET_ITEM_INFO_RECEIVED
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if ui and ui.frame:IsShown() then RU.Refresh() end
	end)
end

GM.View.Register("reset", { class = "peer",
	Show = RU.Show, Hide = RU.Hide, Toggle = RU.Toggle,
	Data = Data, Refresh = RU.Refresh, IsShown = RU.IsShown,
	events = { "PLAYER_MONEY", "BAG_UPDATE" }, evDelay = 0.5 })

GM.Cmd("reset", function() GM.View.Toggle("reset") end,
	{ help = "reset planner: qualified opportunities + tracked positions" })
