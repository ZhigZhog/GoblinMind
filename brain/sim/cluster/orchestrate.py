#!/usr/bin/env python3
"""orchestrate.py — multi-process mesh sim: the pieces the in-process
harness can't exercise.

Spawns the REAL pieces as separate OS processes (local mode) talking
over real HTTP — the same processes docker-compose runs in-cluster:

    realm_hub.py       — the WoW server (chat channel + race gates)
    goblin_server.py   — the real mesh backend (sqlite + threads)
    client_driver.py   — x N, each a lupa runtime with the unmodified
                         addon + a watcher pass on a real cadence

The in-process sim proves protocol logic; this proves it survives
concurrency: simultaneous claims on one order, fill-vs-release,
upload storms, verb-gate races — the bugs that only appear when the
server is genuinely shared.

Scenarios:
    boot          — N installs register + join the channels
    claim-race    — K crafters claim one order's pool at one instant
    fill-release  — poster fill vs crafter release on the same commit
    upload-storm  — every client uploads a book at one instant
    writ-flow     — request/quote/accept/ship/recv across the network
    invariants    — server-side consistency sweep (always last)

Usage:
    python brain/sim/cluster/orchestrate.py --clients 5
    python brain/sim/cluster/orchestrate.py --clients 5 --attach
         (skip spawning: talk to a running compose cluster)
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BRAIN = os.path.normpath(os.path.join(HERE, '..', '..'))

FAILURES = []


def check(name, cond, detail=''):
    print(('  ok  ' if cond else 'FAIL  ') + name +
          (f' - {detail}' if not cond else ''))
    if not cond:
        FAILURES.append(name)


def http(url, body=None, timeout=10, method=None, raw=False):
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json'},
            method=method or ('POST' if body is not None else 'GET'))
        r = urllib.request.urlopen(req, timeout=timeout)
        return json.load(r) if not raw else r.read()
    except Exception as exc:
        return {'_err': str(exc)}


def wait_for(name, pred, timeout=30, every=0.4):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(every)
    check(f'wait_for {name}', False, f'timeout after {timeout}s')
    return None


def _free_port():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Cluster:
    """Fresh ports every spawn — a stale listener from a previous
    run can never impersonate this run's realm/server again."""
    def __init__(self, n, work=None, attach=False,
                 realm_port=None, server_port=None):
        self.n = n
        self.attach = attach
        self.work = work or tempfile.mkdtemp(prefix='gmcluster-')
        realm_port = realm_port or _free_port()
        server_port = server_port or _free_port()
        control_ports = [_free_port() for _ in range(n)]
        self.realm = f'http://127.0.0.1:{realm_port}'
        self.server = f'http://127.0.0.1:{server_port}'
        self.realm_port, self.server_port = realm_port, server_port
        self.names = [f'C{i+1}' for i in range(n)]
        self.control = {self.names[i]: f'http://127.0.0.1:{control_ports[i]}'
                        for i in range(n)}
        if attach:
            # compose mode: addresses come from the environment —
            # CONTROL_FMT is a format string with {i} (1-based) so a
            # --scale'd client service's predictable hostnames work.
            # Client NAMES are whatever the drivers report — discovered
            # via /health, never assumed (scaled containers can't
            # learn their own index)
            self.realm = os.environ.get('REALM_URL', self.realm)
            self.server = os.environ.get('SERVER_URL', self.server)
            fmt = os.environ.get('CONTROL_FMT',
                                 'http://client-{i}:9200')
            self._control_urls = [
                os.environ.get(f'CONTROL_{i+1}', fmt.format(i=i + 1))
                for i in range(n)]
            self.control = {}
            self.names = []
        self.procs = []

    def spawn(self):
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        logs = os.path.join(self.work, 'logs')
        os.makedirs(logs, exist_ok=True)

        def run(name, argv, extra_env):
            e = dict(env, **extra_env)
            fh = open(os.path.join(logs, name + '.log'), 'w',
                      encoding='utf-8')
            self.procs.append(subprocess.Popen(argv, env=e,
                                               stdout=fh,
                                               stderr=subprocess.STDOUT))

        # cfg must exist BEFORE the server boots: no config file at
        # startup means loopback-only bind AND no admin key
        with open(os.path.join(self.work, 'goblin_server.json'),
                  'w') as fh:
            json.dump({'admin_key': 'sim-key',
                       'bind': '127.0.0.1'}, fh)
        run('realm', [sys.executable,
                      os.path.join(HERE, 'realm_hub.py'),
                      str(self.realm_port)], {})
        run('server', [sys.executable,
                       os.path.join(BRAIN, 'goblin_server.py'),
                       str(self.server_port)],
            {'GOBLIN_DB_PATH': os.path.join(self.work, 'backend.db'),
             'GOBLIN_CFG_PATH': os.path.join(self.work,
                                             'goblin_server.json')})
        for name, url in self.control.items():
            port = url.rsplit(':', 1)[1]
            run(name, [sys.executable,
                       os.path.join(HERE, 'client_driver.py')],
                {'CLIENT_NAME': name, 'SERVER_URL': self.server,
                 'REALM_URL': self.realm, 'CONTROL_PORT': port,
                 'WORK_DIR': os.path.join(self.work, name),
                 'REPO_ROOT': os.path.normpath(
                     os.path.join(BRAIN, '..')),
                 'WATCHER_EVERY': '1.5'})

    def stop(self):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    def healthy(self):
        ok = http(self.realm + '/v1/health').get('ok') and \
            http(self.server + '/v1/health').get('ok')
        if not ok:
            return False
        urls = getattr(self, '_control_urls', None) \
            or list(self.control.values())
        all_up = True
        for url in urls:
            h = http(url + '/health', timeout=2)
            if not h.get('ok'):
                all_up = False
                continue
            if self.attach and h.get('name'):
                self.control[h['name']] = url
        if self.attach:
            self.names = list(self.control)
        return all_up and len(self.control) >= self.n

    # -- control helpers --
    def act(self, client, expr, args=None, at=None):
        return http(self.control[client] + '/act',
                    {'expr': expr, 'args': args or [], 'at': at})

    def watcher(self, client):
        return http(self.control[client] + '/watcher', {})

    def state(self, client):
        return http(self.control[client] + '/state')

    def boards(self, board='main'):
        return http(self.server + f'/v1/boards/{board}/orders?all=1')

    def admin(self, path, body=None):
        return http_admin(self.server, path, body)


