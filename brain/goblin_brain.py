#!/usr/bin/env python3
"""GoblinMind brain — phase-1 spike (M0+M2).

Reads TradeSkillMaster_AppHelper/AppData.lua (the TSM desktop app's
drop point) and either reports what it contains or emits the generated
GoblinMind_Data addon file.

Usage:
    goblin_brain.py dump <AppData.lua>            tag/scope inventory + decode sanity
    goblin_brain.py emit <AppData.lua> <Data.lua> write GoblinMindDB (atomic)
    goblin_brain.py watch <AppData.lua> <out>...  emit whenever AppData updates

Format notes (verified against the live file):
  each line:  select(2, ...).LoadData("TAG","Scope",[[return {...}]])
  payload:    {downloadTime=N, fields={...}, data={{row},{row}}}
  values:     bare tokens — numeric literals stay ints; letter-bearing
              tokens like 9C / 1JI are base-36 encoded copper (or counts).
"""
import argparse
import base64
import glob
import hashlib
import heapq
import json
import logging
import math
import logging.handlers
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict, deque

if __package__:
    from .goblin_server import VARIANT_KEY_RE, drop_ack, drop_rows
else:
    from goblin_server import VARIANT_KEY_RE, drop_ack, drop_rows

LOG = logging.getLogger('goblin_brain')


def setup_logging(verbose=False, log_path=None):
    """Console gets timestamped lines; the file gets full timestamps and
    survives the process so a dead window still leaves a post-mortem."""
    LOG.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-5s %(message)s',
                            '%H:%M:%S')
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    LOG.addHandler(ch)
    if log_path:
        fh = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=2 * 1024 * 1024, backupCount=2,
            encoding='utf-8')
        fh.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)-5s %(message)s'))
        LOG.addHandler(fh)
        LOG.info('logging to %s', log_path)

CHUNK_RE = re.compile(
    r'select\(2, \.\.\.\)\.LoadData\("([^"]+)","([^"]+)",\[\[(.*)\]\]\)')
APPDATA_SETTLE_SECONDS = 20


# ---------- mini Lua table-literal parser ----------

def _ws(s, i):
    while i < len(s) and s[i] in ' \t\r\n':
        i += 1
    return i


def _atom(s, i):
    m = re.match(r'[^\s,}=\]]+', s[i:])
    tok = m.group(0)
    i += len(tok)
    if tok == 'true':
        return True, i
    if tok == 'false':
        return False, i
    if tok == 'nil':
        return None, i
    # TSM encodes every data field as an UPPERCASE base-32 token —
    # including digit-only ones ('13' is 35 base-32, not thirteen).
    # Hand them all to the field decoder as strings: int() would
    # steal digit tokens as decimal, and float() reads '6E8' as
    # 6e8 scientific notation — that's where the billion-scale
    # tooltip prices came from.
    if re.fullmatch(r'[0-9A-Z]+', tok):
        return tok, i
    try:
        return int(tok), i
    except ValueError:
        pass
    try:
        v = float(tok)
        # nan/inf leak in from the TSM app (division by zero in its
        # aggregates) — they're not data; treat as absent so emit
        # math and the Lua file never see a non-finite float
        if not math.isfinite(v):
            return None, i
        return v, i
    except ValueError:
        pass
    return tok, i  # bare letter-tokens like 1JI land here as strings


def _string(s, i):
    q = s[i]
    out = []
    j = i + 1
    while j < len(s):
        ch = s[j]
        if ch == '\\':
            out.append(s[j + 1])
            j += 2
            continue
        if ch == q:
            return ''.join(out), j + 1
        out.append(ch)
        j += 1
    raise ValueError('unterminated string')


def _table(s, i):
    """Parse {...} starting at s[i]=='{'. Returns ({pos_idx->val} + named)."""
    assert s[i] == '{'
    i = _ws(s, i + 1)
    out = {}
    pos = 1
    while s[i] != '}':
        i = _ws(s, i)
        key = None
        if s[i] == '[':
            j = s.index(']', i)
            key = s[i + 1:j].strip('\'"')
            i = _ws(s, j + 1)
            assert s[i] == '='
            i += 1
        else:
            m = re.match(r'([A-Za-z_][A-Za-z0-9_]*)\s*=', s[i:])
            if m:
                key = m.group(1)
                i += m.end()
        if key is None:
            key = pos
            pos += 1
        i = _ws(s, i)
        if s[i] == '{':
            out[key], i = _table(s, i)
        elif s[i] in '"\'':
            out[key], i = _string(s, i)
        else:
            out[key], i = _atom(s, i)
        i = _ws(s, i)
        if s[i] == ',':
            i = _ws(s, i + 1)
    return out, i + 1


def parse_payload(payload):
    """'return {...}' -> dict"""
    s = payload.strip()
    if s.startswith('return'):
        s = s[6:]
    s = s.strip()
    val, _ = _table(s, 0)
    return val


def b32(v):
    """Base-32 decode for TSM's AppData value encodings — matches
    UnpackData in LibTSMService/AuctionDB.lua verbatim: tonumber(v,32),
    and tokens longer than 6 chars split into hi*2^30 + lo because
    Lua's tonumber can't represent >32-bit base conversions. The old
    base-36 guess mispriced every TSM-derived field ~20-30%."""
    if not isinstance(v, str) or not re.fullmatch(r'[0-9A-Z]+', v):
        return v
    try:
        if len(v) <= 6:
            return int(v, 32)
        return int(v[:-6], 32) * (1 << 30) + int(v[-6:], 32)
    except ValueError:
        return None  # a W-Z token can't be base-32 — corrupt, not data


def rows_of(chunk):
    """Yield dict rows for a parsed chunk payload."""
    if 'fields' not in chunk or 'data' not in chunk:
        return
    fields = [chunk['fields'][i] for i in sorted(chunk['fields'])
              if isinstance(i, int)]
    for ri in sorted(chunk.get('data', {})):
        if not isinstance(ri, int):
            continue
        row = chunk['data'][ri]
        yield {fields[k - 1]: row[k] for k in sorted(row) if isinstance(k, int)
               and k - 1 < len(fields)}


# ---------- chunk collection ----------

def read_chunks(path):
    """-> { (tag, scope): {downloadTime, fields, data} }, newest wins."""
    chunks = {}
    with open(path, 'r', encoding='utf-8', errors='replace') as fh:
        for line in fh:
            m = CHUNK_RE.search(line)
            if not m:
                continue
            tag, scope, payload = m.groups()
            chunk = parse_payload(payload)
            # header fields are decimal, not base-32 — _atom leaves
            # all [0-9A-Z]+ tokens as strings, so coerce explicitly
            if 'downloadTime' in chunk:
                chunk['downloadTime'] = int(chunk['downloadTime'])
            key = (tag, scope)
            if key not in chunks or chunk['downloadTime'] > chunks[key]['downloadTime']:
                chunks[key] = chunk
    return chunks


# ---------- commands ----------

def cmd_dump(path):
    chunks = read_chunks(path)
    print(f'{len(chunks)} chunks')
    for (tag, scope), c in sorted(chunks.items()):
        if 'fields' not in c:
            print(f'\n{tag} [{scope}]  (no fields/data — keys: '
                  f'{[k for k in c if not isinstance(k, int)]})')
            continue
        fields = [c['fields'][i] for i in sorted(c['fields'])
                  if isinstance(i, int)]
        n = sum(1 for k in c.get('data', {}) if isinstance(k, int))
        print(f'\n{tag} [{scope}]  rows={n}  dl={c["downloadTime"]} '
              f'({time.strftime("%H:%M", time.localtime(c["downloadTime"]))})')
        print(f'  fields={fields}')
        for j, row in enumerate(rows_of(c)):
            if j >= 3:
                break
            dec = {k: (v if k == 'itemString' else b32(v))
                   for k, v in row.items()}
            print(f'  {dec}')


def _first(rows, *keys):
    for r in rows:
        for k in keys:
            if k in r:
                return r[k]


VENDOR_BUY_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'vendor_buy.json')
RECIPE_SOURCES_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'recipe_sources.json')
RECIPE_BANDS_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'recipe_bands.json')
FISH_POOLS_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'fish_pools.json')
DROP_SOURCES_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'drop_sources.json')
VENDOR_INF_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'vendor_inf.json')
ML_MODELS_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'ml_models.json')
# the ml_models.json contract this brain reads (brain/ml/export.py
# writes it); any other version is refused and the heuristics stand
ML_MODEL_V = 5
_ML_CACHE = {}


def load_recipe_sources():
    """recipe-acquisition table — frozen artifact built by
    import_recipe_db.py from a cmangos classic-db dump; shipped with
    the release like vendor_buy.json. Keys are recipe spell ids (the
    same ids C_TradeSkillUI returns as recipeID); values are lists of
    {kind,name,cost?/chance?} source records."""
    try:
        with open(RECIPE_SOURCES_PATH, encoding='utf-8') as fh:
            return {int(k): v for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        return {}


def load_recipe_bands():
    """skill-up band table — frozen artifact built by
    import_vmangos_db.py from vmangos skill_line_ability data. Keys
    are recipe spell ids; values {skill,req,min,max,auto} where the
    vmangos stepped model derives color edges: orange <yellow=min,
    green=(min+max)//2, gray=max>. Powers T.Bands in the addon."""
    try:
        with open(RECIPE_BANDS_PATH, encoding='utf-8') as fh:
            return {int(k): v for k, v in json.load(fh).items()
                    if isinstance(v, dict)}
    except (OSError, ValueError):
        return {}


def load_fish_pools():
    """fishing-pool spawn points — frozen artifact built by
    import_vmangos_db.py from vmangos gameobject type-25 rows.
    A flat list of {name,c,n,w,rs} in world yards — the school/
    open-water split's known-spawn half. Coordinate frame verified
    against live UnitPosition captures (x->n, y->w, map->c)."""
    try:
        with open(FISH_POOLS_PATH, encoding='utf-8') as fh:
            rows = json.load(fh)
            return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def load_drop_sources():
    """item-drop table — frozen artifact built by import_drop_db.py
    from a vmangos classic-db dump; shipped with the release like
    vendor_buy.json. Keys are dropped-item ids; values are lists of
    {src,name,chance,via,qty?} records where src carries the live
    capture scheme (c<npcID>/o<objectID>/i<itemID> plus d<> disenchant
    groups and f<> zone ids)."""
    try:
        with open(DROP_SOURCES_PATH, encoding='utf-8') as fh:
            return {int(k): v for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        return {}


def load_vendor_buy(path):
    """vendor-sell table — a frozen artifact (`vendor_buy.json`, tracked
    in the repo and regenerated on each content release — see the
    api-feed proposal §6) is the production source. The live scrape of
    TSM's LibTSMData remains only as a dev-side fallback while TSM is
    still installed; a TSM-less install always has the artifact."""
    try:
        with open(VENDOR_BUY_PATH, encoding='utf-8') as fh:
            return {int(k): int(v)
                    for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        pass
    addons = os.path.dirname(os.path.dirname(path))
    f = os.path.join(addons, 'TradeSkillMaster', 'LibTSMData',
                     'Item', 'VendorSell.lua')
    out = {}
    try:
        src = open(f, encoding='utf-8', errors='replace').read()
    except OSError:
        return out
    m = re.search(r'VendorSell\.Retail\s*=\s*\{(.*?)\n\}', src, re.S)
    if not m:
        return out
    for iid, cost in re.findall(r'\["i:(\d+)"\]\s*=\s*(\d+)', m.group(1)):
        out[int(iid)] = int(cost)
    return out


def load_ml_models(path=None):
    """The trained-model artifact {model_v, trained_t, metrics, weights}
    or None. None — missing, unreadable, malformed or an unknown model_v
    — means every emit field keeps its heuristic value. Re-read only
    when the file changes; a refusal logs once per file version."""
    path = os.path.abspath(path if path is not None else ML_MODELS_PATH)
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = (path, st.st_mtime_ns, st.st_size)
    if _ML_CACHE.get('sig') == sig:
        return _ML_CACHE['art']
    art = None
    try:
        with open(path, encoding='utf-8') as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as e:
        LOG.warning('ml_models.json unreadable (%s) — heuristics only', e)
    else:
        if (not isinstance(raw, dict) or type(raw.get('model_v')) is not int
                or raw['model_v'] != ML_MODEL_V):
            LOG.warning('ml_models.json model_v %r is not %d — refused, '
                        'heuristics only',
                        raw.get('model_v') if isinstance(raw, dict) else raw,
                        ML_MODEL_V)
        elif not (isinstance(raw.get('weights'), dict)
                  and isinstance(raw.get('metrics'), dict)):
            LOG.warning('ml_models.json lacks weights/metrics — refused')
        else:
            art = raw
    _ML_CACHE.clear()
    _ML_CACHE.update(sig=sig, art=art)
    return art


def _load_value_model(now, path=None):
    art = load_ml_models(path)
    value = art and art['weights'].get('value')
    if value is None or not art:
        return None, None
    if __package__:
        from . import value_model
    else:
        import value_model
    trained = art.get('trained_t')
    if (not value_model.finite(trained)
            or not 0 <= now - trained < value_model.MAX_MODEL_AGE):
        return None, None
    if 'predictor' not in _ML_CACHE:
        try:
            _ML_CACHE['predictor'] = value_model.Predictor(value)
        except (TypeError, KeyError, ValueError, OverflowError) as exc:
            LOG.warning('ml_models.json value model refused (%s) — heuristics only', exc)
            _ML_CACHE['predictor'] = None
    return _ML_CACHE['predictor'], value_model


def _load_demand_model(now, path=None):
    art = load_ml_models(path)
    demand = art and art['weights'].get('demand')
    if demand is None or not art:
        return None, None
    if __package__:
        from . import demand_model
    else:
        import demand_model
    trained = art.get('trained_t')
    if (not demand_model.finite(trained)
            or not 0 <= now - trained < demand_model.MAX_MODEL_AGE):
        return None, None
    if 'demand_predictor' not in _ML_CACHE:
        try:
            _ML_CACHE['demand_predictor'] = \
                demand_model.Predictor(demand)
        except (TypeError, KeyError, ValueError, OverflowError) as exc:
            LOG.warning('ml_models.json demand model refused (%s) — '
                        'heuristics only', exc)
            _ML_CACHE['demand_predictor'] = None
    return _ML_CACHE['demand_predictor'], demand_model


def load_vendor_inf():
    """infinite-supply item set — a frozen artifact (`vendor_inf.json`,
    built by import_vendor_db.py from npc_vendor maxcount=0 rows).
    A reset needs a supply ceiling; anything a merchant restocks
    forever has none. Emitted as {id: 1} for O(1) client lookups."""
    try:
        with open(VENDOR_INF_PATH, encoding='utf-8') as fh:
            return {int(i): 1 for i in json.load(fh)}
    except (OSError, ValueError):
        return {}


def tsm_items(chunks, realm=None):
    """Parse AUCTIONDB chunks -> (items_by_scope, data_age, realm_age,
    region_age). Realm chunks land under their own scope
    ('Normal-Alliance'); region rows overlay onto every realm scope
    (region stats are realm-agnostic). realm = configured scope —
    when set, only that scope's realm rows are consumed (cross-realm
    pollution guard); without it every realm scope gets its own
    entry."""
    data_age = realm_age = region_age = 0
    # scope -> iid -> raw decoded record; '_region' holds region rows
    per_scope = {'_region': {}}
    for (tag, scope), c in chunks.items():
        if not tag.startswith('AUCTIONDB'):
            continue
        is_region = scope.endswith('-US') or '_REGION_' in tag
        if realm and not is_region and scope != realm:
            continue
        data_age = max(data_age, c['downloadTime'])
        if is_region:
            region_age = max(region_age, c['downloadTime'])
        else:
            realm_age = max(realm_age, c['downloadTime'])
        bucket = per_scope.setdefault(
            '_region' if is_region else scope, {})
        for row in rows_of(c):
            isr = row.get('itemString')
            if isr is None:
                continue
            item_id = int(isr) if isinstance(isr, int) else \
                int(isr.split(':')[1]) if isinstance(isr, str) and isr.startswith('i:') else \
                int(isr) if isinstance(isr, str) and isr.isdigit() else None
            if item_id is None:
                continue
            rec = bucket.setdefault(item_id, {})
            for k, v in row.items():
                if k == 'itemString':
                    continue
                if is_region:
                    rec.setdefault('region', {})[k] = b32(v)
                else:
                    rec[k] = b32(v)

    # shape each scope: realm rows + region overlay
    items_by_scope = {}
    for scope, bucket in per_scope.items():
        if scope == '_region':
            continue
        items = {}
        for item_id, rec in bucket.items():
            region = dict(per_scope['_region'].get(item_id, {})
                          .get('region', {}))
            region.update(rec.get('region', {}))
            p = rec.get('marketValue') or rec.get('marketValueRecent') \
                or rec.get('minBuyout') or rec.get('historical')
            if not p:
                p = region.get('regionMarketValue') \
                    or region.get('regionHistorical')
            if not p:
                LOG.debug('item %s: no price fields — skipped', item_id)
                continue
            # regionSoldPerDay is a raw count — TSM displays it unscaled in
            # its tooltip (regionSalePercent is the only permille field).
            # regionSale is a PRICE, not a rate — falling back to it
            # emitted copper values as "units/day" (vel=6600 on dead
            # items). Absent rate data stays nil, honestly.
            vel = region.get('regionSoldPerDay')
            out = {'p': p, 'p10': int(p * 0.85), 'p90': int(p * 1.15)}
            # v2: pass every source field through with compact keys — the
            # pricing engine resolves db* names to these (see Pricing.lua)
            for k, v in (
                ('mkt',    rec.get('marketValue')),         # dbmarket
                ('mb',     rec.get('minBuyout')),           # dbminbuyout
                ('hist',   rec.get('historical')),          # dbhistorical
                ('recent', rec.get('marketValueRecent')),
                ('sup',    rec.get('numAuctions')),
                ('rmkt',   region.get('regionMarketValue')),  # dbregionmarketavg
                ('rhist',  region.get('regionHistorical')),   # dbregionhistorical
                ('rsale',  region.get('regionSale')),         # dbregionsale
                ('rsalep', region.get('regionSalePercent')),  # permille — /1000 at read
            ):
                if v:
                    out[k] = v
            if vel:  # dbregionsalerate
                out['vel'] = round(vel) if vel >= 10 else round(vel, 1)
                out['tsmVel'] = out['vel']
                out['velSource'] = 'tsm'
            sig = reset_signal(out)
            if sig:
                out['reset'] = sig
            items[item_id] = out
        items_by_scope[scope] = items
    return items_by_scope, data_age, realm_age, region_age


def cmd_emit(path, out_path, realm=None):
    chunks = read_chunks(path)
    items_by_scope, data_age, realm_age, region_age = \
        tsm_items(chunks, realm)
    # realm-aware emit: scopes mirror cmd_book's shape so the addon's
    # realms[GM.Scope()] lookup works on either feed; flat items is
    # the primary scope for legacy readers
    realms = {s: {'items': items, 'dataAge': realm_age or data_age,
                  'generated': int(time.time())}
              for s, items in items_by_scope.items()}
    primary = realm or max(realms, key=lambda s: len(realms[s]['items']),
                           default=None)
    flat = realms.get(primary, {})

    db = {
        'version': 3,
        'source': 'tsm',
        'filedBugs': [
            {'id': rid, 'url': url} for rid, url in load_filed().items()],
        'generated': int(time.time()),
        'dataAge': data_age,      # newest downloadTime across all chunks
        'realmAge': realm_age,    # realm-scope chunks only (≈ TSM "Realm Data")
        'regionAge': region_age,  # region-scope chunks only (≈ TSM "Region Data")
        'realms': realms,
        'items': flat.get('items', {}),
        'vendorBuy': load_vendor_buy(path),  # TSM VendorSell.Retail → id=cost
        'vendorInf': load_vendor_inf(),
        'recipeSources': load_recipe_sources(),
        'skillBands': load_recipe_bands(),
        'fishPools': load_fish_pools(),
        'dropSources': load_drop_sources(),
    }

    write_db(db, out_path)
    LOG.info('emitted %d scopes %d items -> %s (%d KB)',
             len(realms), sum(len(r['items']) for r in realms.values()),
             out_path, os.path.getsize(out_path) // 1024)
    return sum(len(r['items']) for r in realms.values())


_IDENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')
_LUA_KW = frozenset(
    'and break do else elseif end false for function goto if in '
    'local nil not or repeat return then true until while'.split())


def _enc_key(k):
    # numeric keys index directly; identifier-safe names go bare;
    # anything else ("Realm-Faction" scopes, hyphens, spaces) must
    # be bracket-quoted — a bare CAMWOWUS1Realm5PvE-Alliance= breaks
    # the whole generated file at load. Identifier-shaped Lua
    # keywords ("in", "end") must bracket too — the writs inbox's
    # 'in' key broke the emit exactly this way.
    if isinstance(k, int):
        return f'[{k}]'
    if _IDENT.fullmatch(str(k)) and str(k) not in _LUA_KW:
        return str(k)
    return '["%s"]' % str(k).replace('\\', '\\\\').replace('"', '\\"')


_LUA_CHUNK_BUDGET = 1024
_LUA_CHUNK_TABLE = '_gm_table({'
_LUA_CHUNK_FN = 'function()return {'
_LUA_CHUNK_HELPER = (
    'local function _gm_table(chunks)\n'
    '  local result = {}\n'
    '  for i = 1, #chunks do\n'
    '    for k, v in pairs(chunks[i]()) do result[k] = v end\n'
    '  end\n'
    '  return result\n'
    'end\n'
)


def _enc_fields(table):
    return ((_enc_key(k), v) for k, v in table.items()
            if v is not None
            and not (isinstance(v, float) and not math.isfinite(v)))


def _enc(v):
    # Keep the DB root literal for the boards splice. Its fixed set of
    # fields each spends at most one chunk budget in the main function.
    return '{' + ','.join(k + '=' + _enc_value(x)[0]
                          for k, x in _enc_fields(v)) + '}'


def _enc_value(v):
    if isinstance(v, (dict, list, tuple)):
        positional = not isinstance(v, dict)
        fields = enumerate(v, 1) if positional else _enc_fields(v)
        chunks, entries, cost = [], [], 1
        for key, value in fields:
            encoded, weight = _enc_value(value)
            if entries and cost + weight + 1 > _LUA_CHUNK_BUDGET:
                chunks.append(entries)
                entries, cost = [], 1
            entries.append((key, encoded))
            cost += weight + 1
        if not chunks:
            return ('{' + ','.join(x if positional else k + '=' + x
                                   for k, x in entries) + '}', cost)
        chunks.append(entries)
        funcs = []
        for entries in chunks:
            literal = ','.join((f'[{k}]' if positional else k) + '=' + x
                               for k, x in entries)
            funcs.append(_LUA_CHUNK_FN + literal + '}end')
        return _LUA_CHUNK_TABLE + ',\n'.join(funcs) + '})', len(funcs) + 2
    # a bare nan/inf would emit 'inf'/'nan' — invalid Lua that
    # breaks the whole generated file at load
    if isinstance(v, float) and not math.isfinite(v):
        return 'nil', 1
    if isinstance(v, str):
        # Lua string literal — raw backslashes are invalid escapes
        # ("E:\Battle.net" fails the whole file at load; \b is a
        # real escape that mangles to a control char). Keys already
        # escape via _enc_key; values needed the same.
        return '"' + (v.replace('\\', '\\\\')
                       .replace('"', '\\"')
                       .replace('\n', '\\n')
                       .replace('\r', '\\r')) + '"', 1
    if v is True:
        return 'true', 1
    if v is False:
        return 'false', 1
    return repr(v), 1


def _with_chunk_helper(text):
    if _LUA_CHUNK_TABLE in text and _LUA_CHUNK_HELPER not in text:
        start = text.index('GoblinMindDB = {')
        return text[:start] + _LUA_CHUNK_HELPER + text[start:]
    return text


_DB_PUBLISH_LOCK = threading.Lock()


def write_db(db, out_path):
    """Atomically write GoblinMindDB to one destination."""
    _write_db_bytes(_encode_db(db), out_path)


def _encode_db(db):
    def invalid(path, expected):
        message = f'refusing to emit GoblinMindDB: {path} must be {expected}'
        LOG.error('%s', message)
        raise ValueError(message)

    def number(value):
        return type(value) is int or (type(value) is float and math.isfinite(value))

    scopes = [('items', db.get('items', {}))]
    scopes.extend((f'realms[{scope!r}].items', rows.get('items', {}))
                  for scope, rows in db.get('realms', {}).items())
    for path, items in scopes:
        for iid, row in items.items():
            if 'reset' not in row:
                continue
            signal = row['reset']
            where = f'{path}[{iid!r}].reset'
            if (not isinstance(signal, dict) or not number(signal.get('a'))
                    or not isinstance(signal.get('as'), str)):
                invalid(where, 'an in-house reset table with numeric a and string as')
            for key in (*RESET_FACTS, 'below', 'gap', 'ev', 'uc', 'eq',
                        'q', 'c'):
                if key in signal and not number(signal[key]):
                    invalid(f'{where}.{key}', 'numeric')

    for scope, rows in db.get('realms', {}).items():
        plan = rows.get('plan')
        if plan is None:
            continue
        where = f'realms[{scope!r}].plan'
        if (not isinstance(plan, dict) or not number(plan.get('b'))
                or not isinstance(plan.get('p'), list)):
            invalid(where, 'a table with numeric b and list p')
        for pick in plan['p']:
            if not isinstance(pick, dict):
                invalid(f'{where}.p[]', 'a table')
            for key in ('i', 'q', 'c', 'e', 'u', 'r'):
                if not number(pick.get(key)):
                    invalid(f'{where}.p[].{key}', 'numeric')

    for name in ('vendorInf', 'vendorBuy'):
        if name not in db:
            continue
        table = db[name]
        if not isinstance(table, dict) or any(
                type(iid) is not int or not number(value)
                for iid, value in table.items()):
            invalid(name, 'an item-ID to number map')

    return _with_chunk_helper(
        '-- generated by goblin_brain.py — do not edit\n'
        'GoblinMindDB = ' + _enc(db) + '\n').encode('utf-8')


def _write_db_bytes(data, out_path):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out_path),
                               suffix='.tmp')
    with os.fdopen(fd, 'wb') as fh:
        fh.write(data)
    with _DB_PUBLISH_LOCK:
        _atomic_replace(tmp, out_path)


_IDENT_SCAN = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def _str_end(text, pos):
    """Offset just past the closing quote of the string at pos —
    _enc escapes \\ and \\" so this is the whole contract."""
    n = len(text)
    pos += 1
    while pos < n:
        c = text[pos]
        if c == '\\':
            pos += 2
            continue
        if c == '"':
            return pos + 1
        pos += 1
    return n


def _value_end(text, pos):
    """End offset of the top-level table value starting at pos —
    the next ',' at depth 1 or the '}' that closes GoblinMindDB.
    Depth+string aware: 'boards' appears nested under 'backend' too,
    so a naive find() can splice the wrong span."""
    n, depth = len(text), 1
    while pos < n:
        c = text[pos]
        if c == '"':
            pos = _str_end(text, pos)
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return pos
        elif c == ',' and depth == 1:
            return pos
        pos += 1
    return n


def _db_splice(text, updates):
    """Replace top-level `key=` values inside the emitted
    GoblinMindDB table — the boards-patch emit's writer.
    Returns the spliced text, or None when a wanted key is absent
    at top level (foreign/stale file — caller falls back to a full
    emit)."""
    head = 'GoblinMindDB = {'
    i = text.find(head)
    if i < 0:
        return None
    pos, n, depth = i + len(head), len(text), 1
    out, last = [text[:pos]], pos
    updates = dict(updates)
    while pos < n and depth > 0:
        c = text[pos]
        if c == '"':
            pos = _str_end(text, pos)
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
        elif depth == 1 and (c.isalpha() or c == '_'):
            m = _IDENT_SCAN.match(text, pos)
            if m and m.end() < n and text[m.end()] == '=':
                vend = _value_end(text, m.end() + 1)
                k = m.group(0)
                if k in updates:
                    out.append(text[last:m.end() + 1])
                    out.append(_enc_value(updates.pop(k))[0])
                    last = vend
                pos = vend
                continue
        pos += 1
    if updates:
        return None
    out.append(text[last:])
    return _with_chunk_helper(''.join(out))


# ---------- in-house feed: book + ledger -> GoblinMindDB ----------
# Replaces TSM's AppData as the data source: the addon's persistent AH
# book (GoblinMindSettings.book) is the current snapshot; the brain
# owns the time series (book_history.json) and computes market value,
# and the ledger's sell transactions give real sale velocity. Same
# GoblinMindDB schema — the addon can't tell the feeds apart.

HIST_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'book_history.json')
HIST_KEEP = 14 * 86400   # full-resolution book snapshots
HIST_DAILY_KEEP = 90 * 86400  # daily-median tier (book_daily.json)
HIST_KEEP_OVERRIDE = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'hist_keep.txt')


