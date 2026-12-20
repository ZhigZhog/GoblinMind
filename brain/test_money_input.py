#!/usr/bin/env python
"""Drive the real budget money edit boxes and add-account click handler."""

from pathlib import Path
import sys

from lupa import lua51, luajit21
from sim.goblinui import load_goblinui


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons" / "GoblinMind"

WIDGET_STUB = """
local createFrame = CreateFrame
local function noop() end
GM.Panel = noop
GM.RGB = function(color) return color end
GM.CharKey = function() return "Goblin-TestRealm" end
GM.IsSelfCharKey = function(key) return key == GM.CharKey() end

function CreateFrame(kind, name, parent)
    local frame = createFrame(kind, name, parent)
    frame.children = {}
    if parent then table.insert(parent.children, frame) end
    frame.SetSize, frame.SetAutoFocus, frame.SetFont = noop, noop, noop
    frame.SetTextInsets, frame.SetPoint, frame.SetWidth = noop, noop, noop
    frame.SetWordWrap, frame.SetJustifyH = noop, noop
    function frame:CreateTexture()
        return {
            SetAllPoints = noop, SetSize = noop, SetPoint = noop,
            SetColorTexture = function(self, color) self.color = color end,
        }
    end
    function frame:SetTextColor(color) self.color = color end
    function frame:GetText() return self.textValue or "" end
    function frame:Fire(script, ...)
        if self._scripts[script] then self._scripts[script](self, ...) end
    end
    function frame:SetText(text)
        if self:GetText() == text then return end
        self.textValue = text
        self.pendingTextChange = true
    end
    function frame:FlushTextChanged()
        if self.pendingTextChange then
            self.pendingTextChange = false
            self:Fire("OnTextChanged", false)
        end
    end
    function frame:Type(text)
        self.textValue = text
        self:Fire("OnTextChanged", true)
    end
    function frame:ClearFocus()
        self:Fire("OnEditFocusLost")
    end
    return frame
end

GM.MakeFontString = function() return CreateFrame("FontString") end
"""

SCENARIOS = """
local W, B = GM.Widgets, GM.Budget
local parent = CreateFrame("Frame")
local function accountRow(name)
    GM.db.budgets = {}
    local row = W.AcctAdd(parent)
    local nameEdit, kind, amount, add = unpack(row.children)
    nameEdit:SetText(name)
    return amount, add, kind
end
local function enter(amount, text)
    amount:Fire("OnEditFocusGained")
    amount:Type(text)
    amount:Fire("OnEnterPressed")
end

local amount, add = accountRow("New envelope")
amount:FlushTextChanged()
check("initial hint survives deferred SetText notification", amount.GetCopper(), nil)
add:Fire("OnClick")
check("untouched 0g hint creates no account", #B.List(), 0)
check("budget parser already rejects negative bare copper", B.ParseMoney("-1"), nil)
check("budget parser already accepts 0g", B.ParseMoney("0g"), 0)
amount:Fire("OnEditFocusGained")
amount:Type("-1")
check("negative bare gold", amount.GetCopper(), nil)
amount:Fire("OnEnterPressed")
check("negative stays visible after Enter", amount:GetText(), "-1")
check("negative is marked invalid", amount.color, "err")
add:Fire("OnClick")
check("negative creates no account", #B.List(), 0)

amount, add = accountRow("Unfunded envelope")
amount:Fire("OnEditFocusGained")
amount:Type("0g")
check("typed 0g reads as zero before Enter", amount.GetCopper(), 0)
amount:Fire("OnEnterPressed")
check("typed 0g canonicalizes to 0c", amount:GetText(), "0c")
check("typed 0g reads as zero after Enter", amount.GetCopper(), 0)
add:Fire("OnClick")
check("zero creates an unfunded account", B.List()[1] and B.List()[1].alloc, 0)
check("successful add restores the 0g hint", amount:GetText(), "0g")
check("restored 0g hint reads as blank", amount.GetCopper(), nil)
amount:FlushTextChanged()
check("restored hint survives deferred SetText notification", amount.GetCopper(), nil)
enter(amount, "5")
check("account bare numbers are gold", amount.GetCopper(), 50000)

local kind
amount, add, kind = accountRow("Savings")
kind:Fire("OnClick")
kind:Fire("OnClick")
enter(amount, "30%")
check("savings percent stays valid", amount.color, "text")
add:Fire("OnClick")
check("savings percent creates a reserve", B.List()[1] and B.List()[1].pct, 30)

local transfer = W.MoneyEdit(parent, 80, "0g")
enter(transfer, "-0.1")
check("negative fractional bare copper is rejected", transfer.GetCopper(), nil)
enter(transfer, "-1g")
check("negative unit amount is rejected", transfer.GetCopper(), nil)
enter(transfer, "5")
check("transfer bare numbers are copper", transfer.GetCopper(), 5)
enter(transfer, "1.5g 20s 4c")
check("positive compound amount parses", transfer.GetCopper(), 17004)
check("positive compound amount canonicalizes", transfer:GetText(), "1g 70s 4c")
transfer.SetCopper(0)
check("programmatically set zero reads as zero", transfer.GetCopper(), 0)
transfer.SetCopper(nil)
check("programmatically cleared amount reads as blank", transfer.GetCopper(), nil)

local escaped = 0
local marked = W.DirtyEditBox(parent, 90, 22, function() escaped = escaped + 1 end)
marked:Type("edited")
check("user edit turns on dirty state", marked.dirty, true)
check("user edit colors the mark", marked.mark.color, "accent")
marked:Fire("OnEscapePressed")
check("escape clears dirty state", marked.dirty, nil)
check("escape invokes the supplied action once", escaped, 1)
"""


def run(name, runtime):
    print(name)
    failures = []
    count = 0

    def check(label, actual, expected):
        nonlocal count
        count += 1
        if actual != expected:
            failures.append(label)
            print(f"  FAIL {label}: got {actual!r}, expected {expected!r}")

    lua = runtime()
    lua.execute((ROOT / "brain" / "sim" / "wow_stub.lua").read_text(encoding="utf-8"))
    load_goblinui(lua)
    lua.execute(WIDGET_STUB)
    lua.globals().check = check
    for filename in ("Model/Budgets.lua", "Core/Widgets.lua"):
        lua.execute(
            (ADDON / filename).read_text(encoding="utf-8"),
            "GoblinMind",
            lua.globals().GM,
            name=f"@{filename}",
        )
    lua.execute(SCENARIOS)
    print(f"  {count - len(failures)}/{count} checks passed")
    return not failures


if __name__ == "__main__":
    results = (run("Lua 5.1", lua51.LuaRuntime), run("LuaJIT 2.1", luajit21.LuaRuntime))
    sys.exit(0 if all(results) else 1)
