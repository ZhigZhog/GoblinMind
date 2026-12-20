#!/usr/bin/env python
"""Gather-system harness — loads wow_stub + Gather.lua and exercises
the recording pipeline (cast->loot attribution), node/zone models,
respawn learning, and the GPM route solver (incl. the small-pocket
beats whole-zone case the respawn saturation model exists for)."""

import argparse
from importlib import import_module
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--runtime', choices=('lua51', 'luajit21'))
parser.add_argument('--ref', metavar='GIT_REF',
                    help='load the addon Lua from this git ref')
parser.add_argument('--benchmark', metavar='BASE_REF',
                    help='also time radar ticks against GatherMinimap.lua at this git ref')
args = parser.parse_args(None if __name__ == '__main__' else [])
LuaRuntime = import_module(f'lupa.{args.runtime}' if args.runtime else 'lupa').LuaRuntime

sys.stdout.reconfigure(encoding='utf-8')

CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(('  ok  ' if cond else ' FAIL ') + name)


def addon_source(name):
    path = f'addons/GoblinMind/{name}.lua'
    if args.ref:
        return subprocess.check_output(['git', 'show', f'{args.ref}:{path}'],
                                       encoding='utf-8')
    return Path(path).read_text(encoding='utf-8')


lua = LuaRuntime(unpack_returned_tuples=True)
g = lua.globals()
lua.execute('load = loadstring or load')
if args.runtime == 'lua51':
    # Stock 5.1 lacks the client-style xpcall argument forwarding.
    lua.execute('''
        local call = xpcall
        function xpcall(fn, onerror, ...)
            local args, n = {...}, select('#', ...)
            return call(function() return fn(unpack(args, 1, n)) end, onerror)
        end
    ''')
lua.execute(open('brain/sim/wow_stub.lua', encoding='utf-8').read())

# ---- gather-specific stubs on top of the shared sim shim ----
lua.execute(r'''
-- the shared shim's frames lack visibility + region methods Gather
-- and the map pane need — give every frame the full widget surface
local _CreateFrame = CreateFrame
local function Region()
	local r = { _shown = true, _pts = {}, _w = 0, _h = 0 }
	function r:Show() self._shown = true end
	function r:Hide() self._shown = false end
	function r:IsShown() return self._shown end
	function r:SetPoint(...) self._pts[#self._pts + 1] = { ... } end
	function r:ClearAllPoints() self._pts = {} end
	function r:SetAllPoints() end
	function r:SetSize(w, h) self._w, self._h = w, h end
	function r:SetWidth(w) self._w = w end
	function r:SetHeight(h) self._h = h end
	function r:GetWidth() return self._w or 0 end
	function r:GetHeight() return self._h or 0 end
	function r:SetTexture(t) self._tex = t end
	function r:SetDrawLayer() end
	function r:SetFont() end
	function r:SetVertexColor(...) self._col = { ... } end
	function r:SetRotation(a) self._rot = a end
	function r:SetMaskTexture(m) self._mask = m end
	function r:SetText(s)
		self._text = s
		_DRAWLOG = _DRAWLOG or {}
		local p = self._pts and self._pts[#self._pts]
		_DRAWLOG[#_DRAWLOG + 1] = { s, p and p[4], p and p[5] }
	end
	function r:GetText() return self._text end
	function r:SetTextColor() end
	function r:SetAlpha(a) self._a = a end
	function r:SetJustifyH() end
	function r:SetWordWrap() end
	function r:SetMaxLines() end
	function r:SetParent(p) self._parent = p end
	function r:EnableMouse() end
	function r:SetScrollChild(c) self._scrollChild = c end
	function r:CreateTexture(...) local t = Region() return t end
	function r:CreateFontString(...) local s = Region() return s end
	return r
end
function CreateFrame(kind, name, parent)
	local f = _CreateFrame(kind, name, parent)
	for k, v in pairs(Region()) do
		if type(v) == "function" then f[k] = v end
	end
	f._pts, f._w, f._h = {}, 0, 0
	f._shown = true
	function f:SetFrameStrata() end
	function f:SetFrameLevel() end
	function f:SetScript(k, fn) self._scripts[k] = fn end
	function f:RegisterForClicks(...) self._clicks = {...} end
	return f
end

_POS = { n = 1000, w = 2000, z = 10, c = 0, map = 1419, x = 0.5, y = 0.5 }
function UnitPosition() return _POS.n, _POS.w, _POS.z, _POS.c end
C_Map = {
	GetBestMapForUnit = function() return _POS.map end,
	GetMapPosFromWorldPos = function(c, v, map)
		return map, { x = v.x / 4000 + 0.5, y = v.y / 4000 + 0.5 }
	end,
	GetWorldPosFromMapPos = function(map, v)
		return 0, { x = (v.x - 0.5) * 4000, y = (v.y - 0.5) * 4000 }
	end,
	GetMapInfo = function(m) return { name = "Sim Zone " .. m } end,
}
UiMapPoint = {
	CreateFromCoordinates = function(m, x, y)
		return { map = m, x = x, y = y }
	end,
}
_WP = nil
C_Map.SetUserWaypoint = function(p) _WP = p return true end
C_Map.GetUserWaypoint = function() return _WP end
C_Map.ClearUserWaypoint = function() _WP = nil return true end
C_Map.CanSetUserWaypointOnMap = function() return true end
C_SuperTrack = { SetSuperTrackedUserWaypoint = function() end }
function CreateVector2D(x, y) return { x = x, y = y } end

function GetSpellInfo(id)
	return ({ [2383] = "Herb Gathering", [2580] = "Mining",
		[8613] = "Skinning" })[id]
end

-- controllable loot window
_LOOT = {}   -- { {name, qty, link} }
function SetLoot(rows) _LOOT = rows end
function GetNumLootItems() return #_LOOT end
function GetLootSlotInfo(i)
	local r = _LOOT[i]
	-- pos 6 = locked (roll-pending); pos 7 = isQuest
	return nil, r.name, r.qty, nil, nil, r.locked, r.isQuest
end
function GetLootSlotLink(i)
	return _LOOT[i].link
end

-- prices: GM.Price in copper; the eval stub returns 10000 (1g) per
-- item unless overridden
PRICES = {}
GM.Price = function(_, id) return PRICES[id] or 10000 end
-- farm EV reads the pricing spine (Pricing.lua isn't loaded) —
-- mirrors its contract: grays sell at vendor price only, others
-- floor at the vendor sell price under the market quote
GM.FarmValue = function(id)
	local e = ITEM_DB[id] or {}
	local sell = e.sell
	if sell and sell > 50000 then sell = nil end
	if e.quality == 0 then return sell end
	local a = GM.Price("dbminbuyout", id)
	local b = GM.Price("dbmarket", id)
	local best
	if a and b then best = math.min(a, b)
	elseif a then best = math.min(a, 500000)
	else best = b end
	if sell and sell > (best or 0) then return sell end
	return best or sell
end
GM.MoneyShort = function(c) return tostring(math.floor(c / 10000)) .. "g" end
GM.ItemName = function(id)
	local e = ITEM_DB[id] or {}
	return e.name
end
-- command API lives in Core.lua, which this harness doesn't load
GM.CMDS = {}
GM.Cmd = function() end
-- Theme.lua isn't loaded either — GatherMap's zone labels use the
-- shared font factory; stub it to the plain CreateFontString path
GM.MakeFontString = function(parent, template, size, colorKey)
	local fs = parent:CreateFontString(nil, "OVERLAY")
	function fs:SetTextColor() end
	return fs
end

-- Gathering.lua isn't loaded here — stub just the item->family
-- classifier the loot attribution uses
GM.Gathering = GM.Gathering or {}
local _CAT = { [765]="herb", [2447]="herb", [2770]="ore",
	[2772]="ore", [2838]="ore", [774]="ore", [3858]="ore",
	[2318]="leather", [5784]="leather", [5785]="leather",
	[2589]="cloth", [12184]="flesh" }
GM.Gathering.ItemCat = function(id) return _CAT[id] end
GM.Gathering.LearnCat = function(id, cat)
	GoblinMindGather.itemCats = GoblinMindGather.itemCats or {}
	GoblinMindGather.itemCats[id] = cat
	_CAT[id] = cat
end
-- mirrors the real veto: unclassified items whose item class
-- proves they aren't node loot
local _VETO = { Consumable = true, Food = true,
	["Food & Drink"] = true, Junk = true,
	Miscellaneous = true, Weapon = true, Armor = true }
GM.Gathering.ItemVetoed = function(id)
	if GM.Gathering.ItemCat(id) then return false end
	local ok, cls, sub = pcall(function()
		local _, _, _, _, _, a, b = GetItemInfo(id)
		return a, b
	end)
	return ok and (_VETO[cls] or _VETO[sub]) or false
end
''')

# map-projection helpers: the harness skips Core.lua, so pull the
# real GM.MapPos/GM.WorldPos block out of it (same code under test)
core = addon_source('Core/Core')
seg = core.split(
    '-- ===================== map projection =====================',
    1)[1]
lua.execute(seg)

# same trick for GM.Faction — Gather's ship-route gate calls it;
# without the real fn PlayerFac falls back to "A" and the Horde
# detour check can never fire
fac_seg = ('function GM.Faction()' + core.split('function GM.Faction()',
    1)[1].split('\nfunction GM.', 1)[0])
lua.execute('GM.RealmName = function() return "" end\n' + fac_seg)

# same trick for the scanline fill — GatherMap's zone blobs call
# the real W.PolyFill (Widget table gets replaced later for
# DropLines, so reattach PolyFill after that stub too)
wd = addon_source('Core/Widgets')
polyfill = 'function W.PolyFill' + wd.split(
    'function W.PolyFill', 1)[1].split(
    '-- full-height column panel', 1)[0]
lua.execute('GM.Widgets = GM.Widgets or {}\nlocal W = GM.Widgets\n'
            + polyfill)
_PF_SRC = polyfill

# map art + item icons for the window pane
lua.execute(r'''
C_Map.GetMapArtLayers = function(m)
	return { { layerWidth = 1002, layerHeight = 668,
	           tileWidth = 256, tileHeight = 256 } }
end
C_Map.GetMapArtLayerTextures = function(m, li)
	if li ~= 1 then return nil end
	return { 1001, 1002, 1003, 1004, 1005, 1006,
	         1007, 1008, 1009, 1010, 1011, 1012 }
end
function GetItemIcon(id) return 40000 + id end
-- Core.lua isn't loaded; the maps route icons through GM.ItemIcon
GM.ItemIcon = function(id) return id and GetItemIcon(id) end
''')

# load Drops.lua first — Gather's LootItems delegates the window
# decode to GM.Drops.ReadWindow (the shared loot parser)
src = addon_source('Model/Drops')
chunk = g.load(src, '@Drops.lua')
chunk('GoblinMind', g.GM)

lua.execute("""
	UseContainerItem = function() end
	_HOOKS = {}
	hooksecurefunc = function(a, b, c)
		if type(a) == \"string\" then
			_HOOKS[a] = b
		else
			_HOOKS[b] = c
		end
	end
""")

# the tradeskill registry must exist before Gather — its
# RegisterKind calls read gather-facet defs at chunk eval
src = open('addons/GoblinMind/Model/Tradeskill.lua', encoding='utf-8').read()
chunk = g.load(src, '@Tradeskill.lua')
chunk('GoblinMind', g.GM)

# the level solver — pure model, reads GM.Trade at call time
src = addon_source('Model/TradePlan')
chunk = g.load(src, '@TradePlan.lua')
chunk('GoblinMind', g.GM)

# load Gather.lua with the addon vararg contract
loot_self = 'You receive loot: %s.'
g.LOOT_ITEM_SELF = loot_self
g.LOOT_ITEM_SELF_MULTIPLE = 'You receive loot: (%2$d) %1$s.'
src = addon_source('Model/Gather')
chunk = g.load(src, '@Gather.lua')
chunk('GoblinMind', g.GM)

# MapManager owns the object-draw pipeline GatherMap paints through
src = addon_source('Gather/MapManager')
chunk = g.load(src, '@MapManager.lua')
chunk('GoblinMind', g.GM)

# GatherMap for the window-pane checks
src = addon_source('Gather/GatherMap')
chunk = g.load(src, '@GatherMap.lua')
chunk('GoblinMind', g.GM)

G = g.GM.Gather
ev = lambda e, *a: g.fire_event(e, *a)

print('== cast->loot attribution: herb node ==')

# gather cast at (1000,2000) then a herb loot window
lua.execute('''
_POS.n, _POS.w = 1000, 2000
_NAME = "Silverleaf"
SetLoot({ { name = "Silverleaf", qty = 2,
            link = "|Hitem:765::::::::|h[Silverleaf]|h" } })
''')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c1', 2383)
ev('LOOT_OPENED')

nodes = g.GoblinMindGather.nodes[1419]
check('node recorded on map', nodes is not None and len(nodes) == 1)
nd = nodes[1]
check('kind=herb', nd.kind == 'herb')
check('position stored', nd.n == 1000 and nd.w == 2000)
check('hits=1', nd.hits == 1)

# yield learned under the loot source name (target name is _NAME)
lua.execute('_NAME = "Silverleaf"')
y = g.GoblinMindGather.yields and g.GoblinMindGather.yields['Silverleaf']
check('yield recorded', y is not None and y['items'][765] == 2 and y.cnt == 1)

print('== merge + respawn learn ==')
# same node again 600s later, slightly offset — merges, learns bound
lua.execute('_NOW.t = _NOW.t + 600; _POS.n = 1005; _POS.w = 2005')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c2', 2383)
lua.execute('_NAME = "Silverleaf"')
ev('LOOT_OPENED')
check('merged (still 1 node)', len(g.GoblinMindGather.nodes[1419]) == 1)
check('hits=2', g.GoblinMindGather.nodes[1419][1].hits == 2)
resp = G.RespawnSec(1419, 'herb')
check('respawn bound learned (<=600)', resp and resp <= 600)

print('== far node is a new spawn point ==')
lua.execute('_POS.n = 1500; _POS.w = 2000')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c3', 2383)
lua.execute('''
SetLoot({ { name = "Peacebloom", qty = 3,
            link = "|Hitem:2447::::::::|h[Peacebloom]|h" } })
_NAME = "Peacebloom"
''')
ev('LOOT_OPENED')
check('second node recorded', len(g.GoblinMindGather.nodes[1419]) == 2)

print('== cloth kill zones ==')
lua.execute('_POS.n, _POS.w = 1000, 1500')
lua.execute('''
SetLoot({ { name = "Linen Cloth", qty = 2,
            link = "|Hitem:2589::::::::|h[Linen Cloth]|h" },
          { name = "Malachite", qty = 1,
            link = "|Hitem:774::::::::|h[Malachite]|h" } })
''')
ev('LOOT_OPENED')
zs = g.GoblinMindGather.zones and g.GoblinMindGather.zones[1419]
check('cloth zone created', zs is not None and len(zs) == 1)
zn = zs[1]
check('zone kind=hunt', zn.kind == 'hunt')
check('zone kills=1', zn.kills == 1)
check('zone yield has cloth', zn['items'][2589] == 2)

# second cloth kill nearby within ACTIVE_GAP merges + accrues time
lua.execute('_NOW.t = _NOW.t + 30; _POS.n, _POS.w = 1010, 1510')
lua.execute('''
SetLoot({ { name = "Linen Cloth", qty = 3,
            link = "|Hitem:2589::::::::|h[Linen Cloth]|h" } })
''')
ev('LOOT_OPENED')
check('zone merged (still 1)', len(g.GoblinMindGather.zones[1419]) == 1)
zn = g.GoblinMindGather.zones[1419][1]
check('kills=2', zn.kills == 2)
check('activeT accrued', (zn.activeT or 0) >= 30)
check('cloth qty summed (2+3)', zn['items'][2589] == 5)

# meat kill: any non-gather loot builds the hunt zone + a per-mob
# yield record — raptor flesh is a cooking drop, not cloth
lua.execute('_POS.n, _POS.w = 1020, 1520')
lua.execute('''
_NAME = "Young Raptor"
SetLoot({ { name = "Raptor Flesh", qty = 1,
            link = "|Hitem:12184::::::::|h[Raptor Flesh]|h" } })
''')
ev('LOOT_OPENED')
check('meat kill merged into same zone',
      len(g.GoblinMindGather.zones[1419]) == 1)
zn = g.GoblinMindGather.zones[1419][1]
check('flesh on zone yield', zn['items'][12184] == 1)
yh = g.GoblinMindGather.yields['hunt:Young Raptor']
check('per-mob hunt record', yh is not None and yh['items'][12184] == 1)

print('== spawn pockets / capacity / contention ==')
# a second kill 100yd away = a new mob spawn pocket
lua.execute('_NOW.t = _NOW.t + 30; _POS.n, _POS.w = 1100, 1500')
lua.execute('''
_NAME = "Young Raptor"
SetLoot({ { name = "Raptor Flesh", qty = 1,
            link = "|Hitem:12184::::::::|h[Raptor Flesh]|h" } })
''')
ev('LOOT_OPENED')
zn = g.GoblinMindGather.zones[1419][1]
check('second pocket created',
      zn.pockets is not None and len(zn.pockets) == 2)

# re-kill the same pocket 200s later — mob was back, so respawn
# is bounded at <=200s (gap > ACTIVE_GAP so no activeT accrual)
lua.execute('_NOW.t = _NOW.t + 200; _POS.n, _POS.w = 1100, 1505')
lua.execute('''
SetLoot({ { name = "Raptor Flesh", qty = 1,
            link = "|Hitem:12184::::::::|h[Raptor Flesh]|h" } })
''')
ev('LOOT_OPENED')
zn = g.GoblinMindGather.zones[1419][1]
check('respawn learned from rekill', zn.resp == 200)

# capacity = 2 pockets * 60s/200s = 0.6 kills/min — far under the
# measured ~3.3/min grinding rate, so sustained uses the cap
cap = G.ZoneCapacity(zn)
check('capacity = 0.6/min', cap is not None
      and abs(cap - 0.6) < 0.01)
sus = G.ZoneSusRate(zn)
check('sustained rate = capacity', abs(sus - 0.6) < 0.01)

# sustained EV drops one-shot items (malachite: 1 hit of 1 qty)
ev_sus = G.ZoneSusEV(zn)
ev_raw = G.ZoneEV(zn)
check('common EV < raw EV', ev_sus < ev_raw)

# contention selector derates the cap, not the measured rate
lua.execute('GoblinMindGather.contIx = 2')
sus2 = G.ZoneSusRate(zn)
check('shared contention = 60%', abs(sus2 - 0.36) < 0.01)
lua.execute('GoblinMindGather.contIx = 1')

# leaderboard rows carry the diff: gpm (sustained) vs gpmRaw
row = None
for r in G.Leaderboard().values():
    if r.area and r.zoneName == G.ZoneName(1419) \
            and r.kills == zn.kills:
        row = r
check('zone row has spawns', row is not None and row.spawns == 2)
check('row gpm is sustained', row is not None
      and row.gpm < row.gpmRaw)

print('== failed farm: empty corpse counts ==')
# a money-only / empty loot window on a dead target is a kill that
# dropped nothing — must dilute cnt or EV only sees winners
k0 = zn.kills
lua.execute('_NOW.t = _NOW.t + 5; _POS.n, _POS.w = 1100, 1505')
lua.execute('_NAME = "Young Raptor"; SetLoot({})')
ev('LOOT_OPENED')
zn = g.GoblinMindGather.zones[1419][1]
check('empty corpse counted as kill', zn.kills == k0 + 1)
check('items unchanged by empty loot',
      zn['items'][12184] == 3 and zn.cnt == k0 + 1)
check('zone tracks mob names',
      zn.mobs['Young Raptor'] == 4 and zn.mobs['Peacebloom'] == 2)
check('mob label sorts by kills',
      G.ZoneMobs(zn) == 'Young Raptor ×4 · Peacebloom ×2')

print('== event log: wall-clock earned ==')
# hist: v = 30k, 30k, 10k, 10k, 10k, 0 at gaps 30,0,30,200,5 —
# all inside one session (<=600s) so span = 265s, v = 90k copper
w = G.ZoneWall(zn)
check('wall span = session gaps', w is not None
      and abs(w.span - 265) < 0.5)
check('wall value = loot receipts', w.v == 90000)
check('wall gpm = value/span', abs(w.gpm - 90000 / 265 * 60) < 1)
check('median cycle = 30s', abs(G.ZoneCycle(zn) - 30) < 0.01)

