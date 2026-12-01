#!/usr/bin/env python3
"""Regression tests for `mats` in GET /v1/boards/{b}/orders.

Drives the real HTTP Handler against a temporary SQLite DB to verify that
board pulls preserve each order's `mats` term ('prepaid', 'crafter', 'buyer',
or None) alongside active commits, matching the single-order POST payload.

    python -X utf8 brain/test_board_orders_mats.py -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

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


class BoardOrdersMatsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='goblin-board-mats-')
        self._orig_db = gs.DB_PATH
        self._orig_cfg = gs.CFG_PATH
        self._orig_log = gs.Handler.log_message
        gs.DB_PATH = os.path.join(self._tmp.name, 'test.db')
        gs.CFG_PATH = os.path.join(self._tmp.name, 'goblin_server.json')
        gs.init_db()
        gs.Handler.log_message = lambda *a, **k: None
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), gs.Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%d' % self.srv.server_address[1]
        _, rp = _req(self.base, '/v1/register',
                     {'name': 'poster', 'uuid': 'uu-poster'})
        _, rc = _req(self.base, '/v1/register',
                     {'name': 'crafter', 'uuid': 'uu-crafter'})
        self.tok_p = rp['token']
        self.tok_c = rc['token']

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        gs.DB_PATH = self._orig_db
        gs.CFG_PATH = self._orig_cfg
        gs.Handler.log_message = self._orig_log
        self._tmp.cleanup()

    def test_board_pull_preserves_mats_and_prepaid_claim_state(self):
        board = 'writs'
        cases = [
            ('ord-prepaid', 12345, 'prepaid', 'prepaid'),
            ('ord-crafter', 12346, 'crafter', 'crafter'),
            ('ord-buyer', 12347, 'buyer', 'buyer'),
            ('ord-omitted', 12348, None, None),
            ('ord-invalid', 12349, 'bogus', None),
        ]
        posted_ids = {}
        for op, item_id, sent_mats, expected_mats in cases:
            payload = {
                'itemID': item_id,
                'qtyTotal': 5,
                'pricePerUnit': 100,
                'poster': 'Poster',
                'op': op,
            }
            if sent_mats is not None:
                payload['mats'] = sent_mats
            code, resp = _req(self.base, f'/v1/boards/{board}/orders',
                              payload, self.tok_p)
            self.assertEqual(code, 200)
            self.assertEqual(resp['order']['mats'], expected_mats,
                             f'POST response mats mismatch for {op}')
            posted_ids[op] = resp['order']['id']

        prepaid_oid = posted_ids['ord-prepaid']
        code, claim_resp = _req(
            self.base, f'/v1/boards/{board}/orders/{prepaid_oid}/claim',
            {'units': 2, 'crafter': 'Crafter', 'op': 'cl-prepaid'},
            self.tok_c)
        self.assertEqual(code, 200)
        cid = claim_resp['commit']['id']

        code, board_resp = _req(self.base, f'/v1/boards/{board}/orders')
        self.assertEqual(code, 200)
        by_id = {o['id']: o for o in board_resp['orders']}

        for op, _, _, expected_mats in cases:
            oid = posted_ids[op]
            self.assertIn(oid, by_id)
            self.assertEqual(by_id[oid]['mats'], expected_mats,
                             f'GET board pull lost mats for {op}')

        prepaid_order = by_id[prepaid_oid]
        self.assertEqual(prepaid_order['posterUUID'], 'uu-poster')
        self.assertEqual(len(prepaid_order['commits']), 1)
        commit = prepaid_order['commits'][0]
        self.assertEqual(commit['id'], cid)
        self.assertEqual(commit['state'], 'active')
        self.assertIs(commit['matsGot'], False)

    def test_board_pull_all_preserves_mats_on_closed_order(self):
        board = 'writs'
        code, resp = _req(
            self.base, f'/v1/boards/{board}/orders',
            {'itemID': 22222, 'qtyTotal': 2, 'pricePerUnit': 250,
             'poster': 'Poster', 'mats': 'prepaid', 'op': 'ord-close'},
            self.tok_p)
        self.assertEqual(code, 200)
        oid = resp['order']['id']

        code, _ = _req(
            self.base, f'/v1/boards/{board}/orders/{oid}/cancel',
            {'op': 'can-close'}, self.tok_p)
        self.assertEqual(code, 200)

        code, board_resp = _req(
            self.base, f'/v1/boards/{board}/orders?all=1')
        self.assertEqual(code, 200)
        by_id = {o['id']: o for o in board_resp['orders']}
        self.assertIn(oid, by_id)
        self.assertEqual(by_id[oid]['state'], 'cancelled')
        self.assertEqual(by_id[oid]['mats'], 'prepaid')


if __name__ == '__main__':
    unittest.main()
