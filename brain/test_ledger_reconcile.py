#!/usr/bin/env python3
"""Drive ledger reconciliation through the real addon event handlers."""

import argparse
import subprocess
import unittest

from lupa import lua51, luajit21

from test_bid_only import ADDON, ROOT, SETUP


REF = None
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))


def addon_source(name):
    path = ADDON / f"{name}.lua"
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{path.relative_to(ROOT).as_posix()}"],
            cwd=ROOT, encoding="utf-8",
        )
    return path.read_text(encoding="utf-8")


def session(runtime, modules, setup=""):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    lua.execute(setup)
    for name in modules:
        lua.execute(addon_source(name), "GoblinMind", lua.globals().GM)
    return lua


class LedgerReconcileTest(unittest.TestCase):
    def test_buyout_before_first_money_event(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Ledger", "AH"), """
                    GM.CharKey = function() return "Tester-Realm" end
                    GoblinMindSettings._money = 200
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { t = time() - 1, je = { cash = 250, ext = -250 } } },
                    } } }
                """)
                got = lua.execute("""
                    GM.Ledger.Init()
                    GM.AH.open = true
                    assert(GM.AH.Execute({ kind = "buy", itemID = 123,
                        auctionID = 101, qty = 1, total = 50 }))
                    assert(placed[1] == 101 and placed[2] == 50)
                    GoblinMindSettings._money = 150
                    fire_event("BIDS_UPDATED")
                    local tx = GM.Ledger.db.transactions
                    assert(#tx == 1 and tx[1].ty == "buy" and tx[1].je.cash == -50)
                    fire_event("PLAYER_MONEY")
                    local seeded = GM.Ledger.Accounts().cash
                    GoblinMindSettings._money = 130 -- unrelated spend
                    fire_event("PLAYER_MONEY")
                    for _ = 1, 2 do
                        _NOW.t = _NOW.t + 1
                        run_due()
                    end
                    return seeded, GM.Ledger.Accounts().cash
                """)
                print(f"{label} buyout seed / subsequent spend: {got}", flush=True)
                self.assertEqual(got, (150, 130))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", help="load addon Lua from this git revision")
    args, unittest_args = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *unittest_args])