# a >10min gap = a real break: excluded from span, value still
# counts toward the receipt
lua.execute('_NOW.t = _NOW.t + 800; _POS.n, _POS.w = 1000, 1500')
lua.execute('''
SetLoot({ { name = "Raptor Flesh", qty = 1,
            link = "|Hitem:12184::::::::|h[Raptor Flesh]|h" } })
''')
ev('LOOT_OPENED')
zn = g.GoblinMindGather.zones[1419][1]
w2 = G.ZoneWall(zn)
check('break gap excluded from span', abs(w2.span - 265) < 0.5)
check('post-break value still counted', w2.v == 100000)

print('== mob rows: which mobs drop it ==')
# hunt:Young Raptor yield = 5 events, 4 with flesh -> one mob row
# attributed to the 1419 zone through zn.mobs
mr = list(G.MobRows(12184).values())
check('one mob produces flesh', len(mr) == 1)
mrow = mr[0]
check('mob row = Young Raptor', mrow.mobName == 'Young Raptor')
check('mob row attributed to 1419 zone',
      mrow.zone is not None and mrow.map == 1419)
check('mob row chance 4/5', mrow.kills == 5
      and abs(mrow.chance - 0.8) < 0.01)
check('zone has mob drop attribution',
      G.ZoneHasMobDrop(zn, 12184)
      and not G.ZoneHasMobDrop(zn, 9999))
check('no mob rows without target',
      len(list(G.MobRows(None).values())) == 0)

print('== tooltip drop tables ==')
# stub the widget (Widgets.lua isn't loaded in this harness) —
# mirrors W.DropLines' shape: > marks the target, % per row
lua.execute('''GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
DropLines = function(rows, opts)
    local out = {}
    for _, r in ipairs(rows or {}) do
        out[#out + 1] = ((opts and opts.target
            and r.id == opts.target) and ">" or "-")
            .. " " .. r.name
            .. (r.pct and (" " .. math.floor(r.pct + 0.5) .. "%") or "")
    end
    return out end }
ITEM_DB[12184] = { name = "Raptor Flesh",
    link = "|Hitem:12184|h[Raptor Flesh]|h" }
''')
# the stub table above wiped PolyFill — reattach the real one
lua.execute('GM.Widgets = GM.Widgets or {}\nlocal W = GM.Widgets\n'
            + _PF_SRC)
lines = list(G.DropLines('Young Raptor').values())
check('drops block emitted', any('drops' in l for l in lines))
check('flesh row with observed pct',
      any('Raptor Flesh 80%' in l for l in lines))
check('EV marker present', any('EV' in l for l in lines))
G.SetTarget(12184)
lines = list(G.DropLines('Young Raptor').values())
check('target row marked >', any(l.startswith('>') for l in lines))
check('non-target rows plain',
      all(l.startswith('>') or l.startswith('-')
          or 'drops' in l for l in lines))
G.SetTarget(None)
# node name -> observed taps block (Silverleaf yield from node taps)
lines = list(G.DropLines('Silverleaf').values())
check('node observed block', any('observed' in l for l in lines))
# no data anywhere -> empty, callers keep their static fallback
check('unknown name = no lines',
      len(list(G.DropLines('Some Unfarmed Mob').values())) == 0)

print('== lottery exclusion: gear is not farm income ==')
# a 5-in-7 BoE ring at 50g would dominate EV without the
# gear-type exclusion — ZoneSusEV must ignore it entirely
lua.execute('''
-- id 7777 unused elsewhere; type=Armor is what matters — a sell
-- price would trip the vendor floor and poison ItemVal for the
-- solver tests below (they share ITEM_DB)
ITEM_DB[7777] = { name = "BoE Ring", link = "|Hitem:7777|h[BoE Ring]|h",
    type = "Armor" }
local zn = GoblinMindGather.zones[1419][1]
zn.items[7777] = 5
zn.hits[7777] = 5
''')
ev0 = G.ZoneSusEV(zn)
lua.execute('''
local zn = GoblinMindGather.zones[1419][1]
zn.items[7777] = nil
zn.hits[7777] = nil
''')
ev1 = G.ZoneSusEV(zn)
check('EV same with and without ring', abs(ev0 - ev1) < 0.01)

print('== vendor floor + money ==')
# grays are vendor trash (sell only); others floor at vendor sell
lua.execute('''
ITEM_DB[8888] = { name = "Faded Trash", link = "|Hitem:8888|h[Faded Trash]|h",
                  quality = 0, sell = 150 }
ITEM_DB[8889] = { name = "Vendor Ore", link = "|Hitem:8889|h[Vendor Ore]|h",
                  sell = 20000 }
PRICES[8888] = 90000
PRICES[8889] = 10000
''')
# 8888: gray -> sell=150 not 90000; 8889: max(10000, 20000) = 20000
# +500 copper looted = money counts as farm value
lua.execute('_NOW.t = _NOW.t + 30; _POS.n, _POS.w = 3000, 3000')
lua.execute('GetLootMoney = function() return 500 end')
lua.execute('''
SetLoot({ { name = "Faded Trash", qty = 1,
            link = "|Hitem:8888|h[Faded Trash]|h" },
          { name = "Vendor Ore", qty = 1,
            link = "|Hitem:8889|h[Vendor Ore]|h" } })
''')
ev('LOOT_OPENED')
zn3 = None
for z in g.GoblinMindGather.zones[1419].values():
    if z.kills == 1 and z['items'] and z['items'][8888]:
        zn3 = z
check('vendor-floor zone recorded', zn3 is not None)
check('event v = gray-sell + floor + money',
      zn3 is not None
      and list(zn3.hist.values())[-1].v == 150 + 20000 + 500)
lua.execute('GetLootMoney = nil')

print('== split-camp coalesce ==')
# two hunt zones whose pockets sit 120yd apart (< 150 merge) —
# a sprawl split that coalescing must fold into one
lua.execute('''
GoblinMindGather.zones[9999] = {
  { map = 9999, kind = "hunt", kills = 5, cnt = 5,
    items = { [1] = 5 }, hits = { [1] = 5 },
    mobs = { A = 5 }, n = 0, w = 0, c = 0, r = 60, lastGT = 1,
    pockets = { { map = 9999, n = 0, w = 0, c = 0 } },
    activeT = 60, vTot = 100, hist = { { t = 1, v = 100 } } },
  { map = 9999, kind = "hunt", kills = 3, cnt = 3,
    items = { [2] = 3 }, hits = { [2] = 3 },
    mobs = { B = 3 }, n = 120, w = 0, c = 0, r = 60, lastGT = 2,
    pockets = { { map = 9999, n = 120, w = 0, c = 0 } },
    activeT = 30, vTot = 200, hist = { { t = 2, v = 200 } } },
}
''')
G.Leaderboard()
zl = g.GoblinMindGather.zones[9999]
check('split zones folded to one', len(list(zl.values())) == 1)
zm = list(zl.values())[0]
check('kills combined', zm.kills == 8 and zm.cnt == 8)
check('mobs combined', zm.mobs['A'] == 5 and zm.mobs['B'] == 3)
check('items combined', zm['items'][1] == 5 and zm['items'][2] == 3)
check('pockets kept separate', len(list(zm.pockets.values())) == 2)
check('hist merged', len(list(zm.hist.values())) == 2
      and zm.vTot == 300)

print('== target-relative EV ==')
# 4 flesh over 7 kills x 1g
G.SetTarget(12184)
row = None
for r in G.Leaderboard().values():
    if r.area and r.zoneName == G.ZoneName(1419) \
            and r.kills == zn.kills:
        row = r
check('target EV = WilsonLow(4/7) x price', row is not None
      and abs(row.evLoop - 2504.5) < 5)
check('target gpm = ev x sustained', row is not None
      and abs(row.gpm - 2504.5 * 0.6) < 5)
check('row confidence: 7 kills = fair', row.conf == 'fair')
G.SetTarget(None)

print('== skinning -> skin zone ==')
lua.execute('_POS.n, _POS.w = 500, 500')
lua.execute('''
SetLoot({ { name = "Light Leather", qty = 2,
            link = "|Hitem:2318::::::::|h[Light Leather]|h" } })
_NAME = "Young Wolf"
''')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c4', 8613)
ev('LOOT_OPENED')
zs = g.GoblinMindGather.zones[1419]
check('skin zone exists', any(z.kind == 'skin' for z in zs.values()))
y = g.GoblinMindGather.yields['skin']
check('skin yield recorded', y is not None and y['items'][2318] == 2)
y2 = g.GoblinMindGather.yields['skin:Young Wolf']
check('per-mob skin yield', y2 is not None and y2.cnt == 1)

print('== solver: dense pocket beats whole zone ==')
# build a fresh node set on a new map: a tight 4-node rich cluster
# and 4 far-apart poor nodes. Rich EV (10g) vs poor (1g): the whole-
# zone lap drags in travel the pocket doesn't pay.
lua.execute(r'''
GoblinMindGather.nodes[1420] = {
	{ map=1420, n=0,    w=0,    c=0, x=0.50, y=0.50, kind='mine',
		name='Rich Vein', hits=1 },
	{ map=1420, n=40,   w=0,    c=0, x=0.51, y=0.50, kind='mine',
		name='Rich Vein', hits=1 },
	{ map=1420, n=0,    w=40,   c=0, x=0.50, y=0.51, kind='mine',
		name='Rich Vein', hits=1 },
	{ map=1420, n=40,   w=40,   c=0, x=0.51, y=0.51, kind='mine',
		name='Rich Vein', hits=1 },
	{ map=1420, n=2000, w=0,    c=0, x=1.00, y=0.50, kind='mine',
		name='Poor Vein', hits=1 },
	{ map=1420, n=0,    w=2000, c=0, x=0.50, y=1.00, kind='mine',
		name='Poor Vein', hits=1 },
	{ map=1420, n=2000, w=2000, c=0, x=1.00, y=1.00, kind='mine',
		name='Poor Vein', hits=1 },
	{ map=1420, n=-2000,w=-2000,c=0, x=0.00, y=0.00, kind='mine',
		name='Poor Vein', hits=1 },
}
GoblinMindGather.yields = GoblinMindGather.yields or {}
GoblinMindGather.yields['Rich Vein'] = { items = { [9999] = 100 }, cnt = 1 }
GoblinMindGather.yields['Poor Vein'] = { items = { [8888] = 10 }, cnt = 1 }
PRICES[9999] = 10000   -- rich node ~1g/visit
PRICES[8888] = 10000   -- poor node ~0.1g/visit
GoblinMindGather.speedIx = 1   -- on foot: travel costs hurt most
-- fast respawn regime: nodes are back before the lap finishes, so
-- extra travel is pure cost and the dense pocket should win
GoblinMindGather.resp = { [1420] = { mine = 300 } }
''')
r = G.SolveRoute(1420, 'mine')
check('route solved', r is not None)
if r:
    names = set(s.name for s in r.stops.values())
    check('winner is the rich pocket only',
          names == {'Rich Vein'} and len(r.stops) == 4)
    check('gpm positive', r.gpm > 0)
    check('lapSec modeled', r.lapSec and r.lapSec > 0)
    check('stops are node refs', r.stops[1].kind == 'mine')
    if not args.ref:
        g.GM.Model.SetPref('tuning.gather.route.harvestSeconds', 3.5)
        slower = G.SolveRoute(1420, 'mine')
        check('changing harvest time refreshes a warm route immediately',
              slower is not None and slower.gpm < r.gpm and slower.lapSec > r.lapSec)
        g.GM.Model.SetPref('tuning.gather.route.harvestSeconds', None)

print('== solver: slow respawn -> bigger loop wins ==')
# the model's other branch: when respawn >> lap, re-hitting the same
# few nodes is wasted travel — the solver should pull in more unique
# stops instead
lua.execute('GoblinMindGather.resp[1420] = { mine = 3600 }')
r2 = G.SolveRoute(1420, 'mine')
check('slower respawn widens the route',
      r2 is not None and len(r2.stops) > len(r.stops))

print('== solver: respawn saturation discounts fast laps ==')
# same map, respawn >> lap: effective GPM must sit well below the
# naive unsaturated ev*60/lap, and below the fast-respawn figure.
# evLoop is already avail-discounted, so raw EV comes from the
# injected yields: Rich=100qty×1g, Poor=10qty×1g per stop
if r2:
    raw_ev = sum(
        1_000_000 if s.name == 'Rich Vein' else 100_000
        for s in r2.stops.values())
    naive = raw_ev * 60 / r2.lapSec
    check('saturation applied (gpm < naive)', r2.gpm < naive * 0.9)
check('longer respawn lowers gpm', r2.gpm < r.gpm)

print('== leaderboard ==')
rows = G.Leaderboard()
check('rows returned', rows is not None and len(rows) > 0)
check('sorted by gpm', all(
    (lua.table_from(rows)[i].gpm >= lua.table_from(rows)[i + 1].gpm)
    for i in range(1, len(rows))))
row0 = lua.table_from(rows)[1]
check('best row first has gpm', row0.gpm > 0)

print('== window pane: art + clustered icons + route ==')
M = g.GM.GatherMap
parent = g.CreateFrame('Frame')
pane = M.CreatePane(parent, 400)
pane.SetData(pane, 1420, r)
kinds = [e[1] for e in pane.live.values()]
check('map art tiled', kinds.count('tile') == 12)
check('pane sized to art aspect',
      abs(pane.GetHeight(pane) - 267) <= 1)
icons = [e[2] for e in pane.live.values() if e[1] == 'icon']
# cross-mapID records that project into the frame draw too now —
# the flat sim has no geography to cull them, so >= not ==
check('clusters drawn as icons', len(icons) >= 5)
# icon texture = GetItemIcon(best yield item): rich cluster -> 9999
texs = set(ic._tex for ic in icons)
check('item icon on clustered node', 49999 in texs)
check('poor vein icon too', 48888 in texs)
# size scales with group: find the big one
szs = sorted(ic._w for ic in icons)
check('group size scales icon', szs[-1] > szs[0])
# exactly one cluster carries a count badge of 4
lbls = [e[2] for e in pane.live.values() if e[1] == 'badge']
check('group badge shows count',
      any(l._text == '4' for l in lbls))
check('route polyline drawn',
      kinds.count('pin') > 0)

print('== window pane: hunt-zone disc + icon ==')
pane.SetData(pane, 1419, None)
kinds = [e[1] for e in pane.live.values()]
# zones with recorded pockets draw as fitted blobs (filled
# border band + scanline interior); the disc.tga circle only
# renders for records with no projectable points at all
check('zone blobs drawn', kinds.count('ring') > 0
      and kinds.count('fill') > 0)
icons = [e[2] for e in pane.live.values() if e[1] == 'icon']
texs = set(ic._tex for ic in icons)
check('cloth icon at zone center', 42589 in texs)
check('skin icon at zone center', 42318 in texs)
check('nodes still drawn on same map',
      kinds.count('icon') >= 4)

print('== target filter: producers stay bright ==')
G.SetTarget(9999)   # the ore only Rich Veins yield
check('target stored', G.TargetID() == 9999)
nodes1420 = g.GoblinMindGather.nodes[1420]
check('rich node produces target', G.NodeTargets(nodes1420[1]))
check('poor node does not', not G.NodeTargets(nodes1420[5]))
zn1419 = g.GoblinMindGather.zones[1419]
cloth = next(z for z in zn1419.values() if z.kind == 'hunt')
skin = next(z for z in zn1419.values() if z.kind == 'skin')
check('cloth zone does not produce', not G.ZoneTargets(cloth))
check('skin zone does not produce', not G.ZoneTargets(skin))
# row targeting: a zone row only passes if the zone produces
check('row filter honors target',
      not G.RowTargets(lua.table_from({'area': True, 'zone': cloth})))
G.SetTarget(2318)   # light leather: the skin zone's drop
check('skin zone produces leather', G.ZoneTargets(skin))
check('skin row passes',
      G.RowTargets(lua.table_from({'area': True, 'zone': skin})))

# pane dimming: target back on the ore
G.SetTarget(9999)
pane.SetData(pane, 1420, r)
icons = [e[2] for e in pane.live.values() if e[1] == 'icon']
bright = [ic for ic in icons if ic._col and ic._col[4] >= 0.9]
dim = [ic for ic in icons if ic._col and ic._col[4] < 0.9]
check('producer cluster stays bright',
      len(bright) == 1 and bright[0]._tex == 49999)
check('non-producers dimmed', len(dim) >= 4)
# zone icons (18px) legitimately don't shrink; clusters cap at 8
check('non-producers shrunk',
      sum(1 for ic in dim if ic._w <= 10) >= 4)
# hunt-zone dimming: no zone produces ore on 1419
pane.SetData(pane, 1419, None)
discs = [e[2] for e in pane.live.values()
         if e[1] in ('disc', 'fill')]
check('non-producing zone fills faint',
      len(discs) > 0
      and all(d._col[4] <= 0.06 for d in discs))
G.SetTarget(None)

print('== window pane: draw error cannot freeze the pane ==')
# the EK-stale-terrain bug: a mid-draw throw left _drawing latched
# so every later SetData early-returned on the old map's tiles.
# Force a throw inside the draw, prove the flag resets, the error
# is stashed, and the next draw still renders.
lua.execute('''
	GM.Gather._ZL = GM.Gather.TargetID
	GM.Gather.TargetID = function() error("sim draw boom") end
''')
pane.SetData(pane, 1419, None)
check('draw error clears _drawing', not pane._drawing)
check('draw error stashed on pane', bool(pane._err))
lua.execute('''
	GM.Gather.TargetID = GM.Gather._ZL
	GM.Gather._ZL = nil
''')
pane.SetData(pane, 1419, None)
kinds = [e[1] for e in pane.live.values()]
check('next draw still renders after error',
      kinds.count('fill') > 0 and not pane._err)

print('== GatherLite import ==')
# stub the SV + the runtime API. Two personal mining points ~21yd
# apart (tighter than the 40yd live-merge, wider than the 8yd
# import dedup) must stay separate; a runtime predefined point and
# an exact-position dup exercise new/merged paths.
lua.execute('''
GatherLiteSettings = { global = { nodes = {
	mining = {
		{ type="mining", mapID=1421, posX=0.40, posY=0.60,
		  object=1731, loot={ { name="Copper Ore", count=2,
		    link="|Hitem:2770::::::::|h[Copper Ore]|h" } } },
		{ type="mining", mapID=1421, posX=0.41, posY=0.61,
		  object=1731, loot={ { name="Copper Ore", count=2,
		    link="|Hitem:2770::::::::|h[Copper Ore]|h" } } },
	},
	containers = {
		{ type="containers", mapID=1421, posX=0.5, posY=0.5,
		  object=106319 },
	},
} } }
GatherLite = {
	GetNodeObject = function(self, id)
		return ({ [1731] = { name = "copper_vein" },
		          [1735] = { name = "iron_deposit" } })[id]
	end,
	translate = function(self, key)
		return ({ ["node.copper_vein"] = "Copper Vein",
		          ["node.iron_deposit"] = "Iron Deposit" })[key]
			or key
	end,
	GetNodes = function(self) return {
		{ type="mining", mapID=1421, posX=0.80, posY=0.80,
		  object=1735, predefined=true },
		{ type="mining", mapID=1421, posX=0.40, posY=0.60,
		  object=1731 },
	} end,
}
''')
st = G.ImportGatherLite()
check('import returns stats', st is not None)
nodes1421 = g.GoblinMindGather.nodes[1421]
check('imported 3 nodes', nodes1421 is not None
      and len(nodes1421) == 3)
check('close spawns kept separate', len(nodes1421) == 3)
check('runtime dup merged', st.merged >= 1)
check('new count = 3', st.new == 3)
names = set(n.name for n in nodes1421.values())
check('locale names resolved',
      names == {'Copper Vein', 'Iron Deposit'})
check('import flag set', all(n.src == 'gl'
      for n in nodes1421.values()))
y = g.GoblinMindGather.yields['Copper Vein']
check('loot seeded yield',
      y is not None and y['items'][2770] == 4 and y.cnt == 2)
# re-import: prior imports wiped and rebuilt — count + mean stable
st2 = G.ImportGatherLite()
check('re-import wiped old', st2.wiped >= 2)
check('count stable after re-import',
      len(g.GoblinMindGather.nodes[1421]) == 3)
y = g.GoblinMindGather.yields['Copper Vein']
check('yield mean unchanged', y['items'][2770] / y.cnt == 2)

