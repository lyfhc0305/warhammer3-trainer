"""Offline regression cases for the optional installer/Workshop Mod elite add-on."""
from collections import defaultdict
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests import GAME, link_stock_db, requires_game
from tests.test_elite_preload import MODEL, ENABLE, db, unit
from database import decode, encode
import elite_preload as preload
import elite_safety as safety
from game_compat import content_digest
from pack_io import read_pack, write_pack
import preload_store as store
import preload_ui
from strategic_data import strategic_catalog
from trainer_core import sha

ART = r'variantmeshes\variantmeshdefinitions\fixture\new_skin.variantmeshdefinition'
ORDER = 'mod "fixture.pack";'
GOOD = 'fixture_healthy'


class SafetyRulesTests(unittest.TestCase):
    def test_combat_potential_checks_cover_extra_abilities_and_rank_bonuses(self):
        for table, fields in safety.POTENTIAL.items():
            for field in fields:
                for value in (-0.0001, float('inf'), float('-inf'), float('nan')):
                    with self.subTest(table=table, field=field, value=value):
                        self.assertIn(field, safety.invalid_value(table, {field: value}))
        self.assertIn('is_grapple', safety.invalid_value('projectiles', {'is_grapple': True}))
        self.assertIsNone(safety.invalid_value('projectiles', {'is_grapple': False, 'gravity': -10.0}))
        self.assertIsNone(safety.invalid_value('variants', {'mount_scale': 0.0, 'scale': 1.0}))
        self.assertIsNone(safety.invalid_value('main_units', unit(GOOD, melee_cp=0, missile_cp=0, recruitment_cost=0)))

    def test_game_schema_has_keys_for_all_links_and_junctions(self):
        from database import SCHEMA
        for table in safety.TABLES:
            name = table.removesuffix('_tables')
            cols = set()
            for version, fields in SCHEMA[table].items():
                keys = [f['name'] for f in fields if f.get('is_key')]
                self.assertTrue(keys, (name, version))
                if name not in safety.CHILDREN:
                    self.assertEqual(len(keys), 1, (name, version))
                cols.update(f['name'] for f in fields)
            self.assertLessEqual(set(safety.LINKS.get(name, ())), cols)
            if name in safety.CHILDREN:
                self.assertIn(safety.CHILDREN[name][1], cols)


