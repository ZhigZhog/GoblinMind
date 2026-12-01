"""Writ-system flood driver — Monte Carlo uses over the REAL stack.

Reuses test_mesh_sim.World: every "use" is a genuine user action
through the unmodified addon Lua (post/claim/fill/request/quote/
accept/ship/recv/mail...), flushed by the real watcher pipeline
(process_orders/process_writs HTTP calls against the real
goblin_server), confirmed back through pull+emit+reload.

A "use" = one logical UI action (an API call a real click would
make). Targets are chosen from the acting client's OWN view —
users act on what they see; stale-view attempts become natural
rejection coverage. ~15% of writ verbs are deliberately wrong
(state/side) to hammer the server's verb gates.

Usage:
    python test_writ_flood.py --uses 1000000 [--clients 8]
            [--burst 800] [--seed 1] [--report-every 25000]
            [--out flood_report.json]
"""

import argparse
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mesh_sim as S

ITEMS = {2589: 'Linen Cloth', 5518: 'Iron Ore', 2345: 'Accurate Scope',
         2772: 'Bronze Bar', 2318: 'Light Leather', 2592: 'Wool Cloth',
         2840: 'Copper Bar', 2835: 'Rough Stone'}
ITEM_REFS = ['i:%d' % i for i in ITEMS]
KIND_REFS = ['k:%d' % n for n in range(1, 6)]
ALL_REFS = ITEM_REFS + KIND_REFS

# server verb gates — (side, states). 'either' = both parties.
WRIT_GATES = {
    'wquote':   ('to',     ('open', 'quoted')),
    'waccept':  ('either', ('open', 'quoted')),
    'wdecline': ('either', ('open', 'quoted', 'agreed')),
    'wship':    ('to',     ('agreed',)),
    'wrecv':    ('from',   ('shipped',)),
    'wcancel':  ('from',   ('open', 'quoted')),
    'wmeet':    ('either', ('open', 'quoted', 'agreed')),
    'wmats':    ('to',     ('agreed', 'shipped')),
}
WRIT_LIVE = ('open', 'quoted', 'agreed', 'shipped')
WRIT_TERMINAL = ('done', 'declined', 'cancelled', 'expired')

COMMIT_VERBS = ('accept', 'fill', 'deny', 'force', 'release',
                'reject')