print('== cross-map merge + area name ==')
# Forever resolves one physical spot to different mapIDs (a
# Riverglades beach reporting as Tanaris). Same world coords under
# two mapIDs must merge into ONE zone, named by the area the
# player sees — not the map file's name.
lua.execute(r'''
	GetRealZoneText = function() return "Riverglades" end
	_POS.n, _POS.w, _POS.c = 700, 700, 0
	_POS.map = 1419
	_POS.x, _POS.y = nil, nil
	_NAME = "Sand Crawler"
	SetLoot({ { name = "Eye", qty = 1, link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
	_NOW.t = _NOW.t + 30
''')
ev('LOOT_OPENED')
lua.execute('_POS.map = 2548; _NOW.t = _NOW.t + 30')  # client now claims Tanaris
ev('LOOT_OPENED')
lua.execute('_NOW.t = _NOW.t + 30')
ev('LOOT_OPENED')
zs1419 = g.GoblinMindGather.zones[1419]
zs2548 = g.GoblinMindGather.zones[2548]
xm = [z for z in zs1419.values()
      if z.kind == 'hunt' and z.kills == 3]
check('cross-map kills merged into one zone', len(xm) == 1)
check('foreign map list stays empty',
      zs2548 is None or len(zs2548) == 0)
if xm:
    check('area name recorded', xm[0].area == 'Riverglades')
    rows = list(G.Leaderboard().values())
    crow = [r for r in rows
            if r.area and r.kills == 3]
    check('row shows area name, not map name',
          crow and all(r.zoneName == 'Riverglades' for r in crow))
    # and the coalesce pass doesn't split it back apart
    check('coalesce keeps cross-map zone merged',
          len(crow) == 1)
lua.execute('_POS.map = 1419')

print('== money cap + lone-mb price sanity ==')
# a corpse can't hold 5g+ of loot cash — a purse-scale return is
# a broken API, cap it
lua.execute(r'''
	GetLootMoney = function() return 5000000 end
	_POS.n, _POS.w = 4000, 4000
	_POS.x, _POS.y = nil, nil
	SetLoot({ { name = "Eye", qty = 1, link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
	_NOW.t = _NOW.t + 30
''')
ev('LOOT_OPENED')
zs2 = g.GoblinMindGather.zones[1419]
zc = [z for z in zs2.values() if z.n == 4000]
check('money zone created', len(zc) == 1)
if zc:
    v = sum(h.v for h in zc[0].hist.values())
    check('money capped at 5g per event', v == 10000 + 50000)
lua.execute('GetLootMoney = nil')

# a lone min-buyout with no market history caps at 50g — one
# dreamer listing can't set a farm's value
lua.execute(r'''
	GM.Price = function(key, id)
		if id == 9998 then
			return key == "dbminbuyout" and 3000000 or nil
		end
		return PRICES[id] or 10000
	end
''')
dr = list(G.DropRows('hunt:Sand Crawler').values())
check('drop rows resolve', len(dr) > 0)
# seed a yield record directly for the fantasy-priced item
y9998 = lua.execute(r'''
	local db = GoblinMindGather
	db.yields["test:fantasy"] = { items = { [9998] = 2 },
		hits = { [9998] = 1 }, cnt = 1 }
	return true
''')
dr2 = [r for r in G.DropRows('test:fantasy').values() if r.id == 9998]
check('lone mb capped at 50g',
      len(dr2) == 1 and dr2[0].value == 500000)
lua.execute(r'''
	GM.Price = function(_, id) return PRICES[id] or 10000 end
''')

print('== loot-burst folding: one kill, several windows ==')
if not args.ref:
    lua.execute(r'''
        GM.Model.SetPref("tuning.gather.farm.respawnObserved", 1)
        _POS.n, _POS.w, _POS.x, _POS.y = 7200, 7200, nil, nil
        _NAME = "Respawn Test Mob"
        _NOW.t = _NOW.t + 60
        SetLoot({ { name = "Eye", qty = 1, link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
    ''')
    ev('LOOT_OPENED')
    lua.execute(r'''
        _NOW.t = _NOW.t + 2
        SetLoot({ { name = "Eye", qty = 2, link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
    ''')
    ev('LOOT_OPENED')
    camp = next(z for z in g.GoblinMindGather.zones[1419].values()
                if z.n == 7200 and z.kind == 'hunt')
    check('a folded loot window does not teach a respawn', camp.kills == 1 and camp.resp is None)
    g.GM.Model.SetPref('tuning.gather.farm.respawnObserved', None)

# a corpse fires multiple windows (items, money tail, re-opens
# while the dead mob stays targeted). Windows inside COALESCE_S
# with the same/unresolvable mob fold into the kill's event — a
# DIFFERENT named mob this fast is a real second kill.
lua.execute(r'''
	_POS.n, _POS.w = 2500, 2500
	_POS.x, _POS.y = nil, nil
	_NAME = "Burst Mob"
	SetLoot({ { name = "Eye", qty = 1,
	            link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
	_NOW.t = _NOW.t + 60
''')
ev('LOOT_OPENED')
# tail window 1.5s later: same corpse, more loot — one kill
lua.execute(r'''
	SetLoot({ { name = "Scale", qty = 1,
	            link = "|Hitem:5784::::::::|h[Scale]|h" } })
	_NOW.t = _NOW.t + 1.5
''')
ev('LOOT_OPENED')
# 20s later: a real second kill, same mob
lua.execute(r'''
	SetLoot({ { name = "Eye", qty = 1,
	            link = "|Hitem:730::::::::|h[Murloc Eye]|h" } })
	_NOW.t = _NOW.t + 20
''')
ev('LOOT_OPENED')
# 2s later but a DIFFERENT named mob: real kill, not a tail
lua.execute('_NAME = "Other Mob"; _NOW.t = _NOW.t + 2')
ev('LOOT_OPENED')
zs3 = g.GoblinMindGather.zones[1419]
zb = [z for z in zs3.values() if z.n == 2500 and z.kind == 'hunt']
check('burst zone created', len(zb) == 1)
if zb:
    check('tail folded, kills=3 not 4', zb[0].kills == 3)
    check('hist has 3 events not 4', len(zb[0].hist) == 3)
    # the scale tail is leather-family: the item classifier now
    # routes it to a SKIN event (same corpse's skin loot), so the
    # hunt event keeps only the eye's value
    check('kill event keeps only its own loot',
          zb[0].hist[1].v == 10000)
    check('zone items count eyes across kills',
          zb[0]['items'][730] == 3)
    # kill1 event anchors at its first window; kill2 lands +21.5s
    # later — the burst gap (1.5s) never enters
    check('cycle median = real cadence not burst gap',
          G.ZoneCycle(zb[0]) == 21.5)
# and the leather window became a skin event at the same spot
zb2 = [z for z in zs3.values() if z.n == 2500 and z.kind == 'skin']
check('leather tail became a skin event', len(zb2) == 1
      and zb2[0]['items'][5784] == 1)

print('== item-verdict windows: unarmed gathers ==')
# Forever's gather is instant — no spellcast arm. A vein looted
# beside a targeted corpse must become a NODE, not a kill.
lua.execute(r'''
	_POS.n, _POS.w = 5000, 5000
	_POS.x, _POS.y = nil, nil
	_NAME = "Dead Beast"
	_NOW.t = _NOW.t + 60
	SetLoot({ { name = "Iron Ore", qty = 2,
	            link = "|Hitem:2772::::::::|h[Iron Ore]|h" },
	          { name = "Heavy Stone", qty = 1,
	            link = "|Hitem:2838::::::::|h[Heavy Stone]|h" } })
''')
n0 = len(g.GoblinMindGather.nodes[1419] or {})
ev('LOOT_OPENED')
nds = g.GoblinMindGather.nodes[1419]
new_nd = nds[n0 + 1]
check('unarmed ore window made a mine node',
      len(nds) == n0 + 1 and new_nd.kind == 'mine')
check('ore yield recorded under mine key',
      g.GoblinMindGather.yields['mine']['items'][2772] == 2)
zn4 = [z for z in g.GoblinMindGather.zones[1419].values()
       if z.n == 5000]
check('no kill zone from the vein', len(zn4) == 0)

# a second ore window at the same spot merges + bumps hits
lua.execute('_NOW.t = _NOW.t + 900')
ev('LOOT_OPENED')
check('re-tap merged into the same node',
      len(nds) == n0 + 1 and new_nd.hits == 2)

# a leather window with NO recent kill = dropped leather, corpse
# loot — stays a kill, not a skin event
lua.execute(r'''
	_POS.n, _POS.w = 5200, 5200
	_NAME = "Scalebeast"
	_NOW.t = _NOW.t + 60
	SetLoot({ { name = "Thick Murloc Scale", qty = 1,
	            link = "|Hitem:5785::::::::|h[Scale]|h" } })
''')
ev('LOOT_OPENED')
zn5 = [z for z in g.GoblinMindGather.zones[1419].values()
       if z.n == 5200]
check('lone leather window = corpse kill', len(zn5) == 1
      and zn5[0].kind == 'hunt' and zn5[0]['items'][5785] == 1)
ys = g.GoblinMindGather.yields['skin:Scalebeast']
check('dropped leather not recorded as skin',
      ys is None or ys.cnt is None)

# armed mine cast but the window is corpse loot + a corpse: the
# corpse wins, the arm is dropped
lua.execute(r'''
	_POS.n, _POS.w = 5400, 5400
	_NAME = "Corpse Mob"
	_NOW.t = _NOW.t + 60
	SetLoot({ { name = "Eye", qty = 1,
	            link = "|Hitem:730::::::::|h[Eye]|h" } })
''')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c9', 2580)
ev('LOOT_OPENED')
zn6 = [z for z in g.GoblinMindGather.zones[1419].values()
       if z.n == 5400]
check('corpse loot beats a stale mine arm', len(zn6) == 1
      and zn6[0].kind == 'hunt' and zn6[0].kills == 1)
check('no mine node from the corpse window',
      all(nd.kind != 'mine' or nd.n != 5400
          for nd in (g.GoblinMindGather.nodes[1419] or {}).values()))

print('== world-map pass: MapWise canvas host ==')
# MapWise renders its terrain layer on WorldMapFrame:GetCanvas()
# at frame level +2 — the world-map pass must draw on a host
# frame above that, never on the bare frame or raw canvas
lua.execute(r'''
	_REGIONS = {}
	local _CF2 = CreateFrame
	function CreateFrame(kind, name, parent)
		local f = _CF2(kind, name, parent)
		f._parentArg = parent
		f.SetFrameLevel = function(self, l) self._fl = l end
		f.GetFrameLevel = function(self) return self._fl or 0 end
		local _ct, _cfs = f.CreateTexture, f.CreateFontString
		if _ct then
			f.CreateTexture = function(self, ...)
				local t = _ct(self, ...)
				t._maker = self
				_REGIONS[#_REGIONS + 1] = t
				return t
			end
			f.CreateFontString = function(self, ...)
				local s = _cfs(self, ...)
				s._maker = self
				_REGIONS[#_REGIONS + 1] = s
				return s
			end
		end
		return f
	end
	_CANVAS = CreateFrame("Frame")
	_CANVAS._tag = "MWCANVAS"
	_CANVAS:SetSize(1000, 500)
	_CANVAS.SetFrameLevel = function(self, l) self._fl = l end
	_CANVAS.GetFrameLevel = function(self) return 3 end
	WorldMapFrame = CreateFrame("Frame")
	WorldMapFrame.IsShown = function() return true end
	WorldMapFrame.GetMapID = function() return 5555 end
	WorldMapFrame.GetCanvas = function() return _CANVAS end
	GoblinMindGather.nodes = GoblinMindGather.nodes or {}
	GoblinMindGather.nodes[5555] = {
		{ n = 1000, w = 2000, c = 0, kind = "herb" },
		{ n = 1100, w = 2100, c = 0, kind = "mine" },
	}
	GoblinMindGather.zones = GoblinMindGather.zones or {}
	GoblinMindGather.zones[5555] = {
		{ n = 1500, w = 1900, c = 0, kind = "cloth",
		  kills = 9, r = 80 },
	}
	GM.GatherMap.Refresh()
''')
regs = list(g._REGIONS.values())
check('world-map draw produced overlays', len(regs) > 0)
makers = set(id(r._maker) for r in regs)
check('all overlays share one host', len(makers) == 1)
host = regs[0]._maker if regs else None
check("host is the GetCanvas() frame child",
      host is not None
      and getattr(host._parentArg, '_tag', None) == 'MWCANVAS')
check('no overlay drawn on raw canvas',
      all(getattr(r._maker, '_tag', None) != 'MWCANVAS'
          for r in regs))
check('host leveled above MapWise terrain (+2)',
      host is not None and getattr(host, '_fl', None) == 9)
lbls = [r._text for r in regs if getattr(r, '_text', None)]
# tag contract (map-widget-unification S2): KINDTAG · Nk · GPM/m
check('zone disc label on world map',
      any('/m' in str(t) for t in lbls))

print('== world-map pass: continent marks, no detail ==')
lua.execute(r'''
	WorldMapFrame.GetMapID = function() return 1414 end
	local _GMI = C_Map.GetMapInfo
	C_Map.GetMapInfo = function(m)
		if m == 1414 then
			return { name = "Kalimdor", parentMapID = 947 }
		end
		return _GMI(m)
	end
	GoblinMindGather.nodes[6666] = {
		{ n = 1e9, w = 1e9, c = 0, kind = "mine" } }
	_REGIONS = {}
	GM.GatherMap.Refresh()
''')
regs = list(g._REGIONS.values())

check('continent view drew summary marks', len(regs) >= 2)
# ring/route segments set _rot; marks must be pure disc+label
lines = [r for r in regs if getattr(r, '_rot', None) is not None]
check('no zone geometry at continent scale', len(lines) == 0)
lbls = [r._text for r in regs if getattr(r, '_text', None)]
# count text lives on pooled badge fontstrings — assert the marks
# data contract instead of scanning drawn regions
mk = list(lua.eval(
    'GM.GatherMap.ZoneMarks(1414, GM.Gather.Leaderboard())'
).values())
check('marks carry counts',
      len(mk) >= 1 and all(m.count >= 1 for m in mk))
# every drawn region anchors inside the canvas bounds — the
# n=1e9 map-6666 mark must never reach SetPoint
xs = [pt[4] for r in regs for pt in r._pts.values()
      if pt[1] == 'CENTER']
ys = [pt[5] for r in regs for pt in r._pts.values()
      if pt[1] == 'CENTER']
check('foreign-continent records culled',

      xs and all(0 <= x <= 1000 for x in xs)
      and all(-500 <= y <= 0 for y in ys))

# continent ids are worldy even when the hierarchy walk can't prove
# it — Forever's GetMapInfo doesn't always resolve continent parents,
# and a miss means thousands of detail icons at continent scale
lua.execute("""
	GetMapInfo_BAK = C_Map and C_Map.GetMapInfo
	if C_Map then C_Map.GetMapInfo = function() return nil end end
	-- IsWorldy memoizes per map id — the broken-hierarchy probe
	-- must run before any successful walk caches these ids, so it
	-- sits ahead of the continent tests in file order
""")
wy = lua.eval('GM.GatherMap.IsWorldy(1415)')
check('EK continent worldy without hierarchy proof', wy is True)
wy2 = lua.eval('GM.GatherMap.IsWorldy(1414)')
check('Kalimdor continent worldy without hierarchy proof', wy2 is True)
lua.execute("""
	if C_Map and GetMapInfo_BAK then C_Map.GetMapInfo = GetMapInfo_BAK end
""")


print('== custom-ore window: unknown item rides the verdict ==')
lua.execute(r'''
	_POS.n, _POS.w = 6100, 6100
	SetLoot({ { name = "Mithril Ore", qty = 4,
	          link = "|Hitem:3858::::::::|h[Mithril Ore]|h" },
	        { name = "Bauxite", qty = 1,
	          link = "|Hitem:249425::::::::|h[Bauxite]|h" } })
''')
ev('LOOT_OPENED')
nds = [nd for nd in g.GoblinMindGather.nodes[1419].values()
       if nd.n == 6100]
check('mithril+bauxite window recorded a mine node',
      len(nds) == 1 and nds[0].kind == 'mine')
check('bauxite learned as ore family',
      g.GoblinMindGather.itemCats[249425] == 'ore')
ym = g.GoblinMindGather.yields
yk = next((k for k in ym.keys()
          if ym[k]['items']
          and 249425 in ym[k]['items'].keys()), None)
check('bauxite kept as a yield',
      yk is not None and ym[yk]['items'][249425] == 1)

lua.execute(r'''
	_POS.n, _POS.w = 6200, 6200
	SetLoot({ { name = "Bauxite", qty = 2,
	          link = "|Hitem:249425::::::::|h[Bauxite]|h" } })
''')
ev('LOOT_OPENED')
nds2 = [nd for nd in g.GoblinMindGather.nodes[1419].values()
        if nd.n == 6200]
check('solo bauxite tap still records a node',
      len(nds2) == 1 and nds2[0].kind == 'mine')

print('== unknown-only window: still not a gather ==')
lua.execute(r'''
	_POS.n, _POS.w = 6300, 6300
	SetLoot({ { name = "Strange Dust", qty = 1,
	          link = "|Hitem:999988::::::::|h[Strange Dust]|h" } })
''')
ev('LOOT_OPENED')
nds3 = [nd for nd in g.GoblinMindGather.nodes[1419].values()
        if nd.n == 6300]
check('all-unknown window is not a node', len(nds3) == 0)


print('== save/load route round-trip ==')
# issue: in-game SAVE printed "route saved" but LOAD answered
# "no saved route" — prove the db.saved -> LoadRoute match
lua.execute(r'''
	GoblinMindGather.saved = nil
''')
if r:
    ok = lua.eval('GM.Gather.SaveRoute')(r)
    check('SaveRoute accepts a solved route', ok is not None)
    r3 = lua.eval('GM.Gather.LoadRoute')(1420, 'mine')
    check('LoadRoute finds the same-map saved route',
          r3 is not None and r3.map == 1420 and r3.kind == 'mine')
    r4 = lua.eval('GM.Gather.LoadRoute')(1420, 'herb')
    check('wrong-kind load correctly misses', r4 is None)
    r5 = lua.eval('GM.Gather.LoadRoute')(1419, 'mine')
    check('wrong-map load correctly misses', r5 is None)
    # a kind-less saved record (poisoned/stale) must still be
    # findable — a nil kind should not hide it from unfiltered
    # loads, and kind-pinned loads should not match it
    lua.execute(r'''
		GoblinMindGather.saved["1420:?"] = {
			map = 1420, stops = { { x = 0.1, y = 0.1, map = 1420 },
				{ x = 0.2, y = 0.2, map = 1420 } },
			gpm = 1,
		}
	''')
    r6 = lua.eval('GM.Gather.LoadRoute')(1420, 'mine')
    check('kind-less stale record loses to the real one',
          r6 is not None and r6.kind == 'mine')
    # CLEAR ROUTE semantics: plain clear drops the live loop but
    # keeps the save; forget=true is the destructive path
    lua.execute('GM.GatherMap.NoteRoute('
                '{ map = 1420, kind = "mine", stops = {} })')
    lua.eval('GM.Gather.ClearRoute')(1420)
    check('plain clear keeps the saved record',
          g.GoblinMindGather.saved['1420:mine'] is not None)
    lua.eval('GM.Gather.ClearRoute')(1420, True)
    check('shift-clear deletes the saved record',
          g.GoblinMindGather.saved['1420:mine'] is None)


print('== transport graph: walk + ship legs ==')
# same-continent = straight walk, no via
t0, via0 = lua.execute('''
	return GM.Gather.TravelSec(
		{ c = 0, n = 0, w = 0 }, { c = 0, n = 1000, w = 0 }, 10)
''')
check('walk leg = dist/speed', abs(t0 - 100) < 1 and via0 is None)

# Ratchet dock -> Booty Bay dock: ~0 walk each side, so the total
# is boarding wait + ride time, via names the arrival port
t1, via1 = lua.execute('''
	return GM.Gather.TravelSec(
		{ c = 1, n = -1005.6, w = -3841.6 },
		{ c = 0, n = -14277.7, w = 582.9 })
''')
check('boat beats impossible walk', t1 is not None
      and abs(t1 - (175.4 + 106.8)) < 5)
check('via names the ship leg', via1 == 'Booty Bay boat')

# faction gate: Horde can't ride Alliance ships — Menethil ->
# Theramore must detour onto neutral/Horde links, never the
# direct 270s Alliance boat
t_all = lua.execute('''
	return GM.Gather.TravelSec(
		{ c = 0, n = -3905.2, w = -585.8 },
		{ c = 1, n = -4016.4, w = -4740.6 })
''')
t_all = t_all[0]
lua.execute('UnitFactionGroup = function() return "Horde" end')
t_h, via_h = lua.execute('''
	return GM.Gather.TravelSec(
		{ c = 0, n = -3905.2, w = -585.8 },
		{ c = 1, n = -4016.4, w = -4740.6 })
''')
check('alliance ship is direct', t_all < 300)
check('horde detours off A-gated docks', t_h > 1500
      and via_h != 'Theramore boat')
