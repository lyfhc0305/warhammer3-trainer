"""Opt-in local equipment and battle passives, including an add-on with no elites."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import GAME, default_ingame_files, requires_game, test_battle, test_elite_preload, test_ingame
from build_ingame import build_ingame
from database import decode, encode, table_version
import elite_preload as ep
import mod_extras as mx
from pack_io import read_pack_bytes, write_pack
import preload_store as store
from shop_addon import decode_loc, encode_loc
import special_buffs as sb


def fixture():
    def item(key):
        return dict(key=key, type='wh_main_anc_weapon', category='weapon', uniqueness_score=200,
                    faction_set='all', unique_to_world=True, randomly_dropped=True)

    skill, phase = 'fixture_skill', 'fixture_stage'
    tables = {
        mx.ANC: [item('fixture_sword'), item('broken_sword')],
        'ancillary_to_effects_tables': [
            dict(ancillary='fixture_sword', effect='wh_main_effect_character_stat_magic_resistance',
                 effect_scope='character_to_character_own', value=12),
            dict(ancillary='broken_sword', effect='missing_effect', effect_scope='character_to_character_own', value=1)],
        sb.UNIT: [dict(key=skill)],
        sb.SPECIAL: [dict(key=skill, unique_id=2100001, passive=True, affect_self=True, spawned_unit='not_copied')],
        sb.PHASE: [dict(id=phase, effect_type='positive'), dict(id='bad_stage', effect_type='negative')],
        sb.LINK: [dict(special_ability=skill, phase=stage, order=i, target_self=True)
                  for i, stage in enumerate([phase, 'bad_stage'], 1)],
        sb.STAT: [dict(phase=phase, stat='stat_melee_attack', how='add', value=10),
                  dict(phase=phase, stat='stat_morale', how='add', value=-8),
                  dict(phase='bad_stage', stat='stat_morale', how='add', value=100)]
    }
    files = {f'db\\{t}\\fixture': encode(t, table_version(GAME, t), rows) for t, rows in tables.items()}
    files[r'script\campaign\mod\ignored.lua'] = b'error("ignored")'
    files[r'text\db\fixture.loc'] = encode_loc([
        ('ancillaries_onscreen_name_fixture_sword', '测试|武器', False),
        ('ancillaries_onscreen_name_broken_sword', '错误武器', False),
        ('unit_abilities_onscreen_name_' + skill, '测试战技', False)])
    return write_pack(files, 3)


@requires_game
class ExtrasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.game = Path(tmp.name) / 'game'
        cls.ca = Path(tmp.name) / 'ca'
        test_elite_preload.setup(cls.game)
        (cls.game / 'used_mods.txt').write_text('mod "extra.pack";')
        (cls.game / 'data/extra.pack').write_bytes(fixture())
        cls.enterClassContext(patch.object(ep, 'game_version', return_value='9.0.6'))
        cls.preview = ep.generate(cls.game, cls.ca, modules=ep.Modules(True, True, True))
        cls.ext = read_pack_bytes(cls.preview.payload)

    def test_only_eligible_data_and_private_ids(self):
        self.assertFalse(ep.generate(self.game, self.ca).payload)
        self.assertFalse(self.preview.units)
        self.assertEqual([r['id'] for r in self.preview.gear], ['fixture_sword'])
        self.assertIn('broken_sword', ' '.join(self.preview.skipped))
        self.assertEqual([r['key'] for r in self.preview.buffs], ['fixture_skill'])
        self.assertLessEqual(set(self.ext), mx.ALLOWED | {ep.MARKER})
        def rows(t):
            return decode(t, self.ext[f'db\\{t}\\wh3pt_mod_extras'])[1]
        item, = rows(mx.ANC)
        self.assertFalse(item['unique_to_world'] or item['randomly_dropped'])
        self.assertEqual(item['key'], self.preview.gear[0]['native_key'])
        ability, = rows(sb.SPECIAL)
        self.assertNotEqual(ability['unique_id'], 2100001)
        self.assertFalse(ability['spawned_unit'])
        stat, = rows(sb.STAT)
        self.assertEqual((stat['stat'], stat['value']), ('stat_melee_attack', 10))
        with self.assertRaises(ValueError):
            mx.validate({k:v for k,v in self.ext.items() if sb.PHASE not in k}, dict(gear=1, buffs=1))

    def test_install_review_detects_previous_option(self):
        self.enterContext(patch.object(store, 'running', return_value=False))
        self.enterContext(patch.object(store, 'user_data_dir', return_value=self.ca))
        path = self.game / 'data' / ep.NAME
        self.addCleanup(path.unlink, missing_ok=True)
        store.save(self.game, self.preview, self.ca)
        self.assertEqual(ep.inspect_pack(path)['extras'], dict(gear=1, buffs=1))
        self.assertTrue(store.review(self.game, self.ca).matches)
        disabled = store.review(self.game, self.ca, modules=ep.Modules())
        self.assertFalse(disabled.can_save or disabled.matches)
        self.assertEqual(path.read_bytes(), self.preview.payload)

    def mixed(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        game = Path(folder.name) / 'game'
        test_elite_preload.setup(game)
        (game / 'used_mods.txt').write_text(test_elite_preload.ENABLE + test_elite_preload.ORDER + ' mod "extra.pack";')
        (game / 'data/extra.pack').write_bytes(fixture())
        return game

    def test_cross_pack_references_and_negative_only_phase(self):
        game = self.mixed()
        data = game / 'data'
        files = read_pack_bytes(fixture())
        loc = r'text\db\fixture.loc'
        files[loc] = encode_loc([
            (mx.NAME + 'fixture_sword', '{{tr:unit_abilities_onscreen_name_fixture_skill}}', False),
            ('unit_abilities_onscreen_name_fixture_skill', '{{tr:short}}', False),
            ('ancillaries_colour_text_fixture_sword', '来自{{tr:any_custom_key}}', False)])
        (data / 'extra.pack').write_bytes(write_pack(files, 3))
        support = read_pack_bytes((data / 'support.pack').read_bytes())
        support[loc] = encode_loc([
            ('land_units_onscreen_name_' + test_elite_preload.MODEL, '{{tr:any_custom_key}}', False),
            ('ui_text_replacements_localised_text_short', '{{tr:any_custom_key}}之力', False),
            ('any_custom_key', '天外', False)])
        (data / 'support.pack').write_bytes(write_pack(support, 3))
        all_on = ep.generate(game, self.ca, modules=ep.Modules(True, True, True))
        self.assertTrue(any(r['label'] == '天外' for r in all_on.units))
        self.assertEqual(all_on.gear[0]['label'], '天外之力')
        self.assertEqual(all_on.buffs[0]['label'], '天外之力')
        self.assertIn('来自天外', all_on.gear[0]['details'])
        self.assertNotIn('{{', str(decode_loc(read_pack_bytes(all_on.payload)[mx.LOC])))
        self.assertEqual(all_on.gear, ep.generate(game, self.ca, modules=ep.Modules(False, True)).gear)
        only_buff = ep.Modules(False, False, True)
        self.assertEqual(all_on.buffs, ep.generate(game, self.ca, modules=only_buff).buffs)
        files.pop(loc)
        (data / 'extra.pack').write_bytes(write_pack(files, 3))
        missing = ep.generate(game, self.ca, modules=only_buff)
        self.assertIn('无法识别技能名称', ' '.join(missing.skipped))
        name = f'db\\{sb.STAT}\\fixture'
        v, stats = decode(sb.STAT, files[name])
        files[name] = encode(sb.STAT, v, [r for r in stats if r['value'] < 0])
        (data / 'extra.pack').write_bytes(write_pack(files, 3))
        negative = ep.generate(game, self.ca, modules=only_buff)
        self.assertFalse(negative.buffs or negative.skipped or negative.payload)
        self.assertIn('无可复制的正向增益', ' '.join(negative.notes))

    def test_first_preview_defaults_and_saved_choices(self):
        import json
        game = self.mixed()
        addon = game / 'data' / ep.NAME
        all_on = ep.Modules(True, True, True, True)
        first = store.review(game, self.ca)
        self.assertEqual(first.preview.modules, all_on)
        self.assertEqual((len(first.preview.units), len(first.preview.gear), len(first.preview.buffs)), (2, 1, 1))
        self.assertFalse(addon.exists())

        elites = ep.Modules(True, False, False)
        preview = store.review(game, self.ca, modules=elites).preview
        self.assertEqual(preview.modules, elites)
        files = read_pack_bytes(preview.payload)
        meta = json.loads(files[ep.MARKER])
        meta.pop('modules', None)
        # Identical elite-only data, but only 2.47 and newer offered a choice.
        upgraded = ep.Modules(True, False, False, True)
        for version, expected in [('2.46.2', all_on), ('2.47.0', upgraded), ('2.47.1', upgraded)]:
            with self.subTest(version=version):
                marker = json.dumps(dict(meta, version=version)).encode()
                old = write_pack({**files, ep.MARKER: marker}, 3)
                addon.write_bytes(old)
                check = store.review(game, self.ca)
                self.assertEqual(ep.Modules.from_pack(check.installed), elites)
                self.assertEqual(check.preview.modules, expected)
                self.assertEqual(check.matches, expected == upgraded)
                self.assertEqual(addon.read_bytes(), old)

    def test_modules_independent_and_legacy_combined(self):
        from itertools import product
        import json
        game = self.mixed()
        addon = game / 'data' / ep.NAME
        all_on = ep.Modules(True, True, True)
        full = ep.generate(game, self.ca, modules=all_on)
        source = read_pack_bytes(full.payload)
        legacy = json.loads(source[ep.MARKER])
        legacy.pop('modules')
        legacy['version'] = '2.47.0'
        addon.write_bytes(write_pack({**source, ep.MARKER: json.dumps(legacy).encode()}, 3))
        previous = ep.inspect_pack(addon)
        self.assertEqual(ep.Modules.from_pack(previous), all_on)
        self.assertTrue(store.Review(full, installed=previous).matches)
        for flags in product([True, False], repeat=3):
            with self.subTest(flags=flags):
                modules = ep.Modules(*flags)
                scan = ep.generate(game, self.ca, modules=modules)
                self.assertEqual((bool(scan.units), bool(scan.gear), bool(scan.buffs)), flags)
                self.assertEqual(store.Review(scan, installed=previous).removed_extras,
                                 (int(not modules.gear), int(not modules.buffs)))
                if not any(flags):
                    self.assertFalse(scan.payload)
                    self.assertTrue(addon.is_file())
                    continue
                addon.write_bytes(scan.payload)
                info = ep.inspect_pack(addon)
                self.assertEqual(ep.Modules.from_pack(info), modules)
                self.assertEqual(ep.Modules.for_preview(info), modules)
                files = read_pack_bytes(scan.payload)
                self.assertEqual(ep.LOC in files, modules.elites)
                self.assertEqual(mx.LOC in files, modules.extras)
                for path, data in files.items():
                    if path == mx.LOC:
                        rows = set(decode_loc(data))
                        self.assertLessEqual(rows, set(decode_loc(source[path])))
                        names = {k for k, _, _ in rows}
                        self.assertEqual('wh3pt_mod_gear_manifest' in names, modules.gear)
                        self.assertEqual('wh3pt_mod_buff_manifest' in names, modules.buffs)
                    elif path != ep.MARKER:
                        self.assertEqual(data, source[path])
                if flags == (False, True, False):
                    self.assertTrue(store.review(game, self.ca).matches)
                    store.check_launch(game, self.ca)
                    self.assertEqual(store.scan(game, self.ca).modules, modules)

    def test_missing_custom_equipment_type_invalidates_launch_but_not_other_modules(self):
        game = self.mixed()
        files = read_pack_bytes(fixture())
        path = f'db\\{mx.ANC}\\fixture'
        v, rows = decode(mx.ANC, files[path])
        rows[0].update(type='custom_test_type', faction_set='anc_set_exclusive_cathay')
        files[path] = encode(mx.ANC, v, rows)
        custom = f'db\\{mx.TYPES}\\fixture'
        files[custom] = encode(mx.TYPES, 0, [dict(type='custom_test_type', ui_icon='ui/test.png')])
        mod = game / 'data/extra.pack'
        mod.write_bytes(write_pack(files, 3))
        good = ep.generate(game, self.ca, modules=ep.Modules(True, True, True))
        self.assertEqual(len(good.gear), 1)
        addon = game / 'data' / ep.NAME
        addon.write_bytes(good.payload)
        row, = decode(mx.ANC, read_pack_bytes(good.payload)[f'db\\{mx.ANC}\\wh3pt_mod_extras'])[1]
        self.assertEqual(row['faction_set'], 'all')
        files.pop(custom)
        mod.write_bytes(write_pack(files, 3))
        check = store.review(game, self.ca)
        self.assertTrue(check.at_risk)
        self.assertEqual(check.removed_extras, (1, 0))
        self.assertNotEqual(good.inputs.signature, check.preview.inputs.signature)
        self.assertIn('custom_test_type', ' '.join(check.preview.skipped))
        self.assertTrue(check.preview.units and check.preview.buffs)
        with self.assertRaises(ValueError):
            store.check_launch(game, self.ca)
        self.assertEqual(addon.read_bytes(), good.payload)

    def test_duplicate_special_ability_keys_reserve_each_numeric_id(self):
        game = self.mixed()
        files = read_pack_bytes(fixture())
        t = sb.SPECIAL
        v, rows = decode(t, files[f'db\\{t}\\fixture'])
        files[f'db\\{t}\\override'] = encode(t, v, [dict(rows[0], unique_id=2100002)])
        (game / 'data/extra.pack').write_bytes(write_pack(files, 3))
        scan = ep.generate(game, self.ca, modules=ep.Modules(False, False, True))
        self.assertIn('同名技能编号', ' '.join(scan.warnings))
        ability, = decode(t, read_pack_bytes(scan.payload)[f'db\\{t}\\wh3pt_mod_extras'])[1]
        self.assertNotIn(ability['unique_id'], (2100001, 2100002))

    def test_equipment_grants_require_valid_ability_and_spawn_targets(self):
        game = self.mixed()
        files = read_pack_bytes(fixture())
        def put(t, rows):
            files[f'db\\{t}\\fixture'] = encode(t, table_version(GAME, t), rows)
        skill = 'fixture_skill'
        put(sb.UNIT, [dict(key=skill, type='wh_type_augment', source_type='passive')])
        put(mx.EFFECT, [dict(effect='fixture_effect', category='battle')])
        put(mx.GRANT, [dict(effect='fixture_effect', unit_ability=skill, bonus_value_id='enable')])
        put('ancillary_to_effects_tables', [dict(ancillary='fixture_sword', effect='fixture_effect',
            effect_scope='character_to_character_own', value=1)])
        def scan():
            (game / 'data/extra.pack').write_bytes(write_pack(files, 3))
            return ep.generate(game, self.ca, modules=ep.Modules(False, True, False))
        files.pop(f'db\\{sb.SPECIAL}\\fixture')
        self.assertIn('unit_special_abilities', ' '.join(scan().skipped))
        for field in ['spawned_unit', 'activated_projectile', 'bombardment', 'vortex', None]:
            with self.subTest(field=field):
                row = dict(key=skill, unique_id=2100001, passive=True, affect_self=True)
                if field:
                    row[field] = 'absent_' + field
                put(sb.SPECIAL, [row])
                result = scan()
                if field:
                    self.assertFalse(result.gear)
                    self.assertIn('absent_' + field, ' '.join(result.skipped))
                else:
                    self.assertEqual(len(result.gear), 1, result.skipped)

    def test_disabled_module_tables_do_not_block_scan(self):
        game = self.mixed()
        files = read_pack_bytes(fixture())
        files[f'db\\{mx.ANC}\\fixture'] = b'bad'
        files[r'db\main_units_tables\fixture'] = b'bad'
        (game / 'data/extra.pack').write_bytes(write_pack(files, 3))
        result = ep.generate(game, self.ca, modules=ep.Modules(False, False, True))
        self.assertTrue(result.buffs)
        files = read_pack_bytes(fixture())
        files[r'db\main_units_tables\fixture'] = b'bad'
        (game / 'data/extra.pack').write_bytes(write_pack(files, 3))
        self.assertTrue(ep.generate(game, self.ca, modules=ep.Modules(False, True)).gear)

    def test_preload_mod_rarity_groups_and_ui(self):
        # Two independent packs, neither known to the generator. The first
        # supplies intervals and labels, the second supplies equipment.
        game = self.mixed()
        table = 'ancillary_uniqueness_groupings_tables'
        def group(key, lo, hi, state):
            return dict(group_key=key, uniqueness_min=lo, uniqueness_max=hi, ui_state=state)
        def db(t, rows):
            return encode(t, table_version(GAME, t), rows)
        path = f'db\\{table}\\test'
        groups = [group('override_rare', 125, 140, 'crafted'),
                  group('wh_main_anc_group_crafted', 205, 206, 'gold'),
                  group('new_tier', 333, 333, 'astral'), group('special', 0, 0, 'crafted')]
        ids = [f'foreign_{n}' for n in range(24)]
        scores = [125, 140, 205, 206, 0, 130] * 4 + [333, 199, 200, 42, 147, 125, 125]
        keys = ids + ['custom', 'old_range', 'purple', 'ordinary', 'rare', 'unnamed', 'no_effect']
        loc = [('ancillaries_onscreen_name_' + k, '模拟装备' + k, False) for k in keys if k != 'unnamed']
        loc[0] = (loc[0][0], '{{tr:test_name}}', False)
        loc.append(('ui_text_replacements_localised_text_test_name', '天外护符', False))
        (game / 'data/support.pack').write_bytes(write_pack({
            path: db(table, groups), r'text\db\names.loc': encode_loc(loc)}, 3))
        effects = 'ancillary_to_effects_tables'
        files = {
            path: db(table, [group('override_rare', 125, 140, 'legendary')]),
            f'db\\{mx.ANC}\\foreign': db(mx.ANC, [
                dict(key=k, type='wh_main_anc_weapon', category='weapon', uniqueness_score=s,
                     faction_set='all') for k, s in zip(keys, scores)]),
            f'db\\{effects}\\foreign': db(effects, [
                dict(ancillary=k, effect='wh_main_effect_character_stat_magic_resistance',
                     effect_scope='character_to_character_own', value=11)
                for k in keys if k != 'no_effect']),
        }
        (game / 'data/extra.pack').write_bytes(write_pack(files, 3))
        modules = ep.Modules(False, True, False)
        scan = ep.generate(game, self.ca, modules=modules)
        by_id = {r['id']: r for r in scan.gear}
        self.assertEqual({k for k, r in by_id.items() if r['rarity']=='crafted'}, set(ids))
        self.assertEqual(by_id[ids[0]]['label'], '天外护符')
        self.assertEqual(by_id['custom']['rarity'], 'custom')
        self.assertEqual(by_id['old_range']['rarity'], 'custom')
        self.assertEqual(by_id['purple']['rarity'], 'legendary')
        self.assertEqual(by_id['rare']['rarity'], 'rare')
        for k in ('ordinary', 'unnamed', 'no_effect'):
            self.assertNotIn(k, by_id)
            self.assertIn(k, ' '.join(scan.skipped))
        addon = game / 'data' / ep.NAME
        addon.write_bytes(scan.payload)
        self.assertEqual(ep.inspect_pack(addon)['extras'], dict(gear=28, buffs=0))
        payload = read_pack_bytes(scan.payload)
        self.assertNotIn(path, payload)
        rows = decode(mx.ANC, payload[f'db\\{mx.ANC}\\wh3pt_mod_extras'])[1]
        self.assertEqual({r['key']: r['uniqueness_score'] for r in rows},
                         {r['native_key']: r['score'] for r in scan.gear})
        (game / 'used_mods.txt').write_text('mod "extra.pack"; mod "support.pack";')
        other = ep.generate(game, self.ca, modules=modules)
        changed = {r['id']: r for r in other.gear}
        self.assertEqual(changed[ids[0]]['rarity'], 'legendary')
        self.assertEqual(changed[ids[0]]['native_key'], by_id[ids[0]]['native_key'])
        self.assertNotEqual(scan.content, other.content)

        c = test_ingame.InGameTests()
        c.files = default_ingame_files()
        c.setUp()
        self.addCleanup(c.tearDown)
        g, a = c.g, c.api
        ng = len(a.strategic.ancillaries)
        g.modloc = c.lua.table_from({k:v for k,v,_ in decode_loc(payload[mx.LOC])})
        c.lua.execute("function common.get_localised_string(key) return modloc[key] or '' end")
        g.first_tick()
        a.click('open')
        a.click('tab_神器')
        self.assertIn('28 件', g.widgets.wh3pt_title.text, list(g.logs.values())[:5])
        a.click('anc_faction')
        self.assertEqual(g.widgets.wh3pt_anc_pages.text, f'{ng+28} 项')
        self.assertEqual(len(c.list_rows()), 50)
        self.assertEqual(a.strategic.ancillaries[ng+1].rarity, 'crafted')
        a.click('anc_rarity_custom')
        self.assertEqual(len(c.list_rows()), 2)
        a.click('anc_rarity_crafted')
        a.click('search_open')
        g.widgets.wh3pt_search.text = 'extra.pack'
        a.click('search_go')
        self.assertEqual(len(c.list_rows()), 24)
        g.widgets.wh3pt_search.text = '天外护符'
        a.click('search_go')
        index = ng + 1 + [r['id'] for r in scan.gear].index(ids[0])
        self.assertEqual(c.list_rows(), {'anc_' + str(index)})
        a.click('anc_do_' + str(index))
        g.flush()
        self.assertEqual(g.ancillaries_owned[by_id[ids[0]]['native_key']], 1)
        for values, msg in [({'wh3pt_mod_gear_manifest': 'broken'}, '目录异常'), ({}, '未预加载')]:
            g.modloc = c.lua.table_from(values)
            g.first_tick()
            self.assertEqual(len(a.strategic.ancillaries), ng)
            a.click('tab_神器')
            self.assertIn(msg, g.widgets.wh3pt_title.text)

    def test_campaign_battle_and_missing_catalog(self):
        files = default_ingame_files()
        c = test_ingame.InGameTests()
        c.files = files
        c.setUp()
        self.addCleanup(c.tearDown)
        g, a = c.g, c.api
        gear, skills = a.strategic.ancillaries, a.strategic.buffs
        ng, nb = len(gear), len(skills)
        loc = c.lua.table_from({k: v for k, v, _ in decode_loc(self.ext[mx.LOC])})
        g.modloc = loc
        c.lua.execute("function common.get_localised_string(key) return modloc[key] or '' end")
        for _ in range(2):
            g.first_tick()
            self.assertEqual((len(gear), len(skills)), (ng+1, nb+1))
        item, buff = gear[ng+1], skills[nb+1]
        a.click('open')
        a.click('tab_神器')
        a.click('anc_faction')
        a.click('anc_rarity_all')
        a.click('search_open')
        g.widgets.wh3pt_search.text = item.mod
        a.click('search_go')
        self.assertEqual(len(c.list_rows()), 1)
        a.click('anc_do_' + str(ng+1))
        g.flush()
        self.assertEqual(g.ancillaries_owned[item.native_key], 1)
        a.buffs().toggle(nb+1)
        g.modloc = c.lua.table_from({'wh3pt_mod_buff_manifest': 'invalid'})
        g.first_tick()
        self.assertEqual((len(gear), len(skills), a.buffs().count()), (ng, nb, 0))
        self.assertTrue(a.buffs().snapshot()[buff.id])
        g.modloc = loc
        g.first_tick()
        self.assertTrue(a.buffs().has(buff))
        a.manual.begin(c.lua.eval('{is_autoresolved=function() return false end}'))
        sim = test_battle.BattleCase()
        sim.setUp()
        self.addCleanup(sim.tearDown)
        bg = sim.g
        bg.svr = sim.lua.table_from(dict(g.svr.items()))
        bg.modloc = sim.lua.table_from(dict(loc.items()))
        bg.own.abilities = sim.lua.table_from([buff.ability])
        bg.ordinary.abilities = sim.lua.table_from([buff.ability])
        bg.own.active = buff.native_phases[1]
        sim.lua.execute("""
            common={get_localised_string=function(key) return modloc[key] or '' end,
              get_context_value=function(kind,id,expr)
                if kind=='CcoBattleUnit' and expr=='ActiveEffectList.JoinString(PhaseRecordContext.RecordKey, ",")' then
                    return id=='1' and own.active or 'unrelated_phase'
                end
            end}
        """)
        battle = sim.lua.execute(files[r'script\battle\mod\wh3pt_battle.lua'].decode()).new(bg.bm)
        battle.start()
        bg.timers.wh3pt_battle_ui()
        self.assertTrue(bg.own.disabled[buff.ability])
        self.assertFalse(bg.ordinary.disabled[buff.ability])
        # Lost phase data: preserve the suspension and check the active
        # equipment skills as well as the unit's own passive list.
        sim.lua.execute("function common.get_context_value() return nil end")
        bg.ordinary.spells = sim.lua.table_from([buff.key])
        bg.timers.wh3pt_battle_buffs()
        self.assertTrue(bg.own.disabled[buff.ability])
        self.assertTrue(bg.ordinary.disabled[buff.ability])
        self.assertIsNone(bg.ordinary.disabled[buff.key])
        sim.lua.execute('''function common.get_context_value(kind,id,expr)
            if expr=='ActiveEffectList.IsEmpty' then return true end
        end''')
        bg.timers.wh3pt_battle_buffs()
        self.assertFalse(bg.own.disabled[buff.ability])
        self.assertFalse(bg.ordinary.disabled[buff.ability])
        battle.action('buff_tab')
        bg.widgets.wh3pt_battle_buff_query.text = buff.mod
        battle.action('buff_search')
        battle.action('buff_row_1')
        self.assertTrue(bg.ordinary.disabled[buff.ability])
        bg.phases.Complete()
        g.svr = c.lua.table_from(dict(bg.svr.items()))
        a.manual.cleanup()
        self.assertFalse(a.buffs().has(buff))

    def test_item_label_and_overridden_rune_grant_key(self):
        from lupa.lua51 import LuaRuntime
        from pathlib import Path
        lua = LuaRuntime(unpack_returned_tuples=True)
        g = lua.globals()
        lua.execute((Path(__file__).resolve().parents[1] / 'tests/runtime_mock.lua').read_text('utf8'))
        lua.execute((Path(__file__).resolve().parents[1] / 'src/ingame/ancillaries.lua').read_text('utf8') + """
            local labels = {
                ancillaries_onscreen_name_wh_dwf_rune_test = '{{tr:broken_key}}',
                ancillaries_onscreen_name_wh3pt_mod_anc_11111111111111111111 = '强化矮人符文',
            }
            common = {get_localised_string = function(k) return labels[k] or '' end}
            local item = {
                id = 'wh_dwf_rune_test',
                native_key = 'wh3pt_mod_anc_11111111111111111111',
                label = '备选名称',
                mod_token = '0123456789abcdef',
                original = {subcategory = 'character_rune'},
            }
            local fresh = {
                id = 'mod_only_rune',
                native_key = 'wh3pt_mod_anc_22222222222222222222',
                label = '新符文',
                mod_token = '0123456789abcdef',
            }
            local owned = {}
            local f = {
                is_null_interface = function() return false end,
                name = function() return 'wh_main_dwf_dwarfs' end,
                num_ancillaries_owned = function(_, k) return owned[k] or 0 end,
            }
            local api = create_ancillaries({
                items = {item},
                faction = function() return f end,
                callback = function(fn) cm:callback(fn, 0.1) end,
                guard = function(fn) return fn() end,
                message = function(m) last_msg = m end,
                render = function() end,
            })
            cm = {
                is_local_players_turn = function() return true end,
                add_ancillary_to_faction = function(_, _, k) owned[k] = (owned[k] or 0) + 1 end,
                callback = function(_, fn) fn() end,
            }
            api.grant(1)
            overridden_key = api.grant_key(item, 'wh_main_dwf_dwarfs')
            fresh_key = api.grant_key(fresh, 'wh_main_dwf_dwarfs')
        """)
        self.assertEqual(g.overridden_key, 'wh_dwf_rune_test')
        self.assertEqual(g.fresh_key, 'wh3pt_mod_anc_22222222222222222222')
        self.assertIn('强化矮人符文', g.last_msg)
        self.assertNotIn('{{tr:', g.last_msg)

    def test_missing_gear_reason_diagnostics_in_panel_and_views(self):
        files = default_ingame_files()
        c = test_ingame.InGameTests()
        c.files = files
        c.setUp()
        self.addCleanup(c.tearDown)
        g, a = c.g, c.api
        # Case 1: preload pack exists on disk with PFH5 header, but no manifest loaded.
        c.lua.execute("""
            modloc = {}
            function common.get_localised_string(key) return modloc[key] or '' end
            local orig_open = io.open
            io.open = function(name, how)
                if name == 'data/wh3pt_mod_elites.pack' and how == 'rb' then
                    return {read = function() return 'PFH5' end, close = function() end}
                end
                return orig_open(name, how)
            end
        """)
        g.first_tick()
        a.click('open')
        a.click('tab_神器')
        self.assertIn('未预加载（未勾选）', g.widgets.wh3pt_title.text)
        # Case 2: elites manifest loaded without gear manifest.
        c.lua.execute("modloc = {wh3pt_mod_elites_manifest = '1|9.0.6|0|0000000000000000'}")
        g.first_tick()
        a.click('tab_神器')
        self.assertIn('未预加载（未选装备）', g.widgets.wh3pt_title.text)

    def test_mod_list_accepts_relative_data_pack(self):
        from lupa.lua51 import LuaRuntime
        from pathlib import Path
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute((Path(__file__).resolve().parents[1] / 'tests/runtime_mock.lua').read_text('utf8'))
        lua.execute((Path(__file__).resolve().parents[1] / 'src/ingame/mod_list.lua').read_text('utf8') + """
            local orig_open = io.open
            io.open = function(name, how)
                if name == 'used_mods.txt' and how == 'rb' then
                    return {read = function() return 'mod "data/local_mod.pack";\\n' end, close = function() end}
                end
                return orig_open(name, how)
            end
            plans = read_mod_lists(function() end)
        """)
        plans = lua.globals().plans
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[1].names[1], 'local_mod.pack')
        self.assertEqual(plans[1].fixed['local_mod.pack'], 'data/')
        self.assertFalse(plans[1].partial)
