#!/usr/bin/env python3
"""client_driver.py — one process = one WoW install + its watcher.

Boots the real addon files (Mesh/Orders/Writs/EvSync/Codec) in a lupa
runtime against sim/wow_stub.lua — the same stack test_mesh_sim
drives in-process — but with real boundaries:
  - goblin_server traffic goes over real HTTP to SERVER_URL
  - the addon chat channel is the realm hub at REALM_URL: captured
    _WIRE records are POSTed out, the client's backlog is polled back
    in as CHAT_MSG_ADDON events
  - the watcher pass (SV flush -> gb.process_* -> boards_pull -> emit
    -> "reload") runs on a WATCHER_EVERY cadence like the live 5s loop

Control surface (ThreadingHTTPServer on CONTROL_PORT):
  POST /act   {expr: "GM.Orders.Post", args: [...], at?: epoch}
              — schedule an addon call; at = synchronized race instant
              (the handler blocks until it runs, 15s cap)
  POST /watcher          — run one watcher pass now (orchestrated sync)
  GET  /state            — orders/writs/board views for verification
  GET  /wire             — this client's send log
  GET  /health

Env: CLIENT_NAME, SERVER_URL, REALM_URL, CONTROL_PORT, WORK_DIR,
     BOARDS (csv), REPO_ROOT (repo root — addons/ + brain/ live there),
     WATCHER_EVERY (secs, default 3), TICK (secs, default 0.1)
"""
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module

NAME = os.environ['CLIENT_NAME']
SERVER_URL = os.environ['SERVER_URL'].rstrip('/')
REALM = os.environ['REALM_URL'].rstrip('/')
CONTROL_PORT = int(os.environ['CONTROL_PORT'])
WORK_DIR = os.environ['WORK_DIR']
REPO_ROOT = os.environ.get('REPO_ROOT')
BOARDS = [b for b in os.environ.get('BOARDS', 'main').split(',') if b]
WATCHER_EVERY = float(os.environ.get('WATCHER_EVERY', '3'))
TICK = float(os.environ.get('TICK', '0.1'))

ROOT = os.path.join(REPO_ROOT, 'brain') if REPO_ROOT else \
    os.path.normpath(os.path.join(os.path.dirname(
        os.path.abspath(__file__)), '..'))
if REPO_ROOT:
    ROOT = os.path.join(REPO_ROOT, 'brain')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ADDON = os.path.normpath(os.path.join(ROOT, '..', 'addons',
                                      'GoblinMind')) if REPO_ROOT \
    else os.path.normpath(os.path.join(ROOT, '..', 'addons',
                                       'GoblinMind'))
STUB = os.path.join(ROOT, 'sim', 'wow_stub.lua')

LUA = import_module('lupa' + {
    'lua51': '.lua51', 'luajit21': '.luajit21', '': '',
}[os.environ.get('GOBLIN_SIM_LUA', '')])

import goblin_brain as gb  # noqa: E402


