#!/usr/bin/env python
"""API-poll books store the ask WALL in mbx (it feeds _obs_wall's
3x cap), so the history price series must read the floor (mb) for
api-tagged rows — before the tag, every poll wrote ceiling prices
into hist/recent/mkt."""

import unittest

from goblin_brain import _api_book, _history_price


class ApiHistoryPriceTest(unittest.TestCase):
    def test_api_book_rows_are_tagged_and_read_the_floor(self):
        book = _api_book({'auctions': [
            {'item': {'id': 10512}, 'quantity': 200, 'buyout': 1600},
            {'item': {'id': 10512}, 'quantity': 1, 'buyout': 500},
            {'item': {'id': 10512}, 'quantity': 100, 'buyout': 900},
        ]}, 1000)
        row = book['items'][10512]
        self.assertTrue(row['api'])
        self.assertEqual(row['mb'], 8)      # floor: 1600/200
        self.assertEqual(row['mbx'], 8)     # api rows: floor, not wall
        self.assertEqual(row['mbx2'], 500)  # wall rides mbx2 for _obs_wall
        self.assertEqual(_history_price(row), 8)

    def test_addon_rows_still_read_mbx(self):
        self.assertEqual(_history_price({'mbx': 42, 'mb': 30}), 42)
        self.assertIsNone(_history_price({'mbx': -1, 'mb': 30}))
        self.assertEqual(_history_price({'mbx': 0, 'mb': 30}), 30)


if __name__ == '__main__':
    unittest.main()