lua.execute('UnitFactionGroup = nil')

print('== solver: adjacent zones on the same continent ==')
# Three nodes west of the simulated border (n=50070), two east,
# all within LINK_YD. The detached 7303 pocket is farther away.
lua.execute('''
	GoblinMindGather.nodes[7301] = {
		{ map=7301, n=50000, w=50000, c=0, kind='mine',
			name='Pool Vein', hits=1 },
		{ map=7301, n=50040, w=50000, c=0, kind='mine',
			name='Pool Vein', hits=1 },
		{ map=7301, n=50040, w=50040, c=0, kind='mine',
			name='Pool Vein', hits=1 },
	}
	GoblinMindGather.nodes[7302] = {
		{ map=7302, n=50100, w=50000, c=0, kind='mine',
			name='Pool Vein', hits=1 },
		{ map=7302, n=50140, w=50040, c=0, kind='mine',
			name='Pool Vein', hits=1 },
	}
	GoblinMindGather.nodes[7303] = {
		{ map=7303, n=60000, w=60000, c=0, kind='mine',
			name='Pool Vein', hits=1 },
		{ map=7303, n=60040, w=60000, c=0, kind='mine',
			name='Pool Vein', hits=1 },
		{ map=7303, n=60040, w=60040, c=0, kind='mine',
			name='Pool Vein', hits=1 },
	}
	GoblinMindGather.yields['Pool Vein'] =
		{ items = { [9999] = 100 }, cnt = 1 }
	GoblinMindGather.resp[7301] = { mine = 3600 }
	GoblinMindGather.resp[7302] = { mine = 3600 }
''')
rp = G.SolveRoute(7301, 'mine')
check('local route solved', rp is not None)
if rp:
    pmaps = sorted({s.map for s in rp.stops.values()})
    check(f'route stop maps: {pmaps} (expected [7301])', pmaps == [7301])
    check('foreign pocket stayed out',
          all(s.map != 7303 for s in rp.stops.values()))
    border_legs = lua.execute('''
        local route = ...
        local legs = {}
        local view = { feats = {}, proj = function(_, p) return p.n, p.w end,
            cull = function() return false end, routeStop = function() end,
            routeSeg = function(_, x1, y1, x2, y2)
                legs[#legs + 1] = { x1, y1, x2, y2 }
            end }
        GM.MapMgr.Draw.route(view, route, { a = 1 })
        return legs
    ''', rp)
    crosses = sum((leg[1] < 50070) != (leg[3] < 50070)
                  for leg in border_legs.values())
    check(f'drawn legs crossing the border: {crosses} (expected 0)',
          crosses == 0)
rp2 = G.SolveRoute(7302, 'mine')
check('sparse neighboring zone cannot borrow stops', rp2 is None)

lua.execute('''
    GoblinMindGather.saved['7301:mine'] = {
        map = 7301, kind = 'mine', gpm = 100,
        stops = { { map = 7301, x = 0.9, y = 0.5 },
                  { map = 7302, x = 0.1, y = 0.5 } },
    }
    GoblinMindGather.saved['7303:mine'] = {
        map = 7303, kind = 'mine', gpm = 10,
        stops = { { map = 7303, x = 0.45, y = 0.45 },
                  { map = 7303, x = 0.5, y = 0.5 } },
    }
''')
check('legacy cross-border save not loaded or noted',
      G.LoadRoute(7301, 'mine') is None and g.GM.GatherMap.RouteFor(7301) is None)
sr = lua.execute('''
    return GM.Gather.LoadRoute(nil, 'mine',
        function(map) return map == 7301 or map == 7303 end)
''')
check('scoped load falls back to a valid saved route', sr is not None and sr.map == 7303)
check('legacy save left intact', g.GoblinMindGather.saved['7301:mine'] is not None)

loaded_map, selected_map = lua.execute('''
    local src = ...
    local W, V = GM.Widgets, GM.View
    local createFrame, createPane = CreateFrame, GM.GatherMap.CreatePane
    local function noop() end
    CreateFrame = function(...)
        local f = createFrame(...)
        f.EnableMouseWheel = noop
        return f
    end
    local function widget() return CreateFrame("Frame") end
    local window = widget()
    GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
        BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
        Window = function() return window end,
        RowButton = function()
            local b = widget()
            b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            return b
        end,
        Btn = function(_, _, _, click)
            local b = widget()
            b:SetScript("OnClick", click)
            b.SetControlEnabled = b.SetEnabled
            return b
        end,
        Tip = noop, HoverTint = noop, TitledPanel = widget,
        EditBox = widget, ItemSlot = widget, Money = widget,
    }
    GM.View = { Register = noop }
    GM.GatherMap.CreatePane = noop
    assert(load(src, '@GatherUI.lua'))('GoblinMind', GM)
    GM.GatherUI.Toggle()
    GM.Widgets, GM.View = W, V
    CreateFrame, GM.GatherMap.CreatePane = createFrame, createPane

    local m = _POS.map
    _POS.map = 7301
    window.current._scripts.OnClick()
    assert(window.zoneFilter == 7301 and not window.contFilter)
    window.load._scripts.OnClick()
    local run = GM.Gather.Route()
    local loaded = run and run.route.map
    if run then GM.Gather.StopRoute() end
    _POS.map = m
    return loaded, window.zoneFilter
''', addon_source('Gather/GatherUI'))
check(f'LOAD in Zone 7301 starts map {loaded_map}, stays scoped to {selected_map}'
      ' (expected no run and scope 7301)',
      loaded_map is None and selected_map == 7301)

print('== mesh node sharing: one hop, dedup merge ==')
# a wire rec from a peer lands through MeshNodeIn -> merge through
# the same dedup a live gather uses, flagged remote so it never
# re-shares
lua.execute('GM.Gather.sharedRx = 0')
nd = lua.execute('''
	return GM.Gather.MeshNodeIn(
		{ "7411", "0.40", "0.50", "70000", "70000",
		  "0", "mine", "Far Vein" }, "peer-1")
''')
check('remote node merged', nd is not None
      and len(g.GoblinMindGather.nodes[7411]) == 1)
check('remote flag blocks re-share', nd.remote == True)
check('sharedRx counted', g.GM.Gather.sharedRx == 1)
lua.execute('''
	GM.Gather.MeshNodeIn(
		{ "7411", "0.40", "0.50", "70003", "70002",
		  "0", "mine", "Far Vein" }, "peer-2")
''')
check('same spawn dedups (still 1)',
      len(g.GoblinMindGather.nodes[7411]) == 1)

# wire round-trip: a LOCAL record queues a share; the flush emits
# "map;x;y;n;w;c;kind;name" recs a peer can feed straight back
lua.execute('''
	_SENT = {}
	GM.Mesh = GM.Mesh or {}
	GM.Mesh.Send = function(kind, recs)
		_SENT[#_SENT + 1] = { kind = kind, recs = recs }
	end
	-- drain whatever earlier records queued
	for i = 1, 40 do run_every() end
	_SENT = {}
	_POS.map, _POS.c = 7413, 0
	_POS.n, _POS.w = 1800, 1800   -- inside the stub's +/-2000 map square
	_NAME = "Mesh Vein"
''')
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'm1', 2383)
lua.execute('''SetLoot({ { name = "Copper Ore", qty = 2,
	link = "|Hitem:2770::::::::|h[Copper Ore]|h" } })''')
ev('LOOT_OPENED')
check('local record on share map',
      g.GoblinMindGather.nodes[7413] is not None
      and len(g.GoblinMindGather.nodes[7413]) == 1)
for _ in range(40):
    lua.execute('run_every()')
sent = lua.eval('_SENT')
recs = [r for batch in sent.values() for r in batch.recs.values()
        if batch.kind == 'G']
check('share flush emitted G recs', len(recs) > 0)
wire7413 = [r for r in recs if r.startswith('7413;')]
check('local node hit the wire', len(wire7413) == 1)
if wire7413:
    f = wire7413[0].split(';')
    check('wire shape map;x;y;n;w;c;kind;name',
          len(f) == 8 and f[5] == '0' and f[6] == 'mine')
    # feed our own wire rec back -> dedup merge, no second node
    lua.execute('GM.Gather.MeshNodeIn(...)',
                wire7413[0].split(';'), 'peer-9')
    check('self-echo dedups',
          len(g.GoblinMindGather.nodes[7413]) == 1)
# and a REMOTE record never goes back out: feed a fresh map, flush
# hard, assert no wire rec for it
lua.execute('''
	GM.Gather.MeshNodeIn(
		{ "7412", "0.10", "0.10", "72000", "72000",
		  "0", "mine", "Quiet Vein" }, "peer-3")
	_SENT = {}
	for i = 1, 40 do run_every() end
''')
sent = lua.eval('_SENT')
recs2 = [r for batch in sent.values() for r in batch.recs.values()
         if batch.kind == 'G']
check('remote records travel one hop only',
      all(not r.startswith('7412;') for r in recs2))

print('== zone coalesce: containment + shared-pocket tiers ==')
# two camps recorded 200yd apart, but the smaller disc sits inside
# the bigger one's recorded footprint -> same camp, fold
lua.execute('''
	GoblinMindGather.zones[7305] = {
		{ map=7305, n=80000, w=80000, c=0, kind='cloth',
			kills=10, cnt=10, r=300, items={ [14047]=10 } },
		{ map=7305, n=80200, w=80000, c=0, kind='cloth',
			kills=5, cnt=5, r=60, items={ [14047]=5 } },
	}
	-- shared spawn pocket across far-apart centroids -> same mob
	-- recorded under two camps, fold
	GoblinMindGather.zones[7306] = {
		{ map=7306, n=81000, w=81000, c=0, kind='cloth',
			kills=4, cnt=4, r=40,
			pockets={ { map=7306, n=81000, w=81000, c=0 } },
			items={ [14047]=4 } },
		{ map=7306, n=81700, w=81000, c=0, kind='cloth',
			kills=3, cnt=3, r=40,
			pockets={ { map=7306, n=81020, w=81000, c=0 } },
			items={ [14047]=3 } },
	}
''')
G.Leaderboard()  # CoalesceZones rides the leaderboard pass
z5 = g.GoblinMindGather.zones[7305]
check('contained camps folded', len(z5) == 1
      and z5[1].kills == 15)
z6 = g.GoblinMindGather.zones[7306]
check('shared-pocket camps folded', len(z6) == 1
      and z6[1].kills == 7)

print('== first-paint stream: capped sync + deferred detail ==')
# 150 nodes spaced 90yd apart on a fresh map -> ~150 clusters,
# over the 100-cluster sync cap -> the rest must stream in
lua.execute('''
	local nl = {}
	for i = 1, 150 do
		nl[i] = { map = 7601,
			n = -1200 + (i % 12) * 90,
			w = -1200 + math.floor(i / 12) * 180,
			c = 0, kind = 'mine', name = 'Stream Vein',
			hits = 1 }
	end
	GoblinMindGather.nodes[7601] = nl
''')
pane2 = g.CreateFrame('Frame')
p2 = M.CreatePane(pane2, 400)
p2.SetData(p2, 7601, None)
def icons(p):
    return sum(1 for e in p.live.values() if e[1] == 'icon')
i0 = icons(p2)
# 100-cluster sync cap + a few foreign zones reprojecting in —
# the point is the sync set is bounded well under the 150 total
check('sync pass capped the clusters', 0 < i0 < 140)
check('pending stream returned',
      callable(getattr(p2, '_pendingPaint', None)))
# drain the stream
guard = 0
while getattr(p2, '_pendingPaint', None) and guard < 60:
    p2._pendingPaint(30)
    guard += 1
i1 = icons(p2)
check('stream filled the rest', i1 > i0)
check('stream drained to nil', getattr(p2, '_pendingPaint', None) is None)
# a fresh SetData mid-stream kills the stale continuation
p2.SetData(p2, 7601, None)
stale = getattr(p2, '_pendingPaint', None)
if stale:
    p2.SetData(p2, 7601, None)   # bump gen again
    check('stale stream dies on repaint', stale(30) is None)
    check('gen drop self-clears',
          getattr(p2, '_pendingPaint', None) is None
          or getattr(p2, '_pendingPaint')(30) is not None)


print('== barren camp cull + reseed gate ==')
# a named mob that drops nothing, killed past EMPTY_KILLS, gets its
# ghost camp culled by the sweep — and the proven-barren yield rec
# keeps it from seeding a fresh camp elsewhere
lua.execute('_POS.n, _POS.w = 1750, 1750')
for i in range(12):
    lua.execute('_NOW.t = _NOW.t + 20; _NAME = "Husk Rat"; SetLoot({})')
    ev('LOOT_OPENED')
yhr = g.GoblinMindGather.yields['hunt:Husk Rat']
check('barren mob yield counted kills', yhr is not None and yhr['cnt'] >= 12)
check('barren mob dropped nothing', not dict(yhr['items']))
G.Leaderboard()   # dataV changed -> CoalesceZones + cull sweep
found = False
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Husk Rat']:
            found = True
check('barren camp culled by sweep', not found)
# a fresh empty kill far away: merge fails -> create branch -> gate
lua.execute('_POS.n, _POS.w = 1990, 1990; _NOW.t = _NOW.t + 20; '
            '_NAME = "Husk Rat"; SetLoot({})')
ev('LOOT_OPENED')
found = False
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Husk Rat']:
            found = True
check('proven-barren mob cannot reseed camp', not found)
# but a kill that DID drop outranks the barren history — real loot
# means the mob is not barren no matter what the past said
lua.execute('_POS.n, _POS.w = 1900, 1900; _NOW.t = _NOW.t + 20')
lua.execute('''
_NAME = "Husk Rat"
SetLoot({ { name = "Tender Wolf Meat", qty = 1,
            link = "|Hitem:12208::::::::|h[Tender Wolf Meat]|h" } })
''')
ev('LOOT_OPENED')
found = False
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Husk Rat']:
            found = True
check('real drop still seeds a camp', found)
# and a money-only camp is NOT culled — coin is real yield even
# though it draws no item icons
lua.execute('_POS.n, _POS.w = 900, 1900')
lua.execute('GetLootMoney = function() return 500 end')
for i in range(12):
    lua.execute('_NOW.t = _NOW.t + 20; _NAME = "Coin Pouch"; SetLoot({})')
    ev('LOOT_OPENED')
lua.execute('GetLootMoney = nil')
G.Leaderboard()
found = False
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Coin Pouch']:
            found = True
check('coin-only camp survives cull', found)


print('== family merge: shared creature type widens reach ==')
# a camp's kills record the corpse's creature family — a same-family
# kill 250yd out (past the 150yd raw reach) joins the camp instead
# of splitting off a sibling
lua.execute('_POS.map = 7413')
lua.execute('UnitCreatureType = function(u) return "Humanoid" end')
lua.execute('_POS.n, _POS.w = 1200, 1200')
lua.execute('''
_NAME = "Murkgill Hunter"
SetLoot({ { name = "Thick Murloc Scale", qty = 1,
            link = "|Hitem:5785::::::::|h[Thick Murloc Scale]|h" } })
''')
ev('LOOT_OPENED')
lua.execute('_POS.n, _POS.w = 1200, 950; _NOW.t = _NOW.t + 300')
lua.execute('''
_NAME = "Murkgill Warrior"
SetLoot({ { name = "Thick Murloc Scale", qty = 1,
            link = "|Hitem:5785::::::::|h[Thick Murloc Scale]|h" } })
''')
ev('LOOT_OPENED')
zns = []
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and (z.mobs['Murkgill Hunter'] or z.mobs['Murkgill Warrior']):
            zns.append(z)
check('same-family kill merged at extended reach', len(zns) == 1)
zn = zns[0]
check('zone recorded the family', zn.fams is not None and zn.fams['Humanoid'] == 2)
check('both mob names tracked', zn.kills == 2)

# a different family at the same 250yd does NOT merge — the
# creature-type evidence is what grants the wider reach
lua.execute('UnitCreatureType = function(u) return "Beast" end')
lua.execute('_POS.n, _POS.w = 1200, 700; _NOW.t = _NOW.t + 300')
lua.execute('''
_NAME = "Snapjaw Crocolisk"
SetLoot({ { name = "Crocolisk Meat", qty = 1,
            link = "|Hitem:2924::::::::|h[Crocolisk Meat]|h" } })
''')
ev('LOOT_OPENED')
croc = 0
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Snapjaw Crocolisk']:
            croc += 1
check('different-family kill seeds own camp', croc == 1)
check('murloc camp did not absorb beast kill', zn.kills == 2)

# the sweep tier: two same-family camps recorded 250yd apart fold
# in CoalesceZones; a different-family pair at the same distance
# stays split
lua.execute('''
do
	local zl = GoblinMindGather.zones[7601] or {}
	GoblinMindGather.zones[7601] = zl
	zl[#zl + 1] = { map = 7601, n = 4800, w = 4800, c = 0, kind = "hunt",
		kills = 5, items = { [5785] = 4 }, cnt = 5, vTot = 100,
		pockets = {}, r = 60,
		fams = { Humanoid = 5 }, mobs = { ["Murloc A"] = 5 } }
	zl[#zl + 1] = { map = 7601, n = 4800, w = 5050, c = 0, kind = "hunt",
		kills = 3, items = { [5785] = 2 }, cnt = 3, vTot = 50,
		pockets = {}, r = 60,
		fams = { Humanoid = 3 }, mobs = { ["Murloc B"] = 3 } }
	zl[#zl + 1] = { map = 7601, n = 4400, w = 4800, c = 0, kind = "hunt",
		kills = 4, items = { [2924] = 3 }, cnt = 4, vTot = 60,
		pockets = {}, r = 60,
		fams = { Beast = 4 }, mobs = { ["Raptor X"] = 4 } }
	zl[#zl + 1] = { map = 7601, n = 4400, w = 5050, c = 0, kind = "hunt",
		kills = 4, items = { [2924] = 3 }, cnt = 4, vTot = 60,
		pockets = {}, r = 60,
		fams = { Elemental = 4 }, mobs = { ["Golem Y"] = 4 } }
end
''')
# a recorded event bumps dataV so the sweep re-runs
lua.execute('_POS.n, _POS.w = 1200, 1200; _NOW.t = _NOW.t + 30')
lua.execute('_NAME = "Murkgill Hunter"; SetLoot({})')
ev('LOOT_OPENED')
G.Leaderboard()
zl76 = g.GoblinMindGather.zones[7601]
murl = [z for z in zl76.values() if z.mobs and (z.mobs['Murloc A'] or z.mobs['Murloc B'])]
check('same-family camps coalesced at 250yd', len(murl) == 1)
if len(murl) == 1:
    z = murl[0]
    check('fold summed family counts',
          z.fams is not None and z.fams['Humanoid'] == 8)
    check('fold summed kills', z.kills == 8)
beasts = [z for z in zl76.values() if z.mobs and (z.mobs['Raptor X'] or z.mobs['Golem Y'])]
check('different-family camps stay split', len(beasts) == 2)
lua.execute('UnitCreatureType = nil')

print('== legacy merge: mob-name species word covers old camps ==')
# camps recorded before fams existed carry mobs only — the species
# word ("Murkgill" from "Murkgill Hunter") is the same evidence in
# older clothing. Two name-only camps 250yd apart coalesce
lua.execute('''
do
	local zl = GoblinMindGather.zones[7701] or {}
	GoblinMindGather.zones[7701] = zl
	zl[#zl + 1] = { map = 7701, n = 5000, w = 5000, c = 0, kind = "hunt",
		kills = 6, items = { [5785] = 4 }, cnt = 6, vTot = 120,
		pockets = {}, r = 60,
		mobs = { ["Murkgill Hunter"] = 4, ["Murkgill Warrior"] = 2 } }
	zl[#zl + 1] = { map = 7701, n = 5000, w = 5250, c = 0, kind = "hunt",
		kills = 3, items = { [5785] = 2 }, cnt = 3, vTot = 60,
		pockets = {}, r = 60,
		mobs = { ["Murkgill Forager"] = 3 } }
	-- different species at the same distance stays split
	zl[#zl + 1] = { map = 7701, n = 5400, w = 5000, c = 0, kind = "hunt",
		kills = 4, items = { [2924] = 2 }, cnt = 4, vTot = 50,
		pockets = {}, r = 60,
		mobs = { ["Snapjaw Crocolisk"] = 4 } }
end
''')
lua.execute('_POS.n, _POS.w = 1200, 1200; _NOW.t = _NOW.t + 30')
lua.execute('_NAME = "Murkgill Hunter"; SetLoot({})')
ev('LOOT_OPENED')
G.Leaderboard()
zl77 = g.GoblinMindGather.zones[7701]
murl = [z for z in zl77.values() if z.mobs and (
    (z.mobs or {})['Murkgill Hunter'] or (z.mobs or {})['Murkgill Forager'])]
