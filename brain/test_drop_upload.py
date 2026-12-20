#!/usr/bin/env python3
"""SavedVariables-to-backend drop upload tests."""
import json
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from lupa.lua51 import LuaRuntime as Lua51Runtime
from lupa.luajit21 import LuaRuntime as LuaJITRuntime

import goblin_brain as gb
import goblin_server as gs


SCOPE = 'Normal-Alliance'
ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = (Lua51Runtime, LuaJITRuntime)
STUB = (ROOT / 'brain/sim/wow_stub.lua').read_text(encoding='utf-8')
DROPS = (ROOT / 'addons/GoblinMind/Model/Drops.lua').read_text(encoding='utf-8')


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
        self.backend_req = gb._backend_req
        self.cfg = {'url': 'https://test.invalid'}
        fixtures = patch.multiple(
            gb, _backend_cfg=lambda: self.cfg,
            _backend_req=self.request, _install_uuid=lambda: 'test-install',
            API_STATE_PATH=str(self.root / 'state.json'),
            API_BOOK_PATH=str(self.book),
            HIST_PATH=str(self.root / 'history.json'),
            SALES_PATH=str(self.root / 'sales.json'),
            HIST_DAILY_PATH=str(self.root / 'daily.json'),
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
        with self.uploader(accounts, error=error) as upload:
            return upload()

    @contextmanager
    def uploader(self, accounts, *, error=None, url=None):
        for i, (scope, fields) in enumerate(accounts):
            self.write_account(i, scope, fields)
        legacy = False

        def post(*args):
            response = self.backend_req(*args)
            if legacy:
                response.pop('dropsAck', None)
            return response

        self.request.side_effect = post if url else error
        if url:
            self.cfg.update(url=url, key='test-only', upload_heartbeat_minutes=0)

        def upload(*, legacy_server=False):
            nonlocal legacy
            legacy = legacy_server
            self.request.reset_mock()
            sig = self.run_book()
            self.assertEqual(len(sig), len(accounts))
            posts = {}
            for call in self.request.call_args_list:
                _, route, body = call.args
                self.assertEqual(route, '/v1/upload')
                self.assertNotIn(body['scope'], posts)
                posts[body['scope']] = body
            tables = gb._parse_sv_tables(self.out.read_text(encoding='utf-8'),
                                         ['GoblinMindDB'])
            return posts, tables['GoblinMindDB']['dropsAck']

        yield upload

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

    def test_receipt_filters_rows_without_sharing_counts_between_accounts(self):
        self.request.return_value['dropsAck'] = {
            'n': {'cShared': 7},
            'd': {'101': {'cShared': {'k': 3, 'q': 8}}},
        }
        posts, ack = self.emit([
            (SCOPE, f'dropsScope = "{SCOPE}", dropsN = {{ cShared = 3 }}, '
             'drops = { [101] = { cShared = { k = 1, q = 3 } } }'),
            (SCOPE, f'dropsScope = "{SCOPE}", '
             'dropsN = { cShared = 4, cOmitted = 1 }, '
             'drops = { [101] = { cShared = { k = 2, q = 5 }, '
             '                    cOmitted = { k = 1, q = 1 } } }'),
        ])
        self.assertIn('cOmitted', posts[SCOPE]['drops']['d'][101])
        self.assertEqual(ack[SCOPE], {
            'Player-1-0': {'n': {'cShared': 3},
                           'd': {'101': {'cShared': {'k': 1, 'q': 3}}},
                           'names': {}},
            'Player-1-1': {'n': {'cShared': 4},
                           'd': {'101': {'cShared': {'k': 2, 'q': 5}}},
                           'names': {}},
        })

    def test_upload_only_acks_rows_stored_under_the_caps(self):
        class QuietHandler(gs.Handler):
            def log_message(self, *args):
                pass

        with (tempfile.TemporaryDirectory() as d,
              patch.multiple(gs, DB_PATH=str(Path(d) / 'test.db'),
                             CFG_PATH=str(Path(d) / 'server.json'),
                             _BOOK_CACHE={}),
              ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler) as server):
            gs.init_db()
            thread = threading.Thread(target=server.serve_forever,
                                      daemon=True)
            thread.start()
            try:
                fields = (
                    f'dropsScope = "{SCOPE}", dropsN = {{' +
                    ', '.join(f'c{i} = 1' for i in range(1, 502)) +
                    '}, dropsName = {' +
                    ', '.join(f'c{i} = "Source {i}"'
                              for i in range(1, 502)) +
                    '}, drops = {' +
                    ', '.join(f'[{i}] = {{ c1 = {{ k = 1, q = 1 }} }}'
                              for i in range(1, 2002)) + '}')
                url = f'http://127.0.0.1:{server.server_port}'
                with self.uploader([(SCOPE, fields)], url=url) as upload:
                    for legacy_server in (False, True):
                        posts, acks = upload(legacy_server=legacy_server)
                        ack = acks[SCOPE]['Player-1-0']
                        with closing(gs.db()) as conn:
                            stored = gs.merged_drops(conn, SCOPE)
                        for key, cap in [('d', 2000), ('n', 500),
                                         ('names', 500)]:
                            with self.subTest(key=key, legacy=legacy_server):
                                self.assertEqual(
                                    len(posts[SCOPE]['drops'][key]), cap + 1)
                                self.assertEqual(len(stored[key]), cap)
                                self.assertEqual(
                                    len(ack[key]), cap,
                                    f'{key}: dropsAck must match storage')
                                self.assertEqual(ack[key], stored[key])
            finally:
                server.shutdown()
                thread.join()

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
