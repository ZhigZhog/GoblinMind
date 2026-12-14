#!/usr/bin/env python3
"""Import vmangos world-DB recipe sources and skill bands.

Queries the vmangos SQLite world db and emits recipe_sources.json
and recipe_bands.json keyed by recipe CRAFT SPELL id (the same id
C_TradeSkillUI uses as recipeID):

    {spell: [ {"kind":"trainer","name":"X","cost":?,"req":?},
              {"kind":"auto","name":"…"},
              {"kind":"vendor","name":"X","cost":?},
              {"kind":"drop","name":"X","chance":?},
              {"kind":"quest","name":"Q"} ] }

Every learn spell (npc_trainer, npc_trainer_template, gossip_scripts,
item_template class=9, quest_template RewSpell/RewSpellCast) is
resolved through spell_template effect=36 -> effectTriggerSpell so
every row lands on the craft spell id that C_TradeSkillUI reports.

NPC and gameobject rows carry "pos":[map,x,y] (first spawn), "zone"
from the nearest taxi_nodes entry's 'Town, Zone' name (else the map
name) and "town" from a close points_of_interest landmark (<800yd)
or the taxi town (<3000yd); quest rows carry "zone" from ZoneOrSort.

Usage: python import_vmangos_db.py [mangos.sqlite] [recipe_sources.json]
       defaults: brain/data/mangos.sqlite -> brain/recipe_sources.json
"""
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "data" / "mangos.sqlite"
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "recipe_sources.json"

BUILD = 5875  # vanilla 1.12 — matches Forever's recipe/skill-line ids
# skill ids with crafting professions — logs=0 rows for weapon/class
# skills are class spells, not recipes, and would only add noise
SKILL_NAMES = {
    129: 'First Aid', 164: 'Blacksmithing', 165: 'Leatherworking',
    171: 'Alchemy', 182: 'Herbalism', 185: 'Cooking', 186: 'Mining',
    197: 'Tailoring', 202: 'Engineering', 333: 'Enchanting',
    356: 'Fishing', 393: 'Skinning',
}
# cap named-source fan-out per spell — a schematic sold by 40 vendors
# reads the same as 3 in the pane; world drops come off hundreds of
# loot templates, so per-spell totals also need a hard cap
MAX_NAMED = 4
MAX_VENDORS = 12
MAX_DROPS = 6

# Vanilla crafting specialization spell IDs (creature_template.trainer_spell
# and item_template.required_spell).
SPEC_SPELLS = {
    9787,   # Weaponsmith
    9788,   # Armorsmith
    10656,  # Dragonscale Leatherworking
    10658,  # Elemental Leatherworking
    10660,  # Tribal Leatherworking
    17039,  # Master Swordsmith
    17040,  # Master Hammersmith
    17041,  # Master Axesmith
    20219,  # Gnomish Engineer
    20222,  # Goblin Engineer
}

# Verified Forever 1.60.1 deltas over vanilla 1.12 (vmangos build 5875).
# Overrides {req, min, max} in recipe_bands.json and trainer row req in
# recipe_sources.json.
FOREVER_BAND_OVERRIDES = {
    # Big Bronze Knife: Wowhead Forever patch 1.60.1
    # (https://www.wowhead.com/forever/spell=3491/big-bronze-knife) +
    # Forever client SkillLineAbility 1.60.1.71091 (yellow=110, gray=140).
    3491: {"req": 80, "min": 110, "max": 140},
}


POI_TOWN_SQ = 800 ** 2      # POIs name subzones — only count when close
TAXI_TOWN_SQ = 3000 ** 2    # taxi-node town label cutoff


def spawn_map(c):
    """creature-template entry -> first (map,x,y) spawn. creature rows
    list up to five possible ids — all spawn at the same point."""
    sp = {}
    for r in c.execute(
            "select id,id2,id3,id4,id5,map,position_x,position_y "
            "from creature"):
        m, x, y = r[5], r[6], r[7]
        for e in r[:5]:
            if e and e not in sp:
                sp[e] = (m, round(x), round(y))
    return sp


