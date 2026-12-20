#!/usr/bin/env python3
"""Run from the repo root: python -X utf8 brain/test_history_prune.py [--ref <git-ref>]."""

import argparse
from pathlib import Path
import subprocess
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
STUB = ROOT / "brain/sim/wow_stub.lua"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))
REF = None

SETUP = r'''
function GetNormalizedRealmName() return "Current" end
function UnitFactionGroup() return "Alliance" end
function strsplit(delim, s)
    local out = {}
    for part in (s .. delim):gmatch("(.-)" .. delim) do
        out[#out + 1] = part
    end
    return unpack(out)
end

local current = {}
GoblinMindDB = { items = {}, realms = { ["Current-Alliance"] = { items = current } } }
GM.AH = { book = {} }
for id = 1001, 2001 do
    current[id] = { mkt = 4200 }
    GM.AH.book[id] = { sup = 10, n = 2 }
end
GoblinMindDB.items[1001] = current[1001]
fire_event("ADDON_LOADED", "GoblinMind")

function advance(seconds)
    _NOW.t = _NOW.t + seconds
    run_due()
end

function dropped_rows()
    local count, bytes = 0, 0
    for id = 1001, 2000 do
        local history = GoblinMindHistory.items[id]
        if history then
            count = count + 1
            bytes = bytes + #string.format("\t\t[%d] = %q,\n", id, history)
        end
    end
    return count, bytes
end
'''


def addon_source(name):
    path = ADDON / f"{name}.lua"
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{path.as_posix()}"], cwd=ROOT,
        ).decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def make_session(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB.read_text(encoding="utf-8"))
    lua.execute("SlashCmdList = {}")
    for name in ("Core/Core", "Model/Pricing", "Model/History"):
        lua.execute(addon_source(name), "GoblinMind", lua.globals().GM, name=f"@{name}.lua")
    lua.execute(SETUP)
    return lua


class HistoryPruneTests(unittest.TestCase):
    def test_dropped_items_expire_after_history_window(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = make_session(runtime)
                lua.execute('''
for _ = 1, 55 do advance(3 * 3600) end
GoblinMindDB.realms["Current-Alliance"].items = { [2001] = { mkt = 4400 } }
advance(8 * 86400)
''')
                g = lua.globals()
                count_before, bytes_before = g.dropped_rows()
                self.assertEqual(count_before, 1000)
                self.assertEqual(len(g.GM.History.Points(1001)), 1)
                g.advance(86400)
                count_after, bytes_after = g.dropped_rows()
                print(f"{label}: dropped history at day 8 -> day 9: "
                      f"{count_before} -> {count_after} rows; "
                      f"{bytes_before:,} -> {bytes_after:,} simulated SV bytes")
                self.assertEqual(len(g.GM.History.Points(1001)), 0)
                self.assertEqual(g.GM.History.Points(2001)[2].p, 4400)
                self.assertEqual(count_after, 0)

    def test_missing_feed_is_not_a_scope_removal(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = make_session(runtime)
                g = lua.globals()
                first = g.GoblinMindHistory["items"][1001]
                lua.execute("GoblinMindDB = nil; advance(9 * 86400)")
                self.assertEqual(g.GoblinMindHistory["items"][1001], first)

    def test_legacy_single_point_expires_from_an_empty_scope(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = make_session(runtime)
                lua.execute('''
GoblinMindHistory.items[1001] = time() .. ".4200"
GoblinMindHistory.wallHist = { [1001] = { "seller" } }
GoblinMindDB.realms["Current-Alliance"].items = {}
advance(9 * 86400)
''')
                history = lua.globals().GoblinMindHistory
                self.assertEqual(history.wallHist[1001][1], "seller")
                self.assertIsNone(history["items"][1001])

    def test_still_emitted_without_a_price(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = make_session(runtime)
                g = lua.globals()
                first = g.GoblinMindHistory["items"][1001]
                lua.execute('''
GoblinMindDB.realms["Current-Alliance"].items[1001] = {}
advance(9 * 86400)
''')
                self.assertEqual(g.GoblinMindHistory["items"][1001], first)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ref")
    args, unittest_args = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