@requires_game
class EliteSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Path(GAME) / 'data/db.pack'
        cls.native = defaultdict(list)
        cls.versions = {}
        for name, raw in read_pack(cls.db, lambda n: n.startswith('db\\') and
                                   n.split('\\')[1] in safety.TABLES).items():
            table = name.split('\\')[1]
            version, rows = decode(table, raw)
            cls.versions[table] = version
            cls.native[table].extend(rows)
        cls.land = next(r for r in cls.native['land_units_tables'] if r['key'] == MODEL)
        cls.skin = next(r for r in cls.native['unit_variants_tables'] if r['unit'] == MODEL and not r['faction'])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game, self.ca = self.root / 'game', self.root / 'settings'
        self.data = self.game / 'data'
        self.data.mkdir(parents=True)
        (self.game / 'Warhammer3.exe').touch()
        link_stock_db(self.data / 'db.pack', self.db)
        self.mod = self.data / 'fixture.pack'
        self.target = self.data / preload.NAME
        self.order = self.game / 'used_mods.txt'
        self.order.write_text(ORDER)
        self.enterContext(patch.object(preload, 'game_version', return_value='9.0.6'))
        self.enterContext(patch.object(store, 'running', return_value=False))
        self.enterContext(patch.object(store, 'user_data_dir', return_value=self.ca))
        self.rows = defaultdict(list)
        self.rows['main_units'].append(unit(GOOD, recruitment_cost=0, upkeep_cost=0, melee_cp=0, missile_cp=0))

    def add_model(self, key, **land):
        self.rows['main_units'].append(unit(key, land_unit=key))
        self.rows['land_units'].append(dict(self.land, key=key, **land))
        self.rows['unit_variants'].append(dict(self.skin, unit=key))

    def write(self, extra=None):
        files = {}
        for name, rows in self.rows.items():
            files.update(db(name, self.versions[name + '_tables'], *rows))
        self.mod.write_bytes(write_pack(files | (extra or {}), 3))

    def scan(self):
        return store.scan(self.game, self.ca)

    def check_skips(self, preview, expected):
        self.assertEqual([u['id'] for u in preview.units], [GOOD], preview.skipped)
        self.assertEqual(len(preview.skipped), len(expected), preview.skipped)
        out = self.root / 'out.pack'
        out.write_bytes(preview.payload)
        self.assertEqual(preload.inspect_pack(out)['units'], {GOOD: self.mod.name})
        files = read_pack(out)
        for key, detail in expected.items():
            with self.subTest(unit=key):
                self.assertTrue(any(f' / {key}  ' in msg and detail in msg for msg in preview.skipped), preview.skipped)
                for raw in files.values():
                    for codec in ('utf-8', 'utf-16-le'):
                        self.assertNotIn(('wh3pt_ror_' + key).encode(codec), raw)

    def test_no_new_filters_reject_native_catalog(self):
        index = safety.UnitSafety()
        for table, rows in self.native.items():
            index.add(table, self.versions[table], rows)
        index.stock_assets(GAME)
        units = strategic_catalog(GAME)['units']
        self.assertEqual(len(units), 269)
        self.assertFalse(index.warnings)
        self.assertEqual({u['id']: reason for u in units if (reason := index.reason(u['id']))}, {})

    def test_broken_land_vehicle_missile_and_ability_dependencies_are_isolated(self):
        expected = {}
        for field in ('man_entity', 'man_animation', 'mount', 'engine', 'armour', 'shield', 'spacing',
                      'articulated_record', 'ai_usage_group', 'attribute_group'):
            key = 'bad_' + field
            self.add_model(key, **{field: 'missing_' + field})
            expected[key] = 'missing_' + field
        self.add_model('bad_mounted', mount='custom_mount')
        self.rows['mounts'].append(dict(self.native['mounts_tables'][0], key='custom_mount', entity='missing_horse'))
        expected['bad_mounted'] = 'missing_horse'
        self.add_model('bad_battery', engine='custom_engine')
        self.rows['battlefield_engines'].append(dict(self.native['battlefield_engines_tables'][0],
                                                     key='custom_engine', battle_entity='missing_gun'))
        expected['bad_battery'] = 'missing_gun'
        for suffix, projectile in [('shot', 'lost_shot'), ('blast', 'test_shell'), ('loop', 'endless_shell')]:
            key = 'bad_' + suffix
            self.add_model(key, primary_missile_weapon='gun_' + suffix)
            self.rows['missile_weapons'].append(dict(key='gun_' + suffix, default_projectile=projectile))
        shell = self.native['projectiles_tables'][0]
        self.rows['projectiles'] += [dict(shell, key='test_shell', explosion_type='lost_explosion'),
                                     dict(shell, key='endless_shell', explosion_type='feedback')]
        self.rows['projectiles_explosions'].append(dict(key='feedback', shrapnel='same_shell'))
        self.rows['projectile_shrapnels'].append(dict(key='same_shell', projectile='endless_shell'))
        expected.update(bad_shot='lost_shot', bad_blast='lost_explosion', bad_loop='循环引用')
        self.rows['land_units'].append(dict(self.land, key='summon_no_skin'))
        for suffix, changes in [('spawn', dict(spawned_unit='lost_summon')),
                                ('summon', dict(spawned_unit='summon_no_skin')),
                                ('ability', dict(additional_melee_cp=-1.5)),
                                ('phase', {})]:
            key, ability = 'bad_' + suffix, 'spell_' + suffix
            self.add_model(key)
            self.rows['land_units_to_unit_abilites_junctions'].append(dict(land_unit=key, ability=ability))
            self.rows['unit_abilities'].append(dict(self.native['unit_abilities_tables'][0],
                                                    key=ability, overpower_option=None))
            self.rows['unit_special_abilities'].append(dict(key=ability, **changes))
        self.rows['special_ability_to_special_ability_phase_junctions'].append(
            dict(special_ability='spell_phase', phase='lost_phase'))
        expected.update(bad_spawn='lost_summon', bad_summon='summon_no_skin',
                        bad_ability='additional_melee_cp', bad_phase='lost_phase')
        self.write()
        preview = self.scan()
        self.check_skips(preview, expected)
        self.assertEqual(len(preview.warnings), 1)
        self.assertIn('spell_ability', preview.warnings[0])
        self.assertIn('additional_melee_cp', preview.warnings[0])
        self.assertFalse(self.target.exists())


    def test_numeric_limits_direct_conflicts_and_copied_junctions(self):
        for key, changes in [('negative', dict(melee_cp=-0.1)), ('negative_shot', dict(missile_cp=-100.0)),
                             ('not_finite', dict(missile_cp=float('nan'))), ('empty_unit', dict(num_men=0)),
                             ('bad_cost', dict(upkeep_cost=-1)), ('bad_group', dict(ui_unit_group_land='broken_ui')),
                             ('bad_height', {}), ('empty_set', {}), ('bad_missile_id', {}),
                             ('Conflict', {}), ('conflict', {}), ('double', {}), ('double', dict(num_men=77))]:
            self.rows['main_units'].append(unit(key, **changes))
        self.add_model('bad_scale')
        self.rows['unit_variants'][-1]['variant'] = 'no_scale'
        self.rows['variants'].append(dict(variant_name='no_scale', variant_filename='no_scale', scale=0))
        self.add_model('bad_count', num_engines=-1)
        self.add_model('zero_depth', rank_depth=0)
        self.rows['ui_unit_groupings'].append(dict(key='broken_ui', parent_group='lost_parent'))
        mw = self.native['unit_missile_weapon_junctions_tables'][0]
        self.rows['unit_missile_weapon_junctions'].append(dict(mw, unit='bad_missile_id'))
        self.write({**db('unit_banner_unit_height_offsets', 2, dict(unit_record='bad_height', height_offset=float('inf'))),
                    **db('unit_set_to_unit_junctions', 1, dict(unit_record='empty_set', unit_set=''))})
        original = self.mod.read_bytes()
        preview = self.scan()
        self.check_skips(preview, {
            'negative': 'melee_cp', 'negative_shot': 'missile_cp', 'not_finite': 'missile_cp',
            'empty_unit': 'num_men', 'bad_cost': 'upkeep_cost', 'bad_group': 'lost_parent',
            'bad_scale': 'scale', 'bad_count': 'num_engines', 'zero_depth': 'rank_depth',
            'bad_height': 'height_offset', 'empty_set': 'unit_set', 'bad_missile_id': '远程武器编号',
            'Conflict': '大小写冲突', 'conflict': '大小写冲突', 'double': '主键'})
        self.assertEqual(len(preview.warnings), 3)
        self.assertEqual(self.mod.read_bytes(), original)

    def test_faction_appearance_and_enabled_asset_provider_are_required_and_recoverable(self):
        self.add_model('custom_skin')
        self.rows['unit_variants'][-1]['variant'] = 'new_skin'
        self.rows['variants'].append(dict(variant_name='new_skin', variant_filename='Fixture/New_Skin'))
        self.add_model('other_skin')
        faction = self.native['factions_tables'][0]['key']
        self.rows['unit_variants'].append(dict(self.skin, unit='other_skin', faction=faction, variant='lost_skin'))
        self.write()
        art = self.data / 'art.pack'
        art.write_bytes(write_pack({ART: b'<VARIANT_MESH/>'}, 3))
        missing = self.scan()
        self.check_skips(missing, {'custom_skin': 'new_skin.variantmeshdefinition', 'other_skin': 'lost_skin'})
        self.order.write_text(ORDER + ' mod "art.pack";')
        valid = self.scan()
        self.assertEqual({u['id'] for u in valid.units}, {GOOD, 'custom_skin'})
        self.assertEqual(len(valid.skipped), 1)
        store.save(self.game, valid, self.ca)
        self.order.write_text(ENABLE + self.order.read_text())
        self.assertNotIn(ART, read_pack(self.target))
        stamp = art.stat()
        art.write_bytes(write_pack({ART: bytes(len(b'<VARIANT_MESH/>'))}, 3))
        self.assertEqual(art.stat().st_size, stamp.st_size)
        os.utime(art, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        changed = store.review(self.game, self.ca)
        self.assertTrue(changed.at_risk and changed.can_save)
        self.assertEqual(changed.removed, {'custom_skin': self.mod.name})
        self.assertNotEqual(valid.inputs.signature, changed.preview.inputs.signature)
        self.assertEqual(valid.inputs.legacy_signature, changed.preview.inputs.legacy_signature)
        self.assertIn('外观文件为空', '\n'.join(changed.preview.skipped))
        with self.assertRaisesRegex(ValueError, '不符'):
            store.check_launch(self.game, self.ca)
        self.assertEqual(self.target.read_bytes(), valid.payload)
        art.write_bytes(write_pack({ART: b'<VARIANT_MESH/>'}, 3))
        self.assertTrue(store.review(self.game, self.ca).matches)

    def test_follow_deep_appearance_links_without_copying_geometry_or_rejecting_optional_slots(self):
        vmd = safety.VMD_ROOT
        ext = safety.VMD_EXT
        def link(key):
            return ('<VARIANT_MESH><VARIANT_MESH_REFERENCE definition="' + vmd + key + ext +
                    '"/></VARIANT_MESH>').encode('utf-16')
        for key in ('loop', 'nested', 'missing', 'empty', 'legit'):
            self.add_model(key)
            self.rows['unit_variants'][-1]['variant'] = 'test_' + key
            self.rows['variants'].append(dict(variant_name='test_' + key, variant_filename='test_' + key))
        files = {
            vmd + 'test_loop' + ext: link('second'),
            vmd + 'second' + ext: link('test_loop'),
            vmd + 'test_nested' + ext: link('third'),
            vmd + 'third' + ext: link('unknown_asset'),
            vmd + 'test_missing' + ext: b'<VARIANT_MESH model="items/absent.wsmodel"/>',
            vmd + 'test_empty' + ext: b'<VARIANT_MESH model="items/empty.rigid_model_v2"/>',
            vmd + 'test_legit' + ext: (b'<VARIANT_MESH><VARIANT_MESH model="items/Real.WSModel"/>'
                                        b'<VARIANT_MESH model="null"/><VARIANT_MESH model="ornament.wsmodel"/>'
                                        b'<!-- <VARIANT_MESH_REFERENCE definition="unused.variantmeshdefinition"/> -->'
                                        b'</VARIANT_MESH>'),
            r'items\empty.rigid_model_v2': b'',
            r'items\real.wsmodel': b'geometry_fixture_do_not_copy',
        }
        self.write(files)
        preview = self.scan()
        self.assertEqual([u['id'] for u in preview.units], [GOOD, 'legit'], preview.skipped)
        self.assertEqual(len(preview.skipped), 4)
        for reason in ('循环引用', 'unknown_asset.variantmeshdefinition', 'absent.wsmodel', 'empty.rigid_model_v2'):
            self.assertIn(reason, '\n'.join(preview.skipped))
        store.save(self.game, preview, self.ca)
        self.assertFalse(set(read_pack(self.target)) & files.keys())
        self.assertNotIn(b'geometry_fixture_do_not_copy', self.target.read_bytes())
        self.order.write_text('mod "override.pack"; ' + ORDER)
        (self.data / 'override.pack').write_bytes(write_pack({r'items\real.wsmodel': b''}, 3))
        self.assertEqual(store.review(self.game, self.ca).removed, {'legit': self.mod.name})

    def test_warning_for_original_pack_even_if_not_a_candidate_or_already_matched(self):
        from tools.build_elite_preload import report
        self.rows['main_units'].append(unit('not_elite', is_renown=False, melee_cp=-1))
        self.rows['unit_stats_land_experience_bonuses'].append(dict(xp_level='3', additional_missile_cp=-1))
        self.write()
        preview = self.scan()
        self.assertEqual([u['id'] for u in preview.units], [GOOD])
        self.assertFalse(preview.skipped)
        self.assertEqual(len(preview.warnings), 2)
        store.save(self.game, preview, self.ca)
        review = store.review(self.game, self.ca)
        self.assertTrue(review.matches and review.show_after_install)
        self.assertFalse(review.at_risk or review.can_save)
        self.assertIn('原 Mod', preload_ui.summary(review))
        rendered = '\n'.join(line for line, _ in preload_ui.describe(preview, 'not-in-list', review))
        for output in (rendered, report(preview)):
            self.assertIn('原 Mod', output)
            self.assertIn('not_elite', output)
            self.assertIn('additional_missile_cp', output)
        self.order.write_text('mod "patch.pack"; ' + ORDER)
        (self.data / 'patch.pack').write_bytes(write_pack({
            **db('main_units', 7, unit('not_elite', is_renown=False, melee_cp=0)),
            **db('unit_stats_land_experience_bonuses', 2, dict(xp_level='3', additional_missile_cp=0))}, 3))
        self.assertFalse(self.scan().warnings)

    def test_overlong_faction_rules_only_skip_the_affected_unit(self):
        self.rows['main_units'].append(unit('too_many_factions'))
        self.write()
        def large_catalog(game, mods):
            catalog = strategic_catalog(game, mods)
            next(u for u in catalog['units'] if u['id'] == 'too_many_factions')['eligibility'] = [
                dict(faction='long_faction_' + str(i)) for i in range(1600)]
            return catalog
        with patch.object(preload, 'strategic_catalog', side_effect=large_catalog):
            self.check_skips(self.scan(), {'too_many_factions': '目录条目过长'})

    def test_revalidate_content_before_saving_launching_or_restoring_even_if_inputs_match(self):
        self.rows['main_units'].append(unit('bad_legacy', melee_cp=-1.0))
        self.write()
        preview = self.scan()
        self.check_skips(preview, {'bad_legacy': 'melee_cp'})
        store.save(self.game, preview, self.ca)
        self.order.write_text(ENABLE + ORDER)
        files = read_pack(self.target)
        info = json.loads(files.pop(preload.MARKER))
        table = 'main_units_tables'
        location = f'db\\{table}\\wh3pt_mod_elites'
        version, rows = decode(table, files[location])
        rows[0]['melee_cp'] = -1.0
        files[location] = encode(table, version, rows)
        # A structurally valid, freshly sealed pack is still unsafe if the
        # current generator would have rejected its contents.
        info['content'] = content_digest(files)
        unsafe = write_pack(files | {preload.MARKER: json.dumps(info).encode()}, 3)
        with self.assertRaisesRegex(ValueError, '安全检查'):
            store.save(self.game, replace(self.scan(), payload=unsafe), self.ca)
        self.assertEqual(self.target.read_bytes(), preview.payload)
        self.target.write_bytes(unsafe)
        review = store.review(self.game, self.ca)
        self.assertTrue(review.at_risk and review.can_save and review.show_after_install)
        with self.assertRaisesRegex(ValueError, '安全检查'):
            store.check_launch(self.game, self.ca)
        store.save(self.game, review.preview, self.ca)
        backup = store.backups(self.game) / (sha(unsafe) + '.pack')
        self.assertEqual(backup.read_bytes(), unsafe)
        with self.assertRaisesRegex(ValueError, '安全检查'):
            store.restore(self.game, backup, sha(preview.payload), self.ca)
        self.assertEqual(self.target.read_bytes(), preview.payload)
        store.check_launch(self.game, self.ca)
        self.assertEqual(self.order.read_text(), ENABLE + ORDER)

    def test_legacy_subset_requires_matching_sources_and_current_output(self):
        self.rows['unit_stats_land_experience_bonuses'].append(dict(xp_level='2', additional_melee_cp=1))
        self.write()
        preview = self.scan()
        self.assertNotEqual(preview.inputs.signature, preview.inputs.legacy_signature)
        store.save(self.game, preview, self.ca)
        files = read_pack(self.target)
        meta = json.loads(files[preload.MARKER])
        old_sources = [{**meta['sources'][0], 'sha256': content_digest(
            read_pack(self.mod, lambda n: preload._database_or_text(n, preload.LEGACY_TABLES)))}]
        meta.update(version='2.46.1', sources=old_sources, signature=preview.inputs.legacy_signature)
        files[preload.MARKER] = json.dumps(meta).encode()
        legacy = write_pack(files, 3)
        self.target.write_bytes(legacy)
        self.order.write_text(ENABLE + ORDER)
        self.assertTrue(store.review(self.game, self.ca).matches)
        store.check_launch(self.game, self.ca)
        backup = store.remove(self.game, sha(legacy))
        store.restore(self.game, backup, '', self.ca)
        self.assertEqual(self.target.read_bytes(), legacy)
        self.rows['main_units'][0].update(recruitment_cost=1)
        self.write()
        self.assertTrue(store.review(self.game, self.ca).at_risk)
        with self.assertRaisesRegex(ValueError, '已变化'):
            store.restore(self.game, backup, sha(legacy), self.ca)
        self.assertEqual(self.target.read_bytes(), legacy)
