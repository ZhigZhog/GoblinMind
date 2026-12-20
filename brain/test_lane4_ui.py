"""Lane 4 regressions using the addon UI and real button handlers."""

import argparse
import re

from lupa import lua51, luajit21

from test_lkeys import MIND, SETUP, UI, read


def make_runtime(runtime, ref, measure=None):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute(read(f"brain/sim/{name}"))
    lua.globals().record_missing = lambda key: None
    lua.globals().measure_text = measure or (lambda fs:
        len(plain(fs.GetText(fs))) * (fs.fontSize or 10) * 0.55)
    lua.execute(SETUP)
    lua.execute("""
        local methods = getmetatable(CreateFrame('Frame')).__index
        function methods:SetTextHeight(height) self.fontSize = height end
        function methods:SetWordWrap(wrap) self.wrap = wrap end
        function methods:SetMaxLines(lines) self.maxLines = lines end
    """)
    ui_files = re.findall(r'<Script file="([^"]+)"', read(UI + "embeds.xml", ref))
    mind_files = [line for line in read(MIND + "GoblinMind.toc", ref).splitlines()
                  if line.endswith(".lua")]
    for root, files in ((UI, ui_files), (MIND, mind_files)):
        for name in files:
            path = root + name.replace("\\", "/")
            args = ("GoblinMind", lua.globals().GM) if root == MIND else ()
            if name.replace("\\", "/") == "Plan/PlanQueue.lua":
                lua.execute("""
                    local L = GM.L
                    GM.L = function(key)
                        if key == "reset signal" then return "potential reset signal" end
                        return L(key)
                    end
                """)
            lua.execute(read(path, ref), *args, name="@" + path)
    lua.execute('fire_event("ADDON_LOADED", "GoblinMind")')
    return lua


def plain(text):
    return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", text)


EXECUTE_PLAN = r"""
local PQ = GM.PlanQueue
GM.AH.open = true
GM.AH.DepositCost = function(_, qty) return math.floor(31672 * qty / 6) end
local plan = { itemID = 123, qty = 5, spend = 140390, deposit = 31672,
    ev = -14754, relisted = 1, daysToClear = 6, steps = {} }
for i = 1, 5 do
    local price = i == 5 and 29998 or 27598
    plan.steps[i] = {kind = "buy", qty = 1, unit = price, total = price}
end
plan.steps[6] = {kind = "cancel", qty = 1, unit = 27598}
plan.steps[7] = {kind = "mailcollect", qty = 1}
plan.steps[8] = {kind = "post", qty = 6, unit = 27598}
assert(PQ.Enqueue(plan))
local _, refresh = debug.getupvalue(PQ.Refresh, 1)
local ui = ui_state(refresh)
ui.skip:Click()
ui.skip:Click()
return plan, PQ, ui
"""

PLAN_SIGNAL = r"""
local PQ = GM.PlanQueue
PQ.itemID = 123
PQ.ctx = {entry = {reset = {below = 27598, gap = 389901129}}}
PQ.Refresh()
"""

AUCTION_STRESS = r"""
GM.Inventory.MineRows = function()
    return {{ id = 123, name = "Copper Ore", unit = 93761929299, qty = 500 }}
end
GM.Inventory.BidRows = function()
    return {{ id = 123, status = "won", name = "Copper Ore", wonAt = time() - 1800,
        remain = 7200, ourBid = 15161561992999, curBid = 18161561988888, buyout = 21161561977777 },
        { id = 123, name = "Copper Ore", ourBid = 100 }}
end
GM.MyAuctions.Show()
local ui = ui_state(GM.MyAuctions.Refresh)
return ui.mRows[1], ui.bRows[1], ui.bRows[2]
"""

WEALTH_STRESS = r"""
GM.Overview.Show()
local ui = ui_state(GM.Overview.Refresh)
GetMoney = function() return 982474123498 end
GM.Inventory.HeldValue = function() return 182340789900 end
GM.Inventory.PostedValue = function() return 670803410999 end
GM.Inventory.OwnedAt = function() return time() - 5600 end
GM.Ledger.Accounts = function()
    return { rcbl = 40880999999, dep = 12345235000, posted = 0, pnl = 0 }
end
GM.Overview.RefreshChart()
return ui
"""

GROUPS_STRESS = r"""
GM.GroupsUI.Show()
local row = ui_state(GM.GroupsUI.Refresh).memRows[1]
row.name:SetText("Copper Ore")
row.sub:SetText("A very long subtitle marking the purpose of this group’s explicit member row\n|cffff5cceSECOND LINE — must not show|r")
row.vel:SetText("999")
row:Show()
return row
"""

