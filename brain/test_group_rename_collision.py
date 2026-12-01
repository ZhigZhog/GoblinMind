#!/usr/bin/env python
"""Click the real Groups REN button under Lua 5.1 and LuaJIT."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21

from sim.bench_groups_scroll import WIDGETS


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))

FIXTURE = r'''
local W = GM.Widgets
local tree, ren, footer, isError
local rows = {}
local colPanel, actionBtn, createFrame = W.ColPanel, W.ActionBtn, CreateFrame

function W.ColPanel(parent, x, w, title, ...)
	local panel = colPanel(parent, x, w, title, ...)
	if title == "GROUPS" then tree = panel end
	return panel
end
function W.ActionBtn(parent, label, ...)
	local button = actionBtn(parent, label, ...)
	if parent == tree and label == "REN" then ren = button end
	return button
end
function CreateFrame(kind, name, parent)
	local frame = createFrame(kind, name, parent)
	if parent == tree and kind == "Button" then rows[#rows + 1] = frame end
	return frame
end
function W.Footer(fs, msg, err)
	footer, isError = fs, err
	fs:SetText(msg)
end

local view
GM.View.Register = function(_, def) view = def end

return function(destination)
	local G = GM.Groups
	GoblinMindGroups = { shippedV = G.SHIPPED_VERSION }
	G.Init()
	G.Assign(101, "Source")
	G.Assign(202, "Target")
	G.SetProtected("Target", true)
	view.Show()
	for _, row in ipairs(rows) do
		if row.path == "Source" then row.scripts.OnClick(row) end
	end
	assert(view.Data().ids[1] == 101, "source row was not selected")
	tree.editBox:SetText(" " .. destination .. " ")
	ren.scripts.OnClick(ren)

	local groups = G.db.groups
	return next(groups.Source and groups.Source.items or {}),
		next(groups.Target.items), groups.Target.protected,
		view.Data().ids[1], tree.editBox:GetText(),
		footer and footer:GetText(), isError,
		(next(groups[destination] and groups[destination].items or {}))
end
'''


def click_ren(runtime, destination):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(WIDGETS)
    click = lua.execute(FIXTURE)
    for name in ("Groups", "GroupsUI"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return click(destination)


def rename_subtree(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute((ADDON / "Groups.lua").read_text(encoding="utf-8"),
                "GoblinMind", lua.globals().GM)
    return lua.execute(r'''
		local G = GM.Groups
		GoblinMindGroups = { shippedV = G.SHIPPED_VERSION }
		G.Init()
		G.Assign(101, "Source/Shared")
		G.Assign(202, "Original")
		G.SetProtected("Original", true)
		assert(G.Rename("Original", "Target/Shared") == "Target/Shared")
		local renamed, err = G.Rename("Source", "Target")
		local groups = G.db.groups
		return renamed, err, groups.Source ~= nil, groups.Target ~= nil,
			(next(groups["Source/Shared"] and groups["Source/Shared"].items or {})),
			(next(groups["Target/Shared"].items)), groups["Target/Shared"].protected
	''')


class GroupRenameCollisionTest(unittest.TestCase):
    def test_ren_keeps_both_groups_when_target_exists(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                source, target, protected, selected, text, footer, err, _ = (
                    click_ren(runtime, "Target")
                )
                print(f"{label}: REN Source -> Target: source member={source}, "
                      f"target member={target}, target protected={protected}, "
                      f"footer={footer!r}")
                self.assertEqual((source, target, protected), (101, 202, True))
                self.assertEqual((selected, text, footer, err),
                                 (101, " Target ", "Target already exists", True))

    def test_ren_still_moves_group_to_unused_path(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                source, target, protected, selected, text, footer, err, moved = (
                    click_ren(runtime, "source")
                )
                self.assertEqual((source, target, protected), (None, 202, True))
                self.assertEqual((selected, text, footer, err, moved),
                                 (101, "", None, None, 101))

    def test_rename_refuses_collision_at_a_descendant_before_moving(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                result = rename_subtree(runtime)
                self.assertEqual(result, (None, "Target/Shared already exists",
                                          True, False, 101, 202, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