def _hist_keep():
    """Full-res retention in seconds. Default HIST_KEEP; a
    `hist_keep.txt` beside this file holding one integer (days)
    overrides it — the debug switch for retaining full-resolution
    books beyond 14d (daily tier still rolls at its own bound)."""
    try:
        with open(HIST_KEEP_OVERRIDE, encoding='utf-8') as fh:
            days = int(fh.read().strip())
        if days > 0:
            return days * 86400
    except (OSError, ValueError):
        pass
    return HIST_KEEP
VEL_DAYS = 7             # ledger window for sales/day
_LUA_NUMBER = re.compile(r'-?\d+\.?\d*([eE][+-]?\d+)?', re.ASCII)
_LUA_WORD = re.compile(r'[A-Za-z_]\w*', re.ASCII)
_LUA_FIELD = re.compile(r'[A-Za-z_]\w*\s*=', re.ASCII)
_LUA_WHITESPACE = ' \t\n\r\f\v'


def _lua_ws(s, i):
    while i < len(s) and s[i] in _LUA_WHITESPACE:
        i += 1
    return i


def _lua_value(s, i, *, strict=False, chunked=True):
    """Parse one Lua literal at i. Returns (value, next_i)."""
    i = _lua_ws(s, i)
    if i >= len(s):
        if strict:
            raise ValueError('expected a literal value')
        return None, i
    ch = s[i]
    if ch == '{':
        return _lua_table(s, i + 1, strict=strict, chunked=chunked)
    if chunked and s.startswith(_LUA_CHUNK_TABLE, i):
        return _lua_chunk_table(s, i + len(_LUA_CHUNK_TABLE), strict=strict)
    if ch in '"\'':
        j, out = i + 1, []
        while j < len(s) and s[j] != ch:
            if s[j] == '\\' and j + 1 < len(s):
                if strict and s[j + 1] not in "\\\"'nr":
                    raise ValueError('invalid string escape')
                out.append(s[j + 1]); j += 2
            else:
                if strict and s[j] in '\r\n':
                    raise ValueError('unterminated quoted string')
                out.append(s[j]); j += 1
        if strict and j == len(s):
            raise ValueError('unterminated quoted string')
        return ''.join(out), j + 1
    if s.startswith('[[', i):
        j = s.find(']]', i + 2)
        if strict and j < 0:
            raise ValueError('unterminated long string')
        return s[i + 2:j], j + 2
    m = _LUA_NUMBER.match(s, i)
    if m:
        txt = m.group(0)
        try:
            return (float(txt) if any(c in txt for c in '.eE')
                    else int(txt)), m.end()
        except ValueError:
            pass
    m = _LUA_WORD.match(s, i)
    if m:
        w = m.group(0)
        if strict and w not in ('true', 'false', 'nil'):
            raise ValueError('expected a literal value')
        v = {'true': True, 'false': False, 'nil': None}.get(w, w)
        return v, m.end()
    if strict:
        raise ValueError('expected a literal value')
    return None, i + 1


def _lua_chunk_table(s, i, *, strict=False):
    """Read the emitted chunk constructors as literals, without running Lua."""
    table = {}
    while s.startswith(_LUA_CHUNK_FN, i):
        chunk, i = _lua_table(s, i + len(_LUA_CHUNK_FN), strict=strict)
        if s[i:i + 3] != 'end':
            break
        table.update(chunk)
        i = _lua_ws(s, i + 3)
        if s[i:i + 2] == '})':
            return table, i + 2
        if s[i:i + 1] != ',':
            break
        i = _lua_ws(s, i + 1)
    raise ValueError('invalid GoblinMindDB table chunks')


def _lua_table(s, i, *, strict=False, chunked=True):
    """Parse a Lua table ctor body (i is just past '{'). Keyed and
    positional entries both land in a dict."""
    t, pos = {}, 0
    while True:
        i = _lua_ws(s, i)
        while not strict and i < len(s) and s[i] in ',;':
            i = _lua_ws(s, i + 1)
        if strict and i >= len(s):
            raise ValueError('unterminated table')
        if i >= len(s) or s[i] == '}':
            return t, i + 1
        if s[i] == '[' and not (strict and s.startswith('[[', i)):
            k, j = _lua_value(s, i + 1, strict=strict, chunked=chunked)
            j = _lua_ws(s, j)
            if j < len(s) and s[j] == ']':
                j = _lua_ws(s, j + 1)
                if j < len(s) and s[j] == '=':
                    v, i = _lua_value(s, j + 1, strict=strict, chunked=chunked)
                    if strict and (k is None or isinstance(k, dict)):
                        raise ValueError('invalid literal table key')
                    t[k] = v
                    if strict:
                        i = _lua_field_end(s, i)
                    continue
            if strict:
                raise ValueError('invalid bracketed table field')
            i = j
        m = _LUA_FIELD.match(s, i)
        if m:
            key = m.group(0)[:-1]
            key = key.strip(_LUA_WHITESPACE) if strict else key.strip()
            if strict and (not _IDENT.fullmatch(key) or key in _LUA_KW):
                raise ValueError('invalid named table field')
            v, i = _lua_value(s, m.end(), strict=strict, chunked=chunked)
            t[key] = v
        else:
            v, i = _lua_value(s, i, strict=strict, chunked=chunked)
            pos += 1
            t[pos] = v
        if strict:
            i = _lua_field_end(s, i)


def _lua_field_end(s, i):
    i = _lua_ws(s, i)
    if i >= len(s):
        raise ValueError('unterminated table')
    if s[i] in ',;':
        return i + 1
    if s[i] == '}':
        return i
    raise ValueError('expected a table field separator')


class _SVSource:
    def __init__(self, path, raw):
        self.path = path
        self.raw = raw
        self._text = self._digest = None

    @property
    def text(self):
        if self._text is None:
            self._text = (self.raw.decode('utf-8', errors='replace')
                          .replace('\r\n', '\n').replace('\r', '\n'))
        return self._text

    @property
    def digest(self):
        if self._digest is None:
            self._digest = hashlib.sha1(self.raw).digest()
        return self._digest


def _sv_sources(paths):
    for path in paths:
        try:
            with open(path, 'rb') as fh:
                src = fh.read()
        except OSError:
            continue
        yield _SVSource(path, src)


def _sv_stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _parse_sv_tables(src, names):
    """Pull top-level NAME = {...} assignments out of a SavedVariables
    file. Only the subset of Lua SV files use is supported."""
    out = {}
    for name in names:
        m = re.search(r'(?m)^' + re.escape(name) + r'\s*=\s*\{', src)
        if m:
            t, _ = _lua_table(src, m.end())
            out[name] = t
    return out


def load_sv_tables(path, names):
    for source in _sv_sources([path]):
        return _parse_sv_tables(source.text, names)
    return {}


def ledger_sells(bychar):
    """Per-transaction sell truth from GoblinMindLedger.byChar — the
    only "actually sold" labels. Ledger.lua writes one row per sale
    ({t, ty='sell', i, q, u, x={auctionID}}, TX_CAP 5000 per char), so
    the brain sees price, qty and time per sale, not just the itemStats
    aggregates. Yields (char_key, itemID, ts, qty, unit_price)."""
    for ck, char in bychar.items():
        tx = (char or {}).get('transactions') or {}
        for row in (tx.values() if isinstance(tx, dict) else tx):
            if (isinstance(row, dict) and row.get('ty') == 'sell'
                    and row.get('i')):
                yield (ck, int(row['i']), int(row.get('t') or 0),
                       int(row.get('q') or 1), row.get('u'))


def ledger_failures(bychar):
    """Per-transaction UNSOLD truth — expire/cancel rows journaled by
    the addon's mail scan and AuctionExpired/Removed notifications.
    x.ask carries the asking price that failed (when the enum row was
    still in the cache), so the dataset knows WHICH price didn't
    clear, not just that a listing came back. Yields
    (char_key, itemID, ts, qty, kind, ask)."""
    for ck, char in bychar.items():
        tx = (char or {}).get('transactions') or {}
        for row in (tx.values() if isinstance(tx, dict) else tx):
            if (isinstance(row, dict)
                    and row.get('ty') in ('expire', 'cancel')
                    and row.get('i')):
                x = row.get('x') or {}
                yield (ck, int(row['i']), int(row.get('t') or 0),
                       int(row.get('q') or 1), row['ty'],
                       x.get('ask') if isinstance(x, dict) else None)


def canon_scopes(scopes):
    """{scope: canonical scope}. On Forever GetNormalizedRealmName can
    answer "", so GM.Scope() writes '-Alliance' while the realm's own
    'CAMWOWUS1Realm5PvE-Alliance' goes quiet; 'Realm-Alliance' is the
    client's literal realm fallback and 'REALM-?' is the faction-dark
    variant. An anonymous half maps to the one named scope matching
    on the other axis (faction for realm-orphans, squashed realm for
    faction-orphans); with none, or several (ambiguous), it stays its
    own scope."""
    def _nrm(s):
        return re.sub(r'[^a-z0-9]', '', s.lower())
    by_fac, by_realm = {}, {}
    for s in scopes:
        realm, sep, faction = s.rpartition('-')
        if sep and faction != '?' and realm not in ('', 'Realm'):
            by_fac.setdefault(faction, set()).add(s)
            by_realm.setdefault(_nrm(realm), set()).add(s)
    out = {}
    for s in scopes:
        realm, sep, faction = s.rpartition('-')
        same = ()
        if sep:
            if faction == '?' and realm not in ('', 'Realm'):
                same = by_realm.get(_nrm(realm), ())
            elif faction != '?' and realm in ('', 'Realm'):
                same = by_fac.get(faction, ())
        out[s] = next(iter(same)) if len(same) == 1 else s
    return out


def fold_scopes(by_scope, scopes=(), key=lambda r: r[0]):
    """Fold alias scopes of a {scope: {iid: [[ts, ...], ...]}} table
    into their canonical scope (canon_scopes over its keys plus
    `scopes`). Rows dedupe on `key` (default the ts / date field), so
    a re-fold never double-counts. Returns the number of rows moved."""
    canon = canon_scopes(set(by_scope) | set(scopes))
    moved = 0
    for alias, target in canon.items():
        if alias == target or alias not in by_scope:
            continue
        dst = by_scope.setdefault(target, {})
        for iid, rows in by_scope.pop(alias).items():
            have = {key(r): r for r in dst.get(iid) or () if r}
            for r in rows or ():
                if r and key(r) not in have:
                    have[key(r)] = r
                    moved += 1
            dst[iid] = sorted(have.values(), key=lambda r: r[0])
    return moved


def load_book_hist(scopes=()):
    try:
        with open(HIST_PATH, encoding='utf-8') as fh:
            hist = json.load(fh)
    except (OSError, ValueError):
        return {}
    # migrate pre-scope history into 'default'
    if hist and not any(isinstance(v, dict) for v in hist.values()):
        hist = {'default': hist}
    moved = fold_scopes(hist, scopes)
    if moved:
        LOG.info('book history: folded %d records into canonical scopes',
                 moved)
    return hist


HIST_DAILY_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'book_daily.json')


def load_book_daily(scopes=()):
    """{scope: {iid: [[date, mb_med, sup_med, n_max, samples], ...]}} —
    book history's 90d tier, one row per UTC day (date 'YYYY-MM-DD')."""
    try:
        with open(HIST_DAILY_PATH, encoding='utf-8') as fh:
            daily = json.load(fh)
    except (OSError, ValueError):
        return {}
    fold_scopes(daily, scopes)
    return daily


def save_book_daily(daily):
    tmp = HIST_DAILY_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(daily, fh)
    return _atomic_replace(tmp, HIST_DAILY_PATH)