PANE_CHECKS = {
    "Recent Ledger hides CLEAR on HOME and restores it on PLAN": r"""
        local PQ = GM.PlanQueue
        GM.AH.open = false
        assert(PQ.Enqueue({mode = "warehousing", steps = {{kind = "note"}}}))
        local _, refresh = debug.getupvalue(PQ.Refresh, 1)
        local ui = ui_state(refresh)
        assert(ui.clear:IsVisible() and not ui.home:IsVisible())
        ui.frame._gmTabs[1]:Click()
        local homeClean = find_text(ui.home, "RECENT LEDGER") ~= nil
            and not ui.clear:IsVisible()
        ui.frame._gmTabs[2]:Click()
        local restored = ui.clear:IsVisible() and not ui.home:IsVisible()
        ui.clear:Click()
        return homeClean and restored and not PQ.plan and not ui.clear:IsVisible()
    """,
    "planner freshness hides global timestamps for a missing realm": r"""
        local _, refresh = debug.getupvalue(GM.PlanQueue.Refresh, 1)
        local ui = ui_state(refresh)
        local now = time()
        GoblinMindDB = { generated = now - 30, realmAge = now - 60,
            regionAge = now - 90, dataAge = now - 60,
            realms = { OtherRealm = { dataAge = now - 60, items = {} } } }
        GM.PlanQueue.Refresh()
        local dark = ui.age:GetText()
        GoblinMindDB.realms[GM.Scope()] = { dataAge = now - 180, items = {} }
        GM.PlanQueue.Refresh()
        local lit = ui.age:GetText():gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
        return dark:find("no data for this realm", 1, true)
            and not dark:find("sync ", 1, true)
            and lit:find("DB 3m sync 30s rgn 1m", 1, true)
    """,
    "settings exposes full parser diagnostics without wrapping names": r"""
        GM.Settings.Show()
        local ui = ui_state(GM.Settings.Refresh)
        ui.tabs.btns.profile:Click()
        ui.srcName:SetText("example")
        ui.srcExpr:SetText("1g @")
        local add = find_text(ui.srcMsg.parent, "ADD").parent
        add:Click()
        if add._scripts.OnEnter then add._scripts.OnEnter(add) end
        local hint = GM.ui._hint
        return hint and hint:IsVisible() and hint._body.wrap == true
            and hint._body:GetText():find('unexpected char "@"', 1, true) ~= nil
            and ui.srcRows[1].n.wrap == false
    """,
    "my auctions cells and won-bid delivery time": r"""
        GM.Inventory.BidRows = function()
            return {{ id = 123, status = "won", name = "Copper Ore",
                wonAt = time() - 1800, remain = 7200, ourBid = 100 }}
        end
        GM.MyAuctions.Show()
        local ui = ui_state(GM.MyAuctions.Refresh)
        local m, b = ui.mRows[1], ui.bRows[1]
        local function bounded(fs, stop)
            return fs:GetWidth() > 0 and fs.wrap == false
                and fs.points[1].x + fs:GetWidth() <= stop
        end
        return b.time:GetText() == "30m"
            and bounded(m.lot, 420) and bounded(m.time, 760)
            and bounded(b.our, 300) and bounded(b.cur, 390)
            and bounded(b.bo, 480) and bounded(b.time, 560)
    """,
    "overview split ends before the range controls": r"""
        GM.Overview.Show()
        local ui = ui_state(GM.Overview.Refresh)
        local lastPoint = ui.kpiSplit.points[2]
        return lastPoint and lastPoint.peer == ui.winSegs[1]
            and lastPoint.rel == "LEFT" and lastPoint.x < 0
            and ui.kpiSplit.wrap == false
    """,
    "groups member subtitle is one line": r"""
        GM.GroupsUI.Show()
        local row = ui_state(GM.GroupsUI.Refresh).memRows[1]
        return row.sub.wrap == false
    """,
    "writ price, crafter, status and age cells": r"""
        GM.WritsUI.Build(UIParent)
        local ui = ui_state(GM.WritsUI.Paint)
        local r, wr = ui.sRows[1], ui.wRows[1]
        return r.price.points[1].x + r.price:GetWidth() < r.who.points[1].x
            and r.price.wrap == false and wr.state.wrap == false and wr.age.wrap == false
    """,
    "crafting recipe columns": r"""
        GM.CraftingUI.Show()
        local ui = ui_state(GM.CraftingUI.Refresh)
        local r = ui.recRows[1]
        local function left(fs) return fs.points[1].x end
        return left(r.skill) + r.skill:GetWidth() <= left(r.name)
            and left(r.can) == 282 and r.can:GetWidth() == 58
            and left(r.sale) > left(r.can) + r.can:GetWidth()
            and left(r.sale) + r.sale:GetWidth() < r:GetWidth() - 42
            and r.profit.wrap == false and r.sale.wrap == false
    """,
}


