#!/usr/bin/env python
"""Price a Shops enchant capsule from its reagent tooltip on Lua 5.1 and LuaJIT."""

import argparse
from pathlib import Path
import subprocess
import sys

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
WRITS = Path("addons/GoblinMind/Model/Writs.lua")

STUB = """
local enchant = "|Henchant:20008|h[Enchant Bracer - Greater Intellect]|h"
local lines = {
    "Enchant Bracer - Greater Intellect",
    "Reagents:",
    "Lesser Eternal Essence (3), Dream Dust",
    "Requires Enchanting",
}
ITEM_DB["Lesser Eternal Essence"] = {
    name = "Lesser Eternal Essence", link = "|Hitem:16202|h[Lesser Eternal Essence]|h",
}
ITEM_DB["Dream Dust"] = { name = "Dream Dust", link = "|Hitem:11176|h[Dream Dust]|h" }
ITEM_DB["Illusion Dust"] = { name = "Illusion Dust", link = "|Hitem:16204|h[Illusion Dust]|h" }
GM.LinkID = function(link) return tonumber(link:match("item:(%d+)")) end
GM.Price = function(source, id)
    assert(source == "dbmarket")
    if id == 16202 then return 101 end
end
GM.ItemEntry = function(id)
    if id == 11176 then return { mb = 27 } end
end

local createFrame = CreateFrame
function CreateFrame(kind, name, ...)
    if kind ~= "GameTooltip" then return createFrame(kind, name, ...) end
    for i = 1, #lines do
        _G[name .. "TextLeft" .. i] = { GetText = function() return lines[i] end }
    end
    return {
        SetOwner = function() end,
        SetHyperlink = function(_, link) assert(link == enchant) end,
        NumLines = function() return #lines end,
    }
end

function scenarios()
    local W = GM.Writs
    fire_event("CHAT_MSG_CHANNEL", "WTS " .. enchant, "Enchanter", "Trade")
    local capsule = W.YellOffers()[1].links[1]
    assert(capsule.kind == "enchant" and capsule.id == 20008)
    local foreign = W.CapsulePrice(capsule)
    GoblinMindCrafting = { services = { [20008] = { mats = { { id = 16202 } } } } }
    local known = W.CapsulePrice(capsule)
    C_Item = { GetItemInfo = GetItemInfo }
    GoblinMindCrafting, GetItemInfo = nil, nil
    local namespaced = W.CapsulePrice(capsule)
    lines[3] = "Lesser Eternal Essence (3), Unknown Dust"
    local unresolved = W.CapsulePrice(capsule)
    lines[3] = "Lesser Eternal Essence (3), Illusion Dust"
    local unpriced = W.CapsulePrice(capsule)
    C_Item = nil
    local unavailable = W.CapsulePrice(capsule)
    return foreign, known, unavailable, namespaced, unresolved, unpriced
end
"""


def run(name, runtime, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(STUB)
    for fn in ("Core/Codec.lua", "Core/EvSync.lua"):
        src = (ROOT / f"addons/GoblinMind/{fn}").read_text(encoding="utf-8")
        lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{fn}")
    lua.execute(source, "GoblinMind", lua.globals().GM, name="@Writs.lua")
    actual = lua.globals().scenarios()
    expected = (413, 126, None, 413, None, None)
    success = actual == expected
    status = "PASS" if success else "FAIL"
    print(f"{name}: {status} (foreign, known, no item API, C_Item only, unresolved, unpriced) = "
          f"{actual}; expected {expected}")
    return success


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="test Writs.lua at this git ref")
    args = parser.parse_args()
    if args.ref:
        source = subprocess.check_output(
            ["git", "show", f"{args.ref}:{WRITS.as_posix()}"], cwd=ROOT, encoding="utf-8"
        )
    else:
        source = (ROOT / WRITS).read_text(encoding="utf-8")
    results = (run("Lua 5.1", lua51, source), run("LuaJIT 2.1", luajit21, source))
    sys.exit(0 if all(results) else 1)
