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

import goblin_brain as gb
import goblin_server as gs


SCOPE = 'Normal-Alliance'


class DropUploadTests(unittest.TestCase):
    def emit(self, accounts, *, error=None):
        with self.uploader(accounts, error=error) as upload:
            return upload()

    @contextmanager
    def uploader(self, accounts, *, error=None, url=None):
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

            backend_req = gb._backend_req
            legacy = False

            def post(*args):
                response = backend_req(*args)
                if legacy:
                    response.pop('dropsAck', None)
                return response

            request = Mock(return_value={'items': 1},
                           side_effect=post if url else error)
            out = root / 'Data.lua'
            cfg = {'url': url or 'https://test.invalid', 'key': 'test-only',
                   'upload_heartbeat_minutes': 0}

            def upload(*, legacy_server=False):
                nonlocal legacy
                legacy = legacy_server
                request.reset_mock()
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

            with patch.multiple(
                    gb, _backend_cfg=lambda: cfg, _backend_req=request,
                    _install_uuid=lambda: 'test-install',
                    API_STATE_PATH=str(root / 'state.json'),
                    API_BOOK_PATH=str(root / 'book.json'),
                    HIST_PATH=str(root / 'history.json'),
                    FILED_PATH=str(root / 'filed.json')):
                yield upload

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
                        posts, ack = upload(legacy_server=legacy_server)
                        with closing(gs.db()) as conn:
                            stored = gs.merged_drops(conn, SCOPE)
                        for key, cap in [('d', 2000), ('n', 500),
                                         ('names', 500)]:
                            with self.subTest(key=key, legacy=legacy_server):
                                self.assertEqual(
                                    len(posts[SCOPE]['drops'][key]), cap + 1)
                                self.assertEqual(len(stored[key]), cap)
                                self.assertEqual(
                                    len(ack[SCOPE][key]), cap,
                                    f'{key}: dropsAck must match storage')
                                self.assertEqual(ack[SCOPE][key], stored[key])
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
