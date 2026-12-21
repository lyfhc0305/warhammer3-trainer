"""Local, optional Mod elite package and both campaign roster paths."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from lupa.lua51 import LuaError
from tests import GAME, default_ingame_files, link_stock_db, requires_game, test_elite_mods
from database import decode, encode
import elite_preload as preload
from pack_io import read_pack, write_pack
import preload_store as store
from shop_addon import decode_loc, encode_loc
from trainer_core import PACK_NAME, sha

MODEL = 'wh2_dlc09_tmb_cav_necropolis_knights_ror'
ORDER = 'mod "units.pack"; mod "support.pack";'
ENABLE = f'mod "{preload.NAME}"; '
CLONE = 'wh3pt_ror_storm-tank'
TANK = 'hjc_emp_veh_steam_tank_patriarchs_storm'


def db(table, version, *rows):
    return {f'db\\{table}_tables\\fixture': encode(table + '_tables', version, rows)}


def unit(key, **updates):
    return dict(dict(unit=key, land_unit=MODEL, caste='monstrous_cavalry', is_renown=True,
                     campaign_cap=1, num_men=1, recruitment_cost=876, upkeep_cost=98,
                     porthole_camera='tmb_necro_knights', audio_voiceover_actor_group='wh_main_vo_actor_default',
                     ui_unit_group_land='wh2_dlc09_tmb_necroserpent_spear'), **updates)


def setup(game):
    data = game / 'data'
    data.mkdir(parents=True)
    (game / 'Warhammer3.exe').touch()
    link_stock_db(data / 'db.pack')
    (game / 'used_mods.txt').write_text(ORDER)
    (data / 'units.pack').write_bytes(write_pack({
        **db('main_units', 7, unit('storm-tank'), unit('sea-monster', is_renown=False),
             unit('random-zombie', is_renown=False), unit('champion', caste='hero'), unit('admiral', is_naval=True),
             unit('bad;id'), unit('missing-land', land_unit='missing'), unit('bad-set'), unit(MODEL)),
        **db('unit_set_to_unit_junctions', 1, dict(unit_record='bad-set', unit_set='missing_set_fixture')),
        r'script\campaign\mod\ignored.lua': b'error("unsafe")',
        r'db\main_unit_ownership_content_pack_junctions_tables\ignored': b'ignored'}, 3))
    (data / 'support.pack').write_bytes(write_pack({
        **db('mercenary_unit_groups', 3, dict(key='sea-group', unit_record='sea-monster'),
             dict(key='other-group', unit_record='random-zombie')),
        **db('mercenary_pool_to_groups_junctions', 3, dict(key=1921000000, group='sea-group', pool=preload.SPECIAL),
             dict(key=1921000001, group='other-group', pool='raise_dead')),
        r'text\db\fixture.loc': encode_loc([('land_units_onscreen_name_' + MODEL, '测试|精英~[[x]]', False)])}, 3))
    # Disabled and unrelated sources must stay out of the selection.
    (data / 'unused.pack').write_bytes(write_pack(db('main_units', 7, unit('unused')), 3))
    (data / PACK_NAME).write_bytes(write_pack({'core': b'untouched'}, 4))


def add_dependency(payload, name):
    deps = name.encode() + b'\0'
    return payload[:8] + struct.pack('<II', 1, len(deps)) + payload[16:28] + deps + payload[28:]


def model_fixture(path, model, key):
    """Copy one known-good land/appearance pair under a synthetic unit ID."""
    files = {}
    for table, column in [('land_units', 'key'), ('unit_variants', 'unit')]:
        name = table + '_tables'
        for raw in read_pack(path, lambda n: n.startswith('db\\' + name + '\\')).values():
            version, records = decode(name, raw)
            row = next((r for r in records if r[column] == model and not r.get('faction')), None)
            if row:
                files.update(db(table, version, {**row, column: key}))
                break
        else:
            raise AssertionError(name)
    return files


@requires_game
class ElitePreloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name) / 'pristine'
        setup(cls.base)
        with patch.object(preload, 'game_version', return_value='9.0.6'):
            cls.seed = store.scan(cls.base, Path(tmp.name))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ca = Path(tmp.name) / 'ca'
        self.game = Path(tmp.name) / 'game'
        shutil.copytree(self.base, self.game)
        self.data = self.game / 'data'
        self.list = self.game / 'used_mods.txt'
        self.path = self.data / preload.NAME
        self.preview = replace(self.seed, game=self.game.resolve())
        self.enterContext(patch.object(preload, 'game_version', return_value='9.0.6'))
        self.enterContext(patch.object(store, 'running', return_value=False))
        self.enterContext(patch.object(store, 'user_data_dir', return_value=self.ca))

    def save(self):
        return store.save(self.game, self.preview, self.ca)

    def review(self):
        return store.review(self.game, self.ca)

    def test_install_check_skips_only_broken_tank_and_reaccepts_repaired_model(self):
        # Reproduce the unresolved land_units key in the old startup report.
        # Never require, execute or blacklist the contributor's actual Mod.
        mod = self.data / 'test-tank.pack'
        pair = model_fixture(self.data / 'db.pack', MODEL, TANK)
        files = {**db('main_units', 7, unit(TANK, land_unit=TANK)), **pair}
        mod.write_bytes(write_pack(files, 3))
        order = ORDER + 'mod "test-tank.pack";'
        self.list.write_text(order)
        valid = self.review()
        self.assertTrue(valid.can_save and valid.show_after_install)
        self.assertFalse(valid.at_risk or self.path.exists())
        self.assertEqual({u['id'] for u in valid.preview.units}, {TANK, 'storm-tank', 'sea-monster'})
        store.save(self.game, valid.preview, self.ca)
        self.list.write_text(ENABLE + order)
        mod.write_bytes(write_pack({n: b for n, b in files.items() if 'land_units_tables' not in n}, 3))
        stale = self.review()
        self.assertTrue(stale.show_after_install and stale.at_risk and stale.can_save)
        self.assertEqual(stale.removed, {TANK: mod.name})
        self.assertFalse(stale.added)
        self.assertIn(f'{mod.name} / {TANK}  缺少陆战记录 land_units.key = {TANK}', stale.preview.skipped)
        self.assertEqual({u['id'] for u in stale.preview.units}, {'storm-tank', 'sea-monster'})
        self.assertEqual(self.path.read_bytes(), valid.preview.payload)
        with self.assertRaisesRegex(ValueError, '不符'):
            store.check_launch(self.game, self.ca)
        store.save(self.game, stale.preview, self.ca)
        self.assertEqual((store.backups(self.game) / (stale.previous + '.pack')).read_bytes(), valid.preview.payload)
        store.check_launch(self.game, self.ca)
        for raw in read_pack(self.path).values():
            self.assertNotIn(TANK.encode(), raw)
            self.assertNotIn(TANK.encode('utf-16-le'), raw)
        mod.write_bytes(write_pack({n: b for n, b in files.items() if 'unit_variants_tables' not in n}, 3))
        self.assertIn(f'缺少默认外观 unit_variants.unit = {TANK}', '\n'.join(self.review().preview.skipped))
        mod.write_bytes(write_pack(files, 3))
        repaired = self.review()
        self.assertEqual(repaired.added, {TANK})
        self.assertFalse(repaired.removed)
        self.assertEqual(repaired.preview.payload, valid.preview.payload)
        self.assertEqual(self.list.read_text(), ENABLE + order)

    def test_matching_older_marker_does_not_request_a_rewrite(self):
        self.save()
        files = read_pack(self.path)
        meta = json.loads(files[preload.MARKER])
        meta['version'] = '2.46.0'
        meta.pop('modules', None)  # v2.46 predates saved module choices
        files[preload.MARKER] = json.dumps(meta).encode()
        old = write_pack(files, 3)
        self.path.write_bytes(old)
        self.list.write_text(ENABLE + ORDER)
        store.check_launch(self.game, self.ca)
        review = self.review()
        self.assertEqual(review.preview.modules, preload.Modules(True, True, True, True))
        self.assertTrue(review.matches)
        self.assertFalse(review.at_risk or review.show_after_install or review.can_save)
        self.assertNotEqual(review.preview.payload, old)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertFalse(store.backups(self.game).exists())
        # Same inputs but changed generated content still needs a fresh review.
        different = replace(review, preview=replace(review.preview, content='changed'))
        self.assertTrue(different.at_risk and different.show_after_install and different.can_save)

    def test_recheck_tracks_added_removed_and_reordered_mods_without_writing(self):
        self.save()
        self.list.write_text(ENABLE + 'mod "unused.pack"; mod "units.pack";')
        change = self.review()
        self.assertEqual(change.removed, {'sea-monster': 'units.pack'})
        self.assertEqual(change.added, {'unused'})
        self.assertTrue(change.at_risk and change.can_save)
        self.list.write_text('mod "support.pack"; mod "units.pack";')
        order = self.review()
        self.assertTrue(order.show_after_install and order.can_save)
        self.assertFalse(order.at_risk or order.added or order.removed)
        with self.assertRaisesRegex(ValueError, '已变化'):
            store.save(self.game, change.preview, self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)

    def test_review_empty_or_incomplete_selection_preserves_the_existing_addon(self):
        self.list.write_text('')
        empty = self.review()
        self.assertFalse(empty.show_after_install or empty.error or empty.can_save)
        self.list.write_text(ENABLE)
        missing = self.review()
        self.assertTrue(missing.at_risk and missing.show_after_install)
        self.assertFalse(missing.can_save)
        self.list.write_text(ORDER)
        self.save()
        self.list.write_text(ENABLE)
        old = self.review()
        self.assertTrue(old.at_risk and old.show_after_install)
        self.assertFalse(old.can_save or old.error)
        self.assertEqual(set(old.removed), {'sea-monster', 'storm-tank'})
        self.list.write_text(ENABLE + 'mod "missing.pack";')
        broken = self.review()
        self.assertIn('missing.pack', broken.error)
        self.assertTrue(broken.at_risk and broken.show_after_install)
        self.assertFalse(broken.can_save or broken.removed or broken.added)
        self.assertEqual(broken.previous, sha(self.preview.payload))
        self.list.unlink()
        unknown = self.review()
        self.assertTrue(unknown.uncertain and unknown.at_risk)
        self.assertFalse(unknown.can_save)
        with self.assertRaisesRegex(ValueError, '无法确认'):
            store.check_launch(self.game, self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)
        self.assertFalse(store.backups(self.game).exists())

    def test_review_does_not_offer_to_replace_a_foreign_or_changed_file(self):
        self.list.write_text(ENABLE + ORDER)
        self.path.write_bytes(b'unknown')
        conflict = self.review()
        self.assertTrue(conflict.error and conflict.at_risk and conflict.show_after_install)
        self.assertFalse(conflict.can_save or conflict.previous)
        self.assertEqual(self.path.read_bytes(), b'unknown')
        self.path.unlink()

        def concurrent_write(*args, **kwargs):
            self.path.write_bytes(self.preview.payload)
            return self.preview

        with patch.object(preload, 'generate', side_effect=concurrent_write):
            result = self.review()
        self.assertIn('检查期间发生变化', result.error)
        self.assertFalse(result.can_save or result.previous)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)

    def test_data_only_private_pool_and_foreign_keys(self):
        preview = self.preview
        self.assertFalse(self.path.exists())
        self.assertEqual([(u['id'], u['shanhai']) for u in preview.units], [('sea-monster', True), ('storm-tank', False)])
        for name in ['bad;id', 'missing-land', 'missing_set_fixture']:
            self.assertIn(name, ' '.join(preview.skipped))
        self.assertEqual([s['name'] for s in preview.inputs.sources], ['units.pack', 'support.pack'])
        self.assertEqual(preview.payload[:8], b'PFH5\x03\0\0\0')
        before = {f.name: sha(f.read_bytes()) for f in self.data.iterdir()}
        self.assertEqual(self.save(), self.path)
        self.assertEqual(before, {f.name: sha(f.read_bytes()) for f in self.data.iterdir() if f != self.path})
        self.assertEqual(self.list.read_text(), ORDER)
        info = preload.inspect_pack(self.path)
        self.assertEqual(info['units'], {'sea-monster': 'units.pack', 'storm-tank': 'units.pack'})
        self.assertNotIn(str(self.game), json.dumps(info))
        files = read_pack(self.path)
        self.assertTrue(all(n in (preload.LOC, preload.MARKER) or
                            (n.startswith('db\\') and n.endswith('\\wh3pt_mod_elites')) for n in files))
        self.assertFalse(any('ownership' in n or 'ancillar' in n or 'script' in n for n in files))
        records = {n.split('\\')[1]: decode(n.split('\\')[1], raw)[1] for n, raw in files.items() if n.startswith('db\\')}
        private = {CLONE, 'wh3pt_ror_sea-monster'}
        self.assertEqual({r['unit'] for r in records['main_units_tables']}, private)
        for row in records['main_units_tables']:
            self.assertTrue(row['is_renown'])
            self.assertEqual((row['campaign_cap'], row['land_unit'], row['recruitment_cost'], row['upkeep_cost']),
                             (-1, MODEL, 876, 98))
            self.assertFalse(row['additional_building_requirement'] or row['resource_requirement'])
        pool, = records['mercenary_pools_tables']
        self.assertEqual(pool['key'], 'wh3pt_mod_elite_reserves')
        self.assertEqual(pool['recruitment_source'], 'wh3_main_regiments_of_renown_pool')
        self.assertEqual({r['key'] for r in records['mercenary_unit_groups_tables'] if not r['max_count']}, private)
        links = records['mercenary_pool_to_groups_junctions_tables']
        self.assertEqual({r['group'] for r in links if r['pool'] == pool['key'] and not r['initial_unit_count']}, private)
        self.assertEqual({r['key'] for r in links}, {1921000002, 1921000003})
        self.assertEqual({r['unit'] for r in records['campaign_mercenary_unit_character_level_restrictions_tables']
                          if not r['character_level'] and not r['faction_override']}, private)
        for _, line, _ in decode_loc(files[preload.LOC])[1:]:
            self.assertEqual(line.count('|'), 14)
            self.assertNotIn('[[', line)
            self.assertNotIn('~', line)

    def test_offline_export_never_installs_or_replaces_a_different_profile(self):
        from tools.build_elite_preload import export
        output = self.ca / 'export'
        first = export(self.game, ca=self.ca, output=output)
        self.assertEqual((first / preload.NAME).read_bytes(), self.preview.payload)
        self.assertIn('山海池', (first / '名单与使用说明.md').read_text('utf-8'))
        self.assertIn(sha(self.preview.payload), (first / 'SHA256SUMS.txt').read_text('utf-8'))
        self.assertEqual(export(self.game, ca=self.ca, output=output), first)
        self.list.write_text('mod "units.pack";')
        second = export(self.game, ca=self.ca, output=output)
        self.assertNotEqual(first, second)
        self.assertEqual((first / preload.NAME).read_bytes(), self.preview.payload)
        self.assertFalse(self.path.exists())

    def test_deterministic_regeneration_and_launch_guard(self):
        self.save()
        self.list.write_text(ENABLE + 'mod "wh3pt_ws_core.pack"; ' + ORDER)
        now = store.scan(self.game, self.ca)
        self.assertTrue(now.inputs.enabled)
        self.assertEqual(now.payload, self.preview.payload)
        store.save(self.game, now, self.ca)
        self.assertFalse(store.backups(self.game).exists())
        store.check_launch(self.game, self.ca)
        self.list.write_text(ENABLE + 'mod "support.pack"; mod "units.pack";')
        with self.assertRaisesRegex(ValueError, '顺序'):
            store.check_launch(self.game, self.ca)
        self.list.write_text(ENABLE + f'exclude_pack_file "{preload.NAME}"; mod "units.pack";')
        store.check_launch(self.game, self.ca)
        self.assertFalse(preload.capture(self.game, self.ca).enabled)

    def test_modified_source_same_name_size_and_timestamp_rejected(self):
        support = self.data / 'support.pack'
        stamp = support.stat()
        payload = support.read_bytes()
        edited = payload.replace(b'sea-group', b'new-group')
        self.assertNotEqual(payload, edited)
        support.write_bytes(edited)
        os.utime(support, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.save()
        self.assertFalse(self.path.exists())

    def test_mandatory_dependencies_and_unknown_orders_fail_closed(self):
        target = self.data / 'units.pack'
        original = target.read_bytes()
        target.write_bytes(add_dependency(original, 'SUPPORT.pack'))
        self.assertEqual(preload.capture(self.game, self.ca).sources[0]['dependencies'], ['support.pack'])
        self.list.write_text('mod "units.pack";')
        with self.assertRaisesRegex(ValueError, '缺少.*support.pack'):
            store.scan(self.game, self.ca)
        self.list.write_text(ORDER + 'mod "missing.pack";')
        with self.assertRaisesRegex(ValueError, 'missing.pack'):
            self.save()
        self.list.write_text(ORDER + 'mod "wh3pt_local_elites.pack";')
        with self.assertRaisesRegex(ValueError, '旧版'):
            self.save()
        self.list.write_text(ENABLE)
        with self.assertRaisesRegex(ValueError, '缺失'):
            store.check_launch(self.game, self.ca)
        self.assertFalse(self.path.exists())

    def test_unknown_or_modified_packs_never_overwritten_or_removed(self):
        for other in (b'not a pack', write_pack({'unknown': b'do not touch'}, 3), write_pack({}, 4)):
            self.path.write_bytes(other)
            with self.assertRaises(ValueError):
                self.save()
            with self.assertRaises(ValueError):
                store.remove(self.game, sha(other))
            self.assertEqual(self.path.read_bytes(), other)
        self.path.write_bytes(self.preview.payload)
        files = read_pack(self.path)
        for key in (preload.LOC, preload.MARKER, r'db\main_units_tables\wh3pt_mod_elites', 'unexpected.lua'):
            edited = write_pack({**files, key: b'changed'}, 3)
            self.path.write_bytes(edited)
            with self.assertRaises(ValueError):
                store.current(self.game)
            self.assertEqual(self.path.read_bytes(), edited)

    def test_empty_selection_and_game_running_leave_old_pack_untouched(self):
        self.save()
        self.list.write_text('')
        empty = store.scan(self.game, self.ca)
        self.assertFalse(empty.payload)
        with self.assertRaisesRegex(ValueError, '空包'):
            store.save(self.game, empty, self.ca)
        self.list.write_text(ORDER)
        with patch.object(store, 'running', return_value=True), self.assertRaisesRegex(ValueError, '退出'):
            store.remove(self.game, sha(self.preview.payload))
        with self.assertRaisesRegex(ValueError, '原扩展包'):
            self.save()
        with patch.object(preload, 'game_version', return_value='9.0.7'), self.assertRaisesRegex(ValueError, '版本'):
            preload.capture(self.game, self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)

    def test_backups_restore_exact_combination_only_and_validate_hash(self):
        self.save()
        signature = sha(self.preview.payload)
        self.list.write_text('mod "units.pack";')
        smaller = store.scan(self.game, self.ca)
        self.assertEqual([u['id'] for u in smaller.units], ['storm-tank'])
        store.save(self.game, smaller, self.ca)
        backup = store.backups(self.game) / (signature + '.pack')
        self.assertEqual(backup.read_bytes(), self.preview.payload)
        with self.assertRaisesRegex(ValueError, '已变化'):
            store.restore(self.game, backup, sha(smaller.payload), self.ca)
        self.assertEqual(self.path.read_bytes(), smaller.payload)
        self.list.write_text(ORDER)
        store.restore(self.game, backup, sha(smaller.payload), self.ca)
        self.assertEqual(store.remove(self.game, signature), backup)
        self.assertFalse(self.path.exists())
        bad = backup.with_name('renamed.pack')
        bad.write_bytes(self.preview.payload)
        for path in (bad, self.data / 'units.pack'):
            with self.assertRaises(ValueError):
                store.restore(self.game, path, '', self.ca)
            self.assertFalse(self.path.exists())
        store.restore(self.game, backup, '', self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)

    def test_stale_preview_and_backup_errors_do_not_partially_replace(self):
        self.save()
        self.list.write_text('mod "units.pack";')
        preview = store.scan(self.game, self.ca)
        with patch.object(store, 'atomic_write', side_effect=OSError('full')), self.assertRaises(OSError):
            store.save(self.game, preview, self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)
        self.path.write_bytes(preview.payload)
        with self.assertRaisesRegex(ValueError, '原扩展包'):
            store.save(self.game, preview, self.ca)
        self.assertEqual(self.path.read_bytes(), preview.payload)

    def test_failed_readback_restores_the_verified_previous_file(self):
        self.save()
        self.list.write_text('mod "units.pack";')
        preview = store.scan(self.game, self.ca)
        original = store.atomic_write

        def damaged(path, data):
            if path == self.path and data == preview.payload:
                return original(path, b'PFH5')
            return original(path, data)

        with patch.object(store, 'atomic_write', side_effect=damaged), self.assertRaises(ValueError):
            store.save(self.game, preview, self.ca)
        self.assertEqual(self.path.read_bytes(), self.preview.payload)
        self.assertEqual(store.current(self.game)[0], sha(self.preview.payload))

    def test_legacy_core_and_unresolved_factions_do_not_enter_new_pack(self):
        from game_compat import MANIFEST
        original = self.data / PACK_NAME
        old = original.read_bytes()
        legacy = dict(tables={}, elite_mods={'units': {'storm-tank': 'units.pack'}})
        original.write_bytes(write_pack({MANIFEST: json.dumps(legacy).encode()}, 4))
        with self.assertRaisesRegex(ValueError, '旧版主包'):
            self.save()
        original.write_bytes(old)
        path = self.data / 'support.pack'
        files = read_pack(path)
        files.update(db('faction_to_mercenary_set_junctions', 0,
                        dict(faction='fixture_missing_faction', mercenary_set=preload.SPECIAL)))
        path.write_bytes(write_pack(files, 3))
        with self.assertRaisesRegex(ValueError, 'fixture_missing_faction'):
            store.scan(self.game, self.ca)
        self.assertFalse(self.path.exists())

    def test_colliding_copy_or_private_pool_and_modified_manifest_rejected(self):
        copy = self.data / 'another.pack'
        self.list.write_text(ORDER + 'mod "another.pack";')
        copy.write_bytes(self.preview.payload)
        with self.assertRaisesRegex(ValueError, '路径重复'):
            store.scan(self.game, self.ca)
        copy.write_bytes(write_pack(db('mercenary_pools', 1, dict(key='wh3pt_mod_elite_reserves')), 3))
        with self.assertRaisesRegex(ValueError, '预留池'):
            store.scan(self.game, self.ca)
        self.assertFalse(self.path.exists())

    def test_default_variant_and_model_weapon_must_be_present(self):
        support = self.data / 'support.pack'
        files = read_pack(support)
        files.update(db('land_units', 54, dict(key=MODEL, primary_melee_weapon='unknown_blade')))
        support.write_bytes(write_pack(files, 3))
        result = store.scan(self.game, self.ca)
        self.assertFalse(result.payload)
        self.assertIn('unknown_blade', ' '.join(result.skipped))
        files.pop(r'db\land_units_tables\fixture')
        files.update(db('unit_variants', 5, dict(unit=MODEL, variant='missing_model_appearance')))
        support.write_bytes(write_pack(files, 3))
        result = store.scan(self.game, self.ca)
        self.assertFalse(result.payload)
        self.assertIn('missing_model_appearance', ' '.join(result.skipped))

    def test_explicit_priority_and_pool_only_selection(self):
        preferred = self.data / 'priority.pack'
        preferred.write_bytes(write_pack(db('main_units', 7, unit('storm-tank', recruitment_cost=77)), 3))
        self.list.write_text('mod "priority.pack"; ' + ORDER)
        units = store.scan(self.game, self.ca).units
        self.assertEqual([(u['id'], u['mod'], u['recruitment_cost']) for u in units],
                         [('sea-monster', 'units.pack', 876), ('storm-tank', 'priority.pack', 77)])
        self.list.write_text('mod "support.pack";')
        self.assertFalse(store.scan(self.game, self.ca).payload)


@requires_game
class PreloadedCampaignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = default_ingame_files()
        cls.prepare_catalog()

    @classmethod
    def prepare_catalog(cls):
        with tempfile.TemporaryDirectory() as tmp, patch.object(preload, 'game_version', return_value='9.0.6'):
            game = Path(tmp) / 'game'
            setup(game)
            preview = preload.generate(game, Path(tmp))
            path = Path(tmp) / preload.NAME
            path.write_bytes(preview.payload)
            cls.extension = read_pack(path)
            cls.loc = {k: v for k, v, _ in decode_loc(cls.extension[preload.LOC])}

    def campaign(self, *, loc=None, missing=None, old=None, preseed=False, owned=True):
        driver = test_elite_mods.ModCampaignTests()
        driver.files = self.files
        self.addCleanup(driver.doCleanups)
        ctx = driver.campaign()
        g, api = ctx.g, ctx.api
        driver.mount(ctx, {'used_mods.txt': 'mod "fixture.pack";', 'data/fixture.pack': write_pack({}, 3)})
        g.ext = ctx.lua.table_from(self.loc if loc is None else loc)
        g.removed, g.owned = missing, owned
        if old:
            g.saved['wh3pt_player_' + old + '_storm-tank'] = True if old.endswith('managed') else 7
        private = [u.native_key for u in api.strategic.units.values() if not u.runtime]
        self.assertEqual(len(private), 269)
        private += ['wh3pt_ror_sea-monster', CLONE]
        g.regiment_group_keys = ctx.lua.table_from(private)
        if preseed:
            for key in private:
                g.missing_groups[key] = True
        ctx.lua.execute("""
            function common.get_localised_string(k) return ext[k] or k end
            lookups=0
            local read=common.get_context_value
            function common.get_context_value(kind,key,prop)
                if kind=='CcoCampaignRoot' then lookups=lookups+1 end
                if prop=='IsOwned' and key=='storm-tank' then return owned end
                return read(kind,key,prop)
            end
        """)
        g.first_tick()
        driver.flush(ctx, 12)
        return ctx, driver

    def test_catalog_no_auto_scan_and_manual_merge_without_duplicates(self):
        c, driver = self.campaign()
        a, g = c.api, c.g
        self.assertEqual((len(a.strategic.units), a.model.preloaded), (271, 2))
        self.assertIsNone(a.model.preload_error)
        self.assertEqual(a.strategic.units[270].category, 'cavalry_chariots')
        self.assertEqual(a.strategic.units[271].mod, 'units.pack')
        c.lua.execute("""core:trigger_event('MissionSucceeded', {})
                         core:trigger_event('FactionTurnStart', {faction=function() return cm:get_faction('player') end})""")
        driver.flush(c, 12)
        self.assertEqual((g.lookups, len(g.probe_paths)), (0, 0))
        a.click('open')
        a.click('tab_精英')
        self.assertIn('已预加载 2', g.widgets.wh3pt_strip_main.text)
        self.assertEqual(g.widgets.wh3pt_mod_rescan.text, '补扫')
        a.click('strategy_filter')
        a.click('search_open')
        search = g.widgets.wh3pt_search
        search.SetStateText(search, 'units.pack')
        a.click('search_go')
        self.assertEqual(g.widgets.wh3pt_strategy_pages.text, '2 项')
        a.click('search_open')
        search = g.widgets.wh3pt_search
        search.SetStateText(search, '山海池')
        a.click('search_go')
        self.assertEqual(g.widgets.wh3pt_strategy_pages.text, '1 项')
        self.assertTrue(a.strategic.units[270].shanhai)
        self.assertFalse(a.strategic.units[271].shanhai)
        self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
        self.assertIsNone(g.widgets['wh3pt_mod_recruit_storm-tank'])
        self.assertNotIn('编入',a.strategic.units[270].details)
        a.click('mod_stock_storm-tank')
        driver.flush(c, 15)
        self.assertEqual(g.native_pool[CLONE].count, 20)
        for _ in range(2):
            a.click('mod_rescan')
            driver.flush(c, 15)
            self.assertEqual(set(driver.mods(c)), {'guard', 'other'})
            self.assertEqual(len(a.strategic.units), 273)
            self.assertEqual(g.native_pool[CLONE].count, 20)
        self.assertGreater(g.lookups, 0)
        self.assertFalse(list(g.mod_adds.values()))
        self.assertFalse(list(g.logs.values()))
        g.first_tick()
        driver.flush(c, 15)
        self.assertEqual(len(a.strategic.units), 271)
        self.assertEqual(g.native_pool[CLONE].count, 20)
        a.click('mod_stock_storm-tank')
        driver.flush(c, 15)
        self.assertEqual(g.native_pool[CLONE].count, 0)

    def test_private_preseed_keeps_all_269_and_adds_no_original_mod_ids(self):
        c, driver = self.campaign(preseed=True)
        driver.flush(c, 280)
        expected = [u.native_key for u in c.api.strategic.units.values()]
        self.assertEqual(len(expected), 271)
        self.assertEqual(list(c.g.registrations.values()), expected)
        self.assertFalse(c.api.model.native_enabled)
        self.assertFalse(list(c.g.mod_adds.values()))
        self.assertFalse(list(c.g.logs.values()))
        self.assertEqual(c.g.lookups, 0)

    def test_preloaded_cards_only_allow_native_pool_recruitment(self):
        c, driver = self.campaign()
        g, a = c.g, c.api
        c.strategic_fixture()
        a.click('open')
        a.click('mod_stock_storm-tank')
        driver.flush(c, 15)
        balance = g.treasury_balance
        a.click('mod_buy_storm-tank')
        driver.flush(c, 8)
        self.assertEqual(g.army_count, 1)
        self.assertEqual(g.treasury_balance, balance)
        a.click('mod_recruit_storm-tank')
        driver.flush(c, 8)
        self.assertEqual((g.army_count, g.recruited[1]), (1, None))
        self.assertEqual(g.treasury_balance, balance)
        self.assertEqual(g.native_pool[CLONE].count, 20)

    def test_missing_header_disables_extension_and_recovers_normal_scan(self):
        c, driver = self.campaign(loc={})
        self.assertEqual((c.api.model.preloaded, c.api.model.preload_error), (0, None))
        self.assertEqual(set(driver.mods(c)), {'storm-tank', 'guard', 'other'})
        self.assertEqual(len(c.api.strategic.units), 272)
        self.assertFalse(list(c.g.logs.values()))

    def test_bad_version_partial_duplicate_unsafe_or_missing_records_roll_back_whole_catalog(self):
        header, first, second = self.loc
        for name, loc, missing in (
                ('future', {**self.loc, header: '2|9.0.6|2|0123456789abcdef'}, None),
                ('game', {**self.loc, header: '1|9.0.7|2|0123456789abcdef'}, None),
                ('truncated', {header: self.loc[header], first: self.loc[first]}, None),
                ('duplicate', {**self.loc, second: self.loc[first]}, None),
                ('reserved', {**self.loc, second: self.loc[second].replace('storm-tank', CLONE)}, None),
                ('bad id', {**self.loc, second: self.loc[second].replace('storm-tank', 'bad;id')}, None),
                ('missing copy', self.loc, CLONE),
                ('missing source', self.loc, 'sea-monster')):
            with self.subTest(name=name):
                c, driver = self.campaign(loc=loc, missing=missing)
                self.assertEqual(c.api.model.preloaded, 0)
                self.assertTrue(c.api.model.preload_error)
                self.assertEqual(set(driver.mods(c)), {'storm-tank', 'guard', 'other'})
                self.assertFalse(any(u.preloaded for u in c.api.strategic.units.values()))
                self.assertGreater(c.g.lookups, 0)

    def test_old_campaign_original_stock_must_unwind_before_preload(self):
        for old in ('mod_ror_managed', 'mod_ror_cap'):
            with self.subTest(old=old):
                c, driver = self.campaign(old=old)
                self.assertEqual(c.api.model.preloaded, 0)
                self.assertIn('原池加成', c.api.model.preload_error)
                self.assertIn('storm-tank', driver.mods(c))
                self.assertFalse(list(c.g.registrations.values()))

    def test_ownership_guard_and_profile_round_trip(self):
        denied, driver = self.campaign(owned=False, preseed=True)
        driver.flush(denied, 280)
        self.assertNotIn(CLONE, denied.g.registrations.values())
        with self.assertRaisesRegex(LuaError, '未确认拥有'):
            denied.api.click('mod_stock_storm-tank')
        driver.flush(denied, 8)
        self.assertFalse(denied.api.model.native_enabled)
        c, driver = self.campaign()
        a, g = c.api, c.g
        a.click('open')
        a.click('mod_stock_storm-tank')
        driver.flush(c, 15)
        a.click('profile_save')
        self.assertIn('modunit.storm-tank=1;', ''.join(g.registry.values()))
        a.native_toggle(False)
        driver.flush(c, 12)
        self.assertEqual(g.native_pool[CLONE].count, 0)
        a.click('profile_load')
        driver.flush(c, 15)
        self.assertEqual(g.native_pool[CLONE].count, 20)
        self.assertFalse(list(g.logs.values()))
