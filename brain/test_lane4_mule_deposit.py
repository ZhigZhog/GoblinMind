"""Replays for the mail-to-alt finding from QA's Lane 4 re-verification."""

import argparse

from test_lane4_ui import lua51, luajit21, make_runtime


MAIL_TO_ALT = r"""
local resale, owned = ...
owned = owned or 1
local PQ = GM.PlanQueue
PQ.Show()
PQ.itemID = 123
PQ.mule = { mailTo = "Bankalt", house = "neutral", postUnit = 1000 }
GM.ItemEntry = function() return { p = 1000 } end
GM.AH.DepositCost = function(_, qty) return 100 * qty end
GM.Solver.Plan = function()
    return { qty = 2, owned = owned, spend = 900, resale = resale,
        daysToClear = 2 + owned, ev = resale * (2 + owned) - 900, steps = {
        { kind = "buy", qty = 1, unit = 400 },
        { kind = "buy", qty = 1, unit = 500 },
        { kind = "post", qty = 2 + owned, unit = 1000 },
    } }
end
PQ.Solve({}, 123)
local _, refresh = debug.getupvalue(PQ.Refresh, 1)
local ui = ui_state(refresh)
ui.skip:Click()
local plan = PQ.plan
assert(plan.steps[4].kind == "mail" and plan.steps[4].to == "Bankalt")
assert(plan.steps[5].name:find("Bankalt posts", 1, true) == 1)
return PQ.stepIndex, plan.spend, plan.deposit, plan.ev, plan.steps[4].qty,
    plan.daysToClear
"""


def check_skip_all(runtime, label, ref):
    lua = make_runtime(runtime, ref)
    lua.execute(MAIL_TO_ALT, 850, 0)
    active, deposit, net, button, pinned = lua.execute(r"""
        local PQ = GM.PlanQueue
        local _, refresh = debug.getupvalue(PQ.Refresh, 1)
        local ui = ui_state(refresh)
        ui.skip:Click()
        local step = PQ.ActiveStep()
        return step and step.name, PQ.plan.deposit, PQ.plan.ev,
            ui.exec.text:GetText(), PQ.mule ~= nil
    """)
    passed = (active, deposit, net, button, pinned) == (None, 0, 0, "PLAN DONE", False)
    print(f"{'PASS' if passed else 'FAIL'} {label}: all buys skipped: "
          f"deposit={deposit}, net={net}, active={active or 'none'}, "
          f"button={button}, route pinned={pinned}")
    return passed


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
    finished = check_skip_all(runtime, label, ref)
    return passed and revenue_ok and finished


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon sources from this Git ref")
    args = parser.parse_args()
    results = [check_mail(runtime, label, args.ref)
               for runtime, label in ((lua51, "Lua 5.1"), (luajit21, "LuaJIT"))]
    raise SystemExit(not all(results))
