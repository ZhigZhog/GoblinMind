#!/usr/bin/env python3
"""Drive chat profession links through the real crafting REQUEST button."""

import argparse
import subprocess
import unittest

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import ADDON, ROOT, STUB, WIDGETS


RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))
ADDON_FILES = ("Core/Core", "Core/Theme", "Core/Time", "Core/Model", "Core/ViewMgr", "Core/ItemInput",
               "Model/Crafting", "Craft/CraftingUI")

FIXTURE = """
local linked = false
local sent, footer
_NAME = "Buyer"
GM.ui = nil
C_TradeSkillUI = {
    IsTradeSkillLinked = function() return linked end,
    GetTradeSkillLine = function() return "Enchanting" end,
    GetFilteredRecipeIDs = function() return {13822} end,
    GetRecipeInfo = function() return {name = "Enchant Bracer"} end,
    GetRecipeSchematic = function() return {outputItemID = 38829} end,
}

function SetItemRef() linked = true end
function hooksecurefunc(name, post)
    local native = assert(_G[name])
    _G[name] = function(...)
        native(...)
        post(...)
    end
end
function GetPlayerInfoByGUID(guid)
    if guid == "Player-1234-ABCDEF" then return nil, nil, nil, nil, nil, "Guidcrafter" end
end

GM.Price = function() return 100 end
GM.Writs = { MailRequest = function(to, request)
    sent = {to, request.name, request.itemID, request.qty}
    return "writ-1"
end }
GM.Widgets.Footer = function(_, text) footer = text end

function advertise(sender, payload)
    fire_event("CHAT_MSG_CHANNEL", "LFW |H" .. payload .. "|h[Enchanting]|h", sender)
end

function click_and_request(link)
    sent, footer = nil, nil
    SetItemRef(link, "[Enchanting]", "LeftButton")
    fire_event("TRADE_SKILL_SHOW")
    local recipe, request
    for _, frame in ipairs(_FRAMES) do
        if frame:IsShown() and frame._row and frame._row.recipeID == 13822 then
            recipe = frame
            break
        end
    end
    assert(recipe, "linked recipe row not shown")
    recipe._scripts.OnClick(recipe, "LeftButton")
    for _, frame in ipairs(_FRAMES) do
        if frame:IsShown() and frame.text and frame.text:GetText() == "REQUEST" then
            request = frame
            break
        end
    end
    assert(request, "REQUEST button not shown")
    request._scripts.OnClick(request, "LeftButton")
    if sent then return sent[1], sent[2], sent[3], sent[4], footer end
    return nil, nil, nil, nil, footer
end
"""


def source(name, ref):
    path = ADDON / f"{name}.lua"
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path.as_posix()}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


class ChatProfessionLinkTests(unittest.TestCase):
    ref = None

    @classmethod
    def setUpClass(cls):
        cls.sources = [(name, source(name, cls.ref)) for name in ADDON_FILES]

    def test_requests_go_to_the_clicked_links_crafter(self):
        for name, runtime in RUNTIMES:
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute(STUB)
            lua.execute(WIDGETS)
            lua.execute(FIXTURE)
            env = lua.globals()
            for file, code in self.sources:
                lua.execute(code, "GoblinMind", env.GM, name=f"@{file}.lua")
            env.GM.Crafting.Init()

            # Same label and spell ID, with one payload a prefix of the other.
            env.advertise("Actualcrafter-Realm", "trade:7411:300:300:alpha")
            env.advertise("Othercrafter-Realm", "trade:7411:300:300:alphabeta")
            for link, expected in (
                ("trade:7411:300:300:alpha", "Actualcrafter-Realm"),
                ("|Henchant:Namedcrafter:13822|h[Enchanting]|h", "Namedcrafter"),
                ("trade:Player-1234-ABCDEF:7411", "Guidcrafter"),
                ("trade:7411:300:300:unknown", None),
            ):
                with self.subTest(runtime=name, link=link):
                    result = env.click_and_request(link)
                    if expected:
                        expected_result = (
                            expected, "Enchant Bracer", 38829, 1,
                            f"craft request mailed to {expected}",
                        )
                    else:
                        expected_result = (
                            None, None, None, None,
                            "link poster unknown — can't address a request",
                        )
                    status = "PASS" if result == expected_result else "FAIL"
                    print(f"{name} {status} {link}: {result[-1]} (recipient={result[0]!r})")
                    self.assertEqual(result, expected_result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua sources at this Git ref")
    args, remaining = parser.parse_known_args()
    ChatProfessionLinkTests.ref = args.ref
    unittest.main(argv=[__file__, *remaining])
