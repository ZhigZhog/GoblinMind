#!/usr/bin/env python3
"""Variant relist regression checks: python brain/test_delta_variant.py -v."""
import unittest
from unittest.mock import patch

import goblin_brain as gb


class VariantRelistTest(unittest.TestCase):
    def sale_lots(self, new_fp):
        state, sales = {}, {}
        scope = 'TestScope-Alliance'
        variant = 'v123:5:60'
        with patch.object(gb, '_load_api_state', side_effect=state.copy),                 patch.object(gb, '_save_api_state', side_effect=state.update),                 patch.object(gb, 'load_sale_events', return_value=sales),                 patch.object(gb, 'save_sale_events', return_value=True):
            gb.delta_record({
                scope: {'lots': {f'{variant}:4:500:3': 1}, 'lotsT': 1000},
            })
            gb.delta_record({
                scope: {'lots': {new_fp: 1}, 'lotsT': 1900},
            })
        return [(units, unit) for _, units, unit, *_ in
                sales[scope].get(variant, ())]

    def test_variant_reprice_is_not_a_sale(self):
        self.assertEqual(self.sale_lots('v123:5:60:4:700:3'), [])

    def test_different_variant_does_not_mask_a_sale(self):
        self.assertEqual(self.sale_lots('v123:6:60:4:700:3'), [(4, 500)])


if __name__ == '__main__':
    unittest.main()
