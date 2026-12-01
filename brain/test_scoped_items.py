#!/usr/bin/env python3
"""Run from the repo root: python -X utf8 brain/test_scoped_items.py"""

from pathlib import Path
import unittest

from lupa import lua51, luajit21


ADDON = Path("addons/GoblinMind")
STUB = Path("brain/sim/wow_stub.lua")

SETUP = """
SlashCmdList = {}
function GetNormalizedRealmName() return "Current" end
function UnitFactionGroup() return "Alliance" end
function strsplit(delim, s)
    local out = {}
    for part in (s .. delim):gmatch("(.-)" .. delim) do
        out[#out + 1] = part
    end
    return unpack(out)
end
GM.Widgets = {}
GM.View = { Register = function(_, def) GroupsView = def end }
GM.Time = { After = GM.After }
"""

FIXTURE = """
GoblinMindDB = {
    items = { [101] = { mkt = 100 }, [104] = { mkt = 400 } },
    realms = {
        ["Current-Alliance"] = {
            items = { [102] = { mkt = 200 }, [104] = { mkt = 440 } },
        },
        ["Current-Horde"] = { items = { [103] = { mkt = 300 } } },
        ["Other-Alliance"] = { items = { [101] = { mkt = 100 } } },
    },
}
"""

LOGIN = """
GoblinMindGroups = { shippedV = GM.Groups.SHIPPED_VERSION }
fire_event("ADDON_LOADED", "GoblinMind")
GM.Groups.Assign(104, GM.Groups.Ensure("Assigned"))

-- Give the registered view-model producer an unopened items page.
for i = 1, math.huge do
    local name = debug.getupvalue(GroupsView.Data, i)
    assert(name, "Groups view state not found")
    if name == "ui" then
        debug.setupvalue(GroupsView.Data, i, { page = "items" })
        break
    end
end
"""


def make_session(runtime, db_setup):
    lua = runtime.LuaRuntime()
    lua.execute(STUB.read_text(encoding="utf-8"))
    lua.execute(SETUP)
    for name in ("Core", "Pricing", "History", "Groups", "GroupsUI"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM, name=f"@{name}.lua")
    lua.execute(FIXTURE)
    lua.execute(db_setup)
    lua.execute(LOGIN)
    return lua


class ScopedItemsTests(unittest.TestCase):
    def check_views(self, db_setup, expected_base, expected_catalogue, expected_history):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, db_setup)
                vm = lua.globals().GroupsView.Data()
                history = lua.globals().GM.History
                with self.subTest(surface="Base Group"):
                    self.assertEqual(set(vm.ids.values()), expected_base)
                with self.subTest(surface="Catalogue"):
                    self.assertEqual({row.id: row.grp for row in vm.catList.values()},
                                     expected_catalogue)
                with self.subTest(surface="History"):
                    self.assertEqual({item: history.Points(item)[1].p
                                      for item in history.db["items"].keys()},
                                     expected_history)

    def test_current_scope_wins_over_flat_mirror(self):
        self.check_views("", {102}, {102: None, 104: "Assigned"}, {102: 200, 104: 440})

    def test_current_scope_works_without_flat_mirror(self):
        self.check_views("GoblinMindDB.items = nil",
                         {102}, {102: None, 104: "Assigned"}, {102: 200, 104: 440})

    def test_empty_current_scope_does_not_fall_back(self):
        self.check_views('GoblinMindDB.realms["Current-Alliance"].items = {}',
                         set(), {}, {})

    def test_missing_scoped_items_fall_back_to_flat_mirror(self):
        self.check_views('GoblinMindDB.realms["Current-Alliance"].items = nil',
                         {101}, {101: None, 104: "Assigned"}, {101: 100, 104: 400})

    def test_export_skips_scoped_variant_keys(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, """
                    local items = GoblinMindDB.realms["Current-Alliance"].items
                    items["v104:1:20"] = {}
                    items["v102:2:20"] = {}
                """)
                g = lua.globals()
                groups = g.GM.Groups
                targets = {"v104:1:20": "Assigned", "v102:2:20": "Base Group"}
                catalogue = {row.id for row in g.GroupsView.Data().catList.values()}
                self.assertTrue(targets.keys() <= catalogue)
                for item, path in targets.items():
                    groups.Assign(item, path)
                groups.Assign(102, "Base Group")
                groups.Assign(106, "Assigned")
                self.assertEqual(groups.ExportString(), "i:102,group:Assigned,i:104,i:106")
                for item, path in targets.items():
                    self.assertEqual(groups.GroupForItem(item), path)

if __name__ == "__main__":
    unittest.main(verbosity=2)