def poi_points(c, spawns):
    """(map,x,y,name) for each point_of_interest. The table has no
    map column; each POI is assigned the map with the most spawns in
    its neighbourhood — POIs sit in populated areas so the correct
    map's spawn cloud is always nearer than a wrong-map coincidence."""
    by_map = {}
    for m, x, y in spawns.values():
        by_map.setdefault(m, []).append((x, y))
    out = []
    for x, y, name in c.execute(
            "select x, y, icon_name from points_of_interest"):
        if not name:
            continue
        best, bd = None, None
        for m, pts in by_map.items():
            d = min((x - px) ** 2 + (y - py) ** 2 for px, py in pts[::7])
            if bd is None or d < bd:
                best, bd = m, d
        if best is not None:
            out.append((best, x, y, name))
    return out


def taxi_nodes(c):
    """(map,x,y,town,zone) for each flight node — names like
    'Sentinel Hill, Westfall' carry the zone after the comma.
    Filter to real flight-master nodes (mount_creature_id > 0) so
    zeppelin/boat transport markers ('Generic, World target for
    Zeppelin Paths', etc.) never steal nearby NPCs' locations."""
    out = []
    for m, x, y, name in c.execute(
            "select map_id, x, y, name from taxi_nodes "
            "where mount_creature_id1>0 or mount_creature_id2>0"):
        if not name:
            continue
        town, _, zone = name.partition(", ")
        out.append((m, x, y, town or None, zone or None))
    return out


def map_names(c):
    return {e: n for e, n in c.execute(
        "select entry, map_name from map_template")}


def area_names(c):
    return {e: n for e, n in c.execute(
        "select entry, name from area_template")}


def _zone_at(m, x, y, pois, taxis, mapnames, rec):
    """zone/town/pos math shared by locate() and the name-index
    backfill. zone = zone part of the nearest same-map taxi node
    ('Town, Zone' names), else the map name. town = close POI
    (<800yd, subzone names) else the taxi town when <3000yd."""
    rec["pos"] = [m, x, y]
    tn, td = None, None
    for tm, tx, ty, town, zone in taxis:
        if tm != m:
            continue
        d = (x - tx) ** 2 + (y - ty) ** 2
        if td is None or d < td:
            tn, td = (town, zone), d
    pn, pd = None, POI_TOWN_SQ
    for pm, px, py, name in pois:
        if pm != m:
            continue
        d = (x - px) ** 2 + (y - py) ** 2
        if d < pd:
            pn, pd = name, d
    if tn:
        rec["zone"] = tn[1] or mapnames.get(m)
        if tn[0] and td <= TAXI_TOWN_SQ:
            rec["town"] = tn[0]
    else:
        rec["zone"] = mapnames.get(m)
    if pn:                      # close POIs outrank the town label
        rec["town"] = pn


def locate(rec, ent, spawns, pois, taxis, mapnames):
    """attach pos/zone/town to a source row from the NPC's first
    spawn."""
    sp = spawns.get(ent)
    if not sp:
        return
    _zone_at(sp[0], sp[1], sp[2], pois, taxis, mapnames, rec)


def npc_geo(names, spawns, pois, taxis, mapnames):
    """npc name -> {zone,town,pos} from any spawned entry of that
    name. Trainer/vendor template lists are capped before they reach
    merge and cmangos rows carry no locations, so source rows whose
    NPC never made a vmangos row get backfilled by name here."""
    g = {}
    for ent, (m, x, y) in spawns.items():
        n = names.get(ent)
        if not n or n in g:
            continue
        rec = {}
        _zone_at(m, x, y, pois, taxis, mapnames, rec)
        g[n] = {k: rec[k] for k in ("zone", "town", "pos") if k in rec}
    return g


def learn_spell_map(c):
    """learn spell id -> list of craft spell ids via spell_template
    effect=36. Some learn spells teach two spells (e.g. 12768 teaches
    both 12716 Goblin Mortar and 13240 Reload Goblin Mortar)."""
    trig = {}
    for n in (1, 2, 3):
        for sid, tgt in c.execute(
                f"select entry, effectTriggerSpell{n} from "
                f"spell_template where effect{n}=36 and "
                f"effectTriggerSpell{n}>0"):
            lst = trig.setdefault(sid, [])
            if tgt not in lst:
                lst.append(tgt)
    return trig


def craft_skill_map(c):
    """craft spell id -> skill_id for every profession ability at BUILD."""
    out = {}
    for spell, skill in c.execute(
            "select spell_id, skill_id from skill_line_ability "
            "where build=?", (BUILD,)):
        if skill in SKILL_NAMES:
            out.setdefault(spell, skill)
    return out


