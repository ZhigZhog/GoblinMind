#!/usr/bin/env python3
"""Char-key migration sim — GetRealmName() is intermittently empty on
Forever (not just early login: it can stay empty through PLAYER_LOGOUT
teardown). CharKey()'s name-only fallback let snapshots and ledger
buckets persist under bare "Zhig" while other writes used
"Zhig-CAMWOW US1 Realm 5 PvE". The bare key then read as a DIFFERENT
character — AltTotal counted the player's own bags as an alt's, which
is what made crafting report "alt has N" for items on no alt.

Loads the REAL Core.lua + Ledger.lua + Inventory.lua in a lupa
runtime against sim/wow_stub.lua and drives realm flakiness with
_REALM ("" = unresolved).

    python brain/test_charkey.py    # exits nonzero on failure
"""
import os
import sys

from lupa import LuaRuntime

ROOT = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.normpath(os.path.join(ROOT, '..', 'addons', 'GoblinMind'))
STUB = os.path.join(ROOT, 'sim', 'wow_stub.lua')

FAILURES = []
CHECKS = [0]


def check(name, cond, detail=''):
    CHECKS[0] += 1
    print(('  ok  ' if cond else 'FAIL  ') + name +
          (f' - {detail}' if not cond else ''))
    if not cond:
        FAILURES.append(name)


def load(lua, fname):
    src = open(os.path.join(ADDON, fname), encoding='utf-8').read()
    res = lua.globals().load(src, '@' + fname)
    if isinstance(res, tuple):
        fn_l, err = res
        if fn_l is None:
            raise RuntimeError('compile failed: %s — %s' % (fname, err))
    else:
        fn_l = res
    fn_l('GoblinMind', lua.globals().GM)


