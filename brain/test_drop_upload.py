#!/usr/bin/env python3
"""SavedVariables-to-backend drop upload tests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import goblin_brain as gb


SCOPE = 'Normal-Alliance'


class DropUploadTests(unittest.TestCase):
    def emit(self, accounts, *, error=None):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i, (scope, fields) in enumerate(accounts):
                sv = root / 'WTF' / 'Account' / str(i) / 'SavedVariables'
                sv.mkdir(parents=True)
                (sv / 'GoblinMind.lua').write_text(
                    'GoblinMindSettings = { books = { '
                    f'["{scope}"] = {{ t = {i + 1}, items = '
                    f'{{ [101] = {{ mb = 100 }} }} }} }}, {fields} }}',
                    encoding='utf-8')

            request = Mock(return_value={'items': 1}, side_effect=error)
            out = root / 'Data.lua'
            cfg = {'url': 'https://test.invalid'}
            with patch.multiple(
                    gb, _backend_cfg=lambda: cfg, _backend_req=request,
                    _install_uuid=lambda: 'test-install',
                    API_STATE_PATH=str(root / 'state.json'),
                    API_BOOK_PATH=str(root / 'book.json'),
                    HIST_PATH=str(root / 'history.json'),
                    FILED_PATH=str(root / 'filed.json')):
                sig = gb.cmd_book(str(root / 'AppData.lua'), [str(out)],
                                  root=d)
            self.assertEqual(len(sig), len(accounts))
            posts = {}
            for call in request.call_args_list:
                _, route, body = call.args
                self.assertEqual(route, '/v1/upload')
                self.assertNotIn(body['scope'], posts)
                posts[body['scope']] = body
            tables = gb._parse_sv_tables(out.read_text(encoding='utf-8'),
                                         ['GoblinMindDB'])
            return posts, tables['GoblinMindDB']['dropsAck']

    def test_combines_accounts_in_same_scope(self):
        posts, ack = self.emit([
            (SCOPE, f'dropsScope = "{SCOPE}", ' + '''
                dropsN = { cShared = 4, cFirst = 2 },
                drops = { [101] = { cShared = { k = 1, q = 3 },
                                    cFirst = { k = 2, q = 3 } },
                          [102] = { cFirst = { k = 1, q = 1 } } },
                dropsName = { cShared = "Shared", cFirst = "First" },
            '''),
            (SCOPE, f'dropsScope = "{SCOPE}", ' + '''
                dropsN = { cShared = 6, cSecond = 1 },
                drops = { [101] = { cShared = { k = 2, q = 5 },
                                    cSecond = { k = 1, q = 1 } } },
                dropsName = { cSecond = "Second" },
            '''),
            ('Normal-Horde', '''
                dropsScope = "Normal-Horde",
                dropsN = { cShared = 9 },
                drops = { [101] = { cShared = { k = 5, q = 7 } } },
            '''),
        ])
        expected = {
            'n': {'cShared': 10, 'cFirst': 2, 'cSecond': 1},
            'd': {101: {'cShared': {'k': 3, 'q': 8},
                        'cFirst': {'k': 2, 'q': 3},
                        'cSecond': {'k': 1, 'q': 1}},
                  102: {'cFirst': {'k': 1, 'q': 1}}},
            'names': {'cShared': 'Shared', 'cFirst': 'First',
                      'cSecond': 'Second'},
        }
        self.assertEqual(posts[SCOPE]['t'], 2)
        self.assertEqual(posts[SCOPE]['drops'], expected)
        self.assertEqual(posts['Normal-Horde']['drops'], {
            'n': {'cShared': 9},
            'd': {101: {'cShared': {'k': 5, 'q': 7}}},
            'names': {},
        })
        self.assertEqual(ack, json.loads(json.dumps({
            scope: body['drops'] for scope, body in posts.items()
        })))

    def test_empty_drops_are_omitted(self):
        posts, ack = self.emit([(SCOPE, f'dropsScope = "{SCOPE}", drops = {{}}'),
                                (SCOPE, '')])
        self.assertNotIn('drops', posts[SCOPE])
        self.assertEqual(ack, {})

    def test_failed_upload_is_not_acknowledged(self):
        with self.assertLogs(gb.LOG, level='ERROR'):
            posts, ack = self.emit([
                (SCOPE, f'dropsScope = "{SCOPE}", '
                 'drops = { [101] = { cShared = { k = 1, q = 1 } } }'),
            ], error=OSError('offline'))
        self.assertIn('drops', posts[SCOPE])
        self.assertEqual(ack, {})

    def test_incomplete_drop_counts_do_not_replace_valid_counts(self):
        posts, _ = self.emit([
            (SCOPE, f'dropsScope = "{SCOPE}", '
             'dropsN = { cShared = 4 }, '
             'drops = { [101] = { cShared = { k = 1, q = 3 } } }'),
            (SCOPE, f'dropsScope = "{SCOPE}", '
             'dropsN = { cShared = "invalid" }, '
             'drops = { [101] = { cShared = { k = 2 } } }'),
        ])
        self.assertEqual(posts[SCOPE]['drops'], {
            'n': {'cShared': 4},
            'd': {101: {'cShared': {'k': 1, 'q': 3}}},
            'names': {},
        })


if __name__ == '__main__':
    unittest.main()
