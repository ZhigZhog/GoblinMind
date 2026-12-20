#!/usr/bin/env python3
"""Regression and parity test for centralized profession-slot iteration.

Drives real Crafting.lua (PLAYER_LOGIN -> ProfPump / RecordMyProfs, C.Debug)
and real CraftingUI.lua (profession data, recipe filters and empty states)
under Lua 5.1 and LuaJIT 2.1. Pass --ref <git-ref> to run against another commit.
"""
import argparse
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
from pathlib import Path

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import WIDGETS

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons" / "GoblinMind"


def read_source(relpath, ref):
    if ref is None:
        return (ROOT / relpath).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{relpath}"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )


def make_env(runtime, ref, setup=""):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(read_source("brain/sim/wow_stub.lua", None))
    lua.execute("""
        GM.Panel = function(f) f._gmBg = f._gmBg or f:CreateTexture() end
        GM.RGB = function() return 1, 1, 1, 1 end
        GM.MakeFontString = function(p) return p:CreateFontString() end
        GM.T = { F = { font = "F", xs = 10, sm = 11, md = 12, lg = 14 } }
        GM.L = function(s) return s end
        GM.LT = function(s) return s end
        GM.Model = { Pref = function(_, d) return d end, SetPref = function() end }
    """)
    lua.execute(WIDGETS)
    lua.execute("""
        local createFrame = CreateFrame
        function CreateFrame(kind, ...)
            local frame = createFrame(kind, ...)
            frame.Hide = nil
            if kind == "ScrollFrame" then
                function frame:SetScrollChild(child) self.scrollChild = child end
            end
            return frame
        end
        local colPanel = GM.Widgets.ColPanel
        GM.Widgets.Edit = function(parent, opts)
            local edit = CreateFrame("EditBox", nil, parent)
            edit:SetSize(opts.w, opts.h)
            edit:SetScript("OnEditFocusGained", opts.onFocus)
            edit:SetScript("OnEditFocusLost", opts.onBlur)
            edit:SetScript("OnEnterPressed", opts.onCommit)
            return edit
        end
        function GM.Widgets.ColPanel(...)
            local panel, title = colPanel(...)
            panel.titleFs = title
            return panel, title
        end
        _NAME = "Cook"
        _VIEWS = {}
        GM.FirstName = function(n) return n end
        GM.OwnName = function() return _NAME end
        GM.NameColored = function(n) return n end
        GM.View = {
            Register = function(k, def) _VIEWS[k] = def end,
            Refresh = function() end,
        }
        GM.Inventory = { Count = function() return 0 end, Held = function() return 0 end }
        GM.Pricing = { Eval = function() return 0 end }
        GM.ItemNameOr = function(id) return "Item " .. tostring(id) end
        GM.ItemName = GM.ItemNameOr
        GM.ItemEntry = function() return nil end
        GM.Money = function(v) return tostring(v or 0) .. "c" end
        GM.VelRate = function() return nil end
        C_TradeSkillUI = {}
        local p = {
            [1] = { "Alchemy",  nil, 50,  75,  nil, nil, 171 },
            [2] = { "Cooking",  nil, 120, 150, nil, nil, 185 },
            [3] = { "Fishing",  nil, 80,  150, nil, nil, 356 },
        }
        function _set_prof_info()
            function GetProfessionInfo(i)
                local r = p[i]
                if not r then return nil end
                return r[1], r[2], r[3], r[4], r[5], r[6], r[7]
            end
        end
        _set_prof_info()
    """)
    if setup:
        lua.execute(setup)
    toc = read_source("addons/GoblinMind/GoblinMind.toc", ref)
    mods = ("Model/Crafting", "Craft/CraftingUI")
    if "Model/Tradeskill.lua" in toc.replace("\\", "/"):
        mods = ("Model/Tradeskill", *mods)
    for mod in mods:
        src = read_source(f"addons/GoblinMind/{mod}.lua", ref)
        lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{mod}.lua")
    lua.execute("GM.Crafting.Init()")
    return lua


def check_login_pump(runtime, ref):
    """Sparse, secondary-only, and dense GetProfessions() through PLAYER_LOGIN -> ProfPump."""
    lua = make_env(runtime, ref)
    res = lua.execute("""
        local function run_case(fn)
            GM.db.charProfs = nil
            _PRINTS = {}
            GetProfessions = fn
            fire_event("PLAYER_LOGIN")
            _NOW.t = _NOW.t + 6
            run_due()
            local names = {}
            for name in pairs((GM.db.charProfs and GM.db.charProfs.cook) or {}) do
                names[#names + 1] = name
            end
            table.sort(names)
            local hint = (_PRINTS[#_PRINTS] or ""):match("%d+ profession") or "none"
            return table.concat(names, ","), hint
        end

        local sNames, sHint = run_case(function() return 1, nil, nil, 2, 3 end)
        local secNames, secHint = run_case(function() return nil, nil, nil, 2, 3 end)
        local dNames, dHint = run_case(function() return 1, 2, 3 end)
        return sNames, sHint, secNames, secHint, dNames, dHint
    """)
    # The registry excludes gather-only professions from the open-window hint.
    craft_only = lua.globals().GM.Trade is not None
    all_hint = "2 profession" if craft_only else "3 profession"
    secondary_hint = "1 profession" if craft_only else "2 profession"
    expected = (
        "alchemy,cooking,fishing", all_hint,
        "cooking,fishing", secondary_hint,
        "alchemy,cooking,fishing", all_hint,
    )
    assert res == expected, f"got {res!r}, expected {expected!r}"
    return f"sparse=({res[0]}, {res[1]}), secondary_only=({res[2]}, {res[3]}), dense=({res[4]}, {res[5]})"