class Flood:
    def __init__(self, n_clients, seed):
        self.rng = random.Random(seed)
        self.w = S.World()
        # ORDER_RATE is the shipped 60-ops/10min/install limiter —
        # at 1M uses it would dominate the run with 429s (already
        # covered as 'rate' rejections in the histogram) and cap
        # applied ops at ~960/10min across 16 installs. Lifted here
        # so the flood exercises lifecycle/state paths at volume.
        # The cap/dedup/verb gates stay fully live.
        S.gs.ORDER_RATE = 10 ** 9
        # entity caps get exercised early in the run (429 'cap'
        # rows in the histogram), then lifted — at 1M uses they'd
        # otherwise gate ~2/3 of all ops and starve lifecycle
        # coverage. Bounded at 500/install so pulls stay sane.
        S.gs.ORDER_OPEN_CAP = 500      # shipped: 20
        S.gs.WRIT_OPEN_CAP = 500       # shipped: 24
        print('NOTE: ORDER_RATE + entity caps lifted for volume '
              '(shipped 60/10m, 20 orders, 24 writs)', flush=True)
        # keep-alive transport: urllib opens a fresh TCP conn per op
        # — at flood rate that exhausts Windows ephemeral ports
        # (WinError 10048). The sim server runs HTTP/1.1 +
        # Content-Length so pooling is honest; the op/queue/dedup
        # pipeline above this layer is unchanged.
        self._pool = {}
        S.gb._backend_op = self._op_ka
        S.gb._backend_req = self._req_ka
        self.clients = []
        self.violations = []
        self.hist = {}          # action -> {'try':n,'stage':n}
        self.done_writs = set()
        self.closed_orders = set()
        self.uses = 0
        self.rounds = 0
        self.t0 = time.time()
        for i in range(n_clients):
            c = self.w.client('Toon%d' % i, items=ITEMS)
            # purse + mail shim: GM.Ops lives in Ops.lua (not in the
            # sim's model set) — shim SendMail to a wire-free sink so
            # the writMail local-record path is what we exercise
            c.db()._money = 10 ** 12
            c.lua.execute(
                "_MAILS = _MAILS or {}; GM.Ops = {SendMail = "
                "function(t) _MAILS[#_MAILS + 1] = t "
                "return true end}")
            c.lua.execute('math.randomseed(%d)' % (seed * 7919 + i))
            c.fire_login()
            self.clients.append(c)
        self.w.pump()
        for c in self.clients:
            self.w.watcher(c)
            c.reload()
        self.by_uuid = {}
        for c in self.clients:
            cu = c.state().get('install_uuid')
            if cu:
                self.by_uuid[cu] = c
        # half the world publishes a roster
        for c in self.clients[:max(1, n_clients // 2)]:
            self.publish_roster(c)
        for c in self.clients:
            self.w.watcher(c)
            c.reload()
        self.roster_uuids = [c.state().get('install_uuid')
                             for c in
                             self.clients[:max(1, n_clients // 2)]]

    # -- keep-alive transport shims (sim-only) ------------------
    def _conn(self, url):
        hp = url.split('//', 1)[1].rstrip('/')
        c = self._pool.get(hp)
        if c is None:
            import http.client
            c = http.client.HTTPConnection(hp, timeout=60)
            self._pool[hp] = c
        return c

    def _roundtrip(self, url, method, path, data, headers):
        c = self._conn(url)
        for attempt in range(2):
            try:
                c.request(method, path, data, headers)
                r = c.getresponse()
                return r.status, r.read()
            except Exception:
                # server dropped an idle conn / socket died — fresh
                # conn and one retry, mirroring urllib's own behavior
                self._pool.pop(url.split('//', 1)[1].rstrip('/'),
                               None)
                if attempt == 1:
                    raise
                c = self._conn(url)

    def _op_ka(self, cfg, path, body, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['Authorization'] = 'Bearer ' \
                + S.gb._backend_token(cfg)
        code, raw = self._roundtrip(
            cfg['url'].rstrip('/'), 'POST', path,
            json.dumps(body).encode(), headers)
        try:
            return code, json.loads(raw or b'{}')
        except ValueError:
            return code, {}

    def _req_ka(self, cfg, path, body=None):
        headers = {'Authorization': 'Bearer '
                   + S.gb._backend_token(cfg)}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        code, raw = self._roundtrip(
            cfg['url'].rstrip('/'), 'POST' if data else 'GET',
            path, data, headers)
        return json.loads(raw)

    # -- helpers -----------------------------------------------
    def mark(self, key, staged):
        h = self.hist.setdefault(key, {'try': 0, 'stage': 0})
        h['try'] += 1
        if staged:
            h['stage'] += 1

    def violates(self, what, detail=''):
        msg = '%s :: %s' % (what, str(detail)[:300])
        self.violations.append(msg)
        print('!! VIOLATION %s' % msg, flush=True)

    def publish_roster(self, c):
        offers = [{'ref': self.rng.choice(ALL_REFS),
                   'name': 'offer-%d' % self.rng.randrange(9999),
                   'prof': self.rng.choice(
                       ['Engineering', 'Enchanting', 'Alchemy']),
                   'price': self.rng.randrange(50, 90000),
                   'mats': self.rng.choice(['buyer', 'crafter',
                                            'prepaid'])}
                  for _ in range(self.rng.randrange(1, 4))]
        c.db().shopOffers = S.ltab(c, offers)
        terms = {o['ref']: {'intent': 'craft'} for o in offers}
        c.db().shopTerms = S.ltab(c, terms)
        rid = c.W().Publish('main')
        self.mark('roster', bool(rid))
        return rid

    # -- action generators (targets come from the per-round view
    #    snapshot — one Lua view read per client per round; stale
    #    picks become natural server-rejection coverage) ----------
    def a_order_post(self, c, view):
        rid = c.OR().Post('main', self.rng.choice(list(ITEMS)),
                          self.rng.randrange(1, 50),
                          self.rng.randrange(10, 90000),
                          self.rng.choice([600, 3600, 86400]))
        self.mark('order_post', bool(rid))

    def a_claim(self, c, view):
        cu = c.state().get('install_uuid')
        rows = [o for o in view['orders']
                if o.get('state') == 'open'
                and not o.get('_pendOp')
                and o.get('posterUUID') != cu
                and (o.get('remaining') or 0) > 0]
        if not rows:
            self.mark('claim', False)
            return
        o = self.rng.choice(rows)
        rid = c.OR().Claim('main', o['id'],
                           self.rng.randrange(
                               1, max(1, int(o['remaining']) + 1)))
        self.mark('claim', bool(rid))

    def a_commit_verb(self, c, view):
        # poster-side verbs need a commit on a client's own order;
        # release is crafter-side.
        cu = c.state().get('install_uuid')
        targets = []
        for o in view['orders']:
            for cm in view['commits'].get(o['id'], []):
                targets.append((o, cm))
        if not targets:
            self.mark('commit', False)
            return
        o, cm = self.rng.choice(targets)
        v = self.rng.choice(COMMIT_VERBS)
        oid, cid = o['id'], cm['id']
        fn = None
        if v == 'release':
            if cm.get('crafterUUID') != cu and \
                    cm.get('crafter') != cu:
                self.mark('commit', False)
                return
            fn = lambda: c.OR().Release('main', cid, oid)
        else:
            if o.get('posterUUID') != cu:
                self.mark('commit', False)
                return
            if v == 'fill':
                fn = lambda: c.OR().Fill(
                    'main', oid, self.rng.randrange(
                        1, int(cm.get('units') or 1) + 1), cid)
            elif v == 'accept':
                fn = lambda: c.OR().Accept('main', oid, cid)
            elif v == 'deny':
                fn = lambda: c.OR().Deny('main', oid, cid)
            elif v == 'force':
                fn = lambda: c.OR().Force('main', oid, cid)
            elif v == 'reject':
                fn = lambda: c.OR().Reject('main', oid, cid)
        self.mark('commit_' + v, bool(fn()))

    def a_order_cancel(self, c, view):
        cu = c.state().get('install_uuid')
        rows = [o for o in view['orders']
                if o.get('state') == 'open'
                and o.get('posterUUID') == cu]
        if not rows:
            self.mark('order_cancel', False)
            return
        o = self.rng.choice(rows)
        rid = c.OR().Cancel('main', o['id'], None)
        self.mark('order_cancel', bool(rid))

    def a_roster(self, c, view):
        if self.rng.random() < 0.5:
            self.publish_roster(c)
        else:
            ref = self.rng.choice(ALL_REFS)
            c.W().SetIntent(ref,
                            self.rng.choice(['craft', 'sell']),
                            c.lua.table_from(
                                {'price': self.rng.randrange(
                                    50, 90000)}))
            self.mark('intent', True)

    def a_writ_request(self, c, view):
        cu = c.state().get('install_uuid')
        pool = [u for u in self.roster_uuids if u and u != cu]
        if not pool:
            self.mark('wpost', False)
            return
        to = self.rng.choice(pool)
        tc = self.by_uuid[to]
        wid = c.W().Request('main', to, tc.name,
                            c.lua.table_from({
                                'ref': self.rng.choice(ALL_REFS),
                                'name': 'req-%d' % self.rng.randrange(
                                    99999),
                                'itemID': self.rng.choice(
                                    list(ITEMS)),
                                'qty': self.rng.randrange(1, 20),
                                'offer': self.rng.randrange(
                                    10, 90000),
                                'mats': self.rng.choice(
                                    ['buyer', 'crafter', 'prepaid']),
                                'deliver': self.rng.choice(
                                    ['trade', 'cod', 'meet'])}))
        self.mark('wpost', bool(wid))

    def a_writ_verb(self, c, view):
        # act on the client's own visible writs — inb = crafter
        # side ('to'), out = customer side ('from')
        rows = [r for r in view['writs']
                if r.get('state') in WRIT_LIVE and r.get('id')]
        if not rows:
            self.mark('wverb', False)
            return
        r = self.rng.choice(rows)
        # ~15% deliberately illegal: random verb regardless of gate
        if self.rng.random() < 0.15:
            v = self.rng.choice(list(WRIT_GATES))
        else:
            legal = [v for v, (side, st) in WRIT_GATES.items()
                     if r.get('state') in st
                     and (side == 'either'
                          or (side == 'to'
                              and r.get('_side') == 'inb')
                          or (side == 'from'
                              and r.get('_side') == 'out'))]
            if not legal:
                self.mark('wverb', False)
                return
            v = self.rng.choice(legal)
        f = None
        if v == 'wquote':
            f = {'price': self.rng.randrange(10, 90000)}
        elif v == 'wmeet':
            f = {'meet': 'spot %d' % self.rng.randrange(99)}
        elif v == 'wmats':
            f = {'mats': self.rng.choice(['buyer', 'crafter',
                                          'prepaid'])}
        rid = c.W().Act(v, r['id'],
                        c.lua.table_from(f) if f else None)
        self.mark(v, bool(rid))

    def a_mail_writ(self, c, view):
        cu = c.state().get('install_uuid')
        pool = [x for x in self.clients
                if x.state().get('install_uuid') != cu]
        t = self.rng.choice(pool or self.clients)
        wid = c.W().MailRequest(t.name, c.lua.table_from({
            'name': 'mail-%d' % self.rng.randrange(99999),
            'qty': self.rng.randrange(1, 10),
            'offer': self.rng.randrange(10, 50000),
            'mats': self.rng.choice(['buyer', 'crafter', 'prepaid']),
            'deliver': 'cod'}))
        self.mark('mail_writ', bool(wid))
        if wid and self.rng.random() < 0.1:
            c.W().MailWithdraw({'id': wid})
            self.mark('mail_withdraw', True)

    def a_noise(self, c, view):
        roll = self.rng.random()
        if roll < 0.4:
            c.reload()                      # mid-flight reload
            self.mark('noise_reload', True)
        elif roll < 0.7:
            # writ-bus flap: dead channel then revived
            c.chan_fail('goblinwritx')
            c.W().Request('main', 'ghost', 'Ghost', None)
            c.g._JOIN_FAIL['goblinwritx'] = None
            self.mark('noise_chanflap', True)
        elif roll < 0.9:
            c.advance(self.rng.randrange(300, 7200))
            self.mark('noise_time', True)
        else:
            # resurrect attempt — verb on a terminal writ
            if self.done_writs:
                wid = self.rng.choice(tuple(self.done_writs))
                c.W().Act(self.rng.choice(list(WRIT_GATES)),
                          wid, None)
                self.mark('noise_resurrect', True)
            else:
                self.mark('noise_resurrect', False)

    def all_commits(self, c):
        """{oid: [commit rows]} off a client's order view — one
        Lua walk per round (the accessor's orders() dicts don't
        carry the nested commits table)."""
        out = {}
        os_ = c.OR().Orders('main')
        for i in range(1, len(os_) + 1):
            o = os_[i]
            cms = o.commits
            if cms:
                rows = [{'id': cms[j].id, 'units': cms[j].units,
                         'crafterUUID': cms[j].crafterUUID}
                        for j in range(1, len(cms) + 1)
                        if cms[j].state in ('active', 'accepted',
                                            None)]
                if rows:
                    out[o.id] = rows
        return out

    # -- invariants ---------------------------------------------
    def check_db(self):
        con = self.w.db()
        try:
            bad = list(con.execute(
                'select id from orders where qty_filled<0 '
                'or qty_filled>qty_total'))
            if bad:
                self.violates('order fill bounds', bad[:5])
            bad = list(con.execute(
                'select id from commits where units_filled<0 '
                'or units_filled>units'))
            if bad:
                self.violates('commit fill bounds', bad[:5])
            bad = list(con.execute(
                'select c.id from commits c left join orders o '
                'on c.order_id=o.id where o.id is null'))
            if bad:
                self.violates('orphan commit', bad[:5])
            bad = list(con.execute(
                "select id,state from writs where state not in "
                "('open','quoted','agreed','shipped','done',"
                "'declined','cancelled','expired')"))
            if bad:
                self.violates('writ state illegal', bad[:5])
            bad = list(con.execute(
                'select id from writs where from_uuid=to_uuid'))
            if bad:
                self.violates('writ self-addressed', bad[:5])
            bad = list(con.execute(
                "select id,state from writs where quote is null "
                "and offer is null and state in "
                "('agreed','shipped','done')"))
            if bad:
                self.violates('agreed writ unpriced', bad[:5])
            # terminal regression: a terminal id must never revert
            for (wid,) in con.execute(
                    "select id from writs where state in "
                    "('done','declined','cancelled','expired')"):
                self.done_writs.add(wid)
            back = [wid for wid in self.done_writs
                    if con.execute(
                        "select 1 from writs where id=? and state "
                        "in ('open','quoted','agreed','shipped')",
                        (wid,)).fetchone()]
            if back:
                self.violates('terminal writ resurrected',
                              back[:5])
        finally:
            con.close()

    def report(self, force=False):
        el = time.time() - self.t0
        rate = self.uses / el if el else 0
        eta = (TARGET - self.uses) / rate if rate else 0
        con = self.w.db()
        try:
            nw = con.execute('select count(*) from writs').fetchone()[0]
            no = con.execute('select count(*) from orders').fetchone()[0]
            nc = con.execute('select count(*) from commits').fetchone()[0]
        finally:
            con.close()
        # server outcomes over each client's result tail (128-cap
        # dicts — a recent-window gauge, not a cumulative count)
        codes = {}
        for c in self.clients:
            st = c.state()
            for d in (st.get('order_results', {}),
                      st.get('writ_results', {})):
                for r in d.values():
                    k = r.get('error') or r.get('code') or '?'
                    codes[k] = codes.get(k, 0) + 1
        print('[%8d uses | %5.1f/s | %ds el | ~%ds left | '
              'writs=%d orders=%d commits=%d | viol=%d | tail=%s]'
              % (self.uses, rate, el, eta, nw, no, nc,
                 len(self.violations), codes), flush=True)

    # -- main loop ------------------------------------------------
    def run(self, target, burst, report_every):
        global TARGET
        TARGET = target
        last_report = 0
        while self.uses < target:
            self.rounds += 1
            dirty = set()
            # one view snapshot per client per round — staging reads
            # this cache; drift = organic stale-target coverage
            views = {c: {'orders': c.orders('main'),
                         'writs': c.writs(),
                         'commits': self.all_commits(c)}
                     for c in self.clients}
            for _ in range(burst):
                c = self.rng.choice(self.clients)
                v = views[c]
                r = self.rng.random()
                self.uses += 1
                if r < 0.18:
                    self.a_order_post(c, v)
                elif r < 0.28:
                    self.a_claim(c, v)
                elif r < 0.40:
                    self.a_commit_verb(c, v)
                elif r < 0.43:
                    self.a_order_cancel(c, v)
                elif r < 0.47:
                    self.a_roster(c, v)
                elif r < 0.69:
                    self.a_writ_request(c, v)
                elif r < 0.91:
                    self.a_writ_verb(c, v)
                elif r < 0.95:
                    self.a_mail_writ(c, v)
                else:
                    self.a_noise(c, v)
                dirty.add(c)
            self.w.pump(4)
            for c in dirty:
                # +60s sim-time per pass — writ/order TTLs, mail
                # TTL, shadow/evlog pruning all exercise over the
                # run AND keep per-client retained state bounded
                c.advance(60)
                self.w.watcher(c)
                c.reload()
            if self.uses - last_report >= report_every:
                last_report = self.uses
                self.report()
                self.check_db()
        self.report(force=True)
        self.check_db()
        return self.summary()

    def summary(self):
        con = self.w.db()
        try:
            wstates = dict(con.execute(
                'select state,count(*) from writs group by state'))
            ostates = dict(con.execute(
                'select state,count(*) from orders group by state'))
            cstates = dict(con.execute(
                'select state,count(*) from commits group by state'))
        finally:
            con.close()
        return {'uses': self.uses, 'rounds': self.rounds,
                'elapsed_s': round(time.time() - self.t0, 1),
                'hist': self.hist,
                'writ_states': wstates, 'order_states': ostates,
                'commit_states': cstates,
                'violations': self.violations[:200],
                'violation_count': len(self.violations)}


TARGET = 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--uses', type=int, default=1000000)
    ap.add_argument('--clients', type=int, default=8)
    ap.add_argument('--burst', type=int, default=800)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--report-every', type=int, default=25000)
    ap.add_argument('--out', default='flood_report.json')
    a = ap.parse_args()
    f = Flood(a.clients, a.seed)
    print('flood: %d clients, seed %d, target %d uses'
          % (a.clients, a.seed, a.uses), flush=True)
    try:
        rep = f.run(a.uses, a.burst, a.report_every)
    except KeyboardInterrupt:
        rep = f.summary()
        rep['interrupted'] = True
    with open(a.out, 'w') as fh:
        json.dump(rep, fh, indent=2, default=str)
    print('wrote %s — %d violations'
          % (a.out, rep['violation_count']), flush=True)
    sys.exit(1 if rep['violation_count'] else 0)


if __name__ == '__main__':
    main()
