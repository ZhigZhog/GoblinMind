"""Replays for the Overview footer finding from QA's Lane 4 re-verification."""

import argparse

from test_lane4_ui import lua51, luajit21, make_runtime, plain


OVERVIEW_FOOTER = r"""
sqrt = math.sqrt
local methods = getmetatable(CreateFrame("Frame")).__index
function methods:SetRotation() end
GM.Overview.Show()
local ui = ui_state(GM.Overview.Refresh)
local width = ...
if width then ui.chart:SetWidth(width) end
local t = time()
GM.Model.WealthHist = function()
    return {{t = t - 86400, g = 1234567890123456},
        {t = t - 43200, g = 5234567890123456},
        {t = t, g = 9234567890123456}}
end
GM.Ledger.Accounts = function()
    return { posted = 1234567890123456, dep = 2234567890123456,
        rcbl = 3234567890123456, pnl = -4234567890123456 }
end
GM.Ledger.RcblLive = function() return 3234567890123456 end
GM.Ledger.Cashflow = function() return 7234567890123456, 0 end
GM.Overview.RefreshChart()
return ui
"""


def run(runtime, ref, scenario, measure=None, width=None):
    return make_runtime(runtime, ref, measure).execute(scenario, width)


def check_footer(runtime, label, ref):
    results = []
    for width in (None, 455):
        ui = run(runtime, ref, OVERVIEW_FOOTER, width=width)
        ledger, flow = ui.kpiLedger, ui.kpiFlow
        ledger_text, flow_text = plain(ledger.GetText(ledger)), plain(flow.GetText(flow))
        right = (ledger.points[1].x + ledger.GetStringWidth(ledger)
                 + flow.points[1].x + flow.GetStringWidth(flow))
        limit = ui.chart.GetWidth(ui.chart) - 10
        passed = (right <= limit and ledger.wrap is False and flow.wrap is False
                  and ledger_text.startswith("ledger ") and ledger_text.endswith("…")
                  and flow_text.startswith("trading ") and flow_text.endswith("…") == (width is not None))
        print(f"{'PASS' if passed else 'FAIL'} {label}: Overview footer right={right:.1f}px, "
              f"limit={limit}px, ledger ellipsis={ledger_text.endswith('…')}; flow={flow_text!r}")
        results.append(passed)
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon sources from this Git ref")
    args = parser.parse_args()
    results = [check_footer(runtime, label, args.ref)
               for runtime, label in ((lua51, "Lua 5.1"), (luajit21, "LuaJIT"))]
    raise SystemExit(not all(results))
