#!/usr/bin/env python3
"""Drive a brain book emit through Catalogue assignment and legacy group export."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lupa import lua51, luajit21

import goblin_brain as gb
from sim.bench_groups_scroll import WIDGETS


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
SV = """
GoblinMindSettings = { books = { ["Test-Alliance"] = { t = 1000, items = {
    [101] = { mb = 100 }, [202] = { mb = 200 }, [303] = { mb = 300 },
    ["v101:2:20"] = { mb = 150 }, ["v303:4:20"] = { mb = 350 },
} } } }
"""

CATALOGUE = """
local W, G = GM.Widgets, GM.Groups
local tree, catalogue
local colPanel = W.ColPanel
function W.ColPanel(parent, x, w, title, ...)
    local panel = colPanel(parent, x, w, title, ...)
    if title == "GROUPS" then tree = panel end
    if title == "CATALOGUE" then catalogue = panel end
    return panel
end
local treeRows = {}
local createFrame = CreateFrame
function CreateFrame(kind, name, parent)
    local frame = createFrame(kind, name, parent)
    if tree and parent == tree and kind == "Button" then
        treeRows[#treeRows + 1] = frame
    end
    return frame
end
W.Footer = function(fs, msg) fs:SetText(msg) end

local function selectGroup(path)
    for _, row in ipairs(treeRows) do
        if row.path == path then
            row.scripts.OnClick(row)
            return
        end
    end
    error("missing group row: " .. path)
end
local function assign(id, path)
    for _, row in ipairs(catalogue.rows) do
        if row.shown and row.id == id then
            row.scripts.OnClick(row)
            assert(G.GroupForItem(id) == path)
            return
        end
    end
    error("missing Catalogue row: " .. id)
end

GoblinMindGroups = { shippedV = G.SHIPPED_VERSION }
G.Init()
G.Ensure("Mixed")
GM.GroupsUI.Show()
selectGroup("Mixed")
assign(202, "Mixed")
assign(101, "Mixed")
selectGroup("Base Group")
assign(303, "Base Group")
return function(path, id)
    selectGroup(path)
    assign(id, path)
end
"""


def emit_book(root):
    sv = root / "GoblinMind.lua"
    sv.write_text(SV, encoding="utf-8")
    out = root / "Data.lua"
    with patch.multiple(
        gb, HIST_PATH=str(root / "history.json"),
        SALES_PATH=str(root / "sales.json"), HIST_DAILY_PATH=str(root / "daily.json"),
        API_STATE_PATH=str(root / "state.json"), API_BOOK_PATH=str(root / "book.json"),
        FILED_PATH=str(root / "filed.json"), _api_cfg=dict, _backend_cfg=dict,
        _install_uuid=lambda: "test-install",
    ), patch.object(gb.time, "time", return_value=1000):
        gb.cmd_book(str(sv), [str(out)], root=str(root))
    return out.read_text(encoding="utf-8")


class GroupVariantExportTests(unittest.TestCase):
    def test_legacy_export_after_assigning_emitted_variants(self):
        with tempfile.TemporaryDirectory() as d:
            data = emit_book(Path(d))
        expected = "i:303,group:Mixed,i:101,i:202"
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
            lua.execute(WIDGETS)
            lua.execute(data)
            g = lua.globals()
            for name in ("Model/Groups", "Ops/GroupsUI"):
                lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                            "GoblinMind", g.GM, name=f"@{name}.lua")
            assign = lua.execute(CATALOGUE)
            export = lua.eval("function() return pcall(GM.Groups.ExportString) end")
            self.assertEqual(export(), (True, expected), label)
            for path, key in (("Base Group", "v303:4:20"), ("Mixed", "v101:2:20")):
                with self.subTest(runtime=label, group=path):
                    self.assertIsNotNone(g.GoblinMindDB["items"][key])
                    self.assertIsNotNone(g.GoblinMindDB.realms["Test-Alliance"]["items"][key])
                    assign(path, key)
                    ok, result = export()
                    print(f"{label} {path}: {result}")
                    self.assertEqual((ok, result), (True, expected))
                    self.assertEqual(g.GM.Groups.GroupForItem(key), path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
