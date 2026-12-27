#!/usr/bin/env python3
"""Integration tests for goblin_server.py.

Runs the real Handler in-process on an ephemeral port against a temp
DB + temp goblin_server.json, so no live server is touched. Covers:
open + keyed registration, re-key on duplicate names, bearer auth,
payload validation/cleaning, newest-wins merge + lots ownership,
staleness cutoff + direct GC, the client-t clamp, install uuid
persistence + last_seen, crowd drop aggregation, and the rate limit.

    python brain/test_server.py        # exits nonzero on any failure
    python brain/test_server.py --writ-inbox   # inbox history only
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goblin_server as gs

FAILURES = []
CHECKS = [0]


def check(name, cond, detail=''):
    CHECKS[0] += 1
    print(('  ok  ' if cond else 'FAIL  ') + name +
          (f' — {detail}' if not cond else ''))
    if not cond:
        FAILURES.append(name)


def req(base, path, body=None, tok=None, key=None, method=None):
    url = base + path
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    else:
        data = None
    method = method or ('POST' if body is not None else 'GET')
    if tok:
        headers['Authorization'] = 'Bearer ' + tok
    if key:
        headers['X-Admin-Key'] = key
    try:
        r = urllib.request.urlopen(
            urllib.request.Request(url, data=data, headers=headers,
                                   method=method), timeout=10)
        return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def item(mb=100):
    return {'mb': mb, 'mbx': mb, 'sup': 2, 'n': 1}


def check_writ_inbox(base, key=None):
    print('== writ inbox history budget ==')
    _, buyer = req(base, '/v1/register', {'name': 'inbox-buyer', 'key': key})
    _, crafter = req(base, '/v1/register', {'name': 'inbox-crafter', 'key': key})
    now = time.time()

    def seed(rows):
        conn = gs.db()
        try:
            conn.executemany(
                'INSERT INTO writs(id,from_install,to_install,created,'
                'updated,expires,state) VALUES(?,?,?,?,?,?,?)',
                [(wid, buyer['install_id'], crafter['install_id'],
                  now - 90000, now + when, now + ttl, state)
                 for wid, state, when, ttl in rows])
            conn.commit()
        finally:
            conn.close()

    def expect(label, expected):
        for party, side, other in ((buyer, 'out', 'in'), (crafter, 'in', 'out')):
            code, response = req(base, '/v1/writs', tok=party['token'])
            actual = [w['id'] for w in response.get(side, [])]
            missing = [wid for wid in expected if wid not in actual]
            check(f'{label} ({side})',
                  code == 200 and actual == expected and response[other] == [],
                  f'HTTP {code}, got {len(actual)} rows, missing {missing}')

    expect('empty inbox', [])
    live = ['open', 'quoted', 'agreed', 'shipped']
    finished = ['done', 'declined', 'cancelled', 'expired']
    seed([(state, state, -100 - i, 3600) for i, state in enumerate(live)]
         + [('old-history', 'done', -89000, -9000),
            ('recent-history', 'done', -99, -100)])
    expect('small inbox keeps recency order and day cutoff',
           ['recent-history'] + live)

    history = [f'history-{i}' for i in range(50)]
    seed([(wid, finished[i % len(finished)], -i, -100)
          for i, wid in enumerate(history)])
    expect('open writs stay; newest finished writs fill to 48',
           history[:44] + live)

    extra = [f'open-{i}' for i in range(45)]
    seed([(wid, 'open', -200 - i, 3600) for i, wid in enumerate(extra)])
    expect('more than 48 open writs leave no room for history', live + extra)

    # An overdue request is no longer live once the inbox expires it.
    # Keep the shipped writ live even past its expiry timestamp.
    conn = gs.db()
    try:
        conn.execute('UPDATE writs SET expires=? WHERE from_install=? '
                     'AND id!=?', (now - 1, buyer['install_id'], 'agreed'))
        conn.commit()
    finally:
        conn.close()
    # All 47 overdue rows tie at the GET timestamp; their order is not
    # specified, but only 46 can fit alongside the remaining live pair.
    for party, side in ((buyer, 'out'), (crafter, 'in')):
        code, response = req(base, '/v1/writs', tok=party['token'])
        rows = response.get(side, [])
        remaining = {w['id'] for w in rows if w['state'] != 'expired'}
        check(f'lazy expiry frees slots; shipped stays live ({side})',
              code == 200 and len(rows) == 48
              and remaining == {'agreed', 'shipped'},
              f'HTTP {code}, got {len(rows)} rows, remaining {sorted(remaining)}')


def check_writ_expiry_input(base, key=None):
    print('== writ expiry input ==')
    check('NaN expiry normalizes to default before storage',
          gs._writ_expiry(float('nan'), 0) == gs.WRIT_TTL_DEF)
    _, buyer = req(base, '/v1/register', {'name': 'expiry-buyer', 'key': key})
    _, crafter = req(base, '/v1/register',
                     {'name': 'expiry-crafter', 'uuid': 'uu-expiry-crafter',
                      'key': key})
    code, response = req(base, '/v1/writs',
                         {'b': 'Expiry Test', 'to': 'uu-expiry-crafter',
                          'qty': 1, 'offer': 1, 'expires': float('inf')},
                         buyer['token'])
    writ = response.get('writ', {})
    check('non-finite expiry uses default TTL on POST',
          code == 200 and writ['expires'] - writ['created'] == gs.WRIT_TTL_DEF,
          f'HTTP {code}, TTL {writ.get("expires", 0) - writ.get("created", 0)}')
    for party, side in ((buyer, 'out'), (crafter, 'in')):
        code, response = req(base, '/v1/writs', tok=party['token'])
        rows = response.get(side, [])
        check(f'writ with non-finite input is readable ({side})',
              code == 200 and len(rows) == 1 and rows[0] == writ,
              f'HTTP {code}, got {len(rows)} rows')

    path = '/v1/writs/' + writ['id']
    code, response = req(base, path + '/waccept', {}, buyer['token'])
    check('buyer accepts before expiry race', code == 200
          and response['writ']['state'] == 'agreed', code)
    conn = gs.db()
    try:
        stale = gs._writ_row(conn, writ['id'])
        code, response = req(base, path + '/wship', {}, crafter['token'])
        check('crafter ships before stale expiry update', code == 200
              and response['writ']['state'] == 'shipped', code)
        current = gs._expire_writ(conn, stale, stale[21] + 1)
        check('lazy expiry preserves a concurrently shipped writ',
              current[22] == 'shipped', f'state {current[22]}')
        iid = crafter['install_id']
        expired = gs._stats_bulk(conn, [iid])[iid]['writs_expired']
        check('skipped stale expiry does not increment crafter stats',
              expired == 0, f'writs_expired {expired}')
    finally:
        conn.close()


def main(writ_inbox_only=False):
    tmp = tempfile.mkdtemp(prefix='goblin-server-test-')
    gs.DB_PATH = os.path.join(tmp, 'test.db')
    gs.CFG_PATH = os.path.join(tmp, 'goblin_server.json')
    gs.init_db()   # the test bypasses gs.main(), which owns startup DDL
    gs.Handler.log_message = lambda *a, **k: None  # quiet access log
    srv = ThreadingHTTPServer(('127.0.0.1', 0), gs.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:%d' % srv.server_address[1]
    try:
        if writ_inbox_only:
            check_writ_inbox(base)
            check_writ_expiry_input(base)
        else:
            check_server(base, tmp)
            check_writ_inbox(base, key='sekrit')
            check_writ_expiry_input(base, key='sekrit')
    finally:
        srv.shutdown()
    print()
    if FAILURES:
        print('%d FAILURE(S): %s' % (len(FAILURES), FAILURES))
        sys.exit(1)
    print('all %d checks passed' % CHECKS[0])


def check_server(base, tmp):
    S = 'Test-Realm-X'

    print('== registration (open mode) ==')
    c, r = req(base, '/v1/register', {'name': 'a'})
    check('register returns token', c == 200 and r.get('token'),
          f'{c} {r}')
    tok_a, id_a = r['token'], r['install_id']
    c, r = req(base, '/v1/register', {'name': 'a'})
    check('re-register re-keys same row',
          c == 200 and r['install_id'] == id_a and
          r['token'] != tok_a, f'{c} {r}')
    tok_a = r['token']
    c, r = req(base, '/v1/register', {'name': 'b'})
    tok_b = r['token']

    print('== auth ==')
    c, _ = req(base, '/v1/upload', {'scope': S, 't': 1, 'items': {'1': item()}})
    check('no token -> 401', c == 401, c)
    c, _ = req(base, '/v1/upload', {'scope': S, 't': 1, 'items': {'1': item()}}, 'bogus')
    check('bad token -> 401', c == 401, c)
    c, _ = req(base, '/v1/book?scope=' + S)
    check('book before data -> items empty',
          c == 200 and not _.get('items'), f'{c} {_}')

    print('== payload validation ==')
    c, _ = req(base, '/v1/upload',
               {'scope': '../etc', 't': 1, 'items': {'1': item()}}, tok_a)
    check('bad scope -> 400', c == 400, c)
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': 'abc', 'items': {'1': item()}}, tok_a)
    check('non-numeric t -> 400', c == 400, c)
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': 1, 'items': {}}, tok_a)
    check('empty items -> 400', c == 400, c)
    gs.MAX_ITEMS = 5
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': 1,
                'items': {str(i): item() for i in range(6)}}, tok_a)
    check('items over MAX_ITEMS -> 400', c == 400, c)
    gs.MAX_ITEMS = 400000

    print('== item cleaning ==')
    now = time.time()
    c, _ = req(base, '/v1/upload', {'scope': S, 't': now, 'items': {
        '1': {'mb': gs.MAX_PRICE + 1},          # over cap -> dropped
        '2': {'sup': -5, 'mb': 10},             # negative -> dropped
        'x': {'mb': 5},                         # non-int id -> dropped
        '3': item(42),                          # clean -> kept
        '4': {'mb': 'not-a-number'},            # uncoercible -> dropped
        '5': {'mb': 7, 'junk': 'x'},            # junk field stripped
    }, 'lots': {'3:2:42:2': 3}}, tok_a)
    check('upload with mixed entries -> 200', c == 200, c)
    c, b = req(base, '/v1/book?scope=' + S)
    check('over-cap item dropped', '1' not in b['items'])
    check('negative-field item dropped', '2' not in b['items'])
    check('non-int id dropped', 'x' not in b['items'])
    check('uncoercible field dropped', '4' not in b['items'])
    check('clean item kept', b['items'].get('3', {}).get('mb') == 42)
    check('junk field stripped', 'junk' not in b['items'].get('5', {}))
    check('kept item lots merged',
          b['lots'].get('3:2:42:2') == 3)

    print('== variant book round-trip ==')
    scope = 'Variant-Realm-X'
    variant = 'v123:2:10'
    signed_variant = 'v123:-2:0'
    items = {'123': item(30), variant: item(40), signed_variant: item(50)}
    lots = {'123:2:30': 1, variant + ':2:40:2': 1,
            signed_variant + ':2:50:x': 1}
    c, r = req(base, '/v1/upload', {
        'scope': scope, 't': now - 2,
        'items': {**items, 'v123:2': item(), 'v123:2:10:0': item()},
        'lots': {**lots, 'v123:2:11:2:60:2': 1},
    }, tok_b)
    check('upload keeps numeric and variant rows, rejects malformed keys',
          c == 200 and r.get('items') == len(items), r)
    c, b = req(base, '/v1/book?scope=' + scope)
    check('book returns distinct numeric and variant rows',
          c == 200 and b['items'] == items, b['items'])
    check('book returns numeric and variant lots, not orphan lots',
          b['lots'] == lots, b['lots'])
    c, r = req(base, '/v1/upload',
               {'scope': scope, 't': now - 1, 'items': {variant: item(60)}},
               tok_a)
    check('variant-only upload accepted', c == 200, r)
    c, b = req(base, '/v1/book?scope=' + scope)
    items[variant] = item(60)
    del lots[variant + ':2:40:2']
    check('newer variant replaces only its own row and clears its old lots',
          c == 200 and b['items'] == items and b['lots'] == lots,
          (b['items'], b['lots']))

    print('== client-t clamp ==')
    far = time.time() + 10 ** 9
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': far, 'items': {'9': item(1)}}, tok_a)
    c, b = req(base, '/v1/book?scope=' + S)
    check('future t clamped at now',
          b['t'] <= time.time() + 1, f"book t={b['t']}")

    print('== newest-wins merge + lots ownership ==')
    t1, t2, t3 = now - 300, now - 200, now - 100
    req(base, '/v1/upload',
        {'scope': S, 't': t1, 'items': {'7': item(100)},
         'lots': {'7:5:100:1': 5}}, tok_a)
    c, b = req(base, '/v1/book?scope=' + S)
    check('a owns item', b['items']['7']['mb'] == 100)
    req(base, '/v1/upload',
        {'scope': S, 't': t2, 'items': {'7': item(200)}}, tok_b)
    c, b = req(base, '/v1/book?scope=' + S)
    check('newer upload wins', b['items']['7']['mb'] == 200)
    check("newer owner's empty lots clear old fps",
          '7:5:100:1' not in b['lots'], b['lots'])
    req(base, '/v1/upload',
        {'scope': S, 't': t3, 'items': {'7': item(50)}}, tok_a)
    c, b = req(base, '/v1/book?scope=' + S)
    check('newest upload wins again', b['items']['7']['mb'] == 50)

    print('== cold merge with shadowed uploads and timestamp ties ==')
    tied_scope = 'Tied-Realm-X'
    winner_items = {signed_variant: item(80), '123': item(90),
                    variant: item(65), '456': item(66)}
    winner_lots = {signed_variant + ':2:80:2': 4, '123:2:90:2': 5,
                   '123:1:95:1': 1, '456:2:66:2': 6}
    snapshots = [
        (t1, {signed_variant: item(40)}, {signed_variant + ':2:40:2': 1}),
        (t2, {variant: item(65), '123': item(60), '456': item(66)},
         {'123:2:60:2': 1, '456:2:66:2': 6}),
        (t2, {'123': item(90), signed_variant: item(80)},
         {'123:2:90:2': 5, '123:1:95:1': 1, signed_variant + ':2:80:2': 4,
          variant + ':2:70:2': 1, 'v123:2': 1}),
        (t1, {'123': item(99)}, {'123:2:99:2': 1}),
    ]
    conn = gs.db()
    conn.executemany(
        'INSERT INTO uploads(install_id,scope,t,items,lots) VALUES(?,?,?,?,?)',
        [(install, tied_scope, t, json.dumps(its), json.dumps(lts))
         for install, (t, its, lts) in enumerate(snapshots, 1)])
    conn.commit()
    conn.close()
    c, b = req(base, '/v1/book?scope=' + tied_scope)
    check('higher upload id wins ties; older timestamps lose regardless of id',
          c == 200 and b['t'] == int(t2) and b['items'] == winner_items,
          b)
    check('only owner lots survive for numeric and signed variant keys',
          b['lots'] == winner_lots, b['lots'])
    check('cold merge preserves item and lot order in HTTP JSON',
          list(b['items']) == list(winner_items)
          and list(b['lots']) == list(winner_lots), b)

    print('== upload during cold book merge ==')
    race_scope = 'Race-Realm-X'
    race_book = '/v1/book?scope=' + race_scope
    c, _ = req(base, '/v1/upload',
               {'scope': race_scope, 't': t1, 'items': {'7': item(100)}},
               tok_a)
    check('initial price 100 uploaded', c == 200, c)
    merged_book = gs.merged_book
    overlap = []

    def merge_with_upload(conn, scope):
        snapshot = merged_book(conn, scope)
        if scope == race_scope and not overlap:
            status, _ = req(base, '/v1/upload',
                            {'scope': scope, 't': t2, 'items': {'7': item(200)}},
                            tok_b)
            overlap.append((snapshot['items']['7']['mb'], status))
        return snapshot

    with patch.object(gs, 'merged_book', merge_with_upload):
        c, _ = req(base, race_book)
    check('cold GET merged 100 and overlapped a successful upload of 200',
          c == 200 and overlap == [(100, 200)], f'GET HTTP {c}, {overlap}')
    c, b = req(base, race_book)
    mb = b['items']['7']['mb']
    check('GET after the overlapping merge returns 200',
          c == 200 and mb == 200, f'GET HTTP {c}, price {mb}')

    print('== staleness cutoff + GC ==')
    c, r = req(base, '/v1/register', {'name': 'stale'})
    tok_s = r['token']
    old = time.time() - 8 * 86400
    req(base, '/v1/upload',
        {'scope': S, 't': old, 'items': {'8': item(1)}}, tok_s)
    c, b = req(base, '/v1/book?scope=' + S)
    check('8-day-old upload aged out of merge', '8' not in b['items'])
    # GC runs on its own daemon thread hourly (_gc_loop) — invoke the
    # same routine directly rather than relying on a request trigger
    conn = sqlite3.connect(gs.DB_PATH)
    gs._gc(conn, force=True)
    n = conn.execute('SELECT COUNT(*) FROM uploads WHERE t=?',
                     (old,)).fetchone()[0]
    conn.close()
    check('stale row GC\'d', n == 0, n)

    print('== install identity (uuid + last_seen) ==')
    c, r = req(base, '/v1/register',
               {'name': 'uid-a', 'uuid': 'uuid-aaa'})
    check('register echoes client uuid',
          c == 200 and r.get('uuid') == 'uuid-aaa', r)
    tok_ua = r['token']
    c, h = req(base, '/v1/health')
    ua = next((i for i in h.get('installs') or []
               if i['name'] == 'uid-a'), None)
    check('health carries uuid',
          ua is not None and ua.get('uuid') == 'uuid-aaa', ua)
    check('seen empty before first upload',
          ua is not None and not ua.get('seen'), ua)
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': now, 'items': {'1': item()}}, tok_ua)
    check('uuid install can upload', c == 200, c)
    c, h = req(base, '/v1/health')
    ua = next((i for i in h.get('installs') or []
               if i['name'] == 'uid-a'), None)
    check('upload stamps last_seen',
          ua is not None and ua.get('seen'), ua)
    c, r = req(base, '/v1/register', {'name': 'uid-a'})
    check('re-register without uuid keeps stored one',
          c == 200 and r.get('uuid') == 'uuid-aaa', r)

    print('== rate limit ==')
    c, r = req(base, '/v1/register', {'name': 'spammer'})
    tok_r = r['token']
    codes = [req(base, '/v1/upload',
                 {'scope': S, 't': now + i, 'items': {'1': item()}},
                 tok_r)[0] for i in range(11)]
    check('10 uploads pass', codes[:10] == [200] * 10, codes)
    check('11th -> 429', codes[10] == 429, codes)

    print('== health ==')
    c, h = req(base, '/v1/health')
    check('health lists test scope', S in (h.get('scopes') or []), h)

    print('== scopes endpoint ==')
    c, s = req(base, '/v1/scopes')
    check('/v1/scopes lists test scope',
          S in (s.get('scopes') or []), s)

    print('== health installs detail ==')
    names = {i['name'] for i in h.get('installs') or []}
    check('installs listed by name', {'a', 'b'} <= names, names)
    a_i = next((i for i in h['installs'] if i['name'] == 'a'), None)
    check('install a reports uploads + last t',
          a_i is not None and a_i['uploads'] > 0 and a_i['last'], a_i)
    check('install scopes attributed',
          a_i is not None and S in a_i['scopes'], a_i)

    print('== keyed registration ==')
    c, r = req(base, '/v1/register', {'name': 'pre-gate'})
    tok_before_gate = r.get('token')
    check('register before enabling gate', c == 200 and tok_before_gate, c)
    with open(gs.CFG_PATH, 'w') as fh:
        json.dump({'install_secret': 'sekrit'}, fh)
    c, _ = req(base, '/v1/register', {'name': 'c'})
    check('no key -> 403', c == 403, c)
    c, _ = req(base, '/v1/register', {'name': 'c', 'key': 'wrong'})
    check('wrong key -> 403', c == 403, c)
    c, r = req(base, '/v1/register', {'name': 'c', 'key': 'sekrit'})
    check('right key -> 200 + token', c == 200 and r.get('token'), r)
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': now, 'items': {'2': item()}}, tok_before_gate)
    check('existing tokens unaffected by gate', c == 200, c)

    print('== crowd drop stats ==')
    # fresh installs — the rate bucket counts before validation, so
    # the main tokens are already near their 10/10min quota
    c, r = req(base, '/v1/register', {'name': 'drop-a', 'key': 'sekrit'})
    tok_da = r['token']
    c, r = req(base, '/v1/register', {'name': 'drop-b', 'key': 'sekrit'})
    tok_db = r['token']

    drops_a = {'n': {'c100': 50, 'nMurloc': 12},
               'd': {'2770': {'c100': {'k': 10, 'q': 25}}},
               'names': {'c100': 'Cave Yeti'}}
    c, _ = req(base, '/v1/upload',
               {'scope': S, 't': now, 'items': {'1': item()},
                'drops': drops_a}, tok_da)
    check('drop upload accepted', c == 200, c)
    c, b = req(base, '/v1/book?scope=' + S)
    dr = b.get('drops') or {}
    check('drop n surfaced', dr.get('n', {}).get('c100') == 50, dr)
    check('drop k/q surfaced',
          dr.get('d', {}).get('2770', {}).get('c100', {}).get('k') == 10)
    check('drop name surfaced',
          dr.get('names', {}).get('c100') == 'Cave Yeti')

    # second install same src -> counts SUM (crowd aggregation)
    req(base, '/v1/upload',
        {'scope': S, 't': now, 'items': {'1': item()},
         'drops': {'n': {'c100': 30},
                   'd': {'2770': {'c100': {'k': 6, 'q': 15}}},
                   'names': {}}}, tok_db)
    c, b = req(base, '/v1/book?scope=' + S)
    dr = b.get('drops') or {}
    check('crowd n sums across installs',
          dr.get('n', {}).get('c100') == 80, dr.get('n'))
    check('crowd k sums across installs',
          dr.get('d', {}).get('2770', {}).get('c100', {}).get('k') == 16)

    # re-upload REPLACEs the install's snapshot — cumulative, never
    # additive (else every re-upload would double-count itself)
    req(base, '/v1/upload',
        {'scope': S, 't': now + 1, 'items': {'1': item()},
         'drops': {'n': {'c100': 60},
                   'd': {'2770': {'c100': {'k': 12, 'q': 30}}},
                   'names': {}}}, tok_da)
    c, b = req(base, '/v1/book?scope=' + S)
    dr = b.get('drops') or {}
    check('re-upload replaces, never adds',
          dr.get('n', {}).get('c100') == 90, dr.get('n'))  # 60+30

    # malformed rows filtered, good rows kept; wholesale replace
    # purges the install's earlier src set for the scope
    req(base, '/v1/upload',
        {'scope': S, 't': now + 2, 'items': {'1': item()},
         'drops': {'n': {'BADKEY': 5, 'c200': 10, 'c201': 10 ** 9},
                   'd': {'2770': {'c200': {'k': -1, 'q': 5},
                                  'zzz': {'k': 1, 'q': 1}},
                         'notanid': {'c200': {'k': 1, 'q': 1}}},
                   'names': {'c200': 'Yeti', 'x': 9}}}, tok_da)
    c, b = req(base, '/v1/book?scope=' + S)
    dr = b.get('drops') or {}
    check('bad src key dropped', 'BADKEY' not in dr.get('n', {}))
    check('over-cap n dropped', dr.get('n', {}).get('c201') is None)
    check('good n kept', dr.get('n', {}).get('c200') == 10)
    check('negative k dropped',
          'c200' not in (dr.get('d', {}).get('2770') or {}))
    check('bad src in d dropped',
          'zzz' not in (dr.get('d', {}).get('2770') or {}))
    check('non-int item dropped', 'notanid' not in dr.get('d', {}))
    check('non-str name dropped', dr.get('names', {}).get('x') is None)
    check('replaced sources drop out',
          dr.get('n', {}).get('c100') == 30, dr.get('n'))

    # ---------- writ board ----------
    print('== writ: order lifecycle ==')
    B = 'writs'
    c, r = req(base, '/v1/register',
               {'name': 'wp', 'uuid': 'uu-p', 'key': 'sekrit'})
    tok_p = r['token']
    c, r = req(base, '/v1/register',
               {'name': 'wc', 'uuid': 'uu-c', 'key': 'sekrit'})
    tok_c = r['token']

    c, _ = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 12345, 'qtyTotal': 10, 'pricePerUnit': 500,
                'poster': 'Poster', 'op': 'ord1'})
    check('unauthed order post -> 401', c == 401, c)
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 12345, 'qtyTotal': 10, 'pricePerUnit': 500,
                'poster': 'Poster', 'op': 'ord1'}, tok_p)
    check('order posts', c == 200 and r['order']['qtyTotal'] == 10, r)
    oid = r['order']['id']
    check('order id is install:op', oid.endswith(':ord1'), oid)
    check('remaining starts at total', r['order']['remaining'] == 10)
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 999, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Poster', 'op': 'ord1'}, tok_p)
    check('post replay returns same order + dup',
          r['order']['id'] == oid and r.get('dup'), r)

    c, r = req(base, '/v1/boards')
    bd = next((b for b in r['boards'] if b['name'] == B), None)
    check('board listed with open count',
          bd is not None and bd['open'] == 1, r)

    print('== writ: claim + pool ==')
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid),
               {'units': 4, 'crafter': 'Crafter', 'op': 'cl1'}, tok_c)
    check('claim commits units', c == 200 and r['commit']['units'] == 4,
          r)
    cid = r['commit']['id']
    c, r = req(base, '/v1/boards/%s/orders' % B)
    check('held units leave the pool', r['orders'][0]['remaining'] == 6,
          r['orders'])
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid),
               {'units': 7, 'crafter': 'Crafter', 'op': 'cl2'}, tok_c)
    check('over-claim -> 409 + remaining',
          c == 409 and r.get('remaining') == 6, r)
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid),
               {'units': 4, 'crafter': 'Crafter', 'op': 'cl1'}, tok_c)
    check('claim replay returns same commit',
          r['commit']['id'] == cid and r.get('dup'), r)

    print('== writ: fill ==')
    c, _ = req(base, '/v1/boards/%s/orders/%s/fill' % (B, oid),
               {'units': 4, 'op': 'f0'}, tok_c)
    check('non-poster fill -> 403', c == 403, c)
    c, r = req(base, '/v1/boards/%s/orders/%s/fill' % (B, oid),
               {'units': 4, 'op': 'f1'}, tok_p)
    check('fill credits order', r['order']['qtyFilled'] == 4, r)
    check('commit closed on full fill',
          r['order']['commits'][0]['state'] == 'filled',
          r['order']['commits'])
    check('crafter stat commits_filled',
          r['order']['commits'][0]['crafterStats']
          ['commits_filled'] == 1)
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid),
               {'units': 6, 'crafter': 'Crafter', 'op': 'cl3'}, tok_c)
    cid2 = r['commit']['id']
    c, r = req(base, '/v1/boards/%s/orders/%s/fill' % (B, oid),
               {'units': 6, 'op': 'f2'}, tok_p)
    check('order completes at qtyTotal',
          r['order']['state'] == 'filled', r['order']['state'])
    check('poster stat orders_filled',
          r['order']['posterStats']['orders_filled'] == 1)

    print('== writ: reject ==')
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 222, 'qtyTotal': 5, 'pricePerUnit': 100,
                'poster': 'Poster', 'op': 'ord2'}, tok_p)
    oid2 = r['order']['id']
    req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid2),
        {'units': 5, 'crafter': 'Crafter', 'op': 'cl4'}, tok_c)
    c, r = req(base, '/v1/boards/%s/orders/%s/reject' % (B, oid2),
               {'mailFrom': 'Crafter', 'op': 'rj1'}, tok_p)
    check('reject returns units to pool',
          r['order']['remaining'] == 5, r['order'])
    check('poster stat fills_rejected',
          r['order']['posterStats']['fills_rejected'] == 1)

    print('== writ: release ==')
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid2),
               {'units': 2, 'crafter': 'Crafter', 'op': 'cl5'}, tok_c)
    cid3 = r['commit']['id']
    c, _ = req(base, '/v1/boards/%s/commits/%s/release' % (B, cid3),
               {'op': 'rl0'}, tok_p)
    check('non-crafter release -> 403', c == 403, c)
    c, r = req(base, '/v1/boards/%s/commits/%s/release' % (B, cid3),
               {'op': 'rl1'}, tok_c)
    check('crafter release ok', c == 200 and r.get('ok'), r)
    c, r = req(base, '/v1/boards/%s/orders' % B)
    o2 = next(o for o in r['orders'] if o['id'] == oid2)
    check('released units back in pool', o2['remaining'] == 5, o2)

    print('== writ: accept/deny/force ==')
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 444, 'qtyTotal': 8, 'pricePerUnit': 25,
                'poster': 'Poster', 'op': 'ord4'}, tok_p)
    oid4 = r['order']['id']
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid4),
               {'units': 3, 'crafter': 'Crafter', 'op': 'cla'}, tok_c)
    cid5 = r['commit']['id']
    c, _ = req(base, '/v1/boards/%s/orders/%s/accept' % (B, oid4),
               {'commit': cid5, 'op': 'ac0'}, tok_c)
    check('non-poster accept -> 403', c == 403, c)
    c, r = req(base, '/v1/boards/%s/orders/%s/accept' % (B, oid4),
               {'commit': cid5, 'op': 'ac1',
                'matsFp': 'fp:poster:mats'}, tok_p)
    cm = next(x for x in r['order']['commits'] if x['id'] == cid5)
    check('accept flags the commit + attaches mats fp',
          c == 200 and cm['accepted'] is True
          and cm['matsFp'] == 'fp:poster:mats', r)
    # prepaid handshake, board leg: the crafter's mrecv confirm —
    # poster and strangers are gated out like release
    c, _ = req(base, '/v1/boards/%s/commits/%s/mrecv' % (B, cid5),
               {'op': 'mr0'}, tok_p)
    check('non-crafter mrecv -> 403', c == 403, c)
    c, r = req(base, '/v1/boards/%s/commits/%s/mrecv' % (B, cid5),
               {'op': 'mr1'}, tok_c)
    check('crafter mrecv -> matsGot', c == 200 and r.get('ok'), r)
    c, r = req(base, '/v1/boards/%s/orders' % B)
    cm = next(x for x in
              next(o for o in r['orders'] if o['id'] == oid4)
              ['commits'] if x['id'] == cid5)
    check('matsGot readable on the board pull',
          cm['matsGot'] is True, cm)
    c, r = req(base, '/v1/boards/%s/orders/%s/deny' % (B, oid4),
               {'commit': cid5, 'op': 'dn1'}, tok_p)
    cm = next(x for x in r['order']['commits'] if x['id'] == cid5)
    check('deny releases units, commit released',
          cm['state'] == 'released'
          and r['order']['remaining'] == 8, r['order'])
    check('deny carries no stat hit',
          cm['crafterStats'].get('commits_forced', 0) == 0)
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid4),
               {'units': 4, 'crafter': 'Crafter', 'op': 'clb'}, tok_c)
    cid6 = r['commit']['id']
    c, r = req(base, '/v1/boards/%s/orders/%s/force' % (B, oid4),
               {'commit': cid6, 'op': 'fc1'}, tok_p)
    cm = next(x for x in r['order']['commits'] if x['id'] == cid6)
    check('force releases commit + pool',
          cm['state'] == 'released'
          and r['order']['remaining'] == 8, r['order'])
    check('force books commits_forced',
          cm['crafterStats']['commits_forced'] == 1)
    c, _ = req(base, '/v1/boards/%s/orders/%s/force' % (B, oid4),
               {'commit': 'bogus', 'op': 'fc2'}, tok_p)
    check('force on missing commit -> 404', c == 404, c)

    print('== writ: cancel ==')
    c, r = req(base, '/v1/boards/%s/orders/%s/cancel' % (B, oid2),
               {'units': 2, 'op': 'cx1'}, tok_p)
    check('partial cancel shrinks total',
          r['order']['qtyTotal'] == 3 and r['order']['state'] == 'open',
          r['order'])
    c, r = req(base, '/v1/boards/%s/orders/%s/cancel' % (B, oid2),
               {'units': 2, 'op': 'cx1'}, tok_p)
    check('cancel replay is idempotent',
          r.get('dup') and r['order']['qtyTotal'] == 3, r)
    c, r = req(base, '/v1/boards/%s/orders/%s/cancel' % (B, oid2),
               {'op': 'cx2'}, tok_p)
    check('whole cancel -> cancelled',
          r['order']['state'] == 'cancelled', r['order']['state'])

    print('== writ: commit TTL expiry ==')
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 3, 'pricePerUnit': 50,
                'poster': 'Poster', 'op': 'ord3'}, tok_p)
    oid3 = r['order']['id']
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid3),
               {'units': 2, 'crafter': 'Crafter', 'op': 'cl6'}, tok_c)
    cid4 = r['commit']['id']
    conn = sqlite3.connect(gs.DB_PATH)
    conn.execute('UPDATE commits SET expires=0 WHERE id=?', (cid4,))
    conn.commit()
    conn.close()
    c, r = req(base, '/v1/boards/%s/orders' % B)
    o3 = next(o for o in r['orders'] if o['id'] == oid3)
    check('expired commit releases pool', o3['remaining'] == 3, o3)
    cm = next(x for x in o3['commits'] if x['id'] == cid4)
    check('expired commit marked released', cm['state'] == 'released')
    check('crafter stat commits_expired',
          cm['crafterStats']['commits_expired'] == 1, cm['crafterStats'])

    print('== writ: partial cancel after commit TTL expiry ==')
    orders_path = '/v1/boards/%s/orders' % B
    for get_first in (False, True):
        case = 'get-first' if get_first else 'direct'
        c, r = req(base, orders_path,
                   {'itemID': 12345, 'qtyTotal': 10, 'pricePerUnit': 500,
                    'op': 'post-' + case}, tok_p)
        cancel_path = '%s/%s' % (orders_path, r['order']['id'])
        c, r = req(base, cancel_path + '/claim',
                   {'units': 8, 'op': 'claim-' + case}, tok_c)
        with sqlite3.connect(gs.DB_PATH) as conn:
            conn.execute('UPDATE commits SET expires=0 WHERE id=?',
                         (r['commit']['id'],))
        conn.close()
        if get_first:
            req(base, orders_path)
        c, r = req(base, cancel_path + '/cancel',
                   {'units': 3, 'op': 'cancel-' + case}, tok_p)
        order = r.get('order', {})
        actual = (c, order.get('state'), order.get('qtyTotal'),
                  order.get('remaining'),
                  [cm['state'] for cm in order.get('commits', [])])
        check('expired hold: 3-unit cancel leaves 7 open (%s)' % case,
              actual == (200, 'open', 7, 7, ['released']), actual)

    print('== writ: ignore ==')
    c, r = req(base, '/v1/ignore', {'uuid': 'uu-c', 'on': True}, tok_p)
    check('ignore on', c == 200 and r.get('ok'), r)
    c, _ = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid3),
               {'units': 1, 'crafter': 'Crafter', 'op': 'cl7'}, tok_c)
    check('ignored crafter claim -> 403 ignored',
          c == 403 and _.get('error') == 'ignored', _)
    req(base, '/v1/ignore', {'uuid': 'uu-c', 'on': False}, tok_p)
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid3),
               {'units': 1, 'crafter': 'Crafter', 'op': 'cl7'}, tok_c)
    check('unignored crafter claims again', c == 200, c)

    print('== writ: board ACL + owner ban ==')
    with open(gs.CFG_PATH, 'w') as fh:
        json.dump({'install_secret': 'sekrit', 'admin_key': 'adk'}, fh)
    c, r = req(base, '/v1/admin/installs', key='adk')
    check('admin lists installs', c == 200 and r.get('installs'), r)
    wp = next(i for i in r['installs'] if i['name'] == 'wp')
    c, _ = req(base, '/v1/admin/installs')
    check('admin without key -> 403', c == 403, c)
    c, r = req(base, '/v1/admin/boards',
               {'name': 'guild', 'owner': wp['id']}, key='adk')
    check('admin creates board', c == 200 and r.get('ok'), r)
    c, r = req(base, '/v1/admin/boards/guild',
               {'acl': 'members', 'members': ['uu-p', 'uu-c']},
               key='adk')
    check('admin sets members ACL', c == 200 and r.get('ok'), r)
    c, r = req(base, '/v1/admin/boards/guild',
               {'acl': 'members', 'members': ['uu-p']}, key='adk')
    check('admin narrows members', c == 200 and r.get('ok'), r)
    c, _ = req(base, '/v1/boards/guild/orders',
               {'itemID': 1, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Crafter', 'op': 'og1'}, tok_c)
    check('non-member post -> 403 members',
          c == 403 and _.get('error') == 'members', _)
    c, r = req(base, '/v1/boards/guild/orders',
               {'itemID': 1, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Poster', 'op': 'og2'}, tok_p)
    check('member posts', c == 200, c)
    # re-add uu-c as a member, then ban — exercises the board_ban
    # branch specifically (a member turned bad)
    req(base, '/v1/admin/boards/guild',
        {'acl': 'members', 'members': ['uu-p', 'uu-c']}, key='adk')
    c, r = req(base, '/v1/boards/guild/ban',
               {'uuid': 'uu-c', 'on': True}, tok_p)
    check('board owner bans uuid', c == 200 and r.get('ok'), r)
    c, _ = req(base, '/v1/boards/guild/orders',
               {'itemID': 1, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Crafter', 'op': 'og3'}, tok_c)
    check('banned post -> 403 board_ban',
          c == 403 and _.get('error') == 'board_ban', _)
    c, _ = req(base, '/v1/boards/guild/ban',
               {'uuid': 'uu-p', 'on': True}, tok_c)
    check('non-owner ban -> 403 owner', c == 403, c)

    print('== writ: host ban = purge ==')
    c, r = req(base, '/v1/admin/installs', key='adk')
    wc = next(i for i in r['installs'] if i['name'] == 'wc')
    # crafter holds 1 unit on oid3 — ban releases it to the pool
    c, r = req(base, '/v1/admin/installs/%d' % wc['id'],
               {'banned': True}, key='adk')
    check('admin ban ok', c == 200 and r.get('ok'), r)
    c, _ = req(base, '/v1/boards/%s/orders/%s/claim' % (B, oid3),
               {'units': 1, 'crafter': 'Crafter', 'op': 'cl8'}, tok_c)
    check('banned token -> 401', c == 401, c)
    c, r = req(base, '/v1/boards/%s/orders' % B)
    o3 = next(o for o in r['orders'] if o['id'] == oid3)
    check('banned crafter hold purged to pool',
          o3['remaining'] == 3, o3)

    print('== writ: mesh relay (uuid+rtoken auth) ==')
    # a tunneled install registers through a peer: relay creds
    # come back and NO bearer is issued — the install can't reach
    # the tracker directly so its bearer would be a dead secret
    c, r = req(base, '/v1/register',
               {'name': 'tunneled', 'uuid': 'uu-tun',
                'relay': True, 'key': 'sekrit'})
    check('relay register issues rtoken, no bearer',
          c == 200 and r.get('relay_token')
          and 'token' not in r, r)
    rtok = r['relay_token']
    tinstall = r['install_id']
    check('relay-only install has no usable bearer',
          req(base, '/v1/upload',
              {'scope': 'x', 't': 1, 'items': {'1': item()}},
              tok=rtok)[0] == 401)

    # ops POSTed unauthenticated but carrying the author's
    # uuid+rtoken in the body apply under THAT install — the
    # relaying watcher is a dumb pipe
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 8, 'pricePerUnit': 10,
                'poster': 'Tunneled', 'op': 'rord1',
                'uuid': 'uu-tun', 'rtoken': rtok})
    check('relayed post applies under author install',
          c == 200 and r['order']['id']
          .startswith('%s:' % tinstall), r)
    roid = r['order']['id']
    check('relayed order carries author uuid',
          r['order']['posterUUID'] == 'uu-tun', r['order'])
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Tunneled', 'op': 'rord9',
                'uuid': 'uu-tun', 'rtoken': 'wrong-token'})
    check('bad rtoken -> 401', c == 401, c)
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Tunneled', 'op': 'rord9',
                'uuid': 'uu-tun'})
    check('uuid without rtoken -> 401', c == 401, c)
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 8, 'pricePerUnit': 10,
                'poster': 'Tunneled', 'op': 'rord1',
                'uuid': 'uu-tun', 'rtoken': rtok})
    check('relayed op dedups by nonce',
          r.get('dup') and r['order']['id'] == roid, r)

    # the tunneled install can claim on a live order
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 444, 'qtyTotal': 4, 'pricePerUnit': 10,
                'poster': 'Poster', 'op': 'ordR'}, tok_p)
    roid2 = r['order']['id']
    c, r = req(base, '/v1/boards/%s/orders/%s/claim' % (B, roid2),
               {'units': 2, 'crafter': 'Tunneled', 'op': 'rcl1',
                'uuid': 'uu-tun', 'rtoken': rtok})
    check('relayed claim commits under author uuid',
          c == 200 and r['commit']['crafterUUID'] == 'uu-tun', r)

    # host ban kills the relay path too
    c, _ = req(base, '/v1/admin/installs/%d' % tinstall,
               {'banned': True}, key='adk')
    c, r = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 333, 'qtyTotal': 1, 'pricePerUnit': 1,
                'poster': 'Tunneled', 'op': 'rord8',
                'uuid': 'uu-tun', 'rtoken': rtok})
    check('banned install relayed op -> 401', c == 401, c)

    print('== writ: order cap + validation ==')
    c, _ = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 1, 'qtyTotal': 0, 'pricePerUnit': 1,
                'poster': 'Poster', 'op': 'bad1'}, tok_p)
    check('zero qty -> 400', c == 400, c)
    c, _ = req(base, '/v1/boards/%s/orders' % B,
               {'itemID': 1, 'qtyTotal': 1,
                'pricePerUnit': gs.MAX_PRICE + 1,
                'poster': 'Poster', 'op': 'bad2'}, tok_p)
    check('price over cap -> 400', c == 400, c)

    # ---------- crafting writs v2: rosters + point-to-point ----------
    print('== writs v2: roster publish/browse ==')
    c, r = req(base, '/v1/register',
               {'name': 'smith', 'uuid': 'uu-smith', 'key': 'sekrit'})
    tok_s = r['token']
    c, r = req(base, '/v1/register',
               {'name': 'buyer', 'uuid': 'uu-buyer', 'key': 'sekrit'})
    tok_u = r['token']
    offers = json.dumps([
        {'ref': 'r:111', 'name': 'Enchant Cloak - Minor Protection',
         'prof': 'Enchanting', 'kind': 'service', 'price': 5500,
         'mats': 'buyer', 'note': 'meet at the fountain'},
        {'ref': 'r:222', 'name': 'Ironplate Shield', 'prof':
         'Blacksmithing', 'kind': 'craft', 'itemID': 2299,
         'numMade': 1},
        {'ref': 'junk'}])
    c, r = req(base, '/v1/boards/%s/roster' % B,
               {'chars': ['Smithy', 'SmithAlt'], 'offers': offers,
                'op': 'rst1'}, tok_s)
    check('roster publish -> 200, bad offer dropped',
          c == 200 and r.get('offers') == 2, r)
    c, r = req(base, '/v1/boards/%s/rosters' % B)
    check('roster browse lists smith',
          c == 200 and r['rosters'][0]['uuid'] == 'uu-smith'
          and len(r['rosters'][0]['offers']) == 2, r)
    check('roster carries chars + stats',
          r['rosters'][0]['chars'][0] == 'Smithy'
          and 'writs_done' in r['rosters'][0]['stats'], r['rosters'][0])
    # goods offers keep kind="goods" and bounded positive qty
    goods_offers = json.dumps([
        {'ref': 'i:201', 'name': 'Copper Ore', 'kind': 'goods',
         'itemID': 201, 'price': 500, 'qty': 20},
        {'ref': 'i:202', 'name': 'Tin Ore', 'kind': 'goods',
         'itemID': 202, 'qty': 99999},
        {'ref': 'i:203', 'name': 'Silver Ore', 'kind': 'bogus',
         'itemID': 203, 'qty': 0},
        {'ref': 'i:204', 'name': 'Gold Ore', 'kind': 'goods',
         'itemID': 204, 'qty': True}])
    c, r = req(base, '/v1/boards/%s/roster' % B,
               {'chars': ['Smithy'], 'offers': goods_offers,
                'op': 'rst_goods'}, tok_s)
    check('goods roster publish -> 200', c == 200 and r.get('offers') == 4, r)
    c, r = req(base, '/v1/boards/%s/rosters' % B)
    by_ref = {o['ref']: o for o in r['rosters'][0]['offers']}
    check('goods offer keeps kind and qty',
          by_ref['i:201']['kind'] == 'goods'
          and by_ref['i:201'].get('qty') == 20, by_ref['i:201'])
    check('goods qty clamped at WRIT_MAX_QTY',
          by_ref['i:202']['kind'] == 'goods'
          and by_ref['i:202'].get('qty') == 9999, by_ref['i:202'])
    check('unknown kind falls back to craft and non-positive qty dropped',
          by_ref['i:203']['kind'] == 'craft'
          and 'qty' not in by_ref['i:203'], by_ref['i:203'])
    check('bool qty dropped on goods offer',
          by_ref['i:204']['kind'] == 'goods'
          and 'qty' not in by_ref['i:204'], by_ref['i:204'])
    # replace semantics: second publish overwrites, not appends
    c, r = req(base, '/v1/boards/%s/roster' % B,
               {'chars': ['Smithy'], 'offers': json.dumps(
                   [{'ref': 'r:333', 'name': 'Pick Lock',
                     'kind': 'service'}]), 'op': 'rst2'}, tok_s)
    c, r = req(base, '/v1/boards/%s/rosters' % B)
    check('republish replaces roster',
          r['rosters'][0]['offers'][0]['ref'] == 'r:333', r['rosters'])

    print('== writs v2: request lifecycle ==')
    c, r = req(base, '/v1/writs',
               {'b': B, 'to': 'uu-smith', 'toChar': 'Smithy',
                'fromChar': 'Buylin', 'ref': 'r:333', 'name': 'Pick Lock',
                'qty': 2, 'offer': 1200, 'mats': 'prepaid',
                'deliver': 'mail', 'note': 'two lockboxes',
                'op': 'w1'}, tok_u)
    check('writ post -> open', c == 200 and r['writ']['state'] == 'open',
          r)
    wid = r['writ']['id']
    check('writ addressed to crafter uuid',
          r['writ']['toUUID'] == 'uu-smith'
          and r['writ']['price'] == 1200, r['writ'])
    c, r = req(base, '/v1/writs', {'b': B, 'to': 'uu-nobody',
                                   'qty': 1, 'offer': 1, 'op': 'w2'},
               tok_u)
    check('writ to unknown install -> 404 crafter', c == 404, c)
    c, r = req(base, '/v1/writs', {'b': B, 'to': 'uu-smith', 'qty': 1,
                                   'offer': 1, 'op': 'w3'}, tok_s)
    check('writ to self -> 400', c == 400, c)
    # private inbox: the buyer sees out, smith sees in, neither sees
    # the other direction's writs
    c, r = req(base, '/v1/writs', tok=tok_u)
    check('buyer outbox holds the writ',
          any(w['id'] == wid for w in r['out']) and not r['in'], r)
    c, r = req(base, '/v1/writs', tok=tok_s)
    check('smith inbox holds the writ',
          any(w['id'] == wid for w in r['in']) and not r['out'], r)
    c, _ = req(base, '/v1/writs')
    check('unauthed inbox -> 401', c == 401, c)
    # negotiation: only the crafter quotes; price lands on the table
    c, _ = req(base, '/v1/writs/%s/wquote' % wid,
               {'price': 1500, 'op': 'q0'}, tok_u)
    check('customer cannot quote -> 403 crafter', c == 403, c)
    c, r = req(base, '/v1/writs/%s/wquote' % wid,
               {'price': 1500, 'op': 'q1'}, tok_s)
    check('crafter quotes -> quoted',
          c == 200 and r['writ']['state'] == 'quoted'
          and r['writ']['price'] == 1500, r)
    c, _ = req(base, '/v1/writs/%s/wship' % wid,
               {'op': 's0'}, tok_s)
    check('ship before agreement -> 409 state', c == 409, _)
    # arrangement handshake: crafter proposes the meet-place, buyer
    # attaches the prepaid-mats fingerprint — both inside wmeet, and
    # the accept can confirm the meet in the same op
    c, r = req(base, '/v1/writs/%s/wmeet' % wid,
               {'meet': 'SW trade square', 'op': 'm1'}, tok_s)
    check('crafter proposes meet', c == 200
          and r['writ']['meet'] == 'SW trade square', r)
    c, r = req(base, '/v1/writs/%s/wmeet' % wid,
               {'matsFp': 'fp:buylin:mats1', 'op': 'm2'}, tok_u)
    check('customer links mats fingerprint', c == 200
          and r['writ']['matsFp'] == 'fp:buylin:mats1', r)
    c, _ = req(base, '/v1/writs/%s/wmeet' % wid,
               {'meet': 'gatecrash', 'op': 'm3'}, tok_p)
    check('non-party wmeet -> 403 party', c == 403, c)
    c, _ = req(base, '/v1/writs/%s/wmeet' % wid,
               {'op': 'm4'}, tok_u)
    check('empty wmeet -> 400 payload', c == 400, c)
    c, r = req(base, '/v1/writs/%s/waccept' % wid,
               {'op': 'a1', 'meet': 'SW bank steps'}, tok_u)
    check('customer accepts quote -> agreed (meet confirmed)',
          c == 200 and r['writ']['state'] == 'agreed'
          and r['writ']['meet'] == 'SW bank steps'
          and r['writ']['matsFp'] == 'fp:buylin:mats1', r)
    # prepaid handshake, writ leg: crafter confirms the mats letter
    # landed — gated 'to' like wship; state stays agreed
    c, _ = req(base, '/v1/writs/%s/wmats' % wid, {'op': 'wm0'}, tok_u)
    check('customer cannot wmats -> 403', c == 403, c)
    c, r = req(base, '/v1/writs/%s/wmats' % wid, {'op': 'wm1'}, tok_s)
    check('crafter wmats -> matsGot',
          c == 200 and r['writ']['matsGot'] is True
          and r['writ']['state'] == 'agreed', r)
    c, r = req(base, '/v1/writs/%s/wship' % wid,
               {'cod': 1500, 'mailFrom': 'SmithAlt', 'op': 's1'}, tok_s)
    check('crafter ships COD -> shipped',
          c == 200 and r['writ']['state'] == 'shipped'
          and r['writ']['cod'] == 1500, r)
    c, _ = req(base, '/v1/writs/%s/wrecv' % wid, {'op': 'rc0'}, tok_s)
    check('crafter cannot confirm receipt -> 403', c == 403, c)
    c, r = req(base, '/v1/writs/%s/wrecv' % wid, {'op': 'rc1'}, tok_u)
    check('buyer confirms -> done + crafter stat',
          c == 200 and r['writ']['state'] == 'done', r)
    c, r = req(base, '/v1/boards/%s/rosters' % B)
    check('done writ raises writs_done',
          r['rosters'][0]['stats']['writs_done'] == 1,
          r['rosters'][0]['stats'])
    # decline path books the crafter's public decline counter
    c, r = req(base, '/v1/writs', {'b': B, 'to': 'uu-smith', 'qty': 1,
                                   'offer': 10, 'op': 'w4'}, tok_u)
    wid2 = r['writ']['id']
    c, r = req(base, '/v1/writs/%s/wdecline' % wid2, {'op': 'd1'}, tok_s)
    check('decline -> declined',
          c == 200 and r['writ']['state'] == 'declined', r)
    c, r = req(base, '/v1/boards/%s/rosters' % B)
    check('crafter decline counted',
          r['rosters'][0]['stats']['writs_declined'] == 1,
          r['rosters'][0]['stats'])
    c, _ = req(base, '/v1/writs/%s/wquote' % wid,
               {'price': 1, 'op': 'q9'}, tok_s)
    check('terminal writ rejects verbs -> 409', c == 409, c)

    print('== writs v2: cap releases expired requests without inbox reads ==')
    _, r = req(base, '/v1/register',
               {'name': 'extra', 'uuid': 'uu-extra', 'key': 'sekrit'})
    tok_extra = r['token']

    def post_writ(tok, to, op, **fields):
        return req(base, '/v1/writs',
                   {'b': 'WritCap-Test', 'to': to, 'qty': 1, 'offer': 1,
                    'op': op, **fields}, tok)

    now = int(time.time())
    expires = now + gs.WRIT_TTL_MIN
    with patch.object(gs, 'time', wraps=time) as clock:
        clock.time.return_value = now
        statuses = []
        for i in range(gs.WRIT_OPEN_CAP):
            c, r = post_writ(tok_u, 'uu-smith', 'cap-%d' % i,
                             expires=expires + (i != 0))
            statuses.append(c)
            if i == 0 and c == 200:
                ship_id = r['writ']['id']
                req(base, '/v1/writs/%s/waccept' % ship_id,
                    {'op': 'cap-accept'}, tok_u)
                c, r = req(base, '/v1/writs/%s/wship' % ship_id,
                           {'op': 'cap-ship'}, tok_s)
                check('cap setup ships first writ',
                      c == 200 and r['writ']['state'] == 'shipped', c)
        check('cap setup fills all writ slots',
              statuses == [200] * gs.WRIT_OPEN_CAP, statuses)

        for direction, tok, to in (('outbox', tok_u, 'uu-extra'),
                                   ('inbox', tok_extra, 'uu-smith')):
            clock.time.return_value = expires
            c, r = post_writ(tok, to, 'full-' + direction)
            check(direction + ' cap still counts shipped writ past deadline',
                  c == 429 and r == {'error': 'cap'}, f'{c} {r}')

        clock.time.return_value = expires + 1
        for direction, tok, to in (('outbox', tok_u, 'uu-extra'),
                                   ('inbox', tok_extra, 'uu-smith')):
            c, r = post_writ(tok, to, 'expired-' + direction)
            check(direction + ' cap releases expired writs at deadline',
                  c == 200 and r['writ']['state'] == 'open', f'{c} {r}')


if __name__ == '__main__':
    main(writ_inbox_only='--writ-inbox' in sys.argv)