check('name-only camps coalesced by species word', len(murl) == 1)
if len(murl) == 1:
    check('fold combined old-camp kills', murl[0].kills == 9)
croc = [z for z in zl77.values() if z.mobs and (z.mobs or {})['Snapjaw Crocolisk']]
check('different-species name-only camp stays split', len(croc) == 1)

# generic adjectives strip: "Young Raptor" and "Rabid Raptor" are
# the same farm; "Young Raptor" and "Young Panther" are not —
# "Young" alone must NOT merge
lua.execute('''
do
	local zl = GoblinMindGather.zones[7702] or {}
	GoblinMindGather.zones[7702] = zl
	zl[#zl + 1] = { map = 7702, n = 6000, w = 6000, c = 0, kind = "hunt",
		kills = 5, items = { [2924] = 3 }, cnt = 5, vTot = 80,
		pockets = {}, r = 60,
		mobs = { ["Young Raptor"] = 5 } }
	zl[#zl + 1] = { map = 7702, n = 6000, w = 6250, c = 0, kind = "hunt",
		kills = 2, items = { [2924] = 1 }, cnt = 2, vTot = 30,
		pockets = {}, r = 60,
		mobs = { ["Rabid Raptor"] = 2 } }
	zl[#zl + 1] = { map = 7702, n = 6400, w = 6000, c = 0, kind = "hunt",
		kills = 4, items = { [2924] = 2 }, cnt = 4, vTot = 60,
		pockets = {}, r = 60,
		mobs = { ["Young Panther"] = 4 } }
end
''')
lua.execute('_POS.n, _POS.w = 1200, 1200; _NOW.t = _NOW.t + 30')
lua.execute('_NAME = "Murkgill Hunter"; SetLoot({})')
ev('LOOT_OPENED')
G.Leaderboard()
zl78 = g.GoblinMindGather.zones[7702]
rapt = [z for z in zl78.values() if z.mobs and (
    (z.mobs or {})['Young Raptor'] or (z.mobs or {})['Rabid Raptor'])]
check('adjective-stripped species merged', len(rapt) == 1)
panth = [z for z in zl78.values() if z.mobs and (z.mobs or {})['Young Panther']]
check('shared adjective "Young" did not merge species', len(panth) == 1)

# the kill-side half: a live kill of a species-word match joins a
# name-only camp at family reach (no fams on either side needed).
# ~195yd from either survivor endpoint — beyond the 150 raw reach
lua.execute('_POS.n, _POS.w = 6150, 6125; _NOW.t = _NOW.t + 300')
lua.execute('UnitCreatureType = nil')
lua.execute('''
_NAME = "Elder Raptor"
SetLoot({ { name = "Crocolisk Meat", qty = 1,
            link = "|Hitem:2924::::::::|h[Crocolisk Meat]|h" } })
''')
ev('LOOT_OPENED')
rapt2 = [z for z in zl78.values() if z.mobs and (
    (z.mobs or {})['Young Raptor'] or (z.mobs or {})['Rabid Raptor']
    or (z.mobs or {})['Elder Raptor'])]
check('species-word kill merged into name-only camp', len(rapt2) == 1)
if len(rapt2) == 1:
    check('elder raptor counted in merged camp', rapt2[0].kills == 8)

print('== world-map tags: same-spot kinds stack into a column ==')
# a cloth camp and a hunt camp at the same spot stay separate
# records (kind gate) — but their glance labels must not draw on
# top of each other: one column, 11px line pitch
lua.execute(r'''
	WorldMapFrame.GetMapID = function() return 5555 end
	-- other test zones also project onto 5555; the stacked pair is
	-- picked out by kill-count text below
	GoblinMindGather.zones[5555] = {
		{ n = 1500, w = 1900, c = 0, kind = "cloth",
		  kills = 9, r = 80 },
		{ n = 1500, w = 1900, c = 0, kind = "hunt",
		  kills = 4, r = 60 },
	}
	_DRAWLOG = {}
	GM.GatherMap.Refresh()
''')
tags = [d for d in g._DRAWLOG.values() if '/m' in str(d[1])]
mine = [d for d in tags if '9k' in str(d[1]) or '4k' in str(d[1])]
check('same-spot kinds emit both lines', len(mine) == 2)
if len(mine) == 2:
    ax = float(mine[0][2])
    stack = [d for d in tags
             if abs(float(d[2]) - ax) < 0.5]
    xs = sorted(float(d[2]) for d in mine)
    ys = sorted(-float(d[3]) for d in stack)
    check('stacked tags share the anchor x', abs(xs[1] - xs[0]) < 0.5)
    check('stacked lines at 11px pitch',
          all(abs(ys[i + 1] - ys[i] - 11) < 0.5
              for i in range(len(ys) - 1)))
# without clustering the pair would sit at the SAME point (their
# anchors are identical); no two drawn tags may overdraw a point
groups = {}
for d in tags:
    key = (round(float(d[2])), round(-float(d[3])))
    groups.setdefault(key, []).append(d)
check('no two tags overdraw the same point',
      all(len(v) == 1 for v in groups.values()))

# a distant camp keeps its own unclustered tag — (-1200,-1000)
# projects to ~(200,250) on the canvas, clear of every occupied x
lua.execute(r'''
	GoblinMindGather.zones[5555][3] = {
		n = -1200, w = -1000, c = 0, kind = "hunt", kills = 6, r = 40 }
	_DRAWLOG = {}
	GM.GatherMap.Refresh()
	-- the world map streams its first paint now — the sim has no
	-- OnUpdate pump, so drain the continuation by hand (same as
	-- the pane tests)
	local wv = GM.MapMgr.Views.world
	while wv._pendingPaint do wv._pendingPaint(999) end
''')
tags = [d for d in g._DRAWLOG.values() if '/m' in str(d[1])]
far = [d for d in tags if '6k' in str(d[1])]
check('far camp draws its own tag', len(far) == 1)
if len(far) == 1:
    mine2 = [d for d in tags if '9k' in str(d[1]) or '4k' in str(d[1])]
    check('pair still stacked after far camp', len(mine2) == 2)
    if len(mine2) == 2:
        fx = float(far[0][2])
        xs2 = sorted(float(d[2]) for d in mine2)
        check('far tag sits outside the pair column',
              min(abs(fx - xs2[0]), abs(fx - xs2[1])) > 0.5)

print('== live-packmate window: creature source is a kill ==')
# the mob-named-node bug: looting corpse A while live mob B stands
# targeted — B's name rides the window, srcDead stays false, and
# an unverdicted junk window must still land as a hunt kill, not a
# chest/node
lua.execute('_POS.map = 1419')
lua.execute(r'''
	UnitIsDeadOrGhost = function(u) return false end
	UnitName = function(u)
		return u == "target" and "Live Packmate" or nil
	end
	UnitCreatureType = function(u) return "Beast" end
	UnitCanAttack = function() return true end
	_POS.n, _POS.w = 3000, 3000
	SetLoot({ { name = "Odd Trinket", qty = 1,
	          link = "|Hitem:999970::::::::|h[Odd Trinket]|h" } })
	_NOW.t = _NOW.t + 30
''')
ev('LOOT_OPENED')
zns = []
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Live Packmate']:
            zns.append(z)
check('live-packmate window recorded a kill', len(zns) == 1
      and zns[0].kills >= 1)
nds = [nd for m, nl in g.GoblinMindGather.nodes.items()
       for nd in nl.values() if nd.n == 3000]
check('packmate window minted no node/chest', len(nds) == 0)

# a confirmed corpse whose items all classify (elemental dropping
# real ore) still loses the verdict — corpse loot, not a vein
lua.execute(r'''
	UnitIsDeadOrGhost = function(u) return u == "mouseover" end
	UnitName = function(u)
		return u == "mouseover" and "Stone Elemental" or nil
	end
	_POS.n, _POS.w = 3100, 3100
	SetLoot({ { name = "Copper Ore", qty = 2,
	          link = "|Hitem:2770::::::::|h[Copper Ore]|h" } })
	_NOW.t = _NOW.t + 30
''')
ev('LOOT_OPENED')
zns = []
for m, zl in g.GoblinMindGather.zones.items():
    for z in zl.values():
        if z.mobs and z.mobs['Stone Elemental']:
            zns.append(z)
check('elemental corpse counted as kill', len(zns) == 1)
nds = [nd for m, nl in g.GoblinMindGather.nodes.items()
       for nd in nl.values() if nd.n == 3100]
check('corpse loot minted no mine node', len(nds) == 0)

# a verdict-firing window beside a live target still records the
# node — but never names it after the creature
lua.execute(r'''
	UnitIsDeadOrGhost = function(u) return false end
	UnitName = function(u)
		return u == "target" and "Live Packmate" or nil
	end
	_POS.n, _POS.w = 3200, 3200
	SetLoot({ { name = "Copper Ore", qty = 2,
	          link = "|Hitem:2770::::::::|h[Copper Ore]|h" } })
	_NOW.t = _NOW.t + 30
''')
ev('LOOT_OPENED')
nds = [nd for m, nl in g.GoblinMindGather.nodes.items()
       for nd in nl.values() if nd.n == 3200]
check('verdict window near live target still makes a node',
      len(nds) == 1 and nds[0].kind == 'mine')
check('node not named after the live mob',
      nds[0].name != 'Live Packmate')

lua.execute(r'''
	UnitIsDeadOrGhost = nil
	UnitName = function(u) return _NAME end
	UnitCreatureType = nil
	UnitCanAttack = nil
''')


print('== GatherLite import: junk loot teaches no family ==')
# GatherLite loot lists hold whatever sat beside the node — mob
# drops, food. Only a table that PROVES the family (contains an
# already-known family item) may teach unknowns
lua.execute(r'''
	local CAT2 = { [765]="herb", [2447]="herb", [2770]="ore",
		[2772]="ore", [2838]="ore", [774]="ore", [3858]="ore",
		[2318]="leather", [5784]="leather", [5785]="leather",
		[2589]="cloth", [12184]="flesh" }
	GM.Gathering.ItemCat = function(id)
		local sv = GoblinMindGather.itemCats
		return (sv and sv[id]) or CAT2[id]
	end
	GoblinMindGather.itemCats = nil
	GatherLiteSettings = { global = { nodes = {
		mining = {
			{ type="mining", mapID=1419, posX=0.11, posY=0.11,
			  object=1731,
			  loot={ { name="Junk", count=1,
			    link="|Hitem:999990::::::::|h[Junk]|h" } } },
			{ type="mining", mapID=1419, posX=0.55, posY=0.55,
			  object=1731,
			  loot={ { name="Copper Ore", count=1,
			    link="|Hitem:2770::::::::|h[Copper Ore]|h" },
			  { name="Slag Chip", count=1,
			    link="|Hitem:999991::::::::|h[Slag Chip]|h" } } },
		},
	} } }
	GatherLite.GetNodes = function(self) return {} end
''')
st = G.ImportGatherLite()
check('junk import still lands nodes', st.new >= 2)
cats = g.GoblinMindGather.itemCats
check('junk-only table taught no family',
      cats is None or 999990 not in cats)
check('proven table taught the unknown',
      cats is not None and cats[999991] == 'ore')

print('== mesh presence: crowd reads off heartbeats ==')
# peers heartbeat map+n+w; CrowdNear counts who stands within the
# spot's radius, TTL'd so gone peers stop counting
lua.execute('''
	GM.Gather.MeshPresenceIn({ "1419", "1500", "1500" }, "peer-near")
	GM.Gather.MeshPresenceIn({ "1419", "9000", "9000" }, "peer-far")
''')
check('near peer crowds the spot',
      G.CrowdNear(1419, 1520, 1520, 400) == 1)
check('wide radius catches both',
      G.CrowdNear(1419, 1520, 1520, 11000) == 2)
check('peer count', G.PeerCount() == 2)
# a same-coords peer on a foreign continent can't false-positive —
# MapCont on the SENDER's map proves the frame
lua.execute('''
	_OMC = GM.MapCont
	GM.MapCont = function(m) return m == 9999 and 1 or 0 end
	GM.Gather.MeshPresenceIn({ "9999", "1500", "1500" }, "peer-far-2")
''')
check('foreign-continent peer excluded',
      G.CrowdNear(1419, 1520, 1520, 400) == 1)
lua.execute('GM.MapCont = _OMC')
lua.execute('_NOW.t = _NOW.t + 400')
check('stale presence expires', G.PeerCount() == 0)

# the heartbeat itself: moved -> wire, still -> suppressed
lua.execute(r'''
	_SENT = {}
	_POS.map, _POS.n, _POS.w = 1419, 2000, 2000
	for i = 1, 4 do run_every() end
''')
sent = [r for b in lua.eval('_SENT').values() for r in b.recs.values()
        if b.kind == 'L']
check('presence heartbeat hit the wire', len(sent) >= 1
      and sent[0] == '1419;2000;2000')
lua.execute('_SENT = {}; for i = 1, 4 do run_every() end')
sent = [r for b in lua.eval('_SENT').values() for r in b.recs.values()
        if b.kind == 'L']
check('still position suppresses re-send', len(sent) == 0)
lua.execute('_POS.n, _POS.w = 2000, 2600; _SENT = {};'
            'for i = 1, 4 do run_every() end')
sent = [r for b in lua.eval('_SENT').values() for r in b.recs.values()
        if b.kind == 'L']
check('moving re-sends', len(sent) >= 1)

print('== worldmap: nav links ==')
# the client's own map-pin type — x,y ride 0..1 as 0..10000
caps = lua.eval('GM.Gather.NavLink(1434, 0.413, 0.622, "Sawtooth Camp")')
check('way capsule shape',
      caps == '|cffffff00|Hworldmap:1434:4130:6220'
              '|h[Sawtooth Camp]|h|r')
# labels can't break the capsule
caps = lua.eval('GM.Gather.NavLink(1, 0.1, 0.2, "a|b[c]")')
check('link-safe label',
      caps == '|cffffff00|Hworldmap:1:1000:2000|h[abc]|h|r')
# a worldmap click layers our NavTo on Blizzard's pin
lua.execute('_WP = nil; GM.Gather.LinkIn('
            '"worldmap:1434:4130:6220")')
wp = lua.eval('_WP')
check('worldmap link navigates', wp is not None
      and wp.map == 1434 and abs(wp.x - 0.413) < 0.001)
# LinkPos: stored x,y wins; n,w projects otherwise
m, x, y = lua.execute('''
	local m, x, y = GM.Gather.LinkPos(1419,
		{ x = 0.3, y = 0.4 })
	return m, x, y
''')
check('LinkPos stored coords', m == 1419 and x == 0.3 and y == 0.4)
lua.execute('''
	ChatEdit_InsertLink = function(s) _INS = s return true end
''')
check('share inserts into chat box',
      lua.eval('GM.Gather.ShareLink("x") == true')
      and lua.eval('_INS') == 'x')

print('== shared pins: link clicks land on your maps ==')
# every click funnels through PinAdd — create or merge
lua.execute('GoblinMindGather.pins = nil; '
            'GM.Gather.pinFlash = nil; '
            'GM.Gather.LinkIn("worldmap:1434:3500:7000")')
pins = lua.eval('GoblinMindGather.pins[1434]')
check('link click pins the spot',
      pins is not None and len(pins) == 1
      and abs(pins[1].x - 0.35) < 0.001)
# the flash marks the just-learned spot for the draw pulse
fl = lua.eval('GM.Gather.pinFlash')
check('pin flash set on click',
      fl is not None and fl.map == 1434
      and fl.n == pins[1].n and fl.w == pins[1].w)
# re-clicking the same spot merges — no duplicate pin
lua.execute('GM.Gather.LinkIn("worldmap:1434:3501:7001")')
pins = lua.eval('GoblinMindGather.pins[1434]')
check('same-spot click merges', len(pins) == 1)
# a far click creates a second pin on the same map
lua.execute('GM.Gather.LinkIn("worldmap:1434:9000:2000")')
pins = lua.eval('GoblinMindGather.pins[1434]')
check('far spot makes a new pin', len(pins) == 2)
# PinList flattens across maps for the surfaces' ctx
lua.execute('GM.Gather.PinAdd(1419, 0.5, 0.5, "link")')
check('PinList spans maps',
      lua.eval('#GM.Gather.PinList() == 3'))
# shift-click share on a mark emits the same capsule
lua.execute('_INS = nil')
lua.execute('''
	local p = GoblinMindGather.pins[1434][1]
	GM.Gather.ShareSpot(p.map, p, "spot")
''')
caps = lua.eval('_INS')
check('mark share emits capsule', caps is not None
      and '|Hworldmap:1434:' in caps)

print('== minimap radar: cached world clusters ==')
style = 'W.MapStyle = {' + wd.split('W.MapStyle = {', 1)[1].split(
    '-- shrink/expand a polygon', 1)[0]
lua.execute('local W = GM.Widgets\n' + style)
lua.execute(r'''
Minimap = CreateFrame("Frame", "Minimap")
Minimap:SetSize(180, 180)
function Minimap:IsVisible() return self:IsShown() end
function Minimap:GetFrameStrata() return "MEDIUM" end
function Minimap:GetFrameLevel() return 1 end
function Minimap:GetZoom() return self.zoom end
function Minimap:GetEffectiveScale() return 1 end
function Minimap:GetLeft() return 0 end
function Minimap:GetTop() return 180 end
function GetCursorPosition() return Minimap.cursorX, Minimap.cursorY end
function GetPlayerFacing() return _POS.facing end
function GetCVar(k)
	if k == "minimapZoom" then return tostring(Minimap.zoom) end
	if k == "rotateMinimap" then return "1" end
end
Minimap.zoom, _POS.facing = 0, 0
_POS.map, _POS.n, _POS.w = 99001, 960, 2000
GoblinMindGather.zones, GoblinMindGather.pins, GoblinMindGather.mm = {}, {}, {}
GM.Gather.pinFlash = nil

function Radar(src)
	load(src, "@GatherMinimap.lua")("GoblinMind", GM)
	local tick = _FRAMES[#_FRAMES]._scripts.OnUpdate
	return function() tick(nil, 0.12) end, Minimap._scripts.OnMouseDown
end

function RadarTrace(tick, click)
	local paint, draw = GM.MapMgr.Paint, GM.MapMgr.Draw.cluster
	local share = GM.Gather.ShareSpot
	local trace, ids, alpha, picked = {}, {}
	GM.Gather.ShareSpot = function(_, nd) picked = nd.name end
	GM.MapMgr.Paint = function(view, ...)
		local icon = view.L.icon
		view.L.icon = function(self, x, y, sz, fid, r, g, b, a)
			alpha = alpha or a
			trace[#trace + 1] = ("icon:%.12g:%.12g:%.12g:%s:%.12g")
				:format(x, y, sz, tostring(fid), a)
			icon(self, x, y, sz, fid, r, g, b, a)
		end
		paint(view, ...)
		view.L.icon = icon
		for _, h in ipairs(view._hits) do
			Minimap.cursorX, Minimap.cursorY = h.x, 180 - h.y
			click(Minimap, "RightButton")
			trace[#trace + 1] = ("hit:%.12g:%.12g:%s"):format(h.x, h.y, picked)
		end
	end
	GM.MapMgr.Draw.cluster = function(view, c, st)
		local names = {}
		for i, nd in ipairs(c.nodes) do names[i] = nd.name end
		ids[#ids + 1] = table.concat(names, "+")
		draw(view, c, st)
	end
	tick()
	GM.MapMgr.Paint, GM.MapMgr.Draw.cluster = paint, draw
	GM.Gather.ShareSpot = share
	return table.concat(ids, ","), table.concat(trace, "\n"), alpha
end

local cluster = GM.GatherMap.Cluster
RadarMerges = 0
GM.GatherMap.Cluster = function(...)
	RadarMerges = RadarMerges + 1
	return cluster(...)
end
function UncountRadarMerges() GM.GatherMap.Cluster = cluster end

RadarNodes = GM.Gather.NodeList(_POS.map)
RadarNodes[1] = { kind = "herb", name = "a", n = 1010, w = 2005 }
RadarNodes[2] = { kind = "herb", name = "b", n = 1020, w = 2005 }
RadarNodes[3] = { kind = "ore", name = "c", n = 1100, w = 2005 }
RadarNodes[4] = { kind = "ore", name = "d", n = 1550, w = 2005 }
RadarNodes[5] = { kind = "herb", name = "e", x = 0.99, y = 0.99 }
''')
radar_path = Path('addons/GoblinMind/Gather/GatherMinimap.lua')
radar_src = addon_source('Gather/GatherMinimap')
radar_tick, radar_click = g.Radar(radar_src)
fresh_tick, fresh_click = g.Radar(radar_src)


