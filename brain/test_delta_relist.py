"""Run with python brain/test_delta_relist.py -v."""
import unittest
from unittest.mock import patch

import goblin_brain as gb


class RelistMatchingTest(unittest.TestCase):
    def test_price_and_quantity_matches_share_appeared_lots(self):
        scope = 'TestScope-Alliance'
        now = 1700000000
        for count in (1, 2):
            with self.subTest(appeared_count=count):
                state = {}
                with (patch.object(gb.time, 'time', return_value=now),
                      patch.object(gb, '_load_api_state', side_effect=state.copy),
                      patch.object(gb, '_save_api_state', side_effect=state.update)):
                    gb.delta_record({scope: {
                        'lotsT': now - 900,
                        'lots': {'103:4:500:3': 1, '103:8:400:3': count},
                    }})
                    gb.delta_record({scope: {
                        'lotsT': now,
                        'lots': {'103:8:500:3': count},
                    }})
                self.assertEqual(state['sales'][scope].get('103'),
                                 [[now, 8, 400, 1, 1 + count, 's']])


if __name__ == '__main__':
    unittest.main()