def learn_spells(c, trig, craft_skills):
    """item entry -> craft spell it teaches, plus spell -> min
    item_template.required_skill_rank and specialization required_spell
    for class=9 recipe items."""
    out = {}
    reqs = {}
    specs = {}
    for n in range(1, 6):
        for item, spell, rskr, rsp in c.execute(
                f"select entry, spellid_{n}, required_skill_rank, "
                f"required_spell from item_template "
                f"where class=9 and spellid_{n}>0"):
            for csp in trig.get(spell, (spell,)):
                if csp not in craft_skills:
                    continue
                out[item] = csp
                if rskr:
                    reqs[csp] = min(reqs.get(csp, rskr), rskr)
                if rsp in SPEC_SPELLS:
                    specs.setdefault(csp, rsp)
    return out, reqs, specs


def npc_names(c):
    return {e: n for e, n in c.execute(
        "select entry, name from creature_template")}


def go_spawn_map(c):
    """gameobject-template entry -> first (map,x,y) spawn."""
    sp = {}
    for ent, m, x, y in c.execute(
            "select id, map, position_x, position_y from gameobject"):
        if ent and ent not in sp:
            sp[ent] = (m, round(x), round(y))
    return sp


def _extract_skill_req(c, cid, skill_id):
    """Walk vmangos conditions tree for CONDITION_SKILL (type=7)."""
    if not cid:
        return None
    for _, tp, v1, v2 in c.execute(
            "select condition_entry, type, value1, value2 "
            "from conditions where condition_entry=?", (cid,)):
        if tp == 7 and v1 == skill_id and v2:
            return v2
        if tp in (-1, -2):
            r = (_extract_skill_req(c, v1, skill_id)
                 or _extract_skill_req(c, v2, skill_id))
            if r:
                return r
    return None


def _extract_quest_req(c, cid):
    """Walk vmangos conditions tree for CONDITION_QUESTREWARDED (type=8).
    Returns (quest_ids, Title) collecting every rewarded-quest branch (e.g.
    ([4083], 'The Spectral Chalice') for Gloom'rel's Smelt Dark Iron, or
    ([6622, 6624], 'Triage') for Artisan First Aid's Horde/Alliance OR)."""
    if not cid:
        return None
    ids, title = [], None

    def walk(node):
        nonlocal title
        if not node:
            return
        for _, tp, v1, v2 in c.execute(
                "select condition_entry, type, value1, value2 "
                "from conditions where condition_entry=?", (node,)):
            if tp == 8 and v1:
                row = c.execute(
                    "select Title from quest_template where entry=?",
                    (v1,)).fetchone()
                if row and row[0]:
                    if v1 not in ids:
                        ids.append(v1)
                    if not title:
                        title = row[0]
            elif tp in (-1, -2):
                walk(v1)
                walk(v2)

    walk(cid)
    return (ids, title) if ids and title else None


def trainer_rows(c, names, trig, craft_skills, geo):
    """npc_trainer + npc_trainer_template -> craft spell -> source rows
    (resolved through learn_spell_map, spawned NPCs only, capped at
    MAX_NAMED per spell), plus craft spell -> min trainer reqskillvalue
    and unanimous specialization spell requirement."""
    spawns = geo[0]
    npc_spec = {
        e: sp for e, sp in c.execute(
            "select entry, trainer_spell from creature_template "
            "where trainer_spell>0")
        if sp in SPEC_SPELLS
    }
    rows = {}
    reqs = {}
    spec_sets = {}

    def add(ent, spell, cost, rv):
        if ent not in spawns:
            return
        name = names.get(ent)
        if not name:
            return
        for csp in trig.get(spell, (spell,)):
            if csp not in craft_skills:
                continue
            if rv:
                reqs[csp] = min(reqs.get(csp, rv), rv)
            spec_sets.setdefault(csp, set()).add(npc_spec.get(ent))
            rec = {"kind": "trainer", "name": name}
            if cost:
                rec["cost"] = cost
            if rv:
                rec["req"] = rv
            locate(rec, ent, *geo)
            rows.setdefault(csp, []).append(rec)

    for ent, spell, cost, rq, rv in c.execute(
            "select entry, spell, spellcost, reqskill, reqskillvalue "
            "from npc_trainer where build_min<=? and build_max>=? "
            "or build_min is null", (BUILD, BUILD)):
        add(ent, spell, cost, rv)
    # template table: entry is a trainer-template id resolved through
    # creature_template.trainer_id
    tmpl_npcs = {}
    for ent, tid in c.execute(
            "select entry, trainer_id from creature_template "
            "where trainer_id>0"):
        if names.get(ent) and ent in spawns:
            tmpl_npcs.setdefault(tid, []).append(ent)
    for tid, spell, cost, rq, rv in c.execute(
            "select entry, spell, spellcost, reqskill, reqskillvalue "
            "from npc_trainer_template where build_min<=? and "
            "build_max>=? or build_min is null", (BUILD, BUILD)):
        for ent in (tmpl_npcs.get(tid) or [])[:MAX_NAMED]:
            add(ent, spell, cost, rv)
    # dedupe by trainer name and cap at MAX_NAMED per spell
    for csp, recs in rows.items():
        seen, kept = set(), []
        for r in recs:
            if r["name"] in seen:
                continue
            seen.add(r["name"])
            kept.append(r)
            if len(kept) >= MAX_NAMED:
                break
        rows[csp] = kept
    specs = {
        csp: next(iter(ss))
        for csp, ss in spec_sets.items()
        if len(ss) == 1 and None not in ss
    }
    return rows, reqs, specs


