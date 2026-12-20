#!/usr/bin/env python
"""Level-plan band weighting: green penalized, orange preferred, yellow neutral."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r'''
GoblinMindCrafting = { queue = {}, recipes = {
	{ name = "Orange Widget", prof = "Blacksmithing", itemID = 201,
		mats = { { id = 101, qty = 1 } } },
	{ name = "Green Widget", prof = "Blacksmithing", itemID = 202,
		mats = { { id = 102, qty = 1 } } },
	{ name = "Yellow Widget", prof = "Blacksmithing", itemID = 203,
		mats = { { id = 103, qty = 1 } } },
} }
-- at skill 20: recipe 1 orange (s < min), 2 green (s >= (min+max)/2),
-- 3 yellow (min <= s < mid). All req 1.
local bands = {
	[1] = { min = 25, max = 45, req = 1 },
	[2] = { min = 5, max = 35, req = 1 },
	[3] = { min = 15, max = 45, req = 1 },
}
GM.Trade.Skills = { blacksmithing = { craft = true } }
GM.Trade.SkillForName = function() return GM.Trade.Skills.blacksmithing end
GM.Trade.Bands = function(id) return bands[id] end
local prices = {
	[101] = 2750, [102] = 1860, [103] = 1500,
	[201] = 3000, [202] = 2000, [203] = 1800,
}
GM.Price = function(src, id)
	if src == "dbmarket" then return prices[id] end
end
'''

CHECKS = r'''
-- margins/cast: orange 3000*.95-2750=100, green 2000*.95-1860=40,
-- yellow 1800*.95-1500=210. eC: orange 1, yellow 1.333, green 4.
-- raw nets: orange 100, yellow 280, green 160.
-- weighted:   orange 125, yellow 280, green 80.
local plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21))
check("band colors classify at skill 20",
	GM.Trade.BandColor({min=25,max=45}, 20) == "orange"
		and GM.Trade.BandColor({min=5,max=35}, 20) == "green"
		and GM.Trade.BandColor({min=15,max=45}, 20) == "yellow")
check("green penalized: best-margin yellow wins, not raw-net green",
	plan.steps[1].recipeID == 3)

-- isolate green vs orange: remove the yellow recipe
GoblinMindCrafting.recipes[3] = nil
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21))
check("orange preferred over higher-raw-net green (160 > 100 unweighted)",
	plan.steps[1].recipeID == 1)

-- neutral weights restore raw ordering — proves the flip is the
-- weight, not some other factor
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21,
	{ bandWeight = { orange = 1, yellow = 1, green = 1 } }))
check("neutral weights restore raw argmax (green's volume wins)",
	plan.steps[1].recipeID == 2)

local key = "craft.bandWeight.green"
GM.Options.SetTuningValue(key, 1)
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21))
check("new green weight immediately changes the next solve",
	plan.steps[1].recipeID == 2)
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21,
	{ bandWeight = { green = 0.5 } }))
check("explicit green override wins over the saved weight",
	plan.steps[1].recipeID == 1 and GM.Options.TuningValue(key) == 1)
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21,
	{ bandWeight = { orange = 0.75 } }))
check("partial override still uses the saved green weight",
	plan.steps[1].recipeID == 2)
GM.Model.SetPref("tuning." .. key, nil)

GM.Options.SetTuningValue("ah.model.velocityEvents", 2)
GM.ItemEntry = function() return { veln = 3 } end
GM.Price = function() return 1 end
local vel, thin = GM.Trade.PlanVelocity(201)
check("saved minimum sales count applies without an override", vel == 1 and not thin)
vel, thin = GM.Trade.PlanVelocity(201, 5)
check("explicit minimum sales count overrides Tuning", vel == 3 / 7 and thin)

-- a green recipe good ENOUGH still wins — penalized, not banned
GM.Price = function(src, id)
	if src ~= "dbmarket" then return nil end
	if id == 202 then return 5000 end
	return ({ [101]=2750, [102]=1860, [201]=3000 })[id]
end
plan = assert(GM.Trade.LevelPlan("blacksmithing", 20, 21))
check("decisively better green still picked (margin 2890 x 4 x 0.5 = 5780)",
	plan.steps[1].recipeID == 2)
'''


def run(runtime):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.globals().GM.db = lua.table()
    for mod in ("Core/Model", "Core/ViewMgr", "Model/TradePlan", "Craft/module", "AH/module"):
        lua.execute(
            (ROOT / f"addons/GoblinMind/{mod}.lua").read_text(encoding="utf-8"),
            "GoblinMind", lua.globals().GM)
    lua.execute(FIXTURE)
    results = []
    lua.globals().check = lambda label, ok: results.append((label, bool(ok)))
    lua.execute(CHECKS)
    return results


def main():
    failed = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        results = run(runtime)
        for label, ok in results:
            if not ok:
                print(f"  FAIL: {label}")
        passed = sum(ok for _, ok in results)
        print(f"{name}: {passed}/{len(results)} checks passed")
        failed += len(results) - passed
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
