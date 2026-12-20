#!/usr/bin/env python
"""HealMembership resolves stale multi-membership to the DEEPEST path
(specific-over-general — op cascade semantics), alphabetical on sibling
ties, Base Group always last. Also covers the dedupe canary count,
OpSource provenance, and SubtreeItems."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
FIXTURE = r'''
return function(spec, opspec)
	-- spec: "path=item,item;path=item,item" — nil item list = empty
	local groups, operations = {}, {}
	for entry in spec:gmatch("[^;]+") do
		local p, rest = entry:match("^(.-)|(.*)$")
		local items = {}
		if rest then
			for id in rest:gmatch("[^,]+") do items[tonumber(id)] = true end
		end
		groups[p] = { items = items, opNames = {}, ops = {} }
	end
	-- opspec: "path@type=OpName" assigns the named op (record gets a
	-- postCap=60 marker); "path@type.field=value" is a local override
	for entry in (opspec or ""):gmatch("[^;]+") do
		local path, rest = entry:match("^(.-)@(.*)$")
		local g = groups[path] or { items = {}, opNames = {}, ops = {} }
		groups[path] = g
		local t, body = rest:match("^([^.=]+)[.=](.*)$")
		local f, v = (body or ""):match("^(.-)=(.*)$")
		if f then
			g.ops[t] = g.ops[t] or {}
			g.ops[t][f] = tonumber(v) or v
		else
			operations[t] = operations[t] or {}
			operations[t][body] = operations[t][body]
				or { postCap = 60, min = "1c" }
			g.opNames[t] = body
		end
	end
	GoblinMindGroups = { version = 1, groups = groups,
		operations = operations }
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


def run_heal(runtime, spec, opspec=""):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute((ADDON / "Model/Groups.lua").read_text(encoding="utf-8"),
                "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)(spec, opspec)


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
                self.assertEqual(groups.HealedDupes(), 1)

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
                self.assertEqual(groups.HealedDupes(), 2)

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
                # 7 deduped twice (Base Group + Bravo), 8 once
                self.assertEqual(groups.HealedDupes(), 3)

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

    def test_op_source_provenance(self):
        # OpSource reports the resolved op AND where it's pinned —
        # the badge needs "Forever (via WoW Forever)", not just a name
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                _, groups = run_heal(
                    runtime,
                    "Base Group|;WoW Forever|;WoW Forever/Ammo|;"
                    "WoW Forever/Ammo/Deep|",
                    "WoW Forever@auctioning=Forever;"
                    "WoW Forever/Ammo/Deep@shopping.postCap=12")
                n, at = groups.OpSource("WoW Forever/Ammo", "auctioning")
                self.assertEqual((n, at), ("Forever", "WoW Forever"))
                n, at = groups.OpSource("WoW Forever/Ammo/Deep",
                                        "auctioning")
                self.assertEqual((n, at), ("Forever", "WoW Forever"))
                # unassigned type → Base Group's seeded Default
                n, at = groups.OpSource("WoW Forever/Ammo", "crafting")
                self.assertEqual((n, at), ("Default", "Base Group"))

    def test_op_resolve_field_sources(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                _, groups = run_heal(
                    runtime,
                    "Base Group|;WoW Forever|;WoW Forever/Ammo|;"
                    "WoW Forever/Ammo/Deep|",
                    "WoW Forever@auctioning=Forever;"
                    "WoW Forever/Ammo/Deep@auctioning.postCap=12")
                v, src = groups.OpResolve("WoW Forever/Ammo",
                                          "auctioning", "postCap")
                self.assertEqual((v, src), (60, "op:Forever (WoW Forever)"))
                # leaf local override beats the inherited named op
                v, src = groups.OpResolve("WoW Forever/Ammo/Deep",
                                          "auctioning", "postCap")
                self.assertEqual((v, src), (12, "local"))

    def test_subtree_items(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                _, groups = run_heal(
                    runtime, "Base Group|;Root|1;Root/Mid|2,3;"
                             "Root/Mid/Leaf|4;Other|5")
                seen = {r["id"]: r["path"]
                        for r in groups.SubtreeItems("Root").values()}
                self.assertEqual(seen, {1: "Root", 2: "Root/Mid",
                                        3: "Root/Mid", 4: "Root/Mid/Leaf"})
                # a leaf group's subtree is just itself
                seen = {r["id"]: r["path"]
                        for r in groups.SubtreeItems("Root/Mid/Leaf").values()}
                self.assertEqual(seen, {4: "Root/Mid/Leaf"})
                # Base Group subtree = every explicit member anywhere
                # (SeedShipped adds shipped groups — assert inclusion)
                seen = {r["id"]: r["path"]
                        for r in groups.SubtreeItems("Base Group").values()}
                for i, p in {1: "Root", 2: "Root/Mid", 3: "Root/Mid",
                             4: "Root/Mid/Leaf", 5: "Other"}.items():
                    self.assertEqual(seen.get(i), p)


if __name__ == "__main__":
    unittest.main(verbosity=2)
