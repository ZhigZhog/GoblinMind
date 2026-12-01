#!/usr/bin/env python3
"""Regression tests for cached price-book expiry at MERGE_MAX_AGE.

Drives the real HTTP Handler (/v1/upload + /v1/book) and book_json with a
patched clock (no sleeps, no _gc) to verify that warm cached books drop
expired uploads at the exact 7-day cutoff while keeping the cache hot before
and after expiry.

    python -X utf8 brain/test_book_cache_expiry.py -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goblin_server as gs


def _req(base, path, body=None, tok=None):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    if tok:
        headers['Authorization'] = 'Bearer ' + tok
    r = urllib.request.urlopen(
        urllib.request.Request(base + path, data=data, headers=headers,
                               method='POST' if body is not None else 'GET'),
        timeout=10)
    return r.status, json.load(r)


def _item(mb):
    return {'mb': mb, 'mbx': mb, 'sup': 2, 'n': 1}


class BookCacheExpiryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='goblin-cache-exp-')
        self._orig_db = gs.DB_PATH
        self._orig_cfg = gs.CFG_PATH
        self._orig_log = gs.Handler.log_message
        gs.DB_PATH = os.path.join(self._tmp.name, 'test.db')
        gs.CFG_PATH = os.path.join(self._tmp.name, 'goblin_server.json')
        gs._book_invalidate()
        gs.init_db()
        gs.Handler.log_message = lambda *a, **k: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), gs.Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%d' % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        gs._book_invalidate()
        gs.DB_PATH = self._orig_db
        gs.CFG_PATH = self._orig_cfg
        gs.Handler.log_message = self._orig_log
        self._tmp.cleanup()

    def test_warm_cache_expires_items_at_exact_cutoff_and_stays_cached(self):
        scope = 'Expiry-Realm-A'
        t1 = 1_700_000_000.0
        t2 = t1 + 3600.0
        clock = [t2 + 10.0]

        real_merged_book = gs.merged_book
        merge_calls = [0]

        def counting_merge(conn, sc):
            merge_calls[0] += 1
            return real_merged_book(conn, sc)

        with patch.object(gs.time, 'time', side_effect=lambda: clock[0]), \
             patch.object(gs, 'merged_book', side_effect=counting_merge):
            c, r_a = _req(self.base, '/v1/register', {'name': 'exp-a'})
            self.assertEqual(c, 200)
            c, r_b = _req(self.base, '/v1/register', {'name': 'exp-b'})
            self.assertEqual(c, 200)

            c, _ = _req(self.base, '/v1/upload', {
                'scope': scope, 't': t1,
                'items': {'101': _item(100)},
                'lots': {'101:1:100:1': 2},
            }, r_a['token'])
            self.assertEqual(c, 200)
            c, _ = _req(self.base, '/v1/upload', {
                'scope': scope, 't': t2,
                'items': {'202': _item(200)},
                'lots': {'202:1:200:1': 1},
            }, r_b['token'])
            self.assertEqual(c, 200)

            # Just before t1 expires: cold miss populates cache, second read hits.
            clock[0] = t1 + gs.MERGE_MAX_AGE - 1.0
            c, b = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            self.assertEqual(set(b['items']), {'101', '202'})
            self.assertEqual(b['lots'], {'101:1:100:1': 2, '202:1:200:1': 1})
            self.assertEqual(merge_calls[0], 1)

            c, b2 = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            self.assertEqual(b2, b)
            self.assertEqual(merge_calls[0], 1, 'warm book must stay cached before cutoff')

            # At exact t1 cutoff (no _gc run): warm cache must drop t1 to match cold read.
            clock[0] = t1 + gs.MERGE_MAX_AGE
            c, b_after_t1 = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            conn = gs.db()
            try:
                cold_after_t1 = real_merged_book(conn, scope)
            finally:
                conn.close()
            self.assertEqual(b_after_t1, cold_after_t1)
            self.assertNotIn('101', b_after_t1['items'])
            self.assertNotIn('101:1:100:1', b_after_t1['lots'])
            self.assertEqual(b_after_t1['items']['202']['mb'], 200)
            self.assertEqual(b_after_t1['lots'], {'202:1:200:1': 1})
            self.assertEqual(merge_calls[0], 2)

            # Between t1 and t2 expiry: refreshed book stays cached.
            clock[0] = t1 + gs.MERGE_MAX_AGE + 10.0
            c, b_hit = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            self.assertEqual(b_hit, b_after_t1)
            self.assertEqual(merge_calls[0], 2, 'refreshed book must stay cached until t2 cutoff')

            # At exact t2 cutoff: last upload expires too.
            clock[0] = t2 + gs.MERGE_MAX_AGE
            c, b_empty = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            self.assertEqual(b_empty['items'], {})
            self.assertEqual(b_empty['lots'], {})
            self.assertIsNone(b_empty['t'])
            self.assertEqual(merge_calls[0], 3)

            # Empty book with no live uploads stays cached (no thrashing).
            clock[0] = t2 + gs.MERGE_MAX_AGE + 60.0
            c, b_empty_hit = _req(self.base, '/v1/book?scope=' + scope)
            self.assertEqual(c, 200)
            self.assertEqual(b_empty_hit, b_empty)
            self.assertEqual(merge_calls[0], 3, 'empty book must stay cached after all uploads expire')

    def test_refreshing_expired_scope_does_not_evict_sibling_at_cap(self):
        t1 = 1_700_000_000.0
        clock = [t1 + 10.0]

        with patch.object(gs.time, 'time', side_effect=lambda: clock[0]), \
             patch.object(gs, '_BOOK_CACHE_MAX', 2):
            c, r = _req(self.base, '/v1/register', {'name': 'cap-a'})
            self.assertEqual(c, 200)
            tok = r['token']
            for sc, ts in (('Scope-Old', t1), ('Scope-New', t1 + 3600.0)):
                c, _ = _req(self.base, '/v1/upload', {
                    'scope': sc, 't': ts, 'items': {'1': _item(50)},
                }, tok)
                self.assertEqual(c, 200)
                c, _ = _req(self.base, '/v1/book?scope=' + sc)
                self.assertEqual(c, 200)

            self.assertEqual(set(gs._BOOK_CACHE), {'Scope-Old', 'Scope-New'})

            # Expire Scope-Old and refresh it; Scope-New must remain cached.
            clock[0] = t1 + gs.MERGE_MAX_AGE
            c, b = _req(self.base, '/v1/book?scope=Scope-Old')
            self.assertEqual(c, 200)
            self.assertEqual(b['items'], {})
            self.assertEqual(set(gs._BOOK_CACHE), {'Scope-Old', 'Scope-New'})


if __name__ == '__main__':
    unittest.main()
