import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests.test_compat import FakeGame, table
from database import SCHEMA
from game_compat import MANIFEST, seal_manifest
import ingame_installer as ui
from pack_io import read_pack, write_pack
import trainer_core as core
from tools.extract_schema import extract
from tools import release_info
from tools.sync_installer import sha256, sync_installer


class ReleaseArchiveTests(unittest.TestCase):
    def test_sync_only_verified_installers_preserves_older_and_same_version_builds(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp) / 'dist'
            release = dist / 'releases' / 'v2.10.0-game-9.0.6'
            release.mkdir(parents=True)
            name = '战锤3内置修改器安装器 v2.10.0（游戏 9.0.6）.exe'
            source, target = release / name, dist / name
            old = dist / name.replace('2.10.0', '2.9.0')
            other = dist / name.replace('9.0.6', '9.0.5')
            tool = dist / '诊断工具.exe'
            for p in (old, other, tool, target):
                p.write_bytes(b'previous')
            source.write_bytes(b'verified')
            info = dict(version='2.10.0', game_version='9.0.6', exe_sha256=sha256(source))
            (release / 'build-info.json').write_text(json.dumps(info), encoding='utf8')
            source.write_bytes(b'corrupt')
            with self.assertRaises(ValueError):
                sync_installer(release)
            self.assertEqual(target.read_bytes(), b'previous')
            self.assertTrue(old.exists())
            source.write_bytes(b'verified')
            sync_installer(release)
            sync_installer(release)
            self.assertEqual(target.read_bytes(), b'verified')
            self.assertFalse(old.exists())
            self.assertEqual(other.read_bytes(), b'previous')
            self.assertEqual(tool.read_bytes(), b'previous')
            backups = list(release.parent.glob('previous-*'))
            self.assertEqual(len(backups), 1)
            for p in (old, target):
                self.assertEqual((backups[0] / p.name).read_bytes(), b'previous')
            newer = dist / name.replace('2.10.0', '2.11.0')
            target.rename(newer)
            sync_installer(release)
            self.assertFalse(target.exists())
            self.assertEqual(newer.read_bytes(), b'verified')

    def test_only_listed_references_ship_from_a_source_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'tools').mkdir()
            refs = root / 'reference'
            refs.mkdir()
            (refs / 'listed.pack').write_bytes(b'listed')
            (refs / 'local.pack').write_bytes(b'private')
            catalog = root / 'tools/release-references.txt'
            catalog.write_text('listed.pack\n', encoding='utf-8')
            with patch.object(release_info, 'ROOT', root):
                self.assertEqual(release_info.release_references(), [refs / 'listed.pack'])
                for invalid in ('missing.pack', './listed.pack', '../reference/listed.pack',
                                (refs / 'listed.pack').as_posix(), 'listed.pack\nLISTED.pack'):
                    with self.subTest(invalid=invalid):
                        catalog.write_text(invalid + '\n', encoding='utf-8')
                        with self.assertRaises(ValueError):
                            release_info.release_references()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = FakeGame(self.root, {'effects_tables': table(2)})
        self.target = self.game.pack(['effects_tables'])
        self.files = read_pack(self.target)
        self.files[core.MARKER_FILE] = core.MARKER
        self.files['script\\test.lua'] = b'return 1'
        seal_manifest(self.files)
        self.payload = write_pack(self.files)
        self.target.write_bytes(self.payload)
        self.history = self.root / 'history'
        self.enterContext(patch.object(core, 'running', return_value=False))

    def view(self):
        view = Mock(_busy=False)
        view.path.get.return_value = str(self.game.path)
        return view

    def test_isolate_instead_of_deleting_foreign_or_truncated_files(self):
        for damaged in (b'PFH5', write_pack({'someone_elses_mod': b'keep me'})):
            with self.subTest(damaged=damaged):
                self.target.write_bytes(damaged)
                self.assertTrue(ui.detect_installed_mode(self.game.path).conflict)
                with self.assertRaises(ValueError):
                    core.uninstall(self.game.path, self.history)
                with self.assertRaises(ValueError):
                    core.install(self.game.path, self.payload, self.history)
                saved = core.quarantine_conflict(self.game.path)
                self.assertEqual((saved.suffix, saved.read_bytes()), ('.disabled', damaged))
                self.assertFalse(self.target.exists())
                core.install(self.game.path, self.payload, self.history)
                with self.assertRaises(ValueError):
                    core.quarantine_conflict(self.game.path)
                self.assertEqual(saved.read_bytes(), damaged)

    def test_recovery_cancel_and_active_game_leave_conflict_in_place(self):
        self.target.write_bytes(b'damaged')
        view = self.view()
        with patch.object(ui.messagebox, 'askyesno', return_value=False):
            ui.Installer.recover(view)
        with patch.object(core, 'running', return_value=True), self.assertRaisesRegex(ValueError, '退出游戏'):
            core.quarantine_conflict(self.game.path)
        self.assertEqual(self.target.read_bytes(), b'damaged')

    def test_readonly_history_falls_back_on_update_and_uninstall(self):
        blocked = self.root / 'readonly'
        blocked.touch()
        with patch.object(core, 'user_data_dir', return_value=self.root / 'profile'):
            core.install(self.game.path, self.payload, blocked)
            self.assertTrue(core.uninstall(self.game.path, blocked))
        backup = self.root / 'profile/history' / (core.sha(self.payload) + '.pack')
        self.assertEqual(backup.read_bytes(), self.payload)

    def test_both_backup_locations_fail_original_retained(self):
        with patch.object(core, 'atomic_write', side_effect=PermissionError), self.assertRaisesRegex(OSError, '原包已保留'):
            core.uninstall(self.game.path, self.history)
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_verify_reports_the_actual_installed_pack_and_missing_install(self):
        view = self.view()
        ui.Installer.verify_only(view)
        self.assertIn('已安装包', view.log.call_args.args[0])
        self.target.write_bytes(b'PFH5')
        ui.Installer.verify_only(view)
        self.assertTrue(view._draw_badge.call_args.args[0].conflict)
        self.assertIn('未通过', view.log.call_args.args[0])
        self.target.write_bytes(self.payload)
        self.game.write({'effects_tables': table(3)})
        ui.Installer.verify_only(view)
        self.assertEqual(view._draw_badge.call_args.args[0].kind, 'stale')
        self.assertIn('未通过', view.log.call_args.args[0])
        self.target.unlink()
        with patch.object(ui, 'verify_game', return_value=self.payload):
            ui.Installer.verify_only(view)
        self.assertIn('尚未安装', view.log.call_args.args[0])

    def test_data_changed_without_length_change_detected_and_can_repair(self):
        altered = dict(self.files, **{'script\\test.lua': b'return 2'})
        self.target.write_bytes(write_pack(altered))
        self.assertEqual(ui.detect_installed_mode(self.game.path).kind, 'error')
        with self.assertRaisesRegex(ValueError, '内容校验失败'):
            core.install(self.game.path, write_pack(altered), self.history)
        core.install(self.game.path, self.payload, self.history)
        self.assertEqual(ui.detect_installed_mode(self.game.path).kind, 'ok')

    def test_settings_failure_finishes_deploy_and_strings_parse_as_booleans(self):
        file = self.root / 'settings.json'
        file.write_text('{"addons":{"agent_ai":"false","cap":"true","building":"0","ballistic":1,"town_tiers":1}}')
        selected = ui.load_settings(file)['addons']
        self.assertEqual(selected, {'cap': True, 'agent_ai': False, 'town_tiers': True, 'slots': False})
        view = self.view()
        with patch.object(ui, 'save_settings', side_effect=PermissionError('read-only')):
            ui.Installer._finish_deploy(view, str(self.game.path), self.target, saved=({}, {}))
        view._set_busy.assert_called_once_with(False)
        state = view._draw_badge.call_args.args[0]
        self.assertEqual(state.kind, 'ok')
        self.assertIn('设置未能保存', state.desc)
        self.assertIn('已安装', view.log.call_args.args[0])

    def test_current_accepts_old_installs_and_protects_future_version(self):
        self.game.pack(['effects_tables'], version='2.22.7')
        core.install(self.game.path, self.payload, self.history)
        self.assertNotEqual(read_pack(self.target)[core.MARKER_FILE], b'WH3-PERSONAL-TRAINER-v1')
        major, minor, _ = map(int, core.VERSION.split('.'))
        self.game.pack(['effects_tables'], version=f'{major}.{minor + 1}.0')
        original = self.target.read_bytes()
        self.assertTrue(ui.detect_installed_mode(self.game.path).newer)
        with self.assertRaisesRegex(ValueError, '较新版本'):
            core.install(self.game.path, self.payload, self.history)
        self.assertEqual(self.target.read_bytes(), original)

    def test_missing_content_record_is_an_error_for_new_packs(self):
        files = dict(self.files)
        del files[MANIFEST]
        self.target.write_bytes(write_pack(files))
        self.assertEqual(ui.detect_installed_mode(self.game.path).kind, 'error')
        core.install(self.game.path, self.payload, self.history)
        self.assertEqual(ui.detect_installed_mode(self.game.path).kind, 'ok')

    def test_packaged_workshop_references_precede_local_game_overrides(self):
        ident, name = core.MODS['blood']
        refs = self.root / 'references'
        local = refs / 'workshop' / name
        local.parent.mkdir(parents=True)
        local.touch()
        (self.game.path / 'data' / name).touch()
        self.assertEqual(core.discover(self.game.path, local_dir=refs)['blood'], local)
        override = self.root / 'workshop' / ident / name
        override.parent.mkdir(parents=True)
        override.touch()
        self.assertEqual(core.discover(self.game.path, self.root / 'workshop', refs)['blood'], override)

    def test_junction_guard_precedes_any_write_and_operations_are_serialized(self):
        with patch.object(Path, 'is_junction', autospec=True, side_effect=lambda p: p.name == 'data'):
            with self.assertRaisesRegex(ValueError, '联接点'):
                core.uninstall(self.game.path, self.history)
        @core.exclusive_pack_operation
        def competing(game):
            return core.uninstall(game, self.history)
        with self.assertRaisesRegex(ValueError, '另一项安装'):
            competing(self.game.path)
        self.assertEqual(self.target.read_bytes(), self.payload)