def gossip_rows(c, names, trig, craft_skills, geo):
    """gossip_scripts command=15 (SCRIPT_COMMAND_CAST_SPELL) teaching
    crafting recipes (Artisan First Aid doctors, Everlook/Gadgetzan
    transporter trainers, Henry Stern, Gloom'rel, punchographs, etc.)."""
    spawns, pois, taxis, mapnames = geo
    go_spawns = go_spawn_map(c)
    go_menus = {}
    for ent, nm, mid in c.execute(
            "select distinct entry, name, data3 from gameobject_template "
            "where type=2 and data3>0"):
        if nm:
            go_menus.setdefault(mid, []).append((ent, nm))
    npc_menus = {}
    for ent, nm, mid in c.execute(
            "select distinct entry, name, gossip_menu_id "
            "from creature_template where gossip_menu_id>0"):
        if nm and ent in spawns:
            npc_menus.setdefault(mid, []).append((ent, nm))
    parent_menus = {}
    for pmid, cmid in c.execute(
            "select distinct menu_id, action_menu_id "
            "from gossip_menu_option where action_menu_id>0"):
        parent_menus.setdefault(cmid, []).append(pmid)

    rows = {}
    reqs = {}
    for sid, dl in c.execute(
            "select distinct id, datalong from gossip_scripts "
            "where command=15"):
        for csp in trig.get(dl, (dl,)):
            if csp not in craft_skills:
                continue
            sk = craft_skills[csp]
            for mid, cid in c.execute(
                    "select menu_id, condition_id from gossip_menu_option "
                    "where action_script_id=?", (sid,)):
                rv = _extract_skill_req(c, cid, sk)
                qreq = _extract_quest_req(c, cid)
                if rv:
                    reqs[csp] = min(reqs.get(csp, rv), rv)
                menus = [mid] + parent_menus.get(mid, [])
                for m in menus:
                    for ent, nm in npc_menus.get(m, []):
                        rec = {"kind": "trainer", "name": nm}
                        if rv:
                            rec["req"] = rv
                        if qreq:
                            rec["questIds"], rec["quest"] = qreq
                        locate(rec, ent, *geo)
                        rows.setdefault(csp, []).append(rec)
                    for ent, nm in go_menus.get(m, []):
                        rec = {"kind": "trainer", "name": nm}
                        if rv:
                            rec["req"] = rv
                        if qreq:
                            rec["questIds"], rec["quest"] = qreq
                        gsp = go_spawns.get(ent)
                        if gsp:
                            _zone_at(gsp[0], gsp[1], gsp[2],
                                     pois, taxis, mapnames, rec)
                        rows.setdefault(csp, []).append(rec)
    return rows, reqs


