"""What happens to an installed Pack when the game underneath it changes."""
import json
from pathlib import Path
import re
import struct
import tempfile
import unittest
from unittest.mock import patch

from tests import requires_game, REFERENCE, SRC
import database
from database import decode, table_version
from game_compat import MANIFEST, addon_record, check, game_version, make_manifest, manifest_addons, read_manifest, steam_build
from ingame_installer import detect_installed_mode, prepare_payload
from pack_io import read_pack, write_pack
import trainer_core
from trainer_core import GAME, PACK_NAME, Options, additive_change, build

MARKER = {'wh3_personal_trainer_marker.txt': b'WH3-PERSONAL-TRAINER-v1', 'wh3pt_mode.txt': b'ingame-v2'}


def table(version, body=b''):
    return b'\xfc\xfd\xfe\xff' + struct.pack('<I', version) + b'\1' + struct.pack('<I', 0) + body


class FakeGame:
    """A Steam-shaped install whose db.pack holds only the tables a test names."""

    def __init__(self, root, tables):
        self.root = Path(root)
        self.path = self.root / 'steamapps/common/Total War WARHAMMER III'
        (self.path / 'data').mkdir(parents=True)
        (self.path / 'Warhammer3.exe').write_bytes(b'fixture')
        (self.root / 'steamapps/appmanifest_1142710.acf').write_text('"AppState"\n{\n\t"buildid"\t\t"123"\n}\n')
        self.write(tables)

    def write(self, tables):
        (self.path / 'data/db.pack').write_bytes(
            write_pack({f'db\\{name}\\data__': data for name, data in tables.items()}, pack_type=1))

    def pack(self, tracked, extra=None, version=trainer_core.VERSION, addons=None):
        files = dict(MARKER, **{MANIFEST: make_manifest(self.path, tracked, version, addons)}, **(extra or {}))
        target = self.path / 'data' / PACK_NAME
        target.write_bytes(write_pack(files))
        return target