def lt(lua, v):
    """table_from is shallow — convert nested dicts/lists recursively
    so addon code never indexes a Python object from Lua."""
    if isinstance(v, dict):
        return lua.table_from(
            {k: lt(lua, x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return lua.table_from([lt(lua, x) for x in v])
    return v


def realm_keys(tbl):
    """char keys in an inv/owned/byChar-style table"""
    out = []
    for k in tbl.keys():
        out.append(k)
    return sorted(out)


print('== char-key migration: phantom alt fix ==')

# ----------------------------------------------------------------
# Session A: realm resolves mid-session — the exact state from the
# live SV (bare Zhig + qualified Zhig + bare Unstable)
# ----------------------------------------------------------------
lua = LuaRuntime(unpack_returned_tuples=True)
lua.execute(open(STUB, encoding='utf-8').read())
g = lua.globals()
g._NAME = 'Zhig'
g._NOW.t = 1795289000
REALM = 'CAMWOW US1 Realm 5 PvE'
g._REALM = ''                     # GetRealmName unresolved at load
lua.execute('function GetRealmName() return _REALM end')
lua.execute('SlashCmdList = {}')

# seed the split-key SavedVariables state BEFORE addon files load,
# like a real SV: bare + qualified Zhig inv entries, bare Unstable,
# split owned, and a qualified ledger bucket with old history
sv = g.GoblinMindSettings
sv.inv = lt(lua, {
    'Zhig': {'at': 1795289044,                  # NEWER — logout write
             'bags': {4338: 2, 2841: 10},
             'bank': {3575: 35, 2775: 11}},
    'Zhig-' + REALM: {'at': 1795196600,         # older live-session write
                      'bags': {4338: 9},
                      'bank': {9999: 1}},
    'Unstable': {'at': 1795277210,
                 'bags': {6948: 1, 2589: 1},
                 'bank': {}},
})
sv.owned = lt(lua, {
    'Zhig': {'at': 1795289000, 'bids': {},
             'rows': {'4338:1:100': {'itemID': 4338, 'qty': 1,
                                     'buyout': 100, 'at': 1795289000}}},
    'Zhig-' + REALM: {'at': 1795273275, 'bids': {},
                      'rows': {'9999:1:1': {'itemID': 9999, 'qty': 1,
                                            'buyout': 1,
                                            'at': 1795273275}}},
})
g.GoblinMindLedger = lt(lua, {
    'itemStats': {},
    'byChar': {
        'Zhig-' + REALM: {
            'transactions': [{'t': 100, 'ty': 'buy', 'i': 1, 'q': 2,
                              'u': 50}],
            'gold': [{'t': 90, 'd': 500, 'src': 'init'}],
        },
        'Alt2': {                              # another bare split
            'transactions': [{'t': 80, 'ty': 'sell', 'i': 2, 'q': 1,
                              'u': 9}],
            'gold': [],
        },
    },
})

for fn in ('Core/Core.lua', 'Model/Ledger.lua', 'Model/Inventory.lua'):
    load(lua, fn)

check('files load under unresolved realm', True)

# ADDON_LOADED fires while GetRealmName is still "" — but the seeded
# qualified inv key lets RealmName() recover the realm, so the live
# bucket keys qualified from the start instead of going bare
g.fire_event('ADDON_LOADED', 'GoblinMind')
check('realm recovered from existing qualified key',
      g.GM.RealmName() == REALM)
check('ledger init under recovered qualified key',
      g.GM.Ledger._ck == 'Zhig-' + REALM)
check('live bucket uses the seeded qualified key',
      g.GoblinMindLedger.byChar['Zhig-' + REALM] is not None)

# session txns accrue under the qualified live bucket
g.GM.Ledger.Add('buy', 4338, 5, 40)
check('session txn lands in qualified bucket',
      len(g.GoblinMindLedger.byChar['Zhig-' + REALM]
          .transactions) == 2)

# reads pre-migration: IsSelfCharKey already prevents the phantom —
# Zhig-CAMWOW counts as self (name matches, realm undisprovable).
# The first AltTotal call also fires the one-shot migration — the
# recovered realm folds the seeded split keys right here
alt_2589 = g.GM.Inventory.AltTotal(2589)
alt_4338 = g.GM.Inventory.AltTotal(4338)
check('own items not counted as alt', alt_4338 == 0)
check('real alt still counted', alt_2589 == 2 or
      alt_2589 == 1, 'alt=%s' % alt_2589)

# the explicit path (Snapshot/PLAYER_LOGIN) is now a no-op — the
# opportunistic fold inside AltTotal already ran
g._REALM = REALM
g.GM.MigrateCharKeys()

ik = realm_keys(sv.inv)
check('inv keys canonicalized',
      ik == ['Unstable-' + REALM, 'Zhig-' + REALM], str(ik))
check('inv merge kept newest snapshot (bare)',
      sv.inv['Zhig-' + REALM].bags[2841] == 10)
check('inv merge dropped older snapshot data',
      sv.inv['Zhig-' + REALM].bags[4338] == 2)  # bare's 2, not qual's 9
check('alt re-keyed to current realm',
      sv.inv['Unstable-' + REALM].bags[6948] == 1)

ok_ = realm_keys(sv.owned)
check('owned keys canonicalized', ok_ == ['Zhig-' + REALM], str(ok_))

bk = realm_keys(g.GoblinMindLedger.byChar)
check('byChar keys canonicalized',
      bk == ['Alt2-' + REALM, 'Zhig-' + REALM], str(bk))
# live bucket rekeyed: this session's txn + the old qualified history
# merged in one place, facade refs preserved
tx = g.GoblinMindLedger.byChar['Zhig-' + REALM].transactions
check('live bucket rekeyed + history merged', len(tx) == 2,
      'n=%s' % len(tx))
check('merged txns time-ordered',
      tx[1].t == 100 and tx[2].i == 4338)
check('facade still points at live bucket',
      g.GM.Ledger.db.transactions[1].t == 100)
check('alt2 bucket re-keyed with history',
      g.GoblinMindLedger.byChar['Alt2-' + REALM]
      .transactions[1].ty == 'sell')

# migration is one-shot — a second call must not double-merge
g.GM.MigrateCharKeys()
check('migration idempotent',
      len(g.GoblinMindLedger.byChar['Zhig-' + REALM]
          .transactions) == 2)

# post-migration reads
check('alt total still counts only real alts',
      g.GM.Inventory.AltTotal(2589) == 1)
check('bank stored reads merged self snapshot',
      g.GM.Inventory.BankStored(3575) == 35)
check('owned rehydrated from merged newest snapshot',
      g.GM.Inventory.auctions['4338:1:100'] is not None and
      g.GM.Inventory.auctions['9999:1:1'] is None)
check('auction counts use rehydrated stock',
      g.GM.Inventory.Count(4338).auction == 1 and
      g.GM.Inventory.Count(9999).auction == 0)
check('ledger chars list for the switcher',
      'Zhig-' + REALM in realm_keys(g.GoblinMindLedger.byChar))

# realm flakes back to empty — the recovered cache keeps serving, so
# writes still land under the qualified key instead of freezing
g._REALM = ''
g.fire_event('BAG_UPDATE')
g._NOW.t = g._NOW.t + 1
g.run_due()
check('no bare inv key recreated while realm empty',
      'Zhig' not in realm_keys(sv.inv))
check('snapshot still written under recovered realm',
      sv.inv['Zhig-' + REALM].at == g._NOW.t,
      'at=%s now=%s' % (sv.inv['Zhig-' + REALM].at, g._NOW.t))

# realm back — bag snapshot lands under the qualified key
g._REALM = REALM
g.fire_event('BAG_UPDATE')
g._NOW.t = g._NOW.t + 1
g.run_due()
check('qualified snapshot written on bag update',
      sv.inv['Zhig-' + REALM] is not None)

# ----------------------------------------------------------------
# Session B: GetRealmName NEVER answers but qualified keys exist —
# RealmName() recovers the realm from the key split itself, so
# snapshots resume under the qualified key instead of freezing for
# weeks (the live-DB corruption: 17-day-old bank reads after the
# realm API went dark on Forever)
# ----------------------------------------------------------------
lua2 = LuaRuntime(unpack_returned_tuples=True)
lua2.execute(open(STUB, encoding='utf-8').read())
g2 = lua2.globals()
g2._NAME = 'Zhig'
g2._NOW.t = 1795289000
g2._REALM = ''
lua2.execute('function GetRealmName() return _REALM end')
lua2.execute('SlashCmdList = {}')
sv2 = g2.GoblinMindSettings
sv2.inv = lt(lua2, {
    'Zhig': {'at': 100, 'bags': {4338: 2}, 'bank': {}},
    # qualified is the NEWER bank snapshot — BankStored must read
    # across the bare/qualified spelling split
    'Zhig-' + REALM: {'at': 110, 'bags': {4338: 9}, 'bank': {3575: 5}},
    'Unstable': {'at': 95, 'bags': {6948: 1}, 'bank': {}},
})
for fn in ('Core/Core.lua', 'Model/Ledger.lua', 'Model/Inventory.lua'):
    load(lua2, fn)
check('realm recovered from the key split itself',
      g2.GM.RealmName() == REALM)
g2.fire_event('ADDON_LOADED', 'GoblinMind')
g2.fire_event('BAG_UPDATE')
g2._NOW.t = g2._NOW.t + 1
g2.run_due()
check('split keys folded under recovered realm',
      sorted(realm_keys(sv2.inv)) ==
      ['Unstable-' + REALM, 'Zhig-' + REALM],
      str(realm_keys(sv2.inv)))
check('snapshot wrote under recovered realm',
      sv2.inv['Zhig-' + REALM].at == g2._NOW.t,
      'at=%s now=%s' % (sv2.inv['Zhig-' + REALM].at, g2._NOW.t))
check('own items still not alt-counted',
      g2.GM.Inventory.AltTotal(4338) == 0)
check('bank reads newest self snapshot',
      g2.GM.Inventory.BankStored(3575) == 5)

# ----------------------------------------------------------------
# Session C: realm never resolves AND nothing on disk knows it —
# bare-only keys carry no realm part, so writes still freeze rather
# than poison under a bare name
# ----------------------------------------------------------------
lua3 = LuaRuntime(unpack_returned_tuples=True)
lua3.execute(open(STUB, encoding='utf-8').read())
g3 = lua3.globals()
g3._NAME = 'Zhig'
g3._NOW.t = 1795289000
g3._REALM = ''
lua3.execute('function GetRealmName() return _REALM end')
lua3.execute('SlashCmdList = {}')
sv3 = g3.GoblinMindSettings
sv3.inv = lt(lua3, {
    'Zhig': {'at': 100, 'bags': {4338: 2}, 'bank': {}},
    'Unstable': {'at': 95, 'bags': {6948: 1}, 'bank': {}},
})
for fn in ('Core/Core.lua', 'Model/Ledger.lua', 'Model/Inventory.lua'):
    load(lua3, fn)
check('truly unknown realm stays empty', g3.GM.RealmName() == '')
g3.fire_event('ADDON_LOADED', 'GoblinMind')
g3.fire_event('BAG_UPDATE')
g3._NOW.t = g3._NOW.t + 1
g3.run_due()
check('unknown realm: no new bare writes (inv untouched)',
      sorted(realm_keys(sv3.inv)) == ['Unstable', 'Zhig'],
      str(realm_keys(sv3.inv)))
check('unknown realm: own items still not alt-counted',
      g3.GM.Inventory.AltTotal(4338) == 0)

print('== anonymous scope fold ==')
# the dark-API window wrote books under "-Alliance" — they must fold
# into the unique same-faction named scope (newest whole book wins)
SCOPE = 'CAMWOWUS1Realm5PvE-Alliance'
books = lt(lua, {
    '-Alliance': {'t': 200, 'scope': '-Alliance',
                  'items': {1: {'mb': 5}}},
    SCOPE: {'t': 100, 'scope': SCOPE, 'items': {2: {'mb': 3}}},
    'OtherRealm-Horde': {'t': 150, 'items': {}},
})
newest = lua.eval('''function(a, b)
    return ((a and a.t or 0) >= (b and b.t or 0)) and a or b
end''')
check('anonymous scope folded into canonical',
      g.GM.CanonicalizeScopes(books, newest) == True)
check('orphan scope removed',
      books['-Alliance'] is None)
check('newer orphan book won the canonical key',
      books[SCOPE].t == 200)
check('folded record re-stamped with canonical scope',
      books[SCOPE].scope == SCOPE)
check('other-faction scope untouched',
      books['OtherRealm-Horde'].t == 150)

# ambiguous faction (two named scopes) — the orphan must stay its
# own scope rather than guess
books2 = lt(lua, {
    '-Alliance': {'t': 200, 'items': {}},
    'RealmA-Alliance': {'t': 100, 'items': {}},
    'RealmB-Alliance': {'t': 90, 'items': {}},
})
check('ambiguous faction keeps the orphan',
      g.GM.CanonicalizeScopes(books2, newest) == False and
      books2['-Alliance'] is not None)

# "Realm-Alliance" — the literal fallback scope — is an orphan too
books3 = lt(lua, {
    'Realm-Alliance': {'t': 50, 'items': {}},
    SCOPE: {'t': 100, 'items': {1: {'mb': 1}}},
})
check('literal Realm- fallback scope folds',
      g.GM.CanonicalizeScopes(books3, newest) == True and
      books3['Realm-Alliance'] is None and
      books3[SCOPE].t == 100)

# placeholder char names must not persist qualified keys either
lua.execute('_NAME = "Unknown Entity"')
check('Unknown Entity cannot persist a char key',
      g.GM.CharKeyQualified() == None)
lua.execute('_NAME = "Zhig"')

# "REALM-?" — the faction-dark variant — folds by realm instead
books4 = lt(lua, {
    'CAMWOWUS1Realm5PvE-?': {'t': 300, 'items': {1: {'mb': 9}}},
    SCOPE: {'t': 100, 'items': {2: {'mb': 3}}},
    'Realm-?': {'t': 50, 'items': {}},
})
check('faction-dark scope folds on realm match',
      g.GM.CanonicalizeScopes(books4, newest) == True and
      books4['CAMWOWUS1Realm5PvE-?'] is None and
      books4[SCOPE].t == 300)
check('doubly-dark Realm-? stays orphaned (unkeyable)',
      books4['Realm-?'] is not None)

# faction recovers from a book scope under the known realm —
# UnitFactionGroup is nil in this stub, so Faction() must answer
# from the SV, not fall to "?"
lua.execute('GoblinMindSettings.books = {}')
lua.execute('GoblinMindSettings.books["CAMWOWUS1Realm5PvE-Alliance"]'
            ' = {t = 1, items = {}}')
check('faction recovered from book scope suffix',
      g.GM.Faction() == 'Alliance')
check('Scope answers the canonical scope under dark faction API',
      g.GM.Scope() == SCOPE)

# neutral-house scope segregation: a goblin AH scan must write its
# own market scope, never the faction book. The sim doesn't load
# AH.lua — drive the same state AUCTION_HOUSE_SHOW sets.
lua.execute('GM.AH = GM.AH or {}'
            ' GM.AH.open = true GM.AH.neutralHouse = true')
check('neutral house switches the market scope',
      g.GM.Scope() == 'CAMWOWUS1Realm5PvE-Neutral')
check('player faction unchanged at a neutral house',
      g.GM.Faction() == 'Alliance')
lua.execute('GM.AH.open = false GM.AH.neutralHouse = nil')
check('closing the AH restores the faction scope',
      g.GM.Scope() == SCOPE)
lua.execute('GM.AH.open = true GM.AH.neutralHouse = false')
check('faction house keeps the faction scope',
      g.GM.Scope() == SCOPE)

print('== command API dispatch ==')
lua.execute('''
_TEST = {}
GM.PlanQueue = { Toggle = function() _TEST.fb = "plan" end }
GM.Cmd("zzt", function(a) _TEST.t = a end, { prefix = true })
GM.Cmd("zztlong ", function(a) _TEST.tl = a end, { prefix = true })
GM.Cmd("zztexact", function(a) _TEST.te = a end)
''')
lua.execute('GM.CmdRun("zzt foo bar")')
check('arg extracted for handler', g._TEST.t == 'foo bar')
lua.execute('GM.CmdRun("zztlong abc")')
check('longest name wins over prefix', g._TEST.tl == 'abc')
lua.execute('GM.CmdRun("zztlonger")')
check('word boundary blocks prefix shadow',
      g._TEST.tl == 'abc' and g._TEST.fb == 'plan')
lua.execute('GM.CmdRun("zztexact")')
check('exact command dispatched', g._TEST.te == '')

print()
if FAILURES:
    print('%d FAILURES' % len(FAILURES))
    sys.exit(1)
print('all %d checks passed' % CHECKS[0])