def run(runtime, label, ref):
    lua = make_runtime(runtime, ref)
    plan, queue, ui = lua.execute(EXECUTE_PLAN)
    deposit, net = 21114, -1436
    skipped = all("SKIPPED" in ui.rows[i].act.GetText(ui.rows[i].act)
                  for i in (1, 2))
    passed = (queue.stepIndex, plan.spend, plan.deposit, plan.ev, skipped) == (
        3, 85194, deposit, net, True)
    print(f"{'PASS' if passed else 'FAIL'} {label}: two skips, step "
          f"{queue.stepIndex}/8, spend={plan.spend}, deposit={plan.deposit}, "
          f"net={plan.ev}, rows marked skipped={skipped} "
          f"(expected deposit={deposit}, net={net}, skipped=True)")
    price = ui.rows[6].price.GetText(ui.rows[6].price)
    listing = price.startswith("listed ") and "/ea" not in price
    print(f"{'PASS' if listing else 'FAIL'} {label}: cancel listing price {price!r}")
    stat_layout = lua.eval(r'''function(ui)
        local label, value = ui.statLabel["listed"], ui.statText["listed"]
        return label:GetWidth(), value:GetWidth(),
            label.wrap == false and value.wrap == false and ui.statHint.wrap == false
    end''')
    left, right, single_line = stat_layout(ui)
    bounded = min(left, right) > 0 and left + right <= 248 and single_line
    print(f"{'PASS' if bounded else 'FAIL'} {label}: stat widths "
          f"{left}+{right}, single-line={single_line}")
    pretty = lua.eval(r'''function(ui)
        local range = ui.stepRange
        if not range then return "missing", "missing" end
        local first = (range:GetText():gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""))
        ui.list._scripts.OnMouseWheel(ui.list, -1)
        return first, (range:GetText():gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""))
    end''')
    first, last = pretty(ui)
    ranged = (first, last) == ("1–6 of 8", "3–8 of 8")
    print(f"{'PASS' if ranged else 'FAIL'} {label}: step range {first!r} → {last!r}")
    pane_results = []
    for name, scenario in PANE_CHECKS.items():
        ok = bool(lua.execute(scenario))
        print(f"{'PASS' if ok else 'FAIL'} {label}: {name}")
        pane_results.append(ok)

    lua.execute(PLAN_SIGNAL)
    signal_label, signal = ui.statLabel["reset signal"], ui.statText["reset signal"]
    signal_text = plain(signal.GetText(signal))
    label_text = signal_label.GetText(signal_label)
    label_fits = (label_text == "potential reset signal"
                  and signal_label.GetStringWidth(signal_label) <= signal_label.GetWidth(signal_label))
    signal_fits = fits_with_ellipsis(signal)
    row = lua.execute(GROUPS_STRESS)
    top, right = row.sub.points[1], row.sub.points[2]
    groups_fit = (row.sub.maxLines == 1 and row.sub.wrap is False
                  and top.point == "TOPLEFT"
                  and right.point == "TOPRIGHT" and right.y == top.y + row.GetHeight(row) / 2
                  and 0 < row.sub.GetHeight(row.sub) <= row.GetHeight(row) + top.y)
    lot, bid, short = lua.execute(AUCTION_STRESS)
    auction_values = (lot.unit, lot.lot, bid.our, bid.cur, bid.bo)
    auctions_fit = all(map(fits_with_ellipsis, auction_values)) and plain(short.our.GetText(short.our)) == "1s 0c"
    overview = lua.execute(WEALTH_STRESS)
    cutoff = overview.chart.GetWidth(overview.chart) + overview.winSegs[1].points[1].x - overview.winSegs[1].GetWidth(overview.winSegs[1]) - 10
    split_width = cutoff - (20 + overview.kpiTotal.GetStringWidth(overview.kpiTotal))
    split_fit = fits_with_ellipsis(overview.kpiSplit, split_width)
    extra = {
        f"SIGNAL label {label_text!r}, full label fits={label_fits}; value {signal_text!r}": label_fits and signal_fits,
        f"GROUPS subtitle within 22px row: max lines={row.sub.maxLines}, height={row.sub.GetHeight(row.sub)}": groups_fit,
        f"MY AUCTIONS unit/lot/bids: {[plain(fs.GetText(fs)) for fs in auction_values]!r}": auctions_fit,
        f"OVERVIEW wealth split: {plain(overview.kpiSplit.GetText(overview.kpiSplit))!r}": split_fit,
    }
    for name, ok in extra.items():
        print(f"{'PASS' if ok else 'FAIL'} {label}: {name}")
    return passed and ranged and listing and bounded and all(pane_results) and all(extra.values())


def fits_with_ellipsis(fs, width=None):
    text = fs.GetText(fs)
    return (plain(text).endswith("…") and fs.GetStringWidth(fs) <=
            (fs.GetWidth(fs) if width is None else width)
            and text.count("|c") == text.count("|r"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon sources from this Git ref")
    args = parser.parse_args()
    results = [run(lua51, "Lua 5.1", args.ref), run(luajit21, "LuaJIT", args.ref)]
    raise SystemExit(not all(results))