class CompatibilityTests(unittest.TestCase):
    TABLES = {'main_units_tables': table(7, b'a'), 'effects_tables': table(2, b'b'), 'other_tables': table(1, b'c')}
    TRACKED = {'main_units_tables', 'effects_tables'}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = FakeGame(temp.name, self.TABLES)
        self.pack = self.game.pack(self.TRACKED)

    def changed(self, **updates):
        self.game.write(dict(self.TABLES, **updates))
        return check(self.game.path, self.pack)

    def test_buff_recheck_on_patch_and_restored_optional_table(self):
        scan = dict(enabled=False, reason='unsupported', ids=[], skipped=0)
        manifest = make_manifest(self.game.path, self.TRACKED, trainer_core.VERSION, buff_scan=scan)
        self.pack.write_bytes(write_pack({**MARKER, MANIFEST: manifest}))
        self.assertTrue(check(self.game.path, self.pack).usable)
        with patch('game_compat.steam_build', return_value='124'):
            self.assertFalse(check(self.game.path, self.pack).usable)
        self.assertFalse(self.changed(restored_tables=table(1)).usable)

    def test_buff_history_from_legacy_through_pause_and_resume(self):
        from ingame_installer import previous_buff_ids, buff_notes
        self.game.pack(self.TRACKED, {r'script\campaign\mod\wh3pt_panel.lua':
            b'["buffs"]={{["id"]="a_keep"},{["id"]="a_old"}},["build"]={},["id"]="a_ignore"'})
        for enabled in (False, True):
            scan = dict(enabled=enabled, ids=['a_keep', 'a_new'] if enabled else [], skipped=2, filtered=0)
            manifest = make_manifest(self.game.path, self.TRACKED, trainer_core.VERSION, buff_scan=scan)
            with patch('ingame_installer._prepare_payload', return_value=write_pack({**MARKER, MANIFEST: manifest})):
                self.pack.write_bytes(prepare_payload(self.game.path))
            self.assertTrue(check(self.game.path, self.pack).usable)
            if not enabled:
                self.assertEqual(previous_buff_ids(self.pack), {'a_keep', 'a_old'})
        notes = buff_notes(read_manifest(self.pack)['buff_scan'])
        self.assertIn('新增 1，移除 1，异常跳过 2', notes[0])

    def test_unchanged_game_is_current(self):
        status = check(self.game.path, self.pack)
        self.assertEqual(status.state, 'current')
        self.assertTrue(status.usable)
        self.assertEqual(status.manifest['steam_build'], '123')
        self.assertEqual(status.manifest['trainer_version'], trainer_core.VERSION)

    def test_patch_that_leaves_our_tables_alone_stays_usable(self):
        status = self.changed(other_tables=table(1, b'patched'))
        self.assertEqual(status.state, 'compatible')
        self.assertTrue(status.usable)

    def test_changed_content_of_a_tracked_table_is_stale(self):
        status = self.changed(main_units_tables=table(7, b'patched'))
        self.assertEqual(status.state, 'stale')
        self.assertFalse(status.usable)
        self.assertEqual(status.changes, ['main_units_tables 内容变化'])

    def test_table_version_bump_is_named(self):
        status = self.changed(main_units_tables=table(8, b'a'))
        self.assertEqual(status.changes, ['main_units_tables v7 → v8'])
        self.assertIn('v7 → v8', status.describe())

    def test_removed_table_is_stale(self):
        tables = dict(self.TABLES)
        del tables['effects_tables']
        self.game.write(tables)
        self.assertEqual(check(self.game.path, self.pack).changes, ['effects_tables 已不存在'])

    def test_pack_without_a_manifest_is_unknown_not_assumed_good(self):
        self.pack.write_bytes(write_pack(MARKER))
        status = check(self.game.path, self.pack)
        self.assertEqual(status.state, 'unknown')
        self.assertFalse(status.usable)

    def test_unreadable_manifest_is_unknown(self):
        self.pack.write_bytes(write_pack(dict(MARKER, **{MANIFEST: b'{broken'})))
        self.assertIsNone(read_manifest(self.pack))
        self.assertEqual(check(self.game.path, self.pack).state, 'unknown')

    def test_installer_reports_a_stale_pack_and_a_healthy_one(self):
        self.assertEqual(detect_installed_mode(self.game.path).kind, 'ok')
        self.game.write(dict(self.TABLES, main_units_tables=table(8, b'a')))
        status = detect_installed_mode(self.game.path)
        self.assertEqual(status.kind, 'stale')
        self.assertIn('重新适配', status.title)
        self.assertIn('v7 → v8', status.desc)

    def test_installer_offers_an_update_when_the_installed_pack_is_older(self):
        self.game.pack(self.TRACKED, version='1.0.0', addons=addon_record(['building']))
        status = detect_installed_mode(self.game.path)
        self.assertEqual(status.kind, 'info')
        self.assertIn(trainer_core.VERSION, status.desc)
        self.assertIn('1.0.0', status.desc)
        self.assertEqual(status.addons['enabled'], [])

    def test_installer_retains_only_supported_switches_from_mixed_pack(self):
        record = addon_record(['building', 'cap', 'agent_ai', 'shop', 'ballistic', 'friendly_fire', 'siege_supply', 'town_tiers'],
                              {'cap_value': 62, 'agent_ai_value': 80, 'siege_supply_value': 13})
        self.game.pack(self.TRACKED, version='2.34.3', addons=record)
        status = detect_installed_mode(self.game.path)
        self.assertEqual(status.kind, 'info')
        self.assertIn('移除', status.desc)
        self.assertEqual(status.addons, {'enabled': ['cap', 'agent_ai', 'town_tiers'],
                                        'values': {'cap_value': 62.0, 'agent_ai_value': 80.0}})

    def test_installer_flags_packs_from_before_manifests(self):
        self.pack.write_bytes(write_pack(MARKER))
        status = detect_installed_mode(self.game.path)
        self.assertEqual(status.kind, 'stale')
        self.assertIn('需要更新', status.title)
        self.assertIsNone(status.addons)

    def test_installer_prioritises_unsafe_tables_but_preserves_addons(self):
        record = addon_record(['cap'], {'cap_value': 75})
        for version, table_name in [('2.31.0', 'building_level'), ('2.32.0', 'building_chain'),
                                    (trainer_core.VERSION, 'MAIN_UNIT')]:
            with self.subTest(version=version):
                name = f'DB/{table_name}_ownership_content_pack_junctions_tables/old'
                self.game.pack(self.TRACKED, {name: table(1)}, version=version, addons=record)
                self.assertTrue(check(self.game.path, self.pack).usable)
                status = detect_installed_mode(self.game.path)
                self.assertEqual(status.kind, 'stale')
                self.assertIn('启动退出', status.title)
                self.assertIn(version, status.desc)
                self.assertIn('更新或卸载', status.desc)
                self.assertEqual(status.addons, record)
                self.assertFalse(status.conflict or status.newer)

    def test_manifest_records_optional_modules_and_their_parameters(self):
        record = addon_record(['shop', 'cap', 'bogus'], {'cap_value': 75, 'agent_ai_value': 40})
        self.assertEqual(record, {'enabled': ['cap', 'shop'], 'values': {'cap_value': 75.0}})
        self.game.pack(self.TRACKED, addons=record)
        self.assertEqual(manifest_addons(read_manifest(self.pack)), record)
        self.assertEqual(manifest_addons({'addons': {'enabled': ['building'], 'values': {'cap_value': 'x'}}}),
                         {'enabled': ['building'], 'values': {}})
        # The module that became part of every build falls out of old records quietly.
        self.assertEqual(manifest_addons({'addons': {'enabled': ['ai', 'cap'], 'values': {}}}),
                         {'enabled': ['cap'], 'values': {}})
        self.game.pack(self.TRACKED)
        self.assertIsNone(manifest_addons(read_manifest(self.pack)))
        self.assertIsNone(manifest_addons({'addons': 'cap'}))

    def test_installer_names_the_installed_modules(self):
        self.game.pack(self.TRACKED, addons=addon_record(['town_tiers', 'cap'], {'cap_value': 50}))
        status = detect_installed_mode(self.game.path)
        self.assertEqual((status.kind, status.title), ('ok', '已安装 · 含 2 个附加模块'))
        self.assertIn('全局战斗回血上限（50 倍）', status.desc)
        self.assertIn('小城升至五级', status.desc)
        self.assertEqual(status.addons, {'enabled': ['cap', 'town_tiers'], 'values': {'cap_value': 50.0}})
        self.game.pack(self.TRACKED, addons=addon_record([]))
        status = detect_installed_mode(self.game.path)
        self.assertEqual((status.kind, status.title), ('ok', '已安装 · 纯净面板'))
        self.assertEqual(status.addons, {'enabled': [], 'values': {}})

    def test_installer_keeps_working_with_packs_that_predate_module_records(self):
        status = detect_installed_mode(self.game.path)
        self.assertEqual((status.kind, status.title), ('ok', '已安装游戏内面板'))
        self.assertIsNone(status.addons)
        self.assertIn('没有记录附加模块', status.desc)

    def test_stale_pack_still_reports_its_modules(self):
        self.game.pack(self.TRACKED, addons=addon_record(['agent_ai'], {'agent_ai_value': 80}))
        self.game.write(dict(self.TABLES, main_units_tables=table(8, b'a')))
        status = detect_installed_mode(self.game.path)
        self.assertEqual(status.kind, 'stale')
        self.assertEqual(status.addons, {'enabled': ['agent_ai'], 'values': {'agent_ai_value': 80.0}})

    def test_steam_build_is_optional(self):
        self.assertEqual(steam_build(self.game.path), '123')
        (self.game.root / 'steamapps/appmanifest_1142710.acf').unlink()
        self.assertIsNone(steam_build(self.game.path))

    @requires_game
    def test_game_version_is_optional(self):
        self.assertIsNone(game_version(self.game.path))
        self.assertRegex(game_version(GAME), r'^\d+\.\d+\.\d+$')


class PreparePayloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = FakeGame(temp.name, CompatibilityTests.TABLES)
        self.pack = self.game.pack(CompatibilityTests.TRACKED)

    def run_prepare(self, addons=None):
        with patch('ingame_installer.verify_game', side_effect=lambda game, package: package) as verify, \
                patch('build_ingame.build_ingame', return_value=(b'rebuilt', {})) as rebuild:
            result = prepare_payload(self.game.path, addons, self.pack)
        return result, rebuild, verify

    def test_matching_bundle_is_used_without_a_rebuild(self):
        result, rebuild, _ = self.run_prepare()
        self.assertEqual(result, self.pack)
        rebuild.assert_not_called()

    def test_stale_bundle_is_rebuilt_from_the_installed_game(self):
        self.game.write(dict(CompatibilityTests.TABLES, main_units_tables=table(8, b'a')))
        result, rebuild, verify = self.run_prepare()
        self.assertEqual(result, b'rebuilt')
        self.assertEqual(rebuild.call_args.args[0], self.game.path)
        verify.assert_called_once_with(self.game.path, b'rebuilt')

    def test_retired_addons_cannot_reach_the_installer_build(self):
        retired = dict.fromkeys(('building', 'shop', 'ballistic', 'friendly_fire', 'siege_supply'), True)
        retired['siege_supply_value'] = 9
        self.assertEqual(self.run_prepare(retired)[0], self.pack)
        _, rebuild, _ = self.run_prepare(dict(retired, agent_ai=True, agent_ai_value=42, cap=False, cap_value=55))
        self.assertEqual(rebuild.call_args.kwargs['addons'], {'agent_ai': True, 'agent_ai_value': 42})

    def test_addons_rebuild_without_a_verified_cache(self):
        self.assertEqual(self.run_prepare({'cap': True})[0], b'rebuilt')

    def test_version_mismatched_or_addon_tainted_bundle_rebuilds_and_data_subdir_normalizes(self):
        old_pack = self.game.pack(CompatibilityTests.TRACKED, version='2.20.0')
        with patch('ingame_installer.verify_game', side_effect=lambda game, package: package), \
                patch('build_ingame.build_ingame', return_value=(b'rebuilt', {})) as rebuild:
            self.assertEqual(prepare_payload(self.game.path, None, old_pack), b'rebuilt')
            self.assertEqual(rebuild.call_count, 1)

        tainted_pack = self.game.pack(CompatibilityTests.TRACKED, addons=addon_record(['friendly_fire']))
        with patch('ingame_installer.verify_game', side_effect=lambda game, package: package), \
                patch('build_ingame.build_ingame', return_value=(b'rebuilt', {})) as rebuild:
            self.assertEqual(prepare_payload(self.game.path, None, tainted_pack), b'rebuilt')
            self.assertEqual(rebuild.call_count, 1)

        # Selecting ".../Total War WARHAMMER III/data" normalizes to parent game root.
        self.assertEqual(trainer_core.game_path(str(self.game.path / 'data')), self.game.path.resolve())


