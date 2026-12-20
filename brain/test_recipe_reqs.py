#!/usr/bin/env python3
"""Regression test for Crafting recipe skill requirements and trainer info.

Verifies both the emitted data artifacts (recipe_sources.json, recipe_bands.json)
and real Lua execution (Tradeskill.lua, Crafting.lua, CraftingUI.lua,
TradePlan.lua) under Lua 5.1 and LuaJIT 2.1.

Pass --ref <git-ref> to run against another commit (e.g. --ref origin/main).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import WIDGETS

ROOT = Path(__file__).resolve().parents[1]


def read_source(relpath, ref):
    if ref is None:
        return (ROOT / relpath).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{relpath}"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )


def lua_encode(val):
    if val is None:
        return "nil"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        esc = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{esc}"'
    if isinstance(val, list):
        return "{" + ",".join(lua_encode(x) for x in val) + "}"
    if isinstance(val, dict):
        parts = []
        for k, v in val.items():
            if isinstance(k, int) or (isinstance(k, str) and k.isdigit()):
                parts.append(f"[{int(k)}]={lua_encode(v)}")
            else:
                parts.append(f'["{k}"]={lua_encode(v)}')
        return "{" + ",".join(parts) + "}"
    raise TypeError(type(val))


def check_data_artifacts(ref):
    sources = json.loads(read_source("brain/recipe_sources.json", ref))
    bands = json.loads(read_source("brain/recipe_bands.json", ref))

    # 1. Zero bogus generic "any <Prof> trainer" rows anywhere
    generic = [
        (k, r["name"])
        for k, recs in sources.items()
        for r in recs
        if r.get("kind") == "trainer" and r.get("name", "").startswith("any ")
    ]
    assert not generic, f"found {len(generic)} generic trainer rows, e.g. {generic[:3]}"

    # 2. Artisan First Aid gossip-taught bandages (10841/18629/18630)
    expected_doctors = {
        "Doctor Gustaf VanHowzen": ("Theramore", "Dustwallow Marsh"),
        "Doctor Gregory Victor": ("Hammerfall", "Arathi"),
    }
    for sid, req in (("10841", 240), ("18629", 260), ("18630", 290)):
        b = bands.get(sid)
        assert b and b.get("req") == req, f"spell {sid}: expected band req {req}, got {b}"
        recs = sources.get(sid, [])
        by_name = {r["name"]: r for r in recs if r.get("kind") == "trainer"}
        assert set(by_name) == set(expected_doctors), (
            f"spell {sid}: expected Artisan First Aid doctors, got {recs}"
        )
        for nm, (town, zone) in expected_doctors.items():
            r = by_name[nm]
            assert not r.get("cost"), f"spell {sid} {nm}: expected free, got cost={r.get('cost')}"
            assert r.get("town") == town and r.get("zone") == zone, (
                f"spell {sid} {nm}: expected {town}, {zone}, got {r}"
            )

    # 3. Vendor/drop First Aid recipes must NOT claim to be trainer-taught
    for sid, req, kind in (
        ("7935", 130, "drop"),
        ("7929", 180, "vendor"),
        ("10840", 210, "vendor"),
        ("23787", 300, "vendor"),
    ):
        assert bands[sid]["req"] == req, f"spell {sid}: expected req {req}, got {bands[sid]}"
        recs = sources.get(sid, [])
        assert any(r["kind"] == kind for r in recs), f"spell {sid}: missing {kind} in {recs}"
        assert not any(r["kind"] == "trainer" for r in recs), (
            f"spell {sid}: non-trainer recipe has trainer row: {recs}"
        )

    # 4. Cross-profession sanity: Goblin Rocket Boots (8895) resolved via learn spell 12776
    # and Goblin Mortar (12716) resolved via multi-effect learn spell 12768
    assert bands["8895"]["req"] == 225, f"8895 band: {bands['8895']}"
    assert bands["8895"].get("spec") == 20222 and bands["8895"].get("specName") == "Goblin Engineer", (
        f"8895 missing Goblin Engineer spec: {bands['8895']}"
    )
    tr_8895 = {r["name"] for r in sources.get("8895", []) if r["kind"] == "trainer"}
    assert {"Nixx Sprocketspring", "Vazario Linkgrease"} <= tr_8895, f"8895 trainers: {tr_8895}"
    assert "World Engineering Trainer" not in tr_8895, f"unspawned debug trainer leaked: {tr_8895}"

    assert bands["12716"]["req"] == 205, f"12716 band: {bands['12716']}"
    assert bands["12716"].get("spec") == 20222 and bands["12716"].get("specName") == "Goblin Engineer", (
        f"12716 missing Goblin Engineer spec: {bands['12716']}"
    )
    tr_12716 = {r["name"] for r in sources.get("12716", []) if r["kind"] == "trainer"}
    assert "Nixx Sprocketspring" in tr_12716, f"12716 missing Nixx Sprocketspring: {sources.get('12716')}"

    # 4b. Big Bronze Knife (3491): Forever 1.60.1 req=80, yellow=110, gray=140
    # (Wowhead Forever spell=3491 + Forever client SkillLineAbility 1.60.1.71091)
    assert bands["3491"]["req"] == 80, f"3491 band req: {bands['3491']}"
    assert bands["3491"]["min"] == 110 and bands["3491"]["max"] == 140, f"3491 curve: {bands['3491']}"
    for r in sources.get("3491", []):
        if r.get("kind") == "trainer":
            assert r.get("req") == 80, f"3491 trainer req: {r}"

    # 4c. Smelt Dark Iron (14891): Gloom'rel requires quest "The Spectral Chalice" (4083)
    gloom = next(
        (r for r in sources.get("14891", []) if r.get("name") == "Gloom'rel"),
        None,
    )
    assert gloom and gloom.get("quest") == "The Spectral Chalice" and gloom.get("questIds") == [4083], (
        f"14891 Gloom'rel missing Spectral Chalice quest prereq: {sources.get('14891')}"
    )

    # 5. Zero transport/debug taxi-node locations (e.g. Thorkaf Dragoneye -> Kargath, Badlands)
    bad_locs = [
        (k, r)
        for k, recs in sources.items()
        for r in recs
        if "Zeppelin" in r.get("zone", "")
        or "World target" in r.get("zone", "")
        or r.get("town") == "Generic"
    ]
    assert not bad_locs, f"found {len(bad_locs)} transport/debug locations, e.g. {bad_locs[:3]}"
    thorkaf = next(
        (r for r in sources.get("10619", []) if r.get("name") == "Thorkaf Dragoneye"),
        None,
    )
    assert thorkaf and thorkaf.get("town") == "Kargath" and thorkaf.get("zone") == "Badlands", (
        f"10619 Thorkaf Dragoneye location: {thorkaf}"
    )

    # 6. Multi-vendor recipes keep regional vendors (e.g. Nessa Shadowsong in Teldrassil for 7752)
    nessa = next(
        (r for r in sources.get("7752", []) if r.get("name") == "Nessa Shadowsong"),
        None,
    )
    assert nessa and nessa.get("kind") == "vendor" and nessa.get("zone") == "Teldrassil", (
        f"7752 missing Nessa Shadowsong (Teldrassil): {sources.get('7752')}"
    )

    # 7. Broad coverage across all professions
    real_reqs = sum(1 for v in bands.values() if isinstance(v, dict) and v.get("req", 0) > 1)
    assert real_reqs >= 1200, f"expected >=1200 bands with req>1, got {real_reqs}"
    return f"data ok ({len(sources)} sourced spells, {real_reqs} bands with req>1, 0 generic trainers)"


def make_lua_env(runtime, ref, sources, bands):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(read_source("brain/sim/wow_stub.lua", None))
    lua.execute("""
        _FS = {}
        _BTNS = {}
        GM.Panel = function(f) f._gmBg = f._gmBg or f:CreateTexture() end
        GM.RGB = function() return 1, 1, 1, 1 end
        GM.CC = function() return "" end
        GM.MakeFontString = function(p)
            local fs = p:CreateFontString()
            _FS[#_FS + 1] = fs
            return fs
        end
        GM.T = { F = { font = "F", xs = 10, sm = 11, md = 12, lg = 14 } }
        GM.L = function(s) return s end
        GM.LT = function(s) return s end
        GM.Model = { Pref = function(_, d) return d end, SetPref = function() end }
        GM.Money = function(c) return tostring(c) .. "c" end
        GM.Signed = function(c) return tostring(c) .. "c" end
        GM.VelRate = function() return nil end
        GM.ItemIcon = function() return 134400 end
        GM.ItemName = function(id) return "Item " .. tostring(id) end
        GM.NameColor = function() return "text" end
        GM.Price = function() return nil end
        GM.VendorSellPrice = function() return nil end
        GM.VendorBuyPrice = function() return nil end
        GM.BagCount = function() return 0 end
        GM.Inventory = {
            Count = function() return { bags = 0, bank = 0, total = 0, mail = 0, alt = 0 } end,
            OwnCount = function() return 0 end,
        }
        GM.After = function() end
        GM.Print = function() end
        GM.Time = {
            Now = function() return 1000 end,
            After = function() end,
            Every = function() end,
            Stop = function() end,
        }
        GM.OwnName = function() return "Tester" end
        GM.FirstName = function(n) return n end
        GM.NameColored = function(n) return n end
        GM.View = { Register = function() end, Refresh = function() end }
        GM.db = { prefs = {}, charProfs = {} }
        GetMoney = function() return 100000 end
        GetItemInfoInstant = function() return nil, nil, nil, nil, nil, 0 end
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
            if kind == "Button" then
                _BTNS[#_BTNS + 1] = frame
            end
            return frame
        end
        local colPanel = GM.Widgets.ColPanel
        function GM.Widgets.ColPanel(...)
            local panel, title = colPanel(...)
            panel.titleFs = title
            return panel, title
        end
        GM.Widgets.Edit = function(parent, opts)
            local edit = CreateFrame("EditBox", nil, parent)
            edit:SetSize(opts.w or 100, opts.h or 20)
            return edit
        end
    """)
    subset_ids = ("10841", "18629", "18630", "7929", "7935", "8895", "12716", "3491", "14891", "10566")
    sub_src = {k: sources[k] for k in subset_ids if k in sources}
    sub_bnd = {k: bands[k] for k in subset_ids if k in bands}
    lua.execute(
        f"GoblinMindDB = {{ recipeSources = {lua_encode(sub_src)}, "
        f"skillBands = {lua_encode(sub_bnd)} }}"
    )
    for rel in (
        "addons/GoblinMind/Model/Tradeskill.lua",
        "addons/GoblinMind/Model/TradePlan.lua",
        "addons/GoblinMind/Model/Crafting.lua",
        "addons/GoblinMind/Craft/CraftingUI.lua",
    ):
        src = read_source(rel, ref)
        fn = lua.eval(f"function(...) {src}\nend")
        fn("GoblinMind", lua.eval("GM"))
    return lua


def check_lua_runtime(runtime, ref):
    sources = json.loads(read_source("brain/recipe_sources.json", ref))
    bands = json.loads(read_source("brain/recipe_bands.json", ref))
    lua = make_lua_env(runtime, ref, sources, bands)

    # Seed ZhigZhog's exact SavedVariables state: stale tooltip req=200/225
    # on Runecloth Bandage (18629) / Heavy Runecloth Bandage (18630), plus
    # a Forever-custom recipe (999001) not in vanilla skillBands.
    lua.execute("""
        _SKILL = 250
        _ENG_SKILL = 225
        _MINE_SKILL = 230
        _KNOWN_SPELLS = {}
        _DONE_QUESTS = { [6624] = true }
        IsSpellKnown = function(id) return _KNOWN_SPELLS[id] == true end
        C_QuestLog = {
            IsQuestFlaggedCompleted = function(id) return _DONE_QUESTS[id] == true end,
        }
        GetProfessions = function() return 2, 3, nil, nil, 1 end
        GetProfessionInfo = function(idx)
            if idx == 1 then return "First Aid", 0, _SKILL, 300, 0, 0, 129 end
            if idx == 2 then return "Engineering", 0, _ENG_SKILL, 300, 0, 0, 202 end
            if idx == 3 then return "Mining", 0, _MINE_SKILL, 300, 0, 0, 186 end
        end
        GoblinMindCrafting = {
            recipes = {
                [18629] = {
                    name = "Runecloth Bandage", itemID = 14529,
                    prof = "First Aid", unlearned = true, req = 200,
                    mats = { { id = 14047, qty = 1 } }, numMade = 1,
                },
                [18630] = {
                    name = "Heavy Runecloth Bandage", itemID = 14530,
                    prof = "First Aid", unlearned = true, req = 225,
                    mats = { { id = 14047, qty = 2 } }, numMade = 1,
                },
                [999001] = {
                    name = "Crystal Infused Bandage", itemID = 999001,
                    prof = "First Aid", unlearned = true, req = 225,
                    mats = { { id = 14047, qty = 1 } }, numMade = 1,
                },
                [8895] = {
                    name = "Goblin Rocket Boots", itemID = 7189,
                    prof = "Engineering", unlearned = true, req = 225,
                    mats = { { id = 4399, qty = 2 } }, numMade = 1,
                },
                [14891] = {
                    name = "Smelt Dark Iron", itemID = 11371,
                    prof = "Mining", unlearned = true, req = 230,
                    mats = { { id = 11370, qty = 8 } }, numMade = 1,
                },
            },
            services = {},
            queue = {},
            queueOrder = {},
        }
    """)

    # 1. C.List() must override stale SV req=200/225 with 260/290, while
    # preserving tooltip req=225 for Forever-custom recipe 999001.
    reqs = lua.eval("""
        (function()
            local m = {}
            for _, row in ipairs(GM.Crafting.List()) do
                m[row.recipeID] = row.req
            end
            return m
        end)()
    """)
    assert reqs[18629] == 260, f"C.List 18629 req: expected 260, got {reqs[18629]}"
    assert reqs[18630] == 290, f"C.List 18630 req: expected 290, got {reqs[18630]}"
    assert reqs[999001] == 225, f"C.List custom 999001 req: expected 225, got {reqs[999001]}"

    # Placeholder skillBands.req=1 on a non-auto recipe with no source/tooltip
    # req must return nil (unknown), NOT 1 (which would falsely pass Can Learn).
    placeholder_req = lua.eval("""
        (function()
            GoblinMindDB.skillBands[999002] = { skill = 129, req = 1, min = 1, max = 50 }
            return GM.Trade.ReqSkill(999002, nil)
        end)()
    """)
    assert placeholder_req is None, (
        f"non-auto placeholder req=1 should return nil, got {placeholder_req}"
    )

    # 2. CraftingUI: at skill 250 with Unlearned filter on, Runecloth Bandage
    # (18629, req 260) is NOT falsely shown as learnable; with Unlearned (All)
    # or at skill 260, selecting 18629 renders req 260 + both Artisan First Aid
    # Doctors with exact town/zone and zero generic trainer text.
    det250, det260 = lua.eval(r"""
        (function()
            local function allText()
                local parts = {}
                for _, fs in ipairs(_FS) do
                    local t = fs:GetText()
                    if t and t ~= "" then parts[#parts + 1] = t end
                end
                return table.concat(parts, "\n")
            end
            local function clickRecipe(id)
                for _, b in ipairs(_BTNS) do
                    if b:IsShown() and b._row and b._row.recipeID == id
                        and b._scripts and b._scripts.OnClick then
                        b._scripts.OnClick(b)
                        return true
                    end
                end
                return false
            end
            GM.CraftingUI.Show()
            assert(clickRecipe(18629),
                "18629 should be selectable in CraftingUI")
            local d250 = allText()
            _SKILL = 260
            GM.CraftingUI.Refresh()
            local d260 = allText()
            return d250, d260
        end)()
    """)
    assert "requires First Aid (260) — above your skill" in det250, f"det250: {det250!r}"
    assert "requires First Aid (200)" not in det250, f"stale 200 leaked: {det250!r}"
    assert "Doctor Gustaf VanHowzen (after quest: Triage) — Theramore, Dustwallow Marsh" in det250, det250
    assert "Doctor Gregory Victor (after quest: Triage) — Hammerfall, Arathi" in det250, det250
    assert "any First Aid trainer" not in det250, det250
    assert "requires First Aid (260) — learnable now" in det260, f"det260: {det260!r}"

    # 3. Specialization gate (Goblin Rocket Boots 8895 requires Goblin Engineer 20222)
    # and gossip quest prerequisite (Smelt Dark Iron 14891 requires The Spectral Chalice 4083).
    det_no_spec, det_with_spec, det_no_api, det_di_no_q, det_di_done_q = lua.eval(r"""
        (function()
            local function allText()
                local parts = {}
                for _, fs in ipairs(_FS) do
                    local t = fs:GetText()
                    if t and t ~= "" then parts[#parts + 1] = t end
                end
                return table.concat(parts, "\n")
            end
            local function clickRecipe(id)
                for _, b in ipairs(_BTNS) do
                    if b:IsShown() and b._row and b._row.recipeID == id
                        and b._scripts and b._scripts.OnClick then
                        b._scripts.OnClick(b)
                        return true
                    end
                end
                return false
            end
            _KNOWN_SPELLS = {}
            GM.CraftingUI.Refresh()
            assert(clickRecipe(8895), "8895 should be selectable in CraftingUI")
            local d_no = allText()

            _KNOWN_SPELLS = { [20222] = true }
            GM.CraftingUI.Refresh()
            local d_yes = allText()

            local saved = IsSpellKnown
            IsSpellKnown = nil
            GM.CraftingUI.Refresh()
            local d_nil = allText()
            IsSpellKnown = saved

            _DONE_QUESTS[4083] = nil
            GM.CraftingUI.Refresh()
            assert(clickRecipe(14891), "14891 should be selectable in CraftingUI")
            local d_di_no = allText()

            _DONE_QUESTS[4083] = true
            GM.CraftingUI.Refresh()
            local d_di_yes = allText()
            return d_no, d_yes, d_nil, d_di_no, d_di_yes
        end)()
    """)
    assert "requires Engineering (225), Goblin Engineer — missing Goblin Engineer" in det_no_spec, det_no_spec
    assert "learnable now" not in det_no_spec, f"8895 falsely learnable without spec: {det_no_spec!r}"
    assert "requires Engineering (225), Goblin Engineer — learnable now" in det_with_spec, det_with_spec
    assert "learnable now" not in det_no_api, f"8895 falsely learnable without IsSpellKnown: {det_no_api!r}"
    assert "requires Mining (230) — requires quest: The Spectral Chalice" in det_di_no_q, det_di_no_q
    assert "learnable now" not in det_di_no_q, f"14891 falsely learnable without quest 4083: {det_di_no_q!r}"
    assert "Gloom'rel (after quest: The Spectral Chalice) — Blackrock Depths" in det_di_no_q, det_di_no_q
    assert "requires Mining (230) — learnable now" in det_di_done_q, det_di_done_q

    # Wild Leather Boots (10566) has both kind="quest" and quest-gated trainer rows;
    # kind="quest" must NOT bypass QuestReq before quest 2851/2858 is completed.
    wl_q_no, wl_done_no, wl_q_yes, wl_done_yes = lua.eval("""
        (function()
            _DONE_QUESTS[2851] = nil
            _DONE_QUESTS[2858] = nil
            local q1, d1 = GM.Trade.QuestReq(10566)
            _DONE_QUESTS[2851] = true
            local q2, d2 = GM.Trade.QuestReq(10566)
            return q1, d1, q2, d2
        end)()
    """)
    assert wl_q_no == "Wild Leather Boots" and wl_done_no is False, (wl_q_no, wl_done_no)
    assert wl_q_yes == "Wild Leather Boots" and wl_done_yes is True, (wl_q_yes, wl_done_yes)

    # 4. TradePlan.LevelPlan respects authoritative req=260 even with stale r.req=200
    # AND respects specialization gates (never picks unlearned Goblin Rocket Boots 8895
    # without Goblin Engineer 20222).
    lua.execute("""
        GM.Price = function(k, id)
            if k == "dbmarket" or k == "dbminbuyout" then return 100 end
            if k == "dbregionsalerate" then return 100 end
        end
    """)
    plan_250 = lua.eval("""
        (function()
            local p = GM.Trade.LevelPlan("firstaid", 250, 255)
            return p and p.steps and #p.steps or 0
        end)()
    """)
    assert plan_250 == 0, f"LevelPlan 250->255 should not use Runecloth Bandage (req 260), got {plan_250} steps"
    plan_260 = lua.eval("""
        (function()
            local p = GM.Trade.LevelPlan("firstaid", 260, 265)
            return p and p.steps and p.steps[1] and p.steps[1].recipeID or nil
        end)()
    """)
    assert plan_260 == 18629, f"LevelPlan 260->265 expected 18629, got {plan_260}"

    plan_eng_no_spec = lua.eval("""
        (function()
            _KNOWN_SPELLS = {}
            local p = GM.Trade.LevelPlan("engineering", 225, 226)
            return p and p.steps and #p.steps or 0
        end)()
    """)
    assert plan_eng_no_spec == 0, (
        f"LevelPlan engineering 225->226 picked spec-gated 8895 without Goblin Engineer: {plan_eng_no_spec} steps"
    )
    plan_eng_with_spec = lua.eval("""
        (function()
            _KNOWN_SPELLS = { [20222] = true }
            local p = GM.Trade.LevelPlan("engineering", 225, 226)
            return p and p.steps and p.steps[1] and p.steps[1].recipeID or nil
        end)()
    """)
    assert plan_eng_with_spec == 8895, (
        f"LevelPlan engineering 225->226 with Goblin Engineer expected 8895, got {plan_eng_with_spec}"
    )

    return "C.List 260/290/225, CraftingUI det250+det260, LevelPlan 250/260 ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default=None, help="git ref to test (default: working tree)")
    args = ap.parse_args()

    label = args.ref or "working-tree"
    print(f"=== test_recipe_reqs ({label}) ===")
    msg = check_data_artifacts(args.ref)
    print(f"  [PASS] data: {msg}")
    for name, rt in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        msg = check_lua_runtime(rt, args.ref)
        print(f"  [PASS] {name}: {msg}")


if __name__ == "__main__":
    main()
