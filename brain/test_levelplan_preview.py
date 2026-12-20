#!/usr/bin/env python
"""Drive the crafting window's Level Plan buttons under Lua 5.1 and LuaJIT."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21
from sim.goblinui import load_goblinui


ROOT = Path(__file__).resolve().parents[1]
FRAMES = r'''
local function noop() end
local methods = {}
function methods:SetSize(w, h) self.w, self.h = w, h end
function methods:SetWidth(w) self.w = w end
function methods:SetHeight(h) self.h = h end
function methods:SetPoint(...) tinsert(self.points, {...}) end
function methods:ClearAllPoints() self.points = {} end
function methods:SetText(s) self.value = tostring(s or "") end
function methods:GetText() return self.value or "" end
function methods:GetStringWidth() return self.size * #self:GetText() / 2 end
function methods:SetWordWrap(wrap) self.wrap = wrap end
function methods:GetStringHeight()
	local width = self.w
	if not width and #self.points == 2 and self.parent.w then
		width = self.parent.w - abs(self.points[1][2]) - abs(self.points[2][2])
	end
	local height = 0
	for line in (self:GetText() .. "\n"):gmatch("(.-)\n") do
		line = line:gsub("|r", "")
		local lines = self.wrap and width and max(1, ceil(#line * self.size / 2 / width)) or 1
		height = height + lines * self.size
	end
	return height
end
function methods:SetTextColor(_, _, _, _, key) self.color = key end
function methods:SetShown(shown) self.shown = shown end
function methods:Show() self.shown = true end
function methods:Hide() self.shown = false end
function methods:IsShown() return self.shown end
function methods:HasFocus() return self.focused end
function methods:SetFocus()
	self.focused = true
	self.scripts.OnEditFocusGained(self)
end
function methods:ClearFocus()
	if not self.focused then return end
	self.focused = false
	self.scripts.OnEditFocusLost(self)
end
function methods:EnableMouse(on) self.mouse = on end
function methods:SetScript(k, fn) self.scripts[k] = fn end
function methods:HookScript(k, fn) self:SetScript(k, fn) end
function methods:SetScrollChild(child) self.child = child end
function methods:SetVerticalScroll(offset) self.scroll = offset end
function methods:SetJustifyH(justify) self.justify = justify end
function methods:CreateTexture() return CreateFrame("Texture", nil, self) end
for method in string.gmatch([[
	SetAllPoints SetAutoFocus SetClipsChildren SetColorTexture SetFont
	SetTextInsets SetTexture SetMaxLetters EnableMouseWheel RegisterForClicks
	RegisterEvent UnregisterEvent SetNumeric SetJustifyV HighlightText
]], "%S+") do methods[method] = noop end
FRAMES = {}
function CreateFrame(kind, _, parent)
	local f = setmetatable({ kind = kind, parent = parent, shown = true,
		scripts = {}, points = {}, n = #FRAMES + 1 }, { __index = methods })
	tinsert(FRAMES, f)
	return f
end
function GM.Panel(f, color)
	f.bg = color
	f._gmBg = { SetColorTexture = function(_, _, _, _, _, key) f.bg = key end }
end
function GM.MakeFontString(parent, font, size, color)
	local f = CreateFrame("FontString", nil, parent)
	f.font, f.size, f.color = font, size, color
	return f
end
GM.FONT, GM.FONT_BOLD, GM.FONT_MED = "regular", "bold", "medium"
GM.L = function(s) return s end
GM.RGB = function(key) return 1, 1, 1, 1, key end
GM.View.Register = noop
'''

FIXTURE = r'''
local C, T, W = GM.Crafting, GM.Trade, GM.Widgets
function W.Window(opts)
	local f = CreateFrame("Window")
	f:SetSize(opts.w, opts.h)
	return f
end
local names = { [101] = "Copper Bar", [102] = "Rough Stone",
	[103] = "Weak Flux", [104] = "Tin Bar" }
GM.ItemName = function(id) return names[id] end
GM.Money = function(n)
	return format("%dg %02ds %02dc", floor(n / 10000), floor(n / 100) % 100, n % 100)
end
GM.Signed = function(n) return (n < 0 and "−" or "+") .. GM.Money(abs(n)) end
GM.Price = function(src, id)
	if src == "vendorbuy" and id == 103 then return 100 end
	if src == "dbmarket" and (id == 101 or id == 104) then return 125000 end
	if src == "dbmarket" and id >= 201 then return 1000000 end
end
GM.Drops = { FarmCost = function(id) if id == 102 then return 5000 end end }
GM.BagCount = function(id) return ({ [101] = 3, [103] = 200 })[id] or 0 end
GM.BankCount = function() return 0 end
GM.Inventory = { Count = function(id)
	local n = GM.BagCount(id)
	return { bags = n, allTotal = n, bank = 0 }
end }
GM.NameColor = function() return GM.RGB("text") end
GM.VelRate = function() return nil end
C.Prof = function() return "Blacksmithing" end
C.List = function() return {} end
C.CatList = function() return {} end
C.GateButton = function() return false end
local skill = { craft = true }
T.Skills = { blacksmithing = skill }
T.SkillForName = function() return skill end
T.ProfLevels = function() return { Blacksmithing = { lvl = 1, max = 31 } } end
T.Bands = function(id)
	return { min = id * 10 + 1, max = id * 10 + 1, req = (id - 1) * 10 + 1 }
end
GoblinMindCrafting = {
	recipes = {
		{ name = "Copper Bracers", prof = "Blacksmithing", itemID = 201,
			mats = { { id = 101, qty = 2 }, { id = 102, qty = 1 } } },
		{ name = "Copper Chain Belt", prof = "Blacksmithing", itemID = 202,
			mats = { { id = 101, qty = 3 }, { id = 103, qty = 1 } } },
		{ name = "Bronze Mace", prof = "Blacksmithing", itemID = 203, unlearned = true,
			mats = { { id = 104, qty = 2 } } },
	},
	queue = {},
}

function FindText(needle, plain)
	for _, f in ipairs(FRAMES) do
		if f:IsShown() and f.value and (f.value == needle
			or (plain and f.value:find(needle, 1, true))) then
			local p = f.parent
			while p and p:IsShown() do p = p.parent end
			if not p then return f end
		end
	end
end

function Click(label, fallback)
	local f = FindText(label) or FindText(fallback)
	assert(f and f.parent.scripts.OnClick, "missing click target: " .. label)
	f.parent.scripts.OnClick(f.parent, "LeftButton")
end

GM.CraftingUI.Show()
GM.CraftingUI.SelectProf("Blacksmithing")
Click("Preview leveling plan", "▲ PLAN")
'''

CHECKS = r'''
check("preview labels the action and the panel",
	FindText("Preview leveling plan") and FindText("LEVEL PLAN PREVIEW")
		and FindText("Add craftable steps") ~= nil)
check("unlearned step is explicitly marked before adding",
	FindText("Skipped") and FindText("Skipped").parent.name:GetText() == "Bronze Mace")
local totals = FindText("Steps skipped (unlearned): 1", true)
check("full totals and skip count appear in a wrapping area separate from actions",
	totals and totals.wrap and totals.parent.parent.kind == "ScrollFrame"
		and totals:GetText():find("30 crafts", 1, true) ~= nil
		and totals:GetText():find("Estimated profit:", 1, true) ~= nil)
check("full-plan shortfalls include farm and non-farm, subtract owned stock",
	FindText("Material shortfalls for the full plan: 3", true) ~= nil
		and FindText("×47 Copper Bar", true) ~= nil
		and FindText("×10 Rough Stone (farm)", true) ~= nil
		and FindText("×20 Tin Bar", true) ~= nil
		and not FindText("Weak Flux", true))
check("preview has not changed the queue", next(GoblinMindCrafting.queue) == nil)
Click("x")
check("dismiss returns to queue without adding",
	not FindText("Add craftable steps") and next(GoblinMindCrafting.queue) == nil)
Click("Preview leveling plan", "▲ PLAN")
Click("Add craftable steps", "QUEUE PLAN")
check("only learned steps enter queue, including ones short on materials",
	GoblinMindCrafting.queue[1] == 10 and GoblinMindCrafting.queue[2] == 10
		and not GoblinMindCrafting.queue[3])
check("queue returns with full-width totals above execution button",
	FindText("Build execution plan") ~= nil and not FindText("Skipped")
		and FindText("2 recipes", true).points[1][3] == 32
		and FindText("2 recipes", true).points[2][1] == "BOTTOMRIGHT")

local oldLevels = GM.Trade.ProfLevels
GM.Trade.ProfLevels = function() return { Blacksmithing = { lvl = 31, max = 31 } } end
GM.Model = { Pref = function() return false end }
GM.Crafting.List = function()
	return { { recipeID = 3, name = "Bronze Mace", prof = "Blacksmithing", unlearned = true } }
end
GM.CraftingUI.Refresh()
local queueTotals = assert(FindText("at cap", true))
local pane = queueTotals.parent
local details = assert(FindText("UNLEARNED", true)).parent
local paneHeight = pane.parent.h + pane.points[1][3] - pane.points[2][3]
local totalsTop = paneHeight - queueTotals.points[1][3] - queueTotals:GetStringHeight()
local detailBottom = -details.points[1][3] + details.h
check("at-cap queue totals stay below the selected recipe detail",
	totalsTop >= detailBottom)

local C, recipes = GM.Crafting, GoblinMindCrafting.recipes
for id = 4, 11 do
	recipes[id] = recipes[1]
	C.QueueSet(id, 1)
end
GM.CraftingUI.Refresh()
local expectedCost = 0
for _, q in ipairs(C.QueueList()) do expectedCost = expectedCost + (q.cost or 0) * q.qty end
check("queue totals include steps outside the visible queue rows",
	queueTotals:GetText():find("cost " .. GM.Money(expectedCost), 1, true) ~= nil)

local firstQty
for _, f in ipairs(FRAMES) do
	if f.parent == pane and f.qty and f.qty._id == 1 then
		firstQty = f.qty
		break
	end
end
assert(firstQty):SetFocus()
firstQty:SetText("0")
pane.scripts.OnMouseWheel(pane, -1)
if firstQty:HasFocus() then firstQty.scripts.OnEnterPressed(firstQty) end
check("scrolling a ten-recipe queue never deletes a different recipe",
	GoblinMindCrafting.queue[2] == 10 and GoblinMindCrafting.queue[4] == 1)

for id = 4, 11 do
	C.QueueSet(id, 0)
	recipes[id] = nil
end
C.QueueSet(1, 10)
GM.Trade.ProfLevels = oldLevels
GM.CraftingUI.Refresh()

Click("Preview leveling plan", "▲ PLAN")
C_TradeSkillUI = {
	IsTradeSkillLinked = function() return true end,
	GetTradeSkillLine = function() return "Blacksmithing" end,
	GetFilteredRecipeIDs = function() return { 999 } end,
	GetRecipeInfo = function() return { name = "Linked Copper Bracers" } end,
}
GM.FramePark = { Park = function() end }
GM.LinkFrom = { t = time(), char = "LinkOwner" }
GM.Writs = { MailRequest = function(to, req)
	REQUESTED = to .. ":" .. req.name
	return 1
end }
GM.CraftingUI.OnTradeSkillOpen()
Click("Linked Copper Bracers")
if FindText("REQUEST") then Click("REQUEST") end
check("linked recipe can request the craft without dismissing the preview",
	REQUESTED == "LinkOwner:Linked Copper Bracers")
'''


def preview(runtime, ref=None):
    lua = runtime.LuaRuntime()

    def source(path):
        if ref:
            return subprocess.check_output(
                ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
            )
        return (ROOT / path).read_text(encoding="utf-8")

    lua.execute(source("brain/sim/wow_stub.lua"))
    load_goblinui(lua, ref)
    lua.execute(FRAMES)
    for name in ("Core/Widgets", "Model/Crafting", "Model/TradePlan", "Craft/CraftingUI"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua"), "GoblinMind", lua.globals().GM)
    lua.execute(FIXTURE)
    return lua


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua from this git ref")
    args = parser.parse_args()
    failed = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        lua = preview(runtime, args.ref)
        results = []
        lua.globals().check = lambda label, ok: results.append((label, bool(ok)))
        lua.execute(CHECKS)
        for label, ok in results:
            if not ok:
                print(f"  FAIL: {label}")
        passed = sum(ok for _, ok in results)
        print(f"{name}: {passed}/{len(results)} checks passed")
        failed += len(results) - passed
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
