#!/usr/bin/env python3
"""Login version notice using the real Core.lua and the WoW sim."""
import importlib
import os
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CORE = 'addons/GoblinMind/Core/Core.lua'
LUA = os.environ.get('GOBLIN_SIM_LUA', 'lua51')
NOTICE = 'Version 1.10.0 is available (you have 1.9). Update on CurseForge.'


def core_source():
    ref = os.environ.get('GOBLIN_VERSION_TEST_REF')
    if ref:
        return subprocess.check_output(['git', 'show', f'{ref}:{CORE}'],
                                       cwd=ROOT, encoding='utf-8')
    return (ROOT / CORE).read_text(encoding='utf-8')


def login(installed, latest, *, legacy=False):
    lua = importlib.import_module(f'lupa.{LUA}').LuaRuntime()
    lua.execute((ROOT / 'brain/sim/wow_stub.lua').read_text(encoding='utf-8'))
    g = lua.globals()
    g.SlashCmdList = lua.table()
    lua.execute((ROOT / 'addons/GoblinMind/Core/Theme.lua').read_text(encoding='utf-8'),
                'GoblinMind', g.GM)
    g.GoblinMindDB.latestVersion = latest
    g._INSTALLED = installed
    lua.execute('''
        function GetAddOnMetadata(addon, key)
            assert(addon == "GoblinMind" and key == "Version")
            return _INSTALLED
        end
    ''')
    if not legacy:
        lua.execute('C_AddOns = { GetAddOnMetadata = GetAddOnMetadata }; GetAddOnMetadata = nil')
    output = []
    g.print = lambda *parts: output.append(' '.join(map(str, parts)))
    lua.execute(core_source(), 'GoblinMind', g.GM)
    g.fire_event('ADDON_LOADED', 'GoblinMind')
    g.fire_event('PLAYER_LOGIN')
    g.fire_event('PLAYER_LOGIN')
    return [line for line in output if 'Version' in line]


class VersionNoticeTests(unittest.TestCase):
    def test_newer_version_prints_once(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                output = login('1.9', '1.10.0', legacy=legacy)
                self.assertRegex('\n'.join(output),
                                 r'^\|c[0-9a-fA-F]{8}GoblinMind\|r Version ')
                self.assertEqual([line.split('|r ')[1] for line in output], [NOTICE])
                if not legacy:
                    print(f'{LUA}: {output[0]}')

    def test_patch_upgrade(self):
        self.assertEqual(len(login('1.1.9', '1.1.10')), 1)

    def test_no_notice(self):
        for installed, latest in [('1.9', '1.9.0'), ('2.0', '1.99.0'),
                                  ('1.10', '1.9.0'), ('1.2.1', '1.2.0'),
                                  ('1.9', None), ('1.9', '1.10.0-beta'),
                                  ('1.9', 42), ('1.9', '1.2.'), (None, '1.10.0'),
                                  ('dev', '1.10.0')]:
            with self.subTest(installed=installed, latest=latest):
                self.assertEqual(login(installed, latest), [])


if __name__ == '__main__':
    unittest.main()
