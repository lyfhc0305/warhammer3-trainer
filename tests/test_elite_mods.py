"""Enabled pack discovery, isolated installation, and the real panel under Lua 5.1."""
import json
import lzma
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tests import requires_game
from tests.test_compat import FakeGame, table
from database import decode, encode
from elite_mods import discover_enabled, ModRegiments
from game_compat import MANIFEST, read_manifest
import ingame_installer as installer
from pack_io import read_pack, write_pack
from shop_addon import encode_loc
from trainer_core import GAME, PACK_NAME


class ModSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.game = FakeGame(root, {'main_units_tables': table(7)}, empty_order=False)
        self.data = self.game.path / 'data'
        self.workshop = root / 'steamapps/workshop/content/1142710/123'
        self.workshop.mkdir(parents=True)
        self.ca = root / 'The Creative Assembly'
        self.launcher = self.ca / 'Launcher/20190104-moddata.dat'
        self.launcher.parent.mkdir(parents=True)
        self.order = self.game.path / 'used_mods.txt'
        self.enterContext(patch.dict(os.environ, APPDATA=str(root)))
        self.active = self.workshop / 'enabled elite.pack'
        self.active.write_bytes(write_pack({}, pack_type=3))
        self.other = self.data / 'disabled.pack'
        self.other.write_bytes(write_pack({}, pack_type=3))

    def scan(self):
        return discover_enabled(self.game.path)

    def test_launcher_boolean_game_and_actual_paths(self):
        self.launcher.write_text(json.dumps([
            dict(game='warhammer3', active=False, packfile=str(self.other)),
            dict(game='warhammer3', active='false', packfile=str(self.other)),
            dict(game='warhammer2', active=True, packfile=str(self.other)),
            dict(game='warhammer3', active=True, packfile=str(self.active))]))
        self.assertEqual(self.scan().paths, (self.active,))
        self.order.write_text('', encoding='utf-8')
        os.utime(self.launcher, (1, 1))
        self.assertFalse(self.scan().paths)
        self.assertFalse(self.scan().signature)

    def test_explicit_order_ignores_inactive_ordinary_packs_and_self(self):
        movie = self.data / 'always.pack'
        movie.write_bytes(write_pack({}))
        (self.data / PACK_NAME).write_bytes(write_pack({}))
        self.assertEqual(self.scan().paths, (movie,))
        self.order.write_text(f'add_working_directory "{self.workshop}"; mod "{self.active.name}";\n'
                              f'mod "{PACK_NAME}";\n// mod "{self.other.name}";\n'
                              f'exclude_pack_file "{movie.name}";\n', encoding='utf-16')
        self.assertEqual(self.scan().paths, (self.active,))
        self.assertEqual(self.scan().issues, ())
        self.order.write_text('mod "disabled.pack";\nmod "unknown.pack";\n')
        self.assertEqual(self.scan().paths, (self.other, movie))
        self.assertIn('unknown.pack', self.scan().issues[0])

    def test_twmm_selection_and_legacy_compression(self):
        order = self.ca / 'TWMM/used_mods.txt'
        order.parent.mkdir()
        order.write_text(f'mod "{self.active.name}";', encoding='utf-8-sig')
        row = encode('main_units_tables', 6, [dict(unit='older', is_renown=True, land_unit='shared')])
        alone = lzma.compress(row, format=lzma.FORMAT_ALONE)
        data = struct.pack('<I', len(row)) + alone[:5] + alone[13:]
        pack = bytearray(write_pack({r'db\main_units_tables\older': data}, pack_type=3))
        pack[32] = 1
        self.active.write_bytes(pack)
        self.assertEqual(self.scan().source, 'TWMM/used_mods.txt')
        self.assertIn('older', ModRegiments(self.scan()).sources)

    def test_partial_order_or_broken_exclusion_does_not_activate_a_subset(self):
        for command in ('mod "unfinished', 'mod "";', 'add_working_directory "path" trailing;',
                        'exclude_pack_file "disabled.pack', 'working_directory;'):
            with self.subTest(command=command):
                self.order.write_text(f'mod "disabled.pack"; {command}\nmod "disabled.pack";')
                result = self.scan()
                self.assertFalse(result.paths)
                self.assertIn('指令不完整', result.issues[0])
        self.order.write_text('mod disabled.pack; // comment; mod "unavailable.pack";\r\n'
                              '# mod "disabled.pack"; exclude_pack_file "disabled.pack";\r\n')
        result = self.scan()
        self.assertEqual(result.paths, (self.other,))
        self.assertFalse(result.issues)

    def test_ambiguous_name_is_not_guessed_and_outside_paths_are_rejected(self):
        other = self.workshop.parent / '456' / self.active.name
        other.parent.mkdir()
        other.write_bytes(self.active.read_bytes())
        outside = self.game.root / 'outside.pack'
        outside.write_bytes(self.active.read_bytes())
        self.order.write_text(f'mod "{self.active.name}";\nmod "{outside}";\n')
        self.assertEqual(self.scan().paths, ())
        self.assertEqual(len(self.scan().issues), 2)
        self.order.write_text(f'mod "{other}";\n')
        self.assertEqual(self.scan().paths, (other,))

    def test_damage_logs_and_no_dependency_activation(self):
        original = write_pack({r'db\main_units_tables\x': encode('main_units_tables', 7, [
            dict(unit='extra', is_renown=True, land_unit='missing')])}, pack_type=3)
        dependency = b'disabled.pack\0'
        self.active.write_bytes(original[:8] + struct.pack('<II', 1, len(dependency))
                                + original[16:28] + dependency + original[28:])
        self.order.write_text(f'mod "{self.active.name}";')
        with self.assertRaises(ValueError):
            read_pack(self.active)
        self.assertEqual(self.scan().paths, (self.active,))
        self.assertIn('extra', ModRegiments(self.scan()).sources)
        self.active.write_bytes(original[:-1])
        bad = ModRegiments(self.scan())
        self.assertEqual(bad.sources, {})
        self.assertIn(self.active.name, bad.issues[0])

    def test_startpos_conflicts_are_reported_without_importing_the_map(self):
        self.active.write_bytes(write_pack({r'campaigns\wh3_main_combi\startpos.esf': b'other map'}, pack_type=3))
        self.order.write_text(f'mod "{self.active.name}";')
        report = ModRegiments(self.scan()).report()
        self.assertEqual(report['maps'], {'wh3_main_combi': [self.active.name]})
        self.assertEqual(report['units'], {})

    def test_mod_changes_never_make_current_runtime_pack_stale(self):
        target = self.game.pack({'main_units_tables'})
        clean = target.read_bytes()
        self.active.write_bytes(write_pack({r'db\main_units_tables\test': b'ignored'}, pack_type=3))
        self.order.write_text(f'mod "{self.active.name}";')
        with patch('elite_mods.ModRegiments', side_effect=AssertionError):
            self.assertEqual(installer.detect_installed_mode(self.game.path).kind, 'ok')
            self.assertEqual(installer.prepare_payload(self.game.path, package=target), clean)
            self.order.write_text('')
            self.assertEqual(installer.detect_installed_mode(self.game.path).kind, 'ok')
            self.assertEqual(installer.prepare_payload(self.game.path, package=target), clean)

    def test_legacy_external_references_require_rebuild(self):
        target = self.game.pack({'main_units_tables'})
        files = read_pack(target)
        manifest = json.loads(files[MANIFEST])
        manifest['elite_mods'] = {'units': {'u': self.active.name}}
        files[MANIFEST] = json.dumps(manifest).encode()
        target.write_bytes(write_pack(files))
        self.assertEqual(installer.detect_installed_mode(self.game.path).kind, 'stale')
        with patch('build_ingame.build_ingame', side_effect=RuntimeError('rebuild')) as build, \
                patch('install_cache.read', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'rebuild'):
                installer.prepare_payload(self.game.path, package=target)
            self.assertNotIn('elite_selection', build.call_args.kwargs)


def sample_mod(folder):
    # A standalone RoR and a second one whose land model, art, text and
    # mercenary rule come from another enabled pack.
    def db(name, version, rows):
        return {f'db\\{name}_tables\\fixture': encode(name + '_tables', version, rows)}
    base = 'wh2_dlc09_tmb_cav_necropolis_knights_ror'
    group = 'wh2_dlc09_tmb_necroserpent_spear'
    def unit(key, **kwargs):
        return dict(dict(unit=key, land_unit=base, caste='monstrous_cavalry', is_renown=True,
                         campaign_cap=1, recruitment_cost=876, upkeep_cost=98, ui_unit_group_land=group),
                    **kwargs)
    first = {
        **db('main_units', 7, [unit('fixture-own', land_unit='fixture_model'), unit('fixture_foreign'),
                               unit('ordinary', is_renown=False), unit('admiral', is_naval=True),
                               unit('champion', caste='hero'), unit('general', caste='lord'), unit(base),
                               unit('broken', land_unit='missing'), unit('bad;unit'), unit('wh3pt_ror_self')]),
        **db('unit_set_to_unit_junctions', 1, [dict(unit_record='fixture-own', unit_set='fixture_set')]),
        **db('effect_bonus_value_unit_record_junctions', 0, [
            dict(unit_record_key='fixture-own', bonus_value_id='unit_cap', effect='cap_test')]),
        **db('unit_missile_weapon_junctions', 1, [
            dict(unit='fixture-own', id=1910000000, missile_weapon='fixture_bow')]),
        **db('effect_bonus_value_missile_weapon_junctions', 0, [
            dict(missile_weapon_junction=1910000000, effect='fixture_bonus', bonus_value_id='fixture_bonus')]),
        r'script\campaign\mod\do_not_include.lua': b'error("not the trainer")',
        r'db\main_unit_ownership_content_pack_junctions_tables\do_not_include': b'private',
    }
    second = {
        **db('land_units', 54, [dict(key='fixture_model', melee_attack=73, morale=89)]),
        **db('unit_variants', 5, [dict(unit='fixture_model', unit_card='fixture_card')]),
        **db('mercenary_pools', 1, [dict(key='fixture_pool', ui_recruitment_info='renown')]),
        **db('mercenary_unit_groups', 3, [dict(key='fixture_group', unit_record='fixture-own')]),
        **db('mercenary_pool_to_groups_junctions', 3, [
            dict(group='fixture_group', pool='fixture_pool', key=1911000000,
                 subculture_requirement='wh3_main_sc_ksl_kislev')]),
        r'text\db\fixture.loc': encode_loc([('land_units_onscreen_name_fixture_model', '测试精英卫队', False)]),
        r'ui\units\icons\fixture_card.png': b'not copied',
    }
    folder.mkdir(parents=True)
    (folder / 'fixture.pack').write_bytes(write_pack(first, pack_type=3, compress=True))
    (folder / 'support.pack').write_bytes(write_pack(second, pack_type=3, compress=True))
    return folder.parent