def vendor_rows(c, names, taught, geo):
    """npc_vendor sells RECIPE ITEMS -> map back to taught spells."""
    spawns = geo[0]
    rows = {}

    def add(ent, item):
        spell = taught.get(item)
        name = names.get(ent)
        if not (spell and name and ent in spawns):
            return
        rec = {"kind": "vendor", "name": name}
        cost = prices.get(item)
        if cost:
            rec["cost"] = cost
        locate(rec, ent, *geo)
        rows.setdefault(spell, []).append(rec)

    prices = {e: p for e, p in c.execute(
        "select entry, buy_price from item_template where buy_price>0")}
    for ent, item in c.execute("select entry, item from npc_vendor"):
        add(ent, item)
    vend_npcs = {}
    for ent, vid in c.execute(
            "select entry, vendor_id from creature_template "
            "where vendor_id>0"):
        if names.get(ent) and ent in spawns:
            vend_npcs.setdefault(vid, []).append(ent)
    for vid, item in c.execute(
            "select entry, item from npc_vendor_template"):
        for ent in (vend_npcs.get(vid) or [])[:MAX_VENDORS]:
            add(ent, item)
    for spell, recs in rows.items():
        seen, kept = set(), []
        for r in recs:
            if r["name"] in seen:
                continue
            seen.add(r["name"])
            kept.append(r)
            if len(kept) >= MAX_VENDORS:
                break
        rows[spell] = kept
    return rows


def drop_rows(c, names, taught, geo):
    """creature loot (+ reference templates) on recipe items."""
    # entry -> creature names via creature_template.loot_id
    loot_npcs = {}
    for ent, lid in c.execute(
            "select entry, loot_id from creature_template "
            "where loot_id>0"):
        if names.get(ent):
            loot_npcs.setdefault(lid, []).append(ent)

    def scan(table):
        for le, item, ch, _grp, ref in c.execute(
                f"select entry, item, ChanceOrQuestChance, groupid, "
                f"mincountOrRef from {table}"):
            if ref and ref < 0:
                continue            # reference rows resolved below
            if ch is None or ch <= 0:
                continue            # quest-only / guaranteed-flag rows
            spell = taught.get(item)
            if not spell:
                continue
            yield spell, le, round(float(ch), 2)

    rows = {}
    for spell, le, ch in scan("creature_loot_template"):
        for ent in (loot_npcs.get(le) or [])[:MAX_NAMED]:
            rec = {"kind": "drop", "name": names[ent], "chance": ch}
            locate(rec, ent, *geo)
            rows.setdefault(spell, []).append(rec)
    # reference templates: creature loot rows with mincountOrRef<0
    # name a reference_loot_template entry in their `item` column
    ref_npcs = {}
    for le, item, _ch, _grp, ref in c.execute(
            "select entry, item, ChanceOrQuestChance, groupid, "
            "mincountOrRef from creature_loot_template"):
        if ref and ref < 0:
            for ent in (loot_npcs.get(le) or []):
                ref_npcs.setdefault(item, set()).add(ent)
    for spell, le, ch in scan("reference_loot_template"):
        for ent in list(ref_npcs.get(le) or ())[:MAX_NAMED]:
            rec = {"kind": "drop", "name": names[ent], "chance": ch}
            locate(rec, ent, *geo)
            rows.setdefault(spell, []).append(rec)
    # world drops fan out across hundreds of mobs — keep the best
    # chance per NPC name, then the top MAX_DROPS per spell
    for spell, recs in rows.items():
        best = {}
        for r in recs:
            cur = best.get(r["name"])
            if cur is None or r["chance"] > cur["chance"]:
                best[r["name"]] = r
        rows[spell] = sorted(best.values(), key=lambda r: -r["chance"])[
            :MAX_DROPS]
    return rows


def quest_rows(c, taught, trig, craft_skills, areas):
    """quest_template reward columns on recipe items AND direct spell
    rewards (RewSpell / RewSpellCast). ZoneOrSort>0 names the quest's
    zone. Also returns craft spell -> min quest RequiredSkillValue."""
    cols = [f"RewChoiceItemId{n}" for n in range(1, 7)] \
        + [f"RewItemId{n}" for n in range(1, 5)]
    sel = ", ".join(cols)
    rows = {}
    reqs = {}

    def add_quest(spell, title, zos, rsk, rsv):
        if not (spell and title) or spell not in craft_skills:
            return
        if title.startswith("<UNUSED>") or title.startswith("[UNUSED]"):
            return
        rec = {"kind": "quest", "name": title}
        z = areas.get(zos) if zos and zos > 0 else None
        if z:
            rec["zone"] = z
        rows.setdefault(spell, []).append(rec)
        if rsk == craft_skills[spell] and rsv and rsv > 1:
            reqs[spell] = min(reqs.get(spell, rsv), rsv)

    for r in c.execute(
            f"select entry, Title, ZoneOrSort, RequiredSkill, "
            f"RequiredSkillValue, RewSpell, RewSpellCast, {sel} "
            f"from quest_template"):
        title, zos, rsk, rsv, rew_sp, rew_cast = r[1:7]
        for item in r[7:]:
            spell = taught.get(item)
            if spell:
                add_quest(spell, title, zos, rsk, rsv)
        for sp in (rew_sp, rew_cast):
            if sp and sp > 0:
                for csp in trig.get(sp, (sp,)):
                    add_quest(csp, title, zos, rsk, rsv)
    return rows, reqs


