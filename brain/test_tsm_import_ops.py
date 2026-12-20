#!/usr/bin/env python
"""Drive the SavedVariables importer with real Groups and Import modules."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
FIXTURE = r'''
return function(opsFirst, seedPrefixedCopy, renamePlain)
	GM.Groups.Init()
	local store = GM.Groups.db.operations.auctioning
	if seedPrefixedCopy then store["TSM Default"] = { min = "42c" } end
	TradeSkillMasterDB = {
		["p@Default@userData@operations"] = {
			Auctioning = {
				["#Default"] = { minPrice = "123% dbmarket" },
				Plain = { minPrice = "2g" },
			},
		},
		["p@Default@userData@items"] = {
			["i:12345"] = "MyTSMGroup",
			["i:12346"] = "PlainGroup",
		},
		["p@Default@userData@groups"] = {
			MyTSMGroup = { Auctioning = { "#Default" } },
			PlainGroup = { Auctioning = { "Plain" } },
		},
	}
	local rows = {}
	for _, row in ipairs(GM.Import.Detect()) do rows[row.key] = row end
	if opsFirst then assert(GM.Import.Run(rows.tsmOps)) end
	if renamePlain then
		assert(GM.Groups.RenameOp("auctioning", "Plain", "Renamed Plain"))
		store["TSM Plain"] = { min = "3g" }
	end
	assert(GM.Import.Run(rows.tsmGroups))
	return store, GM.Groups
end
'''


def run_import(runtime, ops_first, seed_prefixed_copy=False, rename_plain=False):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    for name in ("Model/Groups", "Model/Import"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)(ops_first, seed_prefixed_copy, rename_plain)


class TsmImportOpsTest(unittest.TestCase):
    def test_group_uses_imported_operation(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for order, ops_first, seed_prefixed_copy, target in (
                ("groups first", False, False, "TSM Default"),
                ("operations first", True, False, "TSM Default"),
                ("existing TSM Default", True, True, "TSM TSM Default"),
            ):
                with self.subTest(runtime=label, case=order):
                    store, groups = run_import(runtime, ops_first, seed_prefixed_copy)
                    self.assertEqual(store[target].min, "123% dbmarket")
                    self.assertEqual(store.Default.min, "100% vendorsell")
                    self.assertEqual(groups.OpAssigned("Base Group", "auctioning"),
                                     "Default")
                    if seed_prefixed_copy:
                        self.assertEqual(store["TSM Default"].min, "42c")
                    self.assertEqual(groups.OpAssigned("PlainGroup", "auctioning"),
                                     "Plain")
                    self.assertEqual(groups.GetOps(12346, "auctioning").min, "2g")

                    assigned = groups.OpAssigned("MyTSMGroup", "auctioning")
                    effective_min = groups.GetOps(12345, "auctioning").min
                    print(f"{label} / {order}: imported {target} ({store[target].min}); "
                          f"MyTSMGroup uses {assigned} ({effective_min})")
                    self.assertEqual((assigned, effective_min), (target, "123% dbmarket"))

    def test_group_falls_back_if_imported_operation_was_renamed(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            with self.subTest(runtime=label):
                store, groups = run_import(runtime, ops_first=True, rename_plain=True)
                self.assertEqual(store["Renamed Plain"].min, "2g")
                assigned = groups.OpAssigned("PlainGroup", "auctioning")
                effective_min = groups.GetOps(12346, "auctioning").min
                print(f"{label} / imported Plain renamed: PlainGroup uses "
                      f"{assigned} ({effective_min})")
                self.assertEqual((assigned, effective_min), ("TSM Plain", "3g"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
