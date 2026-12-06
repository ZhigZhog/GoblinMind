"""Exercise Reset, Shopping and My Auctions with the real GoblinUI layout."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "brain" / "sim"
MODELS = r"""
local function noop() end
DEFAULT_CHAT_FRAME = { AddMessage = noop }
GM.Cmd = noop
C_AuctionHouse = {}
GM.FramePark = { Park = noop, Restore = noop }
GM.AH = { open = true, shop = {}, shopSubs = {},
    ShopState = function() return {kind = "none"} end,
    BookLive = function() return true end }
GM.PlanQueue = {}
GM.Reset = { SyncAll = noop, Data = function()
    return {opps = opportunities or {}, positions = positions or {},
        headroom = 250000, exposure = 0}
end }
GM.Ctx = function(id) return {name = GM.ItemName(id)} end
GM.ItemName = GM.ItemNameOr
GM.NameColor = function(_, role) return GM.RGB(role or "text") end
GM.QHex = function() end
GM.Inventory = { QueryOwned = noop, QueryBids = noop,
    RefreshOwned = noop, RefreshBids = noop, MineRows = function() return {} end,
    BidRows = function() return {} end, OwnedAt = function() return owned_at end }
GM.Auctioning = { BagItems = function() return {} end,
    QueueScan = function(id) scanned = id end }
GM.Price = function() return 2000 end
GM.Groups = { GetOps = function() return {} end, EvalOp = function() end }
GM.MarketUI = { Build = function(parent) return CreateFrame("Frame", nil, parent) end,
    Refresh = noop }
ITEM_DB[123] = { name = "Copper Ore" }
function flush_ui()
    for _, f in ipairs(_FRAMES) do
        if f:IsVisible() and f._scripts.OnUpdate then f._scripts.OnUpdate(f, 0) end
    end
end
function ah_session(open)
    GM.AH.open = open
    fire_event(open and "AUCTION_HOUSE_SHOW" or "AUCTION_HOUSE_CLOSED")
    _NOW.t = _NOW.t + 0.25
    run_due()
end
"""


def window_runtime(runtime, ref=None):
    lua = runtime.LuaRuntime()
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute((SIM / name).read_text(encoding="utf-8"))
    lua.execute(MODELS)

    def load(path, *args):
        source = (subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT)
                  .decode("utf-8") if ref else (ROOT / path).read_text(encoding="utf-8"))
        lua.execute(source, *args, name=f"@{path}")

    for module in ("Libs/LibStub", "Core/Core", "Core/Theme", "Layout/Layout"):
        load(f"addons/GoblinUI/{module}.lua")
    for module in ("Theme", "Time", "GoblinUIHost", "ViewMgr", "Model", "Widgets",
                   "Dashboard", "ResetUI", "AHUI", "Shopping", "MyAuctions"):
        load(f"addons/GoblinMind/{module}.lua", "GoblinMind", lua.globals().GM)
    return lua


SCENARIO = r"""
local V = GM.View
GM.AHUI.Show()
flush_ui()
local ah = ui_state(GM.AHUI.Refresh)
local function check_dock(expected)
    flush_ui()
    return ah.rs:GetHeight() == expected
end
local empty = check_dock(24)
    and find_text(ah.rs, "Reset planner · nothing to act on") ~= nil
local expanded, collapsed, reclaimed = false, false, false
for _, page in ipairs({"shop", "mine", "market"}) do
    ah.pageTabs.btns[page]:Click()
    flush_ui()
    local pane = page == "shop" and ah.shopRow.frame
        or page == "mine" and ah.mineCol.frame or ah.mp
    local before = pane:GetHeight()
    local toggle = find_text(ah.frame, "EXPAND")
    if toggle then
        toggle.parent:Click()
        expanded = check_dock(168) and GM.Model.Pref("resetDockExpanded") == true
        local delta = before - pane:GetHeight()
        reclaimed = (reclaimed or page == "shop") and delta == 144
        find_text(ah.frame, "COLLAPSE").parent:Click()
        collapsed = check_dock(24) and GM.Model.Pref("resetDockExpanded") == false
    end
end
check("empty Reset dock is 24 units", empty)
check("all AH tabs reclaim 144 units", reclaimed)
check("Reset expansion toggle persists", expanded and collapsed)
opportunities = {{itemID = 123, qty = 5, avg = 100, cost = 500,
    target = 250, margin = 1.1, profit = 500}}
V.Refresh("ah")
check("opportunities auto-expand and expose an action", check_dock(168)
    and find_text(ah.frame, "PLAN") ~= nil)
opportunities = nil
positions = {{itemID = 123, target = 250}}
V.Refresh("ah")
check("tracked positions auto-expand and expose an action", check_dock(168)
    and find_text(ah.frame, "ABORT") ~= nil)
positions = nil
V.Refresh("ah")
check("automatic expansion does not change the preference", check_dock(24))

V.Show("market")
local shop = ui_state(GM.Shopping.Refresh)
GM.Shopping.itemID = 123
GM.Shopping.asks = {{itemID = 123, qty = 3, unit = 1200}}
V.Refresh("market")
check("SCAN is disabled with a reason even when results remain",
    not shop.action:IsEnabled() and find_text(shop.frame, "Target an item in PLAN to scan") ~= nil)
shop.action:Click()
check("blocked SCAN does not dispatch", scanned == nil)
GM.PlanQueue.plan = {itemID = 123}
V.Refresh("market")
shop.action:Click()
check("a plan target clears the reason and runs SCAN", scanned == 123
    and find_text(shop.frame, "Target an item in PLAN to scan") == nil)
ah_session(false)
check("closing the AH updates SCAN and its inline reason", not shop.action:IsEnabled()
    and find_text(shop.frame, "Open the Auction House") ~= nil)

owned_at = time() - 720
V.Show("auctions")
local auctions = ui_state(GM.MyAuctions.Refresh)
flush_ui()
local h = auctions.frame:GetHeight()
local foot_y = auctions.foot.points[1].y
local stalePosted = find_text(auctions.frame, "Last refreshed 12m ago") ~= nil
auctions.segs[2]:Click()
flush_ui()
check("POSTED and BAGS have the same height", auctions.frame:GetHeight() == h)
check("both My Auctions tabs leave room for a stationary footer",
    auctions.foot.points[1].y == foot_y and -foot_y + auctions.foot:GetHeight() <= h - 10)
check("both My Auctions tabs show cached freshness", stalePosted
    and find_text(auctions.frame, "Last refreshed 12m ago") ~= nil)
ah_session(true)
local liveBags = find_text(auctions.frame, "Live") ~= nil
auctions.segs[1]:Click()
check("both My Auctions tabs show live freshness", liveBags
    and find_text(auctions.frame, "Live") ~= nil)
"""


def run(runtime, label, ref):
    lua = window_runtime(runtime, ref)
    passed = []

    def check(name, result):
        passed.append(bool(result))
        print(f"{'PASS' if result else 'FAIL'} {label}: {name}")

    lua.globals().check = check
    lua.execute(SCENARIO)
    print(f"{label}: {sum(passed)}/{len(passed)} checks passed")
    return all(passed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load production Lua from a Git ref")
    args = parser.parse_args()
    results = [run(lua51, "Lua 5.1", args.ref), run(luajit21, "LuaJIT 2.1", args.ref)]
    raise SystemExit(0 if all(results) else 1)
