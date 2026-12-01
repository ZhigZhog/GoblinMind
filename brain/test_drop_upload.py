#!/usr/bin/env python3
"""SavedVariables-to-backend drop upload tests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lupa.lua51 import LuaRuntime as Lua51Runtime
from lupa.luajit21 import LuaRuntime as LuaJITRuntime

import goblin_brain as gb


SCOPE = 'Normal-Alliance'
ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = (Lua51Runtime, LuaJITRuntime)
STUB = (ROOT / 'brain/sim/wow_stub.lua').read_text(encoding='utf-8')
DROPS = (ROOT / 'addons/GoblinMind/Drops.lua').read_text(encoding='utf-8')


def drops_runtime(runtime):
    lua = runtime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.execute(DROPS, 'GoblinMind', lua.globals().GM)
    return lua


class DropUploadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'Data.lua'
        self.book = self.root / 'book.json'
        self.request = Mock(return_value={'items': 1})
        fixtures = patch.multiple(
            gb, _backend_cfg=lambda: {'url': 'https://test.invalid'},
            _backend_req=self.request, _install_uuid=lambda: 'test-install',
            API_STATE_PATH=str(self.root / 'state.json'),
            API_BOOK_PATH=str(self.book),
            HIST_PATH=str(self.root / 'history.json'),
            FILED_PATH=str(self.root / 'filed.json'))
        fixtures.start()
        self.addCleanup(fixtures.stop)

    def write_account(self, i, scope, fields):
        sv = self.root / 'WTF' / 'Account' / str(i) / 'SavedVariables'
        sv.mkdir(parents=True, exist_ok=True)
        (sv / 'GoblinMind.lua').write_text(
            'GoblinMindSettings = { books = { '
            f'["{scope}"] = {{ t = {i + 1}, items = '
            f'{{ [101] = {{ mb = 100 }} }} }} }}, '
            f'dropsAccount = "Player-1-{i}", {fields} }}',
            encoding='utf-8')

    def run_book(self):
        return gb.cmd_book(str(self.root / 'AppData.lua'), [str(self.out)],
                           root=str(self.root))

    def emit(self, accounts, *, error=None):
        for i, (scope, fields) in enumerate(accounts):
            self.write_account(i, scope, fields)
        self.request.side_effect = error
        with patch.object(gb, 'write_db') as write_db:
            sig = self.run_book()
            self.assertEqual(len(sig), len(accounts))
            posts = {}
            for call in self.request.call_args_list:
                _, route, body = call.args
                self.assertEqual(route, '/v1/upload')
                self.assertNotIn(body['scope'], posts)
                posts[body['scope']] = body
            return posts, write_db.call_args.args[0]['dropsAck']

    def test_fresh_local_drops_survive_another_accounts_ack(self):
        self.write_account(0, SCOPE, f'dropsScope = "{SCOPE}", '
                           'dropsN = { cShared = 20, cFloor = 19 }, '
                           'drops = { [101] = { cShared = { k = 2, q = 4 } } }')
        self.write_account(1, SCOPE, '')
        self.assertEqual(len(self.run_book()), 2)
        self.request.assert_called_once()
        body = self.request.call_args.args[2]
        self.book.write_text(json.dumps({'books': {SCOPE: {
            't': body['t'], 'items': body['items'], 'drops': body['drops'],
            'remote': True,
        }}}), encoding='utf-8')

        self.write_account(1, SCOPE, f'dropsScope = "{SCOPE}", '
                           'dropsN = { cShared = 20, cFloor = 1 }, '
                           'drops = { [101] = { cShared = { k = 1, q = 3 } }, '
                           '          [102] = { cFloor = { k = 1, q = 1 } } }')
        self.assertEqual(len(self.run_book()), 2)
        self.request.assert_called_once()
        data = self.out.read_text(encoding='utf-8')
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime.__module__):
                lua = drops_runtime(runtime)
                lua.execute(data)
                lua.globals().SCOPE = SCOPE
                lua.execute('GM.Scope = function() return SCOPE end')
                counts = lua.eval('''function(settings, item)
                    GM.db = settings
                    local rows = GM.Drops.TopSources(item)
                    if rows then return rows[1].k, rows[1].n, rows[1].q end
                end''')
                for account, item, expected in (
                        (0, 101, (2, 20, 4)),
                        (1, 102, (1, 20, 1)),
                        (1, 101, (3, 40, 7))):
                    sv = (self.root / 'WTF/Account' / str(account)
                          / 'SavedVariables/GoblinMind.lua')
                    lua.execute(sv.read_text(encoding='utf-8'))
                    self.assertEqual(counts(lua.globals().GoblinMindSettings, item),
                                     expected, f'account {account}, item {item}: '
                                     '(hits, windows, quantity)')

    def test_account_key_survives_logging_in_on_another_character(self):
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime.__module__):
                lua = drops_runtime(runtime)
                lua.execute('''
                    guid = "Player-1-1"
                    function UnitGUID() return guid end
                    fire_event("PLAYER_LOGIN")
                    guid = "Player-1-2"
                    fire_event("PLAYER_LOGIN")
                ''')
                self.assertEqual(lua.globals().GoblinMindSettings.dropsAccount,
                                 'Player-1-1')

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
        self.assertEqual(ack, {
            SCOPE: {
                'Player-1-0': {
                    'n': {'cShared': 4, 'cFirst': 2},
                    'd': {'101': {'cShared': {'k': 1, 'q': 3},
                                  'cFirst': {'k': 2, 'q': 3}},
                          '102': {'cFirst': {'k': 1, 'q': 1}}},
                    'names': {'cShared': 'Shared', 'cFirst': 'First'},
                },
                'Player-1-1': {
                    'n': {'cShared': 6, 'cSecond': 1},
                    'd': {'101': {'cShared': {'k': 2, 'q': 5},
                                  'cSecond': {'k': 1, 'q': 1}}},
                    'names': {'cSecond': 'Second'},
                },
            },
            'Normal-Horde': {'Player-1-2': {
                'n': {'cShared': 9}, 'd': {'101': {'cShared': {'k': 5, 'q': 7}}},
                'names': {},
            }},
        })

    def test_legacy_install_ack_is_not_emitted(self):
        Path(gb.API_STATE_PATH).write_text(json.dumps({
            'drops_acked': {SCOPE: {'n': {'cShared': 20},
                                   'd': {'101': {'cShared': {'k': 2, 'q': 4}}}}},
        }), encoding='utf-8')
        _, ack = self.emit([(SCOPE, '')])
        self.assertEqual(ack, {})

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
