#!/usr/bin/env python3
"""Regression tests for group mailing preserving unrelated compose drafts."""

from pathlib import Path
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
BANKING = ROOT / "addons" / "GoblinMind" / "Model/Banking.lua"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))

HARNESS = """
local state = {
    bags = {},
    draft = {},
    groups = {},
    cursor = nil,
    mailOpen = true,
    draftMoney = 0,
    draftCod = 0,
    fiveReturn = false,
    sent = {},
    ledger = {},
    messages = {},
    clears = 0,
    plan = nil,
    shown = false,
}

tinsert = table.insert
format = string.format

GM = {
    Groups = {},
    PlanQueue = {},
    Ledger = {
        Basis = function() return 100 end,
        Record = function(kind, rec)
            state.ledger[#state.ledger + 1] = {
                kind = kind,
                itemID = rec.itemID,
                qty = rec.qty,
                to = rec.to,
                cod = rec.cod,
            }
        end,
    },
    CarriedBagMax = function() return 0 end,
    BankContainerList = function() return {} end,
    ItemName = function(id) return id and ("Item " .. id) or nil end,
    CC = function() return "" end,
    Print = function(msg) state.messages[#state.messages + 1] = msg end,
}

MailFrame = { IsShown = function() return state.mailOpen end }
ATTACHMENTS_MAX_SEND = 12

C_Container = {
    GetContainerNumSlots = function(bag)
        return state.bags[bag] and #state.bags[bag] or 0
    end,
    GetContainerItemInfo = function(bag, slot)
        local row = state.bags[bag] and state.bags[bag][slot]
        if row and row.itemID then return row end
        return nil
    end,
    PickupContainerItem = function(bag, slot)
        local row = state.bags[bag] and state.bags[bag][slot]
        if row and row.itemID then
            state.cursor = { bag = bag, slot = slot, itemID = row.itemID, count = row.stackCount }
            state.bags[bag][slot] = false
        end
    end,
}

function GetSendMailItem(i)
    local row = state.draft[i]
    if not row then return nil end
    if state.fiveReturn then
        return row.name or ("Item " .. row.itemID), row.itemID, "tex", row.count, 2
    end
    return row.name or ("Item " .. row.itemID), row.itemID, "tex", row.count
end

function ClickSendMailItemButton(i)
    if not state.cursor then return end
    local idx = i
    if not idx then
        for k = 1, 12 do
            if not state.draft[k] then idx = k break end
        end
    end
    if idx and not state.draft[idx] then
        state.draft[idx] = {
            itemID = state.cursor.itemID,
            count = state.cursor.count,
            name = "Item " .. state.cursor.itemID,
        }
        state.cursor = nil
    end
end

function GetSendMailMoney() return state.draftMoney end
function SetSendMailMoney(c) state.draftMoney = c or 0 end
function GetSendMailCOD() return state.draftCod end
function SetSendMailCOD(c) state.draftCod = c or 0 end
function ClearSendMail()
    state.clears = state.clears + 1
    state.draft = {}
    state.draftMoney = 0
    state.draftCod = 0
end

function enable_hooks()
    function hooksecurefunc(a, b, c)
        local tbl, name, fn
        if type(a) == "table" then
            tbl, name, fn = a, b, c
        else
            tbl, name, fn = _G, a, b
        end
        local orig = tbl[name]
        tbl[name] = function(...)
            local r1, r2, r3, r4 = orig(...)
            fn(...)
            return r1, r2, r3, r4
        end
    end
end

function SendMail(to, subject, body)
    local attached = {}
    for i = 1, 12 do
        local row = state.draft[i]
        if row then
            attached[#attached + 1] = { slot = i, itemID = row.itemID, count = row.count }
        end
    end
    state.sent[#state.sent + 1] = {
        to = to,
        subject = subject,
        body = body,
        money = state.draftMoney,
        cod = state.draftCod,
        items = attached,
    }
    state.draft = {}
    state.draftMoney = 0
    state.draftCod = 0
end

GM.Groups.List = function() return state.groups end
GM.Groups.Leaf = function(path) return path:match("[^/]+$") end
GM.Groups.GetOpsForPath = function(path, op)
    local g = GM.Groups.db.groups[path]
    return g and g.ops and g.ops[op] or {}
end
GM.Groups.IterateItems = function(path)
    local items, i = GM.Groups.db.groups[path].items, 0
    return function() i = i + 1; return items[i] end
end
GM.PlanQueue.SetScanPlan = function(plan) state.plan = plan end
GM.PlanQueue.Show = function() state.shown = true end

function setup(cfg)
    state.bags = cfg.bags or {}
    state.draft = cfg.draft or {}
    state.groups = cfg.groups or {}
    state.cursor = nil
    state.mailOpen = cfg.mailOpen ~= false
    state.draftMoney = cfg.draftMoney or 0
    state.draftCod = cfg.draftCod or 0
    state.fiveReturn = cfg.fiveReturn == true
    state.sent = {}
    state.ledger = {}
    state.messages = {}
    state.clears = 0
    state.plan = nil
    state.shown = false
    GM.Groups.db = { groups = {} }
    for _, g in ipairs(state.groups) do
        GM.Groups.db.groups[g.path] = g
    end
end

function set_draft_slot(i, itemID, count)
    state.draft[i] = { itemID = itemID, count = count, name = "Item " .. itemID }
end

function get_state() return state end
"""


