#!/usr/bin/env python
"""HealMembership resolves stale multi-membership to the DEEPEST path
(specific-over-general — op cascade semantics), alphabetical on sibling
ties, Base Group always last."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
FIXTURE = r'''
return function(spec)
	-- spec: "path=item,item;path=item,item" — nil item list = empty
	local groups = {}
	for entry in spec:gmatch("[^;]+") do
		local p, rest = entry:match("^(.-)|(.*)$")
		local items = {}
		if rest then
			for id in rest:gmatch("[^,]+") do items[tonumber(id)] = true end
		end
		groups[p] = { items = items, opNames = {}, ops = {} }
	end
	GoblinMindGroups = { version = 1, groups = groups, operations = {} }
	GM.Groups.Init()
	local out = {}
	for p, g in pairs(GM.Groups.db.groups) do
		local ids = {}
		for id in pairs(g.items or {}) do ids[#ids + 1] = tostring(id) end
		table.sort(ids)
		out[p] = table.concat(ids, ",")
	end
	return out, GM.Groups
end
'''


def run_heal(runtime, spec):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute((ADDON / "Groups.lua").read_text(encoding="utf-8"),
                "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)(spec)


RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))


class HealMembershipTest(unittest.TestCase):
    def test_subgroup_wins_over_ancestor(self):
        # the reported shape: item carried in both "WoW Forever" and a
        # deeper group — the specific slot must survive, not the parent
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                out, groups = run_heal(
                    runtime, "Base Group|;WoW Forever|10512;"
                             "WoW Forever/Ammo|10512")
                self.assertEqual(out["WoW Forever"], "")
                self.assertEqual(out["WoW Forever/Ammo"], "10512")
                self.assertEqual(groups.GroupForItem(10512),
                                 "WoW Forever/Ammo")

    def test_deeper_beats_two_levels_up(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                out, groups = run_heal(
                    runtime, "Base Group|;Root|99;Root/Mid|99;"
                             "Root/Mid/Leaf|99")
                self.assertEqual(out["Root"], "")
                self.assertEqual(out["Root/Mid"], "")
                self.assertEqual(out["Root/Mid/Leaf"], "99")
                self.assertEqual(groups.GroupForItem(99), "Root/Mid/Leaf")

    def test_sibling_tiebreak_and_base_group_last(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                out, groups = run_heal(
                    runtime, "Base Group|7,8;Bravo|7;Alpha|8,7")
                # equal-depth sibling dupe → alphabetical ("Alpha");
                # a Base-Group dupe always loses
                self.assertEqual(out["Alpha"], "7,8")
                self.assertEqual(out["Bravo"], "")
                self.assertEqual(out["Base Group"], "")
                self.assertEqual(groups.GroupForItem(7), "Alpha")
                self.assertEqual(groups.GroupForItem(8), "Alpha")

    def test_string_numeric_key_fold(self):
        # "55" string-keyed dupes fold into the canonical numeric key —
        # here a plain numeric id carried at two depths
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                out, groups = run_heal(
                    runtime, "Base Group|;Shallow|55;Shallow/Deep|55")
                self.assertEqual(out["Shallow"], "")
                self.assertEqual(out["Shallow/Deep"], "55")
                self.assertEqual(groups.GroupForItem(55), "Shallow/Deep")


if __name__ == "__main__":
    unittest.main(verbosity=2)