def http_admin(server, path, body=None):
    req = urllib.request.Request(
        server + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'X-Admin-Key': 'sim-key',
                 'Content-Type': 'application/json'},
        method='POST' if body is not None else 'GET')
    try:
        return json.load(urllib.request.urlopen(req, timeout=10))
    except Exception as exc:
        return {'_err': str(exc)}


# ================================================================
# scenarios
# ================================================================

def s_boot(c):
    print('== boot: installs register, channels join')

    def joined(chan):
        m = http(c.realm + '/v1/members').get(chan, [])
        return m if len(m) == c.n else None

    members = wait_for('all clients joined goblinmindx',
                       lambda: joined('goblinmindx'), timeout=30)
    check('all clients joined goblinmindx',
          bool(members), members)
    wj = http(c.realm + '/v1/members').get('goblinwritx', [])
    check('all clients joined goblinwritx', len(wj) == c.n,
          f'{len(wj)}/{c.n}')

    def installs():
        # /v1/health is open; the admin API is loopback-only by
        # design (a container caller is never loopback)
        return (http(c.server + '/v1/health').get('installs')
                or None)

    inst = wait_for('installs registered',
                    lambda: (installs() or []) if len(
                        installs() or []) >= c.n else None, timeout=30)
    check('server sees every install',
          isinstance(inst, list) and len(inst) >= c.n,
          f'{len(inst) if isinstance(inst, list) else 0}/{c.n}')


def s_claim_race(c):
    print('== claim-race: K crafters, one pool, one instant')
    poster, crafters = c.names[0], c.names[1:]
    c.act(poster, 'GM.Orders.Post', ['main', 5518, 10, 500, 86400])
    c.watcher(poster)

    def order_id():
        for r in c.boards().get('orders', []):
            if r.get('itemID') == 5518:
                return r['id']
    oid = wait_for('order visible server-side', order_id)
    if not oid:
        return
    at = time.time() + 1.5
    results = {}
    for cr in crafters:
        results[cr] = c.act(cr, 'GM.Orders.Claim',
                            ['main', oid, 4], at=at)
    for cr in crafters:
        c.watcher(cr)
    c.watcher(poster)
    def settled():
        o = c.boards().get('orders') or []
        return o and o[0].get('remaining', 99) < 10

    wait_for('claims settled', settled, timeout=15)
    o = c.boards().get('orders', [{}])[0]
    held = o.get('qtyTotal', 0) - (o.get('qtyFilled', 0) or 0) \
        - (o.get('remaining', 0) or 0)
    pool = (o.get('qtyFilled', 0) or 0) + held
    check('pool never over-allocated under race',
          pool <= 10, f'filled+held={pool} of 10')
    check('at least one claim won',
          pool > 0, f'pool={pool}')
    check('order still consistent state', o.get('state') == 'open',
          o.get('state'))
    for cr in crafters:
        st = c.state(cr)
        rows = (st.get('boards') or {}).get('main')
        check(f'{cr} serves a board view', isinstance(rows, list),
              type(rows).__name__)


