#!/usr/bin/env python3
"""Exercise the main tab labels and the Auction House search destination."""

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
    def test_shopping_labels_and_legacy_alias(self):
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
        GM.View = { Register = function() end,
            Switch = function(key) selected = key end,
            Toggle = function(key) selected = key end }
        """
        scenario = r"""
        local width = 1000
        local host, title = CreateFrame(), CreateFrame()
        host.GetWidth = function() return width end
        title:SetText("GOBLINMIND")
        GM.Dashboard.AddTabs(host, title, "dash")
        local shopping = host._gmTabs[3]
        assert(shopping.text:GetText() == "SHOPPING")
        shopping._scripts.OnClick()
        assert(selected == "market")

        width = 620
        GM.Dashboard.AddTabs(host, title, "plan")
        shopping = host._gmTabs[3]
        assert(shopping.text:GetText() == "SHOP")
        assert(shopping.tip[1] == "SHOPPING")
        for _, cmd in ipairs({ "shop", "market" }) do
            selected = nil
            GM.CmdRun(cmd)
            assert(selected == "market")
        end
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                run(runtime, ("Core", "Dashboard"), setup, scenario)

    def test_search_returns_to_shop_from_other_pages(self):
        setup = r"""
        GM.Inventory = {}
        GM.View = { Register = function() end }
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
                run(runtime, ("Core", "AHUI"), setup, scenario)


if __name__ == "__main__":
    unittest.main(verbosity=2)