class TableMigrationTests(unittest.TestCase):
    HANDICAP = 'campaign_difficulty_handicap_effects_tables'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        original = database.SCHEMA[self.HANDICAP]
        self.base = original['0']
        fields = [dict(f) for f in self.base] + [{'name': 'added_later', 'type': 'I32', 'default': '7'}]
        retyped = [dict(f, type='StringU8', default='') if f['name'] == 'effect_value' else dict(f) for f in self.base]
        schema = dict(original, **{'1': fields, '2': retyped})
        patcher = patch.dict(database.SCHEMA, {self.HANDICAP: schema})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.temp = temp.name

    def game_with(self, version):
        return FakeGame(self.temp, {self.HANDICAP: table(version)}).path

    def test_additive_change_detects_only_new_columns(self):
        self.assertTrue(additive_change(self.HANDICAP, 0, 1))
        self.assertFalse(additive_change(self.HANDICAP, 0, 2))

    def test_new_columns_are_filled_and_reported(self):
        payload, report = build(self.game_with(1), Options(attributes={'ward': 45}), local_dir=REFERENCE)
        path = Path(self.temp) / 'out.pack'
        path.write_bytes(payload)
        name = f'db\\{self.HANDICAP}\\zz_wh3_personal_trainer'
        version, rows = decode(self.HANDICAP, read_pack(path)[name])
        self.assertEqual(version, 1)
        self.assertTrue(all(r['added_later'] == 7 for r in rows))
        self.assertIn(f'{self.HANDICAP}: 0 → 1', report['migrations'])
        self.assertTrue(any('自动补齐新增字段' in w for w in report['warnings']))

    def test_retyped_columns_still_need_a_person(self):
        with self.assertRaisesRegex(ValueError, '需要人工迁移'):
            build(self.game_with(2), Options(attributes={'ward': 45}), local_dir=REFERENCE)


