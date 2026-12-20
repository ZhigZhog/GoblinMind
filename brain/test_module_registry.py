#!/usr/bin/env python3
"""Exercise GM.Module registration contract, host registries, and deferred replay."""

import argparse
import re
import sys
import unittest

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import ADDON, ROOT, STUB, WIDGETS
from test_lkeys import MIND, SETUP, UI, read


REF = None
EXAMPLE = ROOT / "examples/GoblinMind_Example"


def load_file(lua, name):
    src = read(f"{ADDON}/{name}.lua", REF)
    lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{name}.lua")


def boot_companion_host(runtime):
    lua = runtime.LuaRuntime()
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute(read(f"brain/sim/{name}", REF))
    missing = []
    lua.globals().record_missing = missing.append
    lua.execute(SETUP)
    ui_files = re.findall(r'<Script file="([^"]+)"', read(UI + "embeds.xml", REF))
    mind_files = [line for line in read(MIND + "GoblinMind.toc", REF).splitlines()
                  if line.endswith(".lua")]
    for folder, files in ((UI, ui_files), (MIND, mind_files)):
        for name in files:
            path = folder + name.replace("\\", "/")
            args = ("GoblinMind", lua.globals().GM) if folder == MIND else ()
            lua.execute(read(path, REF), *args, name=f"@{path}")
    lua.execute('fire_event("ADDON_LOADED", "GoblinMind")')
    return lua, missing


