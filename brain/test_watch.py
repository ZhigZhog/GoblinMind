#!/usr/bin/env python3
"""Watcher regression tests (run with python brain/test_watch.py)."""
from builtins import open as real_open
from io import BytesIO
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import goblin_brain as gb


def release_response(tag, *, draft=False, prerelease=False):
    return BytesIO(json.dumps({'tag_name': tag, 'draft': draft,
                               'prerelease': prerelease}).encode())


class ReleaseCheckTests(unittest.TestCase):
    def test_stable_tag_normalization(self):
        for tag, expected in [('v1.1.1', '1.1.1'), ('1.1-Gallywix', '1.1.0'),
                              ('v1.10.2-Gallywix', '1.10.2'),
                              ('nightly', None), ('1.2.3-beta', None),
                              ('1.2.3.4', None), (42, None)]:
            with self.subTest(tag=tag), patch.object(
                    gb.urllib.request, 'urlopen', return_value=release_response(tag)) as urlopen:
                self.assertEqual(gb._latest_release_version(), expected)
                req, = urlopen.call_args.args
                self.assertEqual(req.full_url,
                    'https://api.github.com/repos/ZhigZhog/GoblinMind/releases/latest')
                self.assertEqual(urlopen.call_args.kwargs, {'timeout': gb.RELEASE_CHECK_TIMEOUT})

    def test_unpublished_releases_are_ignored(self):
        for flags in ({'draft': True}, {'prerelease': True}):
            with self.subTest(flags=flags), patch.object(
                    gb.urllib.request, 'urlopen', return_value=release_response('v1.2.0', **flags)):
                self.assertIsNone(gb._latest_release_version())

    def test_cache_refreshes_off_loop_and_clears_on_failure(self):
        cache = gb._ReleaseCheck()
        with patch.object(gb.time, 'monotonic', side_effect=[
                0, 1, 2, gb.RELEASE_CHECK_INTERVAL]), patch.object(
                gb.threading, 'Thread') as thread, patch.object(
                gb.urllib.request, 'urlopen', side_effect=[
                    release_response('v1.1.1'), TimeoutError('offline')]) as urlopen:
            cache.poll()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            self.assertIsNone(cache.version)
            urlopen.assert_not_called()
            cache.poll()
            thread.assert_called_once()
            thread.call_args.kwargs['target']()
            self.assertEqual(cache.version, '1.1.1')
            cache.poll()
            thread.assert_called_once()
            cache.poll()
            self.assertEqual(thread.call_count, 2)
            thread.call_args.kwargs['target']()
            self.assertIsNone(cache.version)
            self.assertEqual(urlopen.call_count, 2)


def capture_book_emits(on_emit):
    encode = gb._enc

    def capture(value):
        if isinstance(value, dict) and value.get('source') == 'bookfeed':
            on_emit(value)
        return encode(value)

    return capture


class InlineThread:
    def __init__(self, target, **kwargs):
        self.target = target

    def start(self):
        with patch.object(gb, '_EMIT_LOCAL', SimpleNamespace()):
            self.target()


class WatchLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='watcher lock ')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / 'goblin_brain.py'
        self.lock = self.root / 'watcher.lock'
        env = patch.multiple(gb, __file__=str(self.script), _WATCH_LOCK_FH=None)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.close_lock)

    def close_lock(self):
        if gb._WATCH_LOCK_FH:
            gb._WATCH_LOCK_FH.close()

    def start_python(self, *args):
        proc = subprocess.Popen([sys.executable, '-u', *args],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        self.assertEqual(proc.stdout.readline().strip(), b'ready')
        return proc

    def check_replaced(self, pid):
        self.lock.write_text(str(pid), encoding='ascii')
        old = self.root / 'old.lock'
        os.link(self.lock, old)
        gb._watch_single_instance()
        self.assertEqual(self.lock.read_text(encoding='ascii'), str(os.getpid()))
        self.assertEqual(old.read_text(encoding='ascii'), str(pid))

    def test_dead_watcher_pid_file_is_removed(self):
        with subprocess.Popen([sys.executable, '-c', 'pass']) as child:
            self.assertEqual(child.wait(timeout=5), 0)
        self.check_replaced(child.pid)

    def test_live_unrelated_python_does_not_own_watcher_lock(self):
        child = self.start_python('-c', 'print("ready"); input()')
        self.check_replaced(child.pid)

    def test_live_watcher_pid_is_not_overwritten(self):
        self.script.write_text('print("ready"); input()\n', encoding='ascii')
        child = self.start_python(str(self.script))
        self.lock.write_text(str(child.pid), encoding='ascii')
        with patch.object(gb.time, 'time', side_effect=[0] + [16] * 50), \
                self.assertRaises(SystemExit):
            gb._watch_single_instance()
        self.assertEqual(self.lock.read_text(encoding='ascii'), str(child.pid))

    def test_linux_reused_pid_with_unreadable_exe_is_not_a_watcher(self):
        linux = SimpleNamespace(name='posix', fsdecode=os.fsdecode,
                                path=SimpleNamespace(isdir=lambda path: path == '/proc',
                                                     basename=os.path.basename))
        with patch.object(gb, 'os', linux), \
                patch.object(linux, 'readlink', create=True,
                             side_effect=PermissionError('exe is not readable')), \
                patch.object(gb, 'open', mock_open(
                    read_data=b'/usr/bin/python3\0/opt/unrelated.py\0'), create=True):
            self.assertFalse(gb._live_watcher(1234))


class WatchTests(unittest.TestCase):
    def test_board_refresh_does_not_restore_old_prices(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'Data.lua'
            book = dict(boards={}, rosters={}, writs={}, writResults={},
                        orderResults={}, relayResults={}, backend={},
                        generated=1000, items={1: {'mb': 100}})
            gb.write_db(book, out)
            os.utime(out, (1000, 1000))
            mkstemp = tempfile.mkstemp
            published = []

            def stage_patch(*args, **kwargs):
                with patch.object(gb.tempfile, 'mkstemp', mkstemp):
                    gb.write_db(dict(book, items={1: {'mb': 200}}), out)
                published.append(out.read_text(encoding='utf-8'))
                return mkstemp(*args, **kwargs)

            with patch.multiple(gb, API_BOOK_PATH=str(Path(d) / 'book.json'),
                                API_STATE_PATH=str(Path(d) / 'state.json'),
                                _backend_cfg=dict, _install_uuid=lambda: 'test-install',
                                api_boards=lambda: {'Test': {'t': 1001}}):
                with patch.object(gb.tempfile, 'mkstemp', stage_patch):
                    self.assertTrue(gb._patch_boards_emit([out]))
                self.assertEqual(len(published), 1)
                self.assertIn('items={[1]={mb=200}}', published[0])
                self.assertIn('items={[1]={mb=200}}',
                              out.read_text(encoding='utf-8'))
                self.assertEqual(list(Path(d).iterdir()), [out])

                self.assertTrue(gb._patch_boards_emit([out]))
                text = out.read_text(encoding='utf-8')
                self.assertIn('boards={Test={t=1001}}', text)
                self.assertIn('items={[1]={mb=200}}', text)

    def watch_flush(self, *, after_read=False, identical=False, reads=None,
                    destinations=1, release_version=None, delayed_release=False):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sv = root / 'WTF' / 'Account' / 'Test' / 'SavedVariables'
            sv.mkdir(parents=True)
            sv = sv / 'GoblinMind.lua'
            now = 1000
            emitted = []
            pending_release = None
            outputs = [root / str(i) / 'Data.lua' for i in range(destinations)]
            for out in outputs:
                out.parent.mkdir()

            def tracked_open(path, *args, **kwargs):
                if reads is not None and path == str(sv):
                    reads.append(now)
                return real_open(path, *args, **kwargs)

            def flush(price, mtime):
                sv.write_text(
                    'GoblinMindSettings = { book = { t = 1000, items = '
                    f'{{ [1] = {{ mb = {price} }} }} }} }}\n',
                    encoding='utf-8')
                os.utime(sv, (mtime, mtime))

            def capture_emit(db):
                emitted.append((now, db['items'][1]['mb']))
                if after_read and len(emitted) == 1:
                    flush(200, 1001)

            # In the after-read case, the watcher first sees the new
            # mtime when the floor has already elapsed.
            ticks = iter([1300, 1305] if after_read
                         else [1005, 1299, 1300, 1305])

            class WatchThread(InlineThread):
                def __init__(self, target, *, name, **kwargs):
                    super().__init__(target, **kwargs)
                    self.name = name

                def start(self):
                    nonlocal pending_release
                    if delayed_release and self.name == 'release-check':
                        pending_release = self.target
                    else:
                        super().start()

            def sleep(_):
                nonlocal now
                now = next(ticks, None)
                if now is None:
                    raise KeyboardInterrupt
                if now == 1005:
                    if delayed_release:
                        pending_release()
                    else:
                        flush(100 if identical else 200, now)

            flush(100, now)
            consumers = (dict(OPS_CONSUMERS=(), SV_CONSUMERS=(),
                              process_bugs=lambda *args, **kwargs: [])
                         if reads is None else {})
            with patch.multiple(
                    gb, _watch_single_instance=lambda: None,
                    _api_cfg=dict, _backend_cfg=dict,
                    _install_uuid=lambda: 'test-install',
                    HIST_PATH=str(root / 'history.json'),
                    API_BOOK_PATH=str(root / 'api_book.json'),
                    SALES_PATH=str(root / 'sales.json'),
                    HIST_DAILY_PATH=str(root / 'daily.json'),
                    API_STATE_PATH=str(root / 'state.json'),
                    FILED_PATH=str(root / 'filed.json'),
                    _DEFERRED_API=[],
                    threading=SimpleNamespace(Thread=WatchThread),
                    _enc=capture_book_emits(capture_emit), **consumers), \
                    patch.object(gb.urllib.request, 'urlopen', side_effect=[
                        release_response('1.10-Gallywix') if release_version
                        else TimeoutError('offline')]), \
                    patch.object(gb, 'open', tracked_open, create=True), \
                    patch.object(gb.time, 'time', lambda: now), \
                    patch.object(gb.time, 'sleep', sleep), \
                    self.assertRaises(KeyboardInterrupt):
                gb.cmd_watch(str(root / 'AppData.lua'), list(map(str, outputs)),
                             feed='book', root=d)
            data = outputs[0].read_bytes()
            db = gb._parse_sv_tables(data.decode('utf-8'), ['GoblinMindDB'])
            self.assertEqual(db['GoblinMindDB']['items'][1]['mb'], emitted[-1][1])
            self.assertEqual(db['GoblinMindDB'].get('latestVersion'), release_version)
            for out in outputs[1:]:
                self.assertEqual(out.read_bytes(), data)
            return emitted

    def test_flush_during_cooldown_emits_at_floor(self):
        self.assertEqual(self.watch_flush(), [(1000, 100), (1300, 200)])

    def test_watch_emits_release_version(self):
        self.watch_flush(release_version='1.10.0')

    def test_release_refresh_emits_without_a_file_change(self):
        self.assertEqual(self.watch_flush(release_version='1.10.0', delayed_release=True),
                         [(1000, 100), (1005, 100)])

    def test_flush_after_read_is_not_acknowledged_by_first_emit(self):
        self.assertEqual(self.watch_flush(after_read=True),
                         [(1000, 100), (1300, 200)])

    def test_identical_autosave_does_not_emit(self):
        self.assertEqual(self.watch_flush(identical=True), [(1000, 100)])

    def test_one_sv_read_per_poll_with_consumers_and_emit(self):
        reads = []
        self.assertEqual(self.watch_flush(reads=reads), [(1000, 100), (1300, 200)])
        self.assertEqual(reads, [1000, 1005, 1299, 1300, 1305])

    def test_one_encode_per_book_emit_with_two_destinations(self):
        self.assertEqual(self.watch_flush(destinations=2),
                         [(1000, 100), (1300, 200)])

    def test_snapshot_flushed_during_pull_reaches_history(self):
        for pull in ('api', 'backend'):
            with self.subTest(pull=pull), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                sv = root / 'WTF' / 'Account' / 'Test' / 'SavedVariables' / 'GoblinMind.lua'
                sv.parent.mkdir(parents=True)
                history = root / 'history.json'
                now, pulled = 1000, False
                ticks = iter([1005, 1010, 1305])
                emitted = []

                def flush(price):
                    sv.write_text(
                        'GoblinMindSettings = { book = { '
                        f't = {now}, items = {{ [1] = {{ mb = {price} }} }} }} }}\n',
                        encoding='utf-8')
                    os.utime(sv, (now, now))

                def pull_feed(_):
                    nonlocal pulled
                    self.assertEqual(now, 1005)
                    flush(200)
                    pulled = True

                def sleep(_):
                    nonlocal now
                    now = next(ticks, None)
                    if now is None:
                        raise KeyboardInterrupt
                    if now == 1010:
                        flush(300)

                flush(100)
                with patch.multiple(
                        gb, _watch_single_instance=lambda: None,
                        _api_cfg=lambda: {'client_id': 'test', 'poll_minutes': 0.08}
                        if pull == 'api' and not pulled else {},
                        _backend_cfg=lambda: {'url': 'https://test.invalid',
                                              'upload': False, 'poll_minutes': 0.08}
                        if pull == 'backend' and not pulled else {},
                        api_poll=pull_feed, backend_pull=pull_feed,
                        _install_uuid=lambda: 'test-install',
                        HIST_PATH=str(history),
                        SALES_PATH=str(root / 'sales.json'),
                        HIST_DAILY_PATH=str(root / 'daily.json'),
                        API_STATE_PATH=str(root / 'state.json'),
                        API_BOOK_PATH=str(root / 'api_book.json'),
                        FILED_PATH=str(root / 'filed.json'),
                        _DEFERRED_API=[],
                        threading=SimpleNamespace(Thread=InlineThread),
                        _enc=capture_book_emits(
                            lambda db: emitted.append(db['items'][1]['mb']))), \
                        patch.object(gb.urllib.request, 'urlopen',
                                     side_effect=TimeoutError('offline')), \
                        patch.object(gb.time, 'time', lambda: now), \
                        patch.object(gb.time, 'sleep', sleep), \
                        self.assertRaises(KeyboardInterrupt):
                    gb.cmd_watch(str(root / 'AppData.lua'), [str(root / 'Data.lua')],
                                 feed='book', root=d)
                self.assertEqual(emitted, [100, 200, 300])
                samples = json.loads(history.read_text())['default']['1']
                self.assertEqual([row[:2] for row in samples],
                                 [[1000, 100], [1005, 200], [1010, 300]])


if __name__ == '__main__':
    unittest.main()
