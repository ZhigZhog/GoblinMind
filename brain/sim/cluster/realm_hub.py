#!/usr/bin/env python3
"""realm_hub.py — the WoW server half of the mesh cluster sim.

In production the realm's chat service fans addon comms out to every
subscribed client (self-echo included) and whispers to their target
only. The in-process sim plays that role inside the World pump; this
service plays it across a real network so client drivers can live in
separate processes/containers.

Endpoints (all JSON):
  GET  /v1/health                          -> {ok}
  POST /v1/join    {client, chans:[...]}   — replace a client's channel set
  GET  /v1/members                         -> {chan: [clients]} (debug)
  POST /v1/wire    {from, msgs:[{msg,ctype,to,chan}]}
                 -> {seq} — CHANNEL fans out to current members of chan
                   INCLUDING the sender (real self-echo; the addon's
                   me-filter drops its own), WHISPER goes to `to` only,
                   CHAT:* records are stored but never delivered
  GET  /v1/wire?client=N&since=S           -> {seq, msgs:[...]} — the
                   client's ordered backlog (records were routed at
                   write time, so a late joiner sees no history)
  POST /v1/gate/{name} {armed: bool}
  GET  /v1/gate/{name}                     -> {armed} — race barrier:
                   orchestrator arms, every client fires together
  GET  /v1/log                             -> every routed record (verify)

Usage: realm_hub.py [port]   (default 8766)
State: in-memory — a realm keeps no history worth persisting.
"""
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Realm:
    def __init__(self):
        self.lock = threading.Lock()
        self.seq = 0
        self.members = {}          # chan -> set(clients)
        self.queues = {}           # client -> [record]
        self.log = []              # every routed record (verify/debug)
        self.gates = {}            # name -> bool

    def join(self, client, chans):
        with self.lock:
            for chans_ in self.members.values():
                chans_.discard(client)
            for ch in chans:
                self.members.setdefault(ch, set()).add(client)

    def route(self, sender, msgs):
        with self.lock:
            for m in msgs:
                self.seq += 1
                rec = {'seq': self.seq, 'from': sender,
                       'msg': m['msg'], 'ctype': m['ctype'],
                       'chan': m.get('chan')}
                self.log.append(dict(rec, to=m.get('to')))
                if m['ctype'] == 'CHANNEL':
                    for c in self.members.get(m.get('chan'), ()):
                        self.queues.setdefault(c, []).append(rec)
                elif m['ctype'] == 'WHISPER':
                    self.queues.setdefault(
                        m.get('to'), []).append(rec)
            return self.seq

    def poll(self, client, since):
        with self.lock:
            q = self.queues.get(client, [])
            out = [r for r in q if r['seq'] > since]
            return self.seq, out


REALM = Realm()


class Handler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}') if n else {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path == '/v1/health':
            return self._json(200, {'ok': True})
        if url.path == '/v1/members':
            return self._json(200, {c: sorted(m) for c, m in
                                    REALM.members.items()})
        if url.path == '/v1/wire':
            seq, out = REALM.poll(q.get('client', [''])[0],
                                  int(q.get('since', ['0'])[0]))
            return self._json(200, {'seq': seq, 'msgs': out})
        if url.path.startswith('/v1/gate/'):
            return self._json(200, {'armed': bool(REALM.gates.get(
                url.path.rsplit('/', 1)[1]))})
        if url.path == '/v1/log':
            return self._json(200, {'log': REALM.log})
        self._json(404, {'error': 'no route'})

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        body = self._body()
        if url.path == '/v1/join':
            REALM.join(body['client'], body.get('chans') or [])
            return self._json(200, {'ok': True})
        if url.path == '/v1/wire':
            seq = REALM.route(body['from'], body.get('msgs') or [])
            return self._json(200, {'seq': seq})
        if url.path.startswith('/v1/gate/'):
            REALM.gates[url.path.rsplit('/', 1)[1]] = bool(
                body.get('armed'))
            return self._json(200, {'ok': True})
        self._json(404, {'error': 'no route'})


if __name__ == '__main__':
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    srv = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    print('realm hub on :%d' % port)
    srv.serve_forever()