def auto_rows(c):
    """skill_line_ability learn_on_get_skill=1 spells (granted
    automatically when the profession is learned, e.g. Linen Bandage)."""
    auto = {}
    q = ("select skill_id, spell_id from skill_line_ability "
         "where learn_on_get_skill=1 and build=?")
    for skill, spell in c.execute(q, (BUILD,)):
        prof = SKILL_NAMES.get(skill)
        if prof:
            auto.setdefault(spell, []).append(
                {"kind": "auto",
                 "name": f"learned automatically ({prof} skillup)"})
    return auto


def band_rows(c, tr_reqs, item_reqs, gossip_reqs, quest_reqs,
              specs, spec_names):
    """skill_line_ability skill-up bands per recipe spell — the curve
    the level solver interpolates on. Semantics verified against
    vmangos Player.cpp (SkillGainChance callsite): color edges are
      yellow = min_value   green = (min+max)//2   gray = max_value
    with stepped chances orange 100 / yellow 75 / green 25 / gray 0.
    req = authoritative learn skill requirement: trainer reqskillvalue
    > item required_skill_rank > gossip CONDITION_SKILL > quest
    RequiredSkillValue > skill_line_ability.req_skill_value."""
    bands = {}
    q = ("select spell_id, skill_id, req_skill_value, min_value,"
         " max_value, learn_on_get_skill from skill_line_ability"
         " where build=? and max_value > 0")
    for spell, skill, sla_req, mn, mx, auto in c.execute(q, (BUILD,)):
        if skill not in SKILL_NAMES:
            continue
        req = (tr_reqs.get(spell)
               or item_reqs.get(spell)
               or gossip_reqs.get(spell)
               or quest_reqs.get(spell)
               or sla_req)
        row = {
            "skill": skill, "req": req, "min": mn, "max": mx,
            "auto": bool(auto)}
        sp = specs.get(spell)
        if sp and sp in spec_names:
            row["spec"] = sp
            row["specName"] = spec_names[sp]
        ov = FOREVER_BAND_OVERRIDES.get(spell)
        if ov:
            row.update(ov)
        bands.setdefault(spell, row)
    return bands


def pool_rows(c):
    """fishing-pool spawn points — gameobject type 25 (FISHINGHOLE)
    on the open-world maps. Coordinate frame verified against live
    UnitPosition captures: position_x = n, position_y = w, map =
    continent c (a recorded Westfall catch zone centered 11yd off
    an Oily Blackmouth School row). Multiple templates share spawn
    points (the point cycles school types) — rows stay per-spawn;
    the client's node merge dedupes proximity naturally."""
    q = ("select t.name, g.map, g.position_x, g.position_y,"
         " g.spawntimesecsmin from gameobject g"
         " join gameobject_template t on t.entry = g.id"
         " where t.type = 25 and g.map in (0, 1)")
    out = []
    for name, mp, x, y, rs in c.execute(q):
        out.append({"name": name, "c": mp,
                    "n": round(x, 1), "w": round(y, 1),
                    "rs": rs or None})
    return out


def merge(into, *row_maps):
    """union source lists per spell, dedupe by (kind, name)."""
    for m in row_maps:
        for spell, recs in m.items():
            dst = into.setdefault(spell, [])
            have = {(r["kind"], r["name"]): r for r in dst}
            for r in recs:
                dup = have.get((r["kind"], r["name"]))
                if dup is not None:
                    for k in ("zone", "town", "pos", "req", "cost",
                              "chance"):
                        if k in r and k not in dup:
                            dup[k] = r[k]
                    continue
                r = dict(r)
                dst.append(r)
                have[(r["kind"], r["name"])] = r