def check_crafting_ui(runtime, ref):
    """CraftingUI Data() ProfList local/alt classification and ProfLevels under sparse, dense, empty, and no-API."""
    lua = make_env(runtime, ref)
    res = lua.execute("""
        GoblinMindCrafting.recipes = {
            [10] = { name = "Potion",     prof = "Alchemy",       toon = "Cook" },
            [20] = { name = "Stew",       prof = "Cooking",       toon = "Cook" },
            [30] = { name = "Lure",       prof = "Fishing",       toon = "Cook" },
            [40] = { name = "Iron Bar",   prof = "Blacksmithing", toon = "Smith" },
        }
        GM.CraftingUI.Show()
        local function snap()
            local vm = _VIEWS.crafting.Data()
            local order, alts, lvls = {}, {}, {}
            for _, row in ipairs(vm.profs) do
                if row.prof then
                    order[#order + 1] = row.prof
                    if row.alt then alts[#alts + 1] = row.prof end
                end
            end
            if vm.levels == nil then
                lvls = "nil"
            else
                local parts = {}
                for k, v in pairs(vm.levels) do
                    parts[#parts + 1] = k .. "=" .. tostring(v.lvl) .. "/" .. tostring(v.max)
                end
                table.sort(parts)
                lvls = table.concat(parts, ",")
            end
            table.sort(alts)
            return table.concat(order, ","), table.concat(alts, ","), lvls
        end

        GetProfessions = function() return 1, nil, nil, 2, 3 end
        local sOrd, sAlt, sLvl = snap()

        GetProfessions = function() return 1, 2, 3 end
        local dOrd, dAlt, dLvl = snap()

        GetProfessions = function() return nil, nil, nil, nil, nil end
        local eOrd, eAlt, eLvl = snap()

        GetProfessions = nil
        local nOrd, nAlt, nLvl = snap()

        return sOrd, sAlt, sLvl, dOrd, dAlt, dLvl, eAlt, eLvl, nAlt, nLvl
    """)
    want_ord = "Alchemy,Cooking,Fishing,Blacksmithing"
    want_lvl = "Alchemy=50/75,Cooking=120/150,Fishing=80/150"
    expected = (
        want_ord, "Blacksmithing", want_lvl,
        want_ord, "Blacksmithing", want_lvl,
        "Alchemy,Blacksmithing,Cooking,Fishing", "",
        "", "nil",
    )
    assert res == expected, f"got {res!r}, expected {expected!r}"
    return (
        f"sparse==dense (alts={res[1]}, levels={res[2]}), "
        f"empty_known=(alts={res[6]}, levels='{res[7]}'), no_api=(alts='{res[8]}', levels={res[9]})"
    )


def make_filter_env(runtime, ref):
    lua = make_env(runtime, ref, """
        buttons = {}
        local actionBtn = GM.Widgets.ActionBtn
        GM.Widgets.ActionBtn = function(parent, label, ...)
            local b = actionBtn(parent, label, ...)
            buttons[label] = b
            function b.text:SetTextColor(color) self.color = color end
            return b
        end
        local editBox = GM.Widgets.EditBox
        GM.Widgets.EditBox = function(parent, width, hint, onChange)
            local field = editBox()
            local setText = field.SetText
            function field:SetText(text)
                setText(self, text)
                if self._scripts.OnTextChanged then self._scripts.OnTextChanged(self) end
            end
            field:SetText(hint)
            field:SetScript("OnTextChanged", onChange)
            if hint == "filter recipes…" then search = field end
            return field
        end
        GM.RGB = function(key) return key end
    """)
    lua.execute("""
        recipes = {
            { recipeID = 10, name = "Minor Healing Potion", prof = "Alchemy",
                craftable = 4, diff = 3 },
            { recipeID = 20, name = "Elixir of Wisdom", prof = "Alchemy",
                unlearned = true, diff = 1 },
        }
        GM.Crafting.List = function() return recipes end
        GM.CraftingUI.Show()

        function click(label)
            local b = buttons[label]
            b._scripts.OnClick(b)
        end

        function visibleRecipes()
            local names = {}
            for _, row in ipairs(_VIEWS.crafting.Data().disp) do
                if not row.hdr then names[#names + 1] = row.name end
            end
            return table.concat(names, ", ")
        end

        function visibleEmpty()
            local messages = {}
            for _, frame in ipairs(_FRAMES) do
                if frame:IsShown() then
                    local s = tostring(frame:GetText())
                    if s:lower():match("^no recipes")
                        or s:match("^No matching recipes")
                        or s:match("^Open a profession") then
                        messages[#messages + 1] = s:gsub("\\n", " ")
                    end
                end
            end
            return table.concat(messages, " / ")
        end
    """)
    return lua


