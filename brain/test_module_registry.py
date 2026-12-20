#!/usr/bin/env python3
"""Exercise GM.Module registration contract, host registries, and deferred replay."""

import unittest

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import ADDON, ROOT, STUB, WIDGETS


def load_file(lua, name):
    src = (ROOT / ADDON / f"{name}.lua").read_text(encoding="utf-8")
    lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{name}.lua")


class ModuleRegistryTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