def http(url, body=None, headers=None, timeout=10, method=None):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type': 'application/json', **(headers or {})},
        method=method or ('POST' if body is not None else 'GET'))
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def ltab(c, obj):
    if isinstance(obj, dict):
        return c.lua.table_from({k: ltab(c, v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return c.lua.table_from([ltab(c, v) for v in obj])
    return obj


def to_py(o):
    """lupa table -> python (best effort; drops userdata)."""
    try:
        items = list(o.items())
    except (AttributeError, TypeError):
        return o if isinstance(o, (str, int, float, bool)) else None
    keys = [k for k, _ in items]
    if keys and all(isinstance(k, int) for k in keys):
        if keys == list(range(1, len(keys) + 1)):
            return [to_py(v) for _, v in items]
    return {k: to_py(v) for k, v in items}


class Client:
    """Mirrors test_mesh_sim.Client's boot + boundaries — the deltas
    are transport (realm hub over HTTP) and clock (real wall time)."""

    def __init__(self):
        self.root = os.path.join(WORK_DIR, 'wow', NAME)
        self.dir = os.path.join(self.root, 'WTF', 'Account', NAME,
                                'SavedVariables')
        os.makedirs(self.dir, exist_ok=True)
        self.state_path = os.path.join(WORK_DIR, 'state_%s.json' % NAME)
        self.book_path = os.path.join(WORK_DIR, 'book_%s.json' % NAME)
        self.feeds_path = os.path.join(WORK_DIR, 'feeds_%s.json' % NAME)
        self.out = os.path.join(WORK_DIR, 'out', NAME + '_Data.lua')
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        with open(self.feeds_path, 'w') as fh:
            json.dump({'backend': {'url': SERVER_URL, 'boards': BOARDS,
                                   'boards_poll_minutes': 2,
                                   'name': NAME}}, fh)

        # watcher-side module paths — process-private by construction
        bdir = os.path.join(WORK_DIR, 'brain_' + NAME)
        os.makedirs(bdir, exist_ok=True)
        gb.API_STATE_PATH = self.state_path
        gb.API_BOOK_PATH = self.book_path
        gb.FEEDS_PATH = self.feeds_path
        gb.HIST_PATH = os.path.join(bdir, 'book_history.json')
        gb.HIST_DAILY_PATH = os.path.join(bdir, 'book_daily.json')
        gb.SALES_PATH = os.path.join(bdir, 'sale_events.json')
        gb.FILED_PATH = os.path.join(bdir, 'filed_bugs.json')
        gb.ML_MODELS_PATH = os.path.join(bdir, 'ml_models.json')

        self.lua = LUA.LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(open(STUB, encoding='utf-8').read())
        self.g = self.lua.globals()
        self.g._NAME = NAME
        self.g._NOW.t = int(time.time())
        for fn in ('Core/Codec.lua', 'Core/EvSync.lua', 'Model/Mesh.lua',
                   'Model/Orders.lua', 'Model/Writs.lua'):
            with open(os.path.join(ADDON, fn), encoding='utf-8') as fh:
                self.lua.execute(fh.read(), 'GoblinMind', self.g.GM,
                                 name='@' + fn)
        self.lua.execute(
            'function _SEED_BOOK(scope, t, items)\n'
            '  GoblinMindSettings.books = GoblinMindSettings.books'
            ' or {}\n'
            '  GoblinMindSettings.books[scope] = {t=t, items=items}\n'
            'end\n')
        self.since = 0
        self.last_join = None
        self.registered = False

        # scheduled control actions: (due, id, expr, args, event, box)
        self._acts = []
        self._act_seq = 0
        self._lock = threading.Lock()

    # -- lua plumbing --
    def sync_now(self):
        self.g._NOW.t = max(float(self.g._NOW.t),
                            float(int(time.time())))

    def fire_login(self):
        self.g.fire_event('PLAYER_LOGIN')

    def flush_wire(self):
        w = self.g._WIRE
        out = [{'msg': w[i].msg, 'ctype': w[i].ctype,
                'to': w[i].to, 'chan': w[i].chan}
               for i in range(1, len(w) + 1)]
        self.lua.execute('_WIRE = {}')
        return out

    def joined_set(self):
        j = self.g._JOINED
        out = []
        for k, v in j.items():
            if v:
                out.append(k)
        return sorted(out)

    def deliver(self, msg, ctype, sender):
        self.g.fire_event('CHAT_MSG_ADDON', 'GoblinMind',
                          msg, ctype, sender)

    # -- file boundary / watcher pass (the live 5s loop, compressed) --
    def sv_write(self):
        p = os.path.join(self.dir, 'GoblinMind.lua')
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(self.g.SerSV())
        return p

    def watcher(self):
        self.sync_now()
        self.sv_write()
        if not self.registered:
            gb._install_uuid()
            gb._backend_register(gb._backend_cfg())
            self.registered = True
        else:
            gb._install_uuid()
        gb.process_orders(None, self.root)
        gb.process_writs(None, self.root)
        gb.process_relay(None, self.root)
        gb.process_board_reqs(None, self.root)
        gb.process_board_refresh(None, self.root)
        gb.boards_pull()
        self.emit()

    def emit(self):
        if not os.path.exists(self.out):
            gb.write_db({'generated': int(time.time()), 'feed': 'sim',
                         'backend': {}, 'boards': {},
                         'orderResults': {}, 'rosters': {},
                         'writs': {}, 'writResults': {},
                         'relayResults': {}, 'items': {},
                         'realms': {}}, self.out)
        gb._patch_boards_emit([self.out])
        self.reload()

    def reload(self):
        if os.path.exists(self.out):
            with open(self.out, encoding='utf-8') as fh:
                self.lua.execute(fh.read())

    def upload(self):
        """The live upload leg of the watcher loop — local books push
        newest-wins to the backend (delta_record happens server-side)."""
        tabs = gb.load_sv_tables(self.sv_write(), ('GoblinMindSettings',))
        books = (tabs.get('GoblinMindSettings') or {}).get('books') or {}
        if not books:
            return {'uploaded': 0}
        gb.backend_upload_books({s: [b] for s, b in books.items()})
        return {'uploaded': sum(len(v) for v in books.values())}

    # -- control scheduling --
    def schedule(self, expr, args, at):
        with self._lock:
            self._act_seq += 1
            act = {'id': self._act_seq, 'due': at or time.time(),
                   'expr': expr, 'args': args,
                   'event': threading.Event(), 'box': {}}
            self._acts.append(act)
            return act

    def run_due_acts(self):
        now = time.time()
        with self._lock:
            due = [a for a in self._acts if a['due'] <= now]
            self._acts = [a for a in self._acts if a['due'] > now]
        for a in due:
            try:
                # '!method' = python-side driver fn (watch/upload);
                # otherwise a dotted path into the lua globals
                if a['expr'].startswith('!'):
                    res = getattr(self, a['expr'][1:])(
                        *(a['args'] or []))
                else:
                    fn = self.g
                    for part in a['expr'].split('.'):
                        fn = fn[part]
                    res = fn(*[ltab(self, x) for x in (a['args'] or [])])
                a['box'] = {'ok': True, 'result': to_py(res)}
            except Exception as exc:  # report, don't die — probes included
                a['box'] = {'ok': False, 'error': str(exc)}
            finally:
                a['event'].set()

    def tick(self):
        """One main-loop step: clock + tasks + acts + wire both ways."""
        self.sync_now()
        self.g.run_due()
        self.run_due_acts()
        msgs = self.flush_wire()
        if msgs:
            http(REALM + '/v1/wire', {'from': NAME, 'msgs': msgs})
        joined = self.joined_set()
        if joined != self.last_join:
            http(REALM + '/v1/join', {'client': NAME, 'chans': joined})
            self.last_join = joined
        r = http(REALM + '/v1/wire?client=%s&since=%d'
                 % (NAME, self.since))
        self.since = r['seq']
        for m in r['msgs']:
            self.deliver(m['msg'], m['ctype'], m['from'])

    # -- read views for verification --
    def state(self):
        out = {'name': NAME, 'joined': self.joined_set(),
               'boards': {}, 'writs': None}
        OR = self.g.GM.Orders
        for b in BOARDS:
            try:
                rows = to_py(OR.Orders(b)) or []
                out['boards'][b] = rows
            except Exception:
                out['boards'][b] = None
        try:
            out['writs'] = to_py(self.g.GM.Writs.Writs())
        except Exception:
            pass
        st = self.state_backend()
        out['install_id'] = st.get('backend_install_id')
        out['install_uuid'] = st.get('install_uuid')
        return out

    def state_backend(self):
        try:
            with open(self.state_path) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}


CLIENT = Client()


class Control(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == '/health':
            return self._json(200, {'ok': True, 'name': NAME})
        if self.path == '/state':
            try:
                return self._json(200, CLIENT.state())
            except Exception as exc:
                return self._json(500, {'error': str(exc)})
        if self.path == '/wire':
            return self._json(200, {
                'log': to_py(CLIENT.g._SEND_LOG)})
        self._json(404, {'error': 'no route'})

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = json.loads(self.rfile.read(n) or b'{}') if n else {}
        if self.path == '/act':
            act = CLIENT.schedule(body['expr'], body.get('args'),
                                  body.get('at'))
            if act['event'].wait(timeout=15):
                return self._json(200, act['box'])
            return self._json(202, {'ok': None, 'pending': act['id']})
        if self.path == '/watcher':
            try:
                CLIENT.watcher()
                return self._json(200, {'ok': True})
            except Exception as exc:
                return self._json(500, {'ok': False, 'error': str(exc)})
        if self.path == '/login':
            CLIENT.fire_login()
            return self._json(200, {'ok': True})
        self._json(404, {'error': 'no route'})


def main():
    srv = ThreadingHTTPServer(('0.0.0.0', CONTROL_PORT), Control)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print('[%s] control on :%d -> server %s realm %s'
          % (NAME, CONTROL_PORT, SERVER_URL, REALM), flush=True)
    CLIENT.fire_login()
    last_watch = 0.0
    while True:
        t0 = time.time()
        try:
            CLIENT.tick()
            if t0 - last_watch >= WATCHER_EVERY:
                last_watch = t0
                CLIENT.watcher()
        except Exception as exc:
            print('[%s] tick error: %r' % (NAME, exc), flush=True)
        dt = time.time() - t0
        if dt < TICK:
            time.sleep(TICK - dt)


if __name__ == '__main__':
    main()
