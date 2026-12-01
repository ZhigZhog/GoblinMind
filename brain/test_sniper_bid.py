#!/usr/bin/env python
"""Exercise the Sniper BID cell and AH executor against a simulated WoW API."""

from pathlib import Path

from lupa import lua51, luajit21


BRAIN = Path(__file__).resolve().parent
ADDON = BRAIN.parent / "addons" / "GoblinMind"


def run_sniper_bid(runtime):
    lua = runtime.LuaRuntime()
    lua.execute((BRAIN / "sim" / "wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute("""
local function noop() end
GM.Cmd = noop
GM.View.Register = noop
GM.Money = tostring
GM.MoneyShort = tostring
GM.Ctx = function(hit) return hit end
GM.ItemQuality = noop
GM.LinkQuality = noop
GM.QualityColor = noop

local newFrame = CreateFrame
function CreateFrame(...)
    local frame = newFrame(...)
    for _, method in ipairs({
        "Add", "EnableMouseWheel", "Hide", "SetEnabled", "SetItem",
        "SetPoint", "SetShown", "SetSize", "SetText", "SetTextColor",
        "SetZebra", "Show",
    }) do
        frame[method] = noop
    end
    return frame
end

rows = {}
GM.MakeFontString = CreateFrame
GM.Widgets = {
    Btn = function() return { text = CreateFrame(), SetEnabled = noop } end,
    ColumnRow = function(_, config)
        local row = CreateFrame()
        row.name = CreateFrame()
        for _, col in ipairs(config.cols) do row[col.key] = CreateFrame() end
        rows[#rows + 1] = row
        return row
    end,
    HoverTint = noop, ScrollText = noop, Tip = noop,
    Window = CreateFrame, XBtn = CreateFrame,
}
GM.ui = { AttachRoot = CreateFrame, Row = CreateFrame,
    Adopt = CreateFrame, Text = CreateFrame }

hit = { itemID = 123, qty = 2, unit = 500, name = "test item" }
GM.Sniper = { hits = { hit }, filters = {}, PassFilters = function() return true end }
local lot = { auctionID = 456, quantity = 4, bidAmount = 1000, buyoutAmount = 500 }
bids, ledger = {}, {}
GM.Ledger = {
    Record = function(kind, entry) ledger[#ledger + 1] = { kind, entry } end,
}
C_AuctionHouse = {
    MakeItemKey = function(itemID) return { itemID = itemID } end,
    SendSearchQuery = function(key) searched = key end,
    GetNumItemSearchResults = function() return 1 end,
    GetItemSearchResultInfo = function() return lot end,
    PlaceBid = function(id, amount) bids[#bids + 1] = { id, amount } end,
}
""")
    for name in ("AH", "Auctioning", "Shopping", "SniperUI"):
        path = ADDON / f"{name}.lua"
        lua.execute(path.read_text(encoding="utf-8"), "GoblinMind", lua.globals().GM,
                    name=f"@{path.name}")
    lua.execute("""
GM.AH.open = true
GM.SniperUI.Show()
local cell = rows[1].bidBtn
local function click() cell._scripts.OnClick(cell, "LeftButton") end
click()
assert(hit.state == "scanning" and hit.wantBid and searched.itemID == hit.itemID)
fire_event("ITEM_SEARCH_RESULTS_UPDATED", searched)
assert(hit.state == "ready" and hit.live.id == 456 and hit.live.qty == 4)
assert(#bids == 0 and #ledger == 0, "arming must not place or journal a bid")

local ok, err = xpcall(click, debug.traceback)
if not ok then error(("placement failed (%d bids placed): %s"):format(#bids, err), 0) end
assert(#bids == 1 and bids[1][1] == 456 and bids[1][2] == 1001)
assert(#ledger == 1 and ledger[1][1] == "bid")
local entry = ledger[1][2]
assert(entry.itemID == 123 and entry.auctionID == 456 and entry.qty == 4 and entry.unit == 250)
assert(hit.done and not hit.state and not hit.wantBid)
""", name="@sniper_bid_test")


if __name__ == "__main__":
    failed = False
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        try:
            run_sniper_bid(runtime)
        except runtime.LuaError as exc:
            failed = True
            print(f"{label}: FAIL {exc}")
        else:
            print(f"{label}: PASS Sniper BID placed 1001 copper on auction 456; ledger recorded 4 items at 250 copper each")
    raise SystemExit(int(failed))
