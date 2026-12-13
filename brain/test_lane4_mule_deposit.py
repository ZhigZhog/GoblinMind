"""Replays for the mail-to-alt finding from QA's Lane 4 re-verification."""

import argparse

from test_lane4_ui import lua51, luajit21, make_runtime


MAIL_TO_ALT = r"""
local resale = ...
local PQ = GM.PlanQueue
PQ.Show()
PQ.itemID = 123
PQ.mule = { mailTo = "Bankalt", house = "neutral", postUnit = 1000 }
GM.ItemEntry = function() return { p = 1000 } end
GM.AH.DepositCost = function(_, qty) return 100 * qty end
GM.Solver.Plan = function()
    return { qty = 2, owned = 1, spend = 900, resale = resale,
        daysToClear = 3, ev = resale * 3 - 900, steps = {
        { kind = "buy", qty = 1, unit = 400 },
        { kind = "buy", qty = 1, unit = 500 },
        { kind = "post", qty = 3, unit = 1000 },
    } }
end
PQ.Solve({}, 123)
local _, refresh = debug.getupvalue(PQ.Refresh, 1)
local ui = ui_state(refresh)
ui.skip:Click()
local plan = PQ.plan
assert(plan.steps[4].kind == "mail" and plan.steps[4].to == "Bankalt")
return PQ.stepIndex, plan.spend, plan.deposit, plan.ev, plan.steps[4].qty,
    plan.daysToClear
"""


def check_mail(runtime, label, ref):
    lua = make_runtime(runtime, ref)
    step, spend, deposit, net, qty, days = lua.execute(MAIL_TO_ALT, 0)
    passed = (step, spend, deposit, net, qty, days) == (2, 500, 200, -700, 2, 2)
    print(f"{'PASS' if passed else 'FAIL'} {label}: mail-to-alt after SKIP: "
          f"step={step}, spend={spend}, deposit={deposit}, net={net}, mailed={qty}, days={days}")
    lua = make_runtime(runtime, ref)
    _, _, deposit, net, _, _ = lua.execute(MAIL_TO_ALT, 850)
    revenue_ok = (deposit, net) == (200, 1000)
    print(f"{'PASS' if revenue_ok else 'FAIL'} {label}: alt's net includes destination "
          f"sale proceeds: deposit={deposit}, net={net}")
    return passed and revenue_ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon sources from this Git ref")
    args = parser.parse_args()
    results = [check_mail(runtime, label, args.ref)
               for runtime, label in ((lua51, "Lua 5.1"), (luajit21, "LuaJIT"))]
    raise SystemExit(not all(results))