@requires_game
class ModCampaignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from build_ingame import build_ingame, _unpack
        with patch('elite_mods.ModRegiments', side_effect=AssertionError):
            payload, cls.report = build_ingame(GAME)
        cls.files = _unpack(payload)

    def test_no_startup_records_for_third_party_units(self):
        from strategic_data import strategic_catalog
        rows = decode('main_units_tables', self.files[r'db\main_units_tables\wh3pt_native_ror'])[1]
        self.assertEqual({r['unit'] for r in rows}, {r['native_key'] for r in strategic_catalog(GAME)['units']})
        self.assertEqual(len(rows), 269)
        self.assertFalse(any(b'wyccc_moon_marines_ror' in data for data in self.files.values()))
        self.assertNotIn('elite_mods', json.loads(self.files[MANIFEST]))
        self.assertNotIn('elite_mods', self.report)
        self.assertFalse(any(b'hjc_emp_veh_steam_tank_patriarchs_storm' in data for data in self.files.values()))

    def test_legacy_adapter_links_only_in_an_explicit_fixture(self):
        from strategic_data import strategic_catalog, native_recruitment_files
        with tempfile.TemporaryDirectory() as tmp:
            game = sample_mod(Path(tmp)/'game/data')
            (game/'used_mods.txt').write_text('mod "fixture.pack"; mod "support.pack";')
            mods = ModRegiments(discover_enabled(game, Path(tmp)))
        catalog = strategic_catalog(GAME, mods)
        legacy = native_recruitment_files(GAME, catalog, mods)
        rows = decode('main_units_tables',legacy[r'db\main_units_tables\wh3pt_native_ror'])[1]
        self.assertEqual(len(rows), 271)
        self.assertNotIn('wh3pt_ror_fixture-own', [u['unit'] for u in decode('main_units_tables',
            self.files[r'db\main_units_tables\wh3pt_native_ror'])[1]])

    def test_renown_pool_is_independent_evidence_without_altering_original(self):
        from strategic_data import strategic_catalog, native_recruitment_files
        with tempfile.TemporaryDirectory() as tmp:
            game = sample_mod(Path(tmp) / 'game/data')
            (game / 'used_mods.txt').write_text('mod "fixture.pack"; mod "support.pack";')
            mods = ModRegiments(discover_enabled(game, Path(tmp)))
        row = next(r for r in mods.rows['main_units_tables'] if r['unit'] == 'fixture-own')
        row['is_renown'] = False
        mods.rows['mercenary_pools_tables'].append(dict(key='mission', ui_recruitment_info='special'))
        mods.rows['mercenary_unit_groups_tables'].append(dict(key='special', unit_record='ordinary'))
        mods.rows['mercenary_pool_to_groups_junctions_tables'].append(
            dict(key=7000, pool='mission', group='special', faction_requirement=None, subculture_requirement=None))
        catalog = strategic_catalog(GAME, mods)
        self.assertIn('fixture-own', mods.sources)
        self.assertNotIn('ordinary', mods.sources)
        files = native_recruitment_files(GAME, catalog, mods)
        _, clones = decode('main_units_tables', files[r'db\main_units_tables\wh3pt_native_ror'])
        self.assertTrue(next(r for r in clones if r['unit'] == 'wh3pt_ror_fixture-own')['is_renown'])
        self.assertFalse(row['is_renown'])

    def campaign(self, *, fallback=False):
        from tests.test_ingame import InGameTests
        ctx = InGameTests()
        ctx.files = self.files
        ctx.new_campaign()
        self.addCleanup(ctx.tearDown)
        ctx.strategic_fixture()
        ctx.g.fallback=fallback
        ctx.lua.execute("""
        local f=cm:get_faction('player')
        local base='wh_main_emp_inf_swordsmen'
        local function row(key) return {Call=function(_,prop) assert(prop=='Key'); return key end} end
        flag_list={row(base),row('storm-tank'),row('storm-tank'),row('wh3pt_ror_storm-tank'),row('locked'),
                   row('naval'),row('bad key'),row('hero'),row('missing'),row('meg_titan_'..base),row('ppm2_'..base)}
        function common.get_context_value(kind,key,prop)
            if kind=='CcoCampaignRoot' then
                assert(prop=='DatabaseRecords("CcoMainUnitRecord").Filter(IsRenown)')
                if not fallback then return flag_list end
            elseif kind=='CcoMainUnitRecord' then
                if prop=='RecordList.Filter(IsRenown)' then return flag_list end
                if prop=='Key' and key~='missing' and key~=removed then return key end
                if prop=='IsOwned' then return key~='locked' end
                if prop=='IsNaval' then return key=='naval' end
                if prop=='IsRecruitmentDisabled' then return task_locks[key]==true end
                if prop=='UnitDetailsContext.IsCharacter' then return key=='hero' end
                if prop=='IsRenown' then return key~='other' and key~='guard' end
                if prop=='ClassName' and class_names then return class_names[key] end
                if prop=='Name' then return names and names[key] or (key=='guard' and '卫府兵' or '风暴坦克') end
                if prop=='BaseCost' then return 500 end
                if prop=='Upkeep' then return 30 end
                if prop=='IconPath' then return 'ui/units/icons/mod_1.png' end
            end
        end
        local orig_pool=f.mercenary_pool
        bonus_calls,stock_calls=0,0
        mod_stock={count=0,max=2,bonus=0}
        mod_slots={guard=mod_stock}
        mod_adds,cap_changes,unlocks,task_locks,unit_caps={},{},{},{},{}
        function f:unit_cap(key) return unit_caps[key] or -1 end
        function cm:create_payload()
            return {add_unit=function(self,force,key,n,xp,ignore)
                assert(force==army and n==1 and xp==0 and ignore)
                self.recruit=key
                return not reject_recruit
            end,treasury_adjustment=function(self,n)
                assert(n<0)
                self.debit=n
                return not reject_debit
            end,unit_capacity_adjustment=function(self,owner,key,n)
                assert(owner==f and unit_caps[key] and n~=0)
                self.key,self.delta=key,n
                return true
            end}
        end
        function cm:apply_payload(payload,owner)
            assert(owner==f)
            if payload.recruit then
                if not ignore_unit then
                    recruited[army_count]=payload.recruit
                    army_count=army_count+1
                end
                treasury_balance=treasury_balance+(payload.debit or 0)
                return
            end
            local key,n=payload.key,payload.delta
            cap_changes[#cap_changes+1]=n
            if not reject_cap then
                queue[#queue+1]=function() unit_caps[key]=math.min(clamp_cap or 100000,unit_caps[key]+n) end
            end
        end
        function cm:remove_event_restricted_unit_record_for_faction(key,name)
            assert(name=='player' and mod_slots[key])
            unlocks[key]=(unlocks[key] or 0)+1
            if not relock then task_locks[key]=false end
        end
        local register=cm.add_unit_to_faction_mercenary_pool
        function cm:add_unit_to_faction_mercenary_pool(owner,key,source,count,chance,max,per_turn,name,sub,tech,partial,group)
            if key:match('^wh3pt_') then
                return register(self,owner,key,source,count,chance,max,per_turn,name,sub,tech,partial,group)
            end
            assert(owner==f and not mod_slots[key] and name=='player')
            assert(group==(expected_groups and expected_groups[key] or key),group)
            assert(count==0 and chance==0 and max==0 and per_turn==0 and sub=='' and tech=='' and not partial)
            assert(source==(expected_sources and expected_sources[key] or 'wh3_main_regiments_of_renown_pool'),source)
            mod_adds[#mod_adds+1]=key
            if reject_group~=key then
                queue[#queue+1]=function() mod_slots[key]={count=0,max=0,bonus=0} end
            end
        end
        local function extra_pool(pool,other)
            local base_list=pool:mercenary_pool_units()
            local entries={}
            for i=0,base_list:num_items()-1 do entries[#entries+1]=base_list:item_at(i) end
            for key,slot in pairs(other and {other=mod_stock} or mod_slots) do
                local item={unit_record=function() return {key=function() return key end} end,
                            unit_count=function() return slot.count end,
                            current_max_units=function() return slot.max end,
                            faction_restriction_key=function() return slot.owner or '' end,
                            scripted_capacity_bonus_for_source=function(_,source)
                               assert(source=='wh3pt_mod_stock'); return slot.bonus
                            end}
                if not hide then entries[#entries+1]=item end
                if duplicate then entries[#entries+1]=item end
            end
            return {is_null_interface=function() return false end,
                mercenary_pool_units=function() return {num_items=function() return #entries end,
                                                         item_at=function(_,i) return entries[i+1] end} end}
        end
        function f:mercenary_pool() return extra_pool(orig_pool(self),false) end
        local other={name=function() return 'other' end,is_null_interface=function() return false end,
            mercenary_pool=function() return extra_pool(orig_pool(f),true) end}
        world_factions={f,other}
        local get=cm.get_faction
        function cm:get_faction(name) if name=='other' then return other else return get(self,name) end end
        local set=cm.set_mercenary_pool_unit_scripted_capacity_bonus
        function cm:set_mercenary_pool_unit_scripted_capacity_bonus(entry,delta,source)
            if source~='wh3pt_mod_stock' then return set(self,entry,delta,source) end
            local slot=assert(mod_slots[entry:unit_record():key()])
            bonus_calls=bonus_calls+1
            if not reject_pool then
                slot.max=slot.max-slot.bonus+delta
                slot.bonus=delta
                slot.count=math.min(slot.count,slot.max)
            end
        end
        local add=cm.add_units_to_faction_mercenary_pool
        function cm:add_units_to_faction_mercenary_pool(cqi,key,n)
            local slot=mod_slots[key]
            if not slot then return add(self,cqi,key,n) end
            assert(cqi==17 and n>0)
            stock_calls=stock_calls+1
            slot.count=math.min(slot.max,slot.count+n)
        end
        """)
        return ctx

    def flush(self, ctx, n=6):
        for _ in range(n):
            ctx.g.flush()

    def mods(self, ctx):
        return {u.id:(i,u) for i,u in ctx.api.strategic.units.items() if u.runtime}

    def test_runtime_discovery_ui_and_zero_stock_candidates(self):
        for fallback in (False,True):
            ctx=self.campaign(fallback=fallback)
            self.mount(ctx,{'used_mods.txt':'mod "roster.pack";','data/roster.pack':write_pack({},3)})
            self.flush(ctx)
            api,g=ctx.api,ctx.g
            found=self.mods(ctx)
            self.assertEqual(set(found),{'storm-tank','guard','other'})
            self.assertEqual((api.model.mod_flags,api.model.mod_candidates),(1,2))
            self.assertFalse(api.model.mod_scan_warning)
            self.assertEqual(found['guard'][1].icon,'ui/units/icons/mod_1.png')
            self.assertEqual((g.bonus_calls,g.stock_calls,len(g.registrations)),(0,0,0))
            api.click('open')
            api.click('tab_精英')
            api.click('search_open')
            search=g.widgets.wh3pt_search
            search.SetStateText(search,'Mod')
            api.click('search_go')
            self.assertEqual(g.widgets.wh3pt_strategy_pages.text,'1 项')
            self.assertEqual(g.widgets.wh3pt_strategy_name_1.text,'卫府兵')
            api.click('strategy_filter')
            self.assertEqual(g.widgets.wh3pt_strategy_pages.text,'3 项')
            self.assertEqual(len(g.logs),0)

    def test_auto_stock_preserves_originals_and_reloads_selection(self):
        ctx=self.campaign()
        self.flush(ctx)
        api,g=ctx.api,ctx.g
        i=self.mods(ctx)['guard'][0]
        api.native_toggle(True)
        self.flush(ctx)
        self.assertEqual(g.mod_stock.count,0)
        api.native_select(i)
        self.flush(ctx)
        self.assertEqual((g.mod_stock.count,g.mod_stock.max,g.mod_stock.bonus),(20,20,18))
        g.mod_stock.count=19
        g.first_tick()
        self.flush(ctx,10)
        self.assertEqual(g.mod_stock.count,20)
        api.native_toggle(False)
        self.flush(ctx)
        self.assertEqual((g.mod_stock.count,g.mod_stock.max,g.mod_stock.bonus),(2,2,0))
        self.assertEqual((g.stock_calls,g.bonus_calls,len(g.registrations)),(2,2,0))
        self.assertFalse(list(g.logs.values()))

    def test_off_then_individual_choice_is_isolated_and_master_restores_saved_choices(self):
        for case in ('foreign','own','mod'):
            with self.subTest(case=case):
                ctx=self.campaign()
                self.flush(ctx,10)
                api,g=ctx.api,ctx.g
                f=g.cm.get_faction(g.cm,'player')
                foreign=next((i,d) for i,d in api.strategic.units.items()
                             if d.id=='wh2_dlc15_hef_mon_sun_dragon_imrik')
                own=next((i,d) for i,d in api.strategic.units.items() if api.regiment_belongs(d,f))
                for key in ('guard','storm-tank'):
                    api.click('mod_stock_'+key)
                api.native_select(foreign[0])
                self.flush(ctx,18)
                api.native_toggle(False)
                self.flush(ctx,12)
                self.assertEqual(g.native_pool[foreign[1].native_key].count,0)
                if case=='mod':
                    api.click('mod_stock_storm-tank')
                else:
                    api.native_select((own if case=='own' else foreign)[0])
                self.flush(ctx,16)
                for n in range(2):
                    self.assertTrue(api.model.native_enabled)
                    self.assertEqual(g.mod_stock.bonus,0)
                    self.assertEqual(g.mod_slots['storm-tank'].count,20 if case=='mod' else 0)
                    self.assertEqual(g.native_pool[foreign[1].native_key].count,20 if case=='foreign' else 0)
                    self.assertEqual(sum(slot.count for slot in g.native_pool.values()),0 if case=='mod' else 20)
                    if not n:
                        click=[r for r in g.written_files['wh3pt_elite.log'].splitlines() if '\tclick\t' in r][-1]
                        self.assertTrue(click.endswith('\tadd'),click)
                        g.first_tick()
                        self.flush(ctx,20)
                api.native_toggle(False)
                self.flush(ctx,12)
                api.native_toggle(True)
                self.flush(ctx,40)
                self.assertEqual(g.mod_stock.count,20)
                self.assertEqual(g.mod_slots['storm-tank'].count,20)
                self.assertEqual(g.native_pool[foreign[1].native_key].count,20)
                self.assertFalse(list(g.logs.values()))

    def test_single_choice_before_mod_discovery_does_not_reactivate_saved_mod(self):
        ctx=self.campaign()
        self.flush(ctx,8)
        api,g=ctx.api,ctx.g
        api.click('mod_stock_guard')
        self.flush(ctx,10)
        api.native_toggle(False)
        self.flush(ctx,10)
        g.first_tick()
        foreign=next(i for i,d in api.strategic.units.items() if '_tmb_' in d.id)
        api.native_select(foreign)
        self.flush(ctx,14)
        self.assertFalse(api.model.native_selected.guard)
        self.assertEqual(g.mod_stock.bonus,0)
        self.assertEqual(g.native_pool[api.strategic.units[foreign].native_key].count,20)

    def test_profile_undo_restores_only_the_active_subset_and_preserves_paused_choices(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.flush(ctx,10)
        api.click('open')
        api.click('mod_stock_guard')
        api.click('mod_stock_storm-tank')
        self.flush(ctx,15)
        api.click('profile_save')
        api.native_toggle(False)
        self.flush(ctx,12)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,15)
        self.assertEqual((g.mod_stock.bonus,g.mod_slots['storm-tank'].bonus),(0,20))
        api.click('profile_load')
        self.flush(ctx,18)
        self.assertEqual((g.mod_stock.bonus,g.mod_slots['storm-tank'].bonus),(18,20))
        api.click('undo')
        self.flush(ctx,18)
        self.assertEqual((g.mod_stock.bonus,g.mod_slots['storm-tank'].bonus),(0,20))
        g.first_tick()
        self.flush(ctx,18)
        self.assertEqual((g.mod_stock.bonus,g.mod_slots['storm-tank'].bonus),(0,20))
        api.native_toggle(False)
        self.flush(ctx,12)
        api.native_toggle(True)
        self.flush(ctx,40)
        self.assertEqual((g.mod_stock.bonus,g.mod_slots['storm-tank'].bonus),(18,20))
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertFalse(list(g.logs.values()))

    def test_pool_capacity_waits_without_duplicate_writes_and_handles_cancellation(self):
        for cancel in (True,False):
            with self.subTest(cancel=cancel):
                ctx=self.campaign()
                self.flush(ctx,8)
                api,g=ctx.api,ctx.g
                ctx.lua.execute("""
                    local set=cm.set_mercenary_pool_unit_scripted_capacity_bonus
                    requests=0
                    function cm:set_mercenary_pool_unit_scripted_capacity_bonus(item,n,source)
                        if source=='wh3pt_mod_stock' then
                            requests=requests+1
                            pending=function() set(self,item,n,source) end
                        else set(self,item,n,source) end
                    end
                """)
                api.click('mod_stock_guard')
                self.flush(ctx,2)
                if cancel: api.click('mod_stock_guard')
                self.flush(ctx,2)
                self.assertEqual((g.requests,g.stock_calls),(1,0))
                self.assertFalse(api.model.status_error,api.model.status)
                g.pending()
                self.flush(ctx,4)
                if not cancel:
                    self.assertEqual((g.mod_stock.count,g.mod_stock.bonus,g.requests),(20,18,1))
                    api.native_toggle(False)
                    self.flush(ctx,3)
                self.assertEqual(g.requests,2)
                g.pending()
                self.flush(ctx,12)
                self.assertEqual((g.mod_stock.bonus,g.requests,len(g.queue)),(0,2,0))
                self.assertEqual(g.stock_calls,0 if cancel else 1)
                self.assertFalse(api.model.status_error,api.model.status)
                self.assertFalse(self.mods(ctx)['guard'][1].pool_error)

    def test_pool_capacity_bonus_can_arrive_before_maximum(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.flush(ctx,8)
        ctx.lua.execute("""
            local set=cm.set_mercenary_pool_unit_scripted_capacity_bonus
            function cm:set_mercenary_pool_unit_scripted_capacity_bonus(item,n,source)
                set(self,item,n,source)
                if source=='wh3pt_mod_stock' then mod_stock.max=2 end
            end
        """)
        api.click('mod_stock_guard')
        self.flush(ctx,4)
        self.assertEqual((g.mod_stock.bonus,g.mod_stock.max,g.bonus_calls,g.stock_calls),(18,2,1,0))
        self.assertFalse(api.model.status_error,api.model.status)
        g.mod_stock.max=20
        self.flush(ctx,10)
        self.assertEqual((g.mod_stock.count,g.bonus_calls,g.stock_calls),(20,1,1))
        self.assertTrue(api.model.native_ready.guard)
        self.assertEqual(len(g.queue),0)

    def test_invalid_prices_leave_both_windows_without_a_purchase_action(self):
        for cost in ('0','nil','-1'):
            with self.subTest(cost=cost):
                ctx=self.campaign()
                api,g=ctx.api,ctx.g
                ctx.lua.execute("""
                    local read=common.get_context_value
                    function common.get_context_value(kind,id,prop)
                        if id=='storm-tank' and prop=='BaseCost' then return %s end
                        return read(kind,id,prop)
                    end
                """ % cost)
                self.mount(ctx,{'used_mods.txt':'mod "units.pack";','data/units.pack':write_pack({},3)})
                self.flush(ctx,10)
                api.click('open')
                api.click('tab_精英')
                api.click('mod_stock_storm-tank')
                self.flush(ctx,10)
                self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
                self.assertIn('暂不可动态招募',api.model.status)
                self.assertTrue(any('暂不可招募' in w.text for w in ctx.live() if w.id.startswith('wh3pt_strategy_info_')))
                ctx.elite_window([api.strategic.units[1].native_key])
                ctx.lua.execute("""
                    function find_uicomponent(_,first,second,third)
                        if first=='main_units_panel' and third=='mercenary_display' then return elite_display end
                    end
                """)
                api.click('elite_tab_dynamic')
                self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
                self.assertIn('暂不可招募',g.widgets.wh3pt_dynamic_hint_1.text)
                api.click('mod_buy_storm-tank')
                self.assertIn('暂不可动态招募',api.model.status)
                self.assertNotIn('重新扫描',api.model.status)
                self.assertEqual((g.treasury_balance,g.army_count),(5000,1))
                g.elite_display.SetVisible(g.elite_display,False)
                api.click('mod_recruit_storm-tank')
                self.flush(ctx,6)
                self.assertEqual((g.treasury_balance,g.army_count),(5000,1))

    def test_price_changes_require_rescan_before_debit(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.mount(ctx,{'used_mods.txt':'mod "army.pack";','data/army.pack':write_pack({},3)})
        ctx.lua.execute("""
            local read=common.get_context_value
            unit_price=500
            function common.get_context_value(kind,id,prop)
                if id=='storm-tank' and prop=='BaseCost' then return unit_price end
                return read(kind,id,prop)
            end
        """)
        self.flush(ctx,10)
        api.click('open')
        api.click('tab_精英')
        api.click('mod_stock_storm-tank')
        self.flush(ctx,10)
        buy='mod_buy_storm-tank'
        for price,prompt in [(0,'暂不可动态招募'),(850,'重扫')]:
            g.unit_price=price
            api.click(buy)
            self.assertIn(prompt,api.model.status)
            self.assertEqual((g.treasury_balance,g.army_count),(5000,1))
            api.click('mod_rescan')
            self.flush(ctx,12)
            self.assertEqual(self.mods(ctx)['storm-tank'][1].recruitment_cost,price)
            live=[w.text for w in ctx.live() if w.id=='wh3pt_'+buy]
            self.assertEqual(live,['动态招募 · 850 金'] if price else [])
        api.click(buy)
        self.flush(ctx,8)
        self.assertEqual((g.treasury_balance,g.army_count),(4150,2))

    def test_moon_quest_existing_slot_cap_refill_and_revert(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        key='wyccc_moon_marines_ror'
        ctx.lua.execute("""
            local key='wyccc_moon_marines_ror'
            mod_slots[key]={count=0,max=4,bonus=0,owner='player'}
            task_locks[key],unit_caps[key]=true,4
        """)
        self.flush(ctx)
        api.click('open')
        api.click('tab_精英')
        button='mod_stock_'+key
        self.assertEqual(g.widgets['wh3pt_'+button].text,'加入招募池')
        self.assertTrue(g.task_locks[key])
        self.assertEqual((len(g.mod_adds),len(g.cap_changes),g.unlocks[key]),(0,0,None))
        api.click(button)
        self.flush(ctx,10)
        self.assertFalse(api.model.status_error,api.model.status)
        self.assertEqual(g.widgets['wh3pt_'+button].text,'移出招募池')
        slot=g.mod_slots[key]
        self.assertEqual((slot.count,slot.max,slot.bonus,g.unit_caps[key]),(20,20,16,9999))
        self.assertFalse(g.task_locks[key])
        self.assertEqual(list(g.cap_changes.values()),[9995])
        self.assertEqual((g.stock_calls,len(g.mod_adds),len(g.registrations)),(1,0,0))
        slot.count=16
        g.task_locks[key]=True
        ctx.lua.execute("core:trigger_event('MissionSucceeded',{faction=function() return cm:get_faction('player') end})")
        self.flush(ctx,10)
        self.assertEqual(slot.count,20)
        self.assertFalse(g.task_locks[key])
        g.first_tick()
        self.flush(ctx,12)
        self.assertEqual((len(g.cap_changes),g.unit_caps[key],g.bonus_calls),(1,9999,1))
        g.unit_caps[key]+=3  # Bonus granted afterwards by the mod.
        api.click(button)
        self.flush(ctx,10)
        self.assertEqual((slot.max,slot.bonus,g.unit_caps[key]),(4,0,7))
        self.assertEqual(list(g.cap_changes.values()),[9995,-9995])
        self.assertFalse(g.task_locks[key])
        self.assertFalse(list(g.logs.values()))

    def test_dynamic_pool_waits_for_drawer_and_reuses_empty_slot(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.flush(ctx)
        ctx.lua.execute("""
            drawer=root:CreateComponent('recruitment_options','ui/wh3pt/label')
            function find_uicomponent(_,first,second,third)
                if first=='main_units_panel' and second=='recruitment_options' and not third then return drawer end
            end
        """)
        key='storm-tank'
        g.unit_caps[key]=1
        g.task_locks[key]=True
        api.click('mod_stock_'+key)
        self.flush(ctx,6)
        self.assertEqual((len(g.mod_adds),len(g.cap_changes),g.unlocks[key]),(0,0,None))
        ctx.lua.execute('drawer:SetVisible(false)')
        self.flush(ctx,12)
        self.assertFalse(api.model.status_error,api.model.status)
        self.assertEqual(list(g.mod_adds.values()),[key])
        slot=g.mod_slots[key]
        self.assertEqual((slot.count,slot.max,g.unit_caps[key],g.task_locks[key]),(20,20,9999,False))
        self.assertEqual(len(g.native_pool),0)
        self.assertEqual(g.mod_stock.count,0)
        api.native_toggle(False)
        self.flush(ctx,10)
        self.assertEqual((slot.count,slot.max,g.unit_caps[key]),(0,0,1))
        api.click('mod_stock_'+key)
        self.flush(ctx,10)
        self.assertEqual((slot.count,slot.max,g.unit_caps[key],len(g.mod_adds)),(20,20,9999,1))
        self.assertFalse(list(g.logs.values()))

    def test_rejected_group_does_not_loop_or_block_other_selected_units(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.flush(ctx)
        key='storm-tank'
        g.reject_group=key
        api.click('mod_stock_'+key)
        api.click('mod_stock_other')
        self.flush(ctx,22)
        self.assertEqual((len(g.queue),len(g.mod_adds),len(g.cap_changes)),(0,2,0))
        self.assertIsNone(g.unlocks[key])
        self.assertFalse(api.model.status_error)
        self.assertIn('已加入招募池',api.model.status)
        self.assertIn('招募组',self.mods(ctx)[key][1].dynamic)
        self.assertFalse(self.mods(ctx)['other'][1].dynamic)
        self.assertEqual(g.mod_slots.other.count,20)
        self.assertEqual(g.mod_stock.count,0)
        self.assertFalse(api.model.native_syncing)
        api.click('mod_stock_'+key)
        self.flush(ctx,8)
        self.assertEqual(len(g.mod_adds),2)
        self.assertFalse(api.model.status_error,api.model.status)

    def test_ignored_cap_and_relocked_unit_never_report_success(self):
        for reject in (True,False):
            ctx=self.campaign()
            api,g=ctx.api,ctx.g
            self.flush(ctx)
            g.unit_caps.guard=4
            g.task_locks.guard=True
            g.reject_cap=reject
            g.relock=not reject
            api.click('mod_stock_guard')
            self.flush(ctx,15)
            self.assertTrue(api.model.status_error)
            self.assertFalse(self.mods(ctx)['guard'][1].dynamic)
            self.assertIn('上限' if reject else '限制',api.model.status)
            self.assertEqual((len(g.queue),len(g.cap_changes)),(0,1))
            self.assertFalse(api.model.native_syncing)
            api.click('mod_stock_guard')
            self.flush(ctx,10)
            self.assertEqual((g.unit_caps.guard,g.mod_stock.bonus),(4,0))

    def test_partial_cap_grant_unwinds_only_applied_delta(self):
        ctx=self.campaign()
        self.flush(ctx)
        g=ctx.g
        g.unit_caps.guard=4
        g.clamp_cap=100
        ctx.api.click('mod_stock_guard')
        self.flush(ctx,15)
        self.assertTrue(ctx.api.model.status_error)
        self.assertFalse(self.mods(ctx)['guard'][1].dynamic)
        self.assertEqual((len(g.queue),len(g.cap_changes),g.unit_caps.guard),(0,1,100))
        ctx.api.click('mod_stock_guard')
        self.flush(ctx,10)
        self.assertEqual((g.unit_caps.guard,g.mod_stock.bonus),(4,0))
        self.assertEqual(list(g.cap_changes.values()),[9995,-96])

    def test_user_cancels_during_registration_or_cap_write(self):
        for n in (1,3):
            ctx=self.campaign()
            api,g=ctx.api,ctx.g
            self.flush(ctx)
            key='storm-tank'
            g.unit_caps[key]=4
            api.click('mod_stock_'+key)
            self.flush(ctx,n)
            api.click('mod_stock_'+key)
            self.flush(ctx,12)
            self.assertEqual((len(g.mod_adds),len(g.queue),g.unit_caps[key]),(1,0,4))
            self.assertIsNone(g.unlocks[key])
            self.assertEqual((g.mod_slots[key].count,g.mod_slots[key].max),(0,0))
            self.assertFalse(list(g.logs.values()))

    def mount(self,ctx,files,source=None):
        ctx.g.fixtures=ctx.lua.table_from(files)
        ctx.g.launch_source=source
        ctx.lua.execute("""
            local open=io.open
            function os.getenv(name)
                if name=='APPDATA' then return 'C:/Profile' end
                if name=='WH3PT_MOD_LIST' then return launch_source end
            end
            probe_paths={}
            function io.open(name,mode)
                if mode~='rb' and not name:match('%.txt$') then return open(name,mode) end
                probe_paths[#probe_paths+1]=name
                local s=fixtures[name]
                if not s then return end
                local pos=0
                return {read=function(_,n)
                    local v=string.sub_lua(s,pos+1,pos+n)
                    pos=pos+#v
                    return v
                end,seek=function(_,whence,n)
                    pos=(whence=='end' and #s or 0)+n
                    return pos
                end,close=function() end}
            end
        """)

    def route_pack(self,units,extra=None):
        groups=[dict(key='actual_'+u, unit_record=u, chance_to_replenish=0, max_count=1,
                     max_replenish_per_turn=0,use_partial_replenishment=False,ui_order=i) for i,u in enumerate(units)]
        junction=[dict(group=g['key'],key=i,pool='special',initial_unit_count=0) for i,g in enumerate(groups)]
        return write_pack({
            **(extra or {}),
            r'db\mercenary_unit_groups_tables\test':encode('mercenary_unit_groups_tables',3,groups),
            r'db\mercenary_pool_to_groups_junctions_tables\test':encode('mercenary_pool_to_groups_junctions_tables',3,junction),
            r'db\mercenary_pools_tables\test':encode('mercenary_pools_tables',1,[dict(key='special',recruitment_source=None,ui_recruitment_info='special')]),
            r'script\campaign\mod\untrusted.lua':b'error("must never run")',
        },pack_type=3,compress=True)

    @staticmethod
    def pool_pack(pool, *, group='actual_storm-tank', unit='storm-tank', source=None,
                  junction=None, extra=None):
        groups='mercenary_unit_groups_tables'
        links='mercenary_pool_to_groups_junctions_tables'
        pools='mercenary_pools_tables'
        rows={f'db\\{groups}\\test':encode(groups,3,[dict(key=group,unit_record=unit)]),
              f'db\\{links}\\test':encode(links,3,[dict(key=1938223521,group=group,pool=pool)])
              if junction is None else junction}
        if source is not None:
            rows[f'db\\{pools}\\test']=encode(pools,1,[dict(key=pool,recruitment_source=source)])
        return write_pack({**rows,**(extra or {})},3)

    def expect_tank(self,ctx,source):
        ctx.g.expected_groups=ctx.lua.table_from({'storm-tank':'actual_storm-tank'})
        ctx.g.expected_sources=ctx.lua.table_from({'storm-tank':source})

    def test_all_vanilla_pool_sources_are_embedded_and_used(self):
        ctx=self.campaign()
        table='mercenary_pools_tables'
        rows=[r for d in read_pack(Path(GAME)/'data/db.pack',
              lambda n:n.startswith(f'db\\{table}\\')).values() for r in decode(table,d)[1]]
        pools=ctx.api.strategic.elite_pools
        self.assertIsNotNone(pools)
        self.assertEqual(set(pools.keys()),{r['key'] for r in rows})
        for r in rows:
            self.assertEqual((pools[r['key']].source,pools[r['key']].ui),
                             (r['recruitment_source'],r.get('ui_recruitment_info')))
        # Use the actual matcher shipped in this pack, including the misleading
        # Imrik suffix, nonstandard RoR sources, and null-source records.
        payload=self.files[r'script\campaign\mod\wh3pt_panel.lua'].decode()
        start=payload.index('local function decode_group_frame')
        end=payload.index('local function create_runtime_elites',start)
        create=ctx.lua.execute(payload[start:end]+'\nreturn create_group_index')
        self.mount(ctx,{'used_mods.txt':'mod "fixture.pack";'})
        for r in rows:
            with self.subTest(pool=r['key']):
                ctx.g.fixtures['data/fixture.pack']=self.pool_pack(r['key'])
                index=create(ctx.lua.eval('function() end'),ctx.api.strategic.elite_categories,pools)
                index.load(ctx.lua.eval('function(fn) fn() end'),ctx.lua.eval('function() end'))
                route=index.match('storm-tank',ctx.g.cm.get_faction(ctx.g.cm,'player'))
                self.assertEqual(route.source,r['recruitment_source'] or r['key'])
                self.assertFalse(route.unconfirmed)

    def test_first_enabled_pack_overrides_vanilla_and_lower_priority_records(self):
        ctx=self.campaign()
        pool='wh3_dlc20_renown_pool'
        self.mount(ctx,{'used_mods.txt':'mod "top.pack";\nmod "low.pack";',
            'data/top.pack':self.pool_pack(pool,source='top_source'),
            'data/low.pack':self.pool_pack(pool,unit='other',source='low_source')})
        self.expect_tank(ctx,'top_source')
        self.flush(ctx,12)
        ctx.api.click('mod_stock_storm-tank')
        ctx.api.click('mod_stock_other')
        self.flush(ctx,15)
        self.assertEqual(list(ctx.g.mod_adds.values()),['storm-tank'])
        self.assertTrue(self.mods(ctx)['other'][1].dynamic)
        self.assertEqual(ctx.g.mod_slots['storm-tank'].count,20)
        self.assertEqual(ctx.api.strategic.elite_pools[pool].source,'wh3_main_regiments_of_renown_pool')

    def test_list_encodings_locations_exclusions_and_no_profile_union(self):
        line=('// mod "ignored.pack"; mod "comment.pack";\r\n'
              'add_working_directory "D:/Steam/workshop/content/1142710/42"; '
              'MOD "刀兵.pack"; mod "other.pack"; mod "OTHER.pack"; exclude_pack_file "other.pack";')
        root='C:/Profile/The Creative Assembly/'
        for name,encoding in [('mod_list.txt','utf-8-sig'),('used_mods.txt','utf-16'),
                (root+'TWMM/used_mods.txt','utf-16-le'),(root+'TWMM/games/wh3/used_mods.txt','utf-8'),
                (root+'Warhammer3/scripts/user.script.txt','utf-16-be')]:
            with self.subTest(name=name):
                ctx=self.campaign()
                self.mount(ctx,{name:line.encode(encoding),
                    '../../workshop/content/1142710/42/刀兵.pack':self.route_pack(['storm-tank'])})
                self.expect_tank(ctx,'special')
                self.flush(ctx,10)
                ctx.api.click('mod_stock_storm-tank')
                self.flush(ctx,12)
                self.assertEqual(list(ctx.g.mod_adds.values()),['storm-tank'])
                self.assertFalse(any(p.endswith(('ignored.pack','other.pack','comment.pack'))
                                     for p in ctx.g.probe_paths.values()))
        ctx=self.campaign()
        self.mount(ctx,{'used_mods.txt':'mod "inactive.pack";','mod_list.txt':'mod "selected.pack";',
            'data/inactive.pack':self.route_pack(['other']),
            'data/selected.pack':self.route_pack(['storm-tank'])},source='mod_list.txt')
        self.expect_tank(ctx,'special')
        self.flush(ctx,12)
        self.assertNotIn('data/inactive.pack',ctx.g.probe_paths.values())
        ctx.api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertEqual(list(ctx.g.mod_adds.values()),['storm-tank'])

    def test_twmm_absolute_pack_uses_its_own_id_only(self):
        ctx = self.campaign()
        self.mount(ctx, {'C:/Profile/The Creative Assembly/TWMM/games/wh3/used_mods.txt':
                         'mod "D:/Steam/steamapps/workshop/content/1142710/42/units.pack";',
                         '../../workshop/content/1142710/42/units.pack': self.route_pack(['storm-tank']),
                         'data/units.pack': self.route_pack(['other'])})
        self.expect_tank(ctx, 'special')
        self.flush(ctx, 12)
        self.assertIn('../../workshop/content/1142710/42/units.pack', ctx.g.probe_paths.values())
        self.assertNotIn('data/units.pack', ctx.g.probe_paths.values())

    def test_other_launchers_select_one_order_with_better_live_coverage(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.mount(ctx,{'used_mods.txt':'mod "old.pack";','mod_list.txt':'mod "active.pack";',
            'data/old.pack':self.route_pack(['other']),
            'data/active.pack':self.route_pack(['storm-tank','guard'])})
        self.expect_tank(ctx,'special')
        self.flush(ctx,14)
        api.click('mod_stock_storm-tank')
        api.click('mod_stock_other')
        self.flush(ctx,15)
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertTrue(self.mods(ctx)['other'][1].dynamic)
        self.assertFalse(api.model.mod_scan_warning)
        self.assertIn('mod list selected\tmod_list.txt',g.written_files['wh3pt_elite.log'])

    def test_explicit_missing_or_malformed_list_does_not_use_stale_order(self):
        for data in (None,b'\xff\xfe\x00',b'x'*524289,b'mod "skip.pack"; exclude_pack_file "skip.pack";'):
            with self.subTest(size=len(data) if data else 0):
                ctx=self.campaign()
                files={'used_mods.txt':'mod "old.pack";','data/old.pack':self.route_pack(['storm-tank'])}
                if data is not None: files['mod_list.txt']=data
                self.mount(ctx,files,source='mod_list.txt')
                self.flush(ctx,10)
                self.assertEqual(list(ctx.g.probe_paths.values()),['mod_list.txt'])
                self.assertTrue(ctx.api.model.mod_scan_warning)
                self.assertFalse(ctx.api.model.mod_scanning)
                self.assertIn('storm-tank',self.mods(ctx))
                self.assertFalse(list(ctx.g.logs.values()))

    def test_duplicate_and_large_lists_keep_valid_packs_but_reject_unsafe_paths(self):
        ctx=self.campaign()
        files={f'data/mod{i}.pack':write_pack({},3) for i in range(300)}
        files['data/mod299.pack']=self.route_pack(['storm-tank'])
        files['used_mods.txt']=('mod "../escape.pack"; mod "D:/other.pack"; mod "mod0.pack"; mod "CON.pack";\n'
            +'mod "'+'x'*5000+'.pack"; '
            +'mod "MOD0.pack";\n'+'\n'.join(f'mod "mod{i}.pack";' for i in range(300)))
        self.mount(ctx,files)
        self.expect_tank(ctx,'special')
        self.flush(ctx,320)
        self.assertFalse(ctx.api.model.mod_scanning)
        ctx.api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertEqual(list(ctx.g.mod_adds.values()),['storm-tank'])
        opened=[s.lower() for s in ctx.g.probe_paths.values() if s.lower().endswith('.pack')]
        self.assertEqual(opened,[f'data/mod{i}.pack' for i in range(300)])

    def test_bad_entries_do_not_discard_other_recruitment_or_category_tables(self):
        ctx=self.campaign()
        extra={r'db\mercenary_pools_tables\empty':b'',
               r'db\mercenary_unit_groups_tables\oversize':b'x'*131073,
               r'db\main_units_tables\units':encode('main_units_tables',7,[
                    dict(unit='storm-tank',ui_unit_group_land='infantry_sword')])}
        self.mount(ctx,{'used_mods.txt':'mod "army.pack";',
            'data/army.pack':self.pool_pack('special',source='custom',extra=extra)})
        self.expect_tank(ctx,'custom')
        self.flush(ctx,12)
        self.assertEqual(self.mods(ctx)['storm-tank'][1].category,'infantry')
        self.assertTrue(ctx.api.model.mod_scan_warning)
        ctx.api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertEqual(list(ctx.g.mod_adds.values()),['storm-tank'])
        self.assertEqual(ctx.g.mod_slots['storm-tank'].count,20)

    def test_missing_player_source_does_not_use_an_unrelated_faction_route(self):
        ctx=self.campaign()
        tab='mercenary_pool_to_groups_junctions_tables'
        links=encode(tab,3,[dict(group='actual_storm-tank',key=1938223521,pool='unknown',faction_requirement='player'),
                            dict(group='actual_storm-tank',key=1938223522,pool='wh3_dlc20_renown_pool',faction_requirement='other')])
        self.mount(ctx,{'used_mods.txt':'mod "army.pack";',
            'data/army.pack':self.pool_pack('unknown',junction=links)})
        self.flush(ctx,12)
        ctx.api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        row=self.mods(ctx)['storm-tank'][1]
        self.assertIn('来源',row.pool_error)
        self.assertFalse(row.dynamic)
        self.assertNotIn('mod register empty',ctx.g.written_files['wh3pt_elite.log'])

    def test_unknown_source_never_guesses_and_recovers_on_rescan(self):
        for junction in (b'corrupt',b'',None):
            with self.subTest(junction=junction):
                ctx=self.campaign()
                api,g=ctx.api,ctx.g
                self.mount(ctx,{'used_mods.txt':'mod "army.pack";',
                    'data/army.pack':self.pool_pack('custom',junction=junction)})
                self.expect_tank(ctx,'fixed')
                self.flush(ctx,12)
                api.click('open')
                api.click('tab_精英')
                api.click('mod_stock_storm-tank')
                self.flush(ctx,12)
                row=self.mods(ctx)['storm-tank'][1]
                self.assertTrue(api.model.mod_scan_warning)
                self.assertIn('来源',row.pool_error)
                self.assertFalse(row.dynamic)
                self.assertNotIn('mod register empty',g.written_files['wh3pt_elite.log'])
                self.assertIsNotNone(g.widgets.wh3pt_mod_rescan)
                g.fixtures['data/army.pack']=self.pool_pack('custom',source='fixed')
                api.click('mod_rescan')
                self.flush(ctx,18)
                row=self.mods(ctx)['storm-tank'][1]
                self.assertFalse(row.dynamic or row.pool_error or api.model.mod_scan_warning)
                self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
                self.assertEqual(g.mod_slots['storm-tank'].count,20)
                self.assertTrue(row.custom)
                self.assertFalse(list(g.logs.values()))

    def test_mod_sources_share_native_categories_in_f9_and_recruitment(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        # The dependency provides only custom child groups, with no mercenary tables.
        raw=encode('main_units_tables',7,[
            dict(unit='storm-tank',ui_unit_group_land='new_sword',is_renown=True),
            dict(unit='guard',ui_unit_group_land='infantry_sword'),
            dict(unit='other',ui_unit_group_land='campaign_special'),
            dict(unit='not_loaded',ui_unit_group_land='infantry_sword',is_renown=True)])
        ui=encode('ui_unit_groupings_tables',1,[
            dict(key='new_sword',parent_group='infantry'),
            dict(key='campaign_special',parent_group='campaign_exclusives')])
        self.mount(ctx,{'used_mods.txt':'mod "army.pack";\nmod "rules.pack";\n',
                        'data/army.pack':write_pack({r'db\main_units_tables\units':raw},3),
                        'data/rules.pack':write_pack({r'db\ui_unit_groupings_tables\types':ui},3)})
        self.flush(ctx,12)
        units=self.mods(ctx)
        self.assertEqual(set(units),{'storm-tank','guard','other'})
        native=next(u for u in api.strategic.units.values() if not u.runtime and u.category=='infantry')
        for key in ('storm-tank','guard'):
            u=units[key][1]
            self.assertEqual((u.category,u.category_label,u.category_order),
                             (native.category,native.category_label,native.category_order))
        self.assertEqual(units['other'][1].category,'campaign_exclusives')
        self.assertEqual(units['other'][1].category_label,'扩展兵表')
        self.assertEqual((api.model.mod_flags,api.model.mod_candidates),(1,2))
        self.assertEqual((len(g.registrations),len(g.mod_adds)),(0,0))
        api.click('open')
        api.click('tab_精英')
        api.click('strategy_filter')
        api.click('search_open')
        g.widgets.wh3pt_search.SetStateText(g.widgets.wh3pt_search,'Mod')
        api.click('search_go')
        api.click('strategy_categories')
        self.assertEqual(g.widgets.wh3pt_strategycat_infantry.text,'步兵 · 2')
        self.assertEqual(g.widgets.wh3pt_strategycat_campaign_exclusives.text,'扩展兵表 · 1')
        self.assertIsNone(g.widgets.wh3pt_strategycat_mod_renown)
        self.assertIsNone(g.widgets.wh3pt_strategycat_mod_pool)
        api.click('strategycat_infantry')
        self.assertEqual({w.id for w in ctx.live() if w.id.startswith('wh3pt_mod_stock_')},
                         {'wh3pt_mod_stock_storm-tank','wh3pt_mod_stock_guard'})
        api.click('close')
        ctx.elite_window([native.native_key,'storm-tank','guard','other'])
        api.native_toggle(True)
        self.flush(ctx)
        self.assertEqual({w.id for w in ctx.live() if w.id.startswith('wh3pt_elite_tab_')},
                         {'wh3pt_elite_tab_all','wh3pt_elite_tab_infantry','wh3pt_elite_tab_campaign_exclusives'})
        self.assertIn('3 支',g.widgets.wh3pt_elite_tab_infantry.tooltip)
        for category,visible in [('infantry',{native.native_key,'storm-tank','guard'}),
                                 ('campaign_exclusives',{'other'}),('all',set(g.elite_cards.keys()))]:
            api.click('elite_tab_'+category)
            self.assertEqual({k for k,c in g.elite_cards.items() if c.visible},visible)
        self.assertFalse(list(g.logs.values()))

    def test_expanded_roster_fits_beside_dynamic_tab_and_keeps_ranged_labels_distinct(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        native=[u.native_key for u in ctx.elite_units()]
        raw=encode('main_units_tables',7,[
            dict(unit='guard',ui_unit_group_land='special'),dict(unit='other',ui_unit_group_land='machine')])
        ui=encode('ui_unit_groupings_tables',1,[
            dict(key='special',parent_group='campaign_exclusives'),dict(key='machine',parent_group='constructs')])
        self.mount(ctx,{'used_mods.txt':'mod "units.pack";',
                        'data/units.pack':write_pack({r'db\main_units_tables\test':raw,
                                                      r'db\ui_unit_groupings_tables\test':ui},3)})
        self.flush(ctx,10)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,10)
        ctx.elite_window(native+['guard','other','unrecognized'])
        ctx.lua.execute("""
            function elite_cards.unrecognized:GetContextObject()
                return {Call=function() return 'unrecognized' end}
            end
        """)
        api.click('elite_tab_all')
        tabs=sorted((w for w in ctx.live() if w.id.startswith('wh3pt_elite_tab_')),key=lambda w:w.x)
        self.assertEqual(len(tabs),len(native)+5)
        self.assertEqual(len({w.text for w in tabs}),len(tabs))
        x=g.elite_view.x
        for tab in tabs:
            self.assertGreaterEqual(tab.x,x)
            self.assertNotIn('…',tab.text)
            self.assertLessEqual(tab.TextDimensions(tab)[0],tab.w)
            x=tab.x+tab.w
        self.assertLessEqual(x,g.elite_view.x+g.elite_view.w)
        self.assertEqual(g.widgets.wh3pt_elite_tab_dynamic.text,'动态招募')
        api.click('elite_tab_dynamic')
        self.assertEqual(g.widgets['wh3pt_mod_buy_storm-tank'].text,'招募 500 金')
        self.assertFalse(list(g.logs.values()))

    def test_category_errors_do_not_redirect_recruitment_or_publish_partial_rows(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        raw=encode('main_units_tables',7,[dict(unit='storm-tank',ui_unit_group_land='infantry_sword')])
        pack=self.route_pack(['storm-tank'],{
            r'db\main_units_tables\trailing':raw+b'bad',
            r'db\main_units_tables\unsupported':raw[:4]+struct.pack('<I',999)+raw[8:],
            r'db\main_units_tables\truncated':raw[:-2],
            r'db\ui_unit_groupings_tables\bad':b'bad',
        })
        self.mount(ctx,{'used_mods.txt':'mod "sample.pack";','data/sample.pack':pack})
        g.expected_groups=ctx.lua.table_from({'storm-tank':'actual_storm-tank'})
        g.expected_sources=ctx.lua.table_from({'storm-tank':'special'})
        g.class_names=ctx.lua.table_from({'guard':'关刀步兵','other':'怪物步兵'})
        self.flush(ctx,10)
        rows=self.mods(ctx)
        self.assertEqual(rows['storm-tank'][1].category,'other')
        self.assertEqual(rows['guard'][1].category,'infantry')
        self.assertEqual(rows['other'][1].category,'other')  # ambiguous class
        api.click('mod_stock_storm-tank')
        self.flush(ctx,10)
        api.click('mod_stock_other')
        self.flush(ctx,10)
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertTrue(rows['storm-tank'][1].custom)
        self.assertFalse(rows['storm-tank'][1].dynamic)
        self.assertTrue(rows['other'][1].dynamic)
        self.assertFalse(list(g.logs.values()))

    def test_reloading_rereads_category_layouts_without_caching_disabled_mods(self):
        from database import SCHEMA
        ctx=self.campaign()
        self.mount(ctx,{'used_mods.txt':'mod "army.pack";'})
        for version in map(int,SCHEMA['main_units_tables']):
            with self.subTest(version=version):
                raw=encode('main_units_tables',version,[
                    dict(unit='unrelated',weight='x'*300,land_unit='multi_byte_测试'),
                    dict(unit='guard',ui_unit_group_land='infantry_sword',additional_building_requirement='req'),
                ])
                ctx.g.fixtures['data/army.pack']=write_pack({r'db\main_units_tables\test':raw},3)
                ctx.g.first_tick()
                self.flush(ctx,12)
                self.assertEqual(self.mods(ctx)['guard'][1].category,'infantry')
        ctx.g.fixtures['used_mods.txt']=''
        ctx.g.first_tick()
        self.flush(ctx,12)
        self.assertEqual(self.mods(ctx)['guard'][1].category,'other')
        self.assertFalse(list(ctx.g.logs.values()))

    def test_actual_groups_compressed_and_no_group_and_focused_status(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        ids=['storm-tank']+['example_regiment_'+str(i) for i in range(105)]
        pack=self.route_pack(ids)
        self.mount(ctx,{'used_mods.txt':'add_working_directory "D:/Steam/steamapps/workshop/content/1142710/123";\nmod "sample.pack";\n',
                        '../../workshop/content/1142710/123/sample.pack':pack})
        g.expected_groups=ctx.lua.table_from({'storm-tank':'actual_storm-tank'})
        g.expected_sources=ctx.lua.table_from({'storm-tank':'special'})
        g.names=ctx.lua.table_from({'storm-tank':'玄武','other':'后羲'})
        self.flush(ctx,10)
        api.click('mod_stock_other')
        self.flush(ctx,10)
        self.assertEqual(len(g.mod_adds),0)
        self.assertIn('后羲',api.model.status)
        self.assertIn('动态招募',api.model.status)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertIn('玄武',api.model.status)
        self.assertNotIn('后羲',api.model.status)
        self.assertEqual(g.mod_slots['storm-tank'].count,20)
        self.assertTrue(self.mods(ctx)['storm-tank'][1].custom)
        self.assertFalse(self.mods(ctx)['storm-tank'][1].dynamic)
        self.assertEqual(len(g.registrations),0)
        self.assertFalse(list(g.logs.values()))
        self.assertNotIn('动态招募',api.model.status)
        # Native UI need not contain the custom pool's card. No duplicate paid
        # row should appear when a genuinely ungrouped unit opens the tab.
        ctx.elite_window([api.strategic.units[1].native_key])
        api.click('elite_tab_dynamic')
        self.assertIsNotNone(g.widgets.wh3pt_mod_buy_other)
        self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
        api.click('mod_buy_storm-tank')
        self.assertTrue(api.model.status_error)
        self.assertEqual((g.army_count,g.treasury_balance),(1,5000))

    def test_confirmed_group_rejected_never_uses_paid_fallback(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.mount(ctx,{'used_mods.txt':'mod "sample.pack";','data/sample.pack':self.route_pack(['storm-tank'])})
        g.expected_groups=ctx.lua.table_from({'storm-tank':'actual_storm-tank'})
        g.expected_sources=ctx.lua.table_from({'storm-tank':'special'})
        g.reject_group='storm-tank'
        self.flush(ctx,10)
        api.click('open')
        api.click('tab_精英')
        api.click('strategy_filter')
        api.click('search_open')
        g.widgets.wh3pt_search.SetStateText(g.widgets.wh3pt_search, 'storm-tank')
        api.click('search_go')
        api.click('mod_stock_storm-tank')
        self.flush(ctx,15)
        self.assertTrue(api.model.status_error)
        self.assertIn('未登记招募组',api.model.status)
        self.assertNotIn('动态招募',api.model.status)
        self.assertIsNone(self.mods(ctx)['storm-tank'][1].dynamic)
        self.assertTrue(self.mods(ctx)['storm-tank'][1].pool_error)
        self.assertEqual(g.widgets['wh3pt_mod_stock_storm-tank'].text,'取消加入')
        self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
        api.click('mod_rescan')
        self.flush(ctx,12)
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertFalse(self.mods(ctx)['storm-tank'][1].dynamic)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,6)
        g.reject_group=None
        api.click('mod_stock_storm-tank')
        self.flush(ctx,10)
        self.assertFalse(api.model.status_error,api.model.status)
        self.assertEqual(g.mod_slots['storm-tank'].count,20)
        self.assertIsNone(g.widgets['wh3pt_mod_buy_storm-tank'])
        self.assertEqual(len(g.mod_adds),2)

    def test_large_pack_reads_unaligned_group_tables_with_rounded_seeks(self):
        # A sparse virtual file, with its DB tables behind a 1.6 GB resource.
        # No large memory or disk allocation. Simulate Win32 end seek overflow
        # and single-precision rounding at the file interface.
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        ids=['unit_'+str(i) for i in range(155)]+['storm-tank']
        main=encode('main_units_tables',7,[dict(unit=k,ui_unit_group_land='infantry_sword') for k in ids])
        data=self.route_pack(ids,{r'db\main_units_tables\test':main})
        self.assertEqual(data[32],1)  # first entry is a compressed main_units table
        _,_,_,count,size,_=struct.unpack_from('<6I',data,4)
        hole=1642815791
        prefix=struct.pack('<IB',hole,0)+b'art\\large\0'
        suffix=struct.pack('<IB',700000003,0)+b'other\\large\0'
        head=b'PFH5'+struct.pack('<6I',3,0,0,count+2,size+len(prefix)+len(suffix),0)
        g.header=head+prefix+data[28:28+size]+suffix
        g.body=data[28+size:]
        g.begin_db=28+size+len(prefix)+len(suffix)+hole
        g.float32=lambda x:struct.unpack('<f',struct.pack('<f',x))[0]
        self.mount(ctx,{'used_mods.txt':'mod "large.pack";'})
        ctx.lua.execute('''
            local opened=io.open
            function io.open(name,mode)
                if name~='data/large.pack' then return opened(name,mode) end
                local pos=0
                return {seek=function(_,how,n)
                    if how=='end' then return -1 end
                    pos=float32(n)
                    return pos
                end,read=function(_,n)
                    local s
                    if pos<#header then s=string.sub_lua(header,pos+1,pos+n)
                    else
                        local a=pos-begin_db
                        assert(a>=-255)
                        s=string.rep('x',math.max(0,-a))..string.sub_lua(body,math.max(1,a+1),a+n)
                    end
                    pos=pos+n
                    return s
                end,close=function() end}
            end
        ''')
        g.expected_groups=ctx.lua.table_from({'storm-tank':'actual_storm-tank'})
        g.expected_sources=ctx.lua.table_from({'storm-tank':'special'})
        self.flush(ctx,10)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertEqual(list(g.mod_adds.values()),['storm-tank'])
        self.assertEqual(g.mod_slots['storm-tank'].count,20)
        self.assertFalse(self.mods(ctx)['storm-tank'][1].dynamic)
        self.assertEqual(self.mods(ctx)['storm-tank'][1].category,'infantry')
        self.assertIn('专属招募池',api.model.status)

    def test_multiple_no_group_units_reload_and_purchase_on_second_page(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.mount(ctx,{'used_mods.txt':'mod "sample.pack";','data/sample.pack':self.route_pack(['unrelated'])})
        ctx.lua.execute("""
            for i=1,12 do
                local key='boss_'..i
                flag_list[#flag_list+1]={Call=function() return key end}
            end
        """)
        self.flush(ctx,10)
        for i in range(1,13):
            api.click('mod_stock_boss_'+str(i))
        self.flush(ctx,10)
        g.first_tick()
        self.flush(ctx,15)
        self.assertEqual(sum(bool(u.dynamic) for _,u in self.mods(ctx).values()),12)
        self.assertEqual((len(g.mod_adds),len(g.registrations),len(g.queue)),(0,0,0))
        ctx.elite_window([api.strategic.units[1].native_key])
        ctx.lua.execute("""
            function find_uicomponent(_,first,second,third)
                if third=='mercenary_display' then return elite_display end
            end
        """)
        api.click('elite_tab_dynamic')
        api.click('dynamic_next')
        self.assertIn('2/',g.widgets.wh3pt_dynamic_note.text)
        self.assertEqual(g.widgets.wh3pt_mod_buy_boss_3.text,'招募 500 金')
        api.click('mod_buy_boss_3')
        self.flush(ctx,5)
        self.assertEqual((g.recruited[1],g.treasury_balance),('boss_3',4500))
        api.click('dynamic_prev')
        self.assertIn('1/',g.widgets.wh3pt_dynamic_note.text)
        self.assertFalse(list(g.logs.values()))

    def test_dynamic_tab_payment_and_refund(self):
        ctx=self.campaign()
        api,g=ctx.api,ctx.g
        self.flush(ctx)
        g.reject_group='storm-tank'
        api.click('mod_stock_storm-tank')
        self.flush(ctx,12)
        self.assertIn('动态招募',api.model.status)
        ctx.elite_window([api.strategic.units[1].native_key])
        ctx.lua.execute("""
            function find_uicomponent(_,first,second,third)
                if first=='main_units_panel' and third=='mercenary_display' then return elite_display end
            end
        """)
        api.click('elite_tab_dynamic')
        self.assertEqual(g.widgets.wh3pt_elite_tab_dynamic.text,'动态招募')
        self.assertEqual(g.widgets['wh3pt_mod_buy_storm-tank'].text,'招募 500 金')
        self.assertFalse(g.elite_cards[api.strategic.units[1].native_key].Visible(g.elite_cards[api.strategic.units[1].native_key],False))
        buy='mod_buy_storm-tank'
        api.click(buy)
        api.click(buy)
        self.flush(ctx,5)
        self.assertEqual((g.treasury_balance,g.army_count,g.recruited[1]),(4500,2,'storm-tank'))
        self.assertFalse(api.model.busy)
        g.ignore_unit=True
        api.click(buy)
        self.flush(ctx,7)
        self.assertEqual((g.treasury_balance,g.army_count),(4500,2))
        self.assertIn('退回',api.model.dynamic_message)
        g.ignore_unit=False
        for field,val in [('treasury_balance',499),('army_count',20),('reject_debit',True),('reject_recruit',True),('removed','storm-tank')]:
            old=g[field];g[field]=val
            expected=(g.treasury_balance,g.army_count)
            api.click(buy)
            self.flush(ctx,3)
            self.assertTrue(api.model.status_error,field)
            self.assertFalse(api.model.busy)
            self.assertEqual((g.treasury_balance,g.army_count),expected,field)
            g[field]=old
        api.click('elite_tab_all')
        self.assertTrue(g.elite_cards[api.strategic.units[1].native_key].Visible(g.elite_cards[api.strategic.units[1].native_key],False))
        g.elite_display.SetVisible(g.elite_display,False)
        api.click('mod_stock_storm-tank')
        self.flush(ctx,8)
        api.click(buy)
        self.assertIn('移出',api.model.status)
        self.assertEqual((g.treasury_balance,g.army_count),(4500,2))

    def test_group_scan_rejects_unsafe_paths_and_corrupt_files(self):
        for plan in ('mod "../escape.pack";','mod "bad.pack";'):
            ctx=self.campaign()
            self.mount(ctx,{'used_mods.txt':plan,'data/bad.pack':b'PFH5'+b'\xff'*24})
            self.flush(ctx,12)
            self.assertFalse(any('escape' in p for p in ctx.g.probe_paths.values()))
            self.assertFalse(ctx.api.model.mod_scanning)
            self.assertEqual(len(ctx.g.mod_adds),0)
            self.assertEqual(len(ctx.g.queue),0)
            self.assertIn('storm-tank',self.mods(ctx))

    def test_runtime_cards_keep_pool_controls_without_direct_recruitment(self):
        ctx=self.campaign()
        self.flush(ctx)
        api,g=ctx.api,ctx.g
        api.click('open')
        api.click('tab_精英')
        api.click('strategy_filter')
        api.click('search_open')
        g.widgets.wh3pt_search.SetStateText(g.widgets.wh3pt_search, 'storm-tank')
        api.click('search_go')
        self.assertEqual(g.widgets['wh3pt_mod_stock_storm-tank'].text,'加入招募池')
        self.assertFalse(any(w.id.startswith('wh3pt_mod_recruit_') for w in ctx.live()))
        self.assertNotIn('编入',self.mods(ctx)['storm-tank'][1].details)
        api.click('mod_recruit_storm-tank')
        self.flush(ctx)
        self.assertFalse(api.model.busy)
        self.assertEqual((g.treasury_balance,g.army_count),(5000,1))
        self.assertEqual((g.bonus_calls,g.stock_calls,len(g.registrations)),(0,0,0))

    def test_mission_rescan_drops_stale_buttons_and_coalesces_requests(self):
        ctx=self.campaign()
        self.flush(ctx)
        ctx.lua.execute("""
            local event={faction=function() return cm:get_faction('player') end}
            local fresh={Call=function() return 'new_ror' end}
            flag_list={flag_list[1],fresh}
            for i=1,4 do core:trigger_event('MissionSucceeded',event) end
        """)
        self.flush(ctx,12)
        self.assertEqual(set(self.mods(ctx)),{'new_ror','other','guard'})
        with self.assertRaisesRegex(Exception,'不可用'):ctx.api.click('mod_stock_storm-tank')
        self.assertEqual((len(ctx.g.queue),ctx.g.bonus_calls,ctx.g.stock_calls),(0,0,0))

    def test_stock_button_profile_and_refused_capacity_are_bounded(self):
        ctx=self.campaign()
        self.flush(ctx)
        api,g=ctx.api,ctx.g
        api.click('open')
        api.click('mod_stock_guard')
        self.flush(ctx,10)
        self.assertEqual(g.mod_stock.count,20)
        api.click('profile_save')
        api.click('mod_stock_guard')
        self.flush(ctx,10)
        self.assertEqual((g.mod_stock.count,g.mod_stock.bonus),(2,0))
        api.click('profile_load')
        self.flush(ctx,12)
        self.assertEqual((g.mod_stock.count,g.mod_stock.bonus),(20,18))
        api.click('mod_stock_guard')
        self.flush(ctx,10)
        g.reject_pool=True
        calls=g.bonus_calls
        api.click('mod_stock_guard')
        self.flush(ctx,12)
        self.assertEqual((g.mod_stock.count,g.mod_stock.bonus),(2,0))
        self.assertEqual(len(g.queue),0)
        self.assertTrue(api.model.status_error)
        self.assertIn('容量',api.model.status)
        self.assertFalse(self.mods(ctx)['guard'][1].dynamic)
        self.assertFalse(api.model.native_syncing)
        api.native_sync(False)
        self.flush(ctx,12)
        self.assertEqual(g.bonus_calls,calls+1)
        self.assertEqual(len(g.queue),0)

    def test_profile_loaded_before_first_scan_waits_for_matching_mod(self):
        ctx=self.campaign()
        self.flush(ctx)
        ctx.api.click('open')
        ctx.api.click('mod_stock_guard')
        self.flush(ctx,10)
        ctx.api.click('profile_save')
        ctx.api.click('mod_stock_guard')
        self.flush(ctx,10)
        ctx.g.first_tick()
        ctx.api.click('open')
        ctx.api.click('profile_load')
        self.flush(ctx,14)
        self.assertEqual((ctx.g.mod_stock.count,ctx.g.mod_stock.bonus),(20,18))
        self.assertEqual(len(ctx.g.registrations),0)

    def test_pool_read_failure_and_duplicate_never_write(self):
        ctx=self.campaign()
        ctx.g.duplicate=True
        self.flush(ctx)
        self.assertFalse(self.mods(ctx)['guard'][1].can_stock)
        ctx.api.native_toggle(True)
        self.flush(ctx)
        ctx.lua.execute("flag_list={}; hide=true; duplicate=false; first_tick()")
        self.flush(ctx)
        self.assertEqual(self.mods(ctx),{})
        self.assertTrue(ctx.api.model.mod_scan_warning)
        self.assertEqual((ctx.g.bonus_calls,ctx.g.stock_calls,len(ctx.g.registrations)),(0,0,0))

    def test_821_units_mods_not_sent_to_preseed_and_multiplayer_cancel(self):
        ctx=self.campaign()
        ctx.lua.execute("""
            hide=true
            for i=1,551 do
                local id='example_ror_'..i
                flag_list[#flag_list+1]={Call=function() return id end}
            end
        """)
        ctx.g.missing_groups[ctx.api.strategic.units[1].native_key]=True
        ctx.g.first_tick()
        self.flush(ctx,50)
        self.assertEqual(ctx.api.model.mod_flags,552)
        self.assertEqual(len(ctx.api.strategic.units),821)
        self.assertEqual(len(ctx.g.registrations),1)
        self.assertEqual(len(ctx.g.queue),0)
        self.assertEqual(ctx.g.registrations[1],ctx.api.strategic.units[1].native_key)
        ctx.g.first_tick()
        ctx.g.multiplayer=True
        self.flush(ctx)
        self.assertFalse(self.mods(ctx))
        self.assertFalse(list(ctx.g.logs.values()))