def main():
    if not SRC.exists():
        sys.exit(f"missing {SRC} — download the vmangos db-sqlite "
                 "release into brain/data/")
    c = sqlite3.connect(str(SRC))
    names = npc_names(c)
    trig = learn_spell_map(c)
    craft_skills = craft_skill_map(c)
    taught, item_reqs, item_specs = learn_spells(c, trig, craft_skills)
    spawns = spawn_map(c)
    geo = (spawns, poi_points(c, spawns), taxi_nodes(c), map_names(c))
    areas = area_names(c)
    spec_names = {
        e: n for e, n in c.execute(
            "select entry, name from spell_template where entry in (%s)"
            % ",".join(str(s) for s in SPEC_SPELLS))
    }
    out = {}
    # Augment existing non-generic vendor/drop/quest rows for valid
    # craft spells (drops stale generic "any <Prof> trainer" rows and
    # unresolved learn-spell keys).
    if OUT.exists():
        for k, recs in json.loads(OUT.read_text(encoding="utf8")).items():
            sid = int(k)
            if sid not in craft_skills:
                continue
            kept = [r for r in recs
                    if r.get("kind") in ("vendor", "drop", "quest")]
            if kept:
                out[sid] = kept
    tr_rows, tr_reqs, tr_specs = trainer_rows(
        c, names, trig, craft_skills, geo)
    go_rows, go_reqs = gossip_rows(c, names, trig, craft_skills, geo)
    q_rows, q_reqs = quest_rows(c, taught, trig, craft_skills, areas)
    merge(out, tr_rows)
    merge(out, go_rows)
    merge(out, vendor_rows(c, names, taught, geo))
    merge(out, drop_rows(c, names, taught, geo))
    merge(out, q_rows)
    merge(out, auto_rows(c))
    # Apply verified Forever 1.60.1 trainer-req overrides
    for spell, ov in FOREVER_BAND_OVERRIDES.items():
        if "req" in ov and spell in out:
            for r in out[spell]:
                if r.get("kind") == "trainer":
                    r["req"] = ov["req"]
    # name-index backfill for any NPC row missing geo
    geo_idx = npc_geo(names, spawns, geo[1], geo[2], geo[3])
    for recs in out.values():
        for r in recs:
            n = r.get("name")
            if n and "zone" not in r and n in geo_idx:
                r.update(geo_idx[n])
    # enforce the per-spell drop cap
    for spell, recs in out.items():
        drops = [r for r in recs if r.get("kind") == "drop"]
        if len(drops) <= MAX_DROPS:
            continue
        best = {}
        for r in drops:
            cur = best.get(r["name"])
            if cur is None or r.get("chance", 0) > cur.get("chance", 0):
                best[r["name"]] = r
        keep = {id(r) for r in sorted(
            best.values(), key=lambda r: -r.get("chance", 0))[:MAX_DROPS]}
        out[spell] = [r for r in recs
                      if r.get("kind") != "drop" or id(r) in keep]
    OUT.write_text(json.dumps(out, separators=(",", ":")),
                   encoding="utf8")
    print(f"{len(out)} spells -> {OUT}")
    print("8895:", out.get(8895))
    print("18629:", out.get(18629))
    print("18630:", out.get(18630))
    # skill-up bands — separate artifact: the sources map is a flat
    # spell->sources table and must stay one. _bands_doc carries the
    # verified semantics so the consumer never re-derives them
    specs = {**item_specs, **tr_specs}
    bands = band_rows(
        c, tr_reqs, item_reqs, go_reqs, q_reqs, specs, spec_names)
    bands["_bands_doc"] = (
        "color edges: yellow=min green=(min+max)//2 gray=max; "
        "stepped chances orange 100 / yellow 75 / green 25 / gray 0 "
        "(vmangos Player.cpp SkillGainChance); req = learn level")
    bands_out = OUT.with_name("recipe_bands.json")
    bands_out.write_text(json.dumps(bands, separators=(",", ":")),
                         encoding="utf8")
    cov = {}
    for v in bands.values():
        if isinstance(v, dict):
            cov[v["skill"]] = cov.get(v["skill"], 0) + 1
    print(f"{len(bands) - 1} band rows -> {bands_out}")
    print("coverage:", {SKILL_NAMES.get(k, k): n
                        for k, n in sorted(cov.items(),
                                           key=lambda kv: -kv[1])})
    pools = pool_rows(c)
    pools_out = OUT.with_name("fish_pools.json")
    pools_out.write_text(json.dumps(pools, separators=(",", ":")),
                         encoding="utf8")
    print(f"{len(pools)} pool spawns -> {pools_out}")


if __name__ == "__main__":
    main()