class FormatTests(unittest.TestCase):
    def test_composite_key_keeps_the_matching_native_new_column(self):
        t = 'campaign_difficulty_handicap_effects_tables'
        old = SCHEMA[t]['0']
        extra = {'name': 'new_column', 'type': 'I32', 'default': '0'}
        common = {k['name']: 'x' for k in old if k.get('is_key')}
        rows = [dict(common, human=False), dict(common, human=True)]
        base = [dict(rows[1], new_column=17), dict(rows[0], new_column=23)]
        with patch.dict(SCHEMA[t], {'77': old + [extra]}):
            core.migrate_fields(t, 0, 77, rows, base)
            self.assertEqual([r['new_column'] for r in rows], [23, 17])
            with self.assertRaisesRegex(ValueError, '多组新增值'):
                core.migrate_fields(t, 0, 77, rows, base + [dict(base[0], new_column=9)])

    def test_time_independent_pack_and_conflicting_ability_ids(self):
        files = {'abc': b'abc'}
        self.assertEqual(struct.unpack_from('<I', write_pack(files), 24)[0], 0)
        occupied = {1910401, 1910402}
        self.assertEqual([core.allocate_ability_id(occupied, 1910401) for _ in range(2)], [1910403, 1910404])

    def test_bad_compressed_entry_and_timestamp_index_raise_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.pack'
            for flags, index, data in ((4, struct.pack('<IB', 1, 1) + b'x\0', b'!'),
                                       (68, b'\0' * 5, b'')):
                path.write_bytes(b'PFH5' + struct.pack('<6I', flags, 0, 0, 1, len(index), 0) + index + data)
                with self.assertRaises(ValueError):
                    read_pack(path)

    def test_schema_format_changes_fail_before_writing_empty_definitions(self):
        for raw in ('', '        "demo": [\n            changed_format: 1,\n        ],'):
            with self.assertRaisesRegex(ValueError, 'demo'):
                extract(raw, ['demo'])