def radar_check(label, change, merges, members):
    lua.execute(change)
    start = g.RadarMerges
    actual = g.RadarTrace(radar_tick, radar_click)
    check(f'{label}: expected world merge count', g.RadarMerges - start == merges)
    lua.execute('GM.GatherMinimap.SetAlphaNode(0)')
    fresh_tick()  # Evict the reference instance's clusters with an empty input.
    lua.execute('GM.GatherMinimap.SetAlphaNode(1)')
    expected = g.RadarTrace(fresh_tick, fresh_click)
    check(f'{label}: same membership and painted hits as full rebuild',
          actual == expected and actual[0] == members
          and actual[1].count('hit:') == len(members.split(',')) * bool(members))
    return actual


start = radar_check('initial', '', 1, 'a+b,c')
moved = radar_check('move into range', '_POS.n = 1200', 0, 'a+b,c,d')
check('movement updates hit coordinates', moved[1] != start[1])
rotated = radar_check('rotate', '_POS.facing = 1.2', 0, 'a+b,c,d')
check('rotation updates hit coordinates', rotated[1] != moved[1])
radar_check('zoom and cull', 'Minimap.zoom = 4', 0, 'a+b,c')
radar_check('filter ore', 'GM.GatherMinimap.Set("ore", false)', 1, 'a+b')
radar_check('edit world coordinate in place', 'RadarNodes[2].n = 1120', 1, 'a,b')
radar_check('replace record at same count',
            'RadarNodes[2] = {kind="herb", name="f", n=1020, w=2005}', 1, 'a+f')
radar_check('edit map-only coordinates in place',
            'RadarNodes[5].x, RadarNodes[5].y = 0.795, 0.995', 1, 'a+f,e')
down = radar_check('deplete', 'RadarNodes[1].last = time(); RadarNodes[2].last = time()',
                   0, 'a+f,e')
up = radar_check('respawn', '_NOW.t = _NOW.t + 86400', 0, 'a+f,e')
check('depletion alpha changes without rebuilding', 0 < down[2] < up[2])
radar_check('map switch: empty', '_POS.map = 99002', 1, '')
radar_check('map switch: return', '_POS.map = 99001', 1, 'a+f,e')
radar_check('map projection unavailable',
            'RadarNodes[5].x = 0.796; WorldPosForRadar = GM.WorldPos; GM.WorldPos = function() end',
            1, 'a+f')
radar_check('map projection still unavailable', '', 0, 'a+f')
radar_check('map projection recovers', 'GM.WorldPos = WorldPosForRadar', 1, 'a+f,e')
g.UncountRadarMerges()

if args.benchmark:
    baseline = subprocess.check_output(
        ['git', 'show', f'{args.benchmark}:{radar_path.as_posix()}']
    ).decode('utf-8')
    before, _ = g.Radar(baseline)
    after, _ = g.Radar(radar_src)
    bench = lua.eval(r'''function(tick, ticks)
        for i = 1, ticks do
            _POS.n, _POS.w, _POS.facing = 1000 + i * 3, 2000 + i * 2, i / 30
            tick()
        end
    end''')
    print(f'== radar benchmark: {lua.lua_implementation}, median of 5 x 80 visible ticks ==')
    print('| Nodes | Before (ms) | After (ms) | Before (ms/tick) | After (ms/tick) |')
    print('| ---: | ---: | ---: | ---: | ---: |')
    for count in (50, 5000):
        lua.execute(r'''
            local count = ...
            wipe(RadarNodes)
            GoblinMindGather.mm = {}
            _POS.map, Minimap.zoom = 99001, 0
            for i = 1, count do
                RadarNodes[i] = {
                    kind = i % 2 == 0 and "herb" or "ore",
                    n = 250 + (i * 131 % 3000),
                    w = 1250 + (i * 197 % 3000),
                }
            end
        ''', count)
        samples = {before: [], after: []}
        for tick in samples:
            bench(tick, 80)  # Warm geometry, pools and LuaJIT traces.
        for sample in range(5):
            for tick in ((before, after) if sample % 2 == 0 else (after, before)):
                lua.execute('collectgarbage("collect")')
                t0 = perf_counter()
                bench(tick, 80)
                samples[tick].append((perf_counter() - t0) * 1000)
        old, new = median(samples[before]), median(samples[after])
        print(f'| {count} | {old:.2f} | {new:.2f} | {old / 80:.3f} | {new / 80:.3f} |')

print('== roll-pending loot: one ledger path, counts once ==')
lua.execute(r'''
	GM.Ledger = { Record = function(k, e)
		_LOOTREC[#_LOOTREC + 1] = { k = k, id = e.itemID,
			q = e.qty }
	end }
	_LOOTREC = {}
	SetLoot({
		{ name = "Crate", qty = 1, locked = true,
		  link = "|Hitem:9999::::::::|h[Waylaid Crate]|h" },
		{ name = "Eye", qty = 1,
		  link = "|Hitem:730::::::::|h[Murloc Eye]|h" },
	})
''')
# Only the common item is received while the crate roll is pending.
crate = '|cffffffff|Hitem:9999::::::::|h[Waylaid Crate]|h|r'
eye = '|Hitem:730::::::::|h[Murloc Eye]|h'
ev('LOOT_OPENED')
ev('CHAT_MSG_LOOT', loot_self % eye)
recs = lua.eval('_LOOTREC')
check('locked slot parks at open', len(recs) == 1
      and recs[1].id == 730)
# The same window re-fires after the half-second window dedup limit.
lua.execute('_NOW.t = _NOW.t + 2')
ev('LOOT_READY')
ev('CHAT_MSG_LOOT', 'Party-Member receives loot: ' + crate + '.')
check('re-fire and another player receipt add nothing', len(recs) == 1)
# The roll resolves and the crate receipt arrives.
lua.execute(r'''
	_NOW.t = _NOW.t + 5
	SetLoot({
		{ name = "Crate", qty = 1,
		  link = "|Hitem:9999::::::::|h[Waylaid Crate]|h" },
		{ name = "Eye", qty = 1,
		  link = "|Hitem:730::::::::|h[Murloc Eye]|h" },
	})
''')
ev('LOOT_READY')
ev('CHAT_MSG_LOOT', loot_self % crate)
recs = lua.eval('_LOOTREC')
check('resolve records the parked item once', len(recs) == 2
      and recs[2].id == 9999 and recs[2].q == 1)
# and nothing else doubled
eyes = [recs[i] for i in range(1, len(recs) + 1)
        if recs[i].id == 730]
check('unparked items not double-counted', len(eyes) == 1)
# a FRESH corpse dropping the identical pair is a new window —
# no live park, records normally
lua.execute('_NOW.t = _NOW.t + 10')
ev('LOOT_OPENED')
ev('CHAT_MSG_LOOT', loot_self % crate)
ev('CHAT_MSG_LOOT', loot_self % eye)
recs = lua.eval('_LOOTREC')
check('identical new corpse still counts', len(recs) == 4)

print('== pending loot roll followed by an identical corpse ==')
eye = '|Hitem:731::::::::|h[Second Eye]|h'
lua.execute(r'''
	_NOW.t = _NOW.t + 10
	_LOOTREC = {}
	SetLoot({
		{ name = "Crate", qty = 1, locked = true,
		  link = "|Hitem:9998::::::::|h[Second Crate]|h" },
		{ name = "Eye", qty = 2,
		  link = "|Hitem:731::::::::|h[Second Eye]|h" },
	})
''')
ev('LOOT_OPENED')
ev('CHAT_MSG_LOOT', f'You receive loot: (2) {eye}.')
ev('LOOT_CLOSED')
# The first roll is still pending when a second corpse opens
# with the same items, first slot and slot count.
lua.execute('_NOW.t = _NOW.t + 5')
ev('LOOT_OPENED')
ev('CHAT_MSG_LOOT', f'You receive loot: (2) {eye}.')
recs = lua.eval('_LOOTREC')
eye_qty = sum(recs[i].q for i in range(1, len(recs) + 1)
              if recs[i].id == 731)
check(f'later corpse receipt: expected 4 eyes total, got {eye_qty}', eye_qty == 4)

lua.execute('_LOOTREC = {}')
ev('CHAT_MSG_LOOT', loot_self % '|cnIQ2:|Hitem:1234h[Compact Link]|h|r')
recs = lua.eval('_LOOTREC')
check(f'compact loot link: expected one receipt, got {len(recs)}',
      len(recs) == 1 and recs[1].id == 1234 and recs[1].q == 1)

lua.execute(r'''
	_NOW.t = _NOW.t + 10
	_LOOTREC = {}
	_PREV_C_ITEM = C_Item
	C_Item = {
		GetItemInfoInstant = function(id)
			if id == 2794 then return id, "Quest", "", "", 1, 12 end
		end,
		GetItemInfo = function(id)
			if id == 2795 then
				return "Book", nil, 1, 1, 1, "Quest", "", 1, "", 1, 0, 12
			end
		end,
	}
	SetLoot({
		{ name = "Book", qty = 1, isQuest = true,
		  link = "|Hitem:2794|h[Book]|h" },
		{ name = "Book", qty = 1, isQuest = true,
		  link = "|Hitem:2795|h[Book]|h" },
	})
''')
ev('LOOT_OPENED')
ev('CHAT_MSG_LOOT', loot_self % '|Hitem:2794|h[Book]|h')
ev('LOOT_CLOSED')
ev('CHAT_MSG_LOOT', loot_self % '|Hitem:2795|h[Book]|h')
recs = lua.eval('_LOOTREC')
check(f'quest loot: expected no ledger receipts, got {len(recs)}',
      len(recs) == 0)
lua.execute('C_Item, _PREV_C_ITEM = _PREV_C_ITEM, nil')

print('== import seed: foreign co-loot stays out ==')
lua.execute(r'''
	-- the apple's item class proves it isn't node loot
	local _GII = GetItemInfo
	GetItemInfo = function(id)
		if id == 4536 then
			return "Shiny Red Apple",
				"|Hitem:4536::::::::|h[Apple]|h",
				0, 1, 1, "Consumable", "Food & Drink"
		end
		return _GII and _GII(id)
	end
	GoblinMindGather.yields = {}
	GatherLiteSettings = { global = { nodes = {
		mining = {
			{ type="mining", mapID=1419, posX=0.22, posY=0.22,
			  object=1731,
			  loot={ { name="Copper Ore", count=2,
			    link="|Hitem:2770::::::::|h[Copper Ore]|h" },
			  { name="Apple", count=1,
			    link="|Hitem:4536::::::::|h[Apple]|h" } } },
		},
	} } }
''')
st = G.ImportGatherLite()
y = g.GoblinMindGather.yields['Copper Vein']
check('family item seeded', y is not None
      and y['items'][2770] == 2)
check('apple kept out of the yield', y['items'][4536] is None)
cats = g.GoblinMindGather.itemCats
check('apple not taught as ore', cats is None or 4536 not in cats)

# the heal purges already-poisoned yields — apple + cloth are
# foreign to an ore yield; hunt yields keep their co-loot
lua.execute(r'''
	-- registry lookup for named yields (Gathering.lua NODES)
	GM.Gathering.nodes = { ["Copper Vein"] = { { id = 2770 } } }
	GoblinMindGather.yields = {
		["Copper Vein"] = { cnt = 3,
			items = { [2770] = 6, [4536] = 1, [2589] = 1 } },
		["hunt:Murloc"] = { cnt = 5, items = { [4536] = 3 } },
	}
	GM.Gather.HealYields()
''')
yv = lua.eval('GoblinMindGather.yields["Copper Vein"].items')
check('heal dropped the apple', yv[4536] is None)
check('heal dropped foreign family', yv[2589] is None)
check('heal kept the ore', yv[2770] == 6)
hv = lua.eval('GoblinMindGather.yields["hunt:Murloc"].items')
check('hunt yields untouched', hv[4536] == 3)

print('== radar view: reach-cull draws reaching blobs, rim-pins far ==')
lua.execute(r'''
	GM.Gather.pinFlash = nil
	local R = {
		id = "radar-test",
		feats = { click = true, rim = true },
		fit = setmetatable({}, { __mode = "k" }),
		hw = 60, hh = 60,
		drawn = {}, clicks = {},
	}
	_RADAR = R
	R.L = {
		icon = function(_, x, y, sz, tex)
			R.drawn[#R.drawn + 1] = { k = "icon", x = x,
				y = y, sz = sz, tex = tex }
		end,
		blob = function(_, poly, cx, cy)
			R.drawn[#R.drawn + 1] = { k = "blob",
				cx = cx, cy = cy }
		end,
		disc = function(_, x, y)
			R.drawn[#R.drawn + 1] = { k = "disc", x = x, y = y }
		end,
		hot = function() end,
	}
	function R:proj(rec) return rec._px, rec._py end
	function R:ptsRel(zn)
		local pts = {}
		for _, pk in ipairs(zn.pockets or {}) do
			if pk._px then
				pts[#pts + 1] = { x = pk._px - zn._px,
					y = pk._py - zn._py }
			end
		end
		return pts
	end
	function R:rPx(yd) return yd end
	function R:cull(x, y, slack)
		local dx, dy = x - self.hw, y - self.hh
		return dx * dx + dy * dy
			> (self.hw * 0.9 + (slack or 0)) ^ 2
	end
	function R:rim(x, y)
		local dx, dy = x - self.hw, y - self.hh
		local d2 = dx * dx + dy * dy
		local lim = self.hw * 0.9
		if d2 <= lim * lim then return x, y end
		local s = lim * 0.96 / math.sqrt(d2)
		return self.hw + dx * s, self.hh + dy * s, true
	end
	function R:fade() return 1 end
	function R:Click(x, y, fn)
		self.clicks[#self.clicks + 1] =
			{ x = x, y = y, fn = fn }
	end
	function R:clusters() return {} end
	function R:iconSz() return 10 end

	-- zIn: anchor inside the disc — normal blob
	-- zReach: anchor past the rim but pockets reaching in —
	--   reach-slack (not DispR's 220 cap) keeps the blob
	-- zFar: anchor + extent both beyond reach — rim-pin
	local zIn = { _px = 60, _py = 60, name = "In",
		map = 1419, kills = 5, r = 60, kind = "hunt",
		pockets = { { _px = 80, _py = 60 },
			{ _px = 40, _py = 60 }, { _px = 60, _py = 80 } } }
	local zReach = { _px = 140, _py = 60, name = "Reach",
		map = 1419, kills = 5, r = 60, kind = "hunt",
		pockets = { { _px = 110, _py = 40 },
			{ _px = 110, _py = 80 }, { _px = 150, _py = 40 },
			{ _px = 150, _py = 80 } } }
	local zFar = { _px = 500, _py = 60, name = "Far",
		map = 1419, kills = 5, r = 60, kind = "hunt",
		pockets = { { _px = 480, _py = 60 },
			{ _px = 500, _py = 80 }, { _px = 520, _py = 60 } } }
	GM.MapMgr.Paint(R, {
		mapID = 1419,
		zones = { zIn, zReach, zFar },
		nodes = {},
		zoneSt = function(zn) return {
			col = { 0.9, 0.7, 0.2 }, iconID = 2772,
			iconSz = 12, iconA = 1, fillA = 0.2,
			ringA = 0.9, ringPx = 3, mapID = 1419,
			tip = false,
		} end,
		oa = { z = 1, n = 1, i = 1 },
	})
''')
rd = list(lua.table_from(lua.eval('_RADAR.drawn')).values())
blobs = [e for e in rd if e['k'] == 'blob']
check('in-range camp draws blob', any(
	abs(e['cx'] - 60) < 2 for e in blobs))
check('off-rim camp with reaching pockets still draws',
	any(e['cx'] > 54 for e in blobs))
icons = [e for e in rd if e['k'] == 'icon']
check('far camp rim-pins its icon',
	any(e['x'] > 105 and e['sz'] < 12 for e in icons))
check('far camp never drew a blob', not any(
	e['cx'] > 300 for e in blobs))
cks = list(lua.table_from(lua.eval('_RADAR.clicks')).values())
check('rim-pinned camp still shares', len(cks) >= 1
	and any(abs(c['x'] - i['x']) < 1 and c['fn'] is not None
		for c in cks for i in icons if i['sz'] < 12))

print('== tradeskill registry: kind fold preserves the contract ==')
kinds = list(lua.table_from(g.GM.Gather.KINDS).values())
check('KINDS order unchanged', kinds == [
      'herb', 'mine', 'fish', 'skin', 'hunt',
      'cloth', 'cook', 'chest'])
check('kind defs carry skill backrefs',
      g.GM.Gather.KindDefs.mine.skill == 'mining'
      and g.GM.Gather.KindDefs.herb.skill == 'herbalism'
      and g.GM.Gather.KindDefs.hunt.skill == 'hunt')
check('skillId marks the real-skill boundary',
      g.GM.Trade.Skills.mining.skillId == 186
      and g.GM.Trade.Skills.herbalism.skillId == 182
      and g.GM.Trade.Skills.hunt.skillId is None
      and g.GM.Trade.Skills.chest.skillId is None)
check('ByName resolves like charProfs normalization',
      g.GM.Trade.SkillForName('Mining').id == 'mining'
      and g.GM.Trade.SkillForName('alchemy').id == 'alchemy')
check('SkillForKind routes gather kinds to skills',
      g.GM.Trade.SkillForKind('mine').id == 'mining'
      and g.GM.Trade.SkillForKind('fish').id == 'fishing'
      and g.GM.Trade.SkillForKind('bogus') is None)
check('SkillForLine hits craft and skill ids',
      g.GM.Trade.SkillForLine(164).id == 'blacksmithing'
      and g.GM.Trade.SkillForLine(356).id == 'fishing')
check('Bands nil-safe before the emit lands',
      g.GM.Trade.Bands(2657) is None)
check('pseudo-cook kind does not collide with cooking skill',
      g.GM.Trade.Skills.cooking.skillId == 185
      and g.GM.Trade.SkillForKind('cook').id == 'cook')

print('== tradeskill registry: SyncProfs fills craft facet + charProfs ==')
lua.execute(r'''
	_PROFS = {
		{ "Blacksmithing", nil, 180, 300, nil, nil, 164 },
		{ "Mining",        nil, 75,  150, nil, nil, 186 },
		{ "Fishing",       nil, 120, 150, nil, nil, 356 },
	}
	GetProfessions = function() return 1, 2, 3 end
	-- explicit range — a nil at slot 2 short-circuits #t and
	-- silently drops the line return
	GetProfessionInfo = function(i)
		return (table.unpack or unpack)(_PROFS[i], 1, 7)
	end
	GM.OwnName = function() return "Zyggo-Magmadar" end
	GM.FirstName = function(n)
		n = n:match("^([^%-]+)") or n
		return (n:match("^(%S+)")) or n
	end
	GM.Trade.SyncProfs()
''')
bs = g.GM.Trade.Skills.blacksmithing.craft
check('craft facet fills known/lvl/max',
      bs.known is True and bs.lvl == 180 and bs.max == 300)
check('gather-facet skill with a window fills too',
      g.GM.Trade.Skills.mining.craft.known is True
      and g.GM.Trade.Skills.mining.craft.lvl == 75)
check('gather-only skill records the client line sighting',
      g.GM.Trade.Skills.fishing.craft is None
      and g.GM.Trade.Skills.fishing.lineSeen == 356
      and g.GM.Trade.Skills.fishing.lvlSeen == 120)
check('MyProfs returns the raw-name set',
      g.GM.Trade.MyProfs()['Blacksmithing'] is True
      and g.GM.Trade.MyProfs()['Fishing'] is True)
check('ProfLevels keyed by display name',
      g.GM.Trade.ProfLevels()['Mining'].lvl == 75)
cp = g.GM.db.charProfs
check('charProfs keeps the lower-name shape',
      cp['zyggo']['blacksmithing'] is True
      and cp['zyggo']['mining'] is True
      and cp['zyggo']['Blacksmithing'] is None)