def s_fill_release_race(c):
    print('== fill-release race: poster fill vs crafter release')
    poster, crafter = c.names[0], c.names[1]
    c.act(poster, 'GM.Orders.Post', ['main', 5519, 8, 300, 86400])
    c.watcher(poster)
    def find_order():
        for r in c.boards().get('orders', []):
            if r.get('itemID') == 5519:
                return r['id']
    oid = wait_for('second order live', find_order)
    if not oid:
        return
    c.act(crafter, 'GM.Orders.Claim', ['main', oid, 5])
    c.watcher(crafter)

    def find_commit():
        for r in c.boards().get('orders', []):
            for cm in r.get('commits') or []:
                if cm.get('state') == 'active':
                    return cm['id']
    cid = wait_for('commit live', find_commit)
    if not cid:
        return
    at = time.time() + 1.5
    c.act(poster, 'GM.Orders.Fill', ['main', oid, 5, cid], at=at)
    c.act(crafter, 'GM.Orders.Release', ['main', cid, oid], at=at)
    c.watcher(poster)
    c.watcher(crafter)
    time.sleep(1)
    o = [r for r in c.boards().get('orders', []) if r.get('id') == oid]
    if not o:
        check('order survives race', False, 'missing')
        return
    o = o[0]
    held = o.get('qtyTotal', 0) - (o.get('qtyFilled', 0) or 0) \
        - (o.get('remaining', 0) or 0)
    pool = (o.get('qtyFilled', 0) or 0) + held
    check('fill+release race keeps pool consistent',
          pool <= 8, f'filled+held={pool} of 8')


def s_upload_storm(c):
    print('== upload-storm: every install pushes a book at once')
    scope = 'Storm-Alliance'
    for i, name in enumerate(c.names):
        c.act(name, '_SEED_BOOK', [scope, int(time.time()) - i,
                                 {'9000%d' % i: {'mb': 100 + i}}])
    at = time.time() + 1.0
    for name in c.names:
        c.act(name, '!upload', [], at=at)
    def merged():
        b = http(c.server + f'/v1/book?scope={scope}')
        return b if len((b.get('items') or {})) >= c.n else None
    ok = wait_for('merged book serves every item', merged, timeout=20)
    check('storm merged %d installs' % c.n, bool(ok),
          f"items={len((ok or {}).get('items') or {})}")


def s_writ_flow(c):
    print('== writ-flow across the wire: request->quote->accept->ship->recv')
    if c.n < 2:
        return
    a, b = c.names[0], c.names[1]
    bu = c.state(b).get('install_uuid')
    check('crafter uuid known', bool(bu), bu)
    if not bu:
        return
    c.act(a, 'GM.Writs.Request', ['main', bu, b,
                                {'ref': 'k:1', 'name': 'Lockpick',
                                 'qty': 1, 'offer': 500,
                                 'deliver': 'trade'}])
    c.watcher(a)
    def inbox_wid():
        for w in (c.state(b).get('writs') or {}).get('inb') or []:
            return w.get('id')
    wid = wait_for('writ in crafter inbox', inbox_wid, timeout=20)
    if not wid:
        return
    c.watcher(b)
    steps = [
        (b, 'wquote', {'price': 800}),
        (a, 'waccept', None),
        (b, 'wship', None),
        (a, 'wrecv', None),
    ]
    for who, verb, fields in steps:
        c.act(who, 'GM.Writs.Act', [verb, wid, fields])
        c.watcher(who)
        time.sleep(0.4)
    final = wait_for('writ done', lambda: [
        w for w in ((c.state(a).get('writs') or {}).get('out') or [])
        if w.get('state') == 'done'] or None, timeout=20)
    check('writ lifecycle converges to done over real transport',
          bool(final))


def s_invariants(c):
    print('== invariant sweep')
    o = c.boards().get('orders') or []
    bad = [r for r in o
           if (r.get('qtyFilled', 0) or 0)
           + ((r.get('qtyTotal', 0) or 0)
              - (r.get('qtyFilled', 0) or 0)
              - (r.get('remaining', 0) or 0))
           > (r.get('qtyTotal', 0) or 0)]
    check('no order over-allocated', not bad, bad[:1])
    health = http(c.server + '/v1/health')
    inst = health.get('installs') or []
    check('every client visible in health', len(inst) >= c.n,
          f'{len(inst)}/{c.n}')
    check('server still healthy', bool(health.get('ok')))


SCENARIOS = [('boot', s_boot), ('claim-race', s_claim_race),
             ('fill-release', s_fill_release_race),
             ('upload-storm', s_upload_storm), ('writ-flow', s_writ_flow),
             ('invariants', s_invariants)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--clients', type=int, default=5)
    ap.add_argument('--attach', action='store_true',
                    help='talk to a running cluster (compose) — do not spawn')
    ap.add_argument('--keep', action='store_true',
                    help='leave processes running at the end')
    ap.add_argument('--scenario', help='run only one scenario')
    args = ap.parse_args()

    c = Cluster(args.clients, attach=args.attach)
    if not args.attach:
        c.spawn()
        print(f'cluster spawned: realm :{c.realm_port}, '
              f'server :{c.server_port}, {args.clients} clients')
    try:
        if not wait_for('cluster healthy', c.healthy, timeout=60):
            print('cluster never came healthy — see', c.work)
            return 2
        print('cluster healthy\n')
        for name, fn in SCENARIOS:
            if args.scenario and name != args.scenario:
                continue
            fn(c)
        print(f'\n{"GREEN" if not FAILURES else "FAILED"}: '
              f'{len(FAILURES)} failure(s)')
        return 1 if FAILURES else 0
    finally:
        if not args.keep and not args.attach:
            c.stop()


if __name__ == '__main__':
    sys.exit(main())