class GameDataTests(unittest.TestCase):
    @requires_game
    def test_native_table_row_bytes_survive_reencoding(self):
        from pack_io import db_header
        fragments = read_pack(Path(GAME) / 'data/db.pack', lambda n: n.startswith('db\\')
                              and n.endswith('\\data__') and n.split('\\')[1] in database.SCHEMA)
        self.assertEqual({n.split('\\')[1] for n in fragments}, set(database.SCHEMA))
        for name, source in fragments.items():
            tab = name.split('\\')[1]
            with self.subTest(table=tab):
                version, rows = decode(tab, source)
                rebuilt = database.encode(tab, version, rows)
                self.assertEqual(source[db_header(source)[2]:], rebuilt[db_header(rebuilt)[2]:])
    def test_unknown_table_version_says_what_to_do(self):
        with self.assertRaisesRegex(ValueError, 'extract_schema'):
            decode('effects_tables', table(9999))

    @requires_game
    def test_generated_tables_follow_the_installed_game(self):
        self.assertIsInstance(table_version(GAME, 'effect_bundles_tables'), int)
        with self.assertRaisesRegex(ValueError, '无法确定'):
            table_version(GAME, 'no_such_tables')

    @requires_game
    def test_real_build_records_what_it_depends_on(self):
        from build_ingame import build_ingame
        from income_data import SOURCE_TABLES as income
        from strategic_data import SOURCE_TABLES as strategic
        from skill_data import SOURCE_TABLES as skills
        from trait_data import SOURCE_TABLES as traits
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / PACK_NAME
            path.write_bytes(build_ingame()[0])
            status = check(GAME, path)
            script = read_pack(path, lambda n: n.endswith('wh3pt_panel.lua'))
        self.assertEqual(status.state, 'current')
        self.assertEqual(status.manifest['trainer_version'], trainer_core.VERSION)
        self.assertEqual(manifest_addons(status.manifest), {'enabled': [], 'values': {}})
        self.assertTrue((income | strategic | skills | traits) <= set(status.manifest['tables']))
        for name in ('battle_vortexs_tables', 'special_ability_to_invalid_usage_flags_tables'):
            with self.subTest(table=name), tempfile.TemporaryDirectory() as root:
                self.assertIn(name, status.manifest['tables'])
                game = FakeGame(root, {name: table(1, b'original')})
                pack = game.pack(status.manifest['tables'])
                game.write({name: table(1, b'patched')})
                self.assertEqual(check(game.path, pack).state, 'stale')
                self.assertEqual(detect_installed_mode(game.path).kind, 'stale')
        head = next(iter(script.values())).decode('utf-8').split('\n', 1)[0]
        self.assertIn('["trainer"]="' + trainer_core.VERSION + '"', head)

    @requires_game
    def test_every_effect_named_in_lua_exists_in_the_game(self):
        source = ''.join(path.read_text(encoding='utf-8') for path in (SRC / 'ingame').glob('*.lua'))
        names = set(re.findall(r"'(wh[0-9a-z_]*_effect[a-z0-9_]*)'", source))
        # Read the nine ritual suffixes only from their owning module. A
        # different table such as corruption_names is not a list of mortarchs.
        mortarchs = (SRC / 'ingame/mortarchs.lua').read_text(encoding='utf-8')
        block = re.search(r"\blocal\s+names\s*=\s*\{([^}]*)\}", mortarchs)
        self.assertIsNotNone(block)
        suffixes = set(re.findall(r"'([a-z_]+)'", block[1]))
        self.assertEqual(len(suffixes), 9)
        names |= {'wh3_dlc29_nag_mortarch_ritual_unlock_' + n for n in suffixes}
        self.assertGreaterEqual(len(names), 15)
        from faction_data import PERKS
        names.update(perk[2] for perk in PERKS)
        rows = []
        for name, data in read_pack(Path(GAME) / 'data/db.pack', lambda n: n.startswith('db\\effects_tables\\')).items():
            rows += decode('effects_tables', data)[1]
        missing = names - {r['effect'] for r in rows}
        self.assertEqual(missing, set())