lua.execute(r'''
	-- second sync with a dropped profession: craft.known clears
	GetProfessions = function() return 1, 3 end
	GM.Trade.SyncProfs()
''')
check('resync clears a dropped profession',
      g.GM.Trade.Skills.mining.craft.known is None
      and g.GM.Trade.Skills.blacksmithing.craft.known is True)

print('== skillBands: emit-fed bands reach T.Bands ==')
lua.execute(r'''
	GoblinMindDB = {
		skillBands = {
			[2657] = { skill = 186, req = 1, min = 25, max = 70, auto = true },
			[2331] = { skill = 171, req = 30, min = 65, max = 105, auto = false },
		},
	}
''')
b = g.GM.Trade.Bands(2657)
check('T.Bands reads the emit table',
      b is not None and b.skill == 186 and b['min'] == 25 and b.max == 70)
check('auto flag survives the emit shape',
      g.GM.Trade.Bands(2657).auto is True
      and g.GM.Trade.Bands(2331).auto is False)
check('unbanded spell stays nil', g.GM.Trade.Bands(99999) is None)

print('== LevelPlan: band math + solver scenarios ==')
lua.execute(r'''
	_BAND = { skill = 164, req = 1, min = 25, max = 70 }
''')
pc = g.GM.Trade.PlanChance
check('orange 100% below yellow', pc(g._BAND, 1) == 1.0 and pc(g._BAND, 24) == 1.0)
check('yellow 75% at min edge', pc(g._BAND, 25) == 0.75 and pc(g._BAND, 46) == 0.75)
check('green 25% at midpoint edge', pc(g._BAND, 47) == 0.25 and pc(g._BAND, 69) == 0.25)
check('gray 0% at max edge', pc(g._BAND, 70) == 0 and pc(g._BAND, 100) == 0)

lua.execute(r'''
	local RealItemEntry = GM.ItemEntry
	function SetPlanFixture(cfg)
		GoblinMindCrafting = { recipes = cfg.recipes }
		GoblinMindDB = {
			skillBands = cfg.bands or {},
			recipeSources = cfg.sources or {},
		}
		local prices = cfg.prices or {}
		local vels = cfg.vels or {}
		GM.Price = function(key, id)
			if key == "dbmarket" then return prices[id] end
			if key == "dbregionsalerate" then return vels[id] end
		end
		local velns = cfg.velns
		GM.ItemEntry = velns and function(id)
			return { veln = velns[id] }
		end or RealItemEntry
		GM.VendorSellPrice = function(id)
			return cfg.vendor and cfg.vendor[id] or nil
		end
		if GM.Drops then GM.Drops.FarmCost = function() return nil end end
		GM.Crafting = cfg.owned and {
			Available = function(id) return cfg.owned[id] or 0 end,
		} or nil
	end
	STOCK_RECIPES = {
		[1001] = { name = "Copper Bracers", itemID = 2001,
			prof = "Blacksmithing", numMade = 1,
			mats = { { id = 3001, qty = 2 } } },
		[1002] = { name = "Copper Sword", itemID = 2002,
			prof = "Blacksmithing", numMade = 1,
			mats = { { id = 3001, qty = 3 } } },
		[1005] = { name = "Mystery Widget", itemID = 2005,
			prof = "Blacksmithing", numMade = 1,
			mats = { { id = 3001, qty = 1 } } },
		[1006] = { name = "Silver Sword", itemID = 2006,
			prof = "Blacksmithing", numMade = 1, unlearned = true,
			srcTxt = "any trainer",
			mats = { { id = 3002, qty = 2 } } },
	}
	STOCK_BANDS = {
		[1001] = { skill = 164, req = 1, min = 25, max = 70 },
		[1002] = { skill = 164, req = 1, min = 25, max = 70 },
		[1005] = { skill = 164, req = 1, min = 25, max = 70 },
		[1006] = { skill = 164, req = 1, min = 25, max = 70 },
	}
''')

lua.execute(r'''
	SetPlanFixture({
		recipes = STOCK_RECIPES, bands = STOCK_BANDS,
		prices = { [2001] = 150, [2002] = 400, [3001] = 100 },
	})
	_PLAN = GM.Trade.LevelPlan("blacksmithing", 1, 5)
''')
p = g._PLAN
check('profitable recipe chosen over cheaper-loss',
      p.steps[1].recipeID == 1002)
check('consecutive levels merge into one step',
      len(p.steps) == 1 and p.steps[1].qty == 4
      and p.steps[1].skillups == 4)
check('totals exact: rev 4x380, cost 4x300',
      p.totals.revenue == 1520 and p.totals.cost == 1200
      and p.totals.profit == 320)
check('no honest flag on a profitable plan', p.honest is None)
check('model flag records the chance model',
      p._model == 'vmangos-stepped')
check('walk reached the target', p.reached == 5)

lua.execute(r'''
	SetPlanFixture({
		recipes = STOCK_RECIPES, bands = STOCK_BANDS,
		prices = { [2001] = 150, [2002] = 400, [3001] = 100 },
		vels = { [2002] = 0.5 },
	})
	_PLAN2 = GM.Trade.LevelPlan("blacksmithing", 1, 5)
''')
p2 = g._PLAN2
check('velocity cap flips the marginal level to the loss recipe',
      len(p2.steps) == 2 and p2.steps[1].recipeID == 1002
      and p2.steps[1].qty == 3 and p2.steps[2].recipeID == 1001)

lua.execute(r'''
	local rec = {
		[1002] = STOCK_RECIPES[1002],
		[1008] = { name = "Rare Pet Carrier", itemID = 2008,
			prof = "Blacksmithing", numMade = 1,
			mats = { { id = 3001, qty = 3 } } },
	}
	local bands = {
		[1002] = STOCK_BANDS[1002],
		[1008] = { skill = 164, req = 1, min = 25, max = 70 },
	}
	local function Plan(velns)
		SetPlanFixture({
			recipes = rec, bands = bands,
			prices = { [2002] = 400, [2008] = 600, [3001] = 100 },
			vels = { [2008] = 234 },
			velns = velns,
		})
		return GM.Trade.LevelPlan("blacksmithing", 1, 5)
	end
	_THIN = Plan({ [2008] = 1 })
	_DEEP = Plan({ [2008] = 40 })
	_NOCOUNT = Plan(nil)
''')
thin, deep, nocount = g._THIN, g._DEEP, g._NOCOUNT
check('one-event 234/day pet no longer dominates the plan',
      len(thin.steps) == 2 and thin.steps[1].recipeID == 1008
      and thin.steps[1].qty == 1 and thin.steps[2].recipeID == 1002
      and thin.steps[2].qty == 3)
check('40-event velocity keeps the pet for every level',
      len(deep.steps) == 1 and deep.steps[1].recipeID == 1008
      and deep.steps[1].qty == 4)
check('velocity with no event count is unchanged',
      len(nocount.steps) == 1 and nocount.steps[1].recipeID == 1008
      and nocount.steps[1].qty == 4)

lua.execute(r'''
	SetPlanFixture({ vels = { [2008] = 234 }, velns = { [2008] = 1 } })
	_THINV = { GM.Trade.PlanVelocity(2008, 5) }
	SetPlanFixture({ vels = { [2008] = 234 }, velns = { [2008] = 40 } })
	_DEEPV = { GM.Trade.PlanVelocity(2008, 5) }
''')
check('thin-sample velocity caps to the event rate',
      abs(g._THINV[1] - 1 / 7) < 1e-9 and g._THINV[2] is True)
check('confident velocity passes through untouched',
      g._DEEPV[1] == 234 and g._DEEPV[2] is False)

lua.execute(r'''
	local rec = {
		[1003] = { name = "Cyclic A", itemID = 2003, prof = "Blacksmithing",
			numMade = 1, mats = { { id = 2004, qty = 1 } } },
		[1004] = { name = "Cyclic B", itemID = 2004, prof = "Blacksmithing",
			numMade = 1, mats = { { id = 2003, qty = 1 } } },
		[1007] = { name = "Cycle Consumer", itemID = 2007, prof = "Blacksmithing",
			numMade = 1, mats = { { id = 2003, qty = 1 } } },
	}
	SetPlanFixture({
		recipes = rec,
		bands = {
			[1003] = { skill = 164, req = 1, min = 25, max = 70 },
			[1004] = { skill = 164, req = 1, min = 25, max = 70 },
			[1007] = { skill = 164, req = 1, min = 25, max = 70 },
		},
		prices = { [2003] = 50, [2004] = 60, [2007] = 1000 },
	})
	_PLAN3 = GM.Trade.LevelPlan("blacksmithing", 1, 3)
''')
p3 = g._PLAN3
check('cycle-guarded mat chain terminates and plans',
      p3 is not None and p3.totals.crafts > 0)
check('cyclic consumer wins with AH-leg mat pricing',
      p3.steps[1].recipeID == 1007)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [1001] = STOCK_RECIPES[1001] },
		bands = { [1001] = STOCK_BANDS[1001] },
		prices = { [2001] = 150, [3001] = 100 },
	})
	_PLAN4 = GM.Trade.LevelPlan("blacksmithing", 1, 3)
''')
check('honest negative when no path profits',
      g._PLAN4.honest == 'no profitable path'
      and g._PLAN4.totals.profit < 0)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [1005] = STOCK_RECIPES[1005] },
		bands = { [1005] = STOCK_BANDS[1005] },
		prices = { [3001] = 100 },
	})
	_PLAN5 = GM.Trade.LevelPlan("blacksmithing", 1, 3)
''')
check('unpriced lane labels instead of fabricating revenue',
      g._PLAN5.steps[1].note == 'unpriced — cheapest known level'
      and g._PLAN5.totals.revenue == 0)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [1006] = STOCK_RECIPES[1006] },
		bands = { [1006] = STOCK_BANDS[1006] },
		sources = { [1006] = { { kind = "trainer", cost = 200 } } },
		prices = { [2006] = 500, [3002] = 50 },
	})
	_PLAN6 = GM.Trade.LevelPlan("blacksmithing", 1, 3)
''')
p6 = g._PLAN6
check('unlearned recipe enters the learn list with cost',
      len(p6.learn) == 1 and p6.learn[1].recipeID == 1006
      and p6.learn[1].cost == 200)
check('trainer cost folds into totals once',
      p6.totals.cost == 2 * 100 + 200)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [1002] = STOCK_RECIPES[1002] },
		bands = { [1002] = STOCK_BANDS[1002] },
		prices = { [2002] = 400, [3001] = 100 },
		owned = { [3001] = 6 },
	})
	_PLAN7 = GM.Trade.LevelPlan("blacksmithing", 1, 3)
	_PLAN8 = GM.Trade.LevelPlan("blacksmithing", 1, 4)
''')
check('owned mats make covered crafts free',
      g._PLAN7.totals.cost == 0 and g._PLAN7.totals.profit == g._PLAN7.totals.revenue)
check('coverage does not double-count past stock',
      g._PLAN8.totals.cost == 300)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [1002] = STOCK_RECIPES[1002] },
		bands = { [1002] = { skill = 164, req = 1, min = 25, max = 65 } },
		prices = { [2002] = 400, [3001] = 100 },
	})
	_PLAN9 = GM.Trade.LevelPlan("blacksmithing", 60, 70)
''')
p9 = g._PLAN9
check('gray-out stops the walk honestly',
      p9.reached == 65 and p9.honest == 'no craftable recipe at skill 65')
check('green-band levels cost 4 crafts each (5 levels merge to 20)',
      p9.steps[1].qty == 20 and p9.steps[1].skillups == 5)

lua.execute(r'''
	_BAD1, _BAD1E = GM.Trade.LevelPlan("blacksmithing", 5, 5)
	_BAD2, _BAD2E = GM.Trade.LevelPlan("hunt", 1, 5)
''')
check('inverted range rejected', g._BAD1 is None)
check('pseudo-skill rejected as non-crafting', g._BAD2 is None)

lua.execute(r'''
	SetPlanFixture({
		recipes = { [3275] = { itemID = 1251, prof = "First Aid",
			mats = { { id = 2589, qty = 1 } } } },
		bands = { [3275] = { skill = 129, req = 1, min = 30, max = 60 } },
		prices = { [1251] = 50, [2589] = 5 },
	})
	_FA_PLAN = GM.Trade.LevelPlan("firstaid", 1, 5)