def roll_book_hist(hist, daily, now):
    """Tiered retention into `daily`, in place. Full-resolution records
    whose whole UTC day is older than HIST_KEEP collapse into one daily
    row [date, mb_med, sup_med, n_max, samples]; daily rows drop past
    HIST_DAILY_KEEP. A day already rolled is never rolled again, so a
    re-run cannot double-count. `hist` is only read — cull_book_hist
    drops the rolled records once the daily tier is saved. Returns
    (records rolled, daily rows written, daily rows culled)."""
    cutoff = now - _hist_keep()
    oldest = time.strftime('%Y-%m-%d',
                           time.gmtime(max(0, now - HIST_DAILY_KEEP)))
    rolled = written = culled = 0
    for scope, items in hist.items():
        tier = daily.setdefault(scope, {})
        for iid, recs in items.items():
            days = {}
            for r in recs:
                if r and r[0] and (r[0] // 86400 + 1) * 86400 <= cutoff:
                    days.setdefault(r[0] // 86400, []).append(r)
            if not days:
                continue
            rows = tier.setdefault(iid, [])
            have = {row[0] for row in rows}
            for day, rs in sorted(days.items()):
                date = time.strftime('%Y-%m-%d', time.gmtime(day * 86400))
                if date in have or date < oldest:
                    continue
                rolled += len(rs)
                col = [[r[k] for r in rs if len(r) > k and r[k] is not None]
                       for k in (1, 2, 3)]
                rows.append([date, _median(col[0]), _median(col[1]),
                             max(col[2], default=None), len(rs)])
                written += 1
            rows.sort(key=lambda row: row[0])
    for scope, items in daily.items():
        for iid in list(items):
            rows = [row for row in items[iid] if row and row[0] >= oldest]
            culled += len(items[iid]) - len(rows)
            if rows:
                items[iid] = rows
            else:
                del items[iid]
    return rolled, written, culled


def cull_book_hist(hist, now):
    """Drop full-resolution records whose whole UTC day is older than
    HIST_KEEP (or the hist_keep.txt override). Returns the number
    dropped."""
    cutoff = now - _hist_keep()
    dropped = 0
    for items in hist.values():
        for iid, recs in items.items():
            keep = [r for r in recs if r and r[0]
                    and (r[0] // 86400 + 1) * 86400 > cutoff]
            dropped += len(recs) - len(keep)
            items[iid] = keep
    return dropped


def tier_book_hist(hist, now):
    """Roll old records into book_daily.json, then cull them from
    `hist` — only once the daily tier is on disk, so a dropped write
    loses nothing (the next pass rolls them again)."""
    daily = load_book_daily(hist)
    rolled, written, culled = roll_book_hist(hist, daily, now)
    if (written or culled) and not save_book_daily(daily):
        return
    if rolled or culled:
        LOG.info('book history: %d records rolled into %d daily rows, '
                 '%d daily rows past %dd dropped', rolled, written, culled,
                 HIST_DAILY_KEEP // 86400)
    cull_book_hist(hist, now)


SALES_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'sale_events.json')
# delta_record runs on both the emit thread and the backend pull —
# serialize the sale store's load-modify-save
_SALES_LOCK = threading.RLock()


def _sale_key(e):
    return tuple(e[:4])


def load_sale_events(scopes=()):
    """{scope: {iid: [[t, units, unit_price, lots_gone, prev_lots,
    cls], ...]}} — the durable sale-event store (see delta_record).
    Seeds from api_state's legacy 'sales' key until the first save.
    Alias scopes fold into their canonical scope like book history."""
    try:
        with open(SALES_PATH, encoding='utf-8') as fh:
            events = json.load(fh)
    except FileNotFoundError:
        events = _load_api_state().get('sales') or {}
    except (OSError, ValueError):
        events = {}
    fold_scopes(events, scopes, key=_sale_key)
    return events


def save_sale_events(events):
    tmp = SALES_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(events, fh)
    return _atomic_replace(tmp, SALES_PATH)


def save_book_hist(hist):
    tmp = HIST_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(hist, fh)
    _atomic_replace(tmp, HIST_PATH)


def _median(vals):
    vals = sorted(vals)
    n = len(vals)
    if not n:
        return None
    mid = n // 2
    return int((vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2))


# reset signal: computed in-house from raw fields for every item with
# a price anchor — TSM's precomputed verdict is never consumed. The
# anchor is the pre-suppression reference: the long-run median (hist)
# first, the 3d recent value next, the region figures last. Dumping
# drags mb and the recency-weighted p down; it barely moves a median.
# The client qualifies the opportunity (ladder cost, veln-confident
# velocity, margin) — this only carries the facts it needs.
RESET_BARGAIN = 0.85     # mb at or under anchor*this = bargain listed
RESET_ANCHORS = ('hist', 'recent', 'rhist', 'rmkt')
RESET_FACTS = ('mb', 'sup', 'vel', 'veln')


def reset_signal(it):
    src = next((k for k in RESET_ANCHORS if it.get(k)), None)
    if not src:
        return None
    try:
        anchor = int(it[src])
    except (TypeError, ValueError):
        return None
    sig = {'a': anchor, 'as': src}
    for k in RESET_FACTS:
        if it.get(k) is not None:
            sig[k] = it[k]
    mb = it.get('mb')
    if mb and isinstance(mb, (int, float)) and mb <= anchor * RESET_BARGAIN:
        # per unit: only the cheapest lot is known to sit at mb —
        # depth-weighted value is the client's ladder math
        sig['below'] = mb
        sig['gap'] = int(anchor * 0.95 - mb)
    return sig


# reset EV (M.D): modeled expected profit for the canonical sweep —
# buy every lot under the anchor, relist at the anchor, hold up to
# EV_HORIZON_DAYS. The demand model supplies E[units/day at the post
# price] (so `ev` exists only where that model answered); the book's
# lot fingerprints supply the sweep's qty/cost — the same ladder the
# client's Qualify walks; the book history supplies the item's own
# undercut rate `uc`, which discounts the sell-through rate
# linearly (an undercut listing stalls yours until it clears — the
# coarse honest fold, not a per-lot race simulation). Unsold units at
# the horizon are carried at salvage: the model's p10 floor, capped
# at basis — never credited above what the sweep paid.
EV_HORIZON_DAYS = 3          # ≈ resetStaleDays — the hold window
UC_SHRINK_K = 10             # pseudo-pairs pulling uc to the scope pool
UC_PRIOR = 0.3               # fallback pool rate when nothing observed
AH_CUT = 0.05
DEPOSIT_POSTS = 2            # ~48h postings inside the horizon
DEPOSIT_FRAC = 0.30          # ~30% MSV per posting (AH.lua fallback)
SALVAGE_DISCOUNT = 0.8       # unsold carry = 0.8×basis absent a p10


def _poisson_e_min(cap, lam):
    """E[min(cap, N)] for N ~ Poisson(lam): expected units sold when
    demand arrives at rate lam over the window against `cap` held.
    = sum_{j=0}^{cap-1} P(N > j); truncates once survival is
    negligible so huge caps don't iterate."""
    if lam <= 0 or cap <= 0:
        return 0.0
    term = math.exp(-lam)   # P(N = 0)
    cdf = term              # P(N <= j)
    total = 0.0
    for j in range(cap):
        surv = 1.0 - cdf
        if surv < 1e-9:
            break
        total += surv
        term *= lam / (j + 1)
        cdf += term
    return total


def _undercut_pairs(recs):
    """(hits, n) over an item's snapshot pairs: hit = the next
    observed mb undercut the current one — the base rate of posting
    at today's price and watching someone list below you."""
    hits = n = 0
    for i in range(len(recs) - 1):
        a, b = recs[i], recs[i + 1]
        if not (isinstance(a, (list, tuple)) and len(a) > 1
                and isinstance(b, (list, tuple)) and len(b) > 1):
            continue
        cur, nxt = a[1], b[1]
        if cur and nxt:
            n += 1
            hits += nxt < cur
    return hits, n


def reset_ev(sig, it, iid, lots, recs, vendor_cost, pool):
    """Adds ev/uc/eq to a reset signal when the modeled inputs exist;
    mutates sig, returns it. `pool` is the scope's pooled undercut
    (hits, n) for shrinkage."""
    dem = it.get('demand')
    if not (dem and dem.get('u') and dem['u'] > 0):
        return sig
    anchor = sig['a']
    qty = cost = 0
    pfx = '%s:' % iid
    for fp, c in (lots or {}).items():
        if not fp.startswith(pfx):
            continue
        # strip the known iid prefix first — 'v<id>:<sfx>:<lvl>'
        # variant keys carry their own colons, so positional fields
        # only line up after it (qty:unit plus an optional tl bucket)
        rest = fp[len(pfx):].split(':')
        if len(rest) < 2:
            continue
        try:
            q, u = int(rest[0]), int(rest[1])
        except ValueError:
            continue
        # lots under the anchor are the sweep; bidOnly/own never reach
        # the fingerprint map by construction
        if 0 < u < anchor and q > 0:
            qty += q * c
            cost += u * q * c
    if not qty:
        return sig
    avg = cost / qty
    ref = dem.get('p') or anchor
    v = dem['u'] * ((anchor / ref) ** (dem.get('e') or 0)) \
        if ref > 0 else dem['u']
    hits, n = _undercut_pairs(recs)
    ph, pn = pool or (0, 0)
    uc = (hits + (ph / pn if pn else UC_PRIOR) * UC_SHRINK_K) \
        / (n + UC_SHRINK_K)
    e_sold = _poisson_e_min(qty, v * (1 - uc) * EV_HORIZON_DAYS)
    p10 = it.get('p10')
    salvage = min(avg, p10) if p10 else avg * SALVAGE_DISCOUNT
    dep = (vendor_cost or 0) * qty * DEPOSIT_FRAC * DEPOSIT_POSTS
    sig['ev'] = int(e_sold * anchor * (1 - AH_CUT)
                    - cost + (qty - e_sold) * salvage - dep)
    sig['uc'] = round(uc, 3)
    sig['eq'] = int(round(e_sold))
    sig['q'] = qty
    sig['c'] = int(cost)
    return sig


def _market_value(samples, now):
    """Weighted trimmed mean of min-buyout samples [(ts, price), ...].

    Model: drop samples outside [med/3, 3*med] (manipulation spikes
    and dump listings), weight the survivors by recency (half-life
    ~4 days), then take a weighted mean trimmed 10% off each end of
    the price distribution. TSM's dbmarket is the same family —
    recency-weighted, trimmed — so `mkt` stays meaningfully comparable
    across the cutover. Returns int or None."""
    vals = [p for _, p in samples if p and p > 0]
    if not vals:
        return None
    med = _median(vals)
    kept = [(t, p) for t, p in samples
            if p and med / 3 <= p <= med * 3]
    if not kept:
        kept = [(t, p) for t, p in samples if p and p > 0]
    # a future-stamped sample (clock skew, corrupt SV) would overflow
    # the exponent and kill the emit — clamp age to 0 (freshest)
    w = sorted(
        ((2.0 ** (-max(0.0, now - t) / (4.0 * 86400)), p) for t, p in kept),
        key=lambda x: x[1])
    total = sum(x[0] for x in w)
    if total <= 0:
        return None
    cum, lo, hi = 0.0, 0, len(w)
    for i, (x, _) in enumerate(w):
        cum += x
        if cum <= total * 0.1:
            lo = i + 1
    cum = 0.0
    for i in range(len(w) - 1, -1, -1):
        cum += w[i][0]
        if cum <= total * 0.1:
            hi = i
    mid = w[lo:hi] or w
    return int(sum(x * p for x, p in mid) / sum(x for x, _ in mid))


def _history_price(row):
    # api-book rows store the ask CEILING in mbx (it feeds _obs_wall's
    # cap) — their price is the floor, mb. Addon rows use mbx as the
    # cheapest non-own ask, which IS the price.
    if row.get('api'):
        return row.get('mb')
    mbx = row.get('mbx')
    if isinstance(mbx, (int, float)) and mbx > 0:
        return mbx
    return None if mbx == -1 else row.get('mb')


def _obs_wall(e):
    """The item row's observed non-own ask wall: mbx2 preferred (the
    price behind a lone dump lot — one cheap bait re-anchors nothing),
    mbx next, mb last. mbx=-1 means own-only asks — the player's own
    price is no market read, so there is no bound."""
    wall = e.get('mbx2')
    if not isinstance(wall, (int, float)) or wall <= 0:
        wall = e.get('mbx')
    if not isinstance(wall, (int, float)) or wall <= 0:
        wall = None if e.get('mbx') == -1 else e.get('mb')
    return wall if isinstance(wall, (int, float)) and wall > 0 else None


def _sv_root(path, root=None):
    """WoW install root: feeds.json `root` if given, else derived —
    3 ups from an AppData.lua path, 4 from a SavedVariables file."""
    if root:
        return os.path.normpath(root)
    n = 4 if os.path.basename(path).lower() == 'goblinmind.lua' else 3
    return os.path.normpath(os.path.join(
        os.path.dirname(path), *(['..'] * n)))


def _existing_db_has_items(path):
    """True when the current output DB already prices items — the
    first literal or chunk starts with a bracketed item key.
    Lets the clobber guard protect a
    shipped DB on a fresh history too."""
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            head = fh.read(262144)
    except OSError:
        return False
    chunked = re.escape(_LUA_CHUNK_TABLE + _LUA_CHUNK_FN)
    return bool(re.search(r'items\s*=\s*(?:\{|' + chunked
                          + r')\[', head))


# ---------- Blizzard Game Data API feed (TSM-free pipeline) ----------
# Pulls the same raw snapshot TSM's app consumes — the connected-realm
# auction dump — and normalizes it into the in-game book's shape so
# cmd_book's merge/history machinery computes mkt/hist/recent from it.
# Credentials live in feeds.json under "api" (machine-local, never
# shipped); state lands next to the script like the other brain files.

API_STATE_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'api_state.json')
API_BOOK_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'api_book.json')
API_HOST = '{region}.api.blizzard.com'
API_TOKEN_URL = 'https://oauth.battle.net/token'


def _api_cfg():
    """feeds.json 'api' block — {} when absent. Shape:
    {namespace, client_id, client_secret, realm(s), houses,
     poll_minutes, region}. `realm`/`realms` accept our scope names
    ('Normal-Alliance') or realm names; each maps to a connected-realm
    ID once resolved. `houses` maps a scope to [ruleset, house] —
    Forever's auctions hang off rulesets, not realms."""
    return (load_feeds() or {}).get('api') or {}


def _load_api_state():
    try:
        with open(API_STATE_PATH, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _atomic_replace(tmp, path):
    """os.replace with a brief PermissionError retry — Windows blocks
    rename while ANY handle holds the target, and the emit thread's
    concurrent loads are exactly such a handle (the 12:48 api_state
    crash). A persistent failure drops the write, never the watcher."""
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            if attempt < 5:
                time.sleep(0.05 * (attempt + 1))
    LOG.warning('replace blocked — write dropped: %s', path)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def _save_api_state(st):
    if getattr(_EMIT_LOCAL, 'defer', False):
        # emit-thread writes MUST go through _api_put (key-scoped,
        # drained by the main loop) — a whole-st write here carries
        # keys loaded before the merge started and would revert
        # state the main loop touched meanwhile
        LOG.error('_save_api_state on emit thread — write dropped '
                  '(convert the call site to _api_put)')
        return
    tmp = API_STATE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(st, fh)
    _atomic_replace(tmp, API_STATE_PATH)


# --- emit-thread plumbing (watch runs cmd_book on a daemon thread) ---
# The main loop stays api_state's single writer: emit-thread saves
# queue here as {key: value} dicts and the loop merges them onto a
# fresh load, so a 5-min merge can never clobber order_results,
# boards, or anything else the loop wrote while it ran.
_EMIT_LOCAL = threading.local()
_DEFERRED_API = []
# serializes first-register paths — without it, main-loop and emit
# threads can both see "no token" and each register, the second
# silently invalidating the first's bearer
_REG_LOCK = threading.Lock()


def _api_put(st, *keys):
    """api_state write scoped to `keys` — the only save callable
    from inside cmd_book's graph. On the emit thread the write is
    queued for the main loop; on the main loop it merges the named
    keys onto a fresh load instead of writing back a stale whole-st
    snapshot."""
    if getattr(_EMIT_LOCAL, 'defer', False):
        _DEFERRED_API.append({k: st.get(k) for k in keys})
        return
    fresh = _load_api_state()
    for k in keys:
        fresh[k] = st.get(k)
    _save_api_state(fresh)


def _api_token(cfg):
    """client-credentials bearer, cached in api_state.json until ~1min
    before expiry. ~1 token request/day at normal poll cadence."""
    st = _load_api_state()
    tok = st.get('token') or {}
    if tok.get('access_token') and tok.get('exp', 0) > time.time() + 60:
        return tok['access_token']
    cred = base64.b64encode(('%s:%s' % (
        cfg['client_id'], cfg['client_secret'])).encode()).decode()
    req = urllib.request.Request(
        API_TOKEN_URL + '?grant_type=client_credentials',
        data=b'', method='POST')
    req.add_header('Authorization', 'Basic ' + cred)
    resp = json.load(urllib.request.urlopen(req, timeout=30))
    st['token'] = {'access_token': resp['access_token'],
                   'exp': time.time() + resp.get('expires_in', 86400)}
    _save_api_state(st)
    return resp['access_token']


def _api_get(cfg, path, params=None):
    """GET {region}.api.blizzard.com<path>?<params> with the bearer.
    One 401 retry (a cached token may be revoked mid-day)."""
    url = 'https://%s%s?%s' % (
        API_HOST.format(region=cfg.get('region', 'us')), path,
        urllib.parse.urlencode(params or {}))
    for attempt in (1, 2):
        req = urllib.request.Request(url)
        req.add_header('Authorization', 'Bearer ' + _api_token(cfg))
        try:
            return json.load(urllib.request.urlopen(req, timeout=120))
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 1:
                st = _load_api_state()
                st.pop('token', None)
                _save_api_state(st)   # force re-auth on retry
                continue
            raise


def _api_realm_names(cfg):
    """scope list from cfg['realms'] (dict keys = our scope names) or
    cfg['realm'] — strings like 'Normal-Alliance' (scope) or 'Normal'
    (bare realm name)."""
    realms = cfg.get('realms')
    if isinstance(realms, dict):
        return [k for k in realms if k and not str(k).startswith('_')]
    if isinstance(realms, list):
        return [r for r in realms if r]
    if cfg.get('realm'):
        return [cfg['realm']]
    return []


def api_resolve_realms(cfg):
    """scope name -> connected-realm ID. One realm/index request lists
    every realm with its connected_realm href inline; the ID is the
    trailing path segment. Cached in api_state.json — realm structure
    changes only on Blizzard-side merges."""
    names = _api_realm_names(cfg)
    if not names:
        return {}
    st = _load_api_state()
    known = st.get('realm_ids') or {}
    # a realms dict may pin IDs by hand — honor nonzero values and
    # resolve only the unpinned ones
    pinned = {k: int(v) for k, v in (cfg.get('realms') or {}).items()
              if isinstance(v, int) and v > 0}
    known.update({k.lower(): v for k, v in pinned.items()})
    want = {n.lower(): n for n in names}
    if all(n.lower() in known for n in names):
        return {n: known[n.lower()] for n in names}
    idx = _api_get(cfg, '/data/wow/realm/index',
                   {'namespace': cfg.get('namespace', 'dynamic-us'),
                    'locale': 'en_US'})
    for r in idx.get('realms', []):
        rname = str(r.get('name') or '').lower()
        rslug = str(r.get('slug') or '').lower()
        href = str((r.get('connected_realm') or {}).get('href') or '')
        m = re.search(r'/connected-realm/(\d+)', href)
        if not m:
            continue
        crid = int(m.group(1))
        for w in want:
            wl = w.lower()
            # our scope is 'Realm-Faction'; match on the realm part or
            # the slug — 'Normal-Alliance' hits realm 'Normal'
            realm_part = wl.split('-', 1)[0].replace(' ', '')
            if rname == wl or rname == realm_part or rslug == realm_part:
                known[wl] = crid
    st['realm_ids'] = known
    missing = [n for n in names if n.lower() not in known]
    prev_missing = st.get('realm_missing') or []
    st['realm_missing'] = missing
    _save_api_state(st)
    # a realm absent from Blizzard's index never resolves — emulator
    # realms aren't Blizzard realms. Warn once per change, and let the
    # watch loop mark api_last ok=False so the emit stops saying
    # 'configured' means 'working'
    if missing and missing != prev_missing:
        LOG.warning('api: realms not found in %s index: %s',
                    cfg.get('namespace'), ', '.join(missing))
    return {n: known[n.lower()] for n in names if n.lower() in known}


def _api_book(data, now):
    """One auction dump -> book-shaped {t, items, lots, api}. Same
    normalization for connected-realm and Forever ruleset dumps."""
    items, lots = {}, {}
    for a in data.get('auctions', []):
        iid = (a.get('item') or {}).get('id')
        qty = int(a.get('quantity') or 1)
        unit = a.get('unit_price')
        if unit is None:
            bo = a.get('buyout')
            unit = bo / qty if bo and qty else None
        if iid is None or not unit:
            continue
        u = int(round(unit))
        e = items.setdefault(iid, {'mb': None, 'mbx': 0, 'mbx2': 0,
                                   'sup': 0, 'n': 0, 'api': True})
        # API dumps carry no own-flag: mb/mbx are both the floor —
        # matching the addon book's "cheapest ex-own" as closely as
        # the data allows. The ask ceiling rides mbx2 so _obs_wall
        # still gets a real bound (before this, mbx held the wall and
        # it leaked into emit mbx + the price series as ceilings).
        e['mb'] = u if e['mb'] is None else min(e['mb'], u)
        e['mbx'] = min(e['mbx'] or u, u)
        e['mbx2'] = max(e['mbx2'], u)
        e['sup'] = (e['sup'] or 0) + qty
        e['n'] = (e['n'] or 0) + 1
        # lot fingerprint for the §4 delta engine (same shape as
        # Inventory.lua's itemID:qty:buyout)
        fp = '%s:%s:%s' % (iid, qty, u)
        lots[fp] = lots.get(fp, 0) + 1
    return {'t': now, 'items': items, 'lots': lots, 'api': True}


# Forever scope -> ruleset id. The tag rides the realm part's tail:
# 'CAMWOWUS1Realm5PvE-Alliance' -> PvE -> ruleset 2. RPPVP must test
# before RP/PVP — 'RPPVP' ends with both.
FOREVER_RULESET_TAGS = (('RPPVP', 15), ('PVE', 2), ('PVP', 1), ('RP', 3))
FOREVER_HOUSE_GROUPS = {
    'alliance': 'Alliance Auction House',
    'horde': 'Horde Auction House',
    'neutral': 'Blackwater Auction House',
}


def api_scope_ruleset(scope):
    """Ruleset id from a Forever scope's realm tag, or None when the
    scope isn't Forever-shaped ('Icecrown-Alliance' etc.)."""
    realm = str(scope).rsplit('-', 1)[0].upper()
    for tag, rs in FOREVER_RULESET_TAGS:
        if realm.endswith(tag):
            return rs
    return None


def api_house_map(cfg):
    """feeds.json api 'houses' block -> {scope: (ruleset, house)}.
    Forever hangs its AH off rulesets, not realms — each ruleset's
    auctions index lists houses by faction (Alliance/Horde/
    Blackwater). Value shape: [ruleset, house] or {ruleset, house};
    'auto' resolves via api_resolve_houses below."""
    out = {}
    for scope, spec in (cfg.get('houses') or {}).items():
        if isinstance(spec, (list, tuple)) and len(spec) == 2:
            rs, hid = spec
        elif isinstance(spec, dict):
            rs, hid = spec.get('ruleset'), spec.get('house')
        else:
            continue
        try:
            out[scope] = (int(rs), int(hid))
        except (TypeError, ValueError):
            continue
    return out


def api_house_index(cfg, rs):
    """ruleset's auction-house index -> {house name: [ids]}, cached in
    api_state for a day — Blizzard's numbering is stable, but nobody
    documented it, so the index is fetched rather than assumed."""
    st = _load_api_state()
    cache = (st.get('house_index') or {}).get(str(rs)) or {}
    if cache.get('at', 0) > time.time() - 86400 and cache.get('groups'):
        return {g: list(ids) for g, ids in cache['groups'].items()}
    idx = _api_get(cfg, '/data/wow/ruleset/%d/auctions/' % rs,
                   {'namespace': cfg.get('namespace', 'dynamic-us'),
                    'locale': 'en_US'})
    groups = {}
    for h in idx.get('auctions', []):
        name = h.get('name') or ''
        groups.setdefault(name, []).append(int(h['id']))
    st = _load_api_state()
    st.setdefault('house_index', {})[str(rs)] = {
        'at': int(time.time()), 'groups': groups}
    _save_api_state(st)
    return groups


def api_house_match(cfg, rs, hids, book_items):
    """Score each candidate house against a local book — the fraction
    of the book's priced items whose dump min-buyout agrees within
    15%. One dump per candidate; the caller decides the threshold."""
    scored = []
    for hid in hids:
        d = _api_get(cfg, '/data/wow/ruleset/%d/auctions/%d' % (rs, hid),
                     {'namespace': cfg.get('namespace', 'dynamic-us'),
                      'locale': 'en_US'})
        amb = {}
        for a in d.get('auctions', []):
            iid = (a.get('item') or {}).get('id')
            u = a.get('unit_price')
            if u is None:
                bo = a.get('buyout') or 0
                q = int(a.get('quantity') or 1)
                u = bo / q if bo else None
            if iid and u:
                amb[iid] = min(amb.get(iid, float('inf')), u)
        hit = sum(1 for iid, mb in book_items.items()
                  if iid in amb
                  and abs(amb[iid] - mb) / max(amb[iid], 1) < 0.15)
        scored.append((hit, hid))
    scored.sort(reverse=True)
    return scored


def api_resolve_houses(cfg, scopes, books_hint):
    """'auto' house resolution — adapt the artifact to the data: a
    scope's own book (a local scan, or a backend-pulled book which is
    market truth by construction) fingerprints its market; the
    ruleset's faction houses are scored against it and the winner
    pins. Scopes without a book resolve by cluster ordinal — the
    index groups houses (A,H,B) per shard cluster, so a pinned
    Alliance house at ordinal i means Horde and Blackwater at ordinal
    i serve the same market. Pins persist in api_state.house_ids —
    explicit `houses` config always wins. Returns scopes resolved
    this pass."""
    st = _load_api_state()
    pinned = st.setdefault('house_ids', {})
    resolved = {}
    # pass 1: data-match every auto scope that has a book
    for scope in scopes:
        if scope in pinned:
            continue
        rs = api_scope_ruleset(scope)
        fac = str(scope).rsplit('-', 1)[-1].lower()
        group = FOREVER_HOUSE_GROUPS.get(fac)
        book = (books_hint or {}).get(scope) or {}
        items = {int(k): (v.get('mb') or 0) for k, v in
                 (book.get('items') or {}).items()
                 if (v or {}).get('mb')}
        if rs is None or group is None or not items:
            continue
        groups = api_house_index(cfg, rs)
        cands = groups.get(group) or []
        if not cands:
            continue
        scored = api_house_match(cfg, rs, cands, items)
        best, runner = scored[0], scored[1] if len(scored) > 1 else (0, 0)
        # decisive: >=40% of the book agrees AND clearly ahead of the
        # runner-up — a weak winner means the baseline book is stale
        if best[0] >= max(50, len(items) * 0.4) and best[0] >= runner[0] * 1.5:
            pinned[scope] = [rs, best[1]]
            resolved[scope] = (rs, best[1])
            LOG.info('api house auto: %s -> ruleset %d house %d '
                     '(%d/%d items agree)', scope, rs, best[1],
                     best[0], len(items))
    # pass 2: ordinal inference for bookless scopes — same-ordinal
    # houses across the ruleset's faction groups form a cluster
    for scope in scopes:
        if scope in pinned:
            continue
        rs = api_scope_ruleset(scope)
        fac = str(scope).rsplit('-', 1)[-1].lower()
        group = FOREVER_HOUSE_GROUPS.get(fac)
        if rs is None or group is None:
            continue
        groups = api_house_index(cfg, rs)
        siblings = groups.get(group) or []
        for pscope, (prs, phid) in list(pinned.items()):
            if prs != rs:
                continue
            for gname, ids in groups.items():
                if phid in ids and ids.index(phid) < len(siblings):
                    pinned[scope] = [rs, siblings[ids.index(phid)]]
                    resolved[scope] = (rs, siblings[ids.index(phid)])
                    LOG.info('api house auto: %s -> ruleset %d house %d '
                             '(cluster ordinal from %s)', scope, rs,
                             siblings[ids.index(phid)], pscope)
                    break
            else:
                continue
            break
    if resolved:
        _save_api_state(st)
    return resolved


def api_poll(cfg=None):
    """Pull each configured auction dump — connected-realm on retail,
    ruleset-house on Forever — and store the newest snapshot in
    api_book.json. Emits nothing itself — cmd_book folds the stored
    book into the next emit. Returns scopes pulled."""
    cfg = cfg or _api_cfg()
    if not cfg.get('client_id'):
        return {}
    realm_map = api_resolve_realms(cfg)
    # explicit config > api_state pin > auto-resolve. Auto scopes use
    # whatever books this install already holds — backend pulls are
    # market truth, so a fresh install resolves on its first pull.
    house_map = api_house_map(cfg)
    pinned = {s: tuple(v) for s, v in
              (_load_api_state().get('house_ids') or {}).items()}
    for s, rh in pinned.items():
        house_map.setdefault(s, rh)
    auto = [s for s, v in (cfg.get('houses') or {}).items()
            if v == 'auto' or v is True]
    unresolved = [s for s in auto if s not in house_map]
    if unresolved:
        resolved = api_resolve_houses(cfg, unresolved, api_books())
        house_map.update(resolved)
    if not realm_map and not house_map:
        return {}
    now = int(time.time())
    books = {}
    paths = [(scope, '/data/wow/connected-realm/%d/auctions' % crid)
             for scope, crid in realm_map.items()]
    paths += [(scope, '/data/wow/ruleset/%d/auctions/%d' % (rs, hid))
              for scope, (rs, hid) in house_map.items()]
    for scope, path in paths:
        data = _api_get(cfg, path,
                        {'namespace': cfg.get('namespace', 'dynamic-us'),
                         'locale': 'en_US'})
        book = _api_book(data, now)
        items, lots = book['items'], book['lots']
        books[scope] = book
        LOG.info('api poll %s: %d lots, %d items', scope,
                 sum(lots.values()), len(items))
    # merge — this file also holds backend-pulled remote books; a
    # wholesale replace would clobber them every api cycle. 'api'
    # (not 'remote') keeps the book upload-eligible: one install's
    # Blizzard credential fans the dump out to the whole backend —
    # players never need API keys of their own.
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            cur = json.load(fh)
    except (OSError, ValueError):
        cur = {}
    cur['t'] = now
    cur.setdefault('books', {}).update(books)
    tmp = API_BOOK_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(cur, fh)
    _atomic_replace(tmp, API_BOOK_PATH)
    return books


def api_books():
    """Stored remote snapshot as book-shaped entries for cmd_book's
    books_by_scope merge — {scope: {t, items, lots, remote}}."""
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {s: b for s, b in (data.get('books') or {}).items()
            if b and b.get('items')}


# ---------- GoblinMind backend feed (crowdsourced, replaces TSM) ----------
# Forever IS in Blizzard's public API under ruleset-scoped auctions
# (dynamic-forever-{region} namespace, /data/wow/ruleset/{r}/auctions/
# {house} — realm labels are shards of the merged ruleset market, and
# the api block's `houses` map pins scope->house), but only installs
# with their own API credentials can poll it — so the always-on feed
# is still our own service: one credentialed install fans the dump
# out to everyone else. Installs
# upload their newest book per scope, the server merges newest-wins,
# clients pull the merged book back into api_book.json. All statistics
# still compute client-side — the merged book feeds book_history like
# any other book.

def _backend_cfg():
    """feeds.json 'backend' block — {url, scopes[], poll_minutes,
    upload, name}. The bearer auto-registers into api_state.json on
    first use."""
    return (load_feeds() or {}).get('backend') or {}


def _local_server_secret(cfg):
    """Self-host convenience: when the backend URL is loopback and a
    goblin_server.json sits beside this script, the client IS the
    host — hand over the local install secret so in-game CONNECT
    works without the player typing the key the installer printed."""
    host = urllib.parse.urlparse(cfg.get('url') or '').hostname or ''
    if host not in ('127.0.0.1', 'localhost', '::1'):
        return None
    try:
        p = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), 'goblin_server.json')
        return json.load(open(p)).get('install_secret')
    except Exception:
        return None


_BE_SPAWN = {'at': 0.0, 'gave_up': False}


def _port_open(host, port, timeout=2):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _health_ok(host, port, timeout=4):
    """A listener that accepts TCP but never answers HTTP is a zombie
    (frozen console / dead stderr pipe) — the port alone says
    nothing. Any response bytes mean a live HTTP service; we don't
    care which one."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b'GET /v1/health HTTP/1.0\r\nHost: x\r\n\r\n')
            return bool(s.recv(64))
    except OSError:
        return False


def _kill_port_owner(port):
    """Kill the PID owning :port's listener so a zombie releases the
    bind. Windows-only — netstat -ano's last column is the PID."""
    if os.name != 'nt':
        return False
    try:
        out = subprocess.check_output(
            ['netstat', '-ano'], text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        killed = False
        for ln in out.splitlines():
            p = ln.split()
            if (len(p) >= 5 and p[0] == 'TCP'
                    and p[1].endswith(':%d' % port)
                    and p[3] == 'LISTENING'):
                subprocess.check_call(
                    ['taskkill', '/F', '/PID', p[4]],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                killed = True
        return killed
    except Exception as e:
        LOG.warning('zombie listener kill on :%d failed: %s', port, e)
        return False


def _maybe_start_local_backend(cfg, err):
    """'Run goblin_brain.py once' is the whole manual story — so when
    the configured backend URL is loopback but refuses connections,
    and goblin_server.py sits beside this script, spawn it ourselves.
    Never fires for remote URLs (that host is someone else's machine)
    and gives up for the rest of the run if a spawned server doesn't
    answer (e.g. the port is squatted by something else). A listener
    that accepts but never responds is a zombie — killed first so
    the respawn can bind."""
    if _BE_SPAWN['gave_up'] or time.time() - _BE_SPAWN['at'] < 120:
        return
    reason = getattr(err, 'reason', err)
    refused = isinstance(reason, ConnectionRefusedError)
    parts = urllib.parse.urlparse(cfg.get('url') or '')
    host = parts.hostname or ''
    if host not in ('127.0.0.1', 'localhost', '::1'):
        return
    port = parts.port or 8765
    zombie = (not refused and _port_open(host, port)
              and not _health_ok(host, port))
    if not (refused or zombie):
        return
    d = os.path.dirname(os.path.abspath(__file__))
    srv = os.path.join(d, 'goblin_server.py')
    if not os.path.exists(srv):
        return
    _BE_SPAWN['at'] = time.time()
    if zombie:
        LOG.warning('backend %s listens but never answers — zombie, '
                    'killing the listener before respawn',
                    cfg.get('url'))
        if not _kill_port_owner(port):
            _BE_SPAWN['gave_up'] = True
            return
        time.sleep(1)
    port = parts.port or 8765
    LOG.info('backend %s is loopback but refused — auto-starting '
             'local goblin_server on :%d', cfg.get('url'), port)
    try:
        log = open(os.path.join(d, 'goblin_server.log'), 'ab',
                   buffering=0)
        try:
            if os.name == 'nt':
                # CREATE_NO_WINDOW, not a minimized cmd /k console:
                # clicking a console window on Windows can freeze the
                # process in QuickEdit select mode — port stays bound
                # while the server never answers (looks like a hang).
                subprocess.Popen(
                    [sys.executable, srv, str(port)], cwd=d,
                    stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                subprocess.Popen([sys.executable, srv, str(port)],
                                 cwd=d, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        finally:
            log.close()
    except OSError as e:
        LOG.warning('local backend spawn failed: %s', e)
        _BE_SPAWN['gave_up'] = True
        return
    time.sleep(2)
    if _health_ok(host, port):
        LOG.info('local backend is up on :%d', port)
    else:
        LOG.warning('local backend spawn did not answer on :%d — '
                    'not retrying this run', port)
        _BE_SPAWN['gave_up'] = True


def _backend_fail_hint(cfg, e):
    """A refused loopback backend gets auto-started; a TIMEOUT means
    the port answered the handshake but never sent a response — a
    hung local server, not a missing one. Say so in the log."""
    host = urllib.parse.urlparse(cfg.get('url') or '').hostname or ''
    if host in ('127.0.0.1', 'localhost', '::1') and \
            'timed out' in str(e).lower():
        return (' — loopback server accepted but never answered '
                '(hung? restart goblin_server.py)')
    return ''


def _install_uuid():
    """Stable per-install identity — generated once, persisted in
    api_state, sent on backend register so the server knows WHICH
    client each bearer token belongs to (no handmade accounts). The
    same anchor will key writ contracts: in-game it rides emitted
    state, externally it's the install's public handle (the bearer
    token stays the secret half)."""
    st = _load_api_state()
    uid = st.get('install_uuid')
    if not uid:
        uid = str(uuid.uuid4())
        st['install_uuid'] = uid
        _api_put(st, 'install_uuid')
    return uid


def _backend_token(cfg):
    st = _load_api_state()
    tok = st.get('backend_token')
    if tok and st.get('backend_uuid_sent'):
        return tok
    # register once across both threads — a second register re-keys
    # the install row and invalidates the token another thread just
    # pulled
    with _REG_LOCK:
        return _backend_register(cfg)


def _backend_register(cfg):
    # re-read under the lock — a waiting thread may already have
    # registered while this one blocked
    st = _load_api_state()
    tok = st.get('backend_token')
    uid = _install_uuid()   # lazily creates the install's stable id
    if tok and st.get('backend_uuid_sent'):
        return tok
    # register: fresh token, or a one-time re-register so installs
    # that predate uuids still push their identity to the server —
    # flagged on success so this only happens once
    body = {'name': cfg.get('name') or 'goblinmind', 'uuid': uid}
    key = cfg.get('key') or _local_server_secret(cfg)
    if key:
        body['key'] = key  # shared install secret (server-gated)
    req = urllib.request.Request(
        cfg['url'].rstrip('/') + '/v1/register',
        data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json'}, method='POST')
    try:
        resp = json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.URLError as e:
        _maybe_start_local_backend(cfg, e)
        if tok:
            return tok  # existing token still works — retry next call
        raise
    st['backend_token'] = resp['token']
    st['backend_install_id'] = resp.get('install_id')
    st['backend_uuid_sent'] = True
    if resp.get('uuid'):
        st['install_uuid'] = resp['uuid']
    _api_put(st, 'backend_token', 'backend_install_id',
             'backend_uuid_sent', 'install_uuid')
    return resp['token']


def _backend_req(cfg, path, body=None):
    headers = {'Authorization': 'Bearer ' + _backend_token(cfg)}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(cfg['url'].rstrip('/') + path,
                                 data=data, headers=headers,
                                 method='POST' if data else 'GET')
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.URLError as e:
        _maybe_start_local_backend(cfg, e)
        raise


def backend_pull(cfg=None):
    """GET /v1/book per configured scope → remote-flagged entries in
    the shared remote-book store (api_book.json)."""
    cfg = cfg or _backend_cfg()
    if not cfg.get('url'):
        return {}
    scopes = cfg.get('scopes') or []
    if isinstance(scopes, str):
        scopes = [scopes]
    books = {}
    for scope in scopes:
        try:
            d = _backend_req(cfg, '/v1/book?' + urllib.parse.urlencode(
                {'scope': scope}))
        except Exception as e:
            _backend_health('pull', False, err=str(e))
            LOG.warning('backend pull %s failed: %s%s', scope, e,
                        _backend_fail_hint(cfg, e))
            raise
        if d.get('items'):
            books[scope] = {'t': int(d.get('t') or time.time()),
                            'items': d['items'],
                            'lots': d.get('lots') or {},
                            'drops': d.get('drops') or {},
                            'remote': True}
            LOG.info('backend pull %s: %d items', scope,
                     len(d['items']))
    if scopes:
        _backend_health('pull', True, len(books))
    # how many installs share this backend — /goblin status shows it
    try:
        h = _backend_req(cfg, '/v1/health')
        st = _load_api_state()
        st.setdefault('backend', {})['peers'] = len(
            h.get('installs') or [])
        _save_api_state(st)
    except Exception:
        pass  # health detail is optional — never fail the pull on it
    if books:
        try:
            with open(API_BOOK_PATH, encoding='utf-8') as fh:
                cur = json.load(fh)
        except (OSError, ValueError):
            cur = {}
        cur.setdefault('books', {}).update(books)
        tmp = API_BOOK_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(cur, fh)
        _atomic_replace(tmp, API_BOOK_PATH)
        delta_record(books)
    return books


def _boards_snapshot():
    """Serialized stored board orders (t stripped — it changes every
    pull). The watch loop diffs snapshots to fire an emit only when
    the board actually changed."""
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            cur = json.load(fh)
    except (OSError, ValueError):
        return None
    boards = cur.get('boards') or {}
    rosters = cur.get('rosters') or {}
    writs = cur.get('writs') or {}
    return json.dumps(
        {'o': {b: v.get('orders') for b, v in boards.items()},
         'r': {b: v.get('rosters') for b, v in rosters.items()},
         'w': writs},
        sort_keys=True)


def boards_pull(cfg=None):
    """GET /v1/boards/{b}/orders per configured board — the writ
    feed. Stored beside the remote books in api_book.json under
    'boards' so cmd_book's emit folds it as GoblinMindDB.boards.
    Boards unconfigured in feeds.json stop pulling (their stored
    snapshot is dropped). The same pass pulls shop rosters and the
    private writ inbox — identical cadence, one atomic store."""
    cfg = cfg or _backend_cfg()
    if not cfg.get('url'):
        return {}
    names = cfg.get('boards') or []
    if isinstance(names, str):
        names = [names]
    names = [str(n) for n in names]
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            cur = json.load(fh)
    except (OSError, ValueError):
        cur = {}
    boards = cur.setdefault('boards', {})
    rosters = cur.setdefault('rosters', {})
    for b in names:
        try:
            d = _backend_req(
                cfg, '/v1/boards/%s/orders'
                % urllib.parse.quote(b, safe=''))
            boards[b] = {'t': int(time.time()),
                         'orders': d.get('orders') or []}
            LOG.debug('board pull %s: %d orders', b,
                      len(d.get('orders') or []))
        except Exception as e:
            LOG.warning('board pull %s failed: %s', b, e)
        try:
            d = _backend_req(
                cfg, '/v1/boards/%s/rosters'
                % urllib.parse.quote(b, safe=''))
            rosters[b] = {'t': int(time.time()),
                          'rosters': d.get('rosters') or []}
        except Exception as e:
            LOG.warning('roster pull %s failed: %s', b, e)
    for b in list(boards):
        if b not in names:
            boards.pop(b)
    for b in list(rosters):
        if b not in names:
            rosters.pop(b)
    try:
        d = _backend_req(cfg, '/v1/writs')
        cur['writs'] = {'t': int(time.time()), 'in': d.get('in') or [],
                        'out': d.get('out') or []}
    except Exception as e:
        LOG.warning('writ inbox pull failed: %s', e)
    if boards or names or 'writs' in cur:
        tmp = API_BOOK_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(cur, fh)
        _atomic_replace(tmp, API_BOOK_PATH)
    return boards


def api_boards():
    """Pulled writ-board snapshots for the emit."""
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            return (json.load(fh).get('boards') or {})
    except (OSError, ValueError):
        return {}


def api_rosters():
    """Pulled shop rosters {board: {t, rosters[]}} for the emit."""
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            return (json.load(fh).get('rosters') or {})
    except (OSError, ValueError):
        return {}


def api_writs():
    """Private writ inbox/outbox for the emit — the addon treats it
    as server truth; local live overlays sit on top."""
    try:
        with open(API_BOOK_PATH, encoding='utf-8') as fh:
            return (json.load(fh).get('writs')
                    or {'in': [], 'out': [], 't': 0})
    except (OSError, ValueError):
        return {'in': [], 'out': [], 't': 0}


def _backend_op(cfg, path, body, auth=True):
    """POST a staged writ op — returns (code, body) with the server's
    own error JSON surfaced (409 remaining, 403 reason), unlike
    _backend_req which raises. auth=False posts without the bearer
    for relayed envelopes — the body carries the author's own
    uuid+rtoken creds."""
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = 'Bearer ' + _backend_token(cfg)
    req = urllib.request.Request(
        cfg['url'].rstrip('/') + path,
        data=json.dumps(body).encode(), headers=headers,
        method='POST')
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b'{}')
        except Exception:
            return e.code, {}


def _backend_health(kind, ok, n=0, err=None):
    """last-attempt status per direction, surfaced in the emitted DB
    so /goblin status can report backend health — err text lets the
    wizard distinguish 'connected, 0 peers' from 'can't reach it'."""
    st = _load_api_state()
    st.setdefault('backend', {})[kind] = {
        't': int(time.time()), 'n': n, 'ok': ok,
        'err': None if ok else err}
    _api_put(st, 'backend')


def _account_drop_acks(accounts, receipt):
    """Keep an account's contribution only for rows the server stored."""
    windows = receipt.get('n') or {}
    rows = receipt.get('d') or {}
    names = receipt.get('names') or {}
    acks = {}
    for account, snapshot in accounts.items():
        items = {}
        for iid, sources in snapshot['d'].items():
            accepted = rows.get(str(iid), {})
            included = {src: counts for src, counts in sources.items()
                        if src in accepted}
            if included:
                items[iid] = included
        acks[account] = {
            'n': {src: n for src, n in snapshot['n'].items() if src in windows},
            'd': items,
            'names': {src: names[src] for src in snapshot['names']
                      if src in names},
        }
    return acks


def backend_upload_books(books_by_scope, drops_by_scope=None, cfg=None, *,
                         drop_acks_by_scope=None):
    """POST each scope's newest LOCAL book (remote-flagged entries are
    pulled, not ours). Runs inside cmd_book so uploads piggyback every
    emit but only fire when a scope's book is genuinely newer — or
    when the scope hasn't uploaded in upload_heartbeat_minutes
    (default 60), a same-t re-push that keeps the install live on the
    backend while scans/mesh are idle. The re-push sends the book's
    real t — bumping it would fake freshness and game the server's
    7-day staleness cutoff."""
    cfg = cfg or _backend_cfg()
    if not cfg.get('url') or cfg.get('upload') is False:
        return
    st = _load_api_state()
    last_up = st.get('backend_up') or {}
    last_at = st.get('backend_up_at') or {}
    heartbeat = float(cfg.get('upload_heartbeat_minutes', 60)) * 60
    now = time.time()
    pending_acks = {}
    for scope, books in books_by_scope.items():
        local = [b for b in books
                 if not b.get('remote') and b.get('t')]
        if not local:
            continue
        newest = max(local, key=lambda b: b['t'])
        fresh = newest['t'] > last_up.get(scope, 0)
        if not fresh and now - last_at.get(scope, 0) < heartbeat:
            continue
        body = {'scope': scope, 't': newest['t'],
                'items': newest['items'],
                'lots': newest.get('lots') or {}}
        # drop stats hitchhike the same upload — cumulative counters
        # the server REPLACEs per install and SUMs at read time
        drops = (drops_by_scope or {}).get(scope)
        if drops:
            body['drops'] = drops
        try:
            r = _backend_req(cfg, '/v1/upload', body)
            last_up[scope] = newest['t']
            last_at[scope] = now
            if drops:
                ack = r.get('dropsAck')
                if ack is None:
                    # Older servers use the same caps but return no receipt.
                    ack = drop_ack(*drop_rows(drops))
                pending_acks[scope] = _account_drop_acks(
                    (drop_acks_by_scope or {}).get(scope, {}), ack)
            _backend_health('up', True, r.get('items', 0))
            LOG.info('backend upload %s: %d items%s', scope,
                     r.get('items', 0),
                     '' if fresh else ' (hourly re-push)')
        except Exception as e:
            _backend_health('up', False, err=str(e))
            LOG.exception('backend upload failed: %s%s', scope,
                          _backend_fail_hint(cfg, e))
    # _backend_health wrote 'up' to state inside the loop — reload so
    # the stale st loaded above doesn't clobber it on save
    st = _load_api_state()
    st['backend_up'] = last_up
    st['backend_up_at'] = last_at
    if pending_acks:
        acked = st.get('drops_acked_by_account') or {}
        acked.update(pending_acks)
        st['drops_acked_by_account'] = acked
    _api_put(st, 'backend_up', 'backend_up_at', 'drops_acked_by_account')


# ---------- sale delta engine (proposal §4) ----------
# Any book carrying a `lots` fingerprint multiset — local scans or
# pulled remote books — diffs against the previous snapshot for its
# scope. Disappeared lots are candidate sales. Honest limit: delisting
# and expiry look identical to selling at this resolution; accuracy
# rises with poll cadence and shrinks when relisting is common.

# raw replicate tl bucket (field 4 of the fingerprint) -> lower bound
# on seconds remaining. A lot gone while elapsed < its lower bound
# provably still had time left = confident sale; anything else is
# inconclusive (expiry/cancel/relist all fit).
TL_LOWER = {0: 0, 1: 1800, 2: 7200, 3: 43200, 4: 172800}


def _fp_pref(fp):
    """iid:qty:unit identity of a fingerprint — the tl bucket rides as
    an optional 4th field and must NOT be part of the diff identity
    (a surviving lot drops buckets between scans)."""
    return fp.rsplit(':', 1)[0] if fp.count(':') >= 3 else fp


def _split_fp_pref(p):
    """Split iid:qty:unit, keeping colons inside a variant iid."""
    return p.rsplit(':', 2)


# mirror of AH.lua's BOOK_HEAL_T — books stamped before this were
# written by the lot-total reader
_BOOK_HEAL_T = 1797303600


def _heal_book_rows(b):
    """Drop stacked-lot rows from a pre-fix book: its own lots map
    proves which iids were stacked (qty>1 fingerprints) — those rows'
    mb/mbx/sup are lot totals, not unit prices. qty-1-only rows and
    post-fix books (t >= _BOOK_HEAL_T) stay."""
    its, lts = b.get('items'), b.get('lots')
    if not its or not lts or (b.get('t') or 0) >= _BOOK_HEAL_T:
        return
    kill = set()
    for fp in lts:
        pref = _fp_pref(str(fp))
        if pref.count(':') < 2:
            continue
        iid, qty, _u = _split_fp_pref(pref)
        try:
            if int(qty) > 1:
                kill.add(str(iid))
        except (TypeError, ValueError):
            continue
    if not kill:
        return
    for iid in list(its):
        if str(iid) in kill or str(_iid_key(iid)) in kill:
            its.pop(iid, None)
    for fp in list(lts):
        pref = _fp_pref(str(fp))
        if pref.count(':') < 2:
            continue
        iid = _split_fp_pref(pref)[0]
        if str(iid) in kill:
            lts.pop(fp, None)


_BOOK_NUM_FIELDS = ('mb', 'mbx', 'mbx2', 'sup', 'n')


def _scrub_book_row(e):
    """One corrupt field can't poison the emit: non-numeric values in
    numeric book fields drop to None, non-table rows drop entirely.
    A hand-edited or half-written SavedVariables row would otherwise
    crash the emit on comparison or ship a string into Data.lua where
    the addon reads numbers."""
    if not isinstance(e, dict):
        return None
    out = dict(e)
    for k in _BOOK_NUM_FIELDS:
        v = out.get(k)
        if v is not None and not (
                type(v) is int or (type(v) is float and math.isfinite(v))):
            out[k] = None
    return out


def _iid_key(s):
    """book item key: plain ids normalize to int; 'v<id>:<sfx>:<lvl>'
    variant keys stay strings. Both survive the JSON emit unchanged
    (Lua-side RestoreBook does the mirror-image tonumber-or-keep)."""
    s = str(s)
    return int(s) if s.isdigit() else s


def _match_relists(gone_items, app_items):
    """Best-fit count-capacitated relist matching for one item.

    gone_items: canonically sorted [(unit, qty, count), ...]
    app_items:  canonically sorted [(unit, qty, count), ...]
    Returns remaining unmatched count per entry in gone_items.

    Maximizes total matched lots (each gone/appeared lot used at most
    once), breaking ties by maximizing same-price (restack) matches over
    same-qty (reprice) matches. Price and quantity hubs keep the flow
    network linear in distinct shapes even on common-price walls.
    """
    m = len(gone_items)
    left = [c for _, _, c in gone_items]
    if not app_items:
        return left

    g_by_u, a_by_u = defaultdict(list), defaultdict(list)
    g_by_q, a_by_q = defaultdict(list), defaultdict(list)
    for i, (u, q, _) in enumerate(gone_items):
        g_by_u[u].append(i)
        g_by_q[q].append(i)
    for j, (u, q, _) in enumerate(app_items):
        a_by_u[u].append(j)
        a_by_q[q].append(j)

    shared_u = sorted(g_by_u.keys() & a_by_u.keys())
    shared_q = sorted(g_by_q.keys() & a_by_q.keys())
    if not shared_u and not shared_q:
        return left

    # Only quantity overlaps exist: each quantity is an independent star.
    if not shared_u:
        for q in shared_q:
            rem_a = sum(app_items[j][2] for j in a_by_q[q])
            for i in g_by_q[q]:
                take = left[i] if left[i] < rem_a else rem_a
                left[i] -= take
                rem_a -= take
                if not rem_a:
                    break
        return left

    # Phase 1: saturate all 0-cost price matches in O(m + n).
    n = len(app_items)
    matched_g = [0] * m
    matched_a = [0] * n
    total_matched = 0
    for u in shared_u:
        gi_list = g_by_u[u]
        aj_list = a_by_u[u]
        gi_idx = aj_idx = 0
        rem_g = gone_items[gi_list[0]][2]
        rem_a = app_items[aj_list[0]][2]
        while True:
            take = rem_g if rem_g < rem_a else rem_a
            gi = gi_list[gi_idx]
            aj = aj_list[aj_idx]
            matched_g[gi] += take
            matched_a[aj] += take
            total_matched += take
            rem_g -= take
            rem_a -= take
            if not rem_g:
                gi_idx += 1
                if gi_idx == len(gi_list):
                    break
                rem_g = gone_items[gi_list[gi_idx]][2]
            if not rem_a:
                aj_idx += 1
                if aj_idx == len(aj_list):
                    break
                rem_a = app_items[aj_list[aj_idx]][2]

    total_gone = sum(c for _, _, c in gone_items)
    total_app = sum(c for _, _, c in app_items)
    if not shared_q or total_matched == total_gone or total_matched == total_app:
        return [gone_items[i][2] - matched_g[i] for i in range(m)]

    # Phase 2: min-cost max-flow on the hub graph (price hubs cost 0,
    # quantity hubs cost 1), starting from the Phase 1 residual flow.
    src, snk = 0, 1
    g_off = 2
    a_off = g_off + m
    u_off = a_off + n
    q_off = u_off + len(shared_u)
    num_v = q_off + len(shared_q)
    u_node = {u: u_off + k for k, u in enumerate(shared_u)}
    q_node = {q: q_off + k for k, q in enumerate(shared_q)}

    adj = [[] for _ in range(num_v)]

    def add_edge(u, v, cap, cost, rev_cap=0):
        fwd = [v, len(adj[v]), cap, cost]
        rev = [u, len(adj[u]), rev_cap, -cost]
        adj[u].append(fwd)
        adj[v].append(rev)
        return fwd

    src_edges = []
    for i, (u, q, c) in enumerate(gone_items):
        mg = matched_g[i]
        gn = g_off + i
        src_edges.append(add_edge(src, gn, c - mg, 0, rev_cap=mg))
        un = u_node.get(u)
        if un is not None:
            add_edge(gn, un, c - mg, 0, rev_cap=mg)
        qn = q_node.get(q)
        if qn is not None:
            add_edge(gn, qn, c, 1)

    for j, (u, q, c) in enumerate(app_items):
        ma = matched_a[j]
        an = a_off + j
        add_edge(an, snk, c - ma, 0, rev_cap=ma)
        un = u_node.get(u)
        if un is not None:
            add_edge(un, an, c - ma, 0, rev_cap=ma)
        qn = q_node.get(q)
        if qn is not None:
            add_edge(qn, an, c, 0)

    inf = 1 << 60
    pi = [0] * num_v
    while True:
        dist = [inf] * num_v
        dist[src] = 0
        heap = [(0, src)]
        while heap:
            d, u = heapq.heappop(heap)
            if d != dist[u]:
                continue
            pu = pi[u]
            for v, _, cap, cost in adj[u]:
                if cap > 0:
                    nd = d + cost + pu - pi[v]
                    if nd < dist[v]:
                        dist[v] = nd
                        heapq.heappush(heap, (nd, v))
        if dist[snk] == inf:
            break
        for v in range(num_v):
            if dist[v] < inf:
                pi[v] += dist[v]

        # Push blocking flows on tight edges (reduced cost == 0).
        while True:
            level = [-1] * num_v
            level[src] = 0
            bfs = deque([src])
            while bfs:
                u = bfs.popleft()
                if level[snk] >= 0 and level[u] >= level[snk]:
                    continue
                pu = pi[u]
                lu = level[u] + 1
                for v, _, cap, cost in adj[u]:
                    if cap > 0 and level[v] < 0 and cost + pu - pi[v] == 0:
                        level[v] = lu
                        if v != snk:
                            bfs.append(v)
            if level[snk] < 0:
                break
            it = [0] * num_v
            while True:
                path = []
                u = src
                while u != snk:
                    au = adj[u]
                    pu = pi[u]
                    lu = level[u] + 1
                    found = False
                    while it[u] < len(au):
                        e = au[it[u]]
                        v, _, cap, cost = e
                        if cap > 0 and level[v] == lu and cost + pu - pi[v] == 0:
                            path.append((u, it[u]))
                            u = v
                            found = True
                            break
                        it[u] += 1
                    if not found:
                        if not path:
                            break
                        level[u] = -1
                        u, _ = path.pop()
                        it[u] += 1
                if u != snk:
                    break
                pushed = inf
                for pu_node, ei in path:
                    c = adj[pu_node][ei][2]
                    if c < pushed:
                        pushed = c
                for pu_node, ei in path:
                    e = adj[pu_node][ei]
                    e[2] -= pushed
                    adj[e[0]][e[1]][2] += pushed

    return [e[2] for e in src_edges]


def delta_record(books):
    """books = {scope: book}. Diffs each book's `lots` against the last
    snapshot for that scope's market and appends sale events to
    sale_events.json. Scopes are canonical (canon_scopes): aliases of
    one realm share one lot snapshot and one event series, and only
    the freshest alias book per realm diffs — two observers of one AH
    must not each record the same disappearance.
    Events: [t, units, unit_price, lots_gone, prev_item_lots, cls] where
    cls: 's' confident sale, 'i' inconclusive (expiry/cancel fit too),
    'u' no tl data (legacy 3-field fps — counted like 's').

    Relist suppression: disappeared lots are only sale candidates
    AFTER matching against the same item's appeared lots — same unit
    price means a restacked relist (seller split/merged stacks at one
    price), same stack size means a repriced relist. Each appeared
    lot cancels at most one gone lot; the residual is the sale. A
    cross-seller collision (A's lot sells while B reposts the same
    shape) suppresses too — undercounting beats the 218k-gold fake
    sale a bulk cancel used to record."""
    with _SALES_LOCK:
        _delta_record(books)


def _delta_record(books):
    st = _load_api_state()
    prev = st.get('lots') or {}
    prev_t = st.get('lotsT') or {}
    sales = load_sale_events(set(books) | set(prev))
    canon = canon_scopes(set(books) | set(prev) | set(sales))
    for alias, target in canon.items():
        if alias != target and alias in prev:
            lots, t = prev.pop(alias), prev_t.pop(alias, 0) or 0
            if target not in prev or t > (prev_t.get(target) or 0):
                prev[target], prev_t[target] = lots, t
    fresh = {}
    for scope, b in books.items():
        if not b:
            continue
        c = canon[scope]
        bt = b.get('lotsT') or b.get('t') or 0
        if c not in fresh or bt > (fresh[c].get('lotsT')
                                   or fresh[c].get('t') or 0):
            fresh[c] = b
    now = int(time.time())
    for scope, b in fresh.items():
        new_lots = b.get('lots')
        if not new_lots:
            continue
        old = prev.get(scope) or {}
        # lotsT is the fingerprint snapshot's own time — browse
        # clobbers keep the last replicate's lots under a newer book
        # t, so book_t must follow the lots, not the book
        book_t = int(b.get('lotsT') or b.get('t') or now)
        pt = int(prev_t.get(scope) or 0)
        if old and book_t <= pt:
            continue  # stale/replayed snapshot — already diffed
        elapsed = max(0, book_t - pt)
        new_pref = {}
        for fp, n in new_lots.items():
            p = _fp_pref(fp)
            new_pref[p] = new_pref.get(p, 0) + n
        old_pref, old_tlbs = {}, {}
        for fp, on in old.items():
            p = _fp_pref(fp)
            old_pref[p] = old_pref.get(p, 0) + on
            old_tlbs.setdefault(p, []).append(
                fp.rsplit(':', 1)[1] if fp.count(':') >= 3 else 'x')
        # per-item gone/appeared maps + the item's full old lot count
        # (rsalep's denominator must be every lot previously listed,
        # not just the prefixes that happened to shrink)
        gone_by_iid, appt_by_iid, prev_lots_iid = {}, {}, {}
        unit_lots_iid = {}
        for p, on in old_pref.items():
            iid, *fields = _split_fp_pref(p)
            prev_lots_iid[iid] = prev_lots_iid.get(iid, 0) + on
            try:
                unit_lots_iid.setdefault(iid, []).append(
                    (int(fields[-1]), on))
            except (ValueError, IndexError):
                pass
            gone = on - new_pref.get(p, 0)
            if gone > 0:
                gone_by_iid.setdefault(iid, {})[p] = gone
        # per-item median listed unit price in the OLD snapshot — the
        # price wall a buyer actually saw. A disappearance priced far
        # above it isn't a purchase: it's the seller pulling an anchor
        # listing (10k arrows "sold" at 100x market = a cancelled wall,
        # reposted under an identical fingerprint the matcher can't see)
        med_by_iid = {}
        for iid, lst in unit_lots_iid.items():
            tot = sum(n for _, n in lst)
            acc = 0
            for u, n in sorted(lst):
                acc += n
                if acc * 2 >= tot:
                    med_by_iid[iid] = u
                    break
        for p, nn in new_pref.items():
            appt = nn - old_pref.get(p, 0)
            if appt > 0:
                appt_by_iid.setdefault(_split_fp_pref(p)[0], {})[p] = appt
        scope_sales = sales.setdefault(scope, {})
        for iid, gone_map in gone_by_iid.items():
            # Best-fit relist matching per item: maximize matched lots
            # (price matches preferred on ties) on canonically sorted
            # shapes so the result never depends on dict storage order.
            item_events = []
            gone_entries = []
            for p, gone in gone_map.items():
                try:
                    iid_s, qty_s, unit_s = _split_fp_pref(p)
                    qty, unit = int(qty_s), int(unit_s)
                except ValueError:
                    continue
                gone_entries.append((unit, qty, p, iid_s, gone))
            gone_entries.sort()
            app_entries = []
            for ap, appt in (appt_by_iid.get(iid) or {}).items():
                try:
                    _, aq_s, au_s = _split_fp_pref(ap)
                    aq, au = int(aq_s), int(au_s)
                except ValueError:
                    continue
                app_entries.append((au, aq, ap, appt))
            app_entries.sort()
            lefts = _match_relists(
                [(u, q, c) for u, q, _, _, c in gone_entries],
                [(u, q, c) for u, q, _, c in app_entries],
            )
            for (unit, qty, p, iid_s, _), left in zip(gone_entries, lefts):
                if left <= 0:
                    continue  # fully explained by relisting
                tlbs = [int(t) for t in old_tlbs.get(p) or []
                        if t != 'x' and t.isdigit() and int(t) in TL_LOWER]
                if not tlbs:
                    cls = 'u'  # no tl data — pre-refinement semantics
                elif elapsed < min(TL_LOWER[t] for t in tlbs):
                    cls = 's'  # every variant had provable time left
                else:
                    cls = 'i'  # could equally be expiry/cancel/relist
                med = med_by_iid.get(iid_s) or 0
                if cls in ('s', 'u') and med > 0 and unit > med * 10:
                    cls = 'i'  # off-market anchor — a cancel, not a buy
                # repeat-disappearance: this exact lot shape already
                # vanished in an earlier window (the ordering guard
                # above makes same-window re-diffs impossible) — it
                # must have been reposted identically in between, so
                # THIS vanishing is the relist coming down, not a new
                # sale. Doubles as mesh dedup: a peer's relayed event
                # for the same physical disappearance also demotes.
                # (qty per lot = units/lots_gone; gone=0 -> qty=units)
                if cls in ('s', 'u'):
                    for e in scope_sales.get(iid_s, ()):
                        if (e[2] == unit
                                and e[1] % (e[3] or 1) == 0
                                and e[1] // (e[3] or 1) == qty):
                            cls = 'i'
                            break
                item_events.append(
                    [now, qty * left, unit, left,
                     prev_lots_iid.get(iid_s, 0), cls])
            # coordinated pull: several LARGE lot shapes vanishing in
            # one window is one seller pulling anchor walls, not N
            # independent bulk buyers — demote the confident ones to
            # inconclusive. Same story when >=2 identical big lots
            # vanish together inside one event
            big = [e for e in item_events
                   if e[1] // (e[3] or 1) >= 500]
            for e in big:
                if e[3] >= 2 and e[5] in ('s', 'u'):
                    e[5] = 'i'
            if len(big) >= 3:
                for e in big:
                    if e[5] in ('s', 'u'):
                        e[5] = 'i'
            scope_sales.setdefault(str(iid), []).extend(item_events)
        for iid_s, ev in scope_sales.items():
            scope_sales[iid_s] = [
                e for e in ev if now - e[0] < HIST_KEEP]
        prev[scope] = new_lots
        prev_t[scope] = book_t
    if not save_sale_events(sales):
        return  # lot checkpoint stays put — the next pass re-diffs it
    st['lots'] = prev
    st['lotsT'] = prev_t
    if st.get('sales') is not None:
        st['sales'] = None  # promoted — api_state stops carrying it
        _api_put(st, 'lots', 'lotsT', 'sales')
    else:
        _api_put(st, 'lots', 'lotsT')


def delta_stats(scope, sales=None, scopes=()):
    """7d sale-derived stats per item: vel (units/day, market-wide),
    rsale (median disappeared unit price), rsalep (permille — lots
    disappeared / lots previously listed), veln (event count — the
    confidence signal: vel=5000 on veln=1 is one bulk lot, on veln=40
    it's a real market). `sales` = a loaded sale-event store (one
    load serves every scope of an emit); `scopes` = every scope the
    caller knows, so an alias that is ambiguous among them stays its
    own scope instead of borrowing the one realm that has sales."""
    if sales is None:
        sales = load_sale_events([scope])
    canon = canon_scopes(set(sales) | set(scopes) | {scope})
    events = sales.get(canon[scope]) or {}
    now = time.time()
    out = {}
    for iid_s, ev in events.items():
        # 'i' (inconclusive) events stay out of sale stats — they could
        # be expiries. Legacy 5-field events and 'u' count as before.
        win = [e for e in ev if now - e[0] < VEL_DAYS * 86400
               and (len(e) < 6 or e[5] != 'i')]
        if not win:
            continue
        units = sum(e[1] for e in win)
        gone = sum(e[3] for e in win)
        # e[4] is the item's total listed lots at that window (mesh
        # events carry 0 and never pad this) — take the max over the
        # period as the denominator, never a per-event sum
        prev = max((e[4] for e in win), default=0)
        prices = sorted(e[2] for e in win)
        # units/day over the observed span (earliest event -> now),
        # not the full 7d window — and floored at 1 day so a hot
        # first diff doesn't extrapolate to absurd rates
        span_d = max(now - min(e[0] for e in win), 86400) / 86400
        iid = _iid_key(iid_s)
        out[iid] = {
            'vel': round(units / span_d, 4),
            'veln': len(win),
            'rsale': prices[len(prices) // 2] if prices else None,
            'rsalep': min(1000, int(gone * 1000 / prev)) if prev else None,
        }
    return out


def _book_sv_paths(sv_arg, root, account_paths=None):
    if os.path.basename(sv_arg).lower() == 'goblinmind.lua':
        return [sv_arg]
    return sv_paths(sv_arg, root) if account_paths is None else account_paths


def _merge_drop_stats(snapshot, gms):
    windows = gms.get('dropsN')
    if isinstance(windows, dict):
        for src, n in windows.items():
            if isinstance(n, (int, float)) and n > 0:
                snapshot['n'][src] = snapshot['n'].get(src, 0) + n
    for iid, sources in gms['drops'].items():
        if not isinstance(sources, dict):
            continue
        for src, stats in sources.items():
            if not isinstance(stats, dict):
                continue
            k, q = stats.get('k'), stats.get('q')
            if not all(isinstance(v, (int, float)) and v >= 0
                       for v in (k, q)):
                continue
            total = snapshot['d'].setdefault(iid, {}).setdefault(
                src, {'k': 0, 'q': 0})
            total['k'] += k
            total['q'] += q
    names = gms.get('dropsName')
    if isinstance(names, dict):
        snapshot['names'].update((src, name) for src, name in names.items()
                                 if isinstance(name, str) and name)


_RELEASE_SCOPES = frozenset('CAMWOWUS1Realm5PvE-' + f
                            for f in ('Alliance', 'Horde', 'Neutral'))
_RELEASE_MARKET_FIELDS = (
    'mb', 'mbx', 'mbx2', 'n', 'sup', 'p', 'mkt', 'hist', 'recent',
    'rmkt', 'rhist', 'rsale', 'rsalep', 'p10', 'p90', 'tsmVel',
)


def _read_release_market(path, now):
    """Read a live market snapshot as literals; never execute Lua."""
    with open(path, encoding='utf-8') as fh:
        src = fh.read()
    start = re.match(r'\s*(?:--(?!\[=*\[)[^\n]*\n\s*)*', src, re.ASCII).end()
    chunked = src.startswith(_LUA_CHUNK_HELPER, start)
    if chunked:
        start += len(_LUA_CHUNK_HELPER)
    assignment = re.compile(r'\s*GoblinMindDB\s*=\s*\{', re.ASCII).match(src, start)
    try:
        if not assignment:
            raise ValueError('expected a GoblinMindDB table assignment')
        db, end = _lua_table(src, assignment.end(), strict=True, chunked=chunked)
        if src[end:].strip(_LUA_WHITESPACE) not in ('', ';'):
            raise ValueError('unexpected text after GoblinMindDB')
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'invalid market snapshot Lua: {exc}') from exc
    if db.get('version') != 3 or db.get('source') != 'bookfeed':
        raise ValueError('market snapshot must be a schema-3 bookfeed')

    def timestamp(record, field, latest, *, optional=False):
        value = record.get(field)
        if value is None and optional:
            return 0
        if type(value) is not int or not 0 < value <= latest:
            raise ValueError(f'invalid market snapshot {field} timestamp')
        return value

    generated = timestamp(db, 'generated', now)
    timestamp(db, 'dataAge', generated)
    realm_age = timestamp(db, 'realmAge', generated, optional=True)
    region_age = timestamp(db, 'regionAge', generated, optional=True)
    realms = db.get('realms')
    if not isinstance(realms, dict) or realms.keys() != _RELEASE_SCOPES:
        raise ValueError('market snapshot must contain exactly the approved '
                         'Forever PvE Alliance, Horde and Neutral scopes')
    books = {}
    for scope, rd in realms.items():
        if not isinstance(rd, dict) or not isinstance(rd.get('items'), dict) \
                or not rd['items']:
            raise ValueError('market snapshot scope has no item rows')
        scope_generated = timestamp(rd, 'generated', generated, optional=True)
        t = timestamp(rd, 'dataAge', scope_generated or generated)
        items = {}
        for iid, row in rd['items'].items():
            if not ((type(iid) is int and 0 < iid < 2 ** 53)
                    or (isinstance(iid, str) and VARIANT_KEY_RE.fullmatch(iid))):
                raise ValueError('invalid market snapshot item ID')
            if not isinstance(row, dict):
                raise ValueError('invalid market snapshot item row')
            clean = {}
            for k in _RELEASE_MARKET_FIELDS:
                v = row.get(k)
                if v is None:
                    continue
                if type(v) not in (int, float) or not 0 <= v < 2 ** 53:
                    raise ValueError(f'invalid market snapshot {k} value')
                clean[k] = v
            if 'tsmVel' in clean:
                clean['vel'] = clean['tsmVel']
                clean['velSource'] = 'tsm'
            if not any(clean.get(k) for k in ('p', 'mb', 'mkt', 'hist')):
                raise ValueError('market snapshot item has no usable price')
            # The TSM band has no median. A median marks an old model
            # interval, which must not masquerade as the packaged model.
            if (row.get('p50') is not None or not ('p10' in clean and 'p90' in clean)
                    or clean['p10'] > clean['p90']):
                clean.pop('p10', None)
                clean.pop('p90', None)
            items[iid] = clean
        books[scope] = {'t': t, 'items': items}
    return books, realm_age, region_age


def _read_release_series(path, scopes):
    if path is None:
        return {}
    with open(path, encoding='utf-8') as fh:
        by_scope = json.load(fh)
    if not isinstance(by_scope, dict) or any(
            not isinstance(by_scope.get(s, {}), dict) for s in scopes):
        raise ValueError('expected scoped series in release inference input')
    return {s: by_scope[s] for s in scopes if s in by_scope}


def cmd_book(sv_arg, out_paths, root=None, feed=None, realm=None, *,
             sources=None, for_release=False, market_snapshot=None,
             models_path=None, book_history_path=None, sale_events_path=None,
             latest_version=None):
    """Emit GoblinMindDB from our own feeds. Merges every
    GoblinMind.lua on the account: newest book snapshot wins per
    item, all snapshots feed the history, ledger sells sum across
    characters, and drop counters sum across accounts per scope.
    Missing data stays nil — honest absence, never fabricated.
    Release output keeps install state private and does not update
    caches or upload to the backend. An explicit market snapshot
    replaces the install's live inputs.
    Returns the emitted SV signature, or None when the clobber
    guard skips the emit."""
    if market_snapshot is not None and not for_release:
        raise ValueError('market snapshot is release-only')
    if (book_history_path is not None or sale_events_path is not None) and (
            market_snapshot is None or not for_release or models_path is None):
        raise ValueError('release inference inputs require a market snapshot and model')
    if market_snapshot is not None:
        sources = ()
    elif sources is None:
        sources = _sv_sources(_book_sv_paths(sv_arg, root))
    sv_sig = {}
    # scope = addon's "Realm-Faction" — books merge only within the
    # same scope; legacy flat books land under 'default'
    books_by_scope, ledger_bychar = {}, {}
    drops_by_scope, drop_acks_by_scope = {}, {}
    reset_positions = {}
    risk_budget = None
    wealth_samples = []
    mesh_ev, mesh_mb, mesh_seq = [], [], 0
    for source in sources:
        sv_sig[source.path] = source.digest
        sv = _parse_sv_tables(source.text,
                              ['GoblinMindSettings', 'GoblinMindLedger',
                               'GoblinMindHistory'])
        gms = sv.get('GoblinMindSettings') or {}
        rb = gms.get('riskBudget')
        if isinstance(rb, (int, float)) and math.isfinite(rb):
            risk_budget = rb
        w = gms.get('wealthHist')
        if w:
            wealth_samples.extend(
                w.values() if isinstance(w, dict) else w)
        reset_positions.update(
            ((sv.get('GoblinMindHistory') or {}).get('resets')) or {})
        for scope, b in (gms.get('books') or {}).items():
            if b and b.get('items'):
                books_by_scope.setdefault(
                    str(scope), []).append(b)
        b = gms.get('book')
        if b and b.get('items'):
            books_by_scope.setdefault(
                str(b.get('scope') or 'default'), []).append(b)
        ledger_bychar.update(
            (sv.get('GoblinMindLedger') or {}).get('byChar') or {})
        # crowd drop stats — unscoped in the SV; dropsScope carries
        # the realm the addon recorded them under
        drops = gms.get('drops')
        if gms.get('dropsScope') and isinstance(drops, dict) and drops:
            scope = str(gms['dropsScope'])
            snapshot = drops_by_scope.setdefault(
                scope, {'n': {}, 'd': {}, 'names': {}})
            _merge_drop_stats(snapshot, gms)
            account = gms.get('dropsAccount')
            if isinstance(account, str) and account:
                ack = {'n': {}, 'd': {}, 'names': {}}
                _merge_drop_stats(ack, gms)
                drop_acks_by_scope.setdefault(scope, {})[account] = ack
        # mesh staging — wire records the addon parked in the SV;
        # meshAck (emitted below) is the purge handshake. Lua arrays
        # parse as int-keyed dicts — take .values() for the records
        mesh = gms.get('mesh') or {}
        for key in ('ev', 'mb'):
            recs = mesh.get(key)
            if isinstance(recs, dict):
                recs = list(recs.values())
            for e in recs or []:
                (mesh_ev if key == 'ev' else mesh_mb).append(e)
                if isinstance(e, dict):
                    mesh_seq = max(mesh_seq, e.get('q') or 0)
    if market_snapshot is not None:
        snapshot_books, tsm_realm_age, tsm_region_age = \
            _read_release_market(market_snapshot, time.time())
        books_by_scope = {s: [b] for s, b in snapshot_books.items()}
    if for_release and not books_by_scope:
        raise ValueError('no auction items in the GoblinMind SavedVariables book')
    # the API feed's stored snapshot rides in as another book per scope —
    # newest book wins per item in the merge below, so a fresh dump
    # beats a stale scan and vice versa
    if not for_release:
        for scope, b in api_books().items():
            books_by_scope.setdefault(scope, []).append(b)
    # mesh beacons -> remote books (skip upload, ride merge+history);
    # mesh events -> sales with prev=0 so they never pad the rsalep
    # denominator. Dedupe by sig — the SV may be re-read before the
    # ack round-trips and purges the stage
    for e in mesh_mb:
        s, iid = e.get('s'), e.get('i')
        if not s or not iid:
            continue
        books_by_scope.setdefault(str(s), []).append({
            't': e.get('t') or time.time(),
            'items': {str(_iid_key(iid)): {'mb': e.get('m'),
                                      'mbx': e.get('m'),
                                      'sup': e.get('sup') or 0, 'n': 1}},
            'remote': True})
    if mesh_ev and not for_release:
        with _SALES_LOCK:
            mesh_scopes = {str(e.get('s')) for e in mesh_ev if e.get('s')}
            sales = load_sale_events(mesh_scopes)
            canon = canon_scopes(set(sales) | mesh_scopes)
            added = 0
            for e in mesh_ev:
                s, iid = e.get('s'), e.get('i')
                if not s or not iid:
                    continue
                sig = (e.get('t') or 0, e.get('u') or 0,
                       e.get('p') or 0, e.get('l') or 1)
                lst = sales.setdefault(canon[str(s)], {}).setdefault(
                    str(_iid_key(iid)), [])
                if any(_sale_key(x) == sig for x in lst):
                    continue
                lst.append([int(e.get('t') or time.time()),
                            e.get('u') or 0, e.get('p') or 0,
                            e.get('l') or 1, 0, e.get('c') or 'u'])
                added += 1
            if added and save_sale_events(sales):
                LOG.info('mesh: %d wire events folded into sales', added)
    now = time.time()

    # {scope: {iid: [[ts,mb,sup,n],...]}} keyed by canonical scope —
    # every book scope aliasing the same realm writes one series
    if market_snapshot is None:
        hist = load_book_hist(books_by_scope)
        # Fold sales against both scope sets so aliases find their events.
        sales = load_sale_events(set(hist) | set(books_by_scope))
    else:
        hist = _read_release_series(book_history_path, books_by_scope)
        sales = _read_release_series(sale_events_path, books_by_scope)
    # alias scopes (dark-API '-Alliance', the 'Realm-'/'-?' fallbacks,
    # remote books under either spelling) fold into the canonical
    # scope BEFORE the realms table builds — emitted realms keys must
    # match what the addon's healed GM.Scope() answers, or the fresh
    # book lands on a scope nobody reads while the stale named scope
    # answers 18-day-old rows. History/sales scope names feed the
    # alias map: the canonical realm may only exist there while every
    # live book sits dark-API.
    _bcanon = canon_scopes(set(books_by_scope) | set(hist) | set(sales)
                         | set(drops_by_scope) | set(drop_acks_by_scope))
    if market_snapshot is None and any(k != v for k, v in _bcanon.items()):
        folded = {}
        for _s, _bs in books_by_scope.items():
            folded.setdefault(_bcanon[_s], []).extend(_bs)
        books_by_scope = folded
        folded = {}
        for _s, _d in drops_by_scope.items():
            folded.setdefault(_bcanon[_s], _d)
        drops_by_scope = folded
        folded = {}
        for _s, _a in drop_acks_by_scope.items():
            folded.setdefault(_bcanon[_s], {}).update(_a)
        drop_acks_by_scope = folded
    if market_snapshot is None:
        # Stored-book heal, brain-side mirror of AH.lua's
        # healBookRows: a book predating the lot-total fix proves its
        # poisoned rows itself (any iid with a qty>1 fingerprint
        # recorded lot totals as per-unit). Dropping here keeps stale
        # books from re-injecting inflated rows into history, delta
        # sales, uploads, and the merge until the addon's own heal
        # drops them from the SV on next load.
        for _bs in books_by_scope.values():
            for _b in _bs:
                _heal_book_rows(_b)
    if not for_release:
        # push each scope's newest local book upstream — remote-flagged
        # (pulled) entries skip themselves inside
        backend_upload_books(books_by_scope, drops_by_scope,
                             drop_acks_by_scope=drop_acks_by_scope)
        # sale deltas: newest lots-carrying book per scope diffs against
        # the previous snapshot (local scans and pulled books both count)
        delta_record({s: max((b for b in bs if b.get('lots')),
                             key=lambda x: x.get('t') or 0, default=None)
                      for s, bs in books_by_scope.items()
                      if any(b.get('lots') for b in bs)})
    hist_scope = canon_scopes(set(hist) | set(books_by_scope))
    history_books = books_by_scope.items() if market_snapshot is None else ()
    for scope, books in history_books:
        sh = hist.setdefault(hist_scope[scope], {})
        for b in books:
            snap_t = int(b.get('t') or now)
            for iid, e in (b.get('items') or {}).items():
                rec = sh.setdefault(str(_iid_key(iid)), [])
                # idempotent — a re-run on the same flush must not
                # double-count the snapshot
                if not any(r and r[0] == snap_t for r in rec):
                    # the price series is mbx — the cheapest ask
                    # EXCLUDING the player's own. mb is own-inclusive,
                    # so the player's posts write their asking price
                    # into history as "the market" and _market_value
                    # learns it back (60 posts at ~1g taught
                    # "squid = 1g" while real asks sat at 11s).
                    # mbx=-1 = own-only wall: no non-own read exists,
                    # so the price stays nil rather than record own
                    rec.append([snap_t, _history_price(e), e.get('sup'),
                                e.get('n')])
    if not for_release:
        tier_book_hist(hist, int(now))
        save_book_hist(hist)

    def _norm(s):
        return re.sub(r'[^a-z0-9]', '', s.lower())

    # velocity per scope — a char's sells attribute to the scope whose
    # realm matches their char key ("Name-Realm" display form)
    vel = {}
    for ck, iid, t, qty, _unit in ledger_sells(ledger_bychar):
        if now - t >= VEL_DAYS * 86400:
            continue
        crealm = ck.rsplit('-', 1)[-1] if '-' in ck else ''
        targets = [s for s in books_by_scope
                   if _norm(s.rsplit('-', 1)[0])
                   == _norm(crealm)] or list(books_by_scope)
        for s in targets:
            v = vel.setdefault(s, {})
            v[iid] = v.get(iid, 0) + qty

    # failed listings per scope — expired/cancelled quantities over the
    # same window. The addon's planner already divides suggestions by
    # fails-since-last-sale; expn gives the emit + datasets the raw
    # measure (x.ask = the price that didn't clear, in the txn stream)
    fails = {}
    for ck, iid, t, qty, _kind, _ask in ledger_failures(ledger_bychar):
        if now - t >= VEL_DAYS * 86400:
            continue
        crealm = ck.rsplit('-', 1)[-1] if '-' in ck else ''
        targets = [s for s in books_by_scope
                   if _norm(s.rsplit('-', 1)[0])
                   == _norm(crealm)] or list(books_by_scope)
        for s in targets:
            f = fails.setdefault(s, {})
            f[iid] = f.get(iid, 0) + qty

    # clobber guard: a parse that found no books means the SV was
    # read mid-write, the addon migrated formats, or the player just
    # hasn't scanned yet — refuse to overwrite a populated DB
    # (shipped or previously emitted) with an empty one.
    if not books_by_scope and (
            any(hist.get(s) for s in hist)
            or any(_existing_db_has_items(o) for o in out_paths)):
        LOG.warning('book emit skipped — no books parsed but a '
                    'populated DB/history exists (mid-write SV, format '
                    'migration, or no scans yet); keeping last good DB')
        return

    # TSM backend: parse AppData realm+region chunks for the
    # configured realm — the shared feed TSM pulls from. It's the
    # source of truth where most current; a fresher full scan wins.
    # Scope names match (both are "Realm-Faction"), so TSM items map
    # straight onto book scopes.
    tsm_by_scope = {}
    if market_snapshot is None:
        tsm_realm_age = tsm_region_age = 0
    if market_snapshot is None and os.path.basename(sv_arg).lower() != 'goblinmind.lua' \
            and os.path.exists(sv_arg):
        # feed is a coverage-filler, not a source of record — a torn
        # or settling AppData degrades to a book-only emit rather
        # than failing the release
        settled = True
        if for_release:
            before = os.stat(sv_arg)
            settled = (time.time() - before.st_mtime
                       >= APPDATA_SETTLE_SECONDS)
            if not settled:
                LOG.warning('AppData.lua still settling — '
                            'book-only emit: %s', sv_arg)
        if settled:
            tsm_by_scope, _, tsm_realm_age, tsm_region_age = \
                tsm_items(read_chunks(sv_arg), realm)
            if for_release:
                after = os.stat(sv_arg)
                if (before.st_mtime_ns, before.st_size) != (
                        after.st_mtime_ns, after.st_size):
                    LOG.warning('AppData.lua changed during the emit '
                                '— dropping feed rows: %s', sv_arg)
                    tsm_by_scope = {}
    if for_release and market_snapshot is None and not any(tsm_by_scope.values()):
        LOG.warning('no auction items in %s — book-only emit', sv_arg)

    # TSM scope names differ from the addon's GM.Scope() names —
    # TSM normalizes realms its own way ('Normal-Alliance' vs
    # 'CAMWOWUS1Realm5PvE-Alliance'). Fold the configured TSM realm
    # scope into every book scope sharing its faction suffix.
    tsm_main = tsm_by_scope.get(realm) if realm else {}
    if not tsm_main and not realm and len(tsm_by_scope) == 1:
        # 'watch self' carries no configured realm — a single TSM
        # realm scope is unambiguous; fold it in like a pinned one
        # (multiple realms stay unmerged — guessing would cross-wire)
        realm = next(iter(tsm_by_scope))
        tsm_main = tsm_by_scope[realm]
        LOG.info('tsm realm auto-picked: %s', realm)
    tsm_faction = realm.rsplit('-', 1)[-1] if realm else None
    tsm_consumed = set()

    if models_path is not None and load_ml_models(models_path) is None:
        raise ValueError('could not load the selected ML artifact')
    predictor, value_model = _load_value_model(now, models_path)
    dpredictor, demand_model = _load_demand_model(now, models_path)
    if __package__:
        from . import solver
    else:
        import solver
    vendor_inf, drop_sources = load_vendor_inf(), load_drop_sources()
    if dpredictor is not None:
        vendor_buy_tbl = load_vendor_buy(sv_arg)
        sells_by_iid = {}
        for _ck, si, st, sq, su in ledger_sells(ledger_bychar):
            sells_by_iid.setdefault(si, []).append((st, sq, su))
    else:
        vendor_buy_tbl = {}
    realms = {}
    lots_by_scope, uc_pool_by_scope = {}, {}
    # scope-health: silent thinning reads downstream as "no data" —
    # ship per-scope coverage counts + a warn flag so the client can
    # say "book thin, rescan" instead of looking empty. Prior-emit
    # counts persist in api_state for the shrink signal.
    emit_health = market_snapshot is None and not for_release
    prev_scope_items = (_load_api_state().get('scope_items') or {}
                        if emit_health else {})
    scope_item_counts = {}
    for scope, books in books_by_scope.items():
        # newest book per item defines the current listing picture
        latest, observed_at, latest_t = {}, {}, 0
        for b in sorted(books, key=lambda x: x.get('t') or 0):
            latest_t = int(b.get('t') or latest_t)
            for iid, e in (b.get('items') or {}).items():
                e = _scrub_book_row(e)
                if e is None:
                    LOG.warning('book row for %r in %s is not a table — dropped',
                                iid, scope)
                    continue
                key = _iid_key(iid)
                latest[key] = e
                observed_at[key] = latest_t
        items = {}
        dstats = delta_stats(scope, sales, hist_scope) if market_snapshot is None else {}
        for iid, e in latest.items():
            if market_snapshot is not None:
                items[iid] = e
                continue
            samples = [(r[0], r[1])
                       for r in hist.get(hist_scope[scope], {}).get(str(iid), [])
                       if len(r) > 1 and r[0] and r[1]
                       and now - r[0] < HIST_KEEP]
            p = _market_value(samples, now)
            # our own TSM-analog fields — no fallback: recent = the
            # same weighted model over the last 3d, hist = unweighted
            # median over the whole retained window (long-run anchor)
            recent = _market_value(
                [(t, pr) for t, pr in samples
                 if now - t <= 3 * 86400], now)
            hist_p = _median([pr for _, pr in samples if pr])
            # bound the emitted model by the observed non-own wall —
            # a poisoned or stale window can't advertise past ~3x the
            # cheapest live ask. Same ±3x trim factor _market_value
            # applies inside the series.
            wall = _obs_wall(e)
            # hist stays uncapped on purpose: "the series ran high
            # while the wall sits low" is ALSO the dump/reversion
            # shape the reset signal exists to catch — capping the
            # anchor would erase its reversion target. The two
            # shapes are indistinguishable in the data; the fix for
            # the poisoned case is the mbx fold above, not a cap.
            if wall:
                _cap = wall * 3
                if p: p = min(p, _cap)
                if recent: recent = min(recent, _cap)
            ds = dstats.get(iid) or {}
            market_vel = ds.get('vel')
            ledger_vel = None if for_release else vel.get(scope, {}).get(iid)
            items[iid] = {
                'mb': e.get('mb'),
                'mbx': None if e.get('mbx') == -1 else e.get('mbx'),
                'mbx2': None if e.get('mbx2') == -1 else e.get('mbx2'),
                'sup': e.get('sup'),
                'n': e.get('n'),
                'p': p, 'mkt': p,
                'hist': hist_p,
                'recent': recent,
                'rsale': ds.get('rsale'),
                'rsalep': ds.get('rsalep'),
                'veln': ds.get('veln'),
                # market-wide delta velocity wins; personal ledger
                # rate remains on live emits when the delta engine has no window yet
                'vel': market_vel or ledger_vel,
                'velSource': 'market' if market_vel else 'ledger' if ledger_vel else None,
                'expn': fails.get(scope, {}).get(iid),
            }
        # merge over the TSM backend for this scope: TSM-only fields
        # (hist/recent/region stats/reset) always come from TSM; the
        # book's live listing fields win when the scan is fresher than
        # the feed (per-item rule is scope-level: one snapshot time
        # vs one downloadTime)
        same_faction = tsm_faction and \
            scope.rsplit('-', 1)[-1] == tsm_faction
        tsm_scope_items = (latest if market_snapshot is not None
                           else (tsm_main or {}) if same_faction else {})
        if tsm_scope_items and market_snapshot is None:
            tsm_consumed.add(realm)
        tsm_asof = (latest_t if market_snapshot is not None
                    else max(tsm_realm_age, tsm_region_age))
        model_scope = hist_scope[scope]
        model_history = hist.get(model_scope, {})
        scope_sales = sales.get(model_scope) if market_snapshot is not None else (
            sales.get(model_scope) or {})
        # M.D: the newest lots-carrying book is the scope's live ladder
        # for reset_ev; the pooled undercut rate is uc's shrinkage prior
        scope_lots = {}
        for _b in sorted(books, key=lambda x: x.get('t') or 0):
            if _b.get('lots'):
                scope_lots = _b['lots']
        uc_pool = [0, 0]
        if market_snapshot is None:
            for _r in model_history.values():
                _h, _n = _undercut_pairs(_r)
                uc_pool[0] += _h
                uc_pool[1] += _n
        lots_by_scope[scope] = scope_lots
        uc_pool_by_scope[scope] = uc_pool
        # Coverage fill ("regress with the AI"): a dropped replicate
        # collect leaves traded items out of every current book — they
        # would emit no row at all, which reads downstream as "no
        # market". Items with a recorded series regress a row from it:
        # p/mkt/hist/recent only — listing fields stay absent (nothing
        # was OBSERVED this scan) and est tags the row as regression
        # output, not data. observed_at stamps the newest SAMPLE, so
        # the value-model's MAX_BOOK_AGE gate still kills predictions
        # on a stale series honestly.
        live_known = 0
        if market_snapshot is None:
            for _iid, _recs in model_history.items():
                samples = [(r[0], r[1]) for r in _recs
                           if len(r) > 1 and r[0] and r[1]
                           and now - r[0] < HIST_KEEP]
                if not samples:
                    continue
                live_known += 1
                iid = _iid_key(_iid)
                if iid in items:
                    continue
                p = _market_value(samples, now)
                if not p:
                    continue
                items[iid] = {
                    'p': p, 'mkt': p,
                    'hist': _median([pr for _, pr in samples if pr]),
                    'recent': _market_value(
                        [(t, pr) for t, pr in samples
                         if now - t <= 3 * 86400], now),
                    'est': 1,
                }
                observed_at[iid] = max(r[0] for r in samples)
        calibration = (predictor.refresh(now, model_history, vendor_inf or None,
                                         drop_sources or None, tsm_scope_items, tsm_asof)
                       if predictor and predictor.scope == model_scope else None)
        merged = dict(tsm_scope_items)
        for iid, e in items.items():
            prior = tsm_scope_items.get(iid) or {}
            observed = observed_at[iid]
            records = model_history.get(str(iid), ())
            if market_snapshot is not None and records and (
                    calibration is not None or (dpredictor is not None
                                                and dpredictor.scope == model_scope)):
                # Use the bundle's actual observation clock, never invent
                # a sample at the newer emit timestamp. Still require the
                # price and supply to match the live market row.
                records = [r for r in records if r and 0 < r[0] <= observed]
                if records:
                    observed = max(r[0] for r in records)
            # coverage-filled rows have no live observation to match —
            # expected=None lets the model regress the newest HISTORY
            # sample instead of asserting it equals a live row
            expected = ((observed, _history_price(latest[iid]),
                         e.get('sup')) if iid in latest else None)
            m = dict(prior)
            # feed demoted to coverage-filler: a book row is the market
            # of record for every field it produces — the old freshness
            # war let a stale feed overwrite live book values wholesale
            # (and re-inflate past the wall cap). Fields the book can't
            # make (the p10/p90 band) ride through from prior.
            # anchor survives for accepts_interval's prior-divergence
            # check on the value-model prediction
            anchor = m.get('mkt') or m.get('hist')
            for k in ('mbx', 'mbx2', 'n', 'mb', 'sup', 'p', 'mkt', 'vel', 'velSource',
                      'hist', 'recent', 'rsale', 'rsalep', 'est'):
                if e.get(k) is not None:
                    m[k] = e[k]
            # the merged row rides under the same observed-wall bound —
            # a feed-persisted p/mkt re-inflating past a live book wall
            # is the same manufactured price the book-side cap exists
            # for. The wall reads the RAW book row — the emitted dict
            # drops mbx2, and the second rung is the preferred bound
            wall = _obs_wall(latest.get(iid) or e)
            if wall and market_snapshot is None:
                _cap = wall * 3
                for k in ('p', 'mkt', 'recent'):
                    if m.get(k):
                        m[k] = min(m[k], _cap)
            if (calibration is not None
                    and 0 <= now - observed < value_model.MAX_BOOK_AGE
                    and (e.get('p') is not None or not any(
                        prior.get(k) is not None for k in ('p', 'mkt')))):
                # A TSM snapshot observed after this book cannot be its prior.
                row = value_model.feature_row(
                    records,
                    observed, iid, vendor_inf or None, drop_sources or None,
                    value_model.observed_prior(prior, tsm_asof, observed),
                    expected=expected)
                q = predictor.infer(model_scope, row, calibration)
                if value_model.accepts_interval(q, anchor):
                    m.update(q)
            # veln rides only where OUR measured vel won — TSM's
            # regionSoldPerDay wearing our event count reads as
            # measured, not inherited
            our_vel_won = e.get('vel') is not None
            if our_vel_won and e.get('veln') is not None:
                m['veln'] = e['veln']
            else:
                m.pop('veln', None)
            if dpredictor is not None and dpredictor.scope == model_scope:
                bid = demand_model.base_id(iid)
                events = (scope_sales.get(str(iid), () if market_snapshot is not None else None)
                          if scope_sales is not None else None)
                if market_snapshot is not None and events:
                    events = [ev for ev in events if ev and ev[0] <= latest_t]
                drow = demand_model.feature_row(
                    records, now, events,
                    sells_by_iid.get(bid), prior,
                    (vendor_buy_tbl.get(bid), bid in vendor_inf,
                     drop_sources.get(bid) or ()),
                    expected=expected)
                dem = drow and dpredictor.infer(model_scope, drow)
                if dem:
                    m['demand'] = dem['demand']
                    # TradePlan.lua PlanVelocity caps at veln / VEL_DAYS;
                    # Reset.lua MIN_VEL_EVENTS and TradePlan's default are 5.
                    tsm_vel = m.get('tsmVel')
                    if (for_release and tsm_vel is not None
                            and dem['veln'] < 5
                            and dem['veln'] / VEL_DAYS < dem['vel']):
                        m['vel'], m['velSource'] = tsm_vel, 'tsm'
                        m.pop('veln', None)
                    elif our_vel_won or for_release:
                        m['vel'], m['veln'] = dem['vel'], dem['veln']
                        m['velSource'] = 'demand'
            merged[iid] = m
        realms[scope] = {
            'items': merged,
            'dataAge': (latest_t if market_snapshot is not None else
                        max(latest_t, tsm_realm_age if tsm_scope_items else 0))
            or None,
            'generated': int(now),
        }
        if emit_health:
            n_items = len(merged)
            n_obs = len(latest)          # observed in a current book
            n_est = sum(1 for _e in merged.values() if _e.get('est'))
            prev = prev_scope_items.get(scope) or {}
            prev_o = prev.get('o')
            # observed shrink — not emitted-row shrink: the coverage
            # fill est-fills dropped items, which masks a collapsed
            # book in `i` while `o` still tells the truth
            shrink = (n_obs / prev_o if prev_o else None)
            warn = 0
            # thin: under half of what history knows is on the wall now
            if live_known >= 30 and n_obs < live_known * 0.5:
                warn |= 1
            # shrank: live coverage <60% of the last emit's
            if prev_o and prev_o >= 50 and shrink < 0.6:
                warn |= 2
            realms[scope]['health'] = {
                'i': n_items, 'o': n_obs, 'e': n_est, 'k': live_known,
                's': shrink, 'w': warn,
            }
            scope_item_counts[scope] = {'i': n_items, 'o': n_obs}
            if warn:
                LOG.warning('scope %s thin — %d observed / %d known '
                            '(%d est-filled), emit %s%s — rescan advised',
                            scope, n_obs, live_known, n_est,
                            f'{n_items} items'
                            + (f' ({shrink:.0%} of last)' if shrink
                               else ''),
                            '!' if warn & 2 else '')
        # crowd drop stats ride the scope's remote books — newest
        # drops-carrying book wins
        for b in sorted(books, key=lambda x: x.get('t') or 0):
            if b.get('drops'):
                realms[scope]['drops'] = b['drops']
    # a TSM realm with no same-faction book scope still emits under
    # its own name — reachable via the flat top-level mirror
    for scope, tsm_scope_items in tsm_by_scope.items():
        if scope not in tsm_consumed and scope not in realms:
            realms[scope] = {
                'items': tsm_scope_items,
                'dataAge': tsm_realm_age or None,
                'generated': int(now),
            }

    # region aggregate — pooled across realm scopes, supply-weighted
    # (proposal §5). One polled realm → its own stats honestly stand
    # in for the region; nothing borrowed from TSM.
    region_items = {}
    region_realms = realms.values() if market_snapshot is None else ()
    for rd in region_realms:
        for iid, it in rd['items'].items():
            r = region_items.setdefault(iid, {'w': 0, 'm': 0, 'h': []})
            w = it.get('sup') or 1
            if it.get('mkt'):
                r['m'] += it['mkt'] * w
                r['w'] += w
            if it.get('hist'):
                r['h'].append(it['hist'])
    for rd in region_realms:
        for iid, it in rd['items'].items():
            r = region_items.get(iid)
            if not r:
                continue
            if r['w']:
                it['rmkt'] = int(r['m'] / r['w'])
            if r['h']:
                it['rhist'] = _median(r['h'])
    # reset signal last: its anchor and facts are the merged row's,
    # whichever source won each field — and the modeled EV rides when
    # the demand model answered (its presence is the fresh-book gate)
    for scope, rd in realms.items():
        _lots = lots_by_scope.get(scope) or {}
        _pool = uc_pool_by_scope.get(scope) or (0, 0)
        _hist = (hist.get(hist_scope.get(scope, scope), {})
                 if market_snapshot is None else {})
        for iid, it in rd['items'].items():
            sig = reset_signal(it if market_snapshot is None else {
                k: v for k, v in it.items() if k not in ('vel', 'veln')})
            if sig:
                reset_ev(sig, it, iid, _lots,
                         _hist.get(str(iid), ()),
                         (vendor_buy_tbl or {}).get(
                             demand_model.base_id(iid))
                         if demand_model else None,
                         _pool)
                it['reset'] = sig
            else:
                it.pop('reset', None)
        # M.E: the ranked plan portfolio — the solver spends the
        # SV-reported risk budget across the scope's scored sweeps.
        # No budget visible (no riskBudget pref, no gold data) →
        # no plan. Release emits never carry it: plan.b is the
        # account's gold budget — install state stays private.
        if risk_budget is not None and not for_release:
            gold = solver.gold_on_hand({'wealthHist': wealth_samples},
                                       ledger_bychar)
            budget = (None if gold is None else max(
                0, int(gold * risk_budget)
                - solver.exposure_from_positions(reset_positions)))
            if budget is not None:
                plan = [{'iid': _iid_key(iid), 'qty': sig['q'],
                         'cost': sig['c'], 'ev': sig['ev'],
                         'uc': sig['uc']}
                        for iid, it in rd['items'].items()
                        for sig in (it.get('reset'),)
                        if sig is not None
                        and sig.get('ev') is not None
                        and isinstance(sig.get('veln'), (int, float))
                        and sig['veln'] >= 5
                        and sig.get('q') and sig.get('c')]
                if plan:
                    rd['plan'] = {'b': budget, 'p': [
                        {'i': c['iid'], 'q': c['qty'], 'c': c['cost'],
                         'e': c['ev'], 'u': c['uc'], 'r': c['rank']}
                        for c in solver.solve(plan, budget)]}

    if scope_item_counts:
        _api_put({'scope_items': scope_item_counts}, 'scope_items')

    # flat top-level mirror of the primary scope — keeps pre-realm
    # consumers working (largest scope wins)
    primary = max(realms, key=lambda s: len(realms[s]['items']),
                  default=None)
    flat = realms[primary] if primary else {}

    db = {
        'version': 3,
        'source': 'bookfeed',
        **({} if for_release else {
            'filedBugs': [{'id': rid, 'url': url}
                          for rid, url in load_filed().items()],
        }),
        'generated': int(now),
        # client computes time() - dataAge — must be the snapshot
        # TIMESTAMP (like the TSM emit's newest downloadTime), not
        # an age duration
        'dataAge': flat.get('dataAge'),
        # TSM backend clocks — the addon's RealmAge/RegionAge read
        # these; None when AppData wasn't parsed (SV-path invocation)
        'realmAge': tsm_realm_age or None,
        'regionAge': tsm_region_age or None,
        'feed': feed,
        **({'latestVersion': latest_version}
           if not for_release and latest_version is not None else {}),
        **({} if for_release else {
            'meshAck': mesh_seq,
            # Only subtract the active account's contribution; legacy
            # per-install acks cannot be attributed to individual accounts.
            'dropsAck': (_load_api_state().get('drops_acked_by_account') or {}),
            # last-attempt backend health for /goblin status + config
            # state for the in-game onboarding popup
            'backend': _backend_emit(),
            # pulled writ boards {name: {t, orders[]}} + this install's
            # op outcomes keyed by staging rid — Orders.lua watches both
            'boards': api_boards(),
            'orderResults': _order_results_emit(),
            # crafting writs v2: browsable shop rosters per board plus
            # the private request inbox/outbox and op acks — Writs.lua
            'rosters': api_rosters(),
            'writs': api_writs(),
            'writResults': _writ_results_emit(),
            # relay-host results — staged relayOut envelopes we've
            # POSTed; the addon whispers register creds (Y) and op
            # failures (X) back to their requesters from this
            'relayResults': _relay_results_emit(),
            'api': _api_emit(),
            # where the companion app lives — absolute paths so the
            # wizard can show them in a copyable box
            'brain': _brain_emit(),
            # one-shot SavedVariable heal: after a data-model bug
            # poisons recorded market values (lot-total / api-wall),
            # purge scripts write heal_hist.json and History.lua
            # drops the listed iids' GoblinMindHistory points once
            'healHist': _heal_hist_emit(),
        }),
        'realms': realms,
        'items': flat.get('items', {}),
        # vendorBuy is static data scraped from TSM's own addon files —
        # resolve under the feed's WoW root (feeds.json `root`, or the
        # root derived from whichever path located the feed)
        'vendorBuy': load_vendor_buy(os.path.join(
            _sv_root(sv_arg, root), 'Interface', 'AddOns',
            'TradeSkillMaster_AppHelper', 'AppData.lua')),
        'vendorInf': vendor_inf,
        'recipeSources': load_recipe_sources(),
        'skillBands': load_recipe_bands(),
        'fishPools': load_fish_pools(),
        'dropSources': drop_sources,
    }
    if book_history_path is not None and not any(
            'p50' in row or 'demand' in row
            for realm_rows in realms.values() for row in realm_rows['items'].values()):
        raise ValueError('release inference produced no predictions')
    data = None
    for out in out_paths:
        if data is None:
            data = _encode_db(db)
        _write_db_bytes(data, out)
        LOG.info('book emit %d scopes %d items (%d sv) -> %s',
                 len(realms), sum(len(r['items'])
                                for r in realms.values()),
                 len(sv_sig), out)
    return sv_sig


# ---------- in-game bug reports -> GitHub ----------
# The addon stages reports in the GoblinMindSettings SavedVariable as
# "id|hex" strings (SV only flushes on /reload or logout). We regex
# them out of the SV file, file each to GitHub via REST using the git
# credential manager's token, and echo filed ids back to the addon
# through the emitted GoblinMindDB.filedBugs so it clears them.

REPO = os.environ.get('GOBLINMIND_REPO', 'ZhigZhog/GoblinMind')
REPORT_RE = re.compile(r'"(gm-[^"|]+)\|([0-9a-fA-F]+)"')
# in-game backend onboarding stages bm-<ts>-<n>|<hex(url\nname\nscope\nkey)>
# in the same SavedVariables file — newest request wins
BACKEND_REQ_RE = re.compile(r'"(bm-(\d+)-[^"|]+)\|([0-9a-fA-F]+)"')
# Blizzard-API onboarding stages api-<ts>-<n>|<hex(id\nsecret\nregion\nscope)>
API_REQ_RE = re.compile(r'"(api-(\d+)-[^"|]+)\|([0-9a-fA-F]+)"')
FILED_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'filed_bugs.json')


FEEDS_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), 'feeds.json')


def load_feeds():
    """Named feed registry — one entry per WoW install/feed:
    {"forever": {"name": "WoW Forever", "appdata": ".../AppData.lua",
    "root": ".../_forever_", "out": ["...Data.lua", "...Data.lua"]}}
    Porting to another client = add an entry, no code change."""
    try:
        with open(FEEDS_PATH, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_feeds(feeds):
    tmp = FEEDS_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(feeds, fh, indent=1)
    _atomic_replace(tmp, FEEDS_PATH)


def self_feed():
    """Zero-config feed for packaged releases: when the script lives
    inside a WoW install (Interface/AddOns/<addon>/brain/), root and
    out derive from __file__ — no feeds.json needed. Returns None
    when run from a dev tree or anywhere else."""
    here = os.path.dirname(os.path.abspath(__file__))      # .../brain
    addon_dir = os.path.dirname(here)                      # .../GoblinMind
    addons_dir = os.path.dirname(addon_dir)                # .../AddOns
    interface = os.path.dirname(addons_dir)                # .../Interface
    root = os.path.dirname(interface)                      # .../_forever_
    if os.path.basename(interface).lower() != 'interface':
        return None
    if not os.path.isdir(os.path.join(root, 'WTF')):
        return None
    # When TSM's app data exists, watch IT: the desktop app's periodic
    # pushes then drive emits (the ~hourly cadence) AND cmd_book's TSM
    # merge reads real chunks instead of the script. Without TSM the
    # book feed has no AppData — watch the script itself so the stat
    # path stays valid and quiet.
    tsm_appdata = os.path.join(
        addons_dir, 'TradeSkillMaster_AppHelper', 'AppData.lua')
    watch = (tsm_appdata if os.path.isfile(tsm_appdata)
             else os.path.abspath(__file__))
    # realm pins which TSM scope folds into the book scopes — read an
    # optional override from feeds.json ('self' entry or top-level
    # 'realm'); without it cmd_book auto-picks a single TSM realm
    cfg = load_feeds() or {}
    realm = ((cfg.get('self') or {}).get('realm') if isinstance(
        cfg.get('self'), dict) else None) or cfg.get('realm')
    return {'appdata': watch,
            'root': root,
            'out': [os.path.join(addons_dir, 'GoblinMind_Data',
                                 'Data.lua')],
            'realm': realm}


def resolve_feed(arg, outs):
    """arg is a feed name (feeds.json), an AppData.lua path, or a
    GoblinMind.lua SV path. Returns (appdata, outs, feed_name, root,
    realm). Config outs are used when the CLI gives none; `realm`
    scopes TSM chunk selection to one "Realm-Faction" scope."""
    if arg == 'self':
        f = self_feed()
        if not f:
            raise SystemExit(
                "'self' feed: script is not inside a WoW install "
                "(expected .../Interface/AddOns/<addon>/brain/)")
        return (f['appdata'], list(outs) or f['out'], 'self',
                f['root'], f.get('realm'))
    f = load_feeds().get(arg)
    if f:
        return (f['appdata'], list(outs) or f.get('out', []), arg,
                f.get('root'), f.get('realm'))
    return arg, outs, None, None, None


def sv_paths(appdata, root=None):
    """All GoblinMind.lua SavedVariables under the feed's
    WTF/Account tree. root defaults to the path derived from the
    AppData location; feeds.json may pin it explicitly."""
    if not root:
        root = os.path.normpath(os.path.join(
            os.path.dirname(appdata), '..', '..', '..'))
    return sorted(glob.glob(os.path.join(
        root, 'WTF', 'Account', '*', 'SavedVariables',
        'GoblinMind.lua')))


def _sv_texts(appdata, root, sources):
    if sources is None:
        sources = _sv_sources(sv_paths(appdata, root))
    return (source.text for source in sources)


def load_filed():
    try:
        with open(FILED_PATH, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_filed(filed):
    tmp = FILED_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(filed, fh, indent=1)
    _atomic_replace(tmp, FILED_PATH)


def gh_token():
    """Pull the github.com token git already has (credential manager
    / .git-credentials) — no secret stored in the repo."""
    p = subprocess.run(
        ['git', 'credential', 'fill'],
        input='protocol=https\nhost=github.com\n\n',
        capture_output=True, text=True,
        timeout=15)
    for line in p.stdout.splitlines():
        if line.startswith('password='):
            return line.split('=', 1)[1].strip()
    return None


def ensure_labels(token, labels):
    """Create any missing labels — the API 422s on duplicates, which
    is the happy path for 'already exists'. Version labels are
    created on demand so every build files under its own tag."""
    for name in labels:
        req = urllib.request.Request(
            f'https://api.github.com/repos/{REPO}/labels',
            data=json.dumps({'name': name, 'color': 'bfd4f2'}).encode(),
            method='POST',
            headers={
                'Authorization': f'Bearer {token}',
                'Accept': 'application/vnd.github+json',
                'User-Agent': 'goblinmind-brain',
                'Content-Type': 'application/json',
            })
        try:
            urllib.request.urlopen(req, timeout=20).close()
        except urllib.error.HTTPError as e:
            if e.code != 422:
                raise


def file_issue(token, title, body, labels=()):
    req = urllib.request.Request(
        f'https://api.github.com/repos/{REPO}/issues',
        data=json.dumps({'title': title, 'body': body,
                         'labels': list(labels)}).encode(),
        method='POST',
        headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'goblinmind-brain',
            'Content-Type': 'application/json',
        })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())['html_url']


def process_bugs(appdata, root=None, *, sources=None):
    """Scan the SV file(s) for staged reports, file anything new.
    Returns [(id, url)] newly filed this pass."""
    newly = []
    filed = load_filed()
    reports = []
    for text in _sv_texts(appdata, root, sources):
        for rid, hexbody in REPORT_RE.findall(text):
            if rid not in filed:
                reports.append((rid, hexbody))
    if not reports:
        return newly
    token = gh_token()
    if not token:
        LOG.warning('bug reports staged but no github.com credential '
                    'in git — reports held for next pass')
        return newly
    for rid, hexbody in reports:
        try:
            payload = bytes.fromhex(hexbody).decode('utf-8')
            title, _, body = payload.partition('\n')
            title = ('[in-game] ' + (title or 'bug report'))[:120]
            # tag the filing build — diagnostics carry 'version: X';
            # every version gets its own issue label
            ver = re.search(r'^version:\s*([0-9][\w.\-]*)',
                            body or '', re.M)
            labels = [f'v{ver.group(1)}'] if ver else []
            if labels:
                try:
                    ensure_labels(token, labels)
                except Exception:
                    labels = []  # filing matters more than the tag —
                                 # a label-create failure must not
                                 # block the issue itself
            url = file_issue(token, title, body or title, labels)
            filed[rid] = url
            newly.append((rid, url))
            LOG.info('filed %s -> %s', rid, url)
        except Exception:
            LOG.exception('filing %s failed — will retry', rid)
    if newly:
        save_filed(filed)
    return newly


def process_backend_reqs(appdata, root=None, *, sources=None):
    """Scan the SV file(s) for staged backend-onboarding requests.
    The newest request becomes feeds.json's 'backend' block —
    {url, name, scopes[], poll_minutes, upload, key?} — which the next
    poll picks up (the watch loop re-reads _backend_cfg each cycle).
    Consumed watermark lives in api_state.backend_req_at and emits to
    the addon as backend.ack."""
    newest = None  # (ts, rid, url, name, scope, key)
    for text in _sv_texts(appdata, root, sources):
        for rid, ts, hexbody in BACKEND_REQ_RE.findall(text):
            try:
                payload = bytes.fromhex(hexbody).decode('utf-8')
            except ValueError:
                continue
            url, _, rest = payload.partition('\n')
            name, _, rest = rest.partition('\n')
            scope, _, key = rest.partition('\n')
            ts = int(ts)
            if newest is None or ts > newest[0]:
                newest = (ts, rid, url.strip(), name.strip(),
                          scope.strip(), key.strip())
    if not newest:
        return
    ts, rid, url, name, scope, key = newest
    st = _load_api_state()
    if int(st.get('backend_req_at') or 0) >= ts:
        return  # watermark covers this and every older request
    if not url.startswith(('http://', 'https://')):
        LOG.warning('backend request %s rejected: bad url %r', rid, url)
        return
    feeds = load_feeds()
    # merge, don't replace — the request only owns url/name/scope/key.
    # A wholesale `feeds['backend'] = {...}` dropped `boards` (the
    # subscription list /goblin board maintains) on every re-CONNECT
    # and silently stopped the boards pull.
    be = feeds.setdefault('backend', {})
    same_url = (be.get('url') or '').rstrip('/') == url.rstrip('/')
    be.update({
        'url': url,
        'name': name or 'goblinmind',
        'scopes': sorted(set(be.get('scopes') or [])
                         | ({scope} if scope else set())),
        'poll_minutes': be.get('poll_minutes', 15),
        'upload': True,
    })
    if key:
        be['key'] = key
    elif not same_url:
        be.pop('key', None)  # secrets are per-server; don't carry to a new host
    save_feeds(feeds)
    st['backend_req_at'] = ts
    # a token minted against the old endpoint is wrong for the new one
    st.pop('backend_token', None)
    _save_api_state(st)
    LOG.info('backend configured from in-game request %s: %s', rid, url)


def process_api_reqs(appdata, root=None, *, sources=None):
    """Blizzard-API onboarding requests — newest wins, writes
    feeds.json's 'api' block {client_id, client_secret, region,
    realms, poll_minutes}. Watermark in api_state.api_req_at →
    emitted as api.ack."""
    newest = None  # (ts, rid, cid, secret, region, scope)
    for text in _sv_texts(appdata, root, sources):
        for rid, ts, hexbody in API_REQ_RE.findall(text):
            try:
                payload = bytes.fromhex(hexbody).decode('utf-8')
            except ValueError:
                continue
            cid, _, rest = payload.partition('\n')
            secret, _, rest = rest.partition('\n')
            region, _, scope = rest.partition('\n')
            ts = int(ts)
            if newest is None or ts > newest[0]:
                newest = (ts, rid, cid.strip(), secret.strip(),
                          region.strip(), scope.strip())
    if not newest:
        return
    ts, rid, cid, secret, region, scope = newest
    st = _load_api_state()
    if int(st.get('api_req_at') or 0) >= ts:
        return
    if not (cid and secret):
        LOG.warning('api request %s rejected: missing credentials', rid)
        return
    feeds = load_feeds()
    feeds['api'] = {
        'client_id': cid,
        'client_secret': secret,
        'region': region or 'us',
        # {scope: connectedRealmId} — 0 = resolve lazily, same as the
        # installer's api_block()
        'realms': {scope: 0} if scope else {},
        'poll_minutes': 30,
    }
    save_feeds(feeds)
    st['api_req_at'] = ts
    st.pop('token', None)  # creds changed — bearer token is for the old pair
    _save_api_state(st)
    LOG.info('blizzard api configured from in-game request %s', rid)


# writ ops stage in GoblinMindSettings.orderQueue as
# 'ord-<ts>-<n>|<hex(json {v,b,oid/cid,...})>' — same SV staging
# convention as bug reports; the rid doubles as the server's 'op'
# nonce (idempotent replay) and the orderResults key the addon
# watches to clear its queue.
ORDER_RE = re.compile(r'"(ord-[^"|]+)\|([0-9a-fA-F]+)"')
# board join/leave stages 'bo-<ts>-<n>|<hex(name\non)>' — consumed
# in ts order, edits feeds.json's backend.boards list
BOARD_REQ_RE = re.compile(r'"(bo-(\d+)-[^"|]+)\|([0-9a-fA-F]+)"')
# REFRESH-with-no-peers stages 'br-<ts>-<n>|<hex>' — a pull request:
# forces a boards pull + patch emit this pass so the auto-reload
# the addon just did lands on fresh data
BOARD_REFRESH_RE = re.compile(r'"(br-[^"|]+)\|([0-9a-fA-F]+)"')
# /goblin audit stages 'aud-<ts>-<n>|<hex(report)>' — each new rid's
# decoded lines are written to brain.log once (drift visibility)
AUDIT_RE = re.compile(r'"(aud-[^"|]+)\|([0-9a-fA-F]+)"')
# crafting writs v2 stage in GoblinMindSettings.writQueue as
# 'wrt-<ts>-<n>|<hex(json)>' — roster publishes and point-to-point
# request verbs share the queue and the writResults ack table
WRIT_RE = re.compile(r'"(wrt-[^"|]+)\|([0-9a-fA-F]+)"')


def _ord_route(body):
    """Map a staged op to its server path. The addon supplies v/b/
    oid/cid plus verb fields; everything rides the POST body — the
    server ignores keys it doesn't use."""
    q = lambda s: urllib.parse.quote(str(s or ''), safe='')
    qi = lambda s: urllib.parse.quote(str(s or ''), safe=':')
    v, b, oid, cid = body.get('v'), body.get('b'), \
        body.get('oid'), body.get('cid')
    if v == 'post':
        return '/v1/boards/%s/orders' % q(b) if b else None
    if v in ('claim', 'fill', 'reject', 'cancel', 'edit',
             'accept', 'deny', 'force'):
        return ('/v1/boards/%s/orders/%s/%s' % (q(b), qi(oid), v)
                if b and oid else None)
    if v in ('release', 'mrecv'):
        return ('/v1/boards/%s/commits/%s/%s' % (q(b), qi(cid), v)
                if b and cid else None)
    if v == 'ignore':
        return '/v1/ignore'
    if v == 'ban':
        return '/v1/boards/%s/ban' % q(b) if b else None
    return None


def process_orders(appdata, root=None, *, sources=None):
    """POST staged writ ops to the backend. Each result lands in
    api_state.order_results[rid] → emitted as GoblinMindDB.
    orderResults → the addon clears its queue and surfaces the
    outcome. Transport failures retry next pass (server dedups by
    the op nonce, so a double-apply is safe)."""
    cfg = _backend_cfg()
    if not cfg.get('url'):
        return
    st = _load_api_state()
    done = st.setdefault('order_results', {})
    dirty = False
    for text in _sv_texts(appdata, root, sources):
        for rid, hexbody in ORDER_RE.findall(text):
            if rid in done:
                continue
            try:
                body = json.loads(
                    bytes.fromhex(hexbody).decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                done[rid] = {'ok': False, 'err': 'decode',
                             't': int(time.time())}
                dirty = True
                continue
            if body.get('rly'):
                # remote-board op — rides the mesh relay, not our
                # backend; leaves the queue for overlay replay and
                # clears client-side on snapshot confirm
                continue
            path = _ord_route(body)
            if not path:
                done[rid] = {'ok': False, 'err': 'verb',
                             't': int(time.time())}
                dirty = True
                continue
            body['op'] = rid
            try:
                code, r = _backend_op(cfg, path, body)
            except Exception as e:
                LOG.warning('order op %s transport failed: %s',
                            rid, e)
                continue
            res = {'ok': 200 <= code < 300, 'code': code,
                   't': int(time.time())}
            for k in ('error', 'remaining', 'order', 'commit'):
                if r.get(k) is not None:
                    res[k] = r[k]
            done[rid] = res
            dirty = True
            LOG.info('order op %s (%s) -> %d', rid,
                     body.get('v'), code)
    if dirty:
        keys = sorted(done, key=lambda k: done[k].get('t') or 0)
        while len(done) > 128:
            done.pop(keys.pop(0), None)
        _save_api_state(st)
    return dirty


def _writ_route(body):
    """Crafting-writ staged verbs -> server paths. 'roster' publishes
    the shop on a board; 'wpost' addresses a request; the rest are
    lifecycle verbs on the writ row itself."""
    q = lambda s: urllib.parse.quote(str(s or ''), safe='')
    qi = lambda s: urllib.parse.quote(str(s or ''), safe=':')
    v, b, wid = body.get('v'), body.get('b'), body.get('wid')
    if v == 'roster':
        return '/v1/boards/%s/roster' % q(b) if b else None
    if v == 'wpost':
        return '/v1/writs'
    if v in ('wquote', 'waccept', 'wdecline', 'wship', 'wrecv',
             'wcancel', 'wmeet', 'wmats'):
        return ('/v1/writs/%s/%s' % (qi(wid), v)
                if wid else None)
    return None


def process_writs(appdata, root=None, *, sources=None):
    """POST staged crafting-writ ops (roster publish + request
    lifecycle) to the backend. api_state.writ_results[rid] feeds
    GoblinMindDB.writResults for queue clearing — identical
    idempotent-replay contract to process_orders."""
    cfg = _backend_cfg()
    if not cfg.get('url'):
        return
    st = _load_api_state()
    done = st.setdefault('writ_results', {})
    dirty = False
    for text in _sv_texts(appdata, root, sources):
        for rid, hexbody in WRIT_RE.findall(text):
            if rid in done:
                continue
            try:
                body = json.loads(
                    bytes.fromhex(hexbody).decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                done[rid] = {'ok': False, 'err': 'decode',
                             't': int(time.time())}
                dirty = True
                continue
            if body.get('rly'):
                continue
            path = _writ_route(body)
            if not path:
                done[rid] = {'ok': False, 'err': 'verb',
                             't': int(time.time())}
                dirty = True
                continue
            body['op'] = rid
            try:
                code, r = _backend_op(cfg, path, body)
            except Exception as e:
                LOG.warning('writ op %s transport failed: %s',
                            rid, e)
                continue
            res = {'ok': 200 <= code < 300, 'code': code,
                   't': int(time.time())}
            for k in ('error', 'writ', 'state', 'offers'):
                if r.get(k) is not None:
                    res[k] = r[k]
            done[rid] = res
            dirty = True
            LOG.info('writ op %s (%s) -> %d', rid,
                     body.get('v'), code)
    if dirty:
        keys = sorted(done, key=lambda k: done[k].get('t') or 0)
        while len(done) > 128:
            done.pop(keys.pop(0), None)
        _save_api_state(st)
    return dirty


# mesh-relayed ops stage in GoblinMindSettings.relayOut as
# 'rel-<ts>-<n>|<hex(json {from, b, op, uuid, rtoken, v, ...})>' —
# a tunneled peer whispers its envelope to a client that CAN reach
# this backend; we forward it and report via relayResults. The body
# carries the AUTHOR's uuid+rtoken — we never send our bearer.
RELAY_RE = re.compile(r'"(rel-[^"|]+)\|([0-9a-fA-F]+)"')


def process_relay(appdata, root=None, *, sources=None):
    """The watcher half of the mesh NAT tunnel. Tunneled installs
    can't reach this tracker at all — ops arrive by addon whisper
    and stage here; we POST them unauthenticated (body creds) and
    the results flow back over whispers from the addon's
    relayResults scan. register envelopes get our guild key so a
    member vouches the new peer through the secret gate."""
    cfg = _backend_cfg()
    if not cfg.get('url'):
        return
    st = _load_api_state()
    done = st.setdefault('relay_results', {})
    dirty = False
    for text in _sv_texts(appdata, root, sources):
        for rid, hexbody in RELAY_RE.findall(text):
            if rid in done:
                continue
            try:
                env = json.loads(
                    bytes.fromhex(hexbody).decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                done[rid] = {'ok': False, 'err': 'decode',
                             't': int(time.time())}
                dirty = True
                continue
            res = {'from': env.get('from'), 'b': env.get('b'),
                   'arid': env.get('op'), 't': int(time.time())}
            try:
                if env.get('v') == 'register':
                    body = {'name': env.get('name'),
                            'uuid': env.get('uuid'),
                            'relay': True}
                    if cfg.get('key'):
                        body['key'] = cfg['key']
                    code, r = _backend_op(
                        cfg, '/v1/register', body, auth=False)
                    for k in ('uuid', 'relay_token', 'install_id'):
                        if r.get(k) is not None:
                            res[k] = r[k]
                else:
                    # writ verbs tunnel too — envelopes carry the
                    # same {v,b,wid} body shape, just writ routes
                    path = _ord_route(env) or _writ_route(env)
                    if not path:
                        done[rid] = dict(res, ok=False, err='verb')
                        dirty = True
                        continue
                    code, r = _backend_op(cfg, path, env, auth=False)
                res['ok'] = 200 <= code < 300
                res['code'] = code
                for k in ('error', 'remaining', 'order', 'commit'):
                    if r.get(k) is not None:
                        res[k] = r[k]
            except Exception as e:
                LOG.warning('relay %s transport failed: %s', rid, e)
                continue
            done[rid] = res
            dirty = True
            LOG.info('relay %s (%s@%s for %s) -> %s', rid,
                     env.get('v'), env.get('b'), env.get('from'),
                     res.get('code'))
    if dirty:
        keys = sorted(done, key=lambda k: done[k].get('t') or 0)
        while len(done) > 128:
            done.pop(keys.pop(0), None)
        _save_api_state(st)
    return dirty


def _relay_results_emit():
    return _load_api_state().get('relay_results') or {}


def _patch_boards_emit(out_paths):
    """Volatile-keys-only emit: splices boards/orderResults/
    relayResults/backend/generated into the LAST full emit instead
    of re-running the ~5min book merge. A writ op confirm then
    lands in seconds, not behind a merge (the 'pend:post stuck
    ~6min' bug). Returns True when every output spliced — False
    means the file isn't in our emitted shape and a real emit has
    to run instead (first run, hand-edited file, TSM-feed output)."""
    updates = {
        'boards': api_boards(),
        'rosters': api_rosters(),
        'writs': api_writs(),
        'writResults': _writ_results_emit(),
        'orderResults': _order_results_emit(),
        'relayResults': _relay_results_emit(),
        'backend': _backend_emit(),
        'generated': int(time.time()),
    }
    ok = True
    for out in out_paths:
        try:
            original = os.stat(out)
            with open(out, encoding='utf-8') as fh:
                text = fh.read()
        except OSError:
            ok = False
            continue
        patched = _db_splice(text, updates)
        if patched is None:
            LOG.info('boards patch skipped — %s not in emitted shape',
                     out)
            ok = False
            continue
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out),
                                   suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8',
                       newline='\n') as fh:
            fh.write(patched)
        with _DB_PUBLISH_LOCK:
            try:
                current = os.stat(out)
            except OSError:
                current = None
            if (current is not None and os.path.samestat(original, current)
                    and original.st_mtime_ns == current.st_mtime_ns):
                _atomic_replace(tmp, out)
                LOG.info('boards patch emit -> %s', out)
                continue
        os.unlink(tmp)
        LOG.info('boards patch skipped — %s changed under us', out)
    return ok


def process_board_reqs(appdata, root=None, *, sources=None):
    """In-game board join/leave — edits feeds.json's backend.boards
    list in ts order. Consumed rids live in api_state.board_reqs."""
    reqs = []
    for text in _sv_texts(appdata, root, sources):
        for rid, ts, hexbody in BOARD_REQ_RE.findall(text):
            try:
                payload = bytes.fromhex(hexbody).decode('utf-8')
            except ValueError:
                continue
            name, _, on = payload.partition('\n')
            reqs.append((int(ts), rid, name.strip(), on.strip()))
    if not reqs:
        return
    st = _load_api_state()
    done = st.setdefault('board_reqs', {})
    feeds = None
    for ts, rid, name, on in sorted(reqs):
        if rid in done or not name:
            continue
        if feeds is None:
            feeds = load_feeds()
        boards = feeds.setdefault('backend', {}).setdefault(
            'boards', [])
        if on == '1':
            if name not in boards:
                boards.append(name)
        else:
            boards[:] = [b for b in boards if b != name]
        done[rid] = ts
        LOG.info('board %s: %s', 'join' if on == '1' else 'leave',
                 name)
    if feeds is not None:
        save_feeds(feeds)
        _save_api_state(st)


def process_board_refresh(appdata, root=None, *, sources=None):
    """Consume staged 'br-' refresh requests — the addon's solo
    REFRESH path (no mesh peer answered a broadcast Q). A new rid
    means a ReloadUI already flushed the request to disk and a
    second one is ~20s out; the caller forces a boards pull + patch
    emit this same pass so that reload sees fresh board data."""
    st = _load_api_state()
    seen = st.setdefault('board_refresh', {})
    new = []
    for text in _sv_texts(appdata, root, sources):
        for rid, _ in BOARD_REFRESH_RE.findall(text):
            if rid not in seen:
                new.append(rid)
    if not new:
        return False
    for rid in new:
        seen[rid] = int(time.time())
        LOG.info('board refresh requested: %s — pulling now', rid)
    # cap the dedup map — requests are one-shots, don't let it grow
    if len(seen) > 200:
        for rid in sorted(seen, key=seen.get)[:-100]:
            del seen[rid]
    _save_api_state(st)
    return True


def process_audit(appdata, root=None, *, sources=None):
    """Consume staged 'aud-' audit reports — /goblin audit's invariant
    checks ride the SV flush; each new rid's decoded lines land in
    brain.log once (warn/FAIL at WARNING, the rest at INFO). Dedup
    watermark lives in api_state.audit_seen, capped like
    board_refresh."""
    st = _load_api_state()
    seen = st.setdefault('audit_seen', {})
    new = []
    for text in _sv_texts(appdata, root, sources):
        for rid, hexbody in AUDIT_RE.findall(text):
            if rid in seen:
                continue
            try:
                payload = bytes.fromhex(hexbody).decode('utf-8')
            except ValueError:
                continue
            new.append((rid, payload))
    if not new:
        return
    for rid, payload in new:
        seen[rid] = int(time.time())
        for line in payload.splitlines():
            (LOG.warning if ('[warn]' in line or '[FAIL]' in line)
             else LOG.info)('audit %s: %s', rid, line)
    if len(seen) > 200:
        for rid in sorted(seen, key=seen.get)[:-100]:
            del seen[rid]
    _save_api_state(st)


# consumer registries — the poll loop runs these instead of parallel
# per-consumer if-blocks. OPS_CONSUMERS are the latency-critical path
# (every iteration; a truthy return accelerates the boards pull+emit);
# SV_CONSUMERS are fire-and-forget staged requests consumed on the SV
# mtime tick before the emit that follows. process_bugs stays out —
# its return value gates the tsm re-emit.
OPS_CONSUMERS = (process_orders, process_writs, process_relay,
                 process_board_refresh)
SV_CONSUMERS = (process_backend_reqs, process_api_reqs,
                process_board_reqs, process_audit)


def _order_results_emit():
    return (_load_api_state().get('order_results') or {})


def _writ_results_emit():
    return (_load_api_state().get('writ_results') or {})


def _api_emit():
    """Emitted 'api' block: whether feeds.json carries credentials,
    the staged-request watermark (ack), and last-poll health so a
    typo'd secret shows as an error in game, not 'configured'."""
    st = _load_api_state()
    cfg = _api_cfg()
    out = {'configured': bool(cfg.get('client_id'))}
    if st.get('api_req_at'):
        out['ack'] = st['api_req_at']
    last = st.get('api_last')
    if last:
        out['ok'] = last.get('ok')
        if last.get('err'):
            out['error'] = last['err']
    return out


def _brain_emit():
    """Where the companion app lives — the onboarding wizard shows
    the absolute path in a copyable box (the addon can't resolve its
    own install dir, but the watcher knows exactly where it sits)."""
    d = os.path.dirname(os.path.abspath(__file__))
    return {'dir': d, 'bat': os.path.join(d, 'goblin_brain.py')}


def _heal_hist_emit():
    """{t, iids} the addon should drop from GoblinMindHistory once.
    Sourced from brain/heal_hist.json next to this script, written by
    the purge scripts after a data-model fix. Emitted for 10 days
    (GoblinMindHistory's own retention is 8 — stale points would have
    self-pruned by then anyway)."""
    try:
        with open(os.path.join(os.path.dirname(
                os.path.abspath(__file__)),
                'heal_hist.json'), encoding='utf-8') as fh:
            h = json.load(fh)
    except (OSError, ValueError):
        return None
    t = int(h.get('t') or 0)
    if not t or time.time() - t > 10 * 86400:
        return None
    iids = [int(i) for i in (h.get('iids') or [])
            if str(i).isdigit()]
    return {'t': t, 'iids': iids} if iids else None


def _lan_ip():
    """Primary LAN address — duplicate of install.py's helper; the
    watcher needs it to build the host's share URL for the emit."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))  # no traffic is sent
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def _backend_emit():
    """The emitted 'backend' block: health records + config state so
    the addon knows whether onboarding should prompt, plus the
    newest staged-request timestamp it has consumed (ack), the most
    recent failure string (lastError — 'connected, 0 peers' must be
    distinguishable from 'can't reach the host'), and — only when
    this machine IS the server — the share invite for friends."""
    st = _load_api_state()
    out = dict(st.get('backend') or {})
    cfg = _backend_cfg()
    if cfg.get('url'):
        out['url'] = cfg['url']
        out['name'] = cfg.get('name') or 'goblinmind'
        out['boards'] = cfg.get('boards') or []
    # the public half of install identity — emitted even with no
    # backend configured so the same uuid anchors in-game writs.
    # Safe to emit: the bearer token stays in api_state.
    out['install'] = st.get('install_uuid') or _install_uuid()
    # the numeric half lets the addon rebuild server row ids
    # (orders are 'install:op') — mesh posts become claimable live
    out['installID'] = st.get('backend_install_id')
    if st.get('backend_req_at'):
        out['ack'] = st['backend_req_at']
    # newest failed direction wins — its err string rides the record
    fails = [r for r in (out.get('up'), out.get('pull'))
             if isinstance(r, dict) and r.get('ok') is False]
    if fails:
        newest = max(fails, key=lambda r: r.get('t') or 0)
        out['lastError'] = newest.get('err') or 'unreachable'
    # the invite carries the install secret — emit it ONLY on the
    # loopback host where the secret file already sits locally
    secret = _local_server_secret(cfg)
    if secret:
        ip = _lan_ip()
        port = urllib.parse.urlparse(
            cfg.get('url') or '').port or 8765
        if ip:
            out['invite'] = {'url': 'http://%s:%d' % (ip, port),
                             'key': secret}
    return out


def cmd_bugs(appdata, outs, realm=None):
    """One-shot: file staged reports, then emit so filedBugs reaches
    the addon on its next load."""
    n = process_bugs(appdata)
    LOG.info('bug pass: %d filed', len(n))
    for out in outs:
        cmd_emit(appdata, out, realm)


HEARTBEAT = 300  # verbose "still alive" line every 5 min
SV_EMIT_FLOOR = 300
EMIT_PERIOD = 3600  # book-mode cadence floor — a quiet install (no
                    # TSM pushes, no SV flush) still re-merges hourly
                    # so the DB's generated stamp stays honest


_WATCH_LOCK_FH = None


def _runs_watcher_script(argv):
    for arg in argv[1:]:
        if arg in ('-c', '-m', '-'):
            return False
        if arg.lower().endswith('.py'):
            return os.path.basename(arg).lower() == 'goblin_brain.py'
    return False


def _live_watcher(pid):
    if pid <= 0:
        return False
    try:
        if os.name == 'nt':
            query = (
                '[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
                f'Get-CimInstance Win32_Process -Filter "ProcessId={pid}" | '
                'Select-Object Name,CommandLine | ConvertTo-Json -Compress')
            result = subprocess.run(
                ['powershell.exe', '-NoProfile', '-NonInteractive',
                 '-Command', query], capture_output=True, check=True,
                encoding='utf-8', timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if not result.stdout.strip():
                return False
            proc = json.loads(result.stdout)
            name, cmd = proc['Name'], proc['CommandLine']
            argv = shlex.split(cmd, posix=False) if cmd else []
            argv = [arg.strip('"') for arg in argv]
        elif os.path.isdir('/proc'):
            with open(f'/proc/{pid}/cmdline', 'rb') as fh:
                argv = [os.fsdecode(arg) for arg in fh.read().split(b'\0') if arg]
            if not _runs_watcher_script(argv):
                return False
            name = os.readlink(f'/proc/{pid}/exe')
        else:
            result = subprocess.run(
                ['ps', '-p', str(pid), '-o', 'comm=', '-o', 'args='],
                capture_output=True, text=True, timeout=5)
            if result.returncode == 1 and not result.stdout:
                return False
            result.check_returncode()
            name, cmd = result.stdout.strip().split(maxsplit=1)
            argv = shlex.split(cmd)
    except (FileNotFoundError, ProcessLookupError):
        return os.name == 'nt'
    except (OSError, subprocess.SubprocessError, ValueError):
        LOG.warning('could not verify watcher PID %s', pid, exc_info=True)
        return True
    if not re.fullmatch(r'pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?',
                        os.path.basename(name), re.IGNORECASE):
        return False
    return not argv or _runs_watcher_script(argv)  # command line may be hidden


def _watch_single_instance():
    """Only one watcher per brain dir — a second goblin_brain.py
    double-click (the onboarding app page says to!) while a watcher
    already runs would race emits and double-hit the backend rate
    limit. Byte-locks a stable guard while replacing stale watcher.lock; a
    self-restart's child retries briefly while the parent exits."""
    global _WATCH_LOCK_FH
    # crash-restart re-enters cmd_watch inside the same process — we
    # already own the lock; re-locking would block 15s then sys.exit,
    # killing the very restart it's meant to protect (that's what
    # silently killed the 12:48 restart — the emit-race crash loop)
    if _WATCH_LOCK_FH:
        return
    d = os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(d, 'watcher.lock')
    deadline = time.time() + 15  # self-restart: parent lets go on exit
    while True:
        fh = open(p + '.guard', 'a+b')
        try:
            fh.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with open(p, encoding='ascii') as pid_file:
                    pid = int(pid_file.read())
            except FileNotFoundError:
                pid = None
            except ValueError:
                pid = 0
            if pid is not None:
                if _live_watcher(pid):
                    raise BlockingIOError
                os.unlink(p)
                LOG.info('removed stale watcher lock %s (PID %s)', p, pid)
            with open(p, 'x', encoding='ascii') as pid_file:
                pid_file.write(str(os.getpid()))
        except OSError:
            fh.close()
            if time.time() < deadline:
                time.sleep(1)
                continue
            LOG.warning('another watcher already holds %s — exiting', p)
            print('another watcher already holds', p, '— exiting')
            sys.exit(0)
        _WATCH_LOCK_FH = fh
        return


RELEASE_CHECK_INTERVAL = 6 * 60 * 60
RELEASE_CHECK_TIMEOUT = 5


def _latest_release_version():
    req = urllib.request.Request(
        'https://api.github.com/repos/ZhigZhog/GoblinMind/releases/latest',
        headers={'Accept': 'application/vnd.github+json',
                 'User-Agent': 'GoblinMind'})
    try:
        with urllib.request.urlopen(req, timeout=RELEASE_CHECK_TIMEOUT) as response:
            release = json.loads(response.read(256 * 1024))
    except Exception as e:
        LOG.debug('release check failed: %s', e)
        return None
    if (not isinstance(release, dict)
            or release.get('draft') is not False
            or release.get('prerelease') is not False):
        return None
    tag = release.get('tag_name')
    match = isinstance(tag, str) and re.fullmatch(
        r'v?([0-9]{1,9})\.([0-9]{1,9})(?:\.([0-9]{1,9}))?(?:-Gallywix)?',
        tag, re.IGNORECASE)
    if match:
        return '.'.join(str(int(part or '0')) for part in match.groups())
    return None


class _ReleaseCheck:
    def __init__(self):
        self.version = None
        self._busy = False
        self._next_check = None

    def poll(self):
        now = time.monotonic()
        if self._busy or (self._next_check is not None and now < self._next_check):
            return
        self._busy = True
        self._next_check = now + RELEASE_CHECK_INTERVAL
        try:
            threading.Thread(target=self._refresh, daemon=True,
                             name='release-check').start()
        except RuntimeError:
            self.version = None
            self._busy = False
            LOG.debug('could not start release check', exc_info=True)

    def _refresh(self):
        try:
            self.version = _latest_release_version()
        finally:
            self._busy = False


def cmd_watch(appdata, outs, interval=5, settle=APPDATA_SETTLE_SECONDS, feed='tsm',
              root=None, feedname=None, realm=None):
    """Poll AppData mtime; emit after the file goes quiet. The TSM
    desktop app rewrites chunks non-atomically, so a fresh mtime is
    only trusted once it stops moving for `settle` seconds. Book mode
    emits on BOTH settled AppData (TSM backend refresh merges in) and
    SavedVariables flushes (our own scans/ledger)."""
    _watch_single_instance()
    last_mtime = 0
    quiet_since = None
    last_beat = time.time()
    last_emit = time.time()  # the startup settle always emits once;
                             # the floor clock starts there
    # emits are heavy (~11s CPU + a 2.7MB write) and Data.lua is only
    # consumed at the next /reload — run the whole watcher at idle
    # priority so emit bursts never preempt the game, and floor
    # sv-flush emits at 5 min (autosaves tick ~90s while playing)
    try:
        import ctypes
        BELOW_NORMAL = 0x00004000
        ctypes.windll.kernel32.SetPriorityClass(
            ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
        LOG.info('watcher priority: below-normal')
    except Exception:
        pass
    sv_mtimes = {}
    sv_pending = False
    last_sv_emit = 0.0
    last_sv_sig = None
    # self-restart on deploy: a copied-over goblin_brain.py never
    # reloads in a live process — a stale watcher once kept emitting
    # with the pre-fix code for a whole day. Re-exec same argv.
    own_mtime = os.path.getmtime(os.path.abspath(__file__))
    api_cfg_raw = _api_cfg() if feed == 'book' else {}
    api_poll_secs = float(api_cfg_raw.get('poll_minutes', 30)) * 60
    last_api_poll = time.time()  # first poll after one full interval
    api_last_cid = api_cfg_raw.get('client_id')  # change → immediate poll
    backend_cfg_raw = _backend_cfg() if feed == 'book' else {}
    backend_poll_secs = float(
        backend_cfg_raw.get('poll_minutes', 15)) * 60
    last_backend_poll = time.time()
    last_boards_poll = time.time()  # first pull after one interval
    last_boards_emit = 0.0          # board-change emit floor (5m)
    LOG.info('watching %s', appdata)
    LOG.info('outputs: %s', ' ; '.join(outs))
    LOG.info('poll=%ss settle=%ss', interval, settle)
    if api_cfg_raw:
        LOG.info('api feed: realm=%s houses=%s poll=%dm',
                 _api_realm_names(api_cfg_raw),
                 list(api_house_map(api_cfg_raw)), api_poll_secs / 60)

    # cmd_book runs on a daemon thread — a ~5min merge must not
    # freeze the poll loop (order ops, board pulls, bug reports all
    # ride it). One emit at a time; triggers during a run coalesce
    # into a single catch-up. The thread never writes api_state —
    # its saves queue into _DEFERRED_API for the loop to merge.
    emit_state = {'busy': False, 'again': False}
    release = _ReleaseCheck() if feed == 'book' else None
    last_emit_version = None

    def emit_book(why, *, changed_only=False):
        nonlocal last_emit, last_emit_version
        if emit_state['busy']:
            emit_state['again'] = True
            return
        # Pulls and staged operations can block long enough for another
        # flush. Preserve the newer scan for this emit, but only reread a
        # file if it changed since we took the poll's snapshot.
        for path in book_paths:
            stamp = _sv_stamp(path)
            if stamp == stamps[path]:
                continue
            stamps[path] = stamp
            source = (next(_sv_sources((path,)), None)
                      if stamp is not None else None)
            if source is None:
                sources.pop(path, None)
            else:
                sources[path] = source
        book_sources = tuple(sources[p] for p in book_paths if p in sources)
        if changed_only:
            sv_sig = {source.path: source.digest for source in book_sources}
            if sv_sig == last_sv_sig:
                return
        # an emit is ~5min of merge work — if the file changed since
        # this process started, restart FIRST instead of spending it
        # on stale code (the new process re-fires the emit anyway)
        try:
            if os.path.getmtime(os.path.abspath(__file__)) != own_mtime:
                LOG.info('goblin_brain.py changed on disk — restarting')
                subprocess.Popen([sys.executable] + sys.argv,
                                 cwd=os.getcwd())
                os._exit(0)
        except OSError:
            pass
        emit_state['busy'] = True
        last_emit = time.time()
        latest_version = last_emit_version = release.version

        def _run():
            nonlocal last_sv_emit, last_sv_sig
            _EMIT_LOCAL.defer = True
            try:
                t0 = time.time()
                sv_sig = cmd_book(appdata, outs, root, feedname, realm,
                                  sources=book_sources,
                                  latest_version=latest_version)
                LOG.debug('  book emit (%s) done in %.1fs', why,
                          time.time() - t0)
                if sv_sig is not None:
                    last_sv_sig = sv_sig
                last_sv_emit = time.time()
            except Exception:  # never die on a mid-write file
                LOG.exception('book emit failed')
            finally:
                emit_state['busy'] = False
        threading.Thread(target=_run, daemon=True,
                         name='book-emit').start()

    def drain_deferred():
        """Apply api_state writes the emit thread queued — the loop
        stays the single writer, so a mid-merge emit can't clobber
        order_results/boards. The len-slice keeps entries appended
        while this runs for the next pass."""
        if not _DEFERRED_API:
            return
        pending = _DEFERRED_API[:]
        del _DEFERRED_API[:len(pending)]
        st = _load_api_state()
        for kv in pending:
            st.update(kv)
        _save_api_state(st)

    while True:
        if release is not None:
            release.poll()
        try:
            st = os.stat(appdata)
            mtime, size = st.st_mtime, st.st_size
        except OSError as e:
            mtime, size = 0, -1
            LOG.debug('stat failed: %s', e)
        now = time.time()
        drain_deferred()
        account_paths = sv_paths(appdata, root)
        book_paths = (_book_sv_paths(appdata, root, account_paths)
                      if feed == 'book' else ())
        if book_paths and book_paths is not account_paths:
            # An explicit SV path can also be in the account glob.
            explicit = book_paths[0]
            key = os.path.normcase(os.path.abspath(explicit))
            book_paths = [next((p for p in account_paths
                                if os.path.normcase(os.path.abspath(p)) == key),
                               explicit)]
        # Sample mtimes before reading: a flush after this snapshot
        # must still be visible on the next poll.
        paths = dict.fromkeys((*account_paths, *book_paths))
        stamps = {path: _sv_stamp(path) for path in paths}
        poll_mtimes = {p: stamps[p][0] for p in account_paths
                       if stamps[p] is not None}
        sources = {source.path: source for source in _sv_sources(paths)}
        account_sources = tuple(sources[p] for p in account_paths if p in sources)
        if not emit_state['busy'] and emit_state['again']:
            emit_state['again'] = False
            emit_book('queued')
        # order ops are the latency-critical path — scan every poll,
        # not just on an observed mtime change, so a queued op never
        # waits behind an emit trigger or a missed stat. The scan is
        # a regex over the SV file — milliseconds, cheap to always run.
        ops_dirty = False
        for consume in OPS_CONSUMERS:
            if consume(appdata, root, sources=account_sources):
                # ops just hit the server — pull the board this same
                # pass (the 2-min cadence is for quiet stretches) and
                # let its emit ignore the 5-min floor, so a /reload
                # right after shows the row confirmed, not pending.
                # Relay envelopes and solo REFRESHs take the same
                # fast confirm path.
                ops_dirty = True
                last_boards_poll = 0
                last_boards_emit = 0
        if mtime != last_mtime:
            LOG.info('AppData touched (mtime=%s size=%s) — settling',
                     time.strftime('%H:%M:%S', time.localtime(mtime))
                     if mtime else '-', size)
            last_mtime = mtime
            quiet_since = now
        elif quiet_since and now - quiet_since >= settle:
            quiet_since = None
            LOG.info('AppData settled — emitting')
            if feed == 'book':
                # a settled AppData means the TSM app pushed fresh
                # realm data — cmd_book folds it into the merge
                emit_book('appdata')
            else:
                for out in outs:
                    t0 = time.time()
                    try:
                        cmd_emit(appdata, out, realm)
                        LOG.debug('  %s done in %.1fs', out,
                                  time.time() - t0)
                    except Exception:  # never die on a mid-write file
                        LOG.exception('emit %s failed', out)
        # staged bug reports ride the SavedVariables file — it only
        # flushes on /reload or logout, so check its mtime each poll
        for sv, m in poll_mtimes.items():
            if sv in sources and sv_mtimes.get(sv) != m:
                sv_mtimes[sv] = m
                if feed == 'book':
                    sv_pending = True
                try:
                    # staged backend-onboarding requests ride the same
                    # file — consume before emitting so this emit's
                    # backend block already shows configured
                    for consume in SV_CONSUMERS:
                        consume(appdata, root, sources=account_sources)
                    # order ops moved to the every-iteration scan
                    # above — the SV mtime path is for the heavier
                    # consumers (bug reports, board reqs, emits)
                    newly = process_bugs(appdata, root, sources=account_sources)
                    if feed != 'book' and newly:
                        LOG.info('re-emitting with filedBugs')
                        for out in outs:
                            try:
                                cmd_emit(appdata, out, realm)
                            except Exception:
                                LOG.exception('emit %s failed', out)
                except Exception:
                    LOG.exception('bug pass failed')
        # Recheck deferred flushes once the worker is idle and the floor
        # has passed. Autosaves with the same bytes need no merge.
        if sv_pending and not emit_state['busy'] and \
                now - last_sv_emit >= SV_EMIT_FLOOR:
            sv_pending = False
            emit_book('sv flush', changed_only=True)
        # api poll: pull the connected-realm dump on its own cadence,
        # then re-emit so the merge picks the fresh book up
        if feed == 'book':
            # cfg re-read each cycle — a staged in-game api request
            # must take effect without a watcher restart, and fresh
            # credentials should be validated now, not in 30 min
            api_cfg_raw = _api_cfg()
            if api_cfg_raw.get('client_id') != api_last_cid:
                api_last_cid = api_cfg_raw.get('client_id')
                last_api_poll = 0
        if feed == 'book' and api_cfg_raw.get('client_id') and \
                now - last_api_poll >= api_poll_secs:
            api_poll_secs = float(
                api_cfg_raw.get('poll_minutes', 30)) * 60
            last_api_poll = now
            try:
                api_poll(api_cfg_raw)
                st = _load_api_state()
                missing = st.get('realm_missing') or []
                st['api_last'] = {
                    't': int(now),
                    'ok': not missing,
                    'err': ('realms not in Blizzard index: '
                            + ', '.join(missing)) if missing else None}
                _save_api_state(st)
                emit_book('api poll')
            except Exception as e:  # network hiccups must not kill the loop
                st = _load_api_state()
                st['api_last'] = {'t': int(now), 'ok': False,
                                  'err': str(e)}
                _save_api_state(st)
                LOG.exception('api poll failed')
        # backend pull: our crowdsourced merged book on its own
        # cadence — cfg re-read each cycle so an in-game onboarding
        # request activating feeds.json needs no watcher restart
        if feed == 'book':
            backend_cfg_raw = _backend_cfg()
            backend_poll_secs = float(
                backend_cfg_raw.get('poll_minutes', 15)) * 60
            if backend_cfg_raw.get('url') and \
                    now - last_backend_poll >= backend_poll_secs:
                last_backend_poll = now
                try:
                    backend_pull(backend_cfg_raw)
                    emit_book('backend pull')
                except Exception:
                    LOG.exception('backend pull failed')
            # writ boards pull on their own (faster) cadence — the
            # result folds into the next emit's GoblinMindDB.boards
            boards_secs = float(
                backend_cfg_raw.get('boards_poll_minutes', 2)) * 60
            if backend_cfg_raw.get('boards') and \
                    now - last_boards_poll >= boards_secs:
                last_boards_poll = now
                try:
                    before = _boards_snapshot()
                    boards_pull(backend_cfg_raw)
                    # a changed board is news — don't leave it sitting
                    # in api_state until the next cadence emit. Floor
                    # keeps a busy board from thrashing the 5-min
                    # book merge; unchanged pulls cost nothing.
                    # ops_dirty flushes result acks even when the
                    # board didn't move (a rejected op is still news)
                    changed = _boards_snapshot() != before
                    if changed or ops_dirty:
                        # board news is a cheap splice of the volatile
                        # keys — no merge, no floor. The full emit only
                        # runs when the file isn't in our shape.
                        if _patch_boards_emit(outs):
                            last_boards_emit = now
                        elif now - last_boards_emit >= 300:
                            last_boards_emit = now
                            emit_book('boards changed' if changed
                                      else 'order results')
                except Exception:
                    LOG.exception('boards pull failed')
        # cadence floor: book mode re-merges at least once an hour —
        # keeps `generated` moving through quiet stretches so the
        # addon's staleness flag means what it says
        if feed == 'book' and now - last_emit >= EMIT_PERIOD:
            LOG.info('periodic emit — last emit %dm ago',
                     int((now - last_emit) / 60))
            emit_book('periodic')
        if release is not None and not emit_state['busy'] and \
                release.version != last_emit_version:
            emit_book('release changed')
        if now - last_beat >= HEARTBEAT:
            last_beat = now
            LOG.debug('heartbeat — watching, last mtime=%s',
                      time.strftime('%H:%M:%S', time.localtime(last_mtime))
                      if last_mtime else 'none yet')
        try:
            # busy-guard: os._exit kills the daemon thread mid-merge
            # — a cut-short emit can leave Data.lua half-written
            if not emit_state['busy'] and \
                    os.path.getmtime(
                        os.path.abspath(__file__)) != own_mtime:
                LOG.info('goblin_brain.py changed on disk — restarting')
                subprocess.Popen([sys.executable] + sys.argv,
                                 cwd=os.getcwd())
                os._exit(0)
        except OSError:
            pass
        time.sleep(interval)


def _install_register():
    """Explicit opt-in autostart — `goblin_brain.py register` runs the
    installer. Was implicit on the first bare run: silent Startup-
    folder persistence is exactly the kind of thing addon moderation
    squints at, so registration is now a verb, not a side effect."""
    here = os.path.dirname(os.path.abspath(__file__))
    install = os.path.join(here, 'install.py')
    if os.name != 'nt':
        print('autostart registration is Windows-only — run the '
              'watcher by hand here')
        return
    if not os.path.exists(install):
        print('install.py not found next to goblin_brain.py')
        return
    rc = subprocess.call([sys.executable, install, '--register'])
    if rc:
        print('registration failed — the watcher still runs, it '
              'just will not start with Windows')


def _autostart_registered():
    """Run-key value present, or a legacy Startup .bat still riding —
    either one means the watcher already starts with Windows."""
    if os.name != 'nt':
        return False
    rc = subprocess.call(
        ['reg', 'query',
         r'HKCU\Software\Microsoft\Windows\CurrentVersion\Run',
         '/v', 'GoblinMind Brain'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if rc == 0:
        return True
    startup = os.path.join(
        os.environ.get('APPDATA', ''), 'Microsoft', 'Windows',
        'Start Menu', 'Programs', 'Startup',
        'goblinmind-brain-watch.bat')
    return os.path.exists(startup)


def _bare_watch_args():
    """Bare `goblin_brain.py` run = the launcher role the deleted
    goblin-watch.bat played (CurseForge moderation bans .bat files in
    uploads, 2026-11): dual-mode — inside a WoW install `watch self`,
    in the dev tree `watch forever` (self needs the AddOns layout).
    Autostart is opt-in (`register` command) — a first run never
    registers anything."""
    here = os.path.dirname(os.path.abspath(__file__))
    if re.search(r'[\\/]Interface[\\/]AddOns[\\/]', here, re.I):
        if not _autostart_registered():
            print('watcher is not registered to autostart — run '
                  '`goblin_brain.py register` once to start it with '
                  'Windows (nothing else changes)')
        print('starting watcher — watch self (leave running; close '
              'window to stop)')
        return ['watch', 'self', '-v', '--feed', 'book']
    print('dev tree — self needs a WoW install; starting watcher '
          'with the forever feed')
    return ['watch', 'forever', '-v', '--feed', 'book']


# ============ CLI command registry ============
# `goblin_brain.py <cmd>` — same registry shape as the server's
# ROUTES: each entry is the handler, declared sets carry the arg
# contract (FEED_CMDS need appdata, OUT_CMDS need out paths) so
# main() holds one dispatch, not a per-command if-chain. Handlers
# take (a, feed); feed = resolve_feed() tuple, None for feeds/api.


def _api_realms(cfg):
    # resolve configured scope names to connected-realm IDs
    # (the §2 verification probe)
    realm_map = api_resolve_realms(cfg)
    for scope, crid in realm_map.items():
        LOG.info('%s -> connected-realm %d', scope, crid)
    if not realm_map:
        LOG.info('no realms resolved — check namespace/realm '
                 'names in the api block')


def _api_realm_index(cfg):
    # discovery: dump every realm + its connected-realm ID under
    # the configured namespace — find Forever's real API name
    idx = _api_get(cfg, '/data/wow/realm/index',
                   {'namespace': cfg.get('namespace', 'dynamic-us'),
                    'locale': 'en_US'})
    realms = idx.get('realms', [])
    LOG.info('%d realms under namespace %s',
             len(realms), cfg.get('namespace'))
    for r in sorted(realms, key=lambda r: str(r.get('name') or '')):
        href = str((r.get('connected_realm') or {}).get('href') or '')
        m = re.search(r'/connected-realm/(\d+)', href)
        LOG.info('  %-28s slug=%-28s cr=%s',
                 r.get('name'), r.get('slug'),
                 m.group(1) if m else '?')


def _api_poll_dump(cfg):
    # one-shot: pull the Blizzard AH snapshot into API_BOOK_PATH
    books = api_poll(cfg)
    for scope, b in books.items():
        LOG.info('%s: %d items, %d lots @ %s', scope,
                 len(b['items']), sum(b['lots'].values()),
                 time.strftime('%H:%M:%S', time.localtime(b['t'])))
    LOG.info('snapshot -> %s', API_BOOK_PATH)


API_ACTIONS = {'realms': _api_realms, 'realm-index': _api_realm_index,
               'poll': _api_poll_dump}


def _run_feeds(a, _feed):
    feeds = load_feeds()
    if not feeds:
        LOG.info('no feeds configured — create %s', FEEDS_PATH)
    for name, f in feeds.items():
        LOG.info('%s: %s', name, f.get('name', ''))
        LOG.info('  appdata: %s', f.get('appdata'))
        LOG.info('  root:    %s', f.get('root'))
        for out in f.get('out', []):
            LOG.info('  out:     %s', out)


def _run_api(a, _feed):
    cfg = _api_cfg()
    if not cfg:
        LOG.info('no "api" block in %s — see feeds.example.json',
                 FEEDS_PATH)
        return
    fn = API_ACTIONS.get(a.appdata or 'realms')
    if not fn:
        sys.exit('api action must be one of: %s'
                 % ', '.join(sorted(API_ACTIONS)))
    fn(cfg)


def _run_watch(a, feed):
    appdata, outs, feedname, root, realm = feed
    # anything escaping the loop is a real crash — log the full
    # traceback, then come back up instead of dying silently
    while True:
        try:
            cmd_watch(appdata, outs, a.interval, a.settle,
                      feed=a.feed, root=root, feedname=feedname,
                      realm=realm)
        except KeyboardInterrupt:
            LOG.info('stopped by user')
            return
        except Exception:
            LOG.exception('watcher crashed — restarting in 10s')
            time.sleep(10)


COMMANDS = {
    'feeds': _run_feeds,
    'api': _run_api,
    'dump': lambda a, f: cmd_dump(f[0]),
    'watch': _run_watch,
    'bugs': lambda a, f: cmd_bugs(f[0], f[1], f[4]),
    'book': lambda a, f: cmd_book(f[0], f[1], f[3], f[2], f[4]),
    'emit': lambda a, f: cmd_emit(f[0], f[1][0], f[4]),
}
FEED_CMDS = {'dump', 'watch', 'bugs', 'book', 'emit'}
OUT_CMDS = {'watch', 'bugs', 'book', 'emit'}


def _run_ml_train(argv):
    # dev-machine training (brain/ml/, never shipped) — imported here
    # only, so numpy/torch never load on the watcher path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from ml import train
    except ImportError as e:
        sys.exit('ml-train needs the brain/ml/ package and numpy '
                 '(dev tree only): %s' % e)
    try:
        train.main(argv)
    except ModuleNotFoundError as exc:
        if exc.name not in ('numpy', 'torch'):
            raise
        sys.exit(f'ml-train requires {exc.name}; install it in the training environment')


def _run_ml_sweep(argv):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from ml import sweep
    except ImportError as e:
        sys.exit('ml-sweep needs the brain/ml/ package and numpy '
                 '(dev tree only): %s' % e)
    try:
        sweep.main(argv)
    except ModuleNotFoundError as exc:
        if exc.name not in ('numpy', 'torch'):
            raise
        sys.exit(f'ml-sweep requires {exc.name}; install it in the training environment')


def main():
    argv = sys.argv[1:]
    if not argv:
        argv = _bare_watch_args()
    if argv[0] == 'ml-train':
        return _run_ml_train(argv[1:])
    if argv[0] == 'ml-sweep':
        return _run_ml_sweep(argv[1:])
    if argv[0] == 'register':
        return _install_register()
    ap = argparse.ArgumentParser(
        epilog='Additional commands: ml-train, ml-sweep (see --help), '
               'register (install the autostart entry).')
    ap.add_argument('cmd', choices=sorted(COMMANDS))
    ap.add_argument('appdata', nargs='?',
                    help='feed name from feeds.json, an AppData.lua '
                         'path, or a GoblinMind.lua SV path')
    ap.add_argument('out', nargs='*')
    ap.add_argument('--interval', type=float, default=5)
    ap.add_argument('--settle', type=float, default=APPDATA_SETTLE_SECONDS)
    ap.add_argument('--feed', choices=['tsm', 'book'], default='tsm',
                    help='watch: data source — tsm AppData or the '
                         'in-house book feed')
    ap.add_argument('--verbose', '-v', action='store_true',
                    help='debug-level logging (heartbeats, skip reasons)')
    ap.add_argument('--log', metavar='PATH',
                    default=os.path.join(os.path.dirname(
                        os.path.abspath(__file__)), 'brain.log'),
                    help='log file (default: brain.log next to the script; '
                         'empty string disables)')
    a = ap.parse_args(argv)
    setup_logging(a.verbose, a.log or None)
    feed = None
    if a.cmd in FEED_CMDS:
        if not a.appdata:
            ap.error('%s needs a feed name or path' % a.cmd)
        feed = resolve_feed(a.appdata, a.out)
        if a.cmd in OUT_CMDS and not feed[1]:
            ap.error('%s needs output paths (CLI or feeds.json)'
                     % a.cmd)
    COMMANDS[a.cmd](a, feed)


if __name__ == '__main__':
    main()