class LuaBytecodeLimitTests(unittest.TestCase):
    @staticmethod
    def _audit_dump(blob):
        import struct
        if blob[:4] != b'\x1bLua' or blob[4] != 0x51:
            raise ValueError('Not a Lua 5.1 bytecode chunk')
        endian = '<' if blob[6] == 1 else '>'
        int_sz, size_sz, instr_sz, num_sz = blob[7], blob[8], blob[9], blob[10]
        int_fmt = endian + ({4: 'I', 8: 'Q'}[int_sz])
        size_fmt = endian + ({4: 'I', 8: 'Q'}[size_sz])
        pos = 12
        results = []

        def read_fmt(fmt, n):
            nonlocal pos
            val = struct.unpack_from(fmt, blob, pos)[0]
            pos += n
            return val

        def skip_str():
            nonlocal pos
            n = read_fmt(size_fmt, size_sz)
            pos += n

        def walk_proto():
            nonlocal pos
            skip_str()  # source
            linedef = read_fmt(int_fmt, int_sz)
            read_fmt(int_fmt, int_sz)  # lastlinedef
            nups, _nparams, _vararg, maxstack = blob[pos], blob[pos + 1], blob[pos + 2], blob[pos + 3]
            pos += 4
            ncode = read_fmt(int_fmt, int_sz)
            pos += ncode * instr_sz
            nconst = read_fmt(int_fmt, int_sz)
            for _ in range(nconst):
                ctype = blob[pos]
                pos += 1
                if ctype == 1:
                    pos += 1
                elif ctype == 3:
                    pos += num_sz
                elif ctype == 4:
                    skip_str()
            nprotos = read_fmt(int_fmt, int_sz)
            for _ in range(nprotos):
                walk_proto()
            nlines = read_fmt(int_fmt, int_sz)
            pos += nlines * int_sz
            nlocvars = read_fmt(int_fmt, int_sz)
            events = []
            for _ in range(nlocvars):
                skip_str()
                startpc = read_fmt(int_fmt, int_sz)
                endpc = read_fmt(int_fmt, int_sz)
                events.append((startpc, 1))
                events.append((endpc, -1))
            events.sort(key=lambda item: (item[0], item[1]))
            cur = peak_locals = 0
            for _, delta in events:
                cur += delta
                if cur > peak_locals:
                    peak_locals = cur
            nupvals = read_fmt(int_fmt, int_sz)
            for _ in range(nupvals):
                skip_str()
            results.append((linedef, nups, peak_locals, maxstack))

        walk_proto()
        return results

    def test_lua51_bytecode_limits(self):
        from lupa import lua51
        runtime = lua51.LuaRuntime(encoding=None)
        dumper = runtime.eval('function(src, name) local fn, err = loadstring(src, name); assert(fn, err); return string.dump(fn) end')
        panel_parts = [
            'local CATALOG = {}; local STRATEGIC = {town_tiers={routes={}, skipped={}, locks={}}, factions={}, resources={}, units={}, ancillaries={}}',
            'local UI_FONTS = {}; local SKILL_DATA = {}; local TRAIT_DATA = {}',
        ]
        for name in (
            'buff_link.lua', 'buffs.lua', 'manual_battle.lua', 'target_actions.lua',
            'mortarchs.lua', 'town_tiers.lua', 'auto_upgrade.lua', 'auto_skills.lua',
            'teleport.lua', 'ancillaries.lua', 'campaign_ops.lua', 'income.lua',
            'profile.lua', 'elite_tabs.lua', 'kit.lua', 'faction_mechanics.lua',
            'faction_actions.lua', 'faction_view.lua', 'views.lua', 'panel.lua',
        ):
            panel_parts.append((SRC / 'ingame' / name).read_text(encoding='utf-8'))
        battle_parts = [
            'local ENEMY_SUMMONS = {}; local GENERAL_DATA = {}; local BUFF_DATA = {}; local QUICK_DATA = {}',
            (SRC / 'ingame/buff_link.lua').read_text(encoding='utf-8'),
            (SRC / 'ingame/quick_charge.lua').read_text(encoding='utf-8'),
            (SRC / 'ingame/general_tactics.lua').read_text(encoding='utf-8'),
            (SRC / 'ingame/battle.lua').read_text(encoding='utf-8'),
        ]
        for chunk_name, parts in (('wh3pt_panel.lua', panel_parts), ('wh3pt_battle.lua', battle_parts)):
            with self.subTest(chunk=chunk_name):
                blob = dumper('\n'.join(parts).encode('utf-8'), chunk_name.encode('utf-8'))
                for linedef, nups, peak_locals, maxstack in self._audit_dump(bytes(blob)):
                    self.assertLessEqual(nups, 45, f'{chunk_name} line {linedef}: nups={nups}')
                    self.assertLessEqual(peak_locals, 170, f'{chunk_name} line {linedef}: peak_locals={peak_locals}')
                    self.assertLessEqual(maxstack, 220, f'{chunk_name} line {linedef}: maxstack={maxstack}')


if __name__ == '__main__':
    unittest.main()