''')
check('First Aid display name resolves to the bandage leveling skill',
      g._FA_PLAN.reached == 5 and g._FA_PLAN.steps[1].recipeID == 3275)

print('== LevelPlan queue hand-off (P5) ==')
lua.execute("""
	_QADD = {}
	GM.Crafting = GM.Crafting or {}
	GM.Crafting.QueueSet = function(id, n)
		_QADD[#_QADD + 1] = { id = id, n = n }
	end
	_QP_RES, _QP_ERR = GM.Trade.QueuePlan({
		steps = {
			{ recipeID = 2657, name = "Smelt Copper", qty = 4 },
			{ recipeID = 2658, name = "Smelt Silver", qty = 3,
				unlearned = true },
		},
		mats = {
			{ itemID = 2840, qty = 10, have = 4, src = "farm",
				price = 100 },
			{ itemID = 3575, qty = 6, have = 9, src = "farm",
				price = 100 },
			{ itemID = 2592, qty = 5, have = 0, src = "ah",
				price = 50 },
		},
	})
""")
check('hand-off returns a summary', g._QP_RES is not None)
if g._QP_RES is not None:
    check('learned step queued', g._QP_RES.queued == 1)
    check('unlearned step skipped not queued', g._QP_RES.skipped == 1)
    qa = g._QADD
    check('queue write well-formed',
          len(qa) == 1 and qa[1].id == 2657 and qa[1].n == 4)
    farm = g._QP_RES.farm
    check('farm shortfall minus ownership',
          len(farm) == 1 and farm[1].itemID == 2840 and farm[1].qty == 6)
lua.execute("GM.Crafting.QueueSet = nil")
lua.execute("""
	_QP_NIL, _QP_NILERR = GM.Trade.QueuePlan({
		steps = { { recipeID = 1, qty = 1 } } })
""")
check('no crafting queue = honest error not crash',
      g._QP_NIL is None and g._QP_NILERR is not None)
print('== fishing pools: static spawn import ==')
lua.execute("""
	GoblinMindDB = { fishPools = {
		{ name = \"Oily Blackmouth School\", c = 0,
			n = 1000, w = 2000, rs = 180 },
	} }
	GM.Gathering.LearnCat(6358, \"fish\")
	_POS.map, _POS.c = 1419, 0
	_POS.n, _POS.w = 1010, 2005
	SetLoot({ { name = \"Oily Blackmouth\", qty = 1,
		link = \"|Hitem:6358::::::::|h[Oily Blackmouth]|h\" } })
""")
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c1', 7731)
ev('LOOT_OPENED')
found = None
nd_list = g.GoblinMindGather.nodes[1419]
for i in range(1, len(nd_list) + 1):
    nd = nd_list[i]
    if nd.name == 'Oily Blackmouth School':
        found = nd
check('catch near a pool mints a NAMED fish node', found is not None)
if found is not None:
    check('node sits at the POOL position not the player spot',
          abs(found.n - 1000) < 0.5 and abs(found.w - 2000) < 0.5)
    check('pool flag marks static-spawn provenance', found.pool is True)

lua.execute("""
	_NOW.t = _NOW.t + 30
	_POS.n, _POS.w = 5000, 5000
	SetLoot({ { name = \"Oily Blackmouth\", qty = 1,
		link = \"|Hitem:6358::::::::|h[Oily Blackmouth]|h\" } })
	_ZB = 0
	for i = 1, #(GoblinMindGather.zones and GoblinMindGather.zones[1419] or {}) do
		_ZB = _ZB + 1
	end
""")
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'c2', 7731)
ev('LOOT_OPENED')
lua.execute("""
	_OWZ = GoblinMindGather.zones and GoblinMindGather.zones[1419]
	_FAR_NODE = nil
	for i = 1, #(GoblinMindGather.nodes[1419] or {}) do
		local nd = GoblinMindGather.nodes[1419][i]
		if nd.kind == \"fish\" and nd.n and nd.n > 4000
			and nd.n < 6000 then _FAR_NODE = nd end
	end
""")
check('open-water catch still zones when no pool is near',
      g._OWZ is not None and len(g._OWZ) > g._ZB)
check('no fish node minted far from pools', g._FAR_NODE is None)

# regression: repeat catches must not rename the school node to the
# fish's item name — MergeNode's merge branch renames on merge, and
# the fish hit-test used to carry nm ("Oily Blackmouth") into it
lua.execute("""
	_NOW.t = _NOW.t + 30
	_POS.n, _POS.w = 1010, 2005
	SetLoot({ { name = \"Oily Blackmouth\", qty = 1,
		link = \"|Hitem:6358::::::::|h[Oily Blackmouth]|h\" } })
""")
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'crn', 7731)
ev('LOOT_OPENED')
nd_list2 = g.GoblinMindGather.nodes[1419]
renamed = None
for i in range(1, len(nd_list2) + 1):
    nd = nd_list2[i]
    if nd.pool and abs((nd.n or 0) - 1000) < 1:
        renamed = nd
check('repeat catch keeps the school name',
      renamed is not None and renamed.name == 'Oily Blackmouth School')
check('repeat catch merged into the same pool node',
      renamed is not None and (renamed.hits or 0) >= 2)

# regression: a DB with NO fishPools (pre-emit client) must neither
# error nor match — poolIdx must build empty instead of staying nil
lua.execute("""
	_NOPOOL_SAVE = GoblinMindDB.fishPools
	GoblinMindDB.fishPools = nil
	_POS.map, _POS.c = 1419, 0
	_POS.n, _POS.w = 1010, 2005
	SetLoot({ { name = \"Oily Blackmouth\", qty = 1,
		link = \"|Hitem:6358::::::::|h[Oily Blackmouth]|h\" } })
	_NOPOOL_NODES = 0
	for i = 1, #GoblinMindGather.nodes[1419] do
		local nd = GoblinMindGather.nodes[1419][i]
		if nd.pool then _NOPOOL_NODES = _NOPOOL_NODES + 1 end
	end
""")
ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'cnp', 7731)
ev('LOOT_OPENED')
lua.execute("""
	_NOPOOL_AFTER = 0
	for i = 1, #GoblinMindGather.nodes[1419] do
		local nd = GoblinMindGather.nodes[1419][i]
		if nd.pool then _NOPOOL_AFTER = _NOPOOL_AFTER + 1 end
	end
	GoblinMindDB.fishPools = _NOPOOL_SAVE
""")
check('no-pools DB: capture survives, no pool node minted',
      g._NOPOOL_AFTER == g._NOPOOL_NODES)


print('== fishing pools: re-type from catch content ==')
# co-located spawn rows cycle pool types at one point — the node's
# type must follow what the catches say, with a streak threshold so
# a school's odd trunk doesn't flip it
lua.execute("""
	_RT_SAVE_POOLS = GoblinMindDB.fishPools
	_RT_SAVE_NODES = GM.Gathering.nodes
	GoblinMindDB.fishPools = {
		{ name = \"Oily Blackmouth School\", c = 0, n = 3000, w = 3000, rs = 180 },
		{ name = \"Floating Debris\", c = 0, n = 3000, w = 3000, rs = 180 },
		{ name = \"Oily Blackmouth School\", c = 0, n = 5000, w = 3000, rs = 180 },
		{ name = \"Oily Blackmouth School\", c = 0, n = 3000, w = 6000, rs = 180 },
		{ name = \"Floating Debris\", c = 0, n = 3000, w = 6000, rs = 180 },
		{ name = \"Firefin Snapper School\", c = 0, n = 3000, w = 6000, rs = 180 },
	}
	GM.Gathering.nodes = {
		[\"Oily Blackmouth\"] = { { id = 6358 }, { id = 20708 } },
		[\"Firefin Snapper\"] = { { id = 6359 }, { id = 21113 } },
		[\"Floating Debris\"] = { { id = 20708 }, { id = 20709 } },
	}
	GM.Gathering.LearnCat(6359, \"fish\")
	_POS.map, _POS.c = 1419, 0
""")
_RT = {'k': 0}
FISH = (6358, 'Oily Blackmouth')
FIREFIN = (6359, 'Firefin Snapper')
TRUNK = (20708, 'Tightly Sealed Trunk')
RUM = (20709, 'Rumsey Rum Light')


def catch(n, w, item):
    _RT['k'] += 1
    lua.execute("""
	_NOW.t = _NOW.t + 30
	_POS.n, _POS.w = %d, %d
	SetLoot({ { name = "%s", qty = 1,
		link = "|Hitem:%d::::::::|h[%s]|h" } })
""" % (n, w, item[1], item[0], item[1]))
    ev('UNIT_SPELLCAST_SUCCEEDED', 'player', 'crt%d' % _RT['k'], 7731)
    ev('LOOT_OPENED')


def pool_node(n, w):
    lst = g.GoblinMindGather.nodes[1419]
    hits = []
    for i in range(1, len(lst) + 1):
        nd = lst[i]
        if nd.pool and abs((nd.n or 0) - n) < 1 and abs((nd.w or 0) - w) < 1:
            hits.append(nd)
    return hits


def pool_name(n, w):
    hits = pool_node(n, w)
    return hits[0].name if len(hits) == 1 else ('%d nodes' % len(hits))


catch(3004, 3003, FISH)
check('fish catch at co-located rows mints the school',
      pool_name(3000, 3000) == 'Oily Blackmouth School')
catch(3004, 3003, TRUNK)
check('a single odd trunk does not flip an established school',
      pool_name(3000, 3000) == 'Oily Blackmouth School')
catch(3004, 3003, FISH)
catch(3004, 3003, TRUNK)
catch(3004, 3003, TRUNK)
check('a fish catch breaks the trunk streak (2 after reset = no flip)',
      pool_name(3000, 3000) == 'Oily Blackmouth School')
catch(3004, 3003, RUM)
check('neutral rum catch neither flips nor breaks the streak',
      pool_name(3000, 3000) == 'Oily Blackmouth School')
lua.execute("_RT_DEB0 = (GoblinMindGather.yields['Floating Debris'] or {}).cnt or 0")
catch(3004, 3003, TRUNK)
check('three consecutive trunks re-type the node to Floating Debris',
      pool_name(3000, 3000) == 'Floating Debris')
lua.execute("_RT_DEB1 = (GoblinMindGather.yields['Floating Debris'] or {}).cnt or 0")
check('the flipping catch books under the debris yield record',
      g._RT_DEB1 == g._RT_DEB0 + 1)
check('re-type keeps one node at the spawn point (no duplicate)',
      len(pool_node(3000, 3000)) == 1)
catch(3004, 3003, TRUNK)
check('nearest-row re-stamp does not revert a re-typed node',
      pool_name(3000, 3000) == 'Floating Debris')
catch(3004, 3003, FISH)
catch(3004, 3003, FISH)
check('two fish catches do not flip debris back',
      pool_name(3000, 3000) == 'Floating Debris')
catch(3004, 3003, FISH)
check('a sustained fish run re-types the point back to the school',
      pool_name(3000, 3000) == 'Oily Blackmouth School')

catch(5004, 3003, FISH)
for _ in range(4):
    catch(5004, 3003, TRUNK)
check('trunk run with no debris row at the point keeps the school',
      pool_name(5000, 3000) == 'Oily Blackmouth School')

catch(3004, 6003, TRUNK)
check('a trunk mint catch picks the co-located debris row',
      pool_name(3000, 6000) == 'Floating Debris')
catch(3004, 6003, FIREFIN)
catch(3004, 6003, FIREFIN)
catch(3004, 6003, FIREFIN)
check('fish re-type picks the species-matching school (Firefin)',
      pool_name(3000, 6000) == 'Firefin Snapper School')

# a typed node must not pin its name onto a neighbouring spawn that
# merges into it (25yd off: inside the 36yd merge, outside RETYPE_YD)
lua.execute("""
	-- fresh table: the row index caches on table identity, as a
	-- brain re-emit replaces it wholesale
	local P = {}
	for i, r in ipairs(GoblinMindDB.fishPools) do P[i] = r end
	GoblinMindDB.fishPools = P
	P[#P + 1] = { name = \"Oily Blackmouth School\", c = 0, n = 3000, w = 9000, rs = 180 }
	P[#P + 1] = { name = \"Floating Debris\", c = 0, n = 3000, w = 9000, rs = 180 }
	P[#P + 1] = { name = \"Firefin Snapper School\", c = 0, n = 3025, w = 9000, rs = 180 }
	P[#P + 1] = { name = \"Floating Debris\", c = 0, n = 3000, w = 12000, rs = 180 }
	P[#P + 1] = { name = \"Oily Blackmouth School\", c = 0, n = 3000, w = 12000, rs = 180 }
""")
catch(2996, 9000, FISH)
for _ in range(3):
    catch(2996, 9000, TRUNK)
check('neighbour setup: the point re-typed to debris',
      pool_name(3000, 9000) == 'Floating Debris')
catch(3029, 9000, FIREFIN)
check('a neighbouring spawn merging in keeps its own name (no ptype pin)',
      pool_name(3000, 9000) == 'Firefin Snapper School')

# open-water fish beside wreckage: a school that never drops it is
# not a re-type target
catch(2996, 12000, FIREFIN)
check('mint catch absent from the co-located school table keeps debris',
      pool_name(3000, 12000) == 'Floating Debris')
lua.execute("""
	GoblinMindDB.fishPools = _RT_SAVE_POOLS
	GM.Gathering.nodes = _RT_SAVE_NODES
""")


print('== bagged containers never plant chest nodes ==')
lua.execute("""
	_POS.n, _POS.w = 7000, 7000
	_NAME = nil
	SetLoot({ { name = \"Medium Leather\", qty = 2,
		link = \"|Hitem:2319::::::::|h[Medium Leather]|h\" } })
	if _HOOKS.UseContainerItem then _HOOKS.UseContainerItem() end
""")
ev('LOOT_OPENED')
lua.execute("""
	_BAGTEST = nil
	for i = 1, #(GoblinMindGather.nodes[1419] or {}) do
		local nd = GoblinMindGather.nodes[1419][i]
		if nd.kind == \"chest\" and nd.n and nd.n > 6900
			and nd.n < 7100 then _BAGTEST = nd end
	end
""")
check('bagged-container window plants no node at all',
      g._BAGTEST is None)
lua.execute("""
	SetLoot({ { name = \"Wool Cloth\", qty = 2,
		link = \"|Hitem:2592::::::::|h[Wool Cloth]|h\" } })
	_NOW.t = _NOW.t + 5
""")
ev('LOOT_OPENED')
lua.execute("""
	_CTL = nil
	for i = 1, #(GoblinMindGather.nodes[1419] or {}) do
		local nd = GoblinMindGather.nodes[1419][i]
		if nd.kind == \"chest\" and nd.n and nd.n > 6900
			and nd.n < 7100 then _CTL = nd end
	end
""")
check('control: unhooked corpse-less window still plants a chest',
      g._CTL is not None)

print('== P6 floating node HUD (GatherHUD.lua) ==')
# pure view over the existing records: plant a handful directly,
# then drive the throttled tick and the view-model the paint reads
g.HUD_SRC = addon_source('Gather/GatherHUD')
lua.execute('''
	local noop = function() end
	local loose = { __index = function() return noop end }
	local function Loose(o) return setmetatable(o, loose) end
	_HUD_CF = CreateFrame
	CreateFrame = function(...)
		local f = Loose(_HUD_CF(...))
		f._parentArg = select(3, ...)
		local tex = f.CreateTexture
		function f:CreateTexture(...)
			local t = Loose(tex(self, ...))
			function t:SetColorTexture(...) self._ct = { ... } end
			return t
		end
		function f:CreateFontString(...) return Loose(tex(self, ...)) end
		function f:CreateLine(...) return Loose(tex(self, ...)) end
		return f
	end
	UIParent = UIParent or CreateFrame("Frame", "UIParent")
	_HUD_WMF, WorldMapFrame = WorldMapFrame, nil
	_HUD_NOW = GM.Time.Now
	GM.Time.Now = GM.Time.Now or function() return time() end
	GM.FONT = GM.FONT or "font"
	_HUD_CMD = {}
	local createHudFrame = CreateFrame
	GM.Widgets.RowButton = function(parent, opts)
		local row = createHudFrame("Button", nil, parent)
		row:SetSize(opts.w, opts.h)
		row:SetScript("OnClick", opts.onClick)
		return row
	end
	local cmd = GM.Cmd
	GM.Cmd = function(n, fn) _HUD_CMD[n[1]] = fn end
	_POS.map, _POS.n, _POS.w, _POS.facing = 1419, 5000, 5000, 0
	_HUD_MC = GM.MapCont
	GM.MapCont = function(m) return m == 9998 and 77 or _HUD_MC(m) end
	local C = GM.MapCont(1419)
	_HUD_NODES = GoblinMindGather.nodes
	GoblinMindGather.mm = {}
	GoblinMindGather.nodes = {
		[1419] = {
			{ kind = "herb", name = "Peacebloom", map = 1419,
			  n = 5040, w = 5000, x = 0.41, y = 0.42, c = C },
			{ kind = "mine", name = "Copper Vein", map = 1419,
			  n = 5000, w = 4910, x = 0.43, y = 0.44, c = C },
			{ kind = "fish", name = "School", map = 1419,
			  n = 5140, w = 5000, x = 0.45, y = 0.46, c = C },
			{ kind = "herb", name = "Silverleaf", map = 1419,
			  n = 4986, w = 5014, x = 0.47, y = 0.48, c = C },
			{ kind = "mine", name = "Far Vein", map = 1419,
			  n = 9000, w = 9000, x = 0.9, y = 0.9, c = C },
		},
		[9998] = { { kind = "herb", name = "Elsewhere", map = 9998,
			n = 5001, w = 5001, x = 0.5, y = 0.5, c = 77 } },
	}
	load(HUD_SRC, "@GatherHUD.lua")("GoblinMind", GM)
	CreateFrame = _HUD_CF
	GM.Cmd = cmd
	H = GM.GatherHUD
	_HUD_TICK = function(dt) H._driver._scripts.OnUpdate(nil, dt or 0.11) end
	function HudNames()
		local out = {}
		for i, r in ipairs(H.Rows() or {}) do out[i] = r.nd.name end
		return table.concat(out, ",")
	end
''')

check('hud: off by default, tick paints nothing',
      lua.eval('(function() _HUD_TICK() return H.Enabled() == false'
               ' and H.frame == nil end)()'))
check('hud: default range 150yd', lua.eval('H.Range()') == 150)
lua.execute('H.SetEnabled(true)')
check('hud: rows sorted nearest-first, range-culled, continent-gated',
      lua.eval('HudNames()') == 'Silverleaf,Peacebloom,Copper Vein,School')
rows = lua.eval('H.Rows()')
check('hud: distance in yards', abs(rows[2].dist - 40) < 0.01
      and abs(rows[3].dist - 90) < 0.01)
check('hud: bearing north = 0 / N',
      abs(rows[2].brg) < 0.01 and lua.eval('H.Cardinal(H.Rows()[2].brg)') == 'N')
check('hud: bearing east = 90 / E (east is -w)',
      abs(rows[3].brg - 90) < 0.01
      and lua.eval('H.Cardinal(H.Rows()[3].brg)') == 'E')
check('hud: SW cardinal', lua.eval('H.Cardinal(H.Rows()[1].brg)') == 'SW')
check('hud: facing-relative arrow angle (facing 0 -> rel = abs)',
      abs(rows[2].rel) < 1e-9)
lua.execute('_POS.facing = math.pi / 2')
check('hud: turning west swings a north node to -pi/2',
      abs(lua.eval('H.Rows()[2].rel') + 3.14159265 / 2) < 1e-6)
lua.execute('_POS.facing = 0')

# throttle + cost model: paints re-measure the cached set, the full
# record walk only runs on a rescan trigger
lua.execute('_HUD_S0 = H._state.scans')
lua.execute('for i = 1, 50 do _HUD_TICK(0.02) end')
check('hud: sub-tick frames do not paint (0.1s throttle)',
      lua.eval('H._state.scans') == lua.eval('_HUD_S0'))
lua.execute('for i = 1, 30 do _HUD_TICK() end')
check('hud: 30 paints at rest = 0 full scans',
      lua.eval('H._state.scans') == lua.eval('_HUD_S0'))
lua.execute('_POS.n = 5010; for i = 1, 5 do _HUD_TICK() end')
check('hud: small drift re-measures without rescanning',
      lua.eval('H._state.scans') == lua.eval('_HUD_S0')
      and abs(lua.eval('H.Rows()[1].dist') - lua.eval(
          'math.sqrt(24*24 + 14*14)')) < 0.01)
lua.execute('_POS.n = 5040; _HUD_TICK()')
check('hud: drifting past half the slack rescans once',
      lua.eval('H._state.scans') == lua.eval('_HUD_S0') + 1)
lua.execute('_POS.n = 5000; _HUD_TICK()')
lua.execute('_HUD_S1 = H._state.scans; H.SetRange(75); _HUD_TICK()')
check('hud: range change rescans + culls',
      lua.eval('H._state.scans') == lua.eval('_HUD_S1') + 1
      and lua.eval('HudNames()') == 'Silverleaf,Peacebloom')
lua.execute('H.SetRange(150)')
lua.execute('_HUD_S2 = H._state.scans; _NOW.t = _NOW.t + 6; _HUD_TICK()')
check('hud: safety rescan after RESCAN_MAX via GM.Time',
      lua.eval('H._state.scans') == lua.eval('_HUD_S2') + 1)
lua.execute('GoblinMindGather.mm.fish = false; _HUD_TICK()')
check('hud: honors the gather layer toggles',
      lua.eval('HudNames()') == 'Silverleaf,Peacebloom,Copper Vein')
lua.execute('GoblinMindGather.mm.fish = nil; _HUD_TICK()')

# paint: frame, opacity channel, kind icons
lua.execute('H.SetAlpha(0.5); _HUD_TICK()')
check('hud: frame shown after paint',
      lua.eval('H.frame ~= nil and H.frame:IsShown()'))
check('hud: opacity channel drives the frame alpha',
      lua.eval('H.frame._a') == 0.5 and lua.eval('H.Alpha()') == 0.5)
check('hud: title carries the range',
      'NODES' in (lua.eval('H.frame.title._text') or '')
      and '150' in lua.eval('H.frame.title._text'))
icons = [lua.eval('H.frame.rows[%d].icon._tex' % i) for i in (1, 2, 3, 4)]
want = [lua.eval('GM.ItemIcon(GM.Gather.NodeIconID(H.Rows()[%d].nd))'
                 % i) for i in (1, 2, 3, 4)]
check('hud: row icons ride G.NodeIconID (map icon language)',
      icons == want and None not in icons)
check('hud: herb / ore / fish rows get distinct icons',
      len({icons[1], icons[2], icons[3]}) == 3)
bar = lua.eval('H.frame.rows[3].bar._ct')
col = lua.eval('GM.Gather.KindCol("mine")')
check('hud: kind color stripe from G.KindCol',
      bar is not None and abs(bar[1] - col[1]) < 1e-6
      and abs(bar[2] - col[2]) < 1e-6)
check('hud: distance + cardinal text',
      lua.eval('H.frame.rows[2].dist._text') == '40 yd N')
check('hud: rows are children of the HUD panel',
      lua.eval('H.frame.rows[1]._parentArg == H.frame'))
check('hud: surplus rows hidden',
      lua.eval('H.frame.rows[5]:IsShown()') is False)

# navigation: click rides G.PointAt -> NavTo; again = release
lua.execute('_WP = nil')
lua.execute('''
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
''')
wp = lua.eval('_WP')
check('hud: click points the native waypoint at the record',
      wp is not None and abs(wp.position.x - 0.41) < 1e-6
      if wp is not None and wp.position is not None
      else wp is not None and abs((wp.x or 0) - 0.41) < 1e-6)
check('hud: tracked row flagged off G.NavTarget',
      lua.eval('H.Rows()[2].tracked') is True
      and lua.eval('H.Rows()[1].tracked') is False)
lua.execute('''
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
''')
check('hud: clicking the tracked row releases the waypoint',
      lua.eval('GM.Gather.NavTarget()') is None)
lua.execute('''
	_HUD_RT = GM.Gather.Route
	GM.Gather.Route = function() return {} end
	_WP = nil
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
	GM.Gather.Route = _HUD_RT
''')
lua.execute('''
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
	local p = {}
	for k, v in pairs(_WP) do p[k] = v end
	if p.position then p.position = { x = 0.9, y = 0.9 }
	else p.x, p.y = 0.9, 0.9 end
	_WP = p
	_HUD_TICK()
''')
check('hud: a pin the player drops replaces the HUD track',
      lua.eval('GM.Gather.NavTarget()') is None
      and lua.eval('H.Rows()[2].tracked') is False)
lua.execute('''
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
''')
check('hud: clicking the formerly tracked node re-points to it',
      lua.eval('GM.Gather.NavTarget() ~= nil')
      and lua.eval('H.Rows()[2].tracked') is True)
lua.execute('''
	local row = H.frame.rows[2]
	row._scripts.OnClick(row, "LeftButton")
''')
check('hud: clearing after a re-pin restores the player pin',
      lua.eval('_WP ~= nil and ((_WP.position and _WP.position.x) or _WP.x) == 0.9'))
lua.execute('_WP = nil')
check('hud: row clicks never steal a running route waypoint',
      lua.eval('_WP') is None and lua.eval('GM.Gather.NavTarget()') is None)
lua.execute('''
	_HUD_SHARE = nil
	local share = GM.Gather.ShareSpot
	GM.Gather.ShareSpot = function(m, nd) _HUD_SHARE = nd.name end
	local row = H.frame.rows[3]
	row._scripts.OnClick(row, "RightButton")
	GM.Gather.ShareSpot = share
''')
check('hud: right-click shares the node',
      lua.eval('_HUD_SHARE') == 'Copper Vein'
      and lua.eval('GM.Gather.NavTarget()') is None)
lua.execute('''
	local row = H.frame.rows[1]
	row._scripts.OnClick(row, "LeftButton")
	_HUD_TICK()
''')
check('hud: a tracked node outside arrival range stays tracked',
      lua.eval('GM.Gather.NavTarget()') is not None)
lua.execute('_POS.n, _POS.w = 4990, 5010; _HUD_TICK()')
check('hud: arriving at the HUD-tracked node auto-releases it',
      lua.eval('GM.Gather.NavTarget()') is None)
lua.execute('_POS.n, _POS.w = 5000, 5000; _HUD_TICK()')
lua.execute('''
	local row = H.frame.rows[1]
	row._scripts.OnClick(row, "LeftButton")
	H.SetEnabled(false)
	_POS.n, _POS.w = 4990, 5010
	_HUD_TICK()
''')
check('hud: arrival still releases the HUD track with the panel off',
      lua.eval('GM.Gather.NavTarget()') is None)
lua.execute('H.SetEnabled(true); _POS.n, _POS.w = 5000, 5000; _HUD_TICK()')

# pcall'd driver: a throwing paint prints once per distinct error
lua.execute('''
	_HUD_KC = GM.Gather.KindCol
	GM.Gather.KindCol = function() error("boom") end
	_HUD_P0 = #_PRINTS
	_HUD_OK = pcall(function() for i = 1, 5 do _HUD_TICK() end end)
	GM.Gather.KindCol = _HUD_KC
''')
check('hud: throwing paint never escapes OnUpdate',
      lua.eval('_HUD_OK') is True)
check('hud: distinct error printed once (no error storm)',
      lua.eval('#_PRINTS - _HUD_P0') == 1)
lua.execute('_HUD_TICK()')
check('hud: recovers on the next clean tick',
      lua.eval('H.frame:IsShown()') is True)

# world map open hides it; slash command toggles + sets range
lua.execute('''
	WorldMapFrame = { IsShown = function() return true end }
	_HUD_TICK()
''')
check('hud: hidden while the world map is open',
      lua.eval('H.frame:IsShown()') is False)
lua.execute('WorldMapFrame = nil; _HUD_TICK()')
lua.execute('_HUD_CMD.hud("300")')
check('hud: /goblin hud <yd> sets range + enables',
      lua.eval('H.Range()') == 300 and lua.eval('H.Enabled()') is True)
lua.execute('_HUD_CMD.hud(""); _HUD_TICK()')
check('hud: /goblin hud toggles off and hides',
      lua.eval('H.Enabled()') is False
      and lua.eval('H.frame:IsShown()') is False)
check('hud: pure view, no records added',
      lua.eval('#GoblinMindGather.nodes[1419]') == 5)
lua.execute('''
	GoblinMindGather.nodes = _HUD_NODES
	GM.MapCont = _HUD_MC
	WorldMapFrame = _HUD_WMF
	GM.Time.Now = _HUD_NOW
''')

print()
fails = [n for n, ok in CHECKS if not ok]
if fails:
    print('%d FAILURES:' % len(fails))
    for f in fails:
        print('  -', f)
    sys.exit(1)
print('all %d checks passed' % len(CHECKS))
