#!/usr/bin/env python
"""Board→plan deep link: drive the real OrdersUI board rows under
Lua 5.1 and LuaJIT, without WoW, and click PLAN.

    python -X utf8 brain/test_orders_plan_link.py -v
"""

import sys
import unittest

import test_orders_item_picker as picker

ORDERS = "addons/GoblinMind/Model/Orders.lua"

BOARD = """
local noop = function() end
time = time or os.time
local any = setmetatable({}, {})
getmetatable(any).__index = function() return any end
getmetatable(any).__call = function() return nil end
local function stubs(t, v)
    return setmetatable(t, {__index = function() return v or noop end})
end
local frames = {}
FRAMES = frames
local make = CreateFrame
function CreateFrame(kind, name, parent)
    local w = make(kind, name, parent)
    frames[#frames + 1] = w
    return w
end
setmetatable(getmetatable(make("Frame")).__index,
    {__index = function(_, k)
        if k:match("^%u") then return noop end
    end})
local hintEdit = GM.Widgets.HintEdit
local claimBox
GM.Widgets.HintEdit = function(parent, w, hint, onChange)
    local e = hintEdit(parent, w, hint, onChange)
    if hint == "units" and not claimBox then claimBox = e end
    return e
end
ME, OTHER = "me-uuid", "other-uuid"
ITEM = 7440
ORDERS = {
    {id = "i1:o1", board = "writs", itemID = ITEM, qtyTotal = 10,
     qtyFilled = 2, remaining = 3, pricePerUnit = 50, poster = "Buyer",
     posterUUID = OTHER, backed = true, expires = time() + 7200,
     commits = {
        {id = "c1", crafterUUID = ME, crafter = "Me", state = "active",
         units = 5, unitsFilled = 1, unitPrice = 50,
         expires = time() + 3600},
     }},
}
planned, claimed = {}, {}
RECIPES, NUM_MADE = {[ITEM] = 901}, 1
GM.Crafting = {
    RecipeForItem = function(id)
        return RECIPES[id], RECIPES[id] and {numMade = NUM_MADE}
    end,
    Queue = function(rid, qty) planned[#planned + 1] = {rid, qty} end,
}
local O = GM.Orders
O.Boards = function() return {"writs"} end
O.Orders = function() return ORDERS end
O.IsRemote = function() return false end
O.MyUUID = function() return ME end
O.Claim = function(b, oid, units) claimed[#claimed + 1] = {oid, units} end
stubs(O)
GM.Writs.Terms = function() return {} end
stubs(GM.Writs)
stubs(GM.Groups)
GM.ui = false
stubs(GM, any)

local function rows()
    local out = {}
    for _, f in ipairs(frames) do
        if f.cacc and f.shown then out[#out + 1] = f end
    end
    return out
end

-- open the board, expand the item, return every PLAN button's
-- row text and the craft plan its click queues
function plan_buttons(claimUnits)
    GM.OrdersUI.Show()
    for _, r in ipairs(rows()) do
        if r.item.value and r.fold.OnClick then r.fold:OnClick() break end
    end
    claimBox:SetText(claimUnits)
    GM.OrdersUI.Refresh()
    local out = {}
    for _, r in ipairs(rows()) do
        if r.ctxt.shown and r.cacc.shown and r.cacc.text.value == "PLAN" then
            r.cacc:OnClick()
            out[#out + 1] = {r.ctxt.value, planned[#planned][1],
                planned[#planned][2], r.claim.text.value}
        end
    end
    return out
end
"""


def plan_buttons(runtime, claim_units="2", recipes=True, num_made=1):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(picker.STUB)
    lua.execute(BOARD)
    env = lua.globals()
    if not recipes:
        lua.execute("RECIPES = {}")
    env.NUM_MADE = num_made
    # the PLAN wiring is the real Orders.lua model; the rest of the
    # board model stays stubbed
    stub = env.GM.Orders
    for fn in ("Core/Codec.lua", "Core/EvSync.lua"):
        src = (picker.ROOT / f"addons/GoblinMind/{fn}").read_text(encoding="utf-8")
        lua.execute(src, "GoblinMind", env.GM, name=f"@{fn}")
    lua.execute((picker.ROOT / ORDERS).read_text(encoding="utf-8"),
                "GoblinMind", env.GM)
    stub.FillRecipe, stub.PlanFill = env.GM.Orders.FillRecipe, env.GM.Orders.PlanFill
    env.GM.Orders = stub
    lua.execute(picker.orders_source(), "GoblinMind", env.GM)
    out = env.plan_buttons(claim_units)
    rows = [tuple(out[i][j] for j in range(1, 5)) for i in range(1, len(out) + 1)]
    return rows, [tuple(env.claimed[i][j] for j in (1, 2))
                  for i in range(1, len(env.claimed) + 1)]


class OrdersPlanLink(unittest.TestCase):
    def test_plan_queues_craft_for_row_units(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                rows, claims = plan_buttons(runtime, "2")
                for r in rows:
                    print(f"  {name}: {r}", file=sys.stderr)
                self.assertEqual([r[1:] for r in rows], [
                    (901, 2, "CLAIM"),     # want row: claim box (2)
                    (901, 4, "SEND COD"),  # my claim: 5 held - 1 filled
                ])
                self.assertEqual(claims, [], "PLAN must not claim")

    def test_plan_caps_at_remaining_pool(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                rows, _ = plan_buttons(runtime, "50")
                self.assertEqual(rows[0][1:], (901, 3, "CLAIM"))

    def test_plan_counts_casts_for_multi_output_recipes(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                rows, _ = plan_buttons(runtime, "3", num_made=2)
                # 3 units at 2 per cast = 2 casts; 4 owed = 2 casts
                self.assertEqual([r[1:3] for r in rows], [(901, 2), (901, 2)])

    def test_plan_hidden_without_recipe(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                self.assertEqual(plan_buttons(runtime, recipes=False)[0], [])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
