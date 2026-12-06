#!/usr/bin/env python3
"""Exercise claim settlement through the real order HTTP endpoints.

    python -X utf8 brain/test_order_fill_claims.py -v
"""
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import goblin_server as gs
from test_server import req


def order_state(order):
    return (
        order['state'], order['qtyFilled'], order['remaining'],
        {c['crafter']: (c['state'], c['unitsFilled'])
         for c in order['commits']},
    )


class OrderBoardCase(unittest.TestCase):
    """Live server on a temp DB: a poster's order of 10 @100."""
    orders_path = '/v1/boards/writs/orders'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='goblin-order-fill-')
        self.addCleanup(tmp.cleanup)
        settings = patch.multiple(
            gs, DB_PATH=os.path.join(tmp.name, 'test.db'),
            CFG_PATH=os.path.join(tmp.name, 'goblin_server.json'))
        settings.start()
        self.addCleanup(settings.stop)
        gs.init_db()

        class QuietHandler(gs.Handler):
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f'http://127.0.0.1:{server.server_port}'
        self.poster = self.request('/v1/register', {'name': 'poster'})['token']
        self.crafter = self.request('/v1/register', {'name': 'crafter'})['token']
        order = self.request(self.orders_path, {
            'itemID': 12345, 'qtyTotal': 10, 'pricePerUnit': 100,
            'poster': 'Poster', 'op': 'post',
        }, self.poster)['order']
        self.order_path = f"{self.orders_path}/{order['id']}"

    def request(self, path, body=None, token=None):
        code, response = req(self.base, path, body, token)
        self.assertEqual(code, 200, response)
        return response

    def claim(self, name, units):
        return self.request(self.order_path + '/claim', {
            'units': units, 'crafter': name, 'op': f'claim-{name}',
        }, self.crafter)['commit']['id']

    def fill(self, sender, units, op):
        return self.request(self.order_path + '/fill', {
            'units': units, 'mailFrom': sender, 'op': op,
        }, self.poster)['order']


class OrderFillClaimsTests(OrderBoardCase):
    def test_unmatched_final_fill_releases_even_accepted_claims(self):
        cid = self.claim('Crafter', 4)
        accepted = self.request(self.order_path + '/accept', {
            'commit': cid, 'op': 'accept',
        }, self.poster)['order']
        self.assertTrue(accepted['commits'][0]['accepted'])

        filled = self.fill('OtherSender', 10, 'fill')
        expected = ('filled', 10, 0, {'Crafter': ('released', 0)})
        self.assertEqual(order_state(filled), expected)
        self.assertEqual(order_state(self.fill('OtherSender', 10, 'fill')),
                         expected)
        orders = self.request(self.orders_path + '?all=1')['orders']
        self.assertEqual(order_state(orders[0]), expected)

    def test_matched_final_fill_preserves_credit_and_releases_other_claims(self):
        self.claim('Crafter', 4)
        self.claim('OtherCrafter', 4)
        self.claim('ThirdCrafter', 2)
        partial = self.fill('OtherCrafter', 2, 'partial')
        self.assertEqual(order_state(partial), ('open', 2, 0, {
            'Crafter': ('active', 0), 'OtherCrafter': ('active', 2),
            'ThirdCrafter': ('active', 0),
        }))

        filled = self.fill('Crafter', 8, 'fill')
        self.assertEqual(order_state(filled), ('filled', 10, 0, {
            'Crafter': ('filled', 4), 'OtherCrafter': ('released', 2),
            'ThirdCrafter': ('released', 0),
        }))
        self.assertEqual(filled['posterStats']['orders_filled'], 1)
        stats = filled['commits'][0]['crafterStats']
        self.assertEqual(stats['commits_filled'], 1)
        self.assertEqual(stats['commits_expired'], 0)
        self.assertEqual(stats['commits_forced'], 0)


if __name__ == '__main__':
    unittest.main()