class ModuleRegistryTest(unittest.TestCase):
    def test_external_api_version_refuses_before_any_extension(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute("GM.Cmd, GM.Options, GM.RegisterLocale, GM.Tooltip = nil, nil, nil, nil")
                load_file(lua, "Core/ViewMgr")
                lua.execute(r"""
                local M = GM.Module
                assert(M.API_VERSION == 1, "expected a numbered public module API")
                local warnings = {}
                GM.CC = function() return "" end
                GM.Print = function(msg) warnings[#warnings + 1] = msg end
                local legacy = { id = "legacy" }
                assert(M.Register(legacy) == legacy)
                local original = { id = "companion.versioned", apiVersion = 1 }
                assert(M.Register(original) == original)
                local rev = M.TabRev()
                local dispatched = 0
                local function hook() dispatched = dispatched + 1 end
                local kinds = { "cmd", "options", "tooltips", "locale", "init" }
                local function reject(version)
                    local result, reason = M.Register({
                        id = original.id, apiVersion = version, label = "REJECTED",
                        view = { Show = hook },
                        commands = { { "refusedcmd", hook } },
                        options = { tuning = {
                            { key = "companion.refused", label = "Refused", group = "Refused",
                              min = 0, default = 1, max = 2 },
                        } },
                        tooltips = hook, locale = { ["Refused"] = "Refused" }, init = hook,
                    })
                    assert(result == nil and reason == "api_version_mismatch")
                    local warning = warnings[#warnings]
                    assert(warning:find(original.id, 1, true))
                    assert(warning:find("requires API version " .. tostring(version), 1, true))
                    assert(warning:find("supports 1. Registration refused.", 1, true))
                    assert(M.Get(original.id) == original and #M.List() == 2)
                    assert(M.TabRev() == rev and #M.Tabs() == 0 and GM.View.Def(original.id) == nil)
                    for _, kind in ipairs(kinds) do assert(M.PendingCount(kind) == 0, kind) end
                end
                reject(0)
                for _, kind in ipairs(kinds) do M.AttachHost(kind, hook) end
                reject(2)
                reject("1")
                reject(1.5)
                reject(false)
                assert(dispatched == 0 and #warnings == 5)
                """)

    def test_public_v1_surface_matches_guide(self):
        guide = (ROOT / "docs/companion-addons.md").read_text(encoding="utf-8")
        source = read(f"{MIND}Core/ViewMgr.lua", REF)
        register = source.split("function M.Register(spec)", 1)[1].split("function M.Get", 1)[0]
        tabs = source.split("function M.Tabs()", 1)[1].split("-- Auto-attach", 1)[0]
        spec_fields = set(re.findall(r"\bspec\.(\w+)", register))
        spec_fields.update(re.findall(r"\bs\.(\w+)", tabs))
        spec_fields.discard("_seq")
        documented = {}
        for kind, name in re.findall(r"(?m)^\| (Function|Value|Spec) \| `([\w.]+)` \|", guide):
            documented.setdefault(kind, []).append(name.removeprefix("GM."))

        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua, _ = boot_companion_host(runtime)
                gm = lua.globals().GoblinMind
                surface = gm.Module._PublicV1
                self.assertIsNotNone(surface, "expected an enumerable public v1 contract")
                for heading, key in (("Function", "functions"), ("Value", "values"), ("Spec", "spec")):
                    self.assertCountEqual(documented[heading], list(surface[key].values()))
                self.assertEqual(spec_fields, set(surface.spec.values()))
                for path in surface.functions.values():
                    self.assertEqual(lua.eval(f"type(GoblinMind.{path})"), "function", path)
                for path in surface["values"].values():
                    self.assertEqual(lua.eval(f"GoblinMind.{path}"), 1, path)

    def test_companion_example_loads_outside_the_host(self):
        toc = (EXAMPLE / "GoblinMind_Example.toc").read_text(encoding="utf-8").splitlines()
        self.assertIn("## Dependencies: GoblinMind", toc)
        self.assertFalse(any(line.startswith("## SavedVariables") for line in toc))
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua, missing = boot_companion_host(runtime)
                ns = lua.table()
                for name in toc:
                    if name.endswith(".lua"):
                        lua.execute((EXAMPLE / name).read_text(encoding="utf-8"),
                                    EXAMPLE.name, ns, name=f"@{name}")
                lua.execute(r"""
                local GM = GoblinMind
                local host, title = CreateFrame("Frame", nil, UIParent),
                    UIParent:CreateFontString()
                host:SetWidth(1600)
                title:SetText("GoblinMind")
                GM.Dashboard.AddTabs(host, title, "dash")
                local tab
                for _, b in ipairs(host._gmTabs) do
                    local text = b.text:GetText()
                    if text == "Companion Example" or text == "EX" then tab = b end
                end
                assert(tab, "companion tab missing after startup registration")
                tab:Click()
                local frame = assert(GoblinMindCompanionExampleFrame)
                assert(find_text(frame, "Example value: 3"))
                frame:Hide()
                SlashCmdList.GOBLINMIND("companionexample")
                assert(frame:IsShown(), "companion slash command did not show the view")

                GM.Settings.Show()
                local settings = ui_state(GM.Settings.Refresh)
                settings.tabs.btns.tuning:Click()
                assert(find_text(settings.frame, "Companion example"))
                assert(find_text(settings.frame, "Example value"))
                local edit
                for _, row in ipairs(settings.tabStates.tuning) do
                    if row.key == "goblinmind.example.sample" then edit = row.edit end
                end
                assert(edit and edit:IsVisible() and edit:GetText() == "3"
                    and edit._scripts.OnEnterPressed, "missing example Tuning editor")
                edit:SetText("4.5")
                edit._scripts.OnEnterPressed(edit)
                assert(GM.Options.TuningValue("goblinmind.example.sample") == 4.5)
                SlashCmdList.GOBLINMIND("companionexample")
                assert(find_text(frame, "Example value: 4.5"))
                """)
                self.assertEqual(missing, [], "unregistered companion or host locale keys")

    def test_stub_registration_adds_tab_and_switches(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(WIDGETS)
                lua.execute(r"""
                SlashCmdList = {}
                local create = CreateFrame
                function CreateFrame(...)
                    local f = create(...)
                    f.SetParent = function() end
                    return f
                end
                GM.MakeFontString = CreateFrame
                GM.RGB = function(k) return 1, 1, 1 end
                GM.Widgets.Tip = function(b, lines) b.tip = lines end
                """)
                for mod in ("Core/Time", "Core/Core", "Core/Model", "Core/ViewMgr", "Ledger/Dashboard"):
                    load_file(lua, mod)
                lua.execute(r"""
                local shown = {}
                local function makeView(id)
                    return {
                        Show = function() shown[id] = true end,
                        Hide = function() shown[id] = false end,
                        Toggle = function() shown[id] = not shown[id] end,
                        Refresh = function() end,
                        IsShown = function() return shown[id] == true end,
                    }
                end

                -- Register an out-of-order core tab + a contextual (non-tab) module
                GM.Module.Register({
                    id = "settings", label = "SETTINGS", short = "SET", order = 110,
                    hint = "Adjust GoblinMind preferences.",
                    class = "exclusive",
                    view = makeView("settings"),
                })
                GM.Module.Register({
                    id = "groups", label = "GROUPS", short = "GRPS", order = 30,
                    hint = "Organize items and assign operations.",
                    class = "exclusive",
                    view = makeView("groups"),
                })
                GM.Module.Register({
                    id = "ah", class = "contextual",
                    view = makeView("ah"),
                })

                -- Register a temporary stub module through the public API
                GM.Module.Register({
                    id = "stub_tab", label = "STUB", short = "STB",
                    hint = "Temporary stub module.",
                    class = "exclusive",
                    view = makeView("stub_tab"),
                })

                local tabs = GM.Module.Tabs()
                local ids = {}
                for i, t in ipairs(tabs) do ids[i] = t.id end
                -- Expected order: dash(10), plan(20), groups(30), stub_tab(100+seq), settings(110)
                -- Wait: stub_tab has default order 100 + seq (seq=6 -> 106), before settings(110)
                assert(#tabs == 5, "expected 5 tabs (ah excluded), got " .. #tabs)
                assert(ids[1] == "dash" and ids[2] == "plan" and ids[3] == "groups")
                local hasStub, hasAH = false, false
                for _, id in ipairs(ids) do
                    if id == "stub_tab" then hasStub = true end
                    if id == "ah" then hasAH = true end
                end
                assert(hasStub, "stub_tab must appear in GM.Module.Tabs()")
                assert(not hasAH, "contextual module without label must not appear in tabs")

                local host, title = CreateFrame(), CreateFrame()
                host.GetWidth = function() return 1000 end
                title:SetText("GOBLINMIND")
                GM.Dashboard.AddTabs(host, title, "dash")
                assert(#host._gmTabs == 5)

                local stubBtn
                for _, b in ipairs(host._gmTabs) do
                    if b.text:GetText() == "STUB" then stubBtn = b end
                end
                assert(stubBtn, "tab bar did not render STUB button")
                assert(stubBtn.tip[1] == "STUB" and stubBtn.tip[2] == "Temporary stub module.")

                -- Open contextual ah + exclusive groups, then click STUB tab
                GM.View.Show("ah")
                GM.View.Show("groups")
                stubBtn._scripts.OnClick()
                assert(GM.View.IsShown("stub_tab") == true, "STUB tab click should show stub_tab")
                assert(GM.View.IsShown("groups") == false, "exclusive groups should hide on switch")
                assert(GM.View.IsShown("ah") == true, "contextual ah must survive switch")

                -- Adding another tab later rebuilds even for the same currentKey
                GM.Module.Register({
                    id = "stub_tab_2", label = "STUB2",
                    view = makeView("stub_tab_2"),
                })
                GM.Dashboard.AddTabs(host, title, "dash")
                assert(#host._gmTabs == 6, "tab bar should rebuild when TabRev increments")
                """)

    def test_deferred_queue_and_host_replay(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                SlashCmdList = {}
                -- Clear any pre-stubbed hosts so we truly test deferred queueing
                -- when Time + ViewMgr load BEFORE Core, Model, Locale, Tooltip.
                GM.Cmd = nil
                GM.Options = nil
                GM.RegisterLocale = nil
                GM.Tooltip = nil
                """)
                load_file(lua, "Core/Time")
                load_file(lua, "Core/ViewMgr")
                lua.execute(r"""
                local log = {}
                local earlyCmdArg
                local earlyAliasCalled = false
                local initCalls = 0
                local tipCalls = 0

                -- Register before ANY extension host is attached
                GM.Module.Register({
                    id = "early_mod",
                    label = "EARLY",
                    commands = {
                        { "goblin earlycmd", function(arg)
                            earlyCmdArg = arg
                            log[#log + 1] = "cmd:earlycmd"
                        end, true },
                        { { "e1", "e2" }, function()
                            earlyAliasCalled = true
                            log[#log + 1] = "cmd:alias"
                        end },
                    },
                    options = {
                        page = "general",
                        fields = {
                            {
                                label = "Early toggle", kind = "bool", order = 50,
                                get = function() return true end,
                                set = function() end,
                            },
                        },
                    },
                    tooltips = function(b, itemID, stack)
                        tipCalls = tipCalls + 1
                        b:AddLine("Early Tip", tostring(itemID))
                    end,
                    locale = { ["Early Key"] = "Early Text" },
                    init = function()
                        initCalls = initCalls + 1
                        log[#log + 1] = "init:early_mod"
                    end,
                })

                assert(GM.Module.PendingCount("cmd") == 2)
                assert(GM.Module.PendingCount("options") == 1)
                assert(GM.Module.PendingCount("tooltips") == 1)
                assert(GM.Module.PendingCount("locale") == 1)
                assert(GM.Module.PendingCount("init") == 1)
                assert(initCalls == 0, "init must wait until ADDON_LOADED")

                -- Expose state for checks after loading hosts
                _TEST = {
                    get = function()
                        return earlyCmdArg, earlyAliasCalled, initCalls, tipCalls
                    end,
                }
                """)

                # Now load Core + Model (attaches cmd and options hosts)
                load_file(lua, "Core/Core")
                load_file(lua, "Core/Model")
                lua.execute(r"""
                assert(GM.Module.PendingCount("cmd") == 0, "Core should drain cmd queue")
                assert(GM.Module.PendingCount("options") == 0, "Model should drain options queue")

                -- Commands dispatch through GM.CmdRun
                GM.CmdRun("earlycmd hello world")
                GM.CmdRun("e2")
                local arg, alias, initCalls, _ = _TEST.get()
                assert(arg == "hello world", "expected 'hello world', got " .. tostring(arg))
                assert(alias == true, "alias e2 should dispatch")
                assert(initCalls == 0, "init still waits for ADDON_LOADED")

                -- Options registered into GM.Options
                local opts = GM.Options.For("general")
                local foundOpt = false
                for _, o in ipairs(opts) do
                    if o.label == "Early toggle" then foundOpt = true end
                end
                assert(foundOpt, "queued option should replay into GM.Options")

                -- Attach locale host and verify replay
                local locStore = {}
                GM.Module.AttachHost("locale", function(l)
                    for k, v in pairs(l.strings) do locStore[k] = v end
                end)
                assert(GM.Module.PendingCount("locale") == 0)
                assert(locStore["Early Key"] == "Early Text")

                -- Attach tooltips host and verify replay
                local tipRegistered = {}
                GM.Module.AttachHost("tooltips", function(t)
                    tipRegistered[#tipRegistered + 1] = t
                end)
                assert(GM.Module.PendingCount("tooltips") == 0)
                assert(#tipRegistered == 1 and tipRegistered[1].id == "early_mod")
                local lines = {}
                tipRegistered[1].fn({ AddLine = function(_, l, r) lines[#lines + 1] = l .. ":" .. r end }, 2589, false)
                assert(lines[1] == "Early Tip:2589")

                -- Fire ADDON_LOADED on Core's frame -> drains init queue
                GM.frame._scripts.OnEvent(GM.frame, "ADDON_LOADED", "GoblinMind")
                assert(GM.Module.PendingCount("init") == 0)
                local _, _, initAfter, _ = _TEST.get()
                assert(initAfter == 1, "init should run once on ADDON_LOADED")

                -- Late registration after ADDON_LOADED runs init immediately
                local lateInit = 0
                GM.Module.Register({
                    id = "late_mod",
                    init = function() lateInit = lateInit + 1 end,
                })
                assert(lateInit == 1, "post-load registration should invoke init immediately")
                """)

    def test_viewmgr_class_semantics(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                load_file(lua, "Core/Time")
                load_file(lua, "Core/ViewMgr")
                lua.execute(r"""
                local shown = {}
                local function reg(id, class)
                    GM.Module.Register({
                        id = id, class = class,
                        view = {
                            Show = function() shown[id] = true end,
                            Hide = function() shown[id] = false end,
                            IsShown = function() return shown[id] == true end,
                        },
                    })
                end
                reg("ex1", "exclusive")
                reg("ex2", "exclusive")
                reg("p1", "peer")
                reg("p2", "peer")
                reg("ctx", "contextual")
                reg("pin", "pinned")
                reg("m1", "mode")

                GM.View.Show("ctx")
                GM.View.Show("pin")
                GM.View.Switch("ex1")
                assert(shown.ex1 and shown.ctx and shown.pin)

                -- Switching to a peer hides exclusive, keeps contextual/pinned
                GM.View.Switch("p1")
                assert(not shown.ex1 and shown.p1 and shown.ctx and shown.pin)

                -- Switching to a second peer keeps first peer open
                GM.View.Switch("p2")
                assert(shown.p1 and shown.p2 and shown.ctx and shown.pin)

                -- Switching to mode disturbs nothing
                GM.View.Switch("m1")
                assert(shown.p1 and shown.p2 and shown.m1 and shown.ctx and shown.pin)

                -- Switching to exclusive hides peers, keeps contextual/pinned
                GM.View.Switch("ex2")
                assert(shown.ex2 and not shown.p1 and not shown.p2 and shown.ctx and shown.pin)
                """)

    def test_multiple_tooltip_providers_per_module(self):
        """Regression: a module with multiple tooltip providers keeps all of them."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                SlashCmdList = {}
                GM.Tooltip = nil
                GM.RGB = function() return 1, 1, 1 end
                GM.DataAge = function() return 0 end
                GM.RealmAge = function() return 0 end
                GM.AH = { BookAge = function() return 0 end, BookLive = function() return false end }
                GM.Groups = { OP_TYPES = {}, ItemGroup = function() return nil end }
                GM.ItemEntry = function() return nil end
                GM.XEntry = function() return nil end
                GM.VendorSellPrice = function() return nil end
                GM.TSMMarket = function() return nil end
                GM.StackSize = function() return 1 end
                GM.ItemStackSize = function() return 1 end
                GM.Inventory = { Count = function() return { total = 0 } end, Summary = function() return nil end }
                GM.Crafting = {}
                GM.Destroying = {}
                GM.Drops = {}
                GM.Pricing = { Eval = function() return nil end }
                GM.Ledger = { Stats = function() return nil end }
                GM.History = {}
                GM.Shopping = {}
                GM.Sniper = {}
                GM.Auctioning = {}
                GM.Vendoring = {}
                GM.Venue = {}
                GM.Reset = {}
                GM.Orders = {}
                GM.Writs = {}
                GM.Gather = {}
                IsShiftKeyDown = function() return false end
                IsAltKeyDown = function() return false end
                IsControlKeyDown = function() return false end
                Enum = { TooltipDataType = { Item = 0 } }
                local postHook
                TooltipDataProcessor = {
                    AddTooltipPostCall = function(_, fn) postHook = fn end,
                }
                local lines = {}
                GameTooltip = CreateFrame()
                GameTooltip.AddLine = function(_, text) lines[#lines + 1] = tostring(text) end
                GameTooltip.AddDoubleLine = function(_, l, r)
                    lines[#lines + 1] = tostring(l) .. "=" .. tostring(r)
                end
                GameTooltip.Show = function() end
                _TT_TEST = {
                    trigger = function(id)
                        lines = {}
                        postHook(GameTooltip, { id = id })
                        return lines
                    end,
                }
                """)
                for mod in ("Core/Time", "Core/Model", "Core/ViewMgr"):
                    load_file(lua, mod)
                lua.execute(r"""
                local calls = {}
                GM.Module.Register({
                    id = "multi_tip",
                    tooltips = {
                        function(b, id)
                            calls[#calls + 1] = "p1:" .. id
                            b:AddTextLine("P1", tostring(id))
                        end,
                        function(b, id)
                            calls[#calls + 1] = "p2:" .. id
                            b:AddTextLine("P2", tostring(id))
                        end,
                        function(b, id)
                            calls[#calls + 1] = "p3:" .. id
                            b:AddTextLine("P3", tostring(id))
                        end,
                    },
                })
                -- Register a real module whose literal id matches the old synthetic
                -- "multi_tip#1" pattern — must not collide with multi_tip's slot 1
                GM.Module.Register({
                    id = "multi_tip#1",
                    tooltips = function(b, id)
                        calls[#calls + 1] = "hash1:" .. id
                        b:AddTextLine("HASH1", tostring(id))
                    end,
                })
                assert(GM.Module.PendingCount("tooltips") == 4)
                _TT_CALLS = calls
                """)
                # Now load real System/Tooltip.lua — replays all 4 providers without collision
                load_file(lua, "System/Tooltip")
                lua.execute(r"""
                assert(GM.Module.PendingCount("tooltips") == 0)
                GM.Tooltip.SetOption("embeddedTooltip", nil, true)
                local out = _TT_TEST.trigger(2589)
                assert(#_TT_CALLS == 4, "expected all 4 providers to run, got " .. #_TT_CALLS)
                assert(_TT_CALLS[1] == "p1:2589" and _TT_CALLS[2] == "p2:2589"
                    and _TT_CALLS[3] == "p3:2589" and _TT_CALLS[4] == "hash1:2589")
                local joined = table.concat(out, "|")
                assert(joined:find("P1=2589", 1, true), "missing P1 line: " .. joined)
                assert(joined:find("P2=2589", 1, true), "missing P2 line: " .. joined)
                assert(joined:find("P3=2589", 1, true), "missing P3 line: " .. joined)
                assert(joined:find("HASH1=2589", 1, true), "missing HASH1 line: " .. joined)

                -- Re-registering updates each indexed provider in place without duplicating
                -- and leaves module "multi_tip#1" intact
                GM.Module.Register({
                    id = "multi_tip",
                    tooltips = {
                        function(b, id) b:AddTextLine("P1v2", tostring(id)) end,
                        function(b, id) b:AddTextLine("P2v2", tostring(id)) end,
                        function(b, id) b:AddTextLine("P3v2", tostring(id)) end,
                    },
                })
                local out2 = _TT_TEST.trigger(2589)
                local j2 = table.concat(out2, "|")
                assert(j2:find("P1v2=2589", 1, true) and j2:find("P2v2=2589", 1, true) and j2:find("P3v2=2589", 1, true))
                assert(j2:find("HASH1=2589", 1, true), "multi_tip#1 provider must survive multi_tip re-registration")
                assert(not j2:find("P1=2589", 1, true), "stale P1 should be replaced in place")
                """)

    def test_throwing_init_and_attach_host_recovery(self):
        """Regression: throwing init/host callback must not drop remaining queued callbacks."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                SlashCmdList = {}
                GM.Cmd = nil
                GM.Options = nil
                GM.RegisterLocale = nil
                GM.Tooltip = nil
                """)
                load_file(lua, "Core/Time")
                load_file(lua, "Core/ViewMgr")
                load_file(lua, "Core/Core")
                lua.execute(r"""
                -- 1) Under Core's ADDON_LOADED init host, a throwing module init logs
                --    the error and still invokes all remaining healthy init callbacks.
                local ran = {}
                GM.Module.Register({
                    id = "init_ok_1",
                    init = function() ran[#ran + 1] = "ok1" end,
                })
                GM.Module.Register({
                    id = "init_bad",
                    init = function()
                        ran[#ran + 1] = "bad"
                        error("boom_init")
                    end,
                })
                GM.Module.Register({
                    id = "init_ok_2",
                    init = function() ran[#ran + 1] = "ok2" end,
                })
                assert(GM.Module.PendingCount("init") == 3)
                GM.frame._scripts.OnEvent(GM.frame, "ADDON_LOADED", "GoblinMind")
                assert(GM.Module.PendingCount("init") == 0)
                assert(#ran == 3 and ran[1] == "ok1" and ran[2] == "bad" and ran[3] == "ok2",
                    "expected ok1,bad,ok2; got " .. table.concat(ran, ","))
                local sawErr = false
                for _, line in ipairs(GM.log) do
                    if line:find("boom_init", 1, true) then sawErr = true end
                end
                assert(sawErr, "expected init error to be logged via GM.Print")

                -- 2) Under an unprotected host passed directly to AttachHost, a throw
                --    keeps the uninvoked tail in the queue so retry replays healthy items.
                local hostRan = {}
                GM.Module.Register({
                    id = "opt_1",
                    options = { fields = { { label = "A", kind = "bool" } } },
                })
                GM.Module.Register({
                    id = "opt_bad",
                    options = { fields = { { label = "BAD", kind = "bool" } } },
                })
                GM.Module.Register({
                    id = "opt_2",
                    options = { fields = { { label = "B", kind = "bool" } } },
                })
                assert(GM.Module.PendingCount("options") == 3)
                local function flakyHost(o)
                    hostRan[#hostRan + 1] = o.def.label
                    if o.def.label == "BAD" then error("host_boom") end
                end
                local ok, err = pcall(GM.Module.AttachHost, "options", flakyHost)
                assert(not ok and tostring(err):find("host_boom", 1, true))
                assert(GM.Module.PendingCount("options") == 1,
                    "uninvoked item B must remain pending after throw")
                -- New registration before retry must queue behind retained tail B (never ACB)
                GM.Module.Register({
                    id = "opt_3",
                    options = { fields = { { label = "C", kind = "bool" } } },
                })
                assert(GM.Module.PendingCount("options") == 2,
                    "new registration C must queue behind retained tail B")
                assert(#hostRan == 2, "C must not run ahead of retained tail B")
                -- Retry replays remaining healthy callbacks in strict FIFO order: B then C
                GM.Module.AttachHost("options", flakyHost)
                assert(GM.Module.PendingCount("options") == 0)
                assert(#hostRan == 4 and hostRan[1] == "A" and hostRan[2] == "BAD"
                    and hostRan[3] == "B" and hostRan[4] == "C",
                    "expected A,BAD,B,C; got " .. table.concat(hostRan, ","))
                """)

    def test_reentrant_registration_preserves_fifo_order(self):
        """Regression: re-entrant registration during queue replay runs A,B,C not A,C,B."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                GM.Cmd = nil
                GM.Options = nil
                GM.RegisterLocale = nil
                GM.Tooltip = nil
                """)
                load_file(lua, "Core/Time")
                load_file(lua, "Core/ViewMgr")
                lua.execute(r"""
                local order = {}
                GM.Module.Register({
                    id = "mod_a",
                    init = function()
                        order[#order + 1] = "A"
                        GM.Module.Register({
                            id = "mod_c",
                            init = function()
                                order[#order + 1] = "C"
                            end,
                        })
                    end,
                })
                GM.Module.Register({
                    id = "mod_b",
                    init = function()
                        order[#order + 1] = "B"
                    end,
                })
                assert(GM.Module.PendingCount("init") == 2)
                GM.Module.AttachHost("init", function(m) m.fn() end)
                assert(GM.Module.PendingCount("init") == 0)
                assert(#order == 3 and order[1] == "A" and order[2] == "B" and order[3] == "C",
                    "expected FIFO A,B,C; got " .. table.concat(order, ","))

                -- Also verify re-entrant registration from the last queued item
                local order2 = {}
                GM.Module.Register({
                    id = "loc_a",
                    locale = { a = "1" },
                })
                GM.Module.AttachHost("locale", function(l)
                    order2[#order2 + 1] = l.id
                    if l.id == "loc_a" then
                        GM.Module.Register({ id = "loc_b", locale = { b = "2" } })
                    end
                end)
                assert(GM.Module.PendingCount("locale") == 0)
                assert(#order2 == 2 and order2[1] == "loc_a" and order2[2] == "loc_b",
                    "expected loc_a,loc_b; got " .. table.concat(order2, ","))
                """)

    def test_help_command_list_preserves_pre_migration_order(self):
        """Regression: /goblin help and ? preserve pre-#277 command order."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""SlashCmdList = {}""")
                for mod in ("Core/Time", "Core/Core", "Core/Model", "Core/ViewMgr",
                            "Ledger/module", "AH/module", "Craft/module", "Ops/module",
                            "Vendor/module", "Gather/module", "Bank/module",
                            "Commerce/module", "Plan/module", "System/module"):
                    load_file(lua, mod)
                lua.execute(r"""
                -- Register migrated module commands in arbitrary UI-package order
                -- (reverse of Core.lua's original order)
                local noop = function() end
                local migrated = {
                    { "tasks", { { "tasks", noop, true } } },
                    { "sniper", { { "snip", noop, true } } },
                    { "mail", { { "mail", noop, true } } },
                    { "gbank", { { "gbank", noop, true } } },
                    { "bank", { { "bank", noop, true } } },
                    { "dash", { { { "dash", "home", "budget" }, noop, true } } },
                    { "auctions", { { { "auctions", "myauctions" }, noop, true } } },
                    { "ah", { { "ah", noop } } },
                    { "overview", { { { "ledger", "overview" }, noop, true } } },
                    { "settings", { { { "sett", "options" }, noop, true } } },
                    { "xscan", { { { "xscan", "arb" }, noop, true } } },
                    { "destroy", { { "destroy", noop, true } } },
                    { "orders", { { { "orders", "writs", "writ" }, noop, true } } },
                    { "crafting", { { "crafts", noop, true } } },
                    { "ops", { { { "ops", "operations" }, noop, true } } },
                    { "groups", { { "groups", noop, true } } },
                    { "late_tape", { { "tape", noop } } },
                    { "late_mm", { { "mmdebug", noop } } },
                    { "late_map", { { "mapdebug", noop } } },
                    { "custom_mod", { { "zcustom", noop } } },
                }
                for _, m in ipairs(migrated) do
                    GM.Module.Register({ id = m[1], commands = m[2] })
                end

                local list = GM.CmdList()
                local expected_core_prefix = {
                    "plan", "bug", "status", "lkeys", "lstrict", "meshprobe",
                    "backend", "onboard", "import", "fontdump", "api", "options",
                    "minimap", "groups", "ops", "operations", "crafts",
                    "craftdebug", "craftpurge", "craftprobe", "codprobe",
                    "help — command list", "? — command list",
                    "orders", "writs", "writ", "board ", "deprobe", "perf",
                    "tsclose", "crafttrace", "owndump", "ahfaction", "void",
                    "cancelprobe", "fontcheck", "warehouse", "warehouse",
                    "bankdebug", "destroy", "xscan", "arb", "destroydemo",
                    "sett", "options", "ledger", "overview", "ah", "auctions",
                    "myauctions", "dash", "home", "budget", "vendor", "bank",
                    "gbank", "mail", "snip", "intel", "tasks", "uidump",
                    "ahdump", "bags", "inv", "ledger ", "price",
                    "autoscan", "autosc",
                    "mapdebug", "mmdebug",
                    "gatherreset", "farmreset", "gatherimport", "glimport",
                    "gatherlog", "farmlog", "gatherdebug", "navdebug",
                    "gather", "farm",
                    "tape", "zcustom",
                }
                assert(#list == #expected_core_prefix,
                    "length mismatch: got " .. #list .. " expected " .. #expected_core_prefix)
                for i, want in ipairs(expected_core_prefix) do
                    local got = list[i]:gsub(" — .*$", "")
                    local wantName = want:gsub(" — .*$", "")
                    assert(got == wantName,
                        string.format("entry #%d: got %q, expected %q", i, tostring(list[i]), want))
                end
                """)

    def test_settings_general_row_order_matches_pre_migration(self):
        """Regression: Settings General same-column row order matches pre-#277 (aa8bc82)."""
        import re

        toc = (ROOT / ADDON / "GoblinMind.toc").read_text(encoding="utf-8")
        toc_files = [
            ln.strip().replace("\\", "/")
            for ln in toc.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        real_opts = []
        for rel in toc_files:
            src = (ROOT / ADDON / rel).read_text(encoding="utf-8")
            for m in re.finditer(r'GM\.Options\.Register\(\s*"general"\s*,\s*\{([^}]+)\}', src, re.S):
                body = m.group(1)
                lbl = re.search(r'label\s*=\s*"([^"]+)"', body)
                col = re.search(r"col\s*=\s*(\d+)", body)
                ord_ = re.search(r"order\s*=\s*(\d+)", body)
                if lbl:
                    real_opts.append((lbl.group(1), int(col.group(1)) if col else 1, int(ord_.group(1)) if ord_ else 99))
            for m in re.finditer(r'options\s*=\s*\{(.*?)\n\t\},', src, re.S):
                block = m.group(1)
                fields = re.search(r'\bfields\s*=\s*\{(.*?)\n\t\t\},', block, re.S)
                if not fields:
                    continue
                pm = re.search(r'page\s*=\s*"([^"]+)"', block)
                if pm and pm.group(1) != "general":
                    continue
                for fm in re.finditer(r'label\s*=\s*"([^"]+)"(.*?)(?=label\s*=|\Z)', fields.group(1), re.S):
                    rest = fm.group(2)
                    col = re.search(r"col\s*=\s*(\d+)", rest)
                    ord_ = re.search(r"order\s*=\s*(\d+)", rest)
                    real_opts.append((fm.group(1), int(col.group(1)) if col else 1, int(ord_.group(1)) if ord_ else 99))

        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                for mod in ("Core/Time", "Core/Model", "Core/ViewMgr"):
                    load_file(lua, mod)
                reg = lua.eval(r"""
                function(label, col, order)
                    GM.Options.Register("general", {
                        label = label, kind = "bool", col = col, order = order,
                        get = function() return false end, set = function() end,
                    })
                end
                """)
                for label, col, order in real_opts:
                    reg(label, col, order)
                lua.execute(r"""
                local opts = GM.Options.For("general")
                table.sort(opts, function(a, b)
                    local oa, ob = a.order or 99, b.order or 99
                    if oa ~= ob then return oa < ob end
                    return (a._seq or 0) < (b._seq or 0)
                end)

                local col1, col2 = {}, {}
                for _, d in ipairs(opts) do
                    if d.col == 2 then col2[#col2 + 1] = d.label
                    else col1[#col1 + 1] = d.label end
                end

                local want1 = {
                    "Risk budget (% of gold)",
                    "Min profit margin (%)",
                    "Max days to clear",
                    "Data stale after (sec)",
                    "Yell memory (min)",
                    "Auto-scan while AH open",
                    "Market item autoscan",
                    "Hide unlearned recipes",
                    "Craft queue horizon (days)",
                    "Neutral AH (Blackwater)",
                    "Language",
                }
                local want2 = {
                    "Minimap button",
                    "Show beside tooltip",
                    "Show on modifier",
                    "Price format",
                    "Trade-yell listener",
                    "Task list window",
                    "First-run guide",
                }
                assert(#col1 == #want1, "col1 len " .. #col1 .. " ~= " .. #want1)
                for i, w in ipairs(want1) do
                    assert(col1[i] == w, "col1 #" .. i .. ": got " .. tostring(col1[i]) .. ", want " .. w)
                end
                assert(#col2 == #want2, "col2 len " .. #col2 .. " ~= " .. #want2)
                for i, w in ipairs(want2) do
                    assert(col2[i] == w, "col2 #" .. i .. ": got " .. tostring(col2[i]) .. ", want " .. w)
                end

                -- Equal-order tie-breaker stays stable by registration _seq
                GM.Options.Register("tie", { label = "First", kind = "bool", order = 5 })
                GM.Options.Register("tie", { label = "Second", kind = "bool", order = 5 })
                GM.Options.Register("tie", { label = "Third", kind = "bool", order = 5 })
                local ties = GM.Options.For("tie")
                table.sort(ties, function(a, b)
                    local oa, ob = a.order or 99, b.order or 99
                    if oa ~= ob then return oa < ob end
                    return (a._seq or 0) < (b._seq or 0)
                end)
                assert(ties[1].label == "First" and ties[2].label == "Second" and ties[3].label == "Third")
                """)

    def test_locale_collision_first_wins_and_warns(self):
        """P2: GM.RegisterLocale enforces first-wins + warning on conflicting values."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                local warnings = {}
                GM.Print = function(msg) warnings[#warnings + 1] = msg end
                _G.warnings = warnings
                """)
                load_file(lua, "Core/Theme")
                load_file(lua, "Core/GoblinUIHost")
                load_file(lua, "Core/ViewMgr")
                lua.execute(r"""
                GM._localeCollisions = {}
                GM.Module.Register({ id = "pkg:a", locale = { ["P2_KEY"] = "First Value" } })
                -- Same value again: idempotent, no warning
                GM.Module.Register({ id = "pkg:b", locale = { ["P2_KEY"] = "First Value" } })
                assert(#GM._localeCollisions == 0, "identical value should not warn")
                -- Conflicting value: first wins, warning emitted, collision recorded
                GM.Module.Register({ id = "pkg:c", locale = { ["P2_KEY"] = "Second Value" } })
                assert(GM.L("P2_KEY") == "First Value",
                    "first-wins violated: got " .. tostring(GM.L("P2_KEY")))
                assert(#GM._localeCollisions == 1, "expected 1 collision record")
                assert(GM._localeCollisions[1].key == "P2_KEY")
                assert(GM._localeCollisions[1].first == "pkg:a")
                assert(GM._localeCollisions[1].second == "pkg:c")
                assert(#warnings >= 1, "expected collision warning via GM.Print")
                """)

    def test_tuning_registry_and_settings_commit(self):
        for runtime in (lua51, luajit21):
            for model_first in (True, False):
                with self.subTest(runtime=runtime.__name__, model_first=model_first):
                    lua = runtime.LuaRuntime()
                    lua.execute(STUB)
                    lua.execute(WIDGETS)
                    if model_first:
                        for mod in ("Core/Model", "Core/ViewMgr", "Craft/module"):
                            load_file(lua, mod)
                    else:
                        for mod in ("Core/ViewMgr", "Craft/module"):
                            load_file(lua, mod)
                        assert lua.eval('GM.Module.PendingCount("options")') == 6
                        load_file(lua, "Core/Model")
                    for mod in ("System/Settings", "System/module"):
                        load_file(lua, mod)
                    lua.execute(r"""
                    GM.db = {}
                    local O = GM.Options
                    local defs = O.For("tuning")
                    local orange, yellow, green = defs[1].key, defs[2].key, defs[3].key
                    assert(#defs == 5 and orange == "craft.bandWeight.orange")
                    assert(yellow == "craft.bandWeight.yellow" and green == "craft.bandWeight.green")
                    assert(O.TuningValue(orange) == 1.25 and O.TuningValue(yellow) == 1
                        and O.TuningValue(green) == 0.5 and next(GM.db) == nil)
                    assert(not pcall(O.RegisterTuning, "pkg:other", defs[1]))
                    assert(not pcall(O.RegisterTuning, "pkg:other", {
                        key = "other.invalid", label = "invalid", group = "Other",
                        min = 0, max = 1, default = math.huge,
                    }))
                    O.RegisterTuning("pkg:craft", defs[1])
                    assert(#defs == 5 and defs[1].key == orange)
                    GM.Model.SetPref("tuning." .. orange, "bad")
                    assert(O.TuningValue(orange) == 1.25)
                    O.SetTuningValue(orange, math.huge)
                    assert(GM.Model.Pref("tuning." .. orange) == "bad")

                    local labels, fields, hints = {}, {}, {}
                    local function widget()
                        return {
                            SetPoint = function() end,
                            SetJustifyH = function() end,
                            SetWordWrap = function(self, wrap) self.wrap = wrap end,
                            ClearFocus = function() end,
                            SetText = function(self, text) self.text = text end,
                            GetText = function(self) return self.text end,
                        }
                    end
                    GM.L = function(key) return key end
                    GM.MakeFontString = function(_, _, size)
                        local fs = widget()
                        if size == 9 then hints[#hints + 1] = fs end
                        return fs
                    end
                    GM.Widgets.Panel = widget
                    GM.Widgets.FieldLabel = function(_, label) labels[#labels + 1] = label end
                    GM.Widgets.BindCommit = function(edit, commit) edit.commit = commit end
                    GM.ui = {
                        Adopt = function(_, frame) return frame end,
                        Scroll = function()
                            return { frame = widget(), content = {
                                frame = widget(),
                                Add = function(_, frame) fields[#fields + 1] = frame end,
                            } }
                        end,
                    }
                    local tab
                    for _, t in ipairs(O.Tabs()) do
                        if t.key == "tuning" then tab = t end
                    end
                    assert(tab and tab.label == "TUNING")
                    local rows = tab.build(widget(), { StackPanel = function() end })
                    assert(#rows == 5 and #fields == 6 and labels[1] == "Orange rank weight")
                    assert(rows[1].edit:GetText() == "1.25")
                    rows[1].edit:SetText("99")
                    rows[1].edit:commit()
                    assert(O.TuningValue(orange) == 5 and rows[1].edit:GetText() == "5")
                    rows[1].edit:SetText("not a number")
                    rows[1].edit:commit()
                    assert(O.TuningValue(orange) == 5 and rows[1].edit:GetText() == "5")
                    O.SetTuningValue(green, 1.5)
                    tab.refresh(rows, { tuning = {
                        [orange] = O.TuningValue(orange), [yellow] = O.TuningValue(yellow),
                        [green] = O.TuningValue(green),
                        [defs[4].key] = O.TuningValue(defs[4].key),
                        [defs[5].key] = O.TuningValue(defs[5].key),
                    } })
                    assert(rows[3].edit:GetText() == "1.5")
                    assert(hints[1]:GetText() == "0.01–5 (default 1.25)" and hints[1].wrap == false)
                    O.RegisterTuning("pkg:extra", {
                        key = "extra.range", label = "Extra", group = "Other",
                        min = -1e-8, max = 1e15, default = 1e6,
                    })
                    tab.build(widget(), { StackPanel = function() end })
                    local hint = hints[#hints]
                    assert(hint:GetText() == "-0.00000001–1000000000000000 (default 1000000)")
                    assert(hint.wrap == false)
                    """)

    def test_tuning_sweep_options_are_localized_and_drive_pricing(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute("""
                    GetItemInfo = function(id)
                        return nil, nil, 0, nil, nil, nil, nil, nil, nil, nil,
                            id == 100 and 1200000 or 1500
                    end
                """)
                for mod in ("Core/Model", "Core/GoblinUIHost", "Core/ViewMgr", "AH/module",
                            "Craft/module", "Gather/module", "Model/Pricing"):
                    load_file(lua, mod)
                lua.execute(r"""
                GM.db = {}
                local O = GM.Options
                local defs = O.For("tuning")
                local groups = {}
                for _, def in ipairs(defs) do
                    assert(O.TuningValue(def.key) == def.default, def.key)
                    groups[def.group] = true
                end
                local n = 0
                for _ in pairs(groups) do n = n + 1 end
                assert(#defs == 57 and n == 7)
                assert(GM.VendorSellPrice(99) == 1500)
                O.SetTuningValue("ah.pricing.vendorReject", 1500)
                assert(GM.VendorSellPrice(99) == nil)
                O.SetTuningValue("ah.pricing.vendorReject", 1501)
                assert(GM.VendorSellPrice(99) == 1500)
                O.SetTuningValue("ah.pricing.vendorReject", 10000000)
                assert(O.TuningValue("ah.pricing.vendorReject") == 1000000)
                assert(GM.VendorSellPrice(100) == nil)
                """)

    def test_options_tab_registry_ordering(self):
        """P2: GM.Options.RegisterTab orders package-contributed Settings tabs."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                for mod in ("Core/Model", "Core/ViewMgr", "Ledger/module", "Gather/module"):
                    load_file(lua, mod)
                lua.execute(r"""
                GM.Module.Register({
                    id = "pkg:extra",
                    options = { tab = { key = "zextra", label = "EXTRA", order = 55 } },
                })
                local tabs = GM.Options.Tabs()
                assert(#tabs == 3, "expected 3 tabs, got " .. #tabs)
                assert(tabs[1].key == "gather" and tabs[1].order == 40)
                assert(tabs[2].key == "zextra" and tabs[2].order == 55)
                assert(tabs[3].key == "chars" and tabs[3].order == 60)
                """)

    def test_packages_self_register_locale_without_collisions(self):
        """P2: all 10 package manifests merge into locale with zero collisions."""
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = runtime.LuaRuntime()
                lua.execute(STUB)
                lua.execute(r"""
                local reg = {}
                _G._registeredEnUS = reg
                local fakeLib = {
                    _internal = { themes = { default = {
                        styles = {}, fonts = {}, chrome = {}, roles = {},
                    } } },
                    RegisterTheme = function() return true end,
                    CreateContext = function()
                        return {
                            GetLocalizer = function()
                                return function(k) return reg[k] or k end
                            end,
                            Refont = function() end,
                        }
                    end,
                    RegisterLocale = function(_, owner, locale, strings)
                        if owner == "GoblinMind" and locale == "enUS" then
                            for k, v in pairs(strings) do reg[k] = v end
                        end
                    end,
                }
                LibStub = function(name)
                    if name == "GoblinUI-1.0" then return fakeLib end
                end
                """)
                for mod in ("Core/Theme", "Core/GoblinUIHost", "Core/Model", "Core/ViewMgr",
                            "Ledger/module", "AH/module", "Craft/module", "Ops/module",
                            "Vendor/module", "Gather/module", "Bank/module",
                            "Commerce/module", "Plan/module", "System/module"):
                    load_file(lua, mod)
                lua.execute(r"""
                assert(#GM._localeCollisions == 0,
                    "unexpected locale collisions: " .. #GM._localeCollisions)
                -- Spot-check Core + package-exclusive keys
                assert(_registeredEnUS["AUCTIONS"] == "AUCTIONS")
                assert(_registeredEnUS["GATHERING"] == "GATHERING")
                assert(_registeredEnUS["SETTINGS"] == "SETTINGS")
                assert(_registeredEnUS["SUBTREE"] == "SUBTREE")
                -- Restored Settings tab-ID keys must stay explicitly registered in enUS
                for _, k in ipairs({ "chars", "gather", "general", "profile", "ticker", "tooltips",
                        "tuning", "TUNING", "%s–%s (default %s)", "Crafting — Profession leveling",
                        "Orange rank weight", "Yellow rank weight", "Green rank weight" }) do
                    assert(_registeredEnUS[k] == k,
                        "expected enUS locale key to be registered: " .. k)
                end
                """)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ref", help="read host addon sources from this git ref")
    args, remaining = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)