def check_exclusive_recipe_filters(runtime, ref):
    lua = make_filter_env(runtime, ref)
    result = lua.execute("""
        click("CRAFTABLE ONLY")
        click("CAN LEARN")
        local learn = visibleRecipes()
        local old, new = buttons["CRAFTABLE ONLY"].text.color, buttons["CAN LEARN"].text.color
        click("CRAFTABLE ONLY")
        local craftable = visibleRecipes()
        click("CRAFTABLE ONLY")
        return learn, craftable, visibleRecipes(), old, new
    """)
    expected = (
        "Elixir of Wisdom", "Minor Healing Potion", "Minor Healing Potion, Elixir of Wisdom",
        "textDim", "accent",
    )
    assert result == expected, f"last toggle should win in either direction; got {result!r}"
    return "CAN LEARN and CRAFTABLE ONLY each win when clicked last; clicking again disables the filter"


def check_recipe_empty_states(runtime, ref):
    lua = make_filter_env(runtime, ref)
    result = lua.execute("""
        local initiallyHidden = buttons["Clear filters"] and not buttons["Clear filters"]:IsShown()
        click("CAN LEARN")
        click("HAS SKILL UP")
        search:SetText("doesn't exist")
        local filtered = visibleEmpty()
        local clear = buttons["Clear filters"]
        local canClear = clear and clear:IsShown()
        if canClear then click("Clear filters") end
        local reset = visibleRecipes()
        local hiddenAfterClear = clear and not clear:IsShown()
        recipes = {}
        GM.CraftingUI.Refresh()
        return filtered, visibleEmpty(), initiallyHidden, canClear, reset, hiddenAfterClear
    """)
    expected = (
        "No matching recipes",
        "No recipes captured / Open a profession window to capture its recipes.",
        True, True, "Minor Healing Potion, Elixir of Wisdom", True,
    )
    assert result == expected, f"filtered empty, capture empty and clear states: got {result!r}"
    return "No matching recipes → Clear filters → 2 recipes; No recipes captured → profession hint"


def check_empty_preserves_charprofs(runtime, ref):
    """Empty GetProfessions() must not clobber existing GM.db.charProfs[char]."""
    lua = make_env(runtime, ref)
    kept = lua.execute("""
        GM.db.charProfs = { cook = { alchemy = true } }
        GetProfessions = function() return nil, nil, nil, nil, nil end
        fire_event("PLAYER_LOGIN")
        _NOW.t = _NOW.t + 6
        run_due()
        return GM.db.charProfs and GM.db.charProfs.cook and GM.db.charProfs.cook.alchemy or false
    """)
    assert kept is True, f"expected existing charProfs to be preserved, got {kept!r}"
    return "empty GetProfessions preserves existing charProfs"


def check_craftdebug(runtime, ref):
    """C.Debug prints all sparse GetProfessions slots and every non-nil GetProfessionInfo."""
    lua = make_env(runtime, ref)
    res = lua.execute("""
        _PRINTS = {}
        GetProfessions = function() return 1, nil, nil, 2, 3 end
        GM.Crafting.Debug()
        local rawLine, infoLines = "", {}
        for _, line in ipairs(_PRINTS) do
            if line:find("GetProfessions →", 1, true) then
                rawLine = line:match("GetProfessions → (.+)$") or ""
            elseif line:find("GetProfessionInfo%(", 1, false) then
                infoLines[#infoLines + 1] = line:match("GetProfessionInfo%((%d+)%)") or "?"
            end
        end
        return rawLine, table.concat(infoLines, ",")
    """)
    expected = ("1, nil, nil, 2, 3", "1,2,3")
    assert res == expected, f"got {res!r}, expected {expected!r}"
    return f"slots='{res[0]}', infos={res[1]}"


CHECKS = (
    check_login_pump,
    check_crafting_ui,
    check_exclusive_recipe_filters,
    check_recipe_empty_states,
    check_empty_preserves_charprofs,
    check_craftdebug,
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default=None, help="git ref to test instead of working tree")
    args = ap.parse_args()

    label_ref = args.ref or "working-tree"
    failures = 0
    for rt_name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for fn in CHECKS:
            try:
                detail = fn(runtime, args.ref)
            except Exception as exc:
                failures += 1
                print(f"FAIL [{label_ref}] {rt_name} {fn.__name__}: {exc}")
            else:
                print(f"PASS [{label_ref}] {rt_name} {fn.__name__}: {detail}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
