#!/usr/bin/env python
"""Drive GroupsUI's real tree and DEL button clicks under Lua 5.1 and LuaJIT."""

from pathlib import Path
import unittest

from lupa import lua51, luajit21

from sim.bench_groups_scroll import WIDGETS


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
GROUPS_UI = (ADDON / "Ops/GroupsUI.lua").read_text(encoding="utf-8")
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))

SETUP = """
local tree, members, del
local rows = {}
local colPanel = GM.Widgets.ColPanel
function GM.Widgets.ColPanel(parent, x, w, title, ...)
    local panel = colPanel(parent, x, w, title, ...)
    if title == "GROUPS" then tree = panel end
    if title == "ITEMS IN GROUP" then members = panel end
    return panel
end
local createFrame = CreateFrame
function CreateFrame(kind, name, parent)
    local frame = createFrame(kind, name, parent)
    if tree and parent == tree and kind == "Button" then
        rows[#rows + 1] = frame
    end
    return frame
end
local actionBtn = GM.Widgets.ActionBtn
function GM.Widgets.ActionBtn(parent, label, ...)
    local button = actionBtn(parent, label, ...)
    button.text:SetText(label)
    if parent == tree and label == "DEL" then del = button end
    return button
end

GoblinMindGroups = { shippedV = GM.Groups.SHIPPED_VERSION }
GM.Groups.Init()
GM.Groups.Ensure("Group A")
GM.Groups.Ensure("Group B")

return {
    select = function(path)
        for _, row in ipairs(rows) do
            if row.shown and row.path == path then
                row.scripts.OnClick(row)
                return
            end
        end
        error("group row not shown: " .. path)
    end,
    click = function() del.scripts.OnClick(del) end,
    snapshot = function()
        local groups = GM.Groups.db.groups
        return members.titleFs:GetText(), del.text:GetText(),
            groups["Group A"] ~= nil, groups["Group B"] ~= nil
    end,
}
"""


def make_view(runtime, source=GROUPS_UI):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    gm = lua.globals().GM
    lua.execute((ADDON / "Model/Groups.lua").read_text(encoding="utf-8"), "GoblinMind", gm)
    lua.execute(WIDGETS)
    view = lua.execute(SETUP)
    lua.execute(source, "GoblinMind", gm)
    gm.GroupsUI.Show()
    return view


class DeleteConfirmationTests(unittest.TestCase):
    def test_switching_groups_requires_a_new_confirmation(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                view = make_view(runtime)
                view.select("Group A")
                view.click()
                armed_a = view.snapshot()
                view.select("Group B")
                selected_b = view.snapshot()
                view.click()
                first_b_click = view.snapshot()
                self.assertEqual(
                    (armed_a, selected_b, first_b_click),
                    (
                        ("ITEMS IN Group A (0)", "SURE?", True, True),
                        ("ITEMS IN Group B (0)", "DEL", True, True),
                        ("ITEMS IN Group B (0)", "SURE?", True, True),
                    ),
                )
                view.click()
                self.assertEqual(view.snapshot(), ("ITEMS IN Base Group (0)", "DEL", True, False))

    def test_switching_back_starts_unarmed(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                view = make_view(runtime)
                view.select("Group A")
                view.click()
                view.select("Base Group")
                view.click()
                base_click = view.snapshot()
                view.select("Group A")
                self.assertEqual(
                    (base_click, view.snapshot()),
                    (
                        ("ITEMS IN Base Group (0)", "DEL", True, True),
                        ("ITEMS IN Group A (0)", "DEL", True, True),
                    ),
                )

    def test_two_clicks_delete_only_the_selected_group(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                view = make_view(runtime)
                view.select("Group A")
                view.click()
                self.assertEqual(view.snapshot(), ("ITEMS IN Group A (0)", "SURE?", True, True))
                view.click()
                self.assertEqual(view.snapshot(), ("ITEMS IN Base Group (0)", "DEL", False, True))


if __name__ == "__main__":
    unittest.main()
