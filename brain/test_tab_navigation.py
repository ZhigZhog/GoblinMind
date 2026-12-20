#!/usr/bin/env python3
"""Exercise the main tab labels and the Auction House toolbar."""

import unittest

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import ROOT, ADDON, STUB, WIDGETS


def run(runtime, modules, setup, scenario):
    lua = runtime.LuaRuntime()
    lua.execute(STUB)
    lua.execute(WIDGETS)
    lua.execute(setup)
    for name in modules:
        src = (ROOT / ADDON / f"{name}.lua").read_text(encoding="utf-8")
        lua.execute(src, "GoblinMind", lua.globals().GM)
    lua.execute(scenario)


class TabNavigationTest(unittest.TestCase):
    def test_tab_labels_and_switching(self):
        setup = r"""
        local create = CreateFrame
        function CreateFrame(...)
            local frame = create(...)
            frame.SetParent = function() end
            return frame
        end
        GM.MakeFontString = CreateFrame
        GM.RGB = function(key) return key end
        GM.Widgets.Tip = function(button, lines) button.tip = lines end
        """
        scenario = r"""
        GM.View.Switch = function(key) selected = key end
        GM.Module.Register({
            id = "groups", label = "GROUPS", short = "GRPS", order = 30,
            hint = "Organize items and assign operations.",
        })
        local width = 1000
        local host, title = CreateFrame(), CreateFrame()
        host.GetWidth = function() return width end
        title:SetText("GOBLINMIND")
        GM.Dashboard.AddTabs(host, title, "dash")
        local groups = host._gmTabs[3]
        assert(groups.text:GetText() == "GROUPS")
        groups._scripts.OnClick()
        assert(selected == "groups")

        width = 220
        GM.Dashboard.AddTabs(host, title, "plan")
        groups = host._gmTabs[3]
        assert(groups.text:GetText() == "GRPS")
        assert(groups.tip[1] == "GROUPS")
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                run(runtime, ("Core/Time", "Core/Core", "Core/ViewMgr", "Ledger/Dashboard"), setup, scenario)

    def test_search_returns_to_shop_from_other_pages(self):
        setup = r"""
        GM.Inventory = {}
        GM.View = { Register = function() end }
        GM.Module = { Register = function() end }
        C_AuctionHouse = { SendBrowseQuery = function() end, GetBrowseResults = function() end }
        """
        scenario = r"""
        local function upvalue(fn, wanted)
            for i = 1, math.huge do
                local name, value = debug.getupvalue(fn, i)
                if name == wanted then return value, i end
                assert(name, "missing upvalue: " .. wanted)
            end
        end
        local build = upvalue(GM.AHUI.Toggle, "Build")
        local search = upvalue(build, "DoSearch")
        local _, uiIndex = upvalue(search, "ui")
        local input, requested, refreshed
        local ui = { search = { GetText = function() return input end } }
        debug.setupvalue(search, uiIndex, ui)
        GM.AH = { ShopSearch = function(q) requested = q end }
        GM.AHUI.Refresh = function() refreshed = ui.page end
        ui.page, input = "market", ""
        search()
        assert(ui.page == "market" and not requested and not refreshed)
        for _, page in ipairs({ "mine", "market" }) do
            ui.page, input, requested, refreshed = page, "Copper Ore", nil, nil
            search()
            assert(ui.page == "shop" and refreshed == "shop" and requested == input)
        end
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                run(runtime, ("Core/Core", "AH/AHUI"), setup, scenario)

    def test_scan_scope_follows_group_selection_on_every_page(self):
        setup = r"""
        local function noop() end
        local function node()
            return { Add = function(_, child) return child end, SetVisible = noop }
        end
        GM.ui = { AttachRoot = node, Row = node, Column = node, Leaf = node, Adopt = node }
        GM.Widgets.GoldEdit = CreateFrame
        GM.Widgets.PageTabs = function(_, defs, pick)
            local tabs = { btns = {}, set = noop }
            for _, def in ipairs(defs) do
                local button, key = CreateFrame(), def[1]
                button:SetScript("OnClick", function() pick(key) end)
                tabs.btns[key] = button
            end
            return tabs
        end
        local created = GM.Widgets.Btn
        buttons = {}
        GM.Widgets.Btn = function(parent, width, text, click)
            local button = created(parent, width, text, click)
            buttons[text] = button
            return button
        end
        GM.View = { Register = noop }
        GM.Module = { Register = noop }
        GM.Inventory = { QueryOwned = noop, QueryBids = noop,
            MineRows = function() return {} end, BidRows = function() return {} end }
        GM.AH = { open = true, shopSubs = {}, shop = {},
            ShopState = function() return { kind = "none" } end }
        C_AuctionHouse = {}
        GM.Groups = {
            List = function() return { { path = "Ores", n = 4 }, { path = "Herbs", n = 2 } } end,
            Leaf = function(path) return path end,
        }
        """
        scenario = r"""
        GM.db = { scanGroups = {} }
        GM.AHUI.Show()
        local ui
        for i = 1, math.huge do
            local name, value = debug.getupvalue(GM.AHUI.Refresh, i)
            assert(name, "missing AH view state")
            if name == "ui" then ui = value break end
        end
        local function expect(text)
            assert(ui.scanScope, "missing scan scope label")
            assert(ui.scanScope:GetText() == text,
                "expected " .. text .. ", got " .. ui.scanScope:GetText())
        end
        expect("All items")
        ui.grpBtn._scripts.OnClick()
        ui.groupsBox.rows[1]._scripts.OnClick()
        expect("1 group")
        ui.groupsBox.rows[2]._scripts.OnClick()
        expect("2 groups")
        for _, page in ipairs({ "mine", "market", "shop" }) do
            ui.pageTabs.btns[page]._scripts.OnClick()
            expect("2 groups")
        end
        ui.groupsBox.rows[1]._scripts.OnClick()
        expect("1 group")
        ui.groupsBox.rows[2]._scripts.OnClick()
        expect("All items")
        ui.groupsBox.rows[1]._scripts.OnClick()
        buttons.CLEAR._scripts.OnClick()
        expect("All items")
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                run(runtime, ("Core/Core", "Core/Theme", "Core/Model", "AH/AHUI"), setup, scenario)


if __name__ == "__main__":
    unittest.main(verbosity=2)
