#!/usr/bin/env python3
"""Drive ledger reconciliation through the real addon event handlers."""

import argparse
import subprocess
import unittest

from lupa import lua51, luajit21

from test_bid_only import ADDON, ROOT, SETUP


REF = None
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))

OWNED_SETUP = """
    SlashCmdList = {}
    _NAME, _REALM = "Tester", "Realm"
    function GetRealmName() return _REALM end
    GM.AH = { open = true }
    ownedRows = {}
    C_AuctionHouse = {
        GetNumOwnedAuctions = function() return #ownedRows end,
        GetOwnedAuctionInfo = function(i) return ownedRows[i] end,
        HasFullOwnedAuctionResults = function() return true end,
    }
"""

HOOK_SETUP = """
    function hooksecurefunc(name, hook)
        local original = _G[name]
        _G[name] = function(...)
            if original then original(...) end
            hook(...)
        end
    end
    GM.CharKey = function() return "Tester-Realm" end
"""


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
    lua.execute(setup)
    for name in modules:
        lua.execute(addon_source(name), "GoblinMind", lua.globals().GM)
    return lua


class LedgerReconcileTest(unittest.TestCase):
    def test_wealth_waits_for_receivable_verification(self):
        for label, runtime in RUNTIMES:
            for claim in (50, 0):
                with self.subTest(runtime=label, claim=claim):
                    lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory", "Model/Budgets"),
                                  OWNED_SETUP)
                    got = lua.execute("""
                        local claim = ...
                        GM.AH.open = false
                        local start = time()
                        GoblinMindSettings._money = 100
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 100, rcbl = claim, ext = -100 - claim } } },
                        } } }
                        fire_event("ADDON_LOADED", "GoblinMind")
                        GM.db.wealthHist = { { t = start - 120, g = 100, a = 0, h = 0,
                            r = claim, d = 0, c = "Tester-Realm" } }
                        fire_event("PLAYER_LOGIN")
                        _NOW.t = start + 30
                        run_due()
                        assert(GM.Inventory.OwnedLoaded() and GM.Inventory.MailLoaded())
                        GoblinMindSettings._money = 105
                        GM.db.budgetFree = {}
                        _NOW.t = start + 300
                        run_due()
                        local hist = GM.db.wealthHist
                        local before, beforeRcbl = #hist, hist[#hist].r
                        local budgetAt = GM.db.budgets[1].hist[1].t - start
                        local freeAt = GM.db.budgetFree[1].t - start
                        if claim > 0 then
                            GM.AH.open = true
                            -- the flagged row verifies a claim only on
                            -- positive evidence — a journaled sell with
                            -- the proceeds mail still inbound (inject the
                            -- txn directly; Record would credit rcbl)
                            local txns = GM.Ledger.TxFor()
                            txns[#txns + 1] = { ty = "sell", i = 123, q = 1,
                                u = claim, t = time(), x = { auctionID = 101 } }
                            ownedRows[1] = { auctionID = 101, itemID = 123, status = 1,
                                buyoutAmount = claim, quantity = 1, timeLeftSeconds = 30 }
                            fire_event("OWNED_AUCTIONS_UPDATED")
                            assert(GM.Ledger._rcblTrusted)
                        end
                        _NOW.t = start + 600
                        run_due()
                        return before, beforeRcbl, budgetAt, freeAt, #hist,
                            hist[#hist].g, hist[#hist].r
                    """, claim)
                    print(f"{label} wealth, startup claim={claim}: {got}", flush=True)
                    self.assertEqual(got, (1 if claim else 2, claim, 300, 300, 2, 105, claim))

    def test_cold_seller_take_with_delayed_inbox_headers(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inboxMoney = 10
                    function GetInboxNumItems() return 1 end
                    function GetInboxInvoiceInfo() return "seller" end
                    function GetInboxHeaderInfo() return nil, nil, nil, nil, inboxMoney end
                    function TakeInboxMoney() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    TakeInboxMoney(1)
                    GoblinMindSettings._money = 110
                    fire_event("PLAYER_MONEY")
                    for _ = 1, 6 do
                        _NOW.t = _NOW.t + 0.5
                        run_due()
                    end
                    local stale = GM.Ledger.Accounts().rcbl
                    GoblinMindSettings._money = 107
                    fire_event("PLAYER_MONEY")
                    fire_event("MAIL_INBOX_UPDATE") -- still stale
                    local spent = GM.Ledger.Accounts().rcbl
                    inboxMoney = 0
                    fire_event("MAIL_INBOX_UPDATE")
                    local fresh = GM.Ledger.Accounts().rcbl
                    fire_event("MAIL_INBOX_UPDATE")
                    for _ = 1, 2 do
                        _NOW.t = _NOW.t + 0.5
                        run_due()
                    end
                    local acct = GM.Ledger.Accounts()
                    return stale, spent, fresh, acct.rcbl, acct.cash
                """)
                print(f"{label} stale / spent / refreshed / repeated / cash: {got}", flush=True)
                self.assertEqual(got, (50, 50, 40, 40, 107))

    def test_cold_seller_open_all_continues_after_wallet_seed(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { 10, 15 }
                    function GetInboxNumItems() return #inbox end
                    function GetInboxInvoiceInfo() return "seller" end
                    function GetInboxHeaderInfo(i) return nil, nil, nil, nil, inbox[i] end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    AutoLootMailItem(1)
                    _NOW.t = _NOW.t + 0.4
                    run_due() -- first nudge seeds before either payment
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    _NOW.t = _NOW.t + 0.05
                    AutoLootMailItem(1) -- Open All's next lootable row
                    GoblinMindSettings._money = 125
                    fire_event("PLAYER_MONEY")
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    for _ = 1, 8 do
                        _NOW.t = _NOW.t + 0.25
                        run_due()
                    end
                    local acct = GM.Ledger.Accounts()
                    return acct.cash, acct.rcbl
                """)
                print(f"{label} Open All cash / receivable: {got}", flush=True)
                self.assertEqual(got, (125, 25))

    def test_sequential_open_all_settles_both_takes_as_mail(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { 10, 15 }
                    function GetInboxNumItems() return #inbox end
                    function GetInboxInvoiceInfo() return "seller" end
                    function GetInboxHeaderInfo(i) return nil, nil, nil, nil, inbox[i] end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    local t = _NOW.t
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local function Pay(amount)
                        GoblinMindSettings._money = amount
                        fire_event("PLAYER_MONEY")
                        table.remove(inbox, 1)
                        fire_event("MAIL_INBOX_UPDATE")
                    end
                    local function Tick(first, last)
                        for step = first, last do
                            _NOW.t = t + step * 0.05
                            run_due()
                        end
                    end
                    AutoLootMailItem(1)
                    Pay(110)
                    Tick(1, 9)
                    local journal = GM.Ledger.db.gold
                    local first, firstSrc = GM.Ledger.Accounts().rcbl, journal[#journal].src
                    AutoLootMailItem(1)
                    Pay(125)
                    Tick(10, 40)
                    local acct = GM.Ledger.Accounts()
                    return first, firstSrc, acct.cash, acct.rcbl, journal[#journal].src
                """)
                print(f"{label} sequential Open All receivables and sources: {got}", flush=True)
                self.assertEqual(got, (40, "mail", 125, 25, "mail"))

    def test_seller_payment_arrives_after_mail_close(self):
        for label, runtime in RUNTIMES:
            for delay, money_event in ((0.5, True), (1.8, False)):
                with self.subTest(runtime=label, delay=delay, money_event=money_event):
                    lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                                  OWNED_SETUP + HOOK_SETUP + """
                        inboxMoney = 10
                        function GetInboxNumItems() return inboxMoney > 0 and 1 or 0 end
                        function GetInboxInvoiceInfo() return "seller" end
                        function GetInboxHeaderInfo() return nil, nil, nil, nil, inboxMoney end
                        function TakeInboxMoney() end
                    """)
                    got = lua.execute("""
                        local delay, moneyEvent = ...
                        local t = _NOW.t
                        GoblinMindSettings._money = 100
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                        } } }
                        fire_event("ADDON_LOADED", "GoblinMind")
                        TakeInboxMoney(1)
                        fire_event("MAIL_CLOSED")
                        inboxMoney = 0
                        for step = 1, math.ceil(delay * 10) do
                            _NOW.t = t + step / 10
                            run_due()
                        end
                        GoblinMindSettings._money = 110
                        if moneyEvent then fire_event("PLAYER_MONEY") end
                        for step = 1, 8 do
                            _NOW.t = t + delay + step / 10
                            run_due()
                        end
                        local closed = GM.Ledger.Accounts().rcbl
                        fire_event("MAIL_SHOW")
                        fire_event("MAIL_INBOX_UPDATE")
                        fire_event("MAIL_INBOX_UPDATE")
                        local acct = GM.Ledger.Accounts()
                        local src = GM.Ledger.db.gold[#GM.Ledger.db.gold].src
                        return closed, acct.cash, acct.rcbl, src or "none"
                    """, delay, money_event)
                    print(f"{label} closed, {delay}s PLAYER_MONEY={money_event}: {got}", flush=True)
                    self.assertEqual(got, (50, 110, 40, "mail"))

    def test_open_all_after_closed_partial_receipt_and_spend(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { 10, 15 }
                    function GetInboxNumItems() return #inbox end
                    function GetInboxInvoiceInfo() return "seller" end
                    function GetInboxHeaderInfo(i) return nil, nil, nil, nil, inbox[i] end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    AutoLootMailItem(1)
                    AutoLootMailItem(2)
                    fire_event("MAIL_CLOSED")
                    Tick(5)
                    GoblinMindSettings._money = 110
                    Tick(14)
                    table.remove(inbox, 1)
                    fire_event("MAIL_SHOW")
                    fire_event("MAIL_INBOX_UPDATE")
                    local first = GM.Ledger.Accounts().rcbl
                    GoblinMindSettings._money = 107
                    fire_event("PLAYER_MONEY")
                    Tick(5)
                    AutoLootMailItem(1)
                    GoblinMindSettings._money = 122
                    fire_event("PLAYER_MONEY")
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    Tick(20)
                    local acct = GM.Ledger.Accounts()
                    return first, acct.cash, acct.rcbl
                """)
                print(f"{label} closed partial / cash / remaining receivable: {got}", flush=True)
                self.assertEqual(got, (40, 122, 25))

    def test_new_auction_mail_does_not_mask_collected_invoice(self):
        for label, runtime in RUNTIMES:
            for use_aid in (True, False):
                with self.subTest(runtime=label, use_aid=use_aid):
                    lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                                  OWNED_SETUP + HOOK_SETUP + """
                        inbox = {}
                        function GetInboxNumItems() return #inbox end
                        function GetInboxInvoiceInfo(i)
                            local r = inbox[i]
                            if not r then return nil end
                            return "seller", r.item, r.buyer, r.money, r.money, 0, 0,
                                nil, nil, nil, 1, r.aid
                        end
                        function GetInboxHeaderInfo(i)
                            local r = inbox[i]
                            return nil, nil, nil, nil, r and r.money or 0
                        end
                        function AutoLootMailItem() end
                    """)
                    got = lua.execute("""
                        local useAid = ...
                        GoblinMindSettings._money = 100
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                        } } }
                        fire_event("ADDON_LOADED", "GoblinMind")
                        GM.Ledger.SeedMoney(100)
                        inbox[1] = { item = "Copper Ore", buyer = "Alice", money = 10,
                            aid = useAid and 1001 or nil }
                        AutoLootMailItem(1)
                        -- First invoice collected while an equal/larger sale arrives
                        inbox[1] = { item = useAid and "Copper Ore" or "Tin Ore",
                            buyer = useAid and "Alice" or "Bob", money = 10,
                            aid = useAid and 1002 or nil }
                        GoblinMindSettings._money = 110
                        fire_event("PLAYER_MONEY")
                        fire_event("MAIL_INBOX_UPDATE")
                        for _ = 1, 10 do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                        local acct = GM.Ledger.Accounts()
                        local src = GM.Ledger.db.gold[#GM.Ledger.db.gold].src
                        return acct.cash, acct.rcbl, src
                    """, use_aid)
                    print(f"{label} new mail masking (aid={use_aid}): {got}", flush=True)
                    self.assertEqual(got, (110, 40, "mail"))

    def test_closed_eventless_payout_followed_by_spend_below_start(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { { aid = 2001, money = 10 } }
                    function GetInboxNumItems() return #inbox end
                    function GetInboxInvoiceInfo(i)
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Silk", "Bob", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function TakeInboxMoney() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    GM.Ledger.SeedMoney(100)
                    TakeInboxMoney(1)
                    fire_event("MAIL_CLOSED")
                    -- Eventless +10 arrives after take timers, then player spends 20
                    for _ = 1, 20 do
                        _NOW.t = _NOW.t + 0.1
                        run_due()
                    end
                    GoblinMindSettings._money = 90
                    fire_event("PLAYER_MONEY")
                    for _ = 1, 10 do
                        _NOW.t = _NOW.t + 0.1
                        run_due()
                    end
                    local beforeReopen = GM.Ledger.Accounts().rcbl
                    table.remove(inbox, 1)
                    fire_event("MAIL_SHOW")
                    fire_event("MAIL_INBOX_UPDATE")
                    local acct = GM.Ledger.Accounts()
                    local src = GM.Ledger.db.gold[#GM.Ledger.db.gold].src
                    return beforeReopen, acct.cash, acct.rcbl, src
                """)
                print(f"{label} closed eventless + spend below start: {got}", flush=True)
                self.assertEqual(got, (50, 90, 40, "mail"))

    def test_spend_and_unrelated_income_during_pending_take_no_double_deduction(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { { aid = 3001, money = 10 } }
                    function GetInboxNumItems() return #inbox end
                    function GetInboxInvoiceInfo(i)
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Herb", "Cara", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    GM.Ledger.SeedMoney(100)
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    AutoLootMailItem(1)
                    fire_event("MAIL_CLOSED")
                    -- Spend 10, then unrelated +10 arrives before real payout
                    GoblinMindSettings._money = 90
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    GoblinMindSettings._money = 100
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    -- Reopen, retry, real +10 payout arrives before inbox refresh
                    fire_event("MAIL_SHOW")
                    fire_event("MAIL_INBOX_UPDATE")
                    AutoLootMailItem(1)
                    GoblinMindSettings._money = 110
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    local beforeRefresh = GM.Ledger.Accounts().rcbl
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    Tick(6)
                    local acct = GM.Ledger.Accounts()
                    return beforeRefresh, acct.cash, acct.rcbl
                """)
                print(f"{label} spend + unrelated income + retry: {got}", flush=True)
                # +10 unrelated/COD settles 10 via money, +10 seller settles 10 via mail
                # (20 total for 20 total inflows; never double-deducted).
                self.assertEqual(got, (40, 110, 30))

    def test_mixed_seller_and_cod_mail_settles_both(self):
        for label, runtime in RUNTIMES:
            for money_event in (True, False):
                with self.subTest(runtime=label, money_event=money_event):
                    lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                                  OWNED_SETUP + HOOK_SETUP + """
                        inbox = {
                            { kind = "seller", aid = 6001, money = 10 },
                            { kind = "cod", money = 20 },
                        }
                        function GetInboxNumItems() return #inbox, #inbox end
                        function GetInboxInvoiceInfo(i)
                            local r = inbox[i]
                            if not r or r.kind ~= "seller" then return nil end
                            return "seller", "Herb", "Eve", r.money, r.money, 0, 0,
                                nil, nil, nil, 1, r.aid
                        end
                        function GetInboxHeaderInfo(i)
                            local r = inbox[i]
                            return nil, nil, nil, nil, r and r.money or 0
                        end
                        function AutoLootMailItem() end
                    """)
                    got = lua.execute("""
                        local moneyEvent = ...
                        GoblinMindSettings._money = 100
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 100, rcbl = 30, ext = -130 } } },
                        } } }
                        fire_event("ADDON_LOADED", "GoblinMind")
                        GM.Ledger.SeedMoney(100)
                        local function Tick(n)
                            for _ = 1, n do
                                _NOW.t = _NOW.t + 0.1
                                run_due()
                            end
                        end
                        AutoLootMailItem(1) -- 10g seller invoice
                        AutoLootMailItem(2) -- 20g COD payment
                        -- Both payouts land before MAIL_INBOX_UPDATE
                        GoblinMindSettings._money = 130
                        if moneyEvent then
                            fire_event("PLAYER_MONEY")
                            Tick(6)
                        end
                        inbox = {}
                        fire_event("MAIL_INBOX_UPDATE")
                        Tick(6)
                        local acct = GM.Ledger.Accounts()
                        return acct.cash, acct.rcbl
                    """, money_event)
                    print(f"{label} mixed seller+COD (event={money_event}): {got}", flush=True)
                    self.assertEqual(got, (130, 0))

    def test_underbooked_invoice_does_not_double_deduct_next_take(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = {
                        { aid = 7001, money = 10 },
                        { aid = 7002, money = 10 },
                    }
                    function GetInboxNumItems() return #inbox, #inbox end
                    function GetInboxInvoiceInfo(i)
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Herb", "Fay", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    -- Underbooked rcbl (5) while two 10g seller takes are pending
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 5, ext = -105 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    GM.Ledger.SeedMoney(100)
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    AutoLootMailItem(1)
                    AutoLootMailItem(2)
                    -- First 10g payout arrives and disappears (only 5g owed on rcbl)
                    GoblinMindSettings._money = 110
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    local afterFirst = GM.Ledger.Accounts().rcbl
                    -- New sale books 20g of fresh receivables before second payout
                    GM.Ledger.Adjust("rcbl", 20, "sell")
                    GoblinMindSettings._money = 120
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    local beforeSecondRefresh = GM.Ledger.Accounts().rcbl
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    Tick(6)
                    local acct = GM.Ledger.Accounts()
                    return afterFirst, beforeSecondRefresh, acct.cash, acct.rcbl
                """)
                print(f"{label} underbooked + second take: {got}", flush=True)
                self.assertEqual(got, (0, 20, 120, 10))

    def test_cold_seed_caps_deferred_cash_with_surplus_preseed_inflow(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = {
                        { aid = 8001, money = 10 },
                        { aid = 8002, money = 10 },
                    }
                    function GetInboxNumItems() return #inbox, #inbox end
                    function GetInboxInvoiceInfo(i)
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Herb", "Gus", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    -- Cold wallet: take first 10g invoice, then receive 10g + 40g unrelated pre-seed inflow
                    AutoLootMailItem(1)
                    GoblinMindSettings._money = 150
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    -- Queue second 10g invoice before first settles
                    AutoLootMailItem(2)
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    local afterFirst = GM.Ledger.Accounts().rcbl
                    -- Second take's PLAYER_MONEY arrives before its inbox row disappears
                    GoblinMindSettings._money = 160
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    local beforeSecondRefresh = GM.Ledger.Accounts().rcbl
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    Tick(6)
                    local acct = GM.Ledger.Accounts()
                    return afterFirst, beforeSecondRefresh, acct.cash, acct.rcbl
                """)
                print(f"{label} cold surplus pre-seed inflow: {got}", flush=True)
                self.assertEqual(got, (40, 40, 160, 30))

    def test_cold_eventless_settle_seeds_with_extra_pending(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { { aid = 8003, money = 10 } }
                    function GetInboxNumItems() return #inbox, #inbox end
                    function GetInboxInvoiceInfo(i)
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Ore", "Hal", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    -- Cold wallet: eventless +10g payout settles via MAIL_INBOX_UPDATE -> SettleMail(true)
                    AutoLootMailItem(1)
                    GoblinMindSettings._money = 110
                    table.remove(inbox, 1)
                    fire_event("MAIL_INBOX_UPDATE")
                    local afterFirst = GM.Ledger.Accounts().rcbl
                    -- Subsequent non-mail receivable payment must not be swallowed by bogus pendingIn
                    GoblinMindSettings._money = 125
                    fire_event("PLAYER_MONEY")
                    Tick(8)
                    local acct = GM.Ledger.Accounts()
                    return afterFirst, acct.cash, acct.rcbl
                """)
                print(f"{label} cold eventless settle + next payment: {got}", flush=True)
                self.assertEqual(got, (40, 125, 25))

    def test_inbox_update_before_player_money_no_double_deduction(self):
        for label, runtime in RUNTIMES:
            for cold in (True, False):
                with self.subTest(runtime=label, cold=cold):
                    lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                                  OWNED_SETUP + HOOK_SETUP + """
                        inbox = { { aid = 4001, money = 10 } }
                        function GetInboxNumItems() return #inbox end
                        function GetInboxInvoiceInfo(i)
                            local r = inbox[i]
                            if not r then return nil end
                            return "seller", "Ore", "Dan", r.money, r.money, 0, 0,
                                nil, nil, nil, 1, r.aid
                        end
                        function GetInboxHeaderInfo(i)
                            local r = inbox[i]
                            return nil, nil, nil, nil, r and r.money or 0
                        end
                        function TakeInboxMoney() end
                    """)
                    got = lua.execute("""
                        local cold = ...
                        GoblinMindSettings._money = 100
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                        } } }
                        fire_event("ADDON_LOADED", "GoblinMind")
                        if not cold then GM.Ledger.SeedMoney(100) end
                        local function Tick(n)
                            for _ = 1, n do
                                _NOW.t = _NOW.t + 0.1
                                run_due()
                            end
                        end
                        TakeInboxMoney(1)
                        -- Inbox drops the invoice BEFORE GetMoney / PLAYER_MONEY updates
                        table.remove(inbox, 1)
                        fire_event("MAIL_INBOX_UPDATE")
                        local afterInbox = GM.Ledger.Accounts().rcbl
                        GoblinMindSettings._money = 110
                        fire_event("PLAYER_MONEY")
                        Tick(8)
                        local afterMoney = GM.Ledger.Accounts().rcbl
                        -- A subsequent non-mail receivable payment still settles normally
                        GoblinMindSettings._money = 125
                        fire_event("PLAYER_MONEY")
                        Tick(8)
                        local acct = GM.Ledger.Accounts()
                        return afterInbox, afterMoney, acct.cash, acct.rcbl
                    """, cold)
                    print(f"{label} inbox-before-money (cold={cold}): {got}", flush=True)
                    self.assertEqual(got, (40, 40, 125, 25))

    def test_reopen_before_inbox_load_does_not_clear_unpaid_invoice(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inbox = { { aid = 5001, money = 10 } }
                    inboxLoaded = true
                    inboxTotal = 1
                    function GetInboxNumItems()
                        if not inboxLoaded then return 0, inboxTotal end
                        return #inbox, #inbox
                    end
                    function GetInboxInvoiceInfo(i)
                        if not inboxLoaded then return nil end
                        local r = inbox[i]
                        if not r then return nil end
                        return "seller", "Herb", "Dan", r.money, r.money, 0, 0,
                            nil, nil, nil, 1, r.aid
                    end
                    function GetInboxHeaderInfo(i)
                        if not inboxLoaded then return nil, nil, nil, nil, 0 end
                        local r = inbox[i]
                        return nil, nil, nil, nil, r and r.money or 0
                    end
                    function AutoLootMailItem() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    GM.Ledger.SeedMoney(100)
                    local function Tick(n)
                        for _ = 1, n do
                            _NOW.t = _NOW.t + 0.1
                            run_due()
                        end
                    end
                    AutoLootMailItem(1)
                    fire_event("MAIL_CLOSED")
                    -- Reopen while inbox has not streamed yet (0 loaded, 1 total)
                    inboxLoaded = false
                    fire_event("MAIL_SHOW")
                    -- Unrelated money delta before MAIL_INBOX_UPDATE must not
                    -- treat the unloaded inbox as a collected invoice.
                    GoblinMindSettings._money = 95
                    fire_event("PLAYER_MONEY")
                    Tick(6)
                    local afterMoneyWhileLoading = GM.Ledger.Accounts().rcbl
                    -- Early MAIL_INBOX_UPDATE with 0 loaded / 1 total must also wait.
                    fire_event("MAIL_INBOX_UPDATE")
                    local afterPartialUpdate = GM.Ledger.Accounts().rcbl
                    -- Real inbox finishes streaming with the unpaid invoice still there.
                    inboxLoaded = true
                    fire_event("MAIL_INBOX_UPDATE")
                    local afterFullLoad = GM.Ledger.Accounts().rcbl
                    return afterMoneyWhileLoading, afterPartialUpdate, afterFullLoad
                """)
                print(f"{label} reopen while loading: {got}", flush=True)
                self.assertEqual(got, (50, 50, 50))

    def test_cold_seller_receipt_survives_mail_close(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inboxMoney = 10
                    function GetInboxNumItems() return inboxMoney > 0 and 1 or 0 end
                    function GetInboxInvoiceInfo() return "seller" end
                    function GetInboxHeaderInfo() return nil, nil, nil, nil, inboxMoney end
                    function TakeInboxMoney() end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    TakeInboxMoney(1)
                    GoblinMindSettings._money = 110
                    fire_event("PLAYER_MONEY")
                    fire_event("MAIL_CLOSED")
                    local closed = GM.Ledger.Accounts().rcbl
                    inboxMoney = 0
                    fire_event("MAIL_SHOW")
                    fire_event("MAIL_INBOX_UPDATE")
                    for _ = 1, 8 do
                        _NOW.t = _NOW.t + 0.25
                        run_due()
                    end
                    local acct = GM.Ledger.Accounts()
                    return closed, acct.cash, acct.rcbl
                """)
                print(f"{label} closed receivable / cash / refreshed receivable: {got}", flush=True)
                self.assertEqual(got, (50, 110, 40))

    def test_cold_seller_receipt_is_not_repaid_after_owned_reconcile(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"),
                              OWNED_SETUP + HOOK_SETUP + """
                    inboxMoney = 10
                    function GetInboxNumItems() return inboxMoney > 0 and 1 or 0 end
                    function GetInboxInvoiceInfo() return "seller", nil, nil, inboxMoney end
                    function GetInboxHeaderInfo() return nil, nil, nil, nil, inboxMoney end
                    function TakeInboxMoney() end
                """)
                got = lua.execute("""
                    GM.AH.open = false
                    GoblinMindSettings._money = 100
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 100, rcbl = 50, ext = -150 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    TakeInboxMoney(1)
                    GoblinMindSettings._money = 110
                    fire_event("PLAYER_MONEY")
                    fire_event("MAIL_CLOSED")
                    local closed = GM.Ledger.Accounts().rcbl
                    inboxMoney = 0
                    GM.AH.open = true
                    local txns = GM.Ledger.TxFor()
                    txns[#txns + 1] = { ty = "sell", i = 123, q = 1,
                        u = 40, t = time(), x = { auctionID = 102 } }
                    ownedRows[1] = { auctionID = 102, itemID = 123, status = 1,
                        buyoutAmount = 40, timeLeftSeconds = 60 }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    local candidate = GM.Ledger.Accounts().rcbl
                    _NOW.t = _NOW.t + 16
                    run_due()
                    assert(GM.Ledger._rcblTrusted)
                    local reconciled = GM.Ledger.Accounts().rcbl
                    GM.AH.open = false
                    fire_event("MAIL_SHOW")
                    fire_event("MAIL_INBOX_UPDATE")
                    return closed, candidate, reconciled, GM.Ledger.Accounts().rcbl
                """)
                print(f"{label} closed / candidate / reconciled / refreshed: {got}", flush=True)
                self.assertEqual(got, (50, 50, 40, 40))

    def test_cold_cash_settles_only_confirmed_seller_mail(self):
        cases = {
            "vendor sale": (110, 50),
            "eventless seller take": (110, 40),
            "late eventless seller take": (110, 40),
            "seller take with money event": (110, 40),
            "failed seller take with unrelated inflow": (110, 50),
            "ordinary money mail": (110, 50),
        }
        for label, runtime in RUNTIMES:
            for effect, expected in cases.items():
                with self.subTest(runtime=label, effect=effect):
                    lua = session(runtime, ("Model/Ledger", "Model/Vendoring"), HOOK_SETUP + """
                        local sold = false
                        GM.LinkID = function() return 123 end
                        function GetNumBuybackItems() return sold and 1 or 0 end
                        function GetBuybackItemLink() return "|Hitem:123|h[Test item]|h" end
                        function GetBuybackItemInfo() return nil, nil, 10, 1 end
                        function vendorSale()
                            sold = true
                            fire_event("BUYBACK_UPDATE")
                        end
                        inboxMoney = 10
                        function GM.MailCount() return 1 end
                        function GetInboxInvoiceInfo() return invoiceType end
                        function GetInboxHeaderInfo() return nil, nil, nil, nil, inboxMoney end
                        function TakeInboxMoney() end
                        function AutoLootMailItem() end
                    """)
                    got = lua.execute("""
                        local effect = ...
                        GoblinMindSettings._money = 100
                        local cash = effect == "vendor sale" and 100 or 60
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = cash, rcbl = 50, ext = -cash - 50 } } },
                        } } }
                        GM.Ledger.Init()
                        if effect == "vendor sale" then
                            fire_event("MERCHANT_SHOW")
                            vendorSale()
                            assert(GM.Ledger.db.transactions[1].ty == "vendor")
                        else
                            if effect ~= "ordinary money mail" then invoiceType = "seller" end
                            if effect == "eventless seller take" then
                                TakeInboxMoney(1)
                            else
                                AutoLootMailItem(1)
                            end
                        end
                        if effect == "late eventless seller take" then
                            _NOW.t = _NOW.t + 0.5
                            run_due() -- the first nudge seeds before delivery
                        end
                        GoblinMindSettings._money = 110
                        if not effect:find("eventless", 1, true) then fire_event("PLAYER_MONEY") end
                        if effect ~= "failed seller take with unrelated inflow" then
                            inboxMoney = 0
                        end
                        for _ = 1, 4 do
                            _NOW.t = _NOW.t + 0.5
                            run_due()
                        end
                        local acct = GM.Ledger.Accounts()
                        return acct.cash, acct.rcbl
                    """, effect)
                    print(f"{label} {effect}: {got}", flush=True)
                    self.assertEqual(got, expected)

    def test_cold_vendor_buy_does_not_use_replayed_cash_as_cost(self):
        for label, runtime in RUNTIMES:
            for merchant_opened in (False, True):
                with self.subTest(runtime=label, merchant_opened=merchant_opened):
                    lua = session(runtime, ("Model/Ledger", "Model/Vendoring"), HOOK_SETUP + """
                        GM.LinkID = function() return 123 end
                        function GetMerchantItemLink() return "|Hitem:123|h[Test item]|h" end
                        function GetMerchantItemInfo() return nil, nil, 20000, 1 end
                    """)
                    got = lua.execute("""
                        GoblinMindSettings._money = 900000
                        GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                            gold = { { je = { cash = 1000000, ext = -1000000 } } },
                        } } }
                        GM.Ledger.Init()
                        if ... then fire_event("MERCHANT_SHOW") end
                        BuyMerchantItem(1, 1)
                        assert(GM.Ledger.Pending().buys == 1)
                        GoblinMindSettings._money = 880000
                        fire_event("PLAYER_MONEY")
                        for _ = 1, 2 do
                            _NOW.t = _NOW.t + 1
                            run_due()
                        end
                        local basis = GM.Ledger.Basis(123)
                        GoblinMindSettings._money = 870000 -- unrelated spend
                        fire_event("PLAYER_MONEY")
                        for _ = 1, 2 do
                            _NOW.t = _NOW.t + 1
                            run_due()
                        end
                        return basis, GM.Ledger.Basis(123), GM.Ledger.Accounts().cash
                    """, merchant_opened)
                    print(f"{label} vendor buy, prior MERCHANT_SHOW={merchant_opened}: {got}",
                          flush=True)
                    basis = 20000 if merchant_opened else 0
                    self.assertEqual(got, (basis, basis, 870000))

    def test_cold_planned_vendor_buy_preserves_measured_cost(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Vendoring"), HOOK_SETUP + """
                    SlashCmdList = {}
                    _NAME = "Tester"
                    function GetRealmName() return "Realm" end
                    function GetMerchantItemLink() return "|Hitem:123|h[Test item]|h" end
                    function GetMerchantItemInfo() return nil, nil, 20000, 1 end
                    function GetMerchantItemMaxStack() return 1 end
                    function BuyMerchantItem() GoblinMindSettings._money = 880000 end
                """)
                got = lua.execute("""
                    GoblinMindSettings._money = 900000
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { je = { cash = 1000000, ext = -1000000 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    fire_event("MERCHANT_SHOW")
                    GM.MerchantBuy(1, 1)
                    assert(GM.Ledger.Pending().buys == 1)
                    fire_event("PLAYER_MONEY")
                    for _ = 1, 2 do
                        _NOW.t = _NOW.t + 1
                        run_due()
                    end
                    return GM.Ledger.Basis(123), GM.Ledger.Accounts().cash
                """)
                print(f"{label} planned cold vendor buy: {got}", flush=True)
                self.assertEqual(got, (20000, 880000))

    def test_buyout_before_first_money_event(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Model/Ledger", "Model/AH"), SETUP + """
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

    def test_empty_owned_enum_does_not_verify_replayed_receivable(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"), OWNED_SETUP)
                got = lua.execute("""
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { t = time() - 1, je = { rcbl = 250, ext = -250 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local ledger = GM.Ledger
                    local before = ledger.RcblLive()
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    local first, raw = ledger.RcblLive(), ledger.Accounts().rcbl
                    _NOW.t = _NOW.t + 14
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    local early = ledger.RcblLive()
                    _NOW.t = _NOW.t + 2
                    run_due() -- scheduled re-read confirms the sustained empty result
                    return before, first, raw, early, ledger.RcblLive(),
                        ledger.Accounts().rcbl, ledger._rcblTrusted == true
                """)
                print(f"{label} empty owned enum: {got}", flush=True)
                self.assertEqual(got, (0, 0, 250, 0, 0, 0, True))

    def test_char_key_migration_revalidates_replayed_receivable(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"), OWNED_SETUP)
                got = lua.execute("""
                    _REALM = ""
                    function GetNormalizedRealmName() return _REALM end
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { t = time() - 1, je = { rcbl = 250, ext = -250 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    local ledger = GM.Ledger
                    assert(ledger._ck == "Tester")
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    assert(ledger._rcblTrusted and ledger.RcblLive() == 0)
                    _REALM = "Realm"
                    GM.MigrateCharKeys()
                    assert(ledger._ck == "Tester-Realm" and ledger.Accounts().rcbl == 250)
                    local migrated, trusted = ledger.RcblLive("Tester-Realm"),
                        ledger._rcblTrusted == true
                    local txns = GM.Ledger.TxFor()
                    txns[#txns + 1] = { ty = "sell", i = 123, q = 1,
                        u = 250, t = time(), x = { auctionID = 101 } }
                    ownedRows[1] = { auctionID = 101, itemID = 123, quantity = 1,
                        buyoutAmount = 250, status = 1, timeLeftSeconds = 30 }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    return migrated, trusted, ledger.RcblLive("Tester-Realm"),
                        ledger._rcblTrusted == true
                """)
                print(f"{label} migrated / reverified receivable: {got}", flush=True)
                self.assertEqual(got, (0, False, 250, True))

    def test_flag_only_rows_do_not_mint_receivables(self):
        """Expired/history rows flag status~=0 exactly like real sales —
        without an invoice join or a journaled sell they must count
        nothing (the phantom-receivable gate)."""
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"), OWNED_SETUP)
                got = lua.execute("""
                    GM.AH.open = true
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {
                        gold = { { t = time() - 1, je = { rcbl = 0, ext = 0 } } },
                    } } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    -- flag-only row: whole-ask phantom until it drops
                    ownedRows[1] = { auctionID = 201, itemID = 123, status = 1,
                        buyoutAmount = 999, quantity = 200,
                        timeLeftSeconds = 300 }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    run_due()
                    local phantom = GM.Ledger.Accounts().rcbl
                    -- same row + a journaled sale still in transit =
                    -- corroborated — the real receivable (inject the
                    -- txn; Record would credit rcbl itself)
                    local txns = GM.Ledger.TxFor()
                    txns[#txns + 1] = { ty = "sell", i = 123, q = 200,
                        u = 999, t = time(), x = { auctionID = 201 } }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    run_due()
                    local real = GM.Ledger.Accounts().rcbl
                    -- collected (journal exists, countdown done):
                    -- drops back out
                    ownedRows[1].timeLeftSeconds = 0
                    _NOW.t = _NOW.t + 20
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    run_due()
                    return phantom, real, GM.Ledger.Accounts().rcbl
                """)
                print(f"{label} flag-only / corroborated / settled: {got}", flush=True)
                self.assertEqual(tuple(got), (0, 999, 0))

    def test_unverifiable_vanish_verdicts_expire_not_sell(self):
        """A row that vanishes with no cancel/sold/expiry evidence must
        book EXPIRE, not sell — Forever drops expired lots pre-deadline
        looking identical to a sale, and the sold verdict minted phantom
        revenue the books couldn't disprove (the 430g slug phantom)."""
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"), OWNED_SETUP)
                got = lua.execute("""
                    GM.AH.open = true
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {} } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    ownedRows[1] = { auctionID = 301, itemID = 123, status = 0,
                        buyoutAmount = 500, quantity = 10,
                        timeLeftSeconds = 40000 }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    ownedRows[1] = nil
                    -- empty-read must SUSTAIN 15s before the cache may
                    -- go empty (zero-result gate) — the first empty enum
                    -- only arms it
                    fire_event("OWNED_AUCTIONS_UPDATED")
                    _NOW.t = _NOW.t + 16
                    fire_event("OWNED_AUCTIONS_UPDATED")  -- cache empties,
                    -- pendingLost registers fresh
                    _NOW.t = _NOW.t + 16
                    fire_event("OWNED_AUCTIONS_UPDATED")  -- 15s → verdict
                    _NOW.t = _NOW.t + 2
                    run_due()
                    local txs = GM.Ledger.TxFor()
                    local last = txs[#txs]
                    return last and last.ty, GM.Ledger.Accounts().rcbl
                """)
                print(f"{label} unverifiable vanish verdict: {got}", flush=True)
                self.assertEqual(tuple(got), ("expire", 0))

    def test_void_unwinds_phantom_sell(self):
        """Void marks the record, reverses the pnl leg (the account that
        is never re-truthed), restores itemStats + paid basis, and drops
        the row from cashflow — reconcile-owned legs stay in the audit
        trail untouched."""
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = session(runtime, ("Core/Core", "Model/Ledger", "Model/Inventory"), OWNED_SETUP)
                got = lua.execute("""
                    GoblinMindLedger = { byChar = { ["Tester-Realm"] = {} } }
                    fire_event("ADDON_LOADED", "GoblinMind")
                    GM.Ledger.Record("sell", { itemID = 10512, qty = 3200,
                        unit = 1343, dep = 1280 })
                    local txs = GM.Ledger.TxFor()
                    local s = GM.Ledger.db.itemStats[10512]
                    local pnl0 = GM.Ledger.Accounts().pnl
                    local cf0 = GM.Ledger.Cashflow()
                    local tx = GM.Ledger.Void(#txs)
                    local cf1 = GM.Ledger.Cashflow()
                    return tx.void, pnl0, GM.Ledger.Accounts().pnl,
                        s.sellQ, s.sellT, cf0, cf1
                """)
                void, pnl0, pnl1, sellQ, sellT, cf0, cf1 = got
                print(f"{label} void: pnl {pnl0}->{pnl1}, "
                      f"sellQ={sellQ} sellT={sellT} cf {cf0}->{cf1}", flush=True)
                self.assertTrue(void)
                self.assertLess(pnl0, -4000000)   # fake profit booked
                self.assertEqual(pnl1, 0)         # reversed onto ext
                self.assertEqual(sellQ, 0)
                self.assertEqual(sellT, 0)
                self.assertGreater(cf0, 4000000)
                self.assertEqual(cf1, 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", help="load addon Lua from this git revision")
    args, unittest_args = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *unittest_args])
