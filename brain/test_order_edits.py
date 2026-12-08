#!/usr/bin/env python3
"""Poster edits of price/qty on live orders, through the real order
HTTP endpoints.

    python -X utf8 brain/test_order_edits.py -v
"""
import sqlite3
import unittest
from contextlib import closing

import goblin_server as gs
from test_order_fill_claims import OrderBoardCase
from test_server import req


class OrderEditTests(OrderBoardCase):
    def edit(self, body, token=None):
        return req(self.base, self.order_path + '/edit', body,
                   token or self.poster)

    def unit_prices(self):
        with closing(sqlite3.connect(gs.DB_PATH)) as db:
            return dict(db.execute(
                'SELECT crafter, unit_price FROM commits'))

    def test_edit_reprices_pool_but_not_active_claims(self):
        self.claim('Crafter', 4)
        code, r = self.edit({'pricePerUnit': 150, 'qtyTotal': 12,
                             'op': 'e1'})
        self.assertEqual(code, 200, r)
        o = r['order']
        print(f"  edited: qty {o['qtyTotal']} ppu {o['pricePerUnit']} "
              f"remaining {o['remaining']} claims {self.unit_prices()}")
        self.assertEqual((o['qtyTotal'], o['pricePerUnit'], o['remaining']),
                         (12, 150, 8))
        self.assertIsNotNone(o['edited'])
        self.assertEqual(self.unit_prices(), {'Crafter': 100})
        self.claim('Late', 2)
        self.assertEqual(self.unit_prices(), {'Crafter': 100, 'Late': 150})

    def test_qty_floors_at_filled_plus_held(self):
        self.claim('Crafter', 4)
        self.fill('Crafter', 2, 'f1')            # filled 2, held 2
        code, r = self.edit({'qtyTotal': 3, 'op': 'e1'})
        self.assertEqual((code, r), (409, {'error': 'floor', 'floor': 4}))
        code, r = self.edit({'qtyTotal': 4, 'op': 'e2'})
        self.assertEqual(code, 200, r)
        self.assertEqual((r['order']['qtyTotal'], r['order']['remaining']),
                         (4, 0))
        self.assertEqual(r['order']['commits'][0]['state'], 'active')

    def test_partial_fields_keep_the_other_term(self):
        code, r = self.edit({'qtyTotal': 6, 'op': 'e1'})
        self.assertEqual((r['order']['qtyTotal'], r['order']['pricePerUnit']),
                         (6, 100))
        code, r = self.edit({'pricePerUnit': 90, 'op': 'e2'})
        self.assertEqual((r['order']['qtyTotal'], r['order']['pricePerUnit']),
                         (6, 90))

    def test_relayed_backed_flag_parses(self):
        # relay envelopes carry every field as text: '0' is unbacked
        code, r = self.edit({'pricePerUnit': 120, 'backed': '0',
                             'op': 'e1'})
        self.assertEqual((code, r['order']['backed']), (200, False))
        code, r = self.edit({'pricePerUnit': 110, 'backed': '1',
                             'op': 'e2'})
        self.assertEqual((code, r['order']['backed']), (200, True))

    def test_replay_is_idempotent(self):
        self.edit({'qtyTotal': 7, 'op': 'e1'})
        self.claim('Crafter', 7)
        code, r = self.edit({'qtyTotal': 7, 'op': 'e1'})
        self.assertEqual(code, 200, r)
        self.assertTrue(r.get('dup'))

    def test_rejects_bad_callers_and_terms(self):
        self.assertEqual(self.edit({'qtyTotal': 5, 'op': 'x'},
                                   self.crafter)[0], 403)
        for body in ({'qtyTotal': 0}, {'pricePerUnit': 0},
                     {'qtyTotal': gs.ORDER_MAX_QTY + 1}, {'qtyTotal': 'x'}):
            self.assertEqual(self.edit(dict(body, op=str(body)))[0], 400,
                             body)
        self.request(self.order_path + '/cancel', {'op': 'cx'}, self.poster)
        self.assertEqual(self.edit({'qtyTotal': 5, 'op': 'late'})[0], 404)


if __name__ == '__main__':
    unittest.main()