def to_py(runtime, value):
    if runtime.lua_type(value) == "table":
        return {k: to_py(runtime, v) for k, v in value.items()}
    return value


def load_env(runtime, with_hooks=True):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(HARNESS)
    if with_hooks:
        lua.globals().enable_hooks()
    lua.execute(BANKING.read_text(encoding="utf-8"), "GoblinMind", lua.globals().GM)
    return lua


def bag_qty(state, item_id):
    total = 0
    for slots in state["bags"].values():
        for row in slots.values():
            if isinstance(row, dict) and row.get("itemID") == item_id:
                total += row.get("stackCount", 0)
    return total


def draft_items(state):
    return sorted(
        (slot, row["itemID"], row["count"])
        for slot, row in state["draft"].items()
        if isinstance(row, dict)
    )


class MailDraftGuardTests(unittest.TestCase):
    def _setup(self, lua, bags, draft=None, groups=None, **extra):
        cfg = {"bags": bags, "draft": draft or {}, "groups": groups or [], **extra}
        lua.globals().setup(lua.table_from(cfg, recursive=True))

    def test_foreign_draft_preserved_and_not_sent(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime)
                self._setup(
                    lua,
                    bags={0: [{"itemID": 10, "stackCount": 10}]},
                    draft={1: {"itemID": 99, "count": 3, "name": "Item 99"}},
                    groups=[{
                        "path": "Mats",
                        "items": [10],
                        "ops": {"mailing": {"sendTo": "Alt", "keepQty": 0, "maxQty": 3}},
                    }],
                )
                lua.globals().GM.Banking.MailingScan()
                step = lua.globals().get_state().plan.steps[1]
                self.assertEqual((step.itemID, step.qty, step.to), (10, 3, "Alt"))

                res = lua.globals().GM.Banking.Execute(step)
                ok = res[0] if isinstance(res, tuple) else res
                st = to_py(runtime, lua.globals().get_state())
                self.assertIsNone(ok, f"expected blocked step, got {res!r}")
                self.assertEqual(st["sent"], {}, "must not send unrelated draft")
                self.assertEqual(st["clears"], 0, "must not clear unrelated draft")
                self.assertEqual(draft_items(st), [(1, 99, 3)])
                self.assertEqual(bag_qty(st, 10), 10)
                self.assertEqual(st["ledger"], {})

    def test_partial_foreign_draft_does_not_piggyback(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime)
                self._setup(
                    lua,
                    bags={0: [{"itemID": 10, "stackCount": 10}]},
                    draft={1: {"itemID": 99, "count": 1, "name": "Item 99"}},
                )
                step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 3, "to": "Alt"})
                res = lua.globals().GM.Banking.Execute(step)
                ok = res[0] if isinstance(res, tuple) else res
                st = to_py(runtime, lua.globals().get_state())
                self.assertIsNone(ok)
                self.assertEqual(st["sent"], {})
                self.assertEqual(draft_items(st), [(1, 99, 1)])
                self.assertEqual(bag_qty(st, 10), 10)

    def test_manual_same_item_draft_not_hijacked(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime)
                self._setup(
                    lua,
                    bags={0: [{"itemID": 10, "stackCount": 10}]},
                    draft={1: {"itemID": 10, "count": 3, "name": "Item 10"}},
                )
                step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 3, "to": "Alt"})
                res = lua.globals().GM.Banking.Execute(step)
                ok = res[0] if isinstance(res, tuple) else res
                st = to_py(runtime, lua.globals().get_state())
                self.assertIsNone(ok)
                self.assertEqual(st["sent"], {})
                self.assertEqual(draft_items(st), [(1, 10, 3)])
                self.assertEqual(bag_qty(st, 10), 10)

    def test_prefilled_money_or_cod_blocks_group_mail(self):
        for name, runtime in RUNTIMES:
            for field in ("draftMoney", "draftCod"):
                with self.subTest(runtime=name, field=field):
                    lua = load_env(runtime)
                    self._setup(
                        lua,
                        bags={0: [{"itemID": 10, "stackCount": 10}]},
                        **{field: 50000},
                    )
                    step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 3, "to": "Alt"})
                    res = lua.globals().GM.Banking.Execute(step)
                    ok = res[0] if isinstance(res, tuple) else res
                    st = to_py(runtime, lua.globals().get_state())
                    self.assertIsNone(ok)
                    self.assertEqual(st["sent"], {})
                    self.assertEqual(draft_items(st), [])
                    self.assertEqual(bag_qty(st, 10), 10)

    def test_foreign_item_added_mid_step_blocks_send(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime)
                self._setup(
                    lua,
                    bags={0: [{"itemID": 10, "stackCount": 2}, {"itemID": 10, "stackCount": 3}]},
                )
                step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 5, "to": "Alt"})
                r1 = lua.globals().GM.Banking.Execute(step)
                self.assertEqual(r1[0] if isinstance(r1, tuple) else r1, "confirm")

                lua.globals().set_draft_slot(2, 99, 1)
                r2 = lua.globals().GM.Banking.Execute(step)
                ok2 = r2[0] if isinstance(r2, tuple) else r2
                st = to_py(runtime, lua.globals().get_state())
                self.assertIsNone(ok2)
                self.assertEqual(st["sent"], {})
                self.assertEqual(draft_items(st), [(1, 10, 2), (2, 99, 1)])

    def test_clean_draft_attaches_and_sends(self):
        for name, runtime in RUNTIMES:
            for five_ret in (False, True):
                with self.subTest(runtime=name, five_return=five_ret):
                    lua = load_env(runtime)
                    self._setup(
                        lua,
                        bags={0: [{"itemID": 10, "stackCount": 2}, {"itemID": 10, "stackCount": 3}]},
                        fiveReturn=five_ret,
                    )
                    step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 5, "to": "Alt"})
                    r1 = lua.globals().GM.Banking.Execute(step)
                    self.assertEqual(r1[0] if isinstance(r1, tuple) else r1, "confirm")
                    r2 = lua.globals().GM.Banking.Execute(step)
                    self.assertEqual(r2[0] if isinstance(r2, tuple) else r2, "confirm")
                    r3 = lua.globals().GM.Banking.Execute(step)
                    self.assertTrue(r3[0] if isinstance(r3, tuple) else r3)

                    st = to_py(runtime, lua.globals().get_state())
                    self.assertEqual(len(st["sent"]), 1)
                    sent = st["sent"][1]
                    self.assertEqual(sent["to"], "Alt")
                    self.assertEqual(
                        [(v["itemID"], v["count"]) for v in sent["items"].values()],
                        [(10, 2), (10, 3)],
                    )
                    self.assertEqual(bag_qty(st, 10), 0)
                    self.assertEqual(
                        [(v["kind"], v["itemID"], v["qty"], v["to"]) for v in st["ledger"].values()],
                        [("mailout", 10, 2, "Alt"), ("mailout", 10, 3, "Alt")],
                    )

    def test_manual_mailsend_still_sends_existing_draft(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime)
                self._setup(
                    lua,
                    bags={0: []},
                    draft={
                        1: {"itemID": 99, "count": 3, "name": "Item 99"},
                        2: {"itemID": 10, "count": 2, "name": "Item 10"},
                    },
                )
                step = lua.table_from({"kind": "mailsend", "to": "Buyer", "subject": "Order"})
                r = lua.globals().GM.Banking.Execute(step)
                self.assertTrue(r[0] if isinstance(r, tuple) else r)
                st = to_py(runtime, lua.globals().get_state())
                self.assertEqual(len(st["sent"]), 1)
                self.assertEqual(st["sent"][1]["to"], "Buyer")
                self.assertEqual(
                    [(v["itemID"], v["count"]) for v in st["sent"][1]["items"].values()],
                    [(99, 3), (10, 2)],
                )

    def test_cleared_and_reattached_same_item_draft_not_sent(self):
        for name, runtime in RUNTIMES:
            for with_hooks in (True, False):
                with self.subTest(runtime=name, with_hooks=with_hooks):
                    lua = load_env(runtime, with_hooks=with_hooks)
                    self._setup(
                        lua,
                        bags={0: [{"itemID": 10, "stackCount": 3}, {"itemID": 10, "stackCount": 3}]},
                    )
                    step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 3, "to": "Alt"})
                    r1 = lua.globals().GM.Banking.Execute(step)
                    self.assertEqual(r1[0] if isinstance(r1, tuple) else r1, "confirm")

                    # Player clears the draft (hooked ClearSendMail or MailUI CLEAR -> ClearMailDraft)
                    lua.globals().ClearSendMail()
                    if not with_hooks:
                        lua.globals().GM.Banking.ClearMailDraft()
                    # Player manually reattaches a matching 3-stack of item 10 for another recipient
                    lua.globals().set_draft_slot(1, 10, 3)

                    r2 = lua.globals().GM.Banking.Execute(step)
                    ok2 = r2[0] if isinstance(r2, tuple) else r2
                    st = to_py(runtime, lua.globals().get_state())
                    self.assertIsNone(ok2)
                    self.assertEqual(st["sent"], {})
                    self.assertEqual(draft_items(st), [(1, 10, 3)])

    def test_manual_click_send_mail_item_button_invalidates_ownership(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_env(runtime, with_hooks=True)
                self._setup(
                    lua,
                    bags={0: [{"itemID": 10, "stackCount": 3}, {"itemID": 10, "stackCount": 3}]},
                )
                step = lua.table_from({"kind": "mail", "itemID": 10, "qty": 3, "to": "Alt"})
                r1 = lua.globals().GM.Banking.Execute(step)
                self.assertEqual(r1[0] if isinstance(r1, tuple) else r1, "confirm")

                # Manual ClickSendMailItemButton outside DoMail clears ownership
                lua.globals().ClickSendMailItemButton(1)
                r2 = lua.globals().GM.Banking.Execute(step)
                ok2 = r2[0] if isinstance(r2, tuple) else r2
                st = to_py(runtime, lua.globals().get_state())
                self.assertIsNone(ok2)
                self.assertEqual(st["sent"], {})
                self.assertEqual(draft_items(st), [(1, 10, 3)])


if __name__ == "__main__":
    unittest.main()
