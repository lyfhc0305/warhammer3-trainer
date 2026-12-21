from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
from lupa.lua51 import LuaRuntime
from tests import default_ingame, requires_game, ROOT, SRC, REFERENCE
from tests.pack_sources import source_files
from build_ingame import BUTTON_STATES, DESIGN, LABEL_STATES, PALETTE, build_ingame, mock_font_lua
from trainer_core import GAME
from game_compat import game_version, manifest_addons, read_manifest
from pack_io import read_pack
from database import decode
from ingame_installer import verify_game
from ui_engine import FONT_SIZES, compensate, engine_rgb

RESOLUTIONS = [(1280, 720), (1920, 1080), (2560, 1440)]
TEXT_SCALES = [1.0, 1.5, 2.0]
VIEWS = ['总览', '阵营专属', '内政', '军队', '生成角色', '战斗', '精英', '神器', '特殊Buff', 'sheet', 'collapsed', 'search', 'favs', 'preset', 'scale']


@requires_game
class InGameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload, cls.report = default_ingame()
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'test.pack'; p.write_bytes(cls.payload)
            cls.files=read_pack(p)
            cls.sources = source_files(cls.files, cls.report)
            if verify_game(GAME, p) != cls.payload:
                raise AssertionError('生成的面板包回读不一致')

    def setUp(self):
        self.new_campaign()

    def new_campaign(self, registry=None):
        self.lua=LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute((ROOT/'tests/runtime_mock.lua').read_text(encoding='utf-8'))
        if registry is not None:
            self.lua.globals().registry = self.lua.table_from(registry)
        self.lua.execute("""common = {get_context_value = function(kind, key, property)
            if kind == 'CcoMainUnitRecord' and property == 'IsOwned' then return true end
        end}""")
        self.lua.globals().known_bundle_keys=self.lua.table_from({r['key']:True for n,d in self.files.items() if n.startswith('db\\effect_bundles_tables\\') for r in decode('effect_bundles_tables',d)[1]})
        self.lua.execute(mock_font_lua())
        self.api=self.lua.execute(self.files['script\\campaign\\mod\\wh3pt_panel.lua'].decode('utf-8'))
        self.g=self.lua.globals()
        groups = decode('mercenary_pool_to_groups_junctions_tables',
                        self.files[r'db\mercenary_pool_to_groups_junctions_tables\wh3pt_native_ror'])[1]
        self.g.regiment_group_keys = self.lua.table_from([r['group'] for r in groups])
        self.g.first_tick()
        self.assertEqual(len(self.g.logs),0)

    def tearDown(self):
        self.assertEqual(list(self.g.stale_ui_calls.values()),[])

    def feature(self,key):
        return next(v for v in self.api.catalog.values() if v.id==key)

    def test_campaign_ui_root_can_be_destroyed_and_recreated_while_open(self):
        self.api.click('open')
        prior = self.g.widgets['wh3pt_panel']
        self.g.recreate_ui_root()
        self.assertTrue(prior.dead)
        self.assertFalse(self.g.widgets['wh3pt_panel'].dead)
        self.api.click('tab_内政')
        self.assertFalse(self.g.widgets['wh3pt_toggle_order'].disabled)

    def strategic_fixture(self):
        self.lua.execute("""
            resource_value, reject_resource, reject_recruit, army_count = 20, false, false, 1
            recruited = {}
            local f = cm:get_faction('player')
            function f:subculture() return 'wh3_main_sc_ksl_kislev' end
            function f:pooled_resource_manager()
                return {resource=function(_, key)
                    return {is_null_interface=function() return key ~= 'wh3_main_ksl_devotion' end,
                        value=function() return resource_value end}
                end}
            end
            function cm:faction_add_pooled_resource(name,key,factor,delta)
                assert(name=='player' and key=='wh3_main_ksl_devotion')
                if not reject_resource then resource_value=resource_value+delta end
            end
            army={is_null_interface=function() return false end,is_armed_citizenry=function() return false end}
            function army:unit_list()
                return {num_items=function() return army_count end,item_at=function(_,i)
                    return {unit_key=function() return recruited[i] or 'general' end}
                end}
            end
            function characters[1]:character_type(kind) return kind=='general' end
        """.replace("function characters[1]:character_type(kind) return kind=='general' end",
                    "characters[1].character_type=function(_,kind) return kind=='general' end"))
        self.lua.execute("""
            characters[1].military_force=function() return army end
            characters[2].character_type=function() return false end
            function cm:grant_unit_to_character(lookup,key)
                assert(lookup=='character_cqi:101')
                if not reject_recruit then recruited[army_count]=key; army_count=army_count+1 end
            end
            core:trigger_event('CharacterSelected', {character=function() return characters[1] end})
        """)

    def test_special_resource_set_readback_and_invalid_requests(self):
        self.strategic_fixture()
        index=next(i for i,d in self.api.strategic.resources.items() if d.id=='wh3_main_ksl_devotion')
        self.api.set_resource(index,'1000'); self.g.flush()
        self.assertEqual(self.g.resource_value,1000)
        for raw in ['nan','1.5','-101','2147483648']:
            with self.assertRaises(Exception): self.api.set_resource(index,raw)
        self.g.reject_resource=True
        self.api.set_resource(index,'2000'); self.g.flush()
        self.assertTrue(any('实际 1000' in line for line in self.g.logs.values()))
        self.g.multiplayer=True
        with self.assertRaises(Exception): self.api.set_resource(index,'3000')

    def native_flush(self):
        self.g.flush(); self.g.flush()

    def test_profile_new_campaign_switches_battle_drafts_undo_and_no_commands(self):
        def enter(key, value):
            widget = self.g.widgets['wh3pt_' + key]
            widget.SetStateText(widget, value)

        self.strategic_fixture()
        self.api.click('open')
        self.assertEqual(self.g.widgets.wh3pt_profile_save.text, '保存配置')
        self.assertEqual(self.g.widgets.wh3pt_profile_load.text, '一键加载')
        enter('home_resource_value', '77123')
        self.api.click('tab_内政')
        enter('cinput_treasury', '88123')
        enter('cinput_auto_upgrade', '12500')
        self.api.click('cmd_auto_upgrade')
        self.api.click('cmd_full_map')
        self.api.apply('income', True, '275')
        self.drain_income()
        self.api.click('tab_军队')
        self.api.command('points_per_rank','7')
        enter('cinput_xp_all', '99123')
        self.api.click('cmd_auto_skills')
        self.api.click('tab_战斗')
        self.api.apply('attack', True, '44.5')
        self.api.apply('healing', True, '2')
        self.api.apply('battle_general', True, '1')
        enter('input_attack', '55')
        enter('input_ward', '67')
        self.api.click('tab_总览')
        self.api.click('profile_save')
        self.assertIn('已保存配置', self.api.model.status)
        saved = dict(self.g.registry.items())
        record = ''.join(saved.values())
        for excluded in ('77123', '88123', '99123', 'treasury', 'xp_all', 'resource', 'skill_points', 'fav.'):
            self.assertNotIn(excluded, record)
        self.assertFalse(list(self.g.stale_ui_calls.values()))

        # Only the persistent game registry crosses the Lua session boundary.
        self.new_campaign(saved)
        self.assertEqual(len(self.g.shroud_calls), 0)
        self.strategic_fixture()
        self.assertIsNone(self.api.snapshot().features.attack)
        self.api.click('open')
        enter('home_resource_value', '555')
        self.api.click('tab_内政')
        enter('cinput_treasury', '65432')
        self.api.click('tab_军队')
        enter('cinput_xp_all', '4231')
        self.api.click('tab_战斗')
        self.api.apply('revive', True, '4')
        enter('input_ward', '26')
        self.api.click('tab_总览')
        self.api.click('profile_load')
        self.drain_income()
        self.assertFalse(self.api.model.status_error, self.api.model.status)
        snap = self.api.snapshot()
        self.assertEqual((snap.features.attack, snap.features.healing, snap.features.revive,
                          snap.features.battle_general, snap.features.ward, snap.features.income),
                         (44.5, 2, None, 1, None, 275))
        self.assertFalse(snap.town_tiers)
        self.assertEqual(snap.points_per_rank,7)
        self.assertTrue(snap.auto_skills and snap.auto_upgrade)
        self.assertTrue(snap.full_map)
        self.assertEqual(list(self.g.shroud_calls.values()), [False])
        self.assertEqual(snap.auto_upgrade_reserve, 12500)
        self.assertEqual(self.g.widgets.wh3pt_home_resource_value.text, '555')
        self.assertEqual((self.g.resource_value, self.g.treasury_balance), (20, 5000))
        self.assertFalse(list(self.g.character_xp.items()))
        self.api.click('tab_内政')
        self.assertEqual(self.g.widgets.wh3pt_cinput_treasury.text, '65432')
        self.api.click('tab_军队')
        self.assertEqual(self.g.widgets.wh3pt_cinput_xp_all.text, '4231')
        self.api.click('tab_战斗')
        self.assertEqual(self.g.widgets.wh3pt_input_attack.text, '55')
        self.assertEqual(self.g.widgets.wh3pt_input_ward.text, '67')
        self.api.click('undo')
        self.drain_income()
        self.assertEqual(self.api.snapshot().features.revive, 4)
        self.assertIsNone(self.api.snapshot().features.attack)
        self.assertFalse(self.api.snapshot().auto_upgrade)
        self.assertFalse(self.api.snapshot().full_map)
        self.assertEqual(list(self.g.shroud_calls.values()), [False, True])
        self.assertEqual(self.g.widgets.wh3pt_input_ward.text, '26')
        self.assertEqual(dict(self.g.registry.items()), saved)

    def test_profile_elite_custom_selection_follows_units_across_cultures(self):
        self.strategic_fixture()
        faction = self.g.cm.get_faction(self.g.cm, 'player')
        own = next(i for i, d in self.api.strategic.units.items() if self.api.regiment_belongs(d, faction))
        cross = next(i for i, d in self.api.strategic.units.items() if '_tmb_' in d.id)
        self.api.native_select(own)
        self.native_flush()
        self.api.native_select(cross)
        self.native_flush()
        self.api.click('open')
        self.api.click('profile_save')
        expected = {self.api.strategic.units[i].native_key for i in (own, cross)}
        self.new_campaign(dict(self.g.registry.items()))
        self.lua.execute("local f=cm:get_faction('player'); function f:subculture() return 'wh_main_sc_dwf_dwarfs' end")
        self.api.click('open')
        self.api.click('profile_load')
        self.native_flush()
        self.assertTrue(self.api.model.native_enabled)
        self.assertEqual({k for k, v in self.g.native_pool.items() if v.count == 20}, expected)
        self.api.click('undo')
        self.native_flush()
        self.assertFalse(self.api.model.native_enabled)
        self.assertFalse(any(v.count for v in self.g.native_pool.values()))

    def test_profile_replacement_reload_and_rejected_game_effect(self):
        self.api.click('open')
        self.api.click('profile_save')
        self.api.apply('order', True, '80')
        self.g.flush()
        self.api.apply('attack', True, '55')
        self.api.click('tab_战斗')
        self.api.click('plus_attack')
        self.api.click('tab_总览')
        self.api.click('profile_save')
        self.assertTrue(self.g.registry.wh3pt_profile_v1.startswith('b:'))
        self.new_campaign(dict(self.g.registry.items()))
        self.api.click('open')
        self.g.ignore_apply = True
        self.api.click('profile_load')
        self.g.flush()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('回读不一致', self.api.model.status)
        self.assertFalse(self.api.model.busy)
        self.api.click('undo')
        self.g.flush()
        self.assertIsNone(self.api.snapshot().features.attack)
        self.g.ignore_apply = False
        self.api.click('profile_load')
        self.g.flush()
        self.api.start()
        self.api.click('tab_战斗')
        self.assertEqual(self.api.snapshot().features.order, 80)
        self.assertEqual(self.api.snapshot().features.attack, 55)
        self.assertEqual(self.g.widgets.wh3pt_input_attack.text, '60')
        self.api.click('apply_attack')
        self.api.start()
        self.assertEqual(self.api.snapshot().features.attack, 60)
        self.assertIsNone(self.g.saved.wh3pt_player_attack_profile_input)

    def test_profile_revert_and_apply_clear_drafts_across_reinitialisation(self):
        click = self.api.click
        click('open')
        self.api.apply('attack', True, '55')
        click('tab_战斗')
        click('plus_attack')
        click('tab_内政')
        click('cmd_auto_upgrade')
        click('cplus_auto_upgrade')
        click('tab_总览')
        click('profile_save')
        for apply in (False, True):
            click('profile_load')
            self.drain_income()
            self.assertEqual(self.g.saved.wh3pt_player_attack_profile_input, '60')
            self.assertEqual(self.g.saved.wh3pt_player_auto_upgrade_profile_input, '1000')
            click('tab_战斗')
            if apply:
                click('plus_attack')
            click('apply_attack' if apply else 'revert_attack')
            click('tab_内政')
            if apply:
                click('cplus_auto_upgrade')
            click('capply_auto_upgrade' if apply else 'crevert_auto_upgrade')
            self.assertIsNone(self.g.saved.wh3pt_player_attack_profile_input)
            self.assertIsNone(self.g.saved.wh3pt_player_auto_upgrade_profile_input)
            self.api.start()
            click('tab_战斗')
            self.assertEqual(self.g.widgets.wh3pt_input_attack.text, '65' if apply else '55')
            click('tab_内政')
            self.assertEqual(self.g.widgets.wh3pt_cinput_auto_upgrade.text, '2000' if apply else '0')
            click('tab_总览')

    def test_profile_income_disable_failure_is_visible_and_retryable(self):
        click = self.api.click
        click('open')
        click('profile_save')
        self.api.apply('income', True, '275')
        self.drain_income()
        self.g.ignore_remove = True
        click('profile_load')
        self.drain_income()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('收入效果未移除', self.api.model.status)
        self.assertEqual(self.api.snapshot().features.income, 275)
        self.assertIsNotNone(self.g.bundles.wh3pt_income)
        self.g.ignore_remove = False
        click('profile_load')
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertIsNone(self.api.snapshot().features.income)
        self.assertIsNone(self.g.bundles.wh3pt_income)

    def test_unreadable_residual_income_does_not_hide_the_clear_button(self):
        self.api.click('open')
        self.api.apply('income', True, '100')
        self.drain_income()
        self.g.ignore_remove = True
        self.api.apply('income', False, None)
        self.g.bundles.wh3pt_income.entries = self.lua.table()
        self.drain_income()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('待核实', self.g.widgets.wh3pt_income_open.text)
        self.g.ignore_remove = False
        self.api.clear()
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertIsNone(self.g.bundles.wh3pt_income)

    def test_undo_income_failure_and_reload_honour_off_preference(self):
        self.api.click('open')
        self.api.apply('income', True, '275')
        self.drain_income()
        self.api.click('profile_save')
        self.api.apply('income', False, None)
        self.drain_income()
        self.api.click('profile_load')
        self.drain_income()
        self.g.ignore_remove = True
        self.api.click('undo')
        self.drain_income()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('收入效果未移除', self.api.model.status)
        self.assertFalse(self.g.saved.wh3pt_player_income_enabled)
        self.assertIsNotNone(self.g.bundles.wh3pt_income)
        self.g.ignore_remove = False
        self.api.start()
        self.drain_income()
        self.assertIsNone(self.g.bundles.wh3pt_income)
        self.assertEqual(self.api.income.read(), (False, None))

    def test_profile_all_elites_follow_new_faction_and_respect_ownership(self):
        self.strategic_fixture()
        self.api.native_toggle(True)
        self.native_flush()
        self.api.click('open')
        self.api.click('profile_save')
        self.new_campaign(dict(self.g.registry.items()))
        self.lua.execute("local f=cm:get_faction('player'); function f:subculture() return 'wh_main_sc_dwf_dwarfs' end")
        faction = self.g.cm.get_faction(self.g.cm, 'player')
        own = [d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d, faction)]
        self.assertGreater(len(own), 1)
        self.g.unowned = own[0].id
        self.lua.execute("function common.get_context_value(kind, id, prop) return id ~= unowned end")
        self.api.click('open')
        self.api.click('profile_load')
        self.native_flush()
        self.assertEqual({k for k, v in self.g.native_pool.items() if v.count == 20},
                         {d.native_key for d in own[1:]})

    def test_profile_invalid_and_failed_writes_preserve_last_good_settings(self):
        self.api.click('open')
        self.api.click('profile_load')
        self.assertIn('未找到配置', self.api.model.status)
        self.api.apply('attack', True, '55')
        self.api.click('profile_save')
        header = self.g.registry.wh3pt_profile_v1
        self.assertTrue(header)
        self.api.click('tab_战斗')
        self.g.widgets.wh3pt_input_attack.SetStateText(self.g.widgets.wh3pt_input_attack, '99999')
        self.api.click('tab_总览')
        self.api.click('profile_save')
        self.assertTrue(self.api.model.status_error)
        self.assertEqual(self.g.registry.wh3pt_profile_v1, header)
        self.api.apply('attack', True, '88')
        self.lua.execute("function core:svr_save_registry_string(k,v) registry[k]=v:sub(1,16) end")
        self.api.click('profile_save')
        self.assertIn('写入失败', self.api.model.status)
        self.api.click('profile_load')
        self.g.flush()
        self.assertEqual(self.api.snapshot().features.attack, 55)
        self.api.apply('attack', True, '42')
        self.g.registry.wh3pt_profile_v1a1 = 'truncated'
        self.api.click('profile_load')
        self.assertTrue(self.api.model.status_error)
        self.assertEqual(self.api.snapshot().features.attack, 42)

    def test_native_pool_toggle_refill_cross_faction_and_disable(self):
        self.strategic_fixture()
        index=next(i for i,d in self.api.strategic.units.items() if '_tmb_' in d.id)
        unit=self.api.strategic.units[index]
        self.api.native_toggle(True); self.native_flush()
        owned=[d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player'))]
        self.assertGreater(len(owned),0)
        self.assertEqual(len(self.g.native_pool),0)  # map has no Lua array entries
        self.assertEqual(len(list(self.g.native_pool.keys())),len(owned))
        self.assertIsNone(self.g.native_pool[unit.native_key])
        self.api.native_select(index); self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count,20)
        self.assertEqual(self.g.army_count,1)
        # Repeated native recruitment events replenish stock, without creating duplicates.
        count=len(list(self.g.native_pool.keys()))
        self.g.native_pool[unit.native_key].count=1
        self.lua.execute("core:trigger_event('UnitTrained', {})")
        self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count,20)
        self.assertEqual(len(list(self.g.native_pool.keys())),count)
        self.assertIsNotNone(self.g.bundles['wh3pt_native_ror'])
        self.api.native_select(index); self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count,0)
        self.api.clear(); self.native_flush(); self.g.flush()
        self.assertTrue(all(p.count==0 and p.max==0 for p in self.g.native_pool.values()))
        self.assertIsNone(self.g.bundles['wh3pt_native_ror'])
        self.assertEqual(self.g.army_count,1)
        self.assertEqual(len(self.g.logs),0)
        self.g.multiplayer=True
        with self.assertRaises(Exception): self.api.native_toggle(True)

    def test_open_window_defers_cross_faction_pool_changes_until_close(self):
        unit_id = 'wh3_dlc24_tze_mon_mutalith_vortex_beast_ror'
        index, unit = next((i, d) for i, d in self.api.strategic.units.items() if d.id == unit_id)
        self.elite_window([])
        self.lua.execute("""
            local add = cm.add_units_to_faction_mercenary_pool
            pool_writes = 0
            function cm:add_units_to_faction_mercenary_pool(...)
                assert(not elite_display:Visible(true), 'pool mutated under open cards')
                pool_writes = pool_writes + 1
                return add(self, ...)
            end
        """)
        self.api.click('strategy_do_' + str(index))
        self.native_flush()
        self.assertIn('关闭', self.api.model.status)
        self.assertEqual(self.g.pool_writes, 0)
        self.api.click('strategy_do_' + str(index))
        self.api.click('strategy_do_' + str(index))
        self.lua.execute("core:trigger_event('UnitTrained', {})")
        self.native_flush()
        self.assertIsNone(self.g.native_pool[unit.native_key])
        self.g.elite_display.SetVisible(self.g.elite_display, False)
        self.native_flush(); self.native_flush()
        self.assertEqual(self.g.pool_writes, 1)
        self.assertEqual(self.g.native_pool[unit.native_key].count, 20)
        self.g.elite_display.SetVisible(self.g.elite_display, True)
        self.api.click('strategy_do_' + str(index))
        self.native_flush()
        self.assertEqual(self.g.pool_writes, 1)
        self.g.elite_display.SetVisible(self.g.elite_display, False)
        self.native_flush(); self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count, 0)
        self.assertEqual(len(self.g.logs), 0)

    def test_elite_reserve_database_and_legacy_missing_row(self):
        def rows(table):
            return decode(table, self.files['db\\' + table + '\\wh3pt_native_ror'])[1]

        pool, = rows('mercenary_pools_tables')
        self.assertEqual((pool['recruitment_source'], pool['ui_recruitment_info']),
                         ('wh3_main_regiments_of_renown_pool', 'renown'))
        members = rows('faction_to_mercenary_set_junctions_tables')
        self.assertIn({'faction':'wh2_dlc16_wef_sisters_of_twilight', 'mercenary_set':pool['key']}, members)
        groups = {r['key']: r for r in rows('mercenary_unit_groups_tables')}
        junctions = rows('mercenary_pool_to_groups_junctions_tables')
        self.assertEqual({r['group'] for r in junctions}, set(groups))
        self.assertEqual(len({r['key'] for r in junctions}), len(groups))
        self.assertTrue(all(r['pool'] == pool['key'] and r['initial_unit_count'] == 0 for r in junctions))
        self.assertTrue(all(r['max_count'] == 0 and r['chance_to_replenish'] == 0 for r in groups.values()))
        self.strategic_fixture()
        index, unit = next((i, d) for i, d in self.api.strategic.units.items()
                           if d.id == 'wh3_dlc24_tze_mon_mutalith_vortex_beast_ror')
        second, other = next((i, d) for i, d in self.api.strategic.units.items() if '_tmb_' in d.id)
        for key in (unit.native_key, other.native_key):
            self.g.missing_groups[key] = True
        self.api.click('strategy_do_' + str(index))
        self.api.click('strategy_do_' + str(second))
        for _ in range(20):
            self.g.flush()
        self.assertCountEqual(self.g.registrations.values(), [unit.native_key, other.native_key])
        for key in (unit.native_key, other.native_key):
            row = self.g.native_pool[key]
            self.assertEqual((row.count, row.max), (20, 20))
        self.assertEqual(self.g.army_count, 1)

    def chieftain_fixture(self):
        self.lua.execute("""
            local f = cm:get_faction('player')
            function f:name() return 'wh3_dlc25_nur_tamurkhan' end
            function cm:get_local_faction_name() return f:name() end
            function cm:get_faction(name) assert(name==f:name() or name=='player'); return f end
            local remove = cm.remove_effect_bundle
            function cm:remove_effect_bundle(key,name)
                assert(name==f:name())
                remove(self,key,'player')
            end
            chief_values, chief_reads = {}, 0
            local original = common.get_context_value
            function common.set_context_value(k, v)
                assert(type(v)=='number')
                chief_values[k]=v
            end
            function common.get_context_value(kind, cqi, expr)
                if expr:find('Chieftains.') == 1 then
                    assert(kind=='CcoCampaignFaction' and cqi==17)
                    chief_reads = chief_reads + 1
                    if shadowed then return nil end
                    local key=assert(expr:match('^Chieftains%.Wh3ptAvailableCount%(DatabaseRecordContext%("CcoMainUnitRecord", "([%w_]+)"%)%)$'))
                    return chief_values['wh3pt_chief_'..key]
                end
                return original(kind,cqi,expr)
            end
            chariot='wh3_dlc25_nur_chieftain_cav_chaos_chariot_mnur'
            table.insert(regiment_group_keys,1,chariot)
            native_pool[chariot]={count=2,max=4}
        """)

    def test_chieftain_bindings_use_numeric_stock_in_hud_and_both_panel_conditions(self):
        rules = self.files[r'ui\cco\dlc25tamurkhan.cco'].decode()
        panel = ET.fromstring(self.files[r'ui\campaign ui\dlc25_tamurkhan_chieftains.twui.xml'])
        expressions = [e.get('context_function_id', '') for e in panel.iter()]
        self.assertEqual(sum('Chieftains.Wh3ptAvailableCount(this)' in s for s in expressions), 2)
        self.assertFalse(any('MercenaryUnitFromMainUnit' in s or 'merc.AvailableUnitCount' in s for s in expressions))
        self.assertIn('CampaignRoot.IsMultiplayer => Chieftains.MercenaryUnitFromMainUnit(unit).AvailableUnitCount', rules)
        self.assertIn('RoundFloat(ScriptObjectContext("wh3pt_chief_" + unit.Key).NumericValue)', rules)
        self.assertEqual(rules.count('Chieftains.MercenaryUnitFromMainUnit('), 1)
        self.assertIn('Chieftains.Wh3ptAvailableCount(unit)', rules)
        self.assertIn('PlayersFaction.ExNumUnitsRecruited(unit) + merc)', rules)
        self.assertIn('ritual.CanPerformRitual && ritual.IsAvailable', rules)

    def test_building_duplicate_ui_patches_cco_and_all_three_building_views(self):
        self.assertNotIn(b'\r\r\n', self.files[r'ui\cco\buildings.cco'])
        rules = self.files[r'ui\cco\buildings.cco'].decode()
        self.assertIn('ExWh3ptMatchesBaseChain(', rules)
        self.assertIn('Wh3ptIsRedundantDuplicate(CcoCampaignSettlement settlement)', rules)
        self.assertIn('.Replace("wh3pt_x_", "").Replace("wh3pt_m_", "")', rules)
        self.assertIn('CampaignRoot.IsMultiplayer == false', rules)
        self.assertIn('DatabaseRecordContext(', rules)
        self.assertIn('.IsRedundantDuplicate(target)', rules)
        expected_counts = {
            r'ui\campaign ui\building_construction_popup.twui.xml': 2,
            r'ui\campaign ui\building_browser.twui.xml': 3,
            r'ui\campaign ui\settlement_building_slot.twui.xml': 1,
        }
        for path, count in expected_counts.items():
            raw = self.files[path]
            ET.fromstring(raw)
            txt = raw.decode('utf-8')
            self.assertEqual(txt.count('Wh3ptIsRedundantDuplicate('), count, path)
            self.assertEqual(txt.replace('Wh3ptIsRedundantDuplicate(', '').count('IsRedundantDuplicate('), 0, path)

    def test_chieftain_full_preseed_and_vanilla_stock_updates_without_elite_toggle(self):
        self.chieftain_fixture()
        units = list(self.api.strategic.units.values())
        self.assertGreater(len(units), 73)
        for u in units:
            self.g.missing_groups[u.native_key] = True
        self.g.first_tick()
        key = 'wh3pt_chief_' + self.g.chariot
        self.assertEqual(self.g.chief_values[key], 2)
        self.assertEqual(len(list(self.g.chief_values.keys())), len(self.api.strategic.chieftain_units))
        for i in range(len(units) + 3):
            self.g.flush()
            if i == 72:
                self.assertEqual(len(self.g.registrations), 73)
                self.lua.execute("native_pool[chariot]={count=3,max=4}; core:trigger_event('RitualCompletedEvent', {})")
                self.assertEqual(self.g.chief_values[key], 3)
        self.assertCountEqual(self.g.registrations.values(), [u.native_key for u in units])
        self.assertEqual(self.g.chief_reads, 1)
        self.assertFalse(self.api.model.native_enabled)
        self.lua.execute("core:trigger_event('RecruitmentItemIssuedByPlayer', {}); native_pool[chariot].count=1")
        self.g.flush()
        self.assertEqual(self.g.chief_values[key], 1)
        self.g.missing_groups[self.g.chariot] = True
        self.g.first_tick()
        self.assertEqual(self.g.chief_values[key], 0)
        self.assertEqual(len(self.g.logs), 0)

    def test_chieftain_conflicting_ui_blocks_both_writers_and_allows_retry(self):
        self.chieftain_fixture()
        i, unit = next((i, u) for i, u in self.api.strategic.units.items() if '_tmb_' in u.id)
        self.g.missing_groups[unit.native_key] = True
        self.g.shadowed = True
        self.g.first_tick()
        self.g.flush()
        self.assertEqual(len(self.g.registrations), 0)
        self.assertTrue(self.api.model.status_error)
        self.api.native_select(i)
        self.g.flush()
        self.assertEqual(len(self.g.registrations), 0)
        self.assertGreaterEqual(self.g.chief_reads, 2)
        self.g.shadowed = False
        self.api.native_sync(True)
        for _ in range(8):
            self.g.flush()
        self.assertEqual(list(self.g.registrations.values()), [unit.native_key])
        self.assertEqual(self.g.native_pool[unit.native_key].count, 20)

    def test_legacy_save_preseeds_empty_slots_on_load_for_instant_future_selection(self):
        self.strategic_fixture()
        cross = [(i, d) for i, d in sorted(self.api.strategic.units.items())
                 if '_tmb_' in d.id or '_tze_' in d.id][:4]
        (i1, u1), (i2, u2), (i3, u3), (_, unowned) = cross
        for _, u in cross:
            self.g.missing_groups[u.native_key] = True
        self.g.unavailable_original = unowned.id
        self.lua.execute("""
            function common.get_context_value(kind, key, property)
                if kind == 'CcoMainUnitRecord' and property == 'IsOwned' then
                    return key ~= unavailable_original
                end
            end
            recruitment_drawer = root:CreateComponent('recruitment_options', 'ui/wh3pt/label')
            function find_uicomponent(_, first, second, third)
                if first == 'main_units_panel' and second == 'recruitment_options' and not third then
                    return recruitment_drawer
                end
            end
        """)
        self.g.first_tick()
        before_status = self.api.model.status
        # While the army recruitment drawer is open, background pre-seeding stays paused.
        for _ in range(4):
            self.g.flush()
        self.assertEqual(len(self.g.registrations), 0)
        self.lua.execute('recruitment_drawer:SetVisible(false)')
        for _ in range(15):
            self.g.flush()
        self.assertCountEqual(self.g.registrations.values(), [u1.native_key, u2.native_key, u3.native_key])
        self.assertTrue(self.g.missing_groups[unowned.native_key])
        self.assertFalse(self.api.model.native_enabled)
        self.assertEqual(self.api.model.status, before_status)
        # Same session before saving: fresh pre-seeded slots still split capacity and stock safely.
        self.api.native_select(i1)
        for _ in range(5):
            self.g.flush()
        self.assertEqual((self.g.native_pool[u1.native_key].count, self.g.native_pool[u1.native_key].max), (20, 20))
        # Simulate saving and reloading this campaign: pre-seeded 0/0 slots are now in the save,
        # no registrations run on load, and clicking multiple cross-faction units opens in one native_flush().
        self.lua.execute('registrations = {}; saved = {}')
        self.g.first_tick()
        self.assertTrue(self.api.model.mod_scanning)
        self.g.flush()  # Read-only campaign discovery, no native registration.
        self.assertFalse(self.api.model.mod_scanning)
        self.assertEqual(len(self.g.queue), 0)
        self.api.native_select(i2)
        self.api.native_select(i3)
        self.native_flush()
        self.assertEqual(len(self.g.registrations), 0)
        for u in (u2, u3):
            self.assertEqual((self.g.native_pool[u.native_key].count, self.g.native_pool[u.native_key].max), (20, 20))
        self.assertEqual(len(self.g.logs), 0)

    def test_legacy_click_renders_queued_state_progress_and_preempts_background_preseed(self):
        self.strategic_fixture()
        cross = [(i, d) for i, d in sorted(self.api.strategic.units.items()) if '_tmb_' in d.id][:4]
        (i1, u1), (i2, u2), (i3, u3), (i4, u4) = cross
        for _, u in cross:
            self.g.missing_groups[u.native_key] = True
        self.g.first_tick()
        def show_unit(u):
            self.api.click('search_open')
            self.g.widgets['wh3pt_search'].SetStateText(self.g.widgets['wh3pt_search'], u.id)
            self.api.click('search_go')

        self.api.click('open')
        self.api.click('tab_精英')
        self.api.click('strategy_filter')
        self.api.click('strategy_do_' + str(i3))
        self.api.click('strategy_do_' + str(i4))
        # Immediate feedback on the click frame before any campaign callback fires:
        self.assertFalse(self.api.model.busy)
        self.assertTrue(self.api.model.native_syncing)
        self.assertEqual(self.g.widgets['wh3pt_status_dot'].state, 'busy_dot')
        show_unit(u3)
        self.assertEqual(self.g.widgets['wh3pt_strategy_do_' + str(i3)].text, '登记中…')
        show_unit(u4)
        self.assertEqual(self.g.widgets['wh3pt_strategy_do_' + str(i4)].text, '登记中…')
        # First registration step announces live countdown and prioritizes u3/u4 ahead of background u2:
        self.g.flush()
        self.assertIn('正在登记精英招募池（剩余', self.api.model.status)
        for _ in range(10):
            if not self.api.model.native_syncing:
                break
            self.g.flush()
        self.assertFalse(self.api.model.native_syncing)
        self.assertEqual(self.g.widgets['wh3pt_status_dot'].state, 'ok_dot')
        show_unit(u3)
        self.assertEqual(self.g.widgets['wh3pt_strategy_do_' + str(i3)].text, '移出招募池')
        show_unit(u4)
        self.assertEqual(self.g.widgets['wh3pt_strategy_do_' + str(i4)].text, '移出招募池')
        self.assertIn('精英招募池已更新', self.api.model.status)
        for u in (u3, u4):
            self.assertEqual((self.g.native_pool[u.native_key].count, self.g.native_pool[u.native_key].max), (20, 20))
        # Background pre-seeding then resumes quietly for the remaining unselected units (u1, u2):
        for _ in range(12):
            self.g.flush()
        self.assertCountEqual(self.g.registrations.values(), [u1.native_key, u2.native_key, u3.native_key, u4.native_key])
        self.assertEqual(len(self.g.logs), 0)

    def test_preseed_continues_when_game_returns_false_for_missing_drawer(self):
        self.strategic_fixture()
        unit = self.api.strategic.units[1]
        self.g.missing_groups[unit.native_key] = True
        self.lua.execute("function find_uicomponent() return false end")
        self.g.first_tick()
        for _ in range(5):
            self.g.flush()
        self.assertEqual(list(self.g.registrations.values()), [unit.native_key])
        self.assertFalse(self.g.missing_groups[unit.native_key])
        self.assertEqual(len(self.g.queue), 0)

    def test_background_registration_checks_ownership_linearly(self):
        self.strategic_fixture()
        units = [d for _, d in sorted(self.api.strategic.units.items())]
        existing, unowned = units[:2]
        for d in units[1:]:
            self.g.missing_groups[d.native_key] = True
        self.g.unavailable_original = unowned.id
        self.lua.execute("""
            ownership_checks = {}
            function common.get_context_value(kind, key, prop)
                assert(kind == 'CcoMainUnitRecord' and prop == 'IsOwned')
                ownership_checks[key] = (ownership_checks[key] or 0) + 1
                return key ~= unavailable_original
            end
        """)
        self.g.first_tick()
        for _ in range(2 * len(units) + 5):
            self.g.flush()
        self.assertCountEqual(self.g.registrations.values(), [d.native_key for d in units[2:]])
        self.assertIsNone(self.g.ownership_checks[existing.id])
        self.assertEqual(self.g.ownership_checks[unowned.id], 1)
        # At most one extra lookup to recheck the first candidate after a UI pause.
        self.assertLessEqual(sum(self.g.ownership_checks.values()), len(units))
        self.assertEqual(len(self.g.queue), 0)

    def test_batch_progress_counts_all_selected_slots_until_stock_is_filled(self):
        self.strategic_fixture()
        foreign = [(i, d) for i, d in sorted(self.api.strategic.units.items()) if '_tmb_' in d.id]
        batch, (ready_index, ready) = foreign[:3], foreign[3]
        for _, d in batch:
            self.g.missing_groups[d.native_key] = True
        self.g.first_tick()
        for _ in range(12):
            self.g.flush()
        self.api.native_select(ready_index)
        self.native_flush()
        self.assertEqual(self.g.native_pool[ready.native_key].count, 20)
        for i, _ in batch:
            self.api.click('strategy_do_' + str(i))
        self.g.flush()
        for _, d in batch:
            row = self.g.native_pool[d.native_key]
            self.assertEqual((row.count, row.max), (0, 20))
        self.assertIn('剩余 3 项', self.api.model.status)
        self.api.click('strategy_do_' + str(batch[-1][0]))
        for _ in range(6):
            self.g.flush()
        self.assertEqual([self.g.native_pool[d.native_key].count for _, d in batch], [20, 20, 0])
        self.assertFalse(self.api.model.native_syncing)

    def test_legacy_registration_rejection_stops_and_can_retry(self):
        self.strategic_fixture()
        index, unit = next((i,d) for i,d in self.api.strategic.units.items() if '_tmb_' in d.id)
        self.g.missing_groups[unit.native_key] = True
        self.g.reject_registration = True
        self.api.native_select(index)
        for _ in range(25):
            self.g.flush()
        self.assertEqual(list(self.g.registrations.values()), [unit.native_key])
        self.assertTrue(any('游戏未登记' in line for line in self.g.logs.values()))
        self.assertIsNone(self.g.native_pool[unit.native_key])
        self.g.reject_registration = False
        self.api.native_sync(True)
        for _ in range(12):
            self.g.flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count, 20)

    def test_owned_original_required_even_for_saved_ror_selection(self):
        self.strategic_fixture()
        index, unit = next((i, d) for i, d in self.api.strategic.units.items() if '_tmb_' in d.id)
        self.api.native_select(index); self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count, 20)
        self.g.unavailable_original = unit.id
        self.lua.execute("""function common.get_context_value(kind, key, property)
            assert(kind == 'CcoMainUnitRecord' and property == 'IsOwned')
            return key ~= unavailable_original
        end""")
        self.lua.execute("core:trigger_event('UnitTrained', {})")
        self.native_flush()
        self.assertEqual(self.g.native_pool[unit.native_key].count, 0)
        with self.assertRaisesRegex(Exception, '游戏未确认拥有'):
            self.api.native_select(index)
        self.lua.execute('common.get_context_value = nil')
        with self.assertRaisesRegex(Exception, '游戏未确认拥有'):
            self.api.native_select(index)

    def test_native_select_leaves_a_step_trail_for_engine_crashes(self):
        self.strategic_fixture()
        index=next(i for i,d in self.api.strategic.units.items() if '_tmb_' in d.id)
        unit=self.api.strategic.units[index]
        self.api.native_select(index); self.native_flush()
        steps=[line.split('\t')[2] for line in self.g.written_files['wh3pt_elite.log'].splitlines()]
        self.assertEqual(steps[:2],['click','schedule'])
        for step in ('sync: read pool','sync: pool add','sync: pool add done','sync: done','verify: done','arrange: find display','render: done'):
            self.assertIn(step,steps)
        self.assertLess(steps.index('sync: pool add'),steps.index('sync: done'))
        self.assertIn(unit.native_key,self.g.written_files['wh3pt_elite.log'])

    def test_ror_cap_requires_real_bundle_definition_and_effect_readback(self):
        self.strategic_fixture()
        self.assertTrue(self.g.known_bundle_keys['wh3pt_native_ror'])
        self.api.native_toggle(True);self.native_flush()
        effects=self.g.bundles['wh3pt_native_ror'].entries
        self.assertTrue(any(e.key()=='wh3_main_effect_recruitment_cap_ror_units' and e.value()>=9999 for e in effects.values()))
        self.g.known_bundle_keys['wh3pt_native_ror']=None
        self.api.native_sync(False);self.native_flush()
        self.assertTrue(any('缺少精英上限效果定义' in line for line in self.g.logs.values()))
        self.assertFalse(any("set_duration" in line for line in self.g.logs.values()))

    def test_shared_land_unit_elites_are_in_catalogue(self):
        ids={d.id for d in self.api.strategic.units.values()}
        self.assertIn('wh2_dlc17_kho_mon_ghorgon_ror_0',ids)
        self.assertIn('wh3_dlc27_bst_mon_chimera_ror',ids)
        self.assertIn('wh3_dlc29_bst_mon_giant_spined_chaos_beast_ror',ids)

    def test_duplicate_native_cards_collapsed_and_restored(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        self.g.test_original=unit.id;self.g.test_unlocked=unit.native_key
        self.lua.execute("""
            local holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            original_card=holder:CreateComponent(test_original,'ui/wh3pt/label')
            unrelated_card=holder:CreateComponent('unrelated_unit','ui/wh3pt/label')
            function find_uicomponent(...) return holder end
        """)
        self.api.native_toggle(True);self.native_flush()
        self.assertTrue(self.g.original_card.visible)  # no counterpart yet
        self.lua.execute("unlocked_card=original_card.parent:CreateComponent(test_unlocked,'ui/wh3pt/label')")
        self.api.native_filter()
        self.assertFalse(self.g.original_card.visible)
        self.assertTrue(self.g.unlocked_card.visible)
        self.assertTrue(self.g.unrelated_card.visible)
        self.api.native_filter()
        self.assertEqual(self.g.unlocked_card.ChildCount(self.g.unlocked_card),0)  # nothing written on the card
        self.api.native_toggle(False);self.native_flush()
        self.assertTrue(self.g.original_card.visible)

    def test_native_dedup_uses_record_context_outside_scroll_clip(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        self.g.test_original=unit.id;self.g.test_unlocked=unit.native_key
        self.lua.execute("""
            local holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            local list=holder:CreateComponent('list_box','ui/wh3pt/label')
            original_card=list:CreateComponent('generated_original_entry','ui/wh3pt/label')
            unlocked_card=list:CreateComponent('generated_unlocked_entry','ui/wh3pt/label')
            local original_icon=original_card:CreateComponent('unit_icon','ui/wh3pt/label')
            local unlocked_icon=unlocked_card:CreateComponent('unit_icon','ui/wh3pt/label')
            local function record(key) return {Call=function(_,field) assert(field=='Key');return key end} end
            function original_icon:GetContextObject(kind) assert(kind=='CcoMainUnitRecord');return record(test_original) end
            function unlocked_icon:GetContextObject(kind) assert(kind=='CcoMainUnitRecord');return record(test_unlocked) end
            function unlocked_card:Visible(check_clip) return not check_clip end
            function find_uicomponent(...) return holder end
        """)
        self.api.native_toggle(True);self.native_flush()
        self.assertFalse(self.g.original_card.visible)
        self.assertTrue(self.g.unlocked_card.visible)
        self.api.native_toggle(False);self.native_flush()
        self.assertTrue(self.g.original_card.visible)

    def elite_window(self, keys):
        """The native window: one horizontal list inside the pool list, cards by unit key."""
        self.strategic_fixture()
        self.g.test_keys=self.lua.table_from(keys)
        self.lua.execute("""
            elite_display=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            elite_pool=elite_display:CreateComponent('mercenary_recruitment_pool_list','ui/wh3pt/label')
            elite_view=elite_pool:CreateComponent('listview','ui/wh3pt/label')
            elite_view:MoveTo(400,300);elite_view:Resize(663,216)
            elite_box=elite_view:CreateComponent('list_box','ui/wh3pt/label')
            elite_cards={}
            for i,key in ipairs(test_keys) do elite_cards[key]=elite_box:CreateComponent(key,'ui/wh3pt/label') end
            function find_uicomponent(...) return elite_display end
        """)

    def elite_units(self):
        """One native key per category, in the game's category order."""
        chosen={}
        for unit in self.api.strategic.units.values():
            chosen.setdefault(unit.category,unit)
        return sorted(chosen.values(),key=lambda unit:unit.category_order)

    def test_elite_tabs_follow_game_categories_and_filter_the_cards(self):
        units=self.elite_units()
        self.elite_window([u.native_key for u in units]+['some_mod_regiment'])
        self.lua.execute("""
            function elite_cards.some_mod_regiment:GetContextObject(kind)
                assert(kind=='CcoMainUnitRecord')
                return {Call=function(_,field) assert(field=='Key');return 'some_mod_regiment' end}
            end
        """)
        self.api.native_toggle(True);self.native_flush()
        widgets=self.g.widgets
        self.assertEqual(self.api.elite_tabs().selected(),'all')
        self.assertEqual(widgets.wh3pt_elite_tab_all.text,'全部')
        self.assertEqual(widgets.wh3pt_elite_tab_all.state,'selected')
        self.assertEqual(widgets.wh3pt_elite_tab_infantry.text,'步兵')
        self.assertEqual(widgets.wh3pt_elite_tab_infantry.state,'active')
        self.assertIn('步兵',widgets.wh3pt_elite_tab_infantry.tooltip)
        tabs=[w for w in widgets.values() if str(w.id).startswith('wh3pt_elite_tab_') and not w.dead]
        self.assertEqual(sorted(t.id for t in tabs),sorted(['wh3pt_elite_tab_all','wh3pt_elite_tab_other']+['wh3pt_elite_tab_'+u.category for u in units]))
        order=sorted(tabs,key=lambda t:t.x)
        self.assertEqual([t.id for t in order[1:len(units)+1]],['wh3pt_elite_tab_'+u.category for u in units])
        self.api.click('elite_tab_'+units[0].category)
        cards=self.g.elite_cards
        self.assertTrue(cards[units[0].native_key].visible)
        for unit in units[1:]:
            self.assertFalse(cards[unit.native_key].visible,unit.category)
        self.assertFalse(cards['some_mod_regiment'].visible)
        self.assertEqual(widgets['wh3pt_elite_tab_'+units[0].category].state,'selected')
        layouts=self.g.elite_box.layouts
        self.api.click('elite_tab_all')
        self.assertTrue(all(c.visible for c in cards.values()))
        self.assertGreater(self.g.elite_box.layouts,layouts)
        self.api.click('elite_tab_other')
        self.assertTrue(cards['some_mod_regiment'].visible)
        self.assertFalse(cards[units[0].native_key].visible)

    def test_elite_tabs_sit_between_title_and_list_and_fit_the_window(self):
        units=self.elite_units()
        self.elite_window([u.native_key for u in units])
        self.api.native_toggle(True);self.native_flush()
        view=self.g.elite_view
        tabs=[w for w in self.g.widgets.values() if str(w.id).startswith('wh3pt_elite_tab_') and not w.dead]
        self.assertEqual(len(tabs),len(units)+1)
        for tab in tabs:
            self.assertGreaterEqual(tab.x,view.x)
            self.assertLessEqual(tab.x+tab.w,view.x+view.w)
            self.assertLessEqual(tab.y+tab.h,view.y)
            self.assertEqual(tab.priority,200)
            self.assertLessEqual(tab.TextDimensions(tab)[0],tab.w,tab.text)

    def test_elite_tabs_reapply_after_the_game_rebuilds_the_cards(self):
        units=self.elite_units()
        self.elite_window([u.native_key for u in units])
        self.api.native_toggle(True);self.native_flush()
        self.api.click('elite_tab_'+units[0].category)
        self.g.test_rebuilt=units[1].native_key
        self.lua.execute("""
            elite_box:Destroy()
            elite_box=elite_view:CreateComponent('list_box','ui/wh3pt/label')
            for _,key in ipairs(test_keys) do elite_cards[key]=elite_box:CreateComponent(key,'ui/wh3pt/label') end
        """)
        self.lua.execute("core:trigger_event('UnitTrained', {})");self.native_flush()
        self.assertFalse(self.g.elite_cards[units[1].native_key].visible)
        self.assertTrue(self.g.elite_cards[units[0].native_key].visible)

    def test_elite_tabs_leave_cards_the_game_hid_and_drop_an_emptied_tab(self):
        units=self.elite_units()
        self.elite_window([u.native_key for u in units])
        cards=self.g.elite_cards
        hidden=cards[units[1].native_key]
        hidden.SetVisible(hidden,False)
        self.api.native_toggle(True);self.native_flush()
        self.assertIsNone(self.g.widgets['wh3pt_elite_tab_'+units[1].category])
        self.api.click('elite_tab_'+units[0].category)
        self.api.click('elite_tab_all')
        self.assertFalse(hidden.visible)
        self.api.click('elite_tab_'+units[0].category)
        gone=cards[units[0].native_key]
        gone.SetVisible(gone,False)
        self.api.native_filter()
        self.assertEqual(self.api.elite_tabs().selected(),'all')
        self.assertTrue(cards[units[2].native_key].visible)

    def test_elite_tabs_do_not_undo_duplicate_hiding(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        other=next(d for d in self.api.strategic.units.values() if d.category!=unit.category)
        self.elite_window([unit.id,unit.native_key,other.native_key])
        self.api.native_toggle(True);self.native_flush()
        cards=self.g.elite_cards
        self.assertFalse(cards[unit.id].visible)
        self.api.click('elite_tab_'+other.category)
        self.assertFalse(cards[unit.native_key].visible)
        self.api.click('elite_tab_all')
        self.assertTrue(cards[unit.native_key].visible)
        self.assertFalse(cards[unit.id].visible)

    def test_elite_tabs_stay_out_of_windows_with_nothing_to_sort(self):
        units=self.elite_units()
        self.elite_window([units[0].native_key,'raise_dead_a','raise_dead_b'])
        self.api.native_toggle(True);self.native_flush()
        self.assertIsNone(self.g.widgets.wh3pt_elite_tabs)
        self.assertTrue(all(c.visible for c in self.g.elite_cards.values()))

    def test_elite_tabs_removed_and_cards_restored_when_unlock_is_turned_off(self):
        units=self.elite_units()
        self.elite_window([u.native_key for u in units])
        self.api.native_toggle(True);self.native_flush()
        self.api.click('elite_tab_'+units[0].category)
        self.api.native_toggle(False);self.native_flush()
        self.assertTrue(all(c.visible for c in self.g.elite_cards.values()))
        self.assertTrue(self.g.widgets.wh3pt_elite_tabs.dead)
        self.assertEqual(self.api.elite_tabs().selected(),'all')

    def test_cross_faction_sisters_addition_does_not_read_invalidated_pool_objects(self):
        self.strategic_fixture()
        self.api.native_toggle(True);self.native_flush()
        index=next(i for i,d in self.api.strategic.units.items() if 'everqueens_court_guards' in d.id)
        self.api.native_select(index);self.native_flush()
        self.assertEqual(self.g.native_pool[self.api.strategic.units[index].native_key].count,20)
        self.assertFalse(any('stale native pool interface' in s for s in self.g.logs.values()))
        self.api.native_toggle(False);self.native_flush()
        self.assertTrue(all(p.count==0 for p in self.g.native_pool.values()))

    def test_native_duplicate_restored_when_replacement_disappears(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        self.g.test_original=unit.id;self.g.test_unlocked=unit.native_key
        self.lua.execute("""
            local holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            original_card=holder:CreateComponent(test_original,'ui/wh3pt/label')
            unlocked_card=holder:CreateComponent(test_unlocked,'ui/wh3pt/label')
            unlocked_card:SetVisible(false)
            function find_uicomponent(...) return holder end
        """)
        self.api.native_toggle(True);self.native_flush()
        self.assertTrue(self.g.original_card.visible)  # invisible replacement is insufficient
        self.g.unlocked_card.SetVisible(self.g.unlocked_card,True)
        self.api.native_filter()
        self.assertFalse(self.g.original_card.visible)
        self.g.unlocked_card.SetVisible(self.g.unlocked_card,False)
        self.api.native_filter()
        self.assertTrue(self.g.original_card.visible)
        self.g.unlocked_card.SetVisible(self.g.unlocked_card,True)
        self.api.native_filter()
        self.assertFalse(self.g.original_card.visible)
        self.lua.execute("unlocked_card.id='removed_record'")
        self.api.native_filter()
        self.assertTrue(self.g.original_card.visible)

    def test_native_dedup_does_not_restore_cards_hidden_by_game(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        self.g.test_original=unit.id;self.g.test_unlocked=unit.native_key
        self.lua.execute("""
            local holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            original_card=holder:CreateComponent(test_original,'ui/wh3pt/label')
            original_card:SetVisible(false)
            holder:CreateComponent(test_unlocked,'ui/wh3pt/label')
            function find_uicomponent(...) return holder end
        """)
        self.api.native_toggle(True);self.native_flush()
        self.api.native_toggle(False);self.native_flush()
        self.assertFalse(self.g.original_card.visible)

    def test_native_card_rebuild_does_not_touch_old_ui_handles(self):
        self.strategic_fixture()
        unit=next(d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.cm.get_faction(self.g.cm,'player')))
        self.g.test_original=unit.id;self.g.test_unlocked=unit.native_key
        self.lua.execute("""
            holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            original_card=holder:CreateComponent(test_original,'ui/wh3pt/label')
            holder:CreateComponent(test_unlocked,'ui/wh3pt/label')
            function find_uicomponent(...) return holder end
        """)
        self.api.native_toggle(True);self.native_flush()
        self.lua.execute("""
            function original_card:SetVisible(v) stale_touched=true;error('destroyed UI handle') end
            holder=root:CreateComponent('mercenary_display','ui/wh3pt/label')
            fresh_original=holder:CreateComponent(test_original,'ui/wh3pt/label')
            holder:CreateComponent(test_unlocked,'ui/wh3pt/label')
        """)
        self.api.native_filter()
        self.assertFalse(self.g.stale_touched)
        self.assertFalse(self.g.fresh_original.visible)
        self.api.native_toggle(False);self.native_flush()
        self.assertTrue(self.g.fresh_original.visible)
        self.assertFalse(self.g.stale_touched)

    def test_all_native_mortarch_reward_regiments_have_unrestricted_counterparts(self):
        # Read the game's actual lock list instead of maintaining a shorter,
        # hand-picked unit list which could silently omit conditional rewards.
        native=read_pack(Path(GAME)/'data/data_script.pack',lambda n:n.endswith('wh3_dlc29_nagash_rors.lua'))
        self.assertEqual(len(native),1)
        self.lua.execute(next(iter(native.values())).decode('utf-8-sig'))
        config=self.g.nagash_rors
        self.assertEqual(len(list(config.rituals.keys())),3)
        expected={'wh2_dlc09_tmb_followers_of_nagash':8,
                  'wh_main_vmp_vampire_counts':9,'wh2_dlc11_cst_vampire_coast':9}
        catalog={d.id:d for d in self.api.strategic.units.values()}
        main={r['unit']:r for n,d in self.files.items() if n.startswith('db\\main_units_tables\\') for r in decode('main_units_tables',d)[1]}
        ranks={r['unit']:r for n,d in self.files.items() if n.startswith('db\\campaign_mercenary_unit_character_level_restrictions_tables\\') for r in decode('campaign_mercenary_unit_character_level_restrictions_tables',d)[1]}
        self.strategic_fixture()
        self.lua.execute("""
            test_nag_faction=cm:get_faction('player')
            function test_nag_faction:name() return 'wh3_dlc29_nag_host_of_nagash' end
            function test_nag_faction:subculture() return 'wh3_dlc29_sc_nag_undead_legions' end
        """)
        self.api.native_toggle(True);self.native_flush()
        all_keys=[]
        for group,units in config.unit_locks.items():
            self.assertEqual(len(units),expected[group])
            for key in units.values():
                all_keys.append(key)
                definition=catalog[key]
                self.assertTrue(self.api.regiment_belongs(definition,self.g.test_nag_faction),key)
                row=main[definition.native_key]
                self.assertEqual(row['campaign_cap'],-1,key)
                self.assertIsNone(row['additional_building_requirement'],key)
                self.assertIsNone(row['resource_requirement'],key)
                self.assertEqual(ranks[definition.native_key]['character_level'],0,key)
                self.assertEqual(self.g.native_pool[definition.native_key].count,20,key)
        self.assertEqual(len(set(all_keys)),26)
        self.assertIn('wh3_dlc29_tmb_mon_khemric_titan_ror',all_keys)

    def test_native_pool_readback_failure_and_saved_reload(self):
        self.strategic_fixture(); self.g.reject_pool=True
        self.api.native_toggle(True); self.native_flush()
        self.assertTrue(any('招募池回读不一致' in line for line in self.g.logs.values()))
        self.g.reject_pool=False
        self.api.native_toggle(True); self.native_flush()
        index=next(i for i,d in self.api.strategic.units.items() if '_tmb_' in d.id)
        self.api.native_select(index); self.native_flush()
        key=self.api.strategic.units[index].native_key
        self.g.native_pool[key].count=0
        self.g.first_tick(); self.native_flush()
        self.assertEqual(self.g.native_pool[key].count,20)

    def faction_of(self,name,subculture):
        return self.lua.eval("function(n,s) return {name=function() return n end,subculture=function() return s end} end")(name,subculture)

    def regiment(self,key):
        return next(d for d in self.api.strategic.units.values() if d.id==key)

    def test_a_pool_one_faction_holds_is_that_factions_own(self):
        elves='wh2_main_sc_hef_high_elves'
        for dragon in ('sun','moon','star','forest','black'):
            unit=self.regiment('wh2_dlc15_hef_mon_'+dragon+'_dragon_imrik')
            self.assertTrue(self.api.regiment_belongs(unit,self.faction_of('wh2_dlc15_hef_imrik',elves)))
            self.assertFalse(self.api.regiment_belongs(unit,self.faction_of('wh2_main_hef_avelorn',elves)))

    def test_shared_pools_still_go_by_subculture(self):
        lions=self.regiment('wh2_dlc15_hef_mon_war_lions_of_chrace_ror_0')
        for name in ('wh2_dlc15_hef_imrik','wh2_main_hef_avelorn'):
            self.assertTrue(self.api.regiment_belongs(lions,self.faction_of(name,'wh2_main_sc_hef_high_elves')))

    def test_a_boss_named_like_a_regiment_is_nobodys_by_default(self):
        imrik=self.faction_of('wh2_dlc15_hef_imrik','wh2_main_sc_hef_high_elves')
        norsca=self.faction_of('wh_dlc08_nor_norsca','wh_dlc08_sc_nor_norsca')
        for dragon in ('sun','moon','star','forest','black'):
            self.assertFalse(self.api.regiment_belongs(self.regiment('wh2_dlc15_hef_mon_'+dragon+'_dragon_imrik_boss'),imrik))
        self.assertFalse(self.api.regiment_belongs(self.regiment('wh_dlc08_nor_mon_war_mammoth_boss'),norsca))
        self.assertTrue(self.api.regiment_belongs(self.regiment('wh_dlc08_nor_mon_war_mammoth_ror_1'),norsca))

    def test_a_boss_with_a_name_of_its_own_stays_with_its_faction(self):
        self.assertTrue(self.api.regiment_belongs(self.regiment('wh_dlc08_grn_mon_giant_boss'),
                                                  self.faction_of('wh_main_grn_greenskins','wh_main_sc_grn_greenskins')))

    def test_nobody_is_offered_one_name_twice(self):
        from strategic_data import strategic_catalog
        units=strategic_catalog(GAME)['units']
        names={u['id']:u['label'] for u in units}
        self.assertEqual(len(names),len(set(names.values())))
        offered={}
        for unit in units:
            for rule in unit['eligibility']:
                offered.setdefault((rule.get('faction'),rule.get('subculture')),set()).add(unit['id'])
        for rule,ids in offered.items():
            labels=[names[i] for i in ids]
            self.assertEqual(len(labels),len(set(labels)),rule)

    def test_own_faction_regiment_cards_can_be_toggled_individually(self):
        self.strategic_fixture()
        f=self.g.cm.get_faction(self.g.cm,'player')
        owned=[(i,d) for i,d in self.api.strategic.units.items() if self.api.regiment_belongs(d,f)]
        self.assertGreaterEqual(len(owned),2)
        first_idx,first_def=owned[0]
        second_idx,second_def=owned[1]
        # Starting from master OFF: clicking one own-faction card unlocks ONLY that card.
        self.api.native_select(first_idx); self.native_flush()
        self.assertTrue(self.api.model.native_enabled)
        self.assertEqual(self.g.native_pool[first_def.native_key].count,20)
        self.assertIsNone(self.g.native_pool[second_def.native_key])
        # Master ON resets exclusions and unlocks all own-faction cards.
        self.api.native_toggle(True); self.native_flush()
        self.assertEqual(self.g.native_pool[first_def.native_key].count,20)
        self.assertEqual(self.g.native_pool[second_def.native_key].count,20)
        # Clicking one own-faction card while master ON excludes ONLY that card.
        self.api.native_select(first_idx); self.native_flush()
        self.assertEqual(self.g.native_pool[first_def.native_key].count,0)
        self.assertEqual(self.g.native_pool[second_def.native_key].count,20)
        # Clicking it again puts it back into the pool.
        self.api.native_select(first_idx); self.native_flush()
        self.assertEqual(self.g.native_pool[first_def.native_key].count,20)

    def test_dragons_and_bosses_can_still_be_added_by_hand(self):
        self.strategic_fixture()
        self.api.native_toggle(True); self.native_flush()
        for key in ('wh2_dlc15_hef_mon_sun_dragon_imrik','wh2_dlc15_hef_mon_sun_dragon_imrik_boss'):
            index=next(i for i,d in self.api.strategic.units.items() if d.id==key)
            native=self.api.strategic.units[index].native_key
            self.assertIsNone(self.g.native_pool[native])
            self.api.native_select(index); self.native_flush()
            self.assertEqual(self.g.native_pool[native].count,20)

    def test_what_an_older_version_left_in_the_pool_goes(self):
        self.strategic_fixture()
        key=self.regiment('wh2_dlc15_hef_mon_sun_dragon_imrik_boss').native_key
        self.g.native_pool[key]=self.lua.table(count=20,max=20)
        self.api.native_toggle(True); self.native_flush()
        self.assertEqual((self.g.native_pool[key].count,self.g.native_pool[key].max),(0,0))

    def test_every_dragon_keeps_its_record_for_saves_that_recruited_one(self):
        main={r['unit'] for r in decode('main_units_tables',self.files['db\\main_units_tables\\wh3pt_native_ror'])[1]}
        for dragon in ('sun','moon','star','forest','black'):
            for version in ('','_boss'):
                self.assertIn('wh3pt_ror_wh2_dlc15_hef_mon_'+dragon+'_dragon_imrik'+version,main)
        self.assertIn('wh3pt_ror_wh_dlc08_nor_mon_war_mammoth_boss',main)

    def test_native_recruitment_foreign_key_validation_rejects_missing_land_unit(self):
        from strategic_data import validate_native_recruitment_files
        from database import encode
        files={n:d for n,d in self.files.items() if n.endswith('wh3pt_native_ror')}
        validate_native_recruitment_files(GAME,files)
        native_variants=next(iter(read_pack(Path(GAME)/'data/db.pack',lambda n:n.startswith('db\\unit_variants_tables\\')).values()))
        version,rows=decode('unit_variants_tables',native_variants)
        broken=dict(rows[0],unit=self.api.strategic.units[1].native_key)
        files['db\\unit_variants_tables\\bad_link']=encode('unit_variants_tables',version,[broken])
        with self.assertRaisesRegex(ValueError,'unit_variants_tables.unit: missing'):
            validate_native_recruitment_files(GAME,files)
        del files['db\\unit_variants_tables\\bad_link']
        path='db\\main_units_tables\\wh3pt_native_ror'
        version,rows=decode('main_units_tables',files[path])
        rows[0]['land_unit']='missing_land_unit'
        files[path]=encode('main_units_tables',version,rows)
        with self.assertRaisesRegex(ValueError,'main_units_tables.land_unit: missing'):
            validate_native_recruitment_files(GAME,files)

    def test_home_resources_stay_with_gold_at_supported_scales(self):
        self.strategic_fixture()
        for width,height in RESOLUTIONS:
            for scale in TEXT_SCALES:
                self.g.screen_width,self.g.screen_height,self.g.engine_text_scale=width,height,scale
                self.g.first_tick();self.api.click('open');self.api.click('tab_总览')
                panel=self.g.widgets['wh3pt_panel'];gold=self.g.widgets['wh3pt_gold_val']
                resource=self.g.widgets['wh3pt_home_resource_card']
                self.assertGreaterEqual(resource.y,gold.y+gold.h)
                self.assertLessEqual(resource.y+resource.h,panel.y+panel.h)
                value=self.g.widgets['wh3pt_home_resource_value']
                value.SetStateText(value,'123')
                index=next(i for i,d in self.api.strategic.resources.items() if d.id=='wh3_main_ksl_devotion')
                self.api.click('resource_do_'+str(index));self.g.flush()
                self.assertEqual(self.g.resource_value,123)

    def test_hunt_boss_cards_preserve_models_and_cover_every_regiment(self):
        from strategic_data import native_image_paths, _repair_boss_cards
        table = 'unit_variants_tables'
        rows = [r for raw in read_pack(Path(GAME)/'data/db.pack',
                lambda n:n.startswith('db\\'+table+'\\')).values() for r in decode(table,raw)[1]]
        original = {r['unit']:r for r in rows if not r['faction']}
        images = native_image_paths(GAME)
        expected = {
            'wh_dlc08_nor_mon_frost_wyrm_boss': 'wh_dlc08_nor_frost_wyrm',
            'wh_dlc08_grn_mon_giant_boss': 'wh_main_grn_giant',
            'wh_dlc08_vmp_mon_terrorgheist_boss': 'wh_main_vmp_terrorgheist',
            'wh_dlc08_wef_forest_dragon_boss': 'wh_dlc05_wef_forest_dragon',
        }
        fixed = decode(table,self.files[r'db\unit_variants_tables\!wh3pt_boss_cards'])[1]
        self.assertEqual(len(fixed),len(expected))
        self.assertEqual({r['unit']:r for r in fixed},
                         {k:dict(original[k],unit_card=card) for k,card in expected.items()})
        self.assertFalse(_repair_boss_cards(rows,set()))
        restored = images | {'ui/units/icons/'+original[k]['unit_card']+'.png' for k in expected}
        self.assertFalse(_repair_boss_cards(rows,restored))
        effective = original | {r['unit']:r for r in fixed}
        main = decode('main_units_tables',self.files[r'db\main_units_tables\wh3pt_native_ror'])[1]
        icons = {u.id:u.icon for _,u in self.api.strategic.units.items()}
        self.assertEqual(len(main),269)
        for unit in main:
            land = unit['land_unit']
            icon = 'ui/units/icons/'+effective[land]['unit_card']+'.png'
            self.assertIn(icon,images)
            self.assertEqual(icons[unit['unit'].removeprefix('wh3pt_ror_')],icon)

    def test_native_records_keep_unit_art_stats_dlc_and_do_not_override_vanilla(self):
        table=lambda t:decode(t,self.files['db\\'+t+'\\wh3pt_native_ror'])[1]
        main=table('main_units_tables')
        self.assertNotIn('db\\unit_variants_tables\\wh3pt_native_ror',self.files)
        self.assertEqual(len(main),len(self.api.strategic.units))
        self.assertGreater(len(main),250)
        self.assertTrue(all(r['unit'].startswith('wh3pt_ror_') and r['campaign_cap']==-1 for r in main))
        self.assertTrue(all(r['character_level']==0 for r in table('campaign_mercenary_unit_character_level_restrictions_tables')))
        original={r['unit']:r for d in read_pack(Path(GAME)/'data/db.pack',lambda n:n.startswith('db\\main_units_tables\\')).values() for r in decode('main_units_tables',d)[1]}
        for r in main:
            source=original[r['unit'].removeprefix('wh3pt_ror_')]
            for field in ['land_unit','special_edition_mask','recruitment_cost','upkeep_cost','is_renown']:
                self.assertEqual(r[field],source[field])
        script=self.files['script\\campaign\\mod\\wh3pt_panel.lua'].decode('utf-8')
        self.assertNotIn('grant_unit_to_character',script)

    def test_strategic_pages_stay_bounded_and_filter_owned_resources(self):
        self.strategic_fixture()
        self.api.click('open'); self.api.click('tab_总览')
        self.assertIn('虔信',self.g.widgets['wh3pt_home_resource_name'].text)
        self.assertIsNone(self.g.widgets['wh3pt_tab_资源'])
        self.assertGreater(self.g.widgets['wh3pt_home_resource_card'].y,self.g.widgets['wh3pt_gold_val'].y)
        self.api.click('tab_精英'); self.api.click('strategy_filter')
        total_units = len(self.api.strategic.units)
        self.assertIn(str(total_units)+' 项',self.g.widgets['wh3pt_strategy_pages'].text)
        cards=[w for w in self.live() if w.id.startswith('wh3pt_strategy_do_')]
        self.assertEqual(len(cards),min(50,total_units))
        self.assertTrue(all(self.in_list(w) for w in cards))
        if total_units > 50:
            self.assertIsNotNone(self.g.widgets['wh3pt_strategy_next'])
            self.api.click('strategy_next')
            self.assertIn('2 / ', self.g.widgets['wh3pt_strategy_page_info'].text)
        panel=self.g.widgets['wh3pt_panel']
        for w in self.live():
            if w.id.startswith('wh3pt_strategy_') and not self.in_list(w):
                self.assertGreaterEqual(w.y,panel.y)
                self.assertLessEqual(w.y+w.h,panel.y+panel.h)

    def test_regiment_categories_follow_native_ui_not_land_combat_category(self):
        units={u.id:u for u in self.api.strategic.units.values()}
        self.assertEqual(units['wh2_dlc09_tmb_mon_necrosphinx_ror'].category,'monster_beasts')
        sisters=next(u for u in units.values() if 'everqueens_court_guards' in u.id)
        self.assertEqual(sisters.category,'missile_infantry')
        self.assertEqual(sisters.category_label,'远程步兵')
        self.assertEqual(units['wh2_dlc11_cst_mon_necrofex_colossus_ror_0'].category,'missile_monster_beasts')
        self.assertTrue(all(u.category and u.category!='other' and u.category_label!='其他' for u in units.values()))

    def test_regiment_category_filter_search_and_recruitment_keep_original_index(self):
        self.strategic_fixture();self.api.click('open');self.api.click('tab_精英')
        self.api.click('strategy_filter');self.api.click('strategy_categories')
        count=sum(u.category=='missile_infantry' for u in self.api.strategic.units.values())
        self.assertIn(str(count),self.g.widgets['wh3pt_strategycat_missile_infantry'].text)
        self.api.click('strategycat_missile_infantry')
        self.assertIn(str(count)+' 项',self.g.widgets['wh3pt_strategy_pages'].text)
        for w in self.live():
            if w.id.startswith('wh3pt_strategy_do_'):
                self.assertEqual(self.api.strategic.units[int(w.id.rsplit('_',1)[1])].category,'missile_infantry')
        self.api.click('search_open')
        self.g.widgets['wh3pt_search'].SetStateText(self.g.widgets['wh3pt_search'],'阿瓦隆')
        self.api.click('search_go')
        self.assertIn('1 项',self.g.widgets['wh3pt_strategy_pages'].text)
        index=next(i for i,u in self.api.strategic.units.items() if 'everqueens_court_guards' in u.id)
        self.assertIn('阿瓦隆',self.g.widgets['wh3pt_strategy_name_1'].text)
        self.api.native_toggle(True);self.native_flush()
        self.api.click('strategy_do_'+str(index));self.native_flush()
        self.assertEqual(self.g.native_pool[self.api.strategic.units[index].native_key].count,20)
        self.api.click('strategycat_monster_beasts')
        self.assertIn('0 项',self.g.widgets['wh3pt_strategy_pages'].text)
        self.api.click('search_clear')
        self.assertNotIn('0 项',self.g.widgets['wh3pt_strategy_pages'].text)
        self.api.click('strategy_filter')
        self.assertIn('全部类别',self.g.widgets['wh3pt_strategy_categories'].text)

    def test_regiment_cost_sort_descending_and_upkeep_sort_keep_native_indices(self):
        self.strategic_fixture();self.api.click('open');self.api.click('tab_精英');self.api.click('strategy_filter')
        for field in ('recruitment_cost','upkeep_cost'):
            expected=sorted((u[field] for u in self.api.strategic.units.values()),reverse=True)
            cards=sorted((w for w in self.live() if w.id.startswith('wh3pt_strategy_do_')),key=lambda w:w.y)
            actual=[self.api.strategic.units[int(w.id.rsplit('_',1)[1])][field] for w in cards]
            self.assertEqual(actual,expected[:50])
            self.assertIn('招募',self.g.widgets['wh3pt_strategy_info_1'].text)
            self.assertIn('维护',self.g.widgets['wh3pt_strategy_info_1'].text)
            if len(expected) > 50:
                self.api.click('strategy_next')
                cards2=sorted((w for w in self.live() if w.id.startswith('wh3pt_strategy_do_')),key=lambda w:w.y)
                actual2=[self.api.strategic.units[int(w.id.rsplit('_',1)[1])][field] for w in cards2]
                self.assertEqual(actual2,expected[50:50+len(actual2)])
            self.api.click('strategy_sort')

    def test_regiment_all_groups_cover_every_unit_once_and_menu_fits(self):
        self.strategic_fixture();self.api.click('open');self.api.click('tab_精英');self.api.click('strategy_filter')
        self.api.click('strategy_sort');self.api.click('strategy_sort')
        found=[]
        while True:
            cards=sorted((w for w in self.live() if w.id.startswith('wh3pt_strategy_do_')),key=lambda w:w.y)
            found.extend(int(w.id.rsplit('_',1)[1]) for w in cards)
            nxt=self.g.widgets['wh3pt_strategy_next']
            if not nxt or nxt.dead or nxt.disabled:
                break
            self.api.click('strategy_next')
        self.assertEqual(len(found),len(self.api.strategic.units))
        self.assertEqual(set(found),set(self.api.strategic.units.keys()))
        order=[self.api.strategic.units[i].category_order for i in found]
        self.assertEqual(order,sorted(order))
        self.api.click('strategy_categories')
        panel=self.g.widgets['wh3pt_panel']
        for w in self.live():
            if w.id.startswith('wh3pt_strategycat_'):
                self.assertGreaterEqual(w.x,panel.x)
                self.assertLessEqual(w.x+w.w,panel.x+panel.w)
                self.assertLessEqual(w.y+w.h,panel.y+panel.h)
                self.assertEqual(w.priority,230)

    def test_nagash_uses_native_shared_regiments_and_localised_resource_pool(self):
        self.strategic_fixture()
        self.lua.execute("""
            nag_faction=cm:get_faction('player')
            function nag_faction:name() return 'wh3_dlc29_nag_host_of_nagash' end
            function nag_faction:subculture() return 'wh3_dlc29_sc_nag_undead_legions' end
            energy=29
            energy_resource={is_null_interface=function() return false end,value=function() return energy end}
            energy_manager={is_null_interface=function() return false end,resource=function(_,key)
                assert(key=='wh3_dlc29_nag_necromantic_energy');return energy_resource end}
            function cm:model() return {world=function() return {
                region_group_pooled_resource_managers_system=function() return {
                    get_dynamic_manager_for_region_group_id=function(_,key)
                        assert(key=='land_of_the_dead');return energy_manager end} end} end} end
            function cm:pooled_resource_factor_transaction(resource,factor,delta)
                assert(resource==energy_resource);energy=energy+delta
            end
        """)
        owned=[d for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.nag_faction)]
        self.assertEqual(len(owned),27)
        for race in ['_tmb_','_vmp_','_cst_']:
            self.assertTrue(any(race in d.id for d in owned))
        index=next(i for i,d in self.api.strategic.resources.items() if d.id=='wh3_dlc29_nag_necromantic_energy')
        self.assertEqual(self.api.strategic.resources[index].label,'亡灵术能量')
        self.api.set_resource(index,'5000');self.g.flush()
        self.assertEqual(self.g.energy,5000)
        self.api.click('open'); self.api.click('tab_精英')
        self.assertIn('27 项',self.g.widgets['wh3pt_strategy_pages'].text)
        self.assertNotIn('wh2_',self.g.widgets['wh3pt_strategy_name_1'].text)
        icon=self.g.widgets['wh3pt_strategy_icon_1']
        self.assertTrue(icon.image_path.startswith('ui/units/'))
        self.assertIn('基础属性',icon.tooltip)
        self.assertIn('近攻',icon.tooltip)
        self.api.click('tab_总览')
        labels=[w.text for w in self.live() if w.id=='wh3pt_home_resource_name']
        self.assertIn('亡灵术能量',labels)
        self.assertFalse(any('soft_cap' in x or 'confidence' in x for x in labels))

    def sigil_fixture(self):
        self.lua.execute('''
            sigil_base, sigil_spent = 23, 8
            sigil_faction=cm:get_faction('player')
            function sigil_faction:name() return 'wh3_dlc29_nag_host_of_nagash' end
            function cm:model() return {world=function() return {
                region_group_pooled_resource_managers_system=function() return {
                    get_dynamic_manager_for_region_group_id=function() return {
                        is_null_interface=function() return true end} end} end} end} end
            function sigil_faction:points_limit_for_faction_initiative_set(key)
                assert(key=='wh3_dlc29_pyramid_initiative_set')
                local b=bundles.wh3pt_sigils
                return sigil_base+(b and not reject_sigils and b.entries[1]:value() or 0)
            end
            cco=nil
            function sigil_faction:command_queue_index() return 47 end
            common={}
            function common.get_context_value(kind,cqi,expression)
                assert(kind=='CcoCampaignFaction' and cqi==47)
                    if sigil_bad_read then return nil end
                    local path='InitiativeManager().InitiativeSetList()'
                    if expression==path..'.Size()' then return 2 end
                    if expression==path..'.At(0).InitiativeSetContext().Key()' then return 'unrelated' end
                    if expression==path..'.At(1).InitiativeSetContext().Key()' then return 'wh3_dlc29_pyramid_initiative_set' end
                    if expression==path..'.At(1).PointsAllocated()' then return sigil_spent end
                    error(expression)
            end
        ''')
        return next(i for i,d in self.api.strategic.resources.items() if d.kind=='sigils')

    def test_mystic_sigils_set_remaining_preserves_spent_and_native_sources(self):
        index=self.sigil_fixture()
        definition=self.api.strategic.resources[index]
        resource=self.api.resource_interface(definition)
        self.assertEqual(resource.value(),15)
        self.api.set_resource(index,'100');self.g.flush()
        self.assertEqual(resource.value(),100)
        self.assertEqual(self.g.sigil_spent,8)
        self.assertEqual(self.g.sigil_base,23)
        self.api.set_resource(index,'0');self.g.flush()
        self.assertEqual(resource.value(),0)
        self.assertEqual(self.g.sigil_faction.points_limit_for_faction_initiative_set(
            self.g.sigil_faction,definition.id),8)
        # Native gains stack after setting; this is not a lock or recurring income.
        self.g.sigil_base=28
        self.assertEqual(resource.value(),5)
        self.api.set_resource(index,'30');self.g.flush()
        self.assertEqual(resource.value(),30)
        self.api.click('open');self.api.click('tab_总览')
        self.assertEqual(self.g.widgets['wh3pt_home_resource_name'].text,'可强化符印')
        self.assertIn('保留已强化',self.g.widgets['wh3pt_home_resource_icon'].tooltip)
        self.assertEqual(len(self.g.logs),0)
        self.lua.execute("function sigil_faction:name() return 'player' end")
        self.assertIsNone(self.api.resource_interface(definition))

    def test_mystic_sigils_readback_failure_and_input_guards(self):
        index=self.sigil_fixture()
        for invalid in ['-1','10001','1.5','nan','']:
            with self.assertRaises(Exception): self.api.set_resource(index,invalid)
        self.assertIsNone(self.g.bundles.wh3pt_sigils)
        self.api.set_resource(index,'40');self.g.flush()
        previous=self.g.bundles.wh3pt_sigils.entries[1].value()
        self.g.reject_sigils=True
        self.api.set_resource(index,'80');self.g.flush()
        self.assertEqual(self.g.bundles.wh3pt_sigils.entries[1].value(),previous)
        self.assertTrue(any('目标 80' in x for x in self.g.logs.values()))
        self.g.reject_sigils=False
        self.api.set_resource(index,'80')
        self.g.sigil_bad_read=True
        self.g.flush()
        self.assertEqual(self.g.bundles.wh3pt_sigils.entries[1].value(),previous)
        with self.assertRaises(Exception): self.api.set_resource(index,'90')
        self.g.sigil_bad_read=False;self.g.multiplayer=True
        with self.assertRaises(Exception): self.api.set_resource(index,'90')

    def test_strategic_switch_clears_stale_search(self):
        self.strategic_fixture();self.api.click('open');self.api.click('tab_精英');self.api.click('search_open')
        self.g.widgets['wh3pt_search'].SetStateText(self.g.widgets['wh3pt_search'],'nonexistent')
        self.api.click('search_go')
        self.assertIn('0 项',self.g.widgets['wh3pt_strategy_pages'].text)
        self.api.click('tab_总览');self.api.click('tab_精英')
        self.assertTrue(self.g.widgets['wh3pt_search'].dead)  # the search bar closes with the page
        self.assertNotIn('0 项',self.g.widgets['wh3pt_strategy_pages'].text)

    def test_current_player_switch_isolates_resources_elites_and_pending_work(self):
        self.strategic_fixture()
        self.lua.execute("""
            local first=cm:get_faction('player')
            active_name='player'
            local second=setmetatable({}, {__index=first})
            function second:name() return 'wh_main_dwf_dwarfs' end
            function second:subculture() return 'wh_main_sc_dwf_dwarfs' end
            function second:pooled_resource_manager()
                return {resource=function(_,key) return {
                    is_null_interface=function() return key~='dwf_oathgold' end,
                    value=function() return 77 end} end}
            end
            switch_factions={player=first,wh_main_dwf_dwarfs=second}
            switch_pools={player={},wh_main_dwf_dwarfs={}}
            switch_bundles={player={},wh_main_dwf_dwarfs={}}
            function cm:get_local_faction_name() return active_name end
            function cm:get_faction(key) return assert(switch_factions[key]) end
            for name,f in pairs(switch_factions) do
                local owner=name
                function f:mercenary_pool()
                    return mock_pool_units(switch_pools[owner])
                end
                function f:command_queue_index() return owner == 'player' and 17 or 18 end
                function f:effect_bundles()
                    local entries={};for _,b in pairs(switch_bundles[owner]) do entries[#entries+1]=b end
                    return {num_items=function() return #entries end,item_at=function(_,i) return entries[i+1] end}
                end
            end
            function cm:add_units_to_faction_mercenary_pool(cqi,key,n)
                assert(cqi==switch_factions[active_name]:command_queue_index())
                mock_add_stock(switch_pools[active_name],key,n)
            end
            function cm:apply_custom_effect_bundle_to_faction(b,f)
                assert(f==switch_factions[active_name]);switch_bundles[active_name][b:key()]=b
            end
            function cm:remove_effect_bundle(key,name) assert(name==active_name);switch_bundles[name][key]=nil end
        """)
        self.api.click('open')
        self.assertEqual(self.g.widgets['wh3pt_home_resource_name'].text,'虔信')
        value=self.g.widgets['wh3pt_home_resource_value']
        value.SetStateText(value,'777')
        self.api.click('tab_精英')
        self.api.native_toggle(True)  # queued Kislev work must never target Dwarfs
        self.api.command('full_map')
        self.g.active_name='wh_main_dwf_dwarfs'
        self.api.click('tab_总览'); self.api.click('tab_总览')
        self.assertFalse(self.api.model.full_map)
        self.assertEqual(list(self.g.shroud_calls.values()), [False, True])
        self.native_flush()
        self.assertEqual(len(list(self.g.switch_pools['wh_main_dwf_dwarfs'].keys())),0)
        self.assertNotEqual(self.g.widgets['wh3pt_home_resource_name'].text,'虔信')
        self.assertEqual(self.g.widgets['wh3pt_home_resource_value'].text,'77')
        self.api.native_toggle(True);self.native_flush()
        dwarf_keys={d.native_key for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.switch_factions['wh_main_dwf_dwarfs'])}
        self.assertGreater(len(dwarf_keys),0)
        self.assertEqual(set(self.g.switch_pools['wh_main_dwf_dwarfs'].keys()),dwarf_keys)
        cross=next(i for i,d in self.api.strategic.units.items() if '_tmb_' in d.id)
        self.api.native_select(cross);self.native_flush()
        self.assertEqual(self.g.switch_pools['wh_main_dwf_dwarfs'][self.api.strategic.units[cross].native_key].count,20)
        self.g.active_name='player'
        self.api.click('tab_总览');self.native_flush()
        self.assertTrue(self.api.model.full_map)
        self.assertEqual(list(self.g.shroud_calls.values()), [False, True, False])
        self.assertEqual(self.g.widgets['wh3pt_home_resource_name'].text,'虔信')
        self.assertEqual(self.g.widgets['wh3pt_home_resource_value'].text,'777')
        self.assertIsNone(self.g.switch_pools['player'][self.api.strategic.units[cross].native_key])
        kislev_keys={d.native_key for d in self.api.strategic.units.values() if self.api.regiment_belongs(d,self.g.switch_factions['player'])}
        self.assertEqual(set(self.g.switch_pools['player'].keys()),kislev_keys)
        self.assertEqual(len(self.g.logs),0)

    def test_native_ui_initializes_and_registers_entry_handlers(self):
        self.assertIsNone(self.g.widgets['wh3pt_open'].SetPriority)
        self.assertEqual(self.g.widgets['wh3pt_open'].priority,200)
        self.assertEqual(self.g.widgets['wh3pt_panel'].priority,200)
        self.assertIsNotNone(self.g.core.listeners['wh3pt_click'])
        self.assertIsNotNone(self.g.core.listeners['wh3pt_hotkey'])
        self.lua.execute("core:trigger_event('ComponentLClickUp', {string='wh3pt_open'})")
        self.assertTrue(self.g.widgets['wh3pt_panel'].visible)
        self.assertEqual(self.g.widgets['wh3pt_gold_10000'].priority,200)

    def test_initialization_errors_are_written_to_mod_log(self):
        self.lua.execute("root.CreateComponent = function() error('native UI unavailable') end")
        self.g.first_tick()
        self.assertEqual(len(self.g.logs),1)
        self.assertIn('native UI unavailable',self.g.logs[1])
        self.assertIn('stack traceback',self.g.logs[1])

    def test_reopening_panel_keeps_resource_input_handles_fresh(self):
        self.strategic_fixture()
        for _ in range(3): self.api.click('open')
        self.assertEqual(list(self.g.stale_ui_calls.values()),[])
        self.assertFalse(self.g.widgets['wh3pt_home_resource_value'].dead)

    def test_failed_first_render_keeps_entry_handlers_and_other_pages(self):
        self.lua.execute("""
            core.listeners={}
            local f=cm:get_faction('player')
            function f:pooled_resource_manager()
                return {resource=function()
                    return {is_null_interface=function() return false end,
                        value=function() error('native context not ready') end}
                end}
            end
        """)
        self.g.first_tick()
        self.assertEqual(len(self.g.logs),1)
        self.assertIn('native context not ready',self.g.logs[1])
        for name in ['wh3pt_click','wh3pt_moved','wh3pt_hotkey','wh3pt_char_select']:
            self.assertIsNotNone(self.g.core.listeners[name],name)
        self.lua.execute("core:trigger_event('ComponentLClickUp', {string='wh3pt_tab_内政'})")
        self.assertFalse(self.g.widgets['wh3pt_card_order'].dead)

    def status_after_start(self,build_number):
        self.g.build_number=build_number
        self.lua.execute("""
            common={get_context_value=function(kind,id,expression)
                assert(kind=='CcoGameCore' and id=='' and expression=='BuildNumberShort()')
                if build_number=='fail' then error('context unavailable') end
                return build_number
            end}
        """)
        self.g.first_tick()
        return self.g.widgets['wh3pt_status'].text

    def test_panel_warns_only_about_a_clearly_different_game_version(self):
        self.assertIn('游戏已更新到 99.1.2',self.status_after_start('99.1.2'))
        self.assertEqual(self.g.widgets['wh3pt_status_dot'].state,'danger_dot')
        for number in (game_version(GAME),'Build50791','fail'):
            with self.subTest(number=number):
                self.assertNotIn('游戏已更新',self.status_after_start(number))

    def test_every_feature_apply_read_modify_disable(self):
        for defn in self.api.catalog.values():
            with self.subTest(feature=defn.id):
                self.api.apply(defn.id,True,str(defn.default)); self.drain_income()
                self.assertEqual(self.api.read(defn),(True,defn.default))
                if not defn.toggle:
                    value=1 if defn.choices else 17 if defn.max>=17 else defn.max-1
                    self.api.apply(defn.id,True,str(value)); self.drain_income()
                    self.assertEqual(self.api.read(defn),(True,value))
                self.api.apply(defn.id,False,'invalid ignored'); self.g.flush()
                self.assertEqual(self.api.read(defn),(False,None))

    def drain_income(self):
        for _ in range(40): self.g.flush()

    def income_turn_end(self):
        self.lua.execute("core:trigger_event('FactionTurnEnd', {faction=function() return cm:get_faction('player') end})")

    def test_native_income_prediction_refresh_and_reload_without_cash_grants(self):
        self.api.apply('income',True,'100');self.drain_income()
        f=self.g.cm.get_faction(self.g.cm,'player')
        self.assertEqual(f.income(f),2000)
        self.assertEqual(self.g.treasury_balance,5000)
        self.income_turn_end();self.drain_income();self.api.income.start()
        self.lua.execute("core:trigger_event('FactionTurnStart', {faction=function() return cm:get_faction('player') end})")
        self.drain_income()
        self.assertEqual(f.income(f),2000)
        self.assertEqual(self.g.treasury_balance,5000)
        self.g.regular_income=2300
        self.assertIsNone(self.g.campaign_timers.wh3pt_income_prediction)
        self.assertEqual(f.income(f),4600)
        self.api.apply('income',False,None)
        self.assertEqual(f.income(f),2300)

    def test_native_income_invalid_values_failure_and_no_stale_bonus(self):
        for value in ['0','0.99','1.5','10001','nan','1e309','-5']:
            with self.assertRaises(Exception):self.api.apply('income',True,value)
        self.g.ignore_apply=True
        self.api.apply('income',True,'400');self.drain_income()
        self.assertEqual(self.api.income.read(),(False,None))
        self.assertIsNone(self.g.bundles.wh3pt_income)
        self.assertEqual(self.g.treasury_balance,5000)
        self.g.ignore_apply=False
        self.api.apply('income',True,'50');self.drain_income()

    def test_income_refreshes_native_pooled_resource_binding_not_replacement_text(self):
        self.lua.execute("""
            local holder=root:CreateComponent('resources_bar_holder','ui/wh3pt/card')
            local label=holder:CreateComponent('dy_income','ui/wh3pt/label')
            label.text='+199';native_refreshes=0
            local context={Call=function(_,query) assert(query=='Key()');return 'energy' end}
            function label:GetContextObjectId(kind) assert(kind=='CcoCampaignPooledResource');return 'regional_energy' end
            function label:GetContextObject(kind) assert(kind=='CcoCampaignPooledResource');return context end
            function label:SetContextObject(value)
                assert(value==context)
                native_refreshes=native_refreshes+1
                self.text=bundles.wh3pt_income and '+597' or '+199'
            end
            function label:SetStateText() error('Do not fake native income labels') end
            function find_uicomponent(parent,id) if id=='resources_bar_holder' then return holder end end
        """)
        self.api.apply('income',True,'200');self.drain_income()
        self.assertEqual(self.g.widgets.dy_income.text,'+597')
        self.api.apply('income',False,None);self.drain_income()
        self.assertEqual(self.g.widgets.dy_income.text,'+199')
        self.assertEqual(self.g.native_refreshes,3)  # Bundle readback, forecast change, removal.

    def test_income_home_shortcut_presets_and_custom_input(self):
        self.api.click('open');self.api.click('income_open')
        self.assertEqual(self.g.widgets['wh3pt_tab_内政'].state,'selected')
        self.assertIn('income',self.list_rows())
        self.api.click('incomequick_500');self.drain_income()
        self.assertEqual(self.api.income.read(),(True,500))
        control=self.g.widgets['wh3pt_input_income']
        control.SetStateText(control,'275')
        self.api.click('apply_income');self.drain_income()
        self.assertEqual(self.api.income.read(),(True,275))
        self.api.click('tab_总览')
        self.assertIn('+275%',self.g.widgets['wh3pt_income_open'].text)
        self.assertEqual(self.g.treasury_balance,5000)

    def test_invalid_values_mutual_exclusion_and_busy(self):
        self.assertIsNone(self.g.math.huge)
        for key,value in [('ward','nan'),('ward','1e309'),('ward','-1e309'),('ward','101'),('recruitment','2.5'),('healing','0')]:
            with self.assertRaises(Exception): self.api.apply(key,True,value)
        self.api.apply('order',True,'20')
        with self.assertRaisesRegex(Exception,'等待'): self.api.apply('ward',True,'50')
        self.g.flush()
        self.api.apply('healing',True,'3')
        with self.assertRaisesRegex(Exception,'另一项'): self.api.apply('revive',True,'3')

    def test_read_failure_and_rejected_mutation_not_reported_as_success(self):
        self.g.ignore_apply=True
        self.api.apply('order',True,'50'); self.g.flush()
        self.assertIn('回读不一致',self.g.widgets['wh3pt_status'].text)
        self.assertIsNone(self.g.saved['wh3pt_player_order_value'])
        self.g.fail_read=True
        with self.assertRaisesRegex(Exception,'read unavailable'): self.api.read(self.feature('order'))
        self.api.click('tab_内政')
        self.assertTrue(self.g.widgets['wh3pt_toggle_order'].disabled)

    def test_skill_template_editor_save_cancel_and_clear(self):
        self.lua.execute("""
            common = common or {}
            common.get_localised_string = function(key) return key == 'character_skills_localised_name_route2' and '测试技能' or '' end
            common.get_context_value = function(kind, cqi, path)
                if kind ~= 'CcoCampaignCharacter' or cqi ~= 101 then return nil end
                if path == 'SkillList.Size' then return 24 end
                local index, field = path:match('^SkillList%.At%((%d+)%)%.(%a+)$')
                if field == 'Key' then return 'route' .. index end
                if field == 'IsBackgroundSkill' then return false end
            end
            core:trigger_event('CharacterSelected', {character=function() return characters[1] end})
        """)
        click = self.api.click
        click('open')
        click('tab_军队')
        self.assertIsNotNone(self.g.widgets['wh3pt_skill_template'])
        click('skill_template')
        self.assertEqual(self.g.widgets['wh3pt_route_pick_3'].text, '测试技能')
        click('route_next')
        self.assertFalse(self.g.widgets['wh3pt_route_prev'].disabled)
        click('route_prev')
        click('route_pick_3')
        click('route_pick_1')
        click('route_remove_1')
        click('route_pick_3')
        click('route_policy')
        click('route_save')
        name = 'wh3pt_player_skill_route_wh_main_emp_lord'
        self.assertEqual(self.g.saved[name], 'skip|route0|route2')
        click('skill_template')
        click('route_clear')
        click('route_cancel')
        self.assertEqual(self.g.saved[name], 'skip|route0|route2')
        click('skill_template')
        click('route_clear')
        click('route_save')
        self.assertEqual(self.g.saved[name], '')

    def test_ui_input_search_favourites_paging_states_and_cleanup(self):
        self.api.click('tab_战斗')
        self.api.click('toggle_vigour'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('vigour')),(True,1))
        self.api.click('tab_总览')
        self.api.click('gold_10000')
        self.assertEqual(self.g.treasury_balance,15000)
        self.api.click('off_vigour'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('vigour')),(False,None))
        self.api.click('collapse')
        self.assertEqual(self.g.widgets['wh3pt_panel'].w,68)
        self.assertIsNotNone(self.g.widgets['wh3pt_collapse_rail'])
        self.api.click('tab_战斗')
        self.assertEqual(self.g.widgets['wh3pt_panel'].w,520)
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].priority,200)
        self.assertEqual(self.g.widgets['wh3pt_tab_战斗'].state,'selected')
        self.assertEqual(self.g.widgets['wh3pt_tab_内政'].state,'ghost')
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].text,'○ 关')
        self.g.widgets['wh3pt_input_ward'].SetStateText(self.g.widgets['wh3pt_input_ward'],'47.5')
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,47.5))
        self.assertEqual(self.g.widgets['wh3pt_card_ward'].state,'enabled')
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].state,'enabled')
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].text,'● 开')
        self.assertIn('1 项',self.g.widgets['wh3pt_rail_count'].text)
        self.api.click('fav_ward')
        self.assertEqual(self.g.widgets['wh3pt_fav_ward'].state,'star_lit')
        self.api.click('favourites_only')
        self.assertEqual(self.list_rows(),{'ward'})  # the filter reaches every page
        self.assertEqual(self.g.widgets['wh3pt_favourites_only'].state,'chip_on')
        self.api.click('tab_军队')
        self.assertIn('全军免疫战役非战斗损耗',self.g.widgets['wh3pt_info_attrition'].text)
        self.api.click('tab_战斗')
        battle_rows = self.list_rows()
        self.assertEqual(len(battle_rows),26)
        self.assertIn('army_refresh',battle_rows)
        self.api.click('search_open')
        self.g.widgets['wh3pt_search'].text='不存在的功能'
        self.api.click('search_go')
        self.assertEqual(self.list_rows(),set())
        self.assertIn('未找到',self.g.widgets['wh3pt_empty_t1'].text)
        self.g.widgets['wh3pt_search'].text='['
        self.api.click('search_go')
        self.assertEqual(self.list_rows(),set())
        self.api.click('empty_clear')
        self.assertEqual(self.g.widgets['wh3pt_search'].text,'')
        self.g.widgets['wh3pt_search'].text='order'
        self.api.click('search_go')
        self.assertEqual(self.list_rows(),{'order'})  # search reaches every page too
        self.api.click('search_clear')
        self.assertEqual(self.g.widgets['wh3pt_search'].text,'')
        self.assertEqual(self.list_rows(),battle_rows)
        self.api.click('search_clear')  # a second clear closes the bar
        self.assertTrue(self.g.widgets['wh3pt_search'].dead)
        self.api.click('favourites_only')
        self.api.click('fav_ward')
        self.assertIn('收藏夹还是空的',self.g.widgets['wh3pt_empty_t1'].text)
        self.api.click('clear_filter')
        self.assertEqual(self.list_rows(),battle_rows)
        self.api.click('rail_count')
        self.assertEqual(self.g.widgets['wh3pt_title'].text,'正在生效')
        self.api.click('sheet_close')
        self.api.clear(); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(False,None))

    def test_state_button_only_flips_and_a_changed_value_gets_its_own_chips(self):
        self.api.click('tab_战斗')
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.assertIsNone(self.g.widgets['wh3pt_apply_ward'])
        self.api.click('plus_ward')
        self.assertEqual(self.g.widgets['wh3pt_input_ward'].text,'38')
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].text,'● 开')
        self.assertIn('38',self.g.widgets['wh3pt_apply_ward'].text)
        self.assertIn('当前 33',self.g.widgets['wh3pt_pending_ward'].text)
        self.assertGreater(self.g.widgets['wh3pt_card_ward'].h,self.g.widgets['wh3pt_card_attack'].h)
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.api.click('revert_ward')
        self.assertEqual(self.g.widgets['wh3pt_input_ward'].text,'33')
        self.assertTrue(self.g.widgets['wh3pt_apply_ward'].dead)
        typed=self.g.widgets['wh3pt_input_ward']
        typed.SetStateText(typed,'40')
        self.api.click('apply_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,40))
        self.assertEqual(self.g.widgets['wh3pt_toggle_ward'].text,'● 开')
        # A typed value the player has not applied is not thrown away by the state button.
        typed=self.g.widgets['wh3pt_input_ward']
        typed.SetStateText(typed,'45')
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,40))
        self.assertIn('应用',self.g.widgets['wh3pt_status'].text)
        self.assertIn('45',self.g.widgets['wh3pt_apply_ward'].text)
        self.api.click('revert_ward')
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(False,None))

    def test_every_feature_lives_on_exactly_one_page(self):
        placed=[]
        for index in range(1,len(self.api.pages)+1):
            page=self.api.pages[index]
            if page.sections:
                for s in range(1,len(page.sections)+1):
                    block=page.sections[s]
                    placed+=[block[i] for i in range(2,len(block)+1)]
        expected={d.id for d in self.api.catalog.values()}
        expected|={c.id for c in self.api.commands.values() if not c.preset}
        self.assertEqual(len(placed),len(set(placed)))
        self.assertEqual(set(placed),expected)

    def test_pages_are_context_first_and_favourites_cover_commands(self):
        self.api.click('tab_战斗')
        self.assertIn('手动战斗',self.g.widgets['wh3pt_strip_main'].text)
        self.assertNotIn('手动战斗',self.g.widgets['wh3pt_info_healing'].text)
        self.api.click('tab_内政')
        self.assertIn('5,000 金',self.g.widgets['wh3pt_strip_main'].text)
        self.assertIn('1,000 金',self.g.widgets['wh3pt_strip_sub'].text)
        self.api.click('fav_treasury')
        self.assertEqual(self.g.widgets['wh3pt_fav_treasury'].text,'★')
        self.assertTrue(self.g.saved['wh3pt_player_treasury_favourite'])
        self.api.click('tab_军队');self.api.click('favourites_only')
        self.assertEqual(self.list_rows(),{'treasury'})
        self.api.start()
        self.api.click('tab_军队');self.api.click('favourites_only')
        self.assertEqual(self.list_rows(),{'treasury'})

    def test_section_titles_name_their_page_only_when_filtering_across_pages(self):
        self.api.click('tab_军队')
        self.assertEqual(self.g.widgets['wh3pt_sec_军队1'].text,'行军')
        self.api.click('fav_move_all');self.api.click('favourites_only')
        self.assertEqual(self.g.widgets['wh3pt_sec_军队1'].text,'军队 · 行军')

    def test_selected_character_shows_a_name_when_the_game_provides_one(self):
        self.lua.execute("""
            common={get_localised_string=function(key) return ({first='卡尔',last='弗兰茨'})[key] end}
            characters[1].get_forename=function() return 'first' end
            characters[1].get_surname=function() return 'last' end
            function cm:get_character_by_cqi() return characters[1] end
            core:trigger_event('CharacterSelected', {character=function() return characters[1] end})
        """)
        self.api.click('tab_军队')
        self.assertIn('已选中 卡尔 弗兰茨',self.g.widgets['wh3pt_strip_main'].text)

    def test_commands_presets_and_shortcuts(self):
        self.api.click('tab_军队')
        self.assertIn('军队',self.g.widgets['wh3pt_title'].text)
        self.assertIn('未选中',self.g.widgets['wh3pt_strip_main'].text)
        self.api.click('tab_内政')
        self.g.widgets['wh3pt_cinput_treasury'].SetStateText(self.g.widgets['wh3pt_cinput_treasury'],'80000')
        self.api.click('cmd_treasury')
        self.assertEqual(self.g.treasury_balance,85000)
        self.api.click('tab_军队')
        self.api.click('cmd_move_all')
        self.assertEqual(len(self.g.replenished_characters),2)
        self.api.click('cmd_xp_all')
        self.assertEqual(self.g.character_xp['character_cqi:101'],10000)
        self.assertEqual(self.g.character_xp['character_cqi:102'],10000)
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[2] end})")
        self.api.click('tab_军队')
        self.assertIn('已选中',self.g.widgets['wh3pt_strip_main'].text)
        self.api.click('cmd_xp_selected')
        self.assertEqual(self.g.character_xp['character_cqi:101'],10000)
        self.assertEqual(self.g.character_xp['character_cqi:102'],20000)
        self.api.click('tab_总览')
        self.api.click('cmd_preset_campaign'); self.api.click('preset_apply'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('order')),(True,50))
        self.assertEqual(self.api.read(self.feature('growth')),(True,500))
        self.assertEqual(self.api.read(self.feature('construction')),(True,500))
        self.api.click('cmd_preset_battle'); self.api.click('preset_apply'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.assertEqual(self.api.read(self.feature('attack')),(True,50))
        self.assertFalse(self.g.widgets['wh3pt_panel'].visible)
        self.lua.execute("core:trigger_event('ShortcutTriggered', {string='camera_bookmark_view0'})")
        self.assertTrue(self.g.widgets['wh3pt_panel'].visible)
        self.lua.execute("core:trigger_event('ShortcutTriggered', {string='camera_bookmark_view0'})")
        self.assertFalse(self.g.widgets['wh3pt_panel'].visible)

    def test_army_commands_and_clear_all(self):
        self.api.click('tab_军队')
        self.assertEqual(self.g.widgets['wh3pt_cinput_unit_rank'].text, '9')
        self.assertEqual(self.g.widgets['wh3pt_cinput_skill_points'].text, '10')
        self.api.click('cminus_skill_points')
        self.assertEqual(self.g.widgets['wh3pt_cinput_skill_points'].text, '9')
        self.g.widgets['wh3pt_cinput_skill_points'].SetStateText(self.g.widgets['wh3pt_cinput_skill_points'], '1')
        self.api.click('cminus_skill_points')
        self.assertEqual(self.g.widgets['wh3pt_cinput_skill_points'].text, '0')
        self.api.click('cminus_skill_points')
        self.assertEqual(self.g.widgets['wh3pt_cinput_skill_points'].text, '0')
        self.assertIn('script\\battle\\mod\\wh3pt_battle.lua', self.files)

    def test_full_map_toggle_reload_turn_cutscene_and_clear_undo(self):
        click = self.api.click
        click('open')
        click('tab_内政')
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '○ 关')
        self.assertEqual(len(self.g.shroud_calls), 0)
        click('cmd_full_map')
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '● 开')
        self.assertTrue(self.g.saved.wh3pt_player_full_map_enabled)
        self.api.start()
        self.assertEqual(list(self.g.shroud_calls.values()), [False, False])
        self.lua.execute("""
            function map_turn(name)
                local f = name == 'player' and cm:get_faction(name) or
                    {name=function() return name end, is_null_interface=function() return false end}
                core:trigger_event('FactionTurnStart', {faction=function() return f end})
            end
            map_turn('ai')
        """)
        self.assertEqual(len(self.g.shroud_calls), 2)
        self.lua.execute("map_turn('player'); core:trigger_event('ScriptEventCampaignCutsceneCompleted', {})")
        self.assertEqual(list(self.g.shroud_calls.values()), [False] * 4)
        click('open')
        click('clear')
        click('clear')
        self.g.flush()
        self.assertFalse(self.g.saved.wh3pt_player_full_map_enabled)
        self.lua.execute("map_turn('player'); core:trigger_event('ScriptEventCampaignCutsceneCompleted', {})")
        self.assertEqual(list(self.g.shroud_calls.values()), [False] * 4 + [True])
        click('undo')
        self.g.flush()
        self.assertTrue(self.api.model.full_map)
        click('rail_count')
        self.assertIsNotNone(self.g.widgets.wh3pt_off_full_map)
        click('off_full_map')
        self.assertFalse(self.api.model.full_map)
        self.assertEqual(list(self.g.shroud_calls.values()), [False] * 4 + [True, False, True])
        self.assertEqual(len(self.g.logs), 0)

    def test_full_map_reload_failure_is_pending_and_matching_profile_retries(self):
        self.lua.execute("""
            saved.wh3pt_player_full_map_enabled=true
            show_shroud=cm.show_shroud
            function cm:show_shroud() error('shroud unavailable') end
        """)
        self.api.start()
        self.api.click('open')
        self.assertTrue(self.api.model.status_error)
        self.assertTrue(self.api.model.full_map_pending)
        self.assertIn('待重试', self.g.widgets.wh3pt_act_val_full_map.text)
        self.assertIn('待重试', self.g.widgets.wh3pt_sec_active.text)
        self.assertEqual(self.g.widgets.wh3pt_rail_count.text, '0 项')
        self.api.click('tab_内政')
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '重试')
        self.assertNotEqual(self.g.widgets.wh3pt_card_cmd_full_map.state, 'enabled')
        self.api.click('tab_总览')
        self.api.click('profile_save')
        self.lua.execute('cm.show_shroud=show_shroud')
        self.api.click('profile_load')
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertFalse(self.api.model.full_map_pending)
        self.assertTrue(self.g.saved.wh3pt_player_full_map_enabled)
        self.assertEqual(list(self.g.shroud_calls.values()), [False])

    def test_full_map_failed_refresh_repaints_and_retries_by_button_turn_and_off(self):
        self.api.click('open')
        self.api.click('tab_内政')
        self.api.click('cmd_full_map')
        self.lua.execute("""
            show_shroud=cm.show_shroud
            function fail_refresh()
                function cm:show_shroud() return false end
                core:trigger_event('ScriptEventCampaignCutsceneCompleted', {})
                cm.show_shroud=show_shroud
            end
            fail_refresh()
        """)
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '重试')
        self.api.click('cmd_full_map')
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '● 开')
        self.g.fail_refresh()
        self.lua.execute("core:trigger_event('FactionTurnStart', {faction=function() return cm:get_faction('player') end})")
        self.assertEqual(self.g.widgets.wh3pt_cmd_full_map.text, '● 开')
        self.assertFalse(self.api.model.status_error)
        self.g.fail_refresh()
        self.api.click('rail_count')
        self.api.click('off_full_map')
        self.assertFalse(self.api.model.full_map_pending)
        self.assertFalse(self.g.saved.wh3pt_player_full_map_enabled)
        self.assertEqual(list(self.g.shroud_calls.values()), [False, False, False, True])

    def test_full_map_failed_preference_write_rolls_back_shroud(self):
        self.lua.execute("""
            local save=cm.set_saved_value
            function cm:set_saved_value(key,value)
                if key=='wh3pt_player_full_map_enabled' then return false end
                return save(self,key,value)
            end
        """)
        with self.assertRaisesRegex(Exception, '地图设置保存失败'):
            self.api.command('full_map')
        self.assertFalse(self.api.model.full_map)
        self.assertIsNone(self.g.saved.wh3pt_player_full_map_enabled)
        self.assertEqual(list(self.g.shroud_calls.values()), [False, True])

    def test_profile_map_failure_keeps_settings_and_undo_can_retry(self):
        self.api.click('open')
        self.api.command('full_map')
        self.api.command('points_per_rank', '7')
        self.api.apply('order', True, '67')
        self.drain_income()
        self.api.click('profile_save')
        self.api.clear()
        self.drain_income()
        self.lua.execute("show_shroud=cm.show_shroud; function cm:show_shroud() error('not ready') end")
        self.api.click('profile_load')
        self.drain_income()
        state = self.api.snapshot()
        self.assertIn('无法切换战争迷雾', self.api.model.status)
        self.assertEqual((state.full_map, state.points_per_rank, state.features.order), (False, 1, None))
        self.assertFalse(self.api.model.busy)
        self.assertFalse(any(w.id == 'wh3pt_undo' for w in self.live()))
        self.lua.execute('cm.show_shroud=show_shroud')
        self.api.click('profile_load')
        self.drain_income()
        state = self.api.snapshot()
        self.assertEqual((state.full_map, state.points_per_rank, state.features.order), (True, 7, 67))
        self.lua.execute("function cm:show_shroud() return false end")
        self.api.click('undo')
        self.assertTrue(self.api.model.status_error)
        self.assertFalse(self.g.widgets.wh3pt_undo.dead)
        self.assertEqual(self.api.snapshot().features.order, 67)
        self.lua.execute('cm.show_shroud=show_shroud')
        self.api.click('undo')
        self.drain_income()
        state = self.api.snapshot()
        self.assertEqual((state.full_map, state.points_per_rank, state.features.order), (False, 1, None))
        self.assertIn('恢复 3 项', self.api.model.status)

    def test_profile_undo_counts_only_a_changed_points_per_rank(self):
        self.api.click('open')
        self.api.command('points_per_rank', '5')
        self.api.click('profile_save')
        self.api.command('points_per_rank', '1')
        self.api.click('profile_load')
        self.drain_income()
        self.assertEqual(self.api.auto_skills().per_rank(), 5)
        self.api.click('undo')
        self.drain_income()
        self.assertEqual(self.api.auto_skills().per_rank(), 1)
        self.assertIn('恢复 1 项', self.api.model.status)
        self.api.restore(self.api.snapshot(), '同值')
        self.drain_income()
        self.assertIn('恢复 0 项', self.api.model.status)

    def test_full_map_rejected_switch_and_multiplayer(self):
        self.lua.execute("original_shroud=cm.show_shroud; cm.show_shroud=nil")
        with self.assertRaisesRegex(Exception, '无法切换战争迷雾'):
            self.api.command('full_map')
        self.assertFalse(self.api.model.full_map)
        self.assertIsNone(self.g.saved.wh3pt_player_full_map_enabled)
        self.lua.execute("cm.show_shroud=original_shroud")
        self.api.command('full_map')
        self.lua.execute("function cm:show_shroud() return false end")
        self.api.clear()
        self.g.flush()
        self.assertTrue(self.g.saved.wh3pt_player_full_map_enabled)
        self.assertIn('无法切换战争迷雾', self.api.model.status)
        self.lua.execute("cm.show_shroud=original_shroud; multiplayer=true")
        with self.assertRaisesRegex(Exception, '单人战役'):
            self.api.command('full_map')
        self.lua.execute("core:trigger_event('ScriptEventCampaignCutsceneCompleted', {})")
        self.assertEqual(list(self.g.shroud_calls.values()), [False])

    def test_auto_upgrade_switch_is_saved_cleared_and_undone(self):
        self.api.click('tab_内政')
        self.assertEqual(self.g.widgets['wh3pt_cmd_auto_upgrade'].text, '○ 关')
        self.api.click('cmd_auto_upgrade')
        self.assertTrue(self.api.auto_upgrade().enabled())
        self.assertTrue(self.g.saved['wh3pt_player_auto_upgrade_enabled'])
        self.assertEqual(self.g.widgets['wh3pt_cmd_auto_upgrade'].text, '● 开')
        self.assertIn('\trun: 0 of 0 settlements open', self.g.written_files['wh3pt_upgrade.log'])
        snap = self.api.snapshot()
        self.api.clear(); self.g.flush()
        self.assertFalse(self.api.auto_upgrade().enabled())
        self.api.restore(snap, '测试'); self.g.flush()
        self.assertTrue(self.api.auto_upgrade().enabled())

    def test_points_per_rank_bounds_save_clear_and_undo(self):
        self.api.click('tab_军队')
        field = 'wh3pt_cinput_points_per_rank'
        self.api.click('cminus_points_per_rank')
        self.assertEqual(self.g.widgets[field].text,'1')
        self.api.click('cplus_points_per_rank')
        self.api.click('cmd_points_per_rank')
        self.assertEqual(self.g.saved.wh3pt_player_points_per_rank_value,2)
        for bad in ('0','11','2.5','abc'):
            with self.assertRaises(Exception):
                self.api.command('points_per_rank',bad)
            self.assertEqual(self.api.auto_skills().per_rank(),2)
        self.api.command('points_per_rank','10')
        self.api.click('cplus_points_per_rank')
        self.assertEqual(self.g.widgets[field].text,'10')
        snap = self.api.snapshot()
        self.api.clear(); self.g.flush()
        self.assertEqual(self.api.auto_skills().per_rank(),1)
        self.api.restore(snap,'测试'); self.g.flush()
        self.assertEqual(self.api.auto_skills().per_rank(),10)

    def test_auto_skills_switch_is_saved_cleared_and_undone(self):
        self.api.click('tab_军队')
        self.assertEqual(self.g.widgets['wh3pt_cmd_auto_skills'].text, '○ 关')
        self.api.click('cmd_auto_skills')
        self.assertTrue(self.api.auto_skills().enabled())
        self.assertTrue(self.g.saved['wh3pt_player_auto_skills_enabled'])
        self.assertEqual(self.g.widgets['wh3pt_cmd_auto_skills'].text, '● 开')
        self.assertIn('\trun: 4 characters;', self.g.written_files['wh3pt_skills.log'])
        snap = self.api.snapshot()
        self.api.clear(); self.g.flush()
        self.assertFalse(self.api.auto_skills().enabled())
        self.api.restore(snap, '测试'); self.g.flush()
        self.assertTrue(self.api.auto_skills().enabled())

    def test_recruit_time_cuts_local_global_and_camp_recruitment(self):
        self.api.apply('recruit_time', True, '3'); self.g.flush()
        entries = {(e.key(), e.scope()): e.value() for e in self.g.bundles['wh3pt_recruit_time'].entries.values()}
        self.assertEqual(entries, {
            ('wh2_main_effect_building_recruitment_duration_reduction_all', 'faction_to_province_own'): -3,
            ('wh2_main_effect_faction_trait_unit_recruitment_duration_all', 'faction_to_force_own'): -3,
            ('wh_dlc05_effect_global_recruitment_duration_all', 'faction_to_force_own'): -3,
            ('wh3_dlc25_effect_local_recruitment_duration', 'faction_to_force_own'): -3,
        })
        self.assertEqual(self.api.read(self.feature('recruit_time')), (True, 3))
        known = {r['effect'] for n, d in read_pack(Path(GAME) / 'data/db.pack', lambda n: n.startswith('db\\effects_tables\\')).items()
                 for r in decode('effects_tables', d)[1]}
        self.assertLessEqual({key for key, _ in entries}, known)
        # A bundle missing one of its effects is not passed off as working.
        self.g.bundles['wh3pt_recruit_time'].entries[4] = None
        with self.assertRaisesRegex(Exception, '无法识别'):
            self.api.read(self.feature('recruit_time'))

    def test_installer_town_pack_applies_across_campaigns_and_profile_load(self):
        from build_ingame import rebuild_ui_only
        self.api.click('open')
        self.api.click('profile_save')
        registry = dict(self.g.registry.items())
        payload, report = build_ingame(addons={'town_tiers': True})
        self.assertEqual(report['addons'], ['town_tiers'])
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / 'town.pack'
            for _ in range(2):
                pack.write_bytes(payload)
                self.assertEqual(verify_game(GAME, pack), payload)
                self.assertEqual(manifest_addons(read_manifest(pack))['enabled'], ['town_tiers'])
                self.files = read_pack(pack)
                self.new_campaign(registry)
                self.assertTrue(self.api.snapshot().town_tiers)
                self.api.click('open')
                self.api.click('profile_load')
                self.drain_income()
                self.assertFalse(self.api.model.status_error)
                self.assertTrue(self.api.snapshot().town_tiers)
                self.api.click('tab_内政')
                self.assertIsNone(self.g.widgets.wh3pt_cmd_town_tiers)
                payload = rebuild_ui_only(pack)

    def test_installed_town_locks_same_culture_ai_and_survives_reload_clear_undo(self):
        self.lua.execute("""
            local player = cm:get_faction('player')
            function player:culture() return 'wh_main_emp_empire' end
            function ai_town_owner(key, culture)
                return {name=function() return key end, is_null_interface=function() return false end,
                    is_human=function() return false end, culture=function() return culture end}
            end
            world_factions = {player, ai_town_owner('same', player:culture()),
                ai_town_owner('other', 'wh_dlc05_wef_wood_elves')}
            building_locks={player={wh_main_emp_wizards_1='native'},same={wh_main_emp_wizards_1='native'}}
            local unlock=cm.remove_event_restricted_building_record_for_faction
            function cm:remove_event_restricted_building_record_for_faction(k,n)
                assert(n=='player' and string.sub(k,1,6)=='wh3pt_')
                unlock(self,k,n)
            end
        """)
        self.api.start()
        self.api.click('open')
        self.api.click('tab_内政')
        primary = self.api.strategic.town_tiers.routes['wh_main_EMPIRE_settlement_minor'][4]
        side = 'wh3pt_m_wh_main_emp_wizards_1'
        wood = self.api.strategic.town_tiers.routes['wh_dlc05_settlement_wef_outpost'][2]
        locks = self.g.building_locks
        for key in (primary, side):
            self.assertTrue(locks.player[key])
            self.assertIsNone(locks.same[key])
        self.assertIsNone(locks.other)
        self.lua.execute("""
            core:trigger_event('FactionTurnStart',{faction=function() return world_factions[2] end})
            core:trigger_event('FactionTurnStart',{faction=function() return world_factions[3] end})
        """)
        for key in (primary, side):
            self.assertTrue(locks.same[key])
        self.assertTrue(locks.other[wood])
        self.assertIsNone(self.g.widgets.wh3pt_cmd_town_tiers)
        self.g.saved.wh3pt_town_tiers_enabled = False
        self.api.strategic.town_tiers.installed = True
        self.api.start()
        snap = self.api.snapshot()
        self.assertTrue(snap.town_tiers)
        for key in (primary, side):
            self.assertIsNone(locks.player[key])
            self.assertTrue(locks.same[key])
        self.lua.execute("""
            core:trigger_event('FactionTurnStart',{faction=function()
                return ai_town_owner('new_ai','wh_main_emp_empire') end})
            core:trigger_event('RegionFactionChangeEvent',{region=function()
                return {owning_faction=function() return ai_town_owner('revived','wh_dlc05_wef_wood_elves') end} end})
        """)
        self.assertTrue(locks.new_ai[primary])
        self.assertTrue(locks.revived[wood])
        self.api.clear()
        self.g.flush()
        self.assertTrue(self.api.snapshot().town_tiers)
        self.assertIsNone(locks.player[side])
        snap.town_tiers = False
        self.api.restore(snap, '全关')
        self.g.flush()
        self.assertTrue(self.api.snapshot().town_tiers)
        self.assertIsNone(locks.player[primary])
        self.api.strategic.town_tiers.installed = False
        self.g.saved.wh3pt_town_tiers_enabled = True
        self.api.start()
        self.assertFalse(self.api.snapshot().town_tiers)
        self.assertTrue(locks.player[primary])
        self.assertEqual(locks.player.wh_main_emp_wizards_1, 'native')
        self.assertEqual(locks.same.wh_main_emp_wizards_1, 'native')
        self.assertEqual(len(self.g.logs), 0, list(self.g.logs.values()))

    def test_installed_town_follows_human_control_not_faction_identity(self):
        self.lua.execute("""
            local first = cm:get_faction('player')
            local second = setmetatable({}, {__index=first})
            function second:name() return 'other' end
            active_human = 'player'
            function first:is_human() return self:name() == active_human end
            function cm:get_local_faction_name() return active_human end
            function cm:get_faction(name) return name=='player' and first or second end
            function cm:remove_effect_bundle(key,name) assert(name==active_human); bundles[key]=nil end
            world_factions={first,second}
        """)
        self.api.strategic.town_tiers.installed = True
        self.api.start()
        self.assertTrue(self.api.snapshot().town_tiers)
        k = 'wh3pt_m_wh_main_emp_wizards_1'
        self.assertIsNone(self.g.building_locks.player[k])
        self.assertIsNone(self.g.building_locks.other)
        self.lua.execute("core:trigger_event('FactionTurnStart',{faction=function() return world_factions[2] end})")
        self.assertTrue(self.g.building_locks.other[k])
        self.g.active_human = 'other'
        self.api.click('tab_内政')
        self.assertTrue(self.api.snapshot().town_tiers)
        self.assertTrue(self.g.building_locks.player[k])
        self.assertIsNone(self.g.building_locks.other[k])
        self.g.active_human = 'player'
        self.api.click('tab_总览')
        self.assertTrue(self.api.snapshot().town_tiers)
        self.assertTrue(self.g.building_locks.other[k])
        self.assertIsNone(self.g.building_locks.player[k])
        self.g.multiplayer = True
        with self.assertRaisesRegex(Exception, '单人战役'):
            self.api.snapshot()

    def town_lock_fixture(self, failure):
        self.g.town_failure = failure
        self.lua.execute("""
            local player=cm:get_faction('player')
            function player:culture() return 'wh_main_emp_empire' end
            local ai=setmetatable({}, {__index=player})
            function ai:name() return 'ai' end
            function ai:is_human() return false end
            world_factions={player,ai}
            building_locks={}
            town_calls,unlocks=0,0
            local add=cm.add_event_restricted_building_record_for_faction
            local remove=cm.remove_event_restricted_building_record_for_faction
            function cm:add_event_restricted_building_record_for_faction(k,n,r)
                town_calls=town_calls+1
                if town_failure=='first' and town_calls==1 then error('transient failure') end
                if town_failure==n and k=='wh3pt_m_wh_main_emp_wizards_1' then return false end
                add(self,k,n,r)
            end
            function cm:remove_event_restricted_building_record_for_faction(k,n)
                unlocks=unlocks+1
                remove(self,k,n)
            end
        """)
        self.api.start()

    def test_initial_town_lock_retry_covers_player_and_ai(self):
        self.town_lock_fixture('first')
        self.api.clear()
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        groups = self.api.strategic.town_tiers.locks
        for group in (groups['*'], groups.wh_main_emp_empire):
            for key in group.values():
                self.assertTrue(self.g.building_locks.player[key])
        self.assertIsNone(self.g.building_locks.ai)
        self.lua.execute("core:trigger_event('FactionTurnStart',{faction=function() return world_factions[2] end})")
        for group in (groups['*'], groups.wh_main_emp_empire):
            for key in group.values():
                self.assertTrue(self.g.building_locks.ai[key])
        self.assertEqual(self.g.unlocks, 0)

    def test_persistent_town_failure_does_not_block_other_factions_or_fake_clear(self):
        self.g.saved.wh3pt_town_tiers_enabled = True
        self.town_lock_fixture('player')
        key = 'wh3pt_m_wh_main_emp_wizards_1'
        self.assertIsNone(self.g.building_locks.player[key])
        self.lua.execute("core:trigger_event('FactionTurnStart',{faction=function() return world_factions[2] end})")
        self.assertTrue(self.g.building_locks.ai[key])
        self.api.click('tab_内政')
        self.assertIsNone(self.g.widgets.wh3pt_cmd_town_tiers)
        self.api.apply('attack', True, '43')
        self.api.clear()
        self.drain_income()
        self.assertIsNone(self.api.snapshot().features.attack)
        self.assertTrue(self.api.model.status_error)
        self.assertIn('小城建筑限制未完成', self.api.model.status)
        self.assertFalse(self.api.snapshot().town_tiers)
        self.g.town_failure = None
        self.api.clear()
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertTrue(self.g.building_locks.player[key])
        self.assertEqual(self.g.unlocks, 0)

    def test_town_unlock_waits_for_ai_lock_and_recovers(self):
        self.api.strategic.town_tiers.installed = True
        self.town_lock_fixture('ai')
        key = 'wh3pt_m_wh_main_emp_wizards_1'
        self.assertIsNone(self.g.building_locks.player[key])
        self.lua.execute("core:trigger_event('FactionTurnStart',{faction=function() return world_factions[2] end})")
        self.assertFalse(self.api.snapshot().town_tiers)
        unlocks_before = self.g.unlocks
        self.api.clear()
        self.drain_income()
        self.assertTrue(self.api.model.status_error)
        self.assertEqual(self.g.unlocks, unlocks_before)
        self.g.town_failure = None
        self.api.clear()
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertTrue(self.api.snapshot().town_tiers)
        self.assertTrue(self.g.building_locks.ai[key])
        self.assertIsNone(self.g.building_locks.player[key])

    def test_clear_retries_new_ai_missing_from_world_list(self):
        self.town_lock_fixture('revived')
        self.lua.execute("""
            local other=setmetatable({}, {__index=world_factions[2]})
            function other:name() return 'revived' end
            core:trigger_event('FactionTurnStart', {faction=function() return other end})
        """)
        self.api.clear()
        self.drain_income()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('revived', self.api.model.status)
        self.g.town_failure = None
        self.api.clear()
        self.drain_income()
        self.assertFalse(self.api.model.status_error)
        self.assertTrue(self.g.building_locks.revived.wh3pt_m_wh_main_emp_wizards_1)

    def test_town_unlock_failure_restricts_all_player_buildings_again(self):
        self.lua.execute("""
            local unlock = cm.remove_event_restricted_building_record_for_faction
            local calls = 0
            function cm:remove_event_restricted_building_record_for_faction(key,name)
                calls = calls + 1
                if calls == 3 then error('unlock rejected') end
                unlock(self,key,name)
            end
        """)
        self.api.strategic.town_tiers.installed = True
        self.api.start()
        self.assertTrue(any('unlock rejected' in str(s) for s in self.g.logs.values()))
        self.assertFalse(self.api.snapshot().town_tiers)
        for group in self.api.strategic.town_tiers.locks.values():
            for key in group.values():
                self.assertTrue(self.g.building_locks.player[key], key)

    def test_town_copies_keep_ritual_gates_and_ignore_other_performers(self):
        self.lua.execute("""
            nag_mortarchs_config={faction_key='player',locked_buildings_ritual={
                neferata='wh3_dlc29_nag_necropolis_military_melee_5'}}
            function give_ritual(human)
                core:trigger_event('RitualCompletedEvent',{
                    performing_faction=function()
                        if human then return cm:get_faction('player') end
                        return {is_null_interface=function() return false end, is_human=function() return false end}
                    end,
                    ritual=function() return {ritual_key=function() return 'neferata' end} end})
            end
        """)
        k = 'wh3pt_m_wh3_dlc29_nag_necropolis_military_melee_5'
        self.api.strategic.town_tiers.installed = True
        self.api.start()
        self.assertTrue(self.g.building_locks.player[k])
        self.g.give_ritual(False)
        self.assertTrue(self.g.building_locks.player[k])
        self.g.give_ritual(True)
        self.assertIsNone(self.g.building_locks.player[k])
        self.api.start()
        self.assertIsNone(self.g.building_locks.player[k])
        self.assertEqual(len(self.g.logs), 0, list(self.g.logs.values()))

    def test_mortarch_building_command_is_player_scoped_and_dispatches_native_unlock(self):
        self.api.click('tab_军队')
        self.assertIsNone(self.g.widgets['wh3pt_cmd_mortarch_buildings'])
        self.lua.execute("""
            local f=cm:get_faction('player')
            function f:name() return 'wh3_dlc29_nag_host_of_nagash' end
            nag_mortarchs_config={locked_buildings_ritual={
                wh3_dlc29_nag_mortarchs_neferata='wh3_dlc29_nag_necropolis_military_melee_5',
                wh3_dlc29_nag_mortarchs_walach='wh3_dlc29_nag_necropolis_military_cavalry_5'}}
            building_calls={}
            function cm:remove_event_restricted_building_record_for_faction(building,owner)
                assert(owner=='wh3_dlc29_nag_host_of_nagash');building_calls[building]=true
            end
        """)
        self.api.click('tab_内政');self.api.click('tab_军队')
        self.assertFalse(self.g.widgets['wh3pt_cmd_mortarch_buildings'].disabled)
        self.api.click('cmd_mortarch_buildings')
        self.assertEqual(len(list(self.g.building_calls.keys())),2)

    def test_manual_battle_preferences_do_not_affect_campaign_or_autoresolve(self):
        for key, value in [('attack', 50), ('range', 100), ('revive', 3)]:
            self.api.apply(key, True, str(value)); self.g.flush()
            self.assertEqual(self.api.read(self.feature(key)), (True, value))
            self.assertEqual(self.api.read_model(self.feature(key)), (False, None))
        self.lua.execute("core:trigger_event('PendingBattle', {})")
        self.assertIsNone(self.g.bundles['wh3pt_attack'])
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return true end})")
        self.assertIsNone(self.g.bundles['wh3pt_attack'])
        self.assertTrue(any('autoresolve: no combat' in msg for msg in self.g.logs.values()))
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
        self.assertEqual(self.api.read_model(self.feature('attack')), (True, 50))
        self.assertEqual(self.api.read_model(self.feature('range')), (True, 100))
        self.assertEqual(self.g.svr.wh3pt_revive_level, '3')
        self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
        self.assertEqual(self.api.read_model(self.feature('attack')), (False, None))
        self.assertEqual(self.api.read(self.feature('attack')), (True, 50))

    def test_vanguard_skips_only_player_assaults_and_keeps_the_preference(self):
        self.api.apply('vanguard', True, '1')
        self.api.apply('attack', True, '50')
        self.g.flush()
        self.lua.execute("""
            local function character(name)
                return {faction=function() return {name=function() return name end} end}
            end
            function fight(kind, siege, primary, reinforcing)
                local pb = {}
                function pb:siege_battle() return siege end
                function pb:battle_type() return kind end
                function pb:has_attacker() return primary ~= nil end
                function pb:attacker() return character(primary) end
                function pb:secondary_attackers()
                    return {num_items=function() return reinforcing and 2 or 0 end,
                        item_at=function(_,i) return character(i == 1 and reinforcing or 'ally') end}
                end
                function cm:model() return {pending_battle=function() return pb end} end
                core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})
            end
        """)
        vanguard = self.feature('vanguard')
        for kind, siege, primary, ally, expected in [
            ('settlement_standard', True, 'player', None, False),
            ('land_normal', False, 'player', None, True),
            ('settlement_standard', True, 'ally', 'player', False),
            ('settlement_standard', True, 'enemy', 'other', True),
            ('settlement_sally', True, 'player', None, True),
            ('settlement_unfortified', True, 'player', None, True),
            ('settlement_standard', False, 'player', None, True),
            ('unknown', True, 'player', None, True),
        ]:
            with self.subTest(kind=kind, siege=siege, primary=primary, ally=ally):
                self.g.fight(kind, siege, primary, ally)
                self.assertEqual(self.api.read_model(vanguard), (True, 1) if expected else (False, None))
                self.assertEqual(self.g.svr.wh3pt_vanguard_status, 'applied' if expected else 'skipped_assault')
                self.assertEqual(self.api.read_model(self.feature('attack')), (True, 50))
                self.assertEqual(self.api.read(vanguard), (True, 1))
                self.lua.execute("core:trigger_event('BattleCompleted', {})")
                self.assertIsNone(self.g.bundles.wh3pt_vanguard)
        self.api.apply('vanguard', False, None)
        self.g.fight('settlement_standard', True, 'player', None)
        self.assertEqual(self.g.svr.wh3pt_vanguard_status, 'off')
        self.assertIsNone(self.g.bundles.wh3pt_vanguard)

    def test_campaign_magic_switches_publish_only_for_manual_battle(self):
        for key in ('battle_magic', 'battle_cooldown'):
            self.api.apply(key, True, '1')
            self.assertEqual(self.api.read(self.feature(key)), (True, 1))
            self.assertIsNone(self.g.bundles['wh3pt_' + key])
        self.api.start()  # saved preferences survive rebuilding the campaign panel
        self.assertEqual(self.api.read(self.feature('battle_magic')), (True, 1))
        self.api.click('open'); self.api.click('tab_战斗')
        for key in ('battle_magic', 'battle_cooldown'):
            self.assertIsNotNone(self.g.widgets['wh3pt_toggle_' + key])
        self.api.click('toggle_battle_magic')
        self.assertEqual(self.api.read(self.feature('battle_magic')), (False, None))
        self.api.click('toggle_battle_magic')
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return true end})")
        self.assertFalse(self.g.svr.wh3pt_magic_pending)
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
        self.assertTrue(self.g.svr.wh3pt_magic_pending)
        self.assertEqual(self.g.svr.wh3pt_magic_owner, 'player')
        self.assertTrue(self.g.svr.wh3pt_magic_enabled)
        self.assertTrue(self.g.svr.wh3pt_cooldown_enabled)
        self.assertFalse(self.g.svr.wh3pt_silence_enabled)
        self.assertIsNone(self.g.bundles['wh3pt_battle_magic'])
        self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
        self.assertFalse(self.g.svr.wh3pt_magic_pending)
        self.api.apply('battle_magic', False, None)
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
        self.assertFalse(self.g.svr.wh3pt_magic_enabled)
        self.assertTrue(self.g.svr.wh3pt_cooldown_enabled)

    def test_army_refresh_player_toggle_and_bar_resolution(self):
        from tests.test_faction import MOCK, HUMAN
        self.lua.execute(MOCK)
        definition = self.feature('army_refresh')
        begin = "core:trigger_event('BattleBeingFought',{is_autoresolved=function() return false end})"
        for faction in ('wh3_dlc25_nur_tamurkhan', 'wh3_main_dae_daemon_prince',
                        'wh2_main_skv_clan_skryre', 'wh3_main_tze_oracles_of_tzeentch',
                        'wh2_main_def_naggarond', 'wh2_dlc09_tmb_exiles_of_nehek','wh3_dlc29_nag_host_of_nagash'):
            with self.subTest(faction=faction):
                self.g.mock_faction(faction, HUMAN[faction])
                self.api.start()
                self.api.click('open')
                self.api.click('tab_战斗')
                self.assertEqual(self.api.read(definition), (False, None))
                expected = {'wh3pt_army_recharge': -100, 'wh3pt_army_uses': 999, 'wh3pt_quick_enable': 1}
                bar = {'wh3_dlc25_nur_tamurkhan': 'nur', 'wh3_main_tze_oracles_of_tzeentch': 'tze'}.get(faction)
                if bar:
                    expected['wh3pt_bar_' + bar] = 1
                if '_def_' in faction:
                    expected['wh3pt_early_def'] = 1
                if '_tmb_' in faction or '_nag_' in faction:
                    expected['wh3pt_early_tmb'] = 1
                self.assertIn('10%' if bar else '快速充能', self.g.widgets.wh3pt_info_army_refresh.text)
                self.api.click('toggle_army_refresh')
                self.assertEqual(self.api.read(definition), (True, 1))
                self.assertIsNone(self.g.bundles.wh3pt_army_refresh)
                self.lua.execute("core:trigger_event('BattleBeingFought',{is_autoresolved=function() return true end})")
                self.assertIsNone(self.g.bundles.wh3pt_army_refresh)
                self.lua.execute(begin)
                self.assertFalse(self.g.svr.wh3pt_cooldown_enabled)
                self.assertTrue(self.g.svr.wh3pt_quick_enabled)
                self.assertFalse(self.g.svr.wh3pt_quick_prepared)
                self.assertIsNone(self.g.bundles.wh3pt_army_standby)
                self.assertEqual(self.g.svr.wh3pt_quick_fixed, bool(bar))
                bundle = self.g.bundles.wh3pt_army_refresh
                self.assertEqual({e.key(e): e.value(e) for e in bundle.entries.values()}, expected)
                self.assertTrue(all(e.scope(e) == 'faction_to_force_own' for e in bundle.entries.values()))
                self.assertEqual(self.api.read_model(definition), (True, 1))
                self.lua.execute("core:trigger_event('BattleCompleted', {})")
                self.assertIsNone(self.g.bundles.wh3pt_army_refresh)
                self.assertFalse(self.g.svr.wh3pt_quick_enabled)
                self.api.click('toggle_army_refresh')
                self.lua.execute("core:trigger_event('BattleBeingFought',{is_autoresolved=function() return true end})")
                self.assertIsNone(self.g.bundles.wh3pt_army_standby)
                self.lua.execute(begin)
                self.assertIsNone(self.g.bundles.wh3pt_army_refresh)
                self.assertFalse(self.g.svr.wh3pt_quick_enabled)
                self.assertFalse(self.g.svr.wh3pt_quick_fixed)
                self.assertTrue(self.g.svr.wh3pt_quick_prepared)
                self.assertEqual(self.api.read(definition), (False, None))
                standby={'wh3pt_quick_enable':1,'wh3pt_repeat_enable':1}
                standby.update({k:v for k,v in expected.items() if k.startswith('wh3pt_early_')})
                entries=self.g.bundles.wh3pt_army_standby.entries
                self.assertEqual({e.key(e): e.value(e) for e in entries.values()}, standby)
                self.assertTrue(all(e.scope(e)=='faction_to_force_own' for e in entries.values()))
                self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
                self.assertIsNone(self.g.bundles.wh3pt_army_standby)
                self.assertFalse(self.g.svr.wh3pt_quick_prepared)

    def test_army_standby_rejection_keeps_other_modifiers(self):
        from tests.test_faction import MOCK, HUMAN
        self.lua.execute(MOCK)
        name='wh3_dlc25_nur_tamurkhan'
        self.g.mock_faction(name,HUMAN[name])
        self.api.start()
        self.api.apply('attack',True,'50')
        self.lua.execute("""
            local apply=cm.apply_custom_effect_bundle_to_faction
            function cm:apply_custom_effect_bundle_to_faction(b,f)
                if b:key()=='wh3pt_army_standby' then
                    attempted=true
                    table.remove(b.entries,2)
                end
                apply(self,b,f)
            end
            core:trigger_event('BattleBeingFought',{is_autoresolved=function() return false end})
        """)
        self.assertTrue(self.g.attempted)
        self.assertIsNone(self.g.bundles.wh3pt_army_standby)
        self.assertFalse(self.g.svr.wh3pt_quick_prepared)
        self.assertTrue(self.g.svr.wh3pt_magic_pending)
        self.assertIsNotNone(self.g.bundles.wh3pt_attack)

    def test_army_refresh_rejects_incomplete_bundle_and_nonhuman(self):
        from tests.test_faction import MOCK, HUMAN
        self.lua.execute(MOCK)
        name = 'wh3_dlc25_nur_tamurkhan'
        self.g.mock_faction(name, HUMAN[name])
        self.api.start()
        self.api.apply('army_refresh', True, '1')
        self.lua.execute("""
            local apply = cm.apply_custom_effect_bundle_to_faction
            function cm:apply_custom_effect_bundle_to_faction(b,f)
                if b:key() == 'wh3pt_army_refresh' then
                    attempts = (attempts or 0)+1
                    for i,e in ipairs(b.entries) do
                        if e:key() == 'wh3pt_bar_nur' then table.remove(b.entries,i);break end
                    end
                end
                apply(self,b,f)
            end
            function start_manual()
                core:trigger_event('BattleBeingFought',{is_autoresolved=function() return false end})
            end
            start_manual()
        """)
        self.assertEqual(self.g.attempts, 1)
        self.assertIsNone(self.g.bundles.wh3pt_army_refresh)
        self.assertFalse(self.g.svr.wh3pt_magic_pending)
        self.lua.execute("multiplayer=true; start_manual(); multiplayer=false")
        self.lua.execute("cm:get_faction(actor_key).is_human=function() return false end; start_manual()")
        self.assertEqual(self.g.attempts, 1)

    def test_army_refresh_tables_are_additive_and_exclude_unit_summon_upgrades(self):
        import army_refresh as ar
        from shop_addon import decode_loc
        from database import fields_of
        from collections import defaultdict
        native, private = defaultdict(list), {}
        for path, blob in read_pack(Path(GAME)/'data/db.pack',
                                     lambda n: n.startswith('db\\') and n.split('\\')[1] in ar.SOURCE_TABLES).items():
            table = path.split('\\')[1]
            native[table].extend(decode(table, blob)[1])
        for name, data in self.sources.items():
            if not name.endswith('\\wh3pt_army'):
                continue
            table = name.split('\\')[1]
            ver, rows = decode(table, data)
            keys = [f['name'] for f in fields_of(table, ver) if f.get('is_key')]
            self.assertTrue(keys, table)
            def primary(items):
                return {tuple(r[k] for k in keys) for r in items}
            self.assertEqual(len(primary(rows)), len(rows), table)
            self.assertFalse(primary(rows) & primary(native[table]), table)
            private[table] = rows
        self.assertEqual(set(private), ar.BAR_TABLES - {ar.FACTIONS})
        self.assertFalse(any('battle_secondary_currency_sources' in name for name in self.files))
        abilities = {r['army_special_ability']: r['unit_special_ability'] for r in native[ar.ARMY]}
        special = {r['key']: r for r in native[ar.SPECIAL]}
        ui = {r['key']: r for r in native[ar.UNIT]}
        groups = defaultdict(set)
        for row in private[ar.BONUS]:
            groups[row['effect'], row['bonus_value_id']].add(row['force_ability'])
        self.assertEqual(set(groups), {(ar.CD, 'recharge_mod'), (ar.USES, 'uses_mod')} |
                         {('wh3pt_bar_'+r, b) for r in ar.BARS for b in ('disable','enable')})
        cd, uses = groups[ar.CD, 'recharge_mod'], groups[ar.USES, 'uses_mod']
        self.assertGreater(len(cd), 180)
        self.assertGreater(len(uses), 150)
        self.assertTrue({'wh3_dlc25_army_abilities_pandemicium','wh2_main_army_abilities_the_menace_below'} <= cd & uses)
        summon_upgrades = {
            k for k, row in abilities.items()
            if ui[row]['is_unit_upgrade'] and special[row]['spawned_unit']
        }
        self.assertFalse(summon_upgrades & (cd | uses))
        self.assertTrue({'wh2_dlc16_army_abilities_roused_to_wrath_3',
                         'wh3_dlc23_army_abilities_blood_and_fireborn'} <= summon_upgrades)
        for key in uses | cd:
            v = special[abilities[key]]
            self.assertFalse(v['passive'] or ui[abilities[key]]['is_hidden_in_ui'] or '_qb' in key)
            self.assertEqual(key in uses, v['num_uses'] > 0)
            self.assertEqual(key in cd, v['recharge_time'] > 0)
        prices = {r['item_type']: r['cost_value'] for r in private[ar.COST]}
        clones = {r['key']: r for r in private[ar.SPECIAL]}
        self.assertEqual(len(prices), 15)
        self.assertEqual(set(clones), set(prices))
        self.assertEqual(set(clones), {r['army_special_ability'] for r in private[ar.ARMY]})
        self.assertEqual(set(clones), {r['key'] for r in private[ar.UNIT] if r['requires_effect_enabling']})
        names = dict((k, v) for k,v,_ in decode_loc(self.files[r'text\db\wh3pt_army.loc']))
        rosters = defaultdict(set)
        for r in native[ar.FACTIONS]:
            if not r['is_hidden_in_ui']:
                rosters[r['faction']].add(r['army_special_ability'])
        for faction, group in self.feature('army_refresh').charge_by_faction.items():
            self.assertEqual(rosters[faction], groups[group, 'disable'])
            self.assertEqual(len(rosters[faction]), 3)
        for race, suffixes in ar.BARS.items():
            group = 'wh3pt_bar_' + race
            for i, suffix in enumerate(suffixes,1):
                clone = group + '_' + str(i)
                key = next(k for k in groups[group, 'disable'] if k.endswith('_' + suffix))
                self.assertIn(clone, groups[group, 'enable'])
                self.assertTrue(names['unit_abilities_onscreen_name_'+clone])
                self.assertEqual(prices[clone], 10*i)
                self.assertEqual(clones[clone], dict(special[abilities[key]], key=clone,
                                                     unique_id=clones[clone]['unique_id'], recharge_time=0))
                for tab, field in ar.LINKS.items():
                    self.assertEqual([v for v in private[tab] if v[field]==clone],
                                     [dict(r, **{field:clone}) for r in native[tab] if r[field]==key])
        ids = [r['unique_id'] for n,b in self.files.items() if n.startswith('db\\')
               and n.split('\\')[1] in (ar.SPECIAL, ar.ARMY) for r in decode(n.split('\\')[1],b)[1]]
        self.assertEqual(len(ids),len(set(ids)))
        self.assertFalse(set(ids) & {r['unique_id'] for t in (ar.SPECIAL,ar.ARMY) for r in native[t]})

    def test_enemy_silence_is_published_to_the_manual_battle(self):
        battle = "core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})"
        self.api.apply('battle_silence', True, '1')
        self.assertIsNone(self.g.bundles['wh3pt_battle_silence'])
        self.lua.execute(battle)
        self.assertTrue(self.g.svr.wh3pt_silence_enabled)
        self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
        self.api.apply('battle_silence', False, None)
        self.lua.execute(battle)
        self.assertFalse(self.g.svr.wh3pt_silence_enabled)

    def test_the_commander_is_switched_on_from_the_campaign(self):
        battle = "core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})"
        self.api.apply('battle_general', True, '1')
        self.assertIsNone(self.g.bundles['wh3pt_battle_general'])
        self.lua.execute(battle)
        self.assertTrue(self.g.svr.wh3pt_general_enabled)
        self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
        self.api.apply('battle_general', False, None)
        self.lua.execute(battle)
        self.assertFalse(self.g.svr.wh3pt_general_enabled)

    def test_battle_script_in_the_pack_loads_with_the_commander_and_its_tables(self):
        script = self.files['script\\battle\\mod\\wh3pt_battle.lua'].decode('utf-8')
        lua = LuaRuntime(unpack_returned_tuples=True)
        module = lua.execute(script)
        self.assertIsNotNone(module.new)
        data = script[script.index('local GENERAL_DATA = ') + len('local GENERAL_DATA = '):]
        table = lua.eval('function(s) return loadstring("return " .. s)() end')(data[:data.index('\n')])
        self.assertGreater(sum(1 for _ in table.units), 2000)
        self.assertGreater(sum(1 for _ in table.abilities), 1000)
        self.assertEqual(table.uses[1], 'heal')
        self.assertEqual(table.flags.ranged, 1)

    def test_battle_script_carries_the_summons_of_the_installed_game(self):
        script = self.files['script\\battle\\mod\\wh3pt_battle.lua'].decode('utf-8')
        self.assertTrue(script.startswith('local ENEMY_SUMMONS = '))
        table = self.lua.eval('function(s) return loadstring("return " .. s)() end')(
            script[len('local ENEMY_SUMMONS = '):script.index('\n')])
        # A passive raising units when its owner falls, and an army ability's summon.
        self.assertTrue(table.passives['wh2_dlc11_unit_passive_abandon_ship'])
        self.assertTrue(table.units['wh2_main_lzd_cav_cold_ones_feral_0'])
        # A transformation is the caster itself and must never be treated as a summon.
        self.assertIsNone(table.units['wh2_dlc14_def_cha_malus_darkblade_tzarkan_0'])

    def test_perfect_vigour_is_published_to_the_manual_battle(self):
        battle = "core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})"
        self.api.apply('vigour', True, '1'); self.g.flush()
        self.lua.execute(battle)
        self.assertTrue(self.g.svr.wh3pt_vigour_enabled)
        self.assertTrue(self.g.svr.wh3pt_magic_pending)
        self.assertEqual(self.api.read_model(self.feature('vigour')), (True, 1))
        self.lua.execute("core:trigger_event('BattleConflictFinished', {})")
        self.api.apply('vigour', False, None); self.g.flush()
        self.lua.execute(battle)
        self.assertFalse(self.g.svr.wh3pt_vigour_enabled)

    def test_all_manual_features_commit_and_cleanup_through_campaign_events(self):
        for definition in self.api.catalog.values():
            if not definition.manual_battle:
                continue
            with self.subTest(feature=definition.id):
                self.api.apply(definition.id, True, str(definition.default))
                self.assertEqual(self.api.read_model(definition), (False, None))
                self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return true end})")
                self.assertEqual(self.api.read_model(definition), (False, None))
                self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
                if not definition.battle_setting:
                    self.assertEqual(self.api.read_model(definition), (True, definition.default))
                self.lua.execute("core:trigger_event('BattleCompleted', {})")
                self.assertEqual(self.api.read_model(definition), (False, None))
                self.assertEqual(self.api.read(definition), (True, definition.default))
                self.api.apply(definition.id, False, None)

    def test_manual_settings_work_with_campaign_timers_paused(self):
        self.api.apply('attack', True, '50')
        self.assertIn('已保存', self.g.widgets['wh3pt_status'].text)
        self.api.apply('attack', False, None)  # no flush: pre-battle timers paused
        self.assertIn('已关闭', self.g.widgets['wh3pt_status'].text)
        self.api.apply('range', True, '100')
        self.assertEqual(self.api.read(self.feature('range')), (True, 100))
        self.assertEqual(self.api.read_model(self.feature('range')), (False, None))
        self.api.command('preset_battle', '1')
        self.api.apply('attack', False, None)  # the all-battle preset also finishes synchronously
        self.assertEqual(self.api.read(self.feature('attack')), (False, None))

    def test_manual_migration_preserves_old_values_and_does_not_reenable_disabled(self):
        self.lua.execute('''
            saved.wh3pt_player_attack_manual_enabled=nil
            local b=cm:create_new_custom_effect_bundle('wh3pt_attack')
            b:add_effect('wh_main_effect_force_stat_melee_attack','faction_to_force_own',77)
            cm:apply_custom_effect_bundle_to_faction(b,cm:get_faction('player'))
        ''')
        self.api.start()
        self.assertEqual(self.api.read(self.feature('attack')), (True, 77))
        self.assertEqual(self.api.read_model(self.feature('attack')), (False, None))
        self.api.apply('attack', False, None); self.g.flush()
        self.api.start()
        self.assertEqual(self.api.read(self.feature('attack')), (False, None))

    def test_manual_begin_rolls_back_native_failure_and_unknown_decision(self):
        self.api.apply('attack', True, '50'); self.g.flush()
        self.g.ignore_apply = True
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
        self.assertIsNone(self.g.bundles['wh3pt_attack'])
        self.assertTrue(any('手动战斗加成回读失败' in msg for msg in self.g.logs.values()))
        self.g.ignore_apply = False
        self.lua.execute("core:trigger_event('BattleBeingFought', {})")
        self.assertIsNone(self.g.bundles['wh3pt_attack'])

    def test_campaign_bonuses_survive_manual_battle_cleanup(self):
        self.api.apply('growth', True, '500'); self.g.flush()
        self.api.apply('ward', True, '33'); self.g.flush()
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return false end})")
        self.api.start()  # loading/reloading after a battle must remove transient bonuses
        self.assertEqual(self.api.read_model(self.feature('ward')), (False, None))
        self.assertEqual(self.api.read(self.feature('ward')), (True, 33))
        self.assertEqual(self.api.read_model(self.feature('growth')), (True, 500))

    def test_reopen_preserves_effects_but_saved_ui_cannot_fake_active_state(self):
        self.api.apply('order',True,'45'); self.g.flush()
        self.api.start()
        self.assertEqual(self.api.read(self.feature('order')),(True,45))
        self.g.bundles['wh3pt_order']=None
        self.api.start()
        self.assertEqual(self.api.read(self.feature('order')),(False,None))
        self.g.multiplayer=True
        with self.assertRaisesRegex(Exception,'单人'): self.api.apply('order',True,'45')

    def selected_skill_fixture(self):
        self.lua.execute("""
            local ch=characters[1]
            local read=common.get_context_value
            node={Level=1,TotalLevels=6,Status='active',Key='safe',IsBackgroundSkill=false,Indent=1,Tier=1}
            pts=1; restores=0; paid=0; removed=0
            function ch:character_details() return ch end
            function ch:rank() return 8 end
            function common.get_context_value(kind,cqi,expr)
                if kind~='CcoCampaignCharacter' or cqi~=101 then return read(kind,cqi,expr) end
                if expr=='SkillPointsAvailable' then return pts end
                if expr=='HasUncommitedSkills' then return false end
                if expr=='IsPlayerCharacter' then return true end
                if expr=='SkillList.Size' then return 1 end
                if expr=='SkillList.At(0).NextLevelContext.IsLocked' then return false end
                return node[expr:match('^SkillList%.At%(0%)%.(.+)$')]
            end
            function cm:character_details_add_skill_point(cd,key)
                assert(cd==ch and key==node.Key)
                restores=restores+1
                cm:callback(function() node.Level=node.Level+1 end,0.1)
            end
            function cm:add_skill(c,key,ignore_requirements,ignore_points)
                assert(c==ch and key==node.Key)
                if ignore_points then
                    assert(ignore_requirements)
                    cm:callback(function() node.Level=node.Level+1 end,0.1)
                    return
                end
                paid=paid+1; node.Level=node.Level+1; pts=pts-1
            end
            function cm:remove_skill_point(lookup,key,refund)
                assert(lookup=='character_cqi:101' and key==node.Key)
                removed=removed+1; node.Level=node.Level-1
                if refund then pts=pts+1 end
            end
            core:trigger_event('CharacterSelected',{character=function() return ch end})
        """)

    def test_selected_skill_adjustment_excludes_respec_and_auto_picks_during_readback(self):
        self.selected_skill_fixture()
        self.api.command('skill_points', '3')
        with self.assertRaisesRegex(Exception, '核对'):
            self.api.command('respec_skills')
        self.api.auto_skills().toggle(True)
        self.api.auto_skills().check()
        self.drain_income()
        self.assertEqual((self.g.pts, self.g.node.Level, self.g.paid), (3, 1, 0))
        self.assertIn('设为 3 点', self.api.model.status)
        self.api.command('respec_skills')
        self.assertTrue(self.api.auto_skills().busy(101))
        self.api.auto_skills().check()
        self.drain_income()
        self.assertFalse(self.api.auto_skills().busy(101))
        self.assertEqual((self.g.pts, self.g.node.Level, self.g.paid), (4, 0, 0))
        self.assertIn('退还 1 点', self.api.model.status)

    def test_selected_skill_pending_recovery_runs_once_on_campaign_restart(self):
        self.selected_skill_fixture()
        self.lua.execute("""
            node.Level=2; node.TotalLevels=3
            saved.wh3pt_player_skill_recovery_v1='101|wh_main_emp_lord|safe|3|3|1'
        """)
        self.api.start()
        self.drain_income()
        self.assertFalse(self.api.auto_skills().busy(101))
        self.assertEqual((self.g.node.Level, self.g.pts, self.g.restores, self.g.removed), (3, 1, 1, 0))
        self.assertEqual(self.g.saved.wh3pt_player_skill_recovery_v1, '')

    def test_selected_commands_reject_missing_ineligible_and_stale_targets(self):
        def assert_rejected():
            for command,value in [('move_selected','1'),('xp_selected','10000'),('skill_points','10')]:
                with self.subTest(command=command):
                    with self.assertRaisesRegex(Exception,'请先选中我方在役领主或英雄'):
                        self.api.command(command,value)
                    self.assertEqual(len(self.g.replenished_characters),0)
                    self.assertEqual(len(list(self.g.character_xp.keys())),0)

        assert_rejected()
        for index in (3,4):  # Wounded character and settlement garrison.
            self.lua.execute(f"core:trigger_event('CharacterSelected', {{character=function() return characters[{index}] end}})")
            assert_rejected()
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[2] end}); characters={characters[1],characters[3],characters[4]}")
        assert_rejected()

    def test_selected_commands_only_mutate_valid_target_and_clear_foreign_selection(self):
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[2] end})")
        self.api.command('move_selected','1')
        self.assertEqual(list(self.g.replenished_characters.values()),['character_cqi:102'])
        self.api.command('xp_selected','10000')
        self.assertIsNone(self.g.character_xp['character_cqi:101'])
        self.assertEqual(self.g.character_xp['character_cqi:102'],10000)
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return {is_null_interface=function() return false end,faction=function() return {is_null_interface=function() return false end,name=function() return 'enemy' end} end} end})")
        for command,value in [('move_selected','1'),('xp_selected','10000'),('skill_points','10')]:
            with self.assertRaisesRegex(Exception,'请先选中我方在役领主或英雄'):
                self.api.command(command,value)
        self.assertEqual(list(self.g.replenished_characters.values()),['character_cqi:102'])
        self.assertEqual(self.g.character_xp['character_cqi:102'],10000)

    def test_deselecting_or_picking_a_settlement_clears_the_selected_target(self):
        for event in ('CharacterDeselected','SettlementSelected'):
            with self.subTest(event=event):
                self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[1] end})")
                self.lua.execute(f"core:trigger_event('{event}', {{}})")
                for command,value in [('move_selected','1'),('xp_selected','10000'),('skill_points','10')]:
                    with self.assertRaisesRegex(Exception,'请先选中我方在役领主或英雄'):
                        self.api.command(command,value)
                with self.assertRaisesRegex(Exception,'请先选中我方军队'):
                    self.api.command('unit_rank','9')
        self.assertEqual(len(self.g.replenished_characters),0)
        self.assertEqual(len(list(self.g.character_xp.keys())),0)

    # ---- Scale-robust layout -------------------------------------------------
    def populate(self):
        for key,value in [('vigour','1'),('unbreakable','1'),('healing','3'),('ward','45'),('attack','35'),
                          ('defence','20'),('order','50'),('growth','500'),('movement','100'),('upkeep','50'),
                          ('vanguard','1'),('attrition','1'),('armour','100'),('speed','20')]:
            self.api.apply(key,True,value); self.g.flush()
        self.api.click('fav_ward'); self.api.click('fav_order')
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[2] end})")

    def show(self,view):
        api=self.api
        if view=='collapsed':
            api.click('tab_总览'); api.click('collapse')
        elif view=='生成角色':
            api.click('tab_军队'); api.click('spawn_open')
        elif view=='sheet':
            api.click('tab_总览'); api.click('rail_count')
        elif view=='preset':
            api.click('tab_总览'); api.click('cmd_preset_campaign')
        elif view=='scale':
            api.click('tab_内政'); api.click('ui_scale')
        elif view=='search':
            api.click('tab_内政'); api.click('search_open')
        elif view=='favs':
            api.click('tab_战斗'); api.click('favourites_only')
        else:
            api.click('tab_'+view)

    def live(self):
        return [w for w in self.g.widgets.values() if w.id!='root' and not w.dead]

    def list_rows(self):
        return {w.id[len('wh3pt_row_'):] for w in self.live()
                if w.id.startswith('wh3pt_row_') and not w.id.startswith('wh3pt_row_section_')}

    def in_list(self,w):
        """List content scrolls and is clipped, so it may lie beyond the panel."""
        parent=w.parent
        while parent:
            if parent.id=='wh3pt_list': return True
            parent=parent.parent
        return False

    def descendants(self,w):
        for c in w.children.values():
            if not c.dead:
                yield c
                yield from self.descendants(c)

    def assert_layout(self,width,height,ts,ctx):
        g=self.g
        layout=self.api.layout()
        for w in self.live():
            self.assertIsInstance(w.text,str,(ctx,w.id))
            if self.in_list(w): continue
            self.assertGreaterEqual(w.x,0,(ctx,w.id)); self.assertGreaterEqual(w.y,0,(ctx,w.id))
            self.assertLessEqual(w.x+w.w,width,(ctx,w.id)); self.assertLessEqual(w.y+w.h,height,(ctx,w.id))
        panel=g.widgets['wh3pt_panel']
        self.assertTrue(panel.visible,ctx)
        clip=next((w for w in self.live() if w.id=='list_clip'),None)
        for w in self.descendants(panel):
            if self.in_list(w):
                if w.parent is not None and w.id.startswith('wh3pt_') and w.id!='wh3pt_list_content':
                    self.assertGreaterEqual(w.x,clip.x,(ctx,w.id))
                    self.assertLessEqual(w.x+w.w,clip.x+clip.w,(ctx,w.id))
                continue
            self.assertGreaterEqual(w.x,panel.x,(ctx,w.id)); self.assertGreaterEqual(w.y,panel.y,(ctx,w.id))
            self.assertLessEqual(w.x+w.w,panel.x+panel.w,(ctx,w.id))
            self.assertLessEqual(w.y+w.h,panel.y+panel.h,(ctx,w.id))
        for w in self.live():
            if w.template in ('ui/wh3pt/label','ui/wh3pt/button') and w.text:
                font=g.font_px_of(w)
                self.assertLessEqual(g.measure_text(w.text,font),w.w+0.01,(ctx,w.id,w.text,w.state))
                if not layout.clamped:
                    # Unclamped: geometry follows the calibrated scale, so the
                    # rendered line height fits too.
                    self.assertLessEqual(font*1.25*ts,w.h+1,(ctx,w.id,w.text))
                if w.template=='ui/wh3pt/button':
                    self.assertGreaterEqual(w.h,24*min(layout.scale,1.0)-0.5,(ctx,w.id))

    def test_character_spawn_search_confirmation_and_readback(self):
        self.lua.execute("""
            local f=cm:get_faction('player')
            function f:has_home_region() return true end
            function f:home_region() return {name=function() return 'capital' end} end
            local map={wh_main_emp_lord='wh_main_emp_cha_general_0',wh_main_emp_captain='wh_main_emp_cha_captain_0'}
            local prev=common.get_context_value
            common.get_context_value=function(kind,key,prop)
                if kind=='CcoAgentSubtypeRecord' and prop=='AssociatedUnitOverride.Key' then return map[key] end
                return prev(kind,key,prop)
            end
            created=0
            local function add(kind,key)
                created=created+1
                local id=500+created
                local ch={cqi=function() return id end, faction=function() return f end,
                    military_force=function() return characters[1]:military_force() end,
                    character_type=function(_,t) return t==kind end,character_subtype_key=function() return key end,
                    has_military_force=function() return kind=='general' end, is_wounded=function() return false end,
                    is_null_interface=function() return false end}
                table.insert(characters,ch)
                return ch
            end
            function cm:create_force_with_general(owner,army,region,x,y,kind,key,a,b,c,d,leader,cb)
                assert(owner=='player' and army=='' and region=='capital' and x==250 and y==350)
                assert(kind=='general' and key=='wh_main_emp_lord' and leader==false)
                local ch=add(kind,key)
                self:callback(function() cb(ch:cqi()) end,0.1)
            end
            characters[1].has_region=function() return true end
            characters[1].region=function() return f:home_region() end
            function cm:create_agent(owner,kind,key,x,y,no_select)
                assert(owner=='player' and kind=='champion' and key=='wh_main_emp_captain' and no_select)
                assert(x==202 and y==302)
                return add(kind,key)
            end
        """)
        self.api.click('open')
        self.show('生成角色')
        for i, (key, query) in enumerate([('wh_main_emp_lord','帝国将军'), ('wh_main_emp_captain','EMP_CAPTAIN')]):
            if i:
                self.api.model.selected_cqi=101
                self.api.click('spawn_filter_4')
            self.g.widgets['wh3pt_search'].SetStateText(self.g.widgets['wh3pt_search'],query)
            self.api.click('search_go')
            make='spawn_make_'+key
            self.assertFalse(self.g.widgets['wh3pt_'+make].dead)
            self.api.click(make)
            self.assertEqual(self.g.created,i)
            self.api.click(make)
            self.api.click(make)
            self.g.flush()
            self.assertEqual(self.g.created,i+1,list(self.g.logs.values()))
            self.assertIn('已生成',self.api.model.status)
        self.api.click('spawn_back')
        self.assertIsNone(self.api.views.ui.spawn)
        self.assertFalse(self.g.widgets['wh3pt_spawn_open'].dead)

    def test_layout_bounds_and_text_fit_at_resolutions_and_text_scales(self):
        self.populate()
        self.api.click('open')
        for width,height in RESOLUTIONS:
            for ts in TEXT_SCALES:
                self.g.screen_width=width; self.g.screen_height=height; self.g.text_scale=ts
                self.api.start()
                layout=self.api.layout()
                expected=min(ts,(width-32)/520,(height-28)/678)
                self.assertAlmostEqual(layout.scale,expected,3)
                self.assertEqual(layout.clamped,expected<ts-0.001)
                self.assertEqual(self.g.widgets['wh3pt_panel'].w,round(520*layout.scale))
                for view in VIEWS:
                    with self.subTest(res=(width,height),text_scale=ts,view=view):
                        self.show(view)
                        self.assert_layout(width,height,ts,(width,height,ts,view))
                        if view=='collapsed': self.api.click('collapse_rail')
        self.assertEqual(len(self.g.logs),0)

    def test_calibration_and_fitting_keep_states_and_utf8(self):
        self.g.text_scale=1.5
        self.api.start(); self.api.click('open')
        self.assertEqual(self.api.layout().scale,1.5)
        self.assertEqual(self.api.layout().probe_w,210)
        self.assertEqual(self.g.widgets['wh3pt_tab_总览'].state,'selected')
        self.assertEqual(self.g.widgets['wh3pt_panel'].w,780)
        # Clamped extreme: fonts step down, long text is truncated on UTF-8
        # boundaries with an ellipsis and never exceeds its component.
        self.g.screen_width,self.g.screen_height,self.g.text_scale=1280,720,2.0
        self.api.start(); self.api.click('tab_内政')
        self.assertTrue(self.api.layout().clamped)
        cut=[w for w in self.live() if w.text.endswith('…')]
        self.assertTrue(cut)
        self.assertTrue(any(w.state.endswith('_sm') for w in self.live() if w.template=='ui/wh3pt/label'))
        for w in cut:
            self.assertIsInstance(w.text,str)
            self.assertNotIn('\ufffd',w.text)
        self.assertEqual(self.g.widgets['wh3pt_tab_内政'].state.replace('_sm',''),'selected')
        action = self.g.widgets['wh3pt_cmd_settlement_level']
        self.assertTrue(action.text)
        self.assertGreaterEqual(action.h + 1, 12 * 1.25 * self.g.text_scale)

    def test_missing_text_dimensions_and_resolution_apis_fall_back(self):
        self.lua.execute('text_dimensions_enabled=false; core.get_screen_resolution=nil')
        self.populate()
        self.api.start(); self.api.click('open')
        self.assertIsNone(self.g.widgets['wh3pt_panel'].TextDimensions)
        layout=self.api.layout()
        self.assertEqual(layout.scale,1)
        self.assertIsNone(layout.probe_w)
        for view in VIEWS:
            with self.subTest(view=view):
                self.show(view)
                self.assert_layout(1920,1080,1.0,('no-measure',view))
                if view=='collapsed': self.api.click('collapse_rail')
        # Estimated fitting still truncates the long status line.
        self.g.ignore_apply=True
        self.api.apply('research',True,'50'); self.g.flush()
        status=self.g.widgets['wh3pt_status']
        self.assertTrue(status.text.startswith('失败：'))
        self.assertLessEqual(self.g.measure_text(status.text,self.g.font_px_of(status)),status.w)
        # Manual scale override (header button) opens a picker; the choice is saved and applied.
        self.api.click('ui_scale')
        self.assertEqual(self.g.widgets['wh3pt_scale_1'].state,'chip_on')  # automatic is current
        self.api.click('scale_2')
        self.assertEqual(self.g.saved['wh3pt_ui_scale'],1.0)
        self.api.click('ui_scale'); self.api.click('scale_3')
        self.assertEqual(self.g.saved['wh3pt_ui_scale'],1.25)
        self.assertEqual(self.api.layout().scale,1.25)
        self.assertEqual(self.g.widgets['wh3pt_panel'].w,650)
        self.assertIn('125%',self.g.widgets['wh3pt_ui_scale'].text)
        self.api.start()
        self.assertEqual(self.api.layout().scale,1.25)
        self.api.click('ui_scale'); self.api.click('scale_1')
        self.assertEqual(self.g.saved['wh3pt_ui_scale'],0)
        self.assertIn('自动',self.g.widgets['wh3pt_ui_scale'].text)
        self.assertEqual(len(self.g.logs),1)  # only the injected read-back failure


    # ---- Safety, preview, undo and list stability ------------------------------
    def flush_real(self,times=8):
        for _ in range(times): self.g.flush_real()

    def test_clear_all_needs_a_second_click_within_the_countdown_and_can_be_undone(self):
        self.api.apply('ward',True,'33'); self.g.flush()
        self.api.apply('order',True,'50'); self.g.flush()
        self.api.click('open'); self.api.click('rail_count')
        self.assertEqual(self.g.widgets['wh3pt_clear'].text,'全部关闭…')
        self.api.click('clear')
        self.assertEqual(self.g.widgets['wh3pt_clear'].state,'danger_solid')
        self.assertIn('4',self.g.widgets['wh3pt_clear'].text)
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.g.flush_real()
        self.assertIn('3',self.g.widgets['wh3pt_clear'].text)
        self.flush_real()  # the countdown runs out: nothing happened
        self.assertEqual(self.g.widgets['wh3pt_clear'].text,'全部关闭…')
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.api.click('clear'); self.api.click('clear'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(False,None))
        self.assertEqual(self.api.read(self.feature('order')),(False,None))
        self.assertEqual(self.g.widgets['wh3pt_undo'].text,'撤销')
        self.api.click('undo'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.assertEqual(self.api.read(self.feature('order')),(True,50))
        self.assertIn('已撤销',self.g.widgets['wh3pt_status'].text)
        self.assertTrue(self.g.widgets['wh3pt_undo'].dead)  # one step only
        self.assertEqual(len(self.g.logs),0)

    def test_undo_offer_expires_on_its_own(self):
        self.api.apply('ward',True,'33'); self.g.flush()
        self.api.click('open'); self.api.click('rail_count'); self.api.click('clear'); self.api.click('clear'); self.g.flush()
        self.assertFalse(self.g.widgets['wh3pt_undo'].dead)
        self.flush_real(3)
        self.assertTrue(self.g.widgets['wh3pt_undo'].dead)

    def test_preset_preview_marks_overwrites_and_undo_restores_the_old_values(self):
        self.api.apply('growth',True,'300'); self.g.flush()
        self.api.click('open'); self.api.click('cmd_preset_campaign')
        self.assertIn('覆盖已设置的 1 项',self.g.widgets['wh3pt_preset_note'].text)
        rows=[w for w in self.live() if w.id.startswith('wh3pt_preset_row_')]
        self.assertEqual(len(rows),12)
        self.assertTrue(any(w.text=='覆盖 300点' for w in self.live() if w.id.startswith('wh3pt_preset_old_')))
        self.api.click('preset_cancel')
        self.assertTrue(self.g.widgets['wh3pt_preset_apply'].dead)
        self.assertEqual(self.api.read(self.feature('growth')),(True,300))
        self.api.click('cmd_preset_campaign'); self.api.click('preset_apply'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('growth')),(True,500))
        self.assertEqual(self.api.read(self.feature('order')),(True,50))
        self.api.click('undo'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('growth')),(True,300))
        self.assertEqual(self.api.read(self.feature('order')),(False,None))
        self.api.click('tab_内政')
        self.assertEqual(self.g.widgets['wh3pt_input_growth'].text,'300')
        self.assertEqual(len(self.g.logs),0)

    def test_preset_undo_preserves_subsequent_manual_map_and_skill_changes(self):
        for kind, count in [('campaign', 12), ('battle', 11)]:
            for before in [False, True]:
                with self.subTest(kind=kind, before=before):
                    self.new_campaign()
                    self.api.click('open')
                    if before:
                        self.api.command('full_map')
                    self.api.click('cmd_preset_' + kind)
                    self.api.click('preset_apply')
                    self.drain_income()
                    self.api.click('tab_内政')
                    self.api.click('cmd_full_map')
                    self.api.command('points_per_rank', '8')
                    self.api.click('undo')
                    self.drain_income()
                    self.assertEqual(self.api.model.full_map, not before)
                    self.assertEqual(self.g.saved.wh3pt_player_full_map_enabled, not before)
                    self.assertEqual(len(self.g.shroud_calls), 1 + int(before))
                    self.assertEqual(self.api.auto_skills().per_rank(), 8)
                    self.assertIn(f'恢复 {count} 项', self.api.model.status)

    def test_preset_undo_skips_items_already_matching_or_edited_after_apply(self):
        self.api.apply('growth', True, '500')
        self.drain_income()
        self.api.apply('movement', True, '60')
        self.drain_income()
        self.api.click('open')
        self.api.click('cmd_preset_campaign')
        self.api.click('preset_apply')
        self.drain_income()
        self.api.apply('order', True, '67')
        self.drain_income()
        self.api.apply('movement', False, '100')
        self.drain_income()
        self.api.click('undo')
        self.drain_income()
        state = self.api.snapshot()
        self.assertEqual((state.features.order, state.features.growth, state.features.movement), (67, 500, None))
        self.assertIn('恢复 9 项', self.api.model.status)

    def test_favourites_are_full_rows_on_the_overview(self):
        self.api.click('open'); self.api.click('tab_内政'); self.api.click('fav_treasury')
        self.api.click('tab_战斗'); self.api.click('fav_ward'); self.api.click('tab_总览')
        self.assertTrue({'treasury','ward'}<=self.list_rows())
        self.assertIn('2 项',self.g.widgets['wh3pt_secr_fav'].text)
        self.g.widgets['wh3pt_cinput_treasury'].SetStateText(self.g.widgets['wh3pt_cinput_treasury'],'70000')
        self.api.click('cmd_treasury')
        self.assertEqual(self.g.treasury_balance,75000)
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.api.read(self.feature('ward')),(True,33))
        self.assertEqual(self.g.widgets['wh3pt_card_ward'].state,'enabled')
        self.api.click('fav_ward')
        self.assertNotIn('ward',self.list_rows())
        self.assertIn('ward',[w.id[len('wh3pt_act_row_'):] for w in self.live() if w.id.startswith('wh3pt_act_row_')])

    def assert_rows_stack(self):
        """List rows sit one under the other: none overlap, none leave a hole."""
        rows=sorted((w for w in self.live() if w.id.startswith('wh3pt_row_')),key=lambda w:w.y)
        for upper,lower in zip(rows,rows[1:]):
            self.assertIn(lower.y-upper.y-upper.h,range(0,7),msg=upper.id+' / '+lower.id)

    def test_a_row_that_grows_moves_the_rows_below_without_rebuilding_them(self):
        self.api.click('open'); self.api.click('tab_内政')
        self.api.click('toggle_order'); self.g.flush()
        below=self.g.widgets['wh3pt_row_diplomacy']
        card=self.g.widgets['wh3pt_card_diplomacy']
        top,card_top=below.y,card.y
        self.api.click('plus_order')
        self.assertEqual(self.g.widgets['wh3pt_row_order'].h,80)
        self.assertEqual(self.g.widgets['wh3pt_row_diplomacy'].seq,below.seq)
        self.assertEqual((below.y,card.y),(top+28,card_top+28))
        self.assert_rows_stack()
        self.api.click('revert_order')
        self.assertEqual((below.y,card.y),(top,card_top))
        self.assert_rows_stack()

    def test_a_moved_row_lands_where_the_list_has_scrolled_to(self):
        self.api.click('open'); self.api.click('tab_内政')
        self.api.click('toggle_order'); self.g.flush()
        content=self.g.widgets['wh3pt_list_content']
        content.MoveTo(content,content.x,content.y-150)
        self.api.click('plus_order')
        row=self.g.widgets['wh3pt_row_order']
        self.assertEqual(self.g.widgets['wh3pt_row_diplomacy'].y,row.y+row.h+4)

    def test_overview_keeps_its_list_while_features_come_and_go(self):
        self.api.click('open'); self.api.click('tab_内政'); self.api.click('fav_order'); self.api.click('tab_总览')
        view=self.g.widgets['wh3pt_list'].seq
        gold=self.g.widgets['wh3pt_row_home_gold'].seq
        self.api.click('toggle_order'); self.g.flush()
        self.assertIn('act_order',self.list_rows())
        self.assert_rows_stack()
        self.api.click('off_order'); self.g.flush()
        self.assertNotIn('act_order',self.list_rows())
        self.assert_rows_stack()
        self.api.click('fav_order')
        self.assertNotIn('order',self.list_rows())
        self.assert_rows_stack()
        self.assertEqual(self.g.widgets['wh3pt_list'].seq,view)
        self.assertEqual(self.g.widgets['wh3pt_row_home_gold'].seq,gold)

    def test_unstarring_under_the_favourites_filter_keeps_the_list(self):
        self.api.click('open'); self.api.click('tab_战斗')
        self.api.click('fav_healing'); self.api.click('fav_ward'); self.api.click('favourites_only')
        view=self.g.widgets['wh3pt_list'].seq
        self.api.click('fav_healing')
        self.assertEqual(self.g.widgets['wh3pt_list'].seq,view)
        self.assertEqual(self.list_rows()-{r for r in self.list_rows() if r.startswith('section_')},{'ward'})
        self.assert_rows_stack()
        self.api.click('favourites_only')  # a different question gets a fresh list
        self.assertNotEqual(self.g.widgets['wh3pt_list'].seq,view)

    def test_sheet_closes_up_when_a_row_is_switched_off(self):
        for key,value in (('order','50'),('growth','500'),('ward','33')):
            self.api.apply(key,True,value); self.g.flush()
        self.api.click('open'); self.api.click('rail_count')
        self.assertEqual(self.g.widgets['wh3pt_sheet_count'].text,'共 3 项')
        self.assertEqual(self.g.widgets['wh3pt_sheet_close'].text,'‹ 返回')
        view=self.g.widgets['wh3pt_list'].seq
        rows=sorted((w for w in self.live() if w.id.startswith('wh3pt_row_')),key=lambda w:w.y)
        top=rows[0].y
        self.api.click('off_'+rows[0].id[len('wh3pt_row_sheet_'):]); self.g.flush()
        self.assertEqual(self.g.widgets['wh3pt_list'].seq,view)
        self.assertEqual(self.g.widgets['wh3pt_sheet_count'].text,'共 2 项')
        self.assertEqual(rows[1].y,top)
        self.assert_rows_stack()

    def test_a_quick_read_back_leaves_the_status_line_alone_and_a_long_wait_shows(self):
        self.api.click('open'); self.api.click('tab_内政')
        status,dot=self.g.widgets['wh3pt_status'],self.g.widgets['wh3pt_status_dot']
        before=status.text
        self.api.click('toggle_order')
        self.assertEqual((status.text,dot.state),(before,'ok_dot'))
        self.g.flush(); self.g.flush_real()  # the note finds the read-back done
        self.assertIn('已生效',status.text)
        self.assertEqual(dot.state,'ok_dot')
        self.api.click('toggle_growth')
        self.g.flush_real()  # campaign time has stopped: the wait is explained
        self.assertIn('等待游戏回读',status.text)
        self.assertEqual(dot.state,'busy_dot')
        self.g.flush()
        self.assertIn('已生效',status.text)
        self.assertEqual(dot.state,'ok_dot')

    def test_templates_carry_hover_transitions_and_no_animations(self):
        root=ET.fromstring(self.files['ui\\wh3pt\\button.twui.xml'])
        button=next(c for c in root.find('components') if c.tag=='button')
        states={s.get('name'):s for s in button.find('states')}
        guid={s.get('this'):name for name,s in states.items()}
        hover=[t for t in states['active'].find('transitionmap')]
        self.assertEqual(guid[hover[0].get('transition_m_target_state')],'hover')
        self.assertEqual(hover[0].get('transition_m_transition_time'),'120')
        back={t.get('index'):guid[t.get('transition_m_target_state')] for t in states['selected_hover'].find('transitionmap')}
        self.assertEqual(back,{'1':'selected','2':'selected_down'})
        self.assertIsNone(states['inactive'].find('transitionmap'))
        for kind in ('button','card','label','icon'):
            root=ET.fromstring(self.files['ui\\wh3pt\\'+kind+'.twui.xml'])
            self.assertIsNone(root.find('.//animations'),kind)

    def test_secondary_text_reads_on_every_surface_and_disabled_text_stays_dimmer(self):
        def luminance(colour):
            channels=[int(colour[i:i+2],16)/255 for i in (1,3,5)]
            r,g,b=[c/12.92 if c<=.03928 else ((c+.055)/1.055)**2.4 for c in channels]
            return .2126*r+.7152*g+.0722*b
        def contrast(text,surface):
            return (luminance(text)+.05)/(luminance(surface)+.05)
        for surface in ('Background','Side','Surface','Raise','AccentFill'):
            self.assertGreaterEqual(contrast(DESIGN['Hint'],DESIGN[surface]),4.5,surface)
        for state in ('hint','quiet','quiet_right','quiet_center'):
            self.assertEqual(LABEL_STATES[state][0],PALETTE['Hint'])
        self.assertEqual(BUTTON_STATES['inactive'][1],PALETTE['Quiet'])

    def test_taller_screens_get_a_taller_panel_up_to_the_cap(self):
        self.api.click('open')
        self.assertEqual(self.api.layout().panel_h,760)
        self.assertEqual(self.g.widgets['wh3pt_panel'].h,760)
        self.g.screen_width,self.g.screen_height=1280,720
        self.api.start()
        self.assertEqual(self.api.layout().panel_h,654)
        self.g.screen_width,self.g.screen_height,self.g.text_scale=1920,1080,2.0
        self.api.start()
        self.assertEqual(self.api.layout().panel_h,640)
        self.assertTrue(self.api.layout().clamped)

    # ---- Engine behaviour measured in game, see ui_engine.py ---------------------
    def states(self,kind):
        root=ET.fromstring(self.files['ui\\wh3pt\\'+kind+'.twui.xml'])
        return list(next(c for c in root.find('components') if c.tag==kind).find('states'))

    def test_templates_use_only_verified_fonts_and_never_wrap(self):
        for kind in ('button','label','card'):
            for state in self.states(kind):
                with self.subTest(kind=kind,state=state.get('name')):
                    text=state.find('component_text')
                    self.assertIn(int(text.get('font_m_size')),FONT_SIZES)
                    self.assertEqual(text.get('texthbehaviour'),'Never split')

    def test_nine_slice_margins_fit_inside_every_component(self):
        # Too-small 9-slices flipped into the thick bars and octagonal dots seen
        # in game. Margins follow ui_scale (text scale / 1.25 in zh-CN).
        margins={}
        for kind in ('button','card'):
            for state in self.states(kind):
                sizes=[float(i.get('margin','0').split(',')[0]) for i in state.find('imagemetrics')]
                margins[(kind,state.get('name'))]=max(sizes)
        self.assertEqual(margins[('card','divider')],0)
        self.assertEqual(margins[('card','ok_dot')],0)
        self.populate()
        self.g.screen_width,self.g.screen_height,self.g.text_scale=3840,2160,2.0
        self.api.start(); self.api.click('open')
        for view in VIEWS:
            self.show(view)
            for w in self.live():
                kind=(w.template or '').rsplit('/',1)[-1]
                if (kind,w.state) in margins:
                    need=2*margins[(kind,w.state)]*1.6
                    self.assertGreaterEqual(min(w.w,w.h),need,(view,w.id,w.state))
            if view=='collapsed': self.api.click('collapse_rail')

    def test_wrapping_text_is_truncated_instead_of_trusting_its_narrow_block(self):
        self.g.text_wraps=True
        self.g.screen_width,self.g.screen_height,self.g.text_scale=1280,720,2.0
        self.api.start(); self.api.click('open'); self.api.click('tab_内政')
        self.assertTrue([w for w in self.live() if w.text.endswith('…')])
        for w in self.live():
            if w.template=='ui/wh3pt/label' and w.text:
                self.assertLessEqual(self.g.measure_text(w.text,self.g.font_px_of(w)),w.w+0.01,(w.id,w.text))

    def test_status_line_keeps_the_longest_failure_message_whole(self):
        status=self.g.widgets['wh3pt_status']
        for text in ('失败：请先选中我方在役领主或英雄，再恢复行动力','面板修改已关闭，安装器模块保持不变'):
            self.assertLessEqual(self.g.measure_text(text,self.g.font_px_of(status)),status.w,text)

    def test_launcher_stays_left_of_the_native_tab_strip(self):
        launcher=self.g.widgets['wh3pt_open']
        self.assertLess(launcher.x+launcher.w,self.g.screen_width*0.84)
        self.lua.execute('''function find_uicomponent(_,first,second)
            assert(first=='hud_campaign' and second=='bar_small_top')
            return {Position=function() return 1640,0 end}
        end''')
        self.api.start()
        launcher=self.g.widgets['wh3pt_open']
        self.assertEqual(launcher.x+launcher.w,1640-56)
        self.lua.execute('function find_uicomponent() error("hud not ready") end')
        self.api.start()
        launcher=self.g.widgets['wh3pt_open']
        self.assertLess(launcher.x+launcher.w,self.g.screen_width*0.84)

    def test_palette_lands_on_its_design_colours_after_the_engine_lift(self):
        for colour in [(17,22,26),(24,32,38),(70,83,91),(244,235,219),(147,143,134),(233,174,94)]:
            for shown,want in zip(engine_rgb(compensate(colour),is_image=False),colour):
                self.assertAlmostEqual(shown,want,delta=4,msg=colour)

    def test_home_active_list_overflow_and_sheet_scrolls(self):
        for defn in self.api.catalog.values():
            if defn.id!='revive':
                self.api.apply(defn.id,True,str(defn.default)); self.drain_income()
        self.api.click('open')
        self.assertIn('查看全部',self.g.widgets['wh3pt_sheet_open'].text)
        self.api.click('sheet_open')
        self.assertIn('40 项',self.g.widgets['wh3pt_sheet_count'].text)
        self.assertEqual(len(self.list_rows()),40)
        self.api.click('sheet_close')
        self.assertTrue(self.g.widgets['wh3pt_sheet_count'].dead)
        self.assertFalse(any(r.startswith('sheet_') for r in self.list_rows()))

    # ---- Scrolling and dragging --------------------------------------------------
    def test_scroll_viewport_is_fixed_and_uses_native_clipping(self):
        root = ET.fromstring(self.files['ui\\wh3pt\\list.twui.xml'])
        clip = root.find('components/list_clip')
        self.assertEqual(clip.get('clipchildren'), 'true')
        # A layout engine on the viewport can expand it to the tall child;
        # only list_box owns the size-to-content layout.
        self.assertIsNone(clip.find('LayoutEngine'))
        state = clip.find('states/newstate')
        self.assertEqual(state.get('shader_name'), 'border_alpha_blend')
        self.assertNotEqual(state.get('interactive'), 'true')
        self.assertEqual(root.find('components/list_box/LayoutEngine').get('sizetocontent'), 'true')
        self.assertIsNotNone(root.find("components/list/callbackwithcontextlist/callback_with_context[@callback_id='Listview']"))

    def test_wheel_moves_one_row_not_the_whole_list(self):
        # All rows share one child of list_box, so the slider must not step by child.
        root = ET.fromstring(self.files['ui\\wh3pt\\list.twui.xml'])
        properties = {p.get('name'): p.get('value') for p in root.findall('components/vslider/user_properties/property')}
        self.assertIn('constant_step_size', properties)
        self.assertEqual(properties['step_size'], '56')
        self.api.click('open'); self.api.click('tab_战斗')
        scale = self.api.layout().scale
        self.assertEqual(self.g.widgets['vslider'].properties.step_size, str(int(56 * scale + 0.5)))

    def test_wheel_moves_one_elite_card_at_a_time(self):
        self.api.click('open'); self.api.click('tab_精英'); self.api.click('strategy_filter')
        scale = self.api.layout().scale
        self.assertEqual(self.g.widgets['vslider'].properties.step_size, str(int(64 * scale + 0.5)))

    def test_no_page_controls_remain(self):
        self.api.click('open'); self.api.click('tab_战斗')
        for name in ('prev','next','page','sheet_prev','sheet_next','load_more'):
            self.assertIsNone(self.g.widgets['wh3pt_'+name],name)
        self.api.click('tab_精英')
        for name in ('strategy_prev','strategy_next'):
            self.assertIsNone(self.g.widgets['wh3pt_'+name],name)
        self.assertEqual(self.g.widgets['wh3pt_list'].template,'ui/wh3pt/list')
        content=self.g.widgets['wh3pt_list_content']
        self.assertGreater(content.h,self.g.widgets['list_clip'].h)
        self.assertEqual(self.g.widgets['list_box'].h,content.h)

    def test_list_keeps_position_and_rebuilds_only_the_changed_row(self):
        self.api.click('open'); self.api.click('tab_战斗')
        view=self.g.widgets['wh3pt_list'].seq
        other=self.g.widgets['wh3pt_card_attack'].seq
        self.api.click('toggle_ward'); self.g.flush()
        self.assertEqual(self.g.widgets['wh3pt_list'].seq,view)
        self.assertEqual(self.g.widgets['wh3pt_card_attack'].seq,other)
        self.assertEqual(self.g.widgets['wh3pt_card_ward'].state,'enabled')
        self.api.click('plus_defence')
        self.assertEqual(self.g.widgets['wh3pt_list'].seq,view)
        self.assertEqual(self.g.widgets['wh3pt_card_attack'].seq,other)
        self.assertEqual(self.g.widgets['wh3pt_input_defence'].text,'25')
        self.api.click('tab_内政')
        self.assertNotEqual(self.g.widgets['wh3pt_list'].seq,view)

    def test_rebuilt_row_lands_where_the_list_has_scrolled_to(self):
        self.api.click('open'); self.api.click('tab_战斗')
        content=self.g.widgets['wh3pt_list_content']
        first=self.g.widgets['wh3pt_card_healing']
        self.assertEqual((first.x,first.y),(content.x,content.y+30))
        content.MoveTo(content,content.x,content.y-150)
        self.api.click('toggle_healing'); self.g.flush()
        self.assertEqual(self.g.widgets['wh3pt_card_healing'].y,content.y+30)

    def test_launcher_drag_is_remembered_and_is_not_a_click(self):
        launcher=self.g.widgets['wh3pt_open']
        self.assertTrue(launcher.moveable)
        launcher.MoveTo(launcher,300,200)
        self.lua.execute("core:trigger_event('ComponentMoved', {string='wh3pt_open'})")
        self.lua.execute("core:trigger_event('ComponentLClickUp', {string='wh3pt_open'})")
        self.assertFalse(self.g.widgets['wh3pt_panel'].visible)
        self.assertEqual((self.g.saved['wh3pt_launcher_x'],self.g.saved['wh3pt_launcher_y']),(300,200))
        self.lua.execute("core:trigger_event('ComponentLClickUp', {string='wh3pt_open'})")
        self.assertTrue(self.g.widgets['wh3pt_panel'].visible)
        launcher=self.g.widgets['wh3pt_open']
        self.assertEqual((launcher.x,launcher.y),(300,200))
        self.api.start()
        launcher=self.g.widgets['wh3pt_open']
        self.assertEqual((launcher.x,launcher.y),(300,200))

    def test_collapsed_rail_is_short_draggable_and_stays_on_screen(self):
        self.api.click('open'); self.api.click('collapse')
        panel=self.g.widgets['wh3pt_panel']
        self.assertTrue(panel.moveable)
        self.assertLess(panel.h,480)
        self.assertLessEqual(self.g.widgets['wh3pt_collapse_rail'].y+self.g.widgets['wh3pt_collapse_rail'].h,panel.y+panel.h)
        panel.MoveTo(panel,500,300)
        self.lua.execute("core:trigger_event('ComponentMoved', {string='wh3pt_panel'})")
        self.api.click('collapse_rail')
        panel=self.g.widgets['wh3pt_panel']
        self.assertEqual((panel.x,panel.y),(500,300))
        self.assertEqual(panel.w,520)
        self.g.widgets['wh3pt_panel'].MoveTo(self.g.widgets['wh3pt_panel'],1800,900)
        self.lua.execute("core:trigger_event('ComponentMoved', {string='wh3pt_panel'})")
        self.api.start()
        panel=self.g.widgets['wh3pt_panel']
        self.assertLessEqual(panel.x+panel.w,self.g.screen_width)
        self.assertLessEqual(panel.y+panel.h,self.g.screen_height)

    def test_content_follows_a_dragged_panel(self):
        self.api.click('open'); self.api.click('tab_内政')
        panel=self.g.widgets['wh3pt_panel']
        panel.MoveTo(panel,100,120)
        self.api.click('tab_战斗')
        self.assertEqual(self.g.widgets['wh3pt_list'].x,100+80)
        self.assertEqual(self.g.widgets['wh3pt_strip'].y,120+60)
        self.assertEqual(self.g.widgets['wh3pt_card_healing'].y,120+102+30)

    def test_pack_has_no_always_on_handicaps_or_global_cap_and_unique_abilities(self):
        self.assertFalse(any('campaign_difficulty_handicap' in n or '_kv_' in n for n in self.files))
        self.assertTrue(any('wh3pt_town_tiers' in n for n in self.files))
        self.assertFalse(self.api.snapshot().town_tiers)
        self.assertEqual(len(self.report['features']),41)
        self.assertIn('chainsword',[f['id'] for f in self.report['features']])
        self.assertIn('siege_supplies',[f['id'] for f in self.report['features']])
        self.assertEqual(self.feature('health').scope,'faction_to_character_own')
        self.assertIn('领主与英雄',self.feature('health').label)
        self.assertEqual(self.feature('recruitment').scope,'faction_to_province_own')
        self.assertEqual(self.feature('recruitment').effect,'wh_main_effect_unit_recruitment_points')
        for n,b in self.files.items():
            if n.endswith('.xml'):
                root=ET.fromstring(b)
                if n in {
                    r'ui\campaign ui\building_construction_popup.twui.xml',
                    r'ui\campaign ui\building_browser.twui.xml',
                    r'ui\campaign ui\settlement_building_slot.twui.xml',
                }:
                    original = read_pack(Path(GAME)/'data/ui3.pack', lambda path: path == n)[n]
                    self.assertEqual(b, original.replace(b'IsRedundantDuplicate(', b'Wh3ptIsRedundantDuplicate('))
                    continue
                if n == r'ui\campaign ui\dlc25_tamurkhan_chieftains.twui.xml':
                    # Preserve every original layout attribute, including its fixed-size images.
                    original = read_pack(Path(GAME)/'data/ui3.pack', lambda path: path == n)[n]
                    self.assertEqual(b, original.replace(b'Chieftains.MercenaryUnitFromMainUnit(this)',
                                                         b'Chieftains.Wh3ptAvailableCount(this)')
                                                .replace(b'merc.AvailableUnitCount', b'merc'))
                    continue
                for img in root.findall('.//image'):
                    self.assertEqual(img.attrib.get('canresizewidth'),'true',n)
                    self.assertEqual(img.attrib.get('canresizeheight'),'true',n)
            if n.startswith('db\\unit_special_abilities_tables'):
                rows=decode('unit_special_abilities_tables',b)[1]
                battle = self.files[r'script\battle\mod\wh3pt_battle.lua'].decode()
                data = next(line for line in battle.splitlines() if line.startswith('local QUICK_DATA = '))
                ordinary = self.lua.execute(data + ';return QUICK_DATA.ordinary')
                self.assertEqual({d.key for d in ordinary.values()},
                                 {r['key'] for r in rows if r['key'].startswith('wh3pt_repeat_')})
                expected = 12 + 15 + 54 + len(ordinary) + sum(bool(d.ability) for d in self.api.strategic.buffs.values())
                self.assertEqual(n, r'db\unit_special_abilities_tables\wh3pt_merged')
                self.assertEqual(len(rows),expected)
                self.assertEqual(len({r['unique_id'] for r in rows}),expected)
            if n.startswith('db\\special_ability_phases_tables'):
                rows=decode('special_ability_phases_tables',b)[1]
                for row in rows:
                    if 'ammo' in row['id']:
                        self.assertEqual(row['heal_amount'],0); self.assertFalse(row['resurrect'])
                    else: self.assertEqual(row['replenish_ammo'],0)

    def test_addons_rebuild_without_attribute_packs(self):
        import shutil
        from attributes import TABLE, templates
        from game_compat import ADDON_KEYS
        refs = templates(REFERENCE)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            excluded = {path for path, _ in refs.values()}
            for path in REFERENCE.glob('*.pack'):
                if path not in excluded:
                    shutil.copyfile(path, root / path.name)
            shutil.copytree(REFERENCE / 'workshop', root / 'workshop')
            # One unreadable template and all others absent, including the AI rows.
            (root / refs['ward'][0].name).write_bytes(b'PFH5')
            self.assertEqual(templates(root), {})
            chosen = dict.fromkeys(ADDON_KEYS, True)
            chosen['agent_ai_value'] = 65
            payload, report = build_ingame(addons=chosen, local_dir=root, workshop=root / 'empty')
            self.assertEqual(verify_game(GAME, payload), payload)
            self.assertEqual(report['features'], self.report['features'])
            self.assertTrue(any('已使用内置数据：特保' in w for w in report['warnings']))
            path = root / 'result.pack'
            path.write_bytes(payload)
            self.assertEqual(manifest_addons(read_manifest(path))['enabled'], list(ADDON_KEYS))
            packed = read_pack(path)
            original = source_files(packed, report)
            override = r'db\campaign_building_chain_slot_unlocks_tables\!wh3pt_slots'
            self.assertEqual(packed[override], original[override])
            self.assertIn(r'db\building_levels_tables\wh3pt_merged', packed)
            self.assertIn(r'db\building_levels_tables\wh3pt_town_tiers', original)
            self.assertIn(r'db\building_levels_tables\wh3pt_slots', original)
            _, rows = decode(TABLE, packed[f'db\\{TABLE}\\wh3pt_agent_ai'])
            self.assertEqual(rows, [dict(r, effect_value=-65) for r in refs['agent_ai'][1]])

    def test_optional_addons_bundle_cleanly(self):
        payload,report=build_ingame(addons={
            'building':True,'cap':True,'cap_value':888,
            'shop':True,'ballistic':True,'agent_ai':True,'agent_ai_value':50,'friendly_fire':True,
            'siege_supply':True,'siege_supply_value':8,
        })
        self.assertEqual(set(report['addons']),{'building','cap','shop','ballistic','agent_ai','friendly_fire','siege_supply'})
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'addons.pack'; p.write_bytes(payload)
            files=read_pack(p)
            self.assertEqual(manifest_addons(read_manifest(p)),{
                'enabled':['building','cap','agent_ai','shop','ballistic','friendly_fire','siege_supply'],
                'values':{'cap_value':888.0,'agent_ai_value':50.0,'siege_supply_value':8.0}})
            self.assertEqual(report['addon_values'],{'cap_value':888.0,'agent_ai_value':50.0,'siege_supply_value':8.0})
            self.assertTrue(any('_kv_unit_ability_scaling_rules_tables' in k for k in files))
            self.assertTrue(any('campaign_difficulty_handicap_effects_tables' in k for k in files))
            self.assertTrue(any('projectiles_tables' in k for k in files))
            self.assertTrue(any('battle_secondary_currency_sources_links_tables' in k for k in files))

    def test_buff_catalog_only_enables_private_self_phases(self):
        from special_buffs import CATEGORIES, ATTR, STAT, PHASE, LINK, UNIT
        def rows(table):
            return decode(table, self.sources['db\\'+table+'\\wh3pt_buffs'])[1]
        defs = list(self.api.strategic.buffs.values())
        self.assertGreater(len(defs), 1000)
        self.assertEqual(set(CATEGORIES), {tag for d in defs for tag in d.tags.split()})
        self.assertEqual(len(defs), len({d.id for d in defs}))
        self.assertTrue(all(d.tags and d.label and d.hint for d in defs))
        abilities = {d.ability for d in defs if d.ability}
        self.assertEqual({r['key'] for r in rows(UNIT) if r['requires_effect_enabling']}, abilities)
        self.assertEqual({r['id'] for r in rows(PHASE)}, abilities)
        self.assertEqual({r['unit_ability'] for r in rows('effect_bonus_value_unit_ability_junctions_tables')
                          if r['effect'] == r['unit_ability']+'_effect' and r['bonus_value_id']=='enable'}, abilities)
        for row in rows(PHASE):
            self.assertEqual(row['duration'], -1)
            self.assertFalse(row['affects_enemies'] or row['damage_amount'] or row['spreading'])
        for row in rows(LINK):
            self.assertEqual(row['phase'], row['special_ability'])
            self.assertTrue(row['target_self'] and not row['target_friends'] and not row['target_enemies'])
        for row in rows(STAT):
            self.assertGreater(row['value'], {'add':0,'mult':1}[row['how']])
        self.assertTrue(all(r['attribute_type']=='positive' for r in rows(ATTR)))
        for row in rows('unit_special_abilities_tables'):
            self.assertTrue(row['passive'] and row['affect_self'])
            self.assertFalse(row['target_friends'] or row['target_enemies'] or row['effect_range'])
        self.assertEqual(len(abilities),len({r['unique_id'] for r in rows('unit_special_abilities_tables')}))

    def test_buff_stock_battle_cries_and_spotters_search_and_selection(self):
        import special_buffs as b
        if game_version(GAME) != '9.0.6' or b.localisation_path(GAME).name != 'local_cn.pack':
            self.skipTest('9.0.6 简中原版数据')
        defs = {d.key: (i, d) for i, d in self.api.strategic.buffs.items()}
        self.assertTrue(b.HIDDEN_HELPERS.isdisjoint(defs))
        army = defs['wh2_dlc15_army_abilities_waaagh'][1]
        character = defs['wh_main_character_abilities_waaagh'][1]
        self.assertEqual(army.label, 'Waaagh！')
        self.assertEqual(character.label, 'Waaagh！ · 2')
        self.assertIn('wh3_dlc26_unit_abilities_waaagh_in_combat', army.native_single.values())
        self.assertIn('p_e306c5cdcb54', army.aliases.values())
        self.assertIn('近战攻击+24', army.hint)
        self.assertIn('移动速度+25%', character.hint)
        index, spot = defs[b.SPOTTERS]
        self.assertEqual(spot.label, '观察员（Spotters）')
        self.assertEqual(spot.tags, '远程')
        self.assertEqual(set(spot.hint.split('、')), {'基础远程杀伤+20%', '破甲远程杀伤+20%'})
        self.api.click('open')
        self.api.click('tab_特殊Buff')
        for query in ('观察员', 'spotters'):
            self.g.widgets.wh3pt_search.text = query
            self.api.click('search_go')
            self.assertIn(spot.label, self.g.widgets[f'wh3pt_buff_name_{index}'].text)
        buffs = self.api.buffs()
        buffs.apply(self.lua.table_from({army.aliases[1]: True, character.id: True, spot.id: True}))
        self.assertEqual(buffs.count(), 3)
        self.assertTrue(all(buffs.has(d) for d in (army, character, spot)))

    def test_buff_name_exceptions_do_not_mask_invalid_rows(self):
        import special_buffs as b
        from unittest.mock import patch
        original = b.build_catalog
        hidden = 'wh2_dlc10_unit_passive_unbreakable_hidden'
        visible = 'wh3_main_hidden_dummy_ogre_pre_battle_meat_1'
        army = 'wh2_dlc15_army_abilities_waaagh'
        unrelated = 'wh_main_unit_passive_regeneration'
        def corrupt(data, versions, loc, templates, occupied, files, skipped, filtered, use_cjk):
            next(r for r in data[b.PHASE] if r['id'] == hidden)['heal_amount'] = float('nan')
            next(r for r in data[b.UNIT] if r['key'] == visible)['is_hidden_in_ui'] = False
            labels = dict(loc)
            for key, title in ((army, 'PLACEHOLDER'), (unrelated, 'Waaagh！'), (visible, ''),
                               (b.SPOTTERS, '官方新译名')):
                labels['unit_abilities_onscreen_name_' + key] = title
            result = original(data, versions, labels, templates, occupied, files, skipped, filtered, True)
            self.assertIn('治疗数值异常', skipped[hidden, hidden])
            for key in (visible, army, unrelated):
                self.assertIn('无法识别技能名称', skipped[key, key])
            self.assertEqual(next(d['label'] for d in result if d['key'] == b.SPOTTERS), '官方新译名')
            return result
        if game_version(GAME) != '9.0.6' or b.localisation_path(GAME).name != 'local_cn.pack':
            self.skipTest('9.0.6 简中原版数据')
        with patch.object(b, 'build_catalog', corrupt):
            _, report = build_ingame()
        self.assertTrue(report['buff_scan']['enabled'])
        self.assertGreaterEqual(report['buff_scan']['skipped'], 4)

    def test_buff_aliases_include_all_native_variants_and_preserve_ids(self):
        defs = list(self.api.strategic.buffs.values())
        hunger = next(r for r in defs if r.label=='饥渴')
        self.assertEqual(hunger.id,'p_2c7ce15de9d2')
        self.assertTrue({'wh_main_lord_passive_the_hunger','wh3_dlc23_hero_passive_the_hunger'}
                        <= set(hunger.native_phases.values()))
        self.assertIn('wh2_dlc11_unit_passive_the_hunger',hunger.native_self.values())
        regen = next(r for r in defs if r.label=='重生')
        self.assertIn('wh_main_unit_passive_regeneration',regen.native_phases.values())
        self.assertTrue(set(regen.native_phases.values()).isdisjoint(hunger.native_phases.values()))
        for d in defs:
            if d.ability:
                self.assertTrue(len(d.native_phases))
                self.assertNotIn(d.ability,d.native_phases.values())
                self.assertNotIn(d.ability,d.native_single.values())
        battle = self.files[r'script\battle\mod\wh3pt_battle.lua'].decode('utf8')
        data = next(s for s in battle.splitlines() if s.startswith('local BUFF_DATA = '))
        items = self.lua.eval(data.split(' = ',1)[1])
        self.assertEqual([r.id for r in items.values()], [r.id for r in defs if r.attr or r.ability])
        self.assertTrue(all(d.native_phases for d in items.values() if d.ability))

    def test_buff_native_overlap_round_trip_with_real_pack_and_mixed_units(self):
        from tests.test_battle import BattleCase
        cards = self.api.strategic.buffs
        indexes = {d.label:i for i,d in cards.items()}
        buffs = self.api.buffs()
        for label in ('饥渴','狂暴','重生'):
            buffs.toggle(indexes[label])
        hunger, frenzy, regen = [cards[indexes[name]].ability for name in ('饥渴','狂暴','重生')]
        self.api.manual.begin(self.lua.eval('{is_autoresolved=function() return false end}'))
        sim = BattleCase()
        sim.setUp()
        try:
            g = sim.g
            g.svr = sim.lua.table_from(dict(self.g.svr.items()))
            native = ['wh_main_lord_passive_the_hunger','wh_main_unit_passive_frenzy','wh_main_unit_passive_regeneration']
            copies = [hunger, frenzy, regen]
            g.own.abilities = sim.lua.table_from(native+copies)
            g.ordinary.abilities = sim.lua.table_from(copies)
            g.ally.abilities = sim.lua.table_from(native+copies)
            sim.lua.execute("""
                common={get_context_value=function(kind,id,expr)
                    if kind=='CcoBattleUnit' and expr=='ActiveEffectList.JoinString(PhaseRecordContext.RecordKey, ",")' then
                        if id=='1' then return own.active else return 'unrelated_phase' end
                    end
                end}
            """)
            g.own.active = ','.join(native)
            battle = sim.lua.execute(self.files[r'script\battle\mod\wh3pt_battle.lua'].decode('utf8')).new(g.bm)
            battle.start()
            g.timers.wh3pt_battle_ui()
            self.assertEqual(set(g.own.disabled.keys()),set(copies))
            self.assertTrue(all(g.own.disabled[k] for k in copies))
            self.assertFalse(list(g.ordinary.disabled.keys()))
            self.assertFalse(list(g.ally.disabled.keys()))
            g.own.active = native[2]
            g.timers.wh3pt_battle_buffs()
            self.assertFalse(g.own.disabled[hunger])
            self.assertFalse(g.own.disabled[frenzy])
            self.assertTrue(g.own.disabled[regen])
            g.own.active = 'wh3_dlc23_hero_passive_the_hunger,'+native[2]
            g.timers.wh3pt_battle_buffs()
            self.assertTrue(g.own.disabled[hunger])
            battle.action('buff_tab')
            g.widgets.wh3pt_battle_buff_query.text='wh_main_unit_passive_frenzy'
            battle.action('buff_search')
            battle.action('buff_row_1')
            self.assertTrue(g.own.disabled[frenzy])
            self.assertTrue(g.ordinary.disabled[frenzy])
            self.assertTrue(all(g.own.disabled[k] is None for k in native))
            g.phases.Complete()
            self.g.svr=self.lua.table_from(dict(g.svr.items()))
            self.api.manual.cleanup()
            self.assertFalse(buffs.has(cards[indexes['狂暴']]))
            self.assertTrue(buffs.has(cards[indexes['重生']]))
            self.assertTrue(buffs.has(cards[indexes['饥渴']]))
            self.assertEqual(len(self.g.bundles.wh3pt_special.entries),2)
        finally:
            sim.tearDown()

    def test_buff_filters_search_stack_and_reapply(self):
        self.api.click('open')
        self.api.click('tab_特殊Buff')
        self.api.click('buff_next')
        self.assertEqual(self.api.views.ui.buff_page,2)
        self.g.widgets.wh3pt_search.text = 'wh_main_unit_passive_frenzy'
        self.api.click('search_go')
        self.assertEqual(self.api.views.ui.buff_page,1)
        idx = next(i for i,d in self.api.strategic.buffs.items() if d.key=='wh_main_unit_passive_frenzy')
        self.assertIn('狂暴',self.g.widgets[f'wh3pt_buff_name_{idx}'].text)
        self.api.click('buff_toggle_'+str(idx))
        for group in (2,4,7,8):
            self.api.click('buff_group_'+str(group))
            self.assertFalse(self.g.widgets[f'wh3pt_buff_toggle_{idx}'].dead)
            self.assertIn('已选',self.g.widgets[f'wh3pt_buff_toggle_{idx}'].text)
        self.api.click('buff_group_3')
        self.assertFalse(self.g.widgets.wh3pt_buff_empty.dead)
        self.api.click('search_clear')
        self.api.click('buff_group_14')
        economy = next(i for i,d in self.api.strategic.buffs.items() if d.label=='全产业收入')
        self.api.click('buff_toggle_'+str(economy))
        self.assertEqual(len(self.g.bundles.wh3pt_special.entries),2)
        self.g.bundles.wh3pt_special = None
        self.api.start()
        self.assertEqual(len(self.g.bundles.wh3pt_special.entries),2)
        self.api.buffs().toggle(idx)
        self.assertEqual(len(self.g.bundles.wh3pt_special.entries),1)
        self.api.buffs().apply(self.lua.table())
        self.assertIsNone(self.g.bundles.wh3pt_special)

    def test_buff_migrate_alias_removed_and_rejected(self):
        catalog = list(self.api.strategic.buffs.values())
        keep = next(d for d in catalog if d.aliases)
        bad = next(d for d in catalog if d.effect and d.id != keep.id)
        self.g.rejected = bad.effect
        self.lua.execute("""
            local create = cm.create_new_custom_effect_bundle
            function cm:create_new_custom_effect_bundle(key)
                local b = create(self, key)
                local add = b.add_effect
                function b:add_effect(k, ...)
                    if k == rejected then error('unsupported effect') end
                    return add(self, k, ...)
                end
                return b
            end
        """)
        self.g.saved.wh3pt_player_buffs_selected = ','.join(['obsolete', keep.aliases[1], bad.id])
        self.api.start()
        self.assertEqual(self.g.saved.wh3pt_player_buffs_selected, keep.id)
        self.assertTrue(self.api.buffs().has(keep))
        self.assertEqual(len(self.g.bundles.wh3pt_special.entries), 1)

    def test_buff_paused_keeps_selection_and_other_features(self):
        from unittest.mock import patch
        import special_buffs as b
        from build_ingame import _unpack
        def unsupported(table, raw):
            if table == b.ATTR:
                raise ValueError('unknown attribute schema')
            return decode(table, raw)
        with patch.object(b, 'decode', unsupported):
            payload, report = build_ingame(addons={'cap': True})
        self.assertFalse(report['buff_scan']['enabled'])
        self.assertEqual(verify_game(GAME, payload), payload)
        self.files = _unpack(payload)
        self.assertFalse(any(n.endswith('wh3pt_buffs') for n in source_files(self.files, report)))
        self.new_campaign()
        self.g.saved.wh3pt_player_buffs_selected = 'a_unbreakable'
        self.api.start()
        self.api.click('open')
        self.api.click('tab_特殊Buff')
        self.assertIn('暂停', self.g.widgets.wh3pt_buff_unavailable.text)
        self.assertEqual(self.api.buffs().count(), 0)
        self.assertTrue(self.api.buffs().snapshot().a_unbreakable)
        self.assertEqual(self.g.saved.wh3pt_player_buffs_selected, 'a_unbreakable')
        self.api.apply('attack', True, '20')
        self.assertEqual(len(self.g.logs), 0)

    def test_buff_isolate_failed_row(self):
        from unittest.mock import patch
        import special_buffs as b
        from build_ingame import _unpack
        encode = b.encode
        failed = next(d.ability for d in self.api.strategic.buffs.values() if d.ability)
        def reject(table, version, rows):
            if table == b.PHASE and any(row['id'] == failed for row in rows):
                raise ValueError('bad phase')
            return encode(table, version, rows)
        with patch.object(b, 'encode', reject):
            payload, report = build_ingame()
        self.assertTrue(report['buff_scan']['enabled'])
        self.assertGreater(report['buff_scan']['skipped'], self.report['buff_scan']['skipped'])
        self.assertNotIn(failed.encode(), b''.join(_unpack(payload).values()))
        self.assertEqual(verify_game(GAME, payload), payload)

    def test_buff_readback_rejection_and_multiplayer(self):
        b = self.api.buffs()
        idx = next(i for i,d in self.api.strategic.buffs.items() if d.ability)
        self.g.ignore_apply=True
        with self.assertRaisesRegex(Exception,'回读失败'):
            b.toggle(idx)
        self.assertEqual(b.count(),0)
        self.g.ignore_apply=False
        b.toggle(idx)
        self.g.ignore_remove=True
        with self.assertRaisesRegex(Exception,'回读失败'):
            b.toggle(idx)
        self.assertEqual(b.count(),1)
        self.g.multiplayer=True
        with self.assertRaises(Exception):
            b.toggle(1)
        self.assertEqual(b.count(),1)

    def test_buff_battle_round_trip_profile_and_clear(self):
        b = self.api.buffs()
        defs = self.api.strategic.buffs
        b.toggle(1)
        b.toggle(next(i for i,d in defs.items() if d.group=='战役'))
        self.api.click('open')
        self.api.click('profile_save')
        self.api.manual.begin(self.lua.eval('{is_autoresolved=function() return false end}'))
        self.lua.execute('''
            for k,v in pairs(svr) do
                if k:match('^wh3pt_buff_in_') then svr[k:gsub('_in_', '_out_')] = v end
            end
            svr.wh3pt_buff_out_1='01'..svr.wh3pt_buff_in_1:sub(3)
            svr.wh3pt_buff_changed=true
        ''')
        self.api.manual.cleanup()
        self.assertFalse(b.has(defs[1]))
        self.assertTrue(b.has(defs[2]))
        self.assertEqual(b.count(),2)
        self.api.clear()
        self.drain_income()
        self.assertEqual(b.count(),0)
        self.api.click('profile_load')
        self.drain_income()
        self.assertEqual(b.count(),2)
        self.assertTrue(b.has(defs[1]))

    def test_buff_battle_round_trip_survives_campaign_vm_reload(self):
        b = self.api.buffs()
        defs = self.api.strategic.buffs
        b.toggle(1)
        self.api.manual.begin(self.lua.eval('{is_autoresolved=function() return false end}'))
        self.lua.execute('''
            for k,v in pairs(svr) do
                if k:match('^wh3pt_buff_in_') then svr[k:gsub('_in_', '_out_')] = v end
            end
            svr.wh3pt_buff_out_1='01'..svr.wh3pt_buff_in_1:sub(3)
            svr.wh3pt_buff_changed=true
        ''')
        saved_snap = dict(self.g.saved.items())
        svr_snap = dict(self.g.svr.items())
        # Simulate WH3 destroying Campaign Lua VM and booting a fresh one post-battle
        self.new_campaign()
        for k, v in saved_snap.items():
            self.g.saved[k] = v
        for k, v in svr_snap.items():
            self.g.svr[k] = v
        self.g.first_tick()
        b2 = self.api.buffs()
        defs2 = self.api.strategic.buffs
        self.assertFalse(b2.has(defs2[1]))
        self.assertTrue(b2.has(defs2[2]))
        self.assertEqual(b2.count(), 1)
        self.assertIsNone(self.g.saved.wh3pt_player_buffs_battle_pending)
        self.assertFalse(self.g.svr.wh3pt_buff_changed)

        # Older disk save without battle_pending must ignore stale wh3pt_buff_changed in SVR
        self.new_campaign()
        self.g.svr.wh3pt_buff_changed = True
        self.g.svr.wh3pt_magic_owner = 'player'
        self.g.svr.wh3pt_buff_out_1 = svr_snap['wh3pt_buff_out_1']
        self.g.first_tick()
        self.assertEqual(self.api.buffs().count(), 0)

    def test_profile_load_ignores_missing_new_catalog_fields(self):
        import re
        self.api.click('open')
        self.api.apply('attack', True, '55')
        self.api.click('profile_save')
        header = self.g.registry['wh3pt_profile_v1']
        slot, count, _ = header.split(':')
        chunks = [self.g.registry[f'wh3pt_profile_v1{slot}{i}'] for i in range(1, int(count) + 1)]
        text = ''.join(chunks)
        # Strip newer catalog fields (e.g. army_refresh) to simulate an older profile
        text = re.sub(r'(?:active|input)\.army_refresh=[^;]+;', '', text)
        n = 0
        for ch in text:
            n = (n * 131 + ord(ch)) % 2147483647
        new_count = (len(text) + 199) // 200
        for i in range(1, new_count + 1):
            self.g.registry[f'wh3pt_profile_v1{slot}{i}'] = text[(i - 1) * 200:i * 200]
        self.g.registry['wh3pt_profile_v1'] = f'{slot}:{new_count}:{n}'
        self.api.apply('attack', False)
        self.api.click('profile_load')
        self.drain_income()
        self.assertFalse(self.api.model.status_error, self.api.model.status)
        self.assertEqual(self.api.snapshot().features.attack, 55)

    def test_restoration_variants_have_only_their_selected_mechanics_and_matching_ui(self):
        tables={}
        for name,data in self.sources.items():
            if name.startswith('db\\'):
                table=name.split('\\')[1]
                if name.endswith('wh3pt_runtime') and table in {'special_ability_phases_tables','unit_special_abilities_tables',
                             'special_ability_to_special_ability_phase_junctions_tables',
                             'unit_abilities_to_additional_ui_effects_juncs_tables'}:
                    tables.setdefault(table,[]).extend(decode(table,data)[1])
        phases=tables['special_ability_phases_tables']
        self.assertEqual(len(phases),12)
        expected={'healing':[.01,.05,.125,.25], 'revive':[.01,.05,.125,.25], 'ammo':[.05,.20,.50,1]}
        for row in phases:
            with self.subTest(phase=row['id']):
                _,feature,level=row['id'].split('_')
                rate=expected[feature][int(level)-1]
                self.assertAlmostEqual(row['heal_amount'],rate if feature!='ammo' else 0)
                self.assertAlmostEqual(row['replenish_ammo'],rate if feature=='ammo' else 0)
                self.assertEqual(row['resurrect'],feature=='revive')
                self.assertEqual(row['hp_change_frequency'],1)
                self.assertEqual(row['duration'],1 if feature=='ammo' else -1)
                for field in ('ability_recharge_change','mana_regen_mod','mana_max_depletion_mod',
                              'damage_amount','barrier_heal_amount','fatigue_change_ratio',
                              'inspiration_aura_range_mod','execute_ratio'):
                    self.assertEqual(row[field],0,(row['id'],field))
                self.assertFalse(row['freeze_fatigue'])
                self.assertFalse(row['freeze_recharge'])
                self.assertFalse(row['affects_enemies'])
        for row in tables['unit_special_abilities_tables']:
            self.assertEqual(row['additional_melee_cp'],0,row['key'])
            self.assertEqual(row['additional_missile_cp'],0,row['key'])
            # Every faction unit owns one self effect, with no friendly aura.
            self.assertEqual(row['effect_range'],0,row['key'])
            self.assertEqual(row['num_effected_friendly_units'],0,row['key'])
            self.assertFalse(row['update_targets_every_frame'],row['key'])
            self.assertTrue(row['passive'])
            self.assertEqual(row['num_uses'],-1,row['key'])
            ammo=row['key'].startswith('wh3pt_ammo_')
            self.assertEqual(row['active_time'],1 if ammo else -1,row['key'])
            self.assertEqual(row['recharge_time'],0 if ammo else -1,row['key'])
            self.assertEqual(row['initial_recharge'],0,row['key'])
        for row in tables['special_ability_to_special_ability_phase_junctions_tables']:
            self.assertTrue(row['target_self'])
            self.assertFalse(row['target_friends'])
            self.assertFalse(row['target_enemies'])
        for row in tables['unit_abilities_to_additional_ui_effects_juncs_tables']:
            expected_ui='wh2_dlc11_all_replenish_ammo' if row['ability'].startswith('wh3pt_ammo_') else 'wh_main_all_replenish'
            self.assertEqual(row['effect'],expected_ui,row['ability'])
        self.assertEqual(self.feature('armour').unit,'点')
        self.assertIn('不含爆炸',self.feature('missile_damage').hint)
        self.assertIn('被动',self.feature('chainsword').hint)
        for feature in ('healing','revive','ammo'):
            self.assertIn('自身',self.feature(feature).hint)
            self.assertEqual(self.feature(feature).unit,'%/秒')

    def test_hint_search_and_unified_active_toggles_with_quick_off(self):
        self.api.click('open'); self.api.click('tab_内政')
        self.api.click('search_open')
        self.g.widgets['wh3pt_search'].text = '魔屏护盾'
        self.api.click('search_go')
        self.assertEqual(self.list_rows(), {'barrier'})
        self.g.widgets['wh3pt_search'].text = '留存底线'
        self.api.click('search_go')
        self.assertEqual(self.list_rows(), {'auto_upgrade'})
        self.api.click('search_clear'); self.api.click('search_clear')

        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[1] end})")
        self.api.click('cmd_auto_upgrade')
        self.assertEqual(self.g.widgets['wh3pt_card_cmd_auto_upgrade'].state, 'enabled')
        self.api.click('tab_军队')
        self.api.click('cmd_auto_skills')
        self.assertEqual(self.g.widgets['wh3pt_card_cmd_auto_skills'].state, 'enabled')
        self.api.click('cmd_teleport')
        self.assertEqual(self.g.widgets['wh3pt_card_cmd_teleport'].state, 'enabled')
        self.assertEqual(self.g.widgets['wh3pt_cmd_teleport'].text, '● 待选')
        self.api.native_toggle(True); self.native_flush()

        self.assertIn('4 项', self.g.widgets['wh3pt_rail_count'].text)
        self.api.click('rail_count')
        self.assertEqual(self.list_rows(), {'sheet_native_ror', 'sheet_auto_upgrade', 'sheet_auto_skills', 'sheet_teleport'})
        self.api.click('off_teleport')
        self.assertFalse(self.api.teleport().enabled())
        self.api.click('off_auto_skills')
        self.assertFalse(self.api.auto_skills().enabled())
        self.api.click('off_auto_upgrade')
        self.assertFalse(self.api.auto_upgrade().enabled())
        self.api.click('off_native_ror'); self.native_flush()
        self.assertFalse(self.api.model.native_enabled)
        self.assertIn('0 项', self.g.widgets['wh3pt_rail_count'].text)

    def test_auto_upgrade_reserve_ui_apply_revert_and_undo(self):
        self.api.click('open'); self.api.click('tab_内政')
        self.api.click('cplus_auto_upgrade'); self.api.click('cplus_auto_upgrade')
        self.assertEqual(self.g.widgets['wh3pt_cinput_auto_upgrade'].text, '2000')
        self.api.click('cmd_auto_upgrade')
        self.assertTrue(self.api.auto_upgrade().enabled())
        self.assertEqual(self.api.auto_upgrade().reserve(), 2000)

        self.api.click('cplus_auto_upgrade')
        self.assertEqual(self.g.widgets['wh3pt_cinput_auto_upgrade'].text, '3000')
        self.assertIsNotNone(self.g.widgets['wh3pt_capply_auto_upgrade'])
        self.api.click('cmd_auto_upgrade')
        self.assertIn('留存底线已修改', self.g.widgets['wh3pt_status'].text)
        self.assertTrue(self.api.auto_upgrade().enabled())

        self.api.click('crevert_auto_upgrade')
        self.assertEqual(self.g.widgets['wh3pt_cinput_auto_upgrade'].text, '2000')
        self.api.click('cplus_auto_upgrade')
        self.api.click('capply_auto_upgrade')
        self.assertEqual(self.api.auto_upgrade().reserve(), 3000)

        snap = self.api.snapshot()
        self.api.auto_upgrade().set_reserve(0, True)
        self.api.clear(); self.g.flush()
        self.assertFalse(self.api.auto_upgrade().enabled())
        self.api.restore(snap, '测试'); self.g.flush()
        self.assertTrue(self.api.auto_upgrade().enabled())
        self.assertEqual(self.api.auto_upgrade().reserve(), 3000)
        self.assertIn('恢复 1 项', self.g.widgets['wh3pt_status'].text)

    def test_army_barrier_and_campaign_teleport_commands(self):
        barrier = self.feature('barrier')
        self.assertEqual(barrier.effect, 'wh3_main_effect_battle_barrier_health_add')
        self.assertEqual(barrier.scope, 'faction_to_force_own')
        self.assertTrue(barrier.manual_battle)
        known = {r['effect'] for n, d in read_pack(Path(GAME) / 'data/db.pack', lambda n: n.startswith('db\\effects_tables\\')).items()
                 for r in decode('effects_tables', d)[1]}
        self.assertIn(barrier.effect, known)
        self.api.apply('barrier', True, '1600')
        self.assertEqual(self.api.read(barrier), (True, 1600))

        self.api.click('open'); self.api.click('tab_军队')
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[1] end})")
        self.api.click('cmd_teleport_camera'); self.g.flush()
        self.assertEqual((self.g.characters[1].pos_x, self.g.characters[1].pos_y), (161, 241))
        self.assertIn('镜头中心', self.g.widgets['wh3pt_status'].text)

    def test_ancillary_dispenser_page_filters_and_grants(self):
        self.api.click('open'); self.api.click('tab_神器')
        self.assertEqual(len(self.list_rows()), 50)
        self.assertGreater(int(self.g.widgets['wh3pt_anc_pages'].text.split()[0]), 50)
        self.assertIn('发入宝库', next(w.text for w in self.live() if w.id.startswith('wh3pt_anc_do_')))
        self.api.click('anc_next')
        self.assertIn('2 / ', self.g.widgets['wh3pt_anc_page_info'].text)
        self.api.click('anc_prev')
        self.assertIn('1 / ', self.g.widgets['wh3pt_anc_page_info'].text)

        self.api.click('anc_slots')
        self.assertIsNotNone(self.g.widgets['wh3pt_ancslot_weapon'])
        self.api.click('ancslot_weapon')
        self.assertGreater(len(self.list_rows()), 5)

        self.api.click('anc_faction')
        all_weapons = int(self.g.widgets['wh3pt_anc_pages'].text.split()[0])
        self.assertGreater(all_weapons, 100)
        self.assertEqual(len(self.list_rows()), 50)

        self.api.click('search_open')
        self.g.widgets['wh3pt_search'].text = '武器威力'
        self.api.click('search_go')
        self.assertGreater(len(self.list_rows()), 0)

        btn_before = next(w for w in self.live() if w.id.startswith('wh3pt_anc_do_'))
        idx = btn_before.id[len('wh3pt_anc_do_'):]
        row_seq_before = self.g.widgets['wh3pt_row_anc_' + idx].seq
        self.lua.execute("core:trigger_event('CharacterSelected', {character=function() return characters[2] end})")
        btn = self.g.widgets['wh3pt_anc_do_' + idx]
        self.assertEqual(self.g.widgets['wh3pt_row_anc_' + idx].seq, row_seq_before)
        self.assertEqual(btn.text, '赐予角色')
        self.api.click('anc_do_' + idx); self.g.flush()
        self.assertIn('已赐予', self.g.widgets['wh3pt_status'].text)
        self.assertEqual(self.g.widgets['wh3pt_anc_card_' + idx].state, 'enabled')

    def test_campaign_ops_commands_wired_through_panel_and_context_strip(self):
        self.lua.execute('''
            local player_fac = cm:get_faction('player')
            local enemy_fac = {war = true}
            function enemy_fac:is_null_interface() return false end
            function enemy_fac:is_human() return false end
            function enemy_fac:is_dead() return false end
            function enemy_fac:is_rebels() return false end
            function enemy_fac:name() return 'wh_main_grn_greenskins' end
            function player_fac:at_war_with(tf) return tf == enemy_fac and enemy_fac.war end
            local old_get = cm.get_faction
            function cm:get_faction(name)
                if name == 'wh_main_grn_greenskins' then return enemy_fac end
                return old_get(self, name)
            end
            function cm:force_make_peace(a, b) enemy_fac.war = false end
            mock_reg_own = {lv = 2}
            function mock_reg_own:is_null_interface() return false end
            function mock_reg_own:name() return 'wh3_main_combi_region_altdorf' end
            function mock_reg_own:province_name() return 'wh3_main_combi_province_reikland' end
            function mock_reg_own:is_abandoned() return false end
            function mock_reg_own:owning_faction() return player_fac end
            function mock_reg_own:settlement()
                return {
                    is_null_interface = function() return false end,
                    is_province_capital = function() return true end,
                    region = function() return mock_reg_own end,
                    primary_slot = function()
                        return {has_building = function() return true end,
                                building = function() return {building_level = function() return mock_reg_own.lv end} end}
                    end,
                }
            end
            mock_reg_foe = {}
            function mock_reg_foe:is_null_interface() return false end
            function mock_reg_foe:name() return 'wh3_main_combi_region_black_crag' end
            function mock_reg_foe:is_abandoned() return false end
            function mock_reg_foe:owning_faction() return enemy_fac end
            function cm:get_region(k)
                if k == 'wh3_main_combi_region_altdorf' then return mock_reg_own end
                if k == 'wh3_main_combi_region_black_crag' then return mock_reg_foe end
            end
            function cm:instantly_set_settlement_primary_slot_level(_, lv) mock_reg_own.lv = lv end
            function cm:stop_character_convalescing(cqi)
                for _, ch in ipairs(characters) do
                    if ch:cqi() == cqi then function ch:is_wounded() return false end end
                end
            end
            common = common or {}
            local old_loc = common.get_localised_string
            function common.get_localised_string(k)
                if k == 'regions_onscreen_wh3_main_combi_region_altdorf' then return '阿尔道夫' end
                if k == 'factions_screen_name_wh_main_grn_greenskins' then return '绿皮部落' end
                return old_loc and old_loc(k) or ''
            end
        ''')
        self.api.click('open'); self.api.click('tab_内政')
        self.lua.execute("core:trigger_event('SettlementSelected', {region=function() return mock_reg_foe end})")
        self.lua.execute("core:trigger_event('SettlementSelected', {region=function() return mock_reg_own end})")
        ctx = self.g.widgets['wh3pt_strip_main'].text
        self.assertIn('城镇：阿尔道夫', ctx)
        self.assertIn('外交：绿皮部落', ctx)

        self.api.click('cmd_settlement_level'); self.g.flush()
        self.assertEqual(self.g.mock_reg_own.lv, 5)
        self.assertIn('5 级', self.g.widgets['wh3pt_status'].text)

        self.api.click('cmd_diplo_peace'); self.g.flush()
        self.assertIn('和平', self.g.widgets['wh3pt_status'].text)

        self.api.click('tab_军队')
        self.api.click('cmd_revive_wounded'); self.g.flush()
        self.assertIn('唤醒 1 名', self.g.widgets['wh3pt_status'].text)

    def test_siege_supplies_infinite_preset_and_player_only_region_scope(self):
        defn = self.feature('siege_supplies')
        self.assertEqual(defn.scope, 'faction_to_region_own_regions')
        self.assertFalse(defn.manual_battle)
        self.api.click('open'); self.api.click('tab_内政')
        self.assertEqual(self.g.widgets['wh3pt_presetval_4_siege_supplies'].text, '无限补给')
        self.api.click('presetval_4_siege_supplies'); self.g.flush()
        self.assertEqual(self.api.read(defn), (True, 999999))
        entries = list(self.g.bundles['wh3pt_siege_supplies'].entries.values())
        self.assertEqual(
            {(e.key(), e.scope(), e.value()) for e in entries},
            {
                ('wh3_main_effect_building_settlement_initial_supply_points', 'faction_to_region_own_regions', 999999),
                ('wh3_main_effect_building_settlement_supply_points', 'faction_to_region_own_regions', 999999),
            },
        )

    def test_cloned_ror_junction_tables_preserve_perks_and_strip_unit_caps(self):
        self.assertFalse(any(n.startswith('db\\main_unit_ownership_content_pack_junctions_tables\\')
                             for n in self.files))
        for table_name in (
            'campaign_map_attrition_unit_immunities_tables',
            'unit_purchasable_effect_sets_tables',
            'unit_missile_weapon_junctions_tables',
            'effect_bonus_value_missile_weapon_junctions_tables',
            'effect_bonus_value_unit_record_junctions_tables',
            'ui_unit_bullet_point_unit_overrides_tables',
            'unit_banner_unit_height_offsets_tables',
        ):
            path = f'db\\{table_name}\\wh3pt_native_ror'
            self.assertIn(path, self.files, table_name)
            _, rows = decode(table_name, self.files[path])
            self.assertGreater(len(rows), 0, table_name)

        _, unit_bonuses = decode(
            'effect_bonus_value_unit_record_junctions_tables',
            self.files['db\\effect_bonus_value_unit_record_junctions_tables\\wh3pt_native_ror'],
        )
        self.assertTrue(all(r['unit_record_key'].startswith('wh3pt_ror_') for r in unit_bonuses))
        self.assertTrue(all(r['bonus_value_id'] not in {'unit_cap', 'faction_mercenary_cap_mod'} for r in unit_bonuses))

        _, mw_rows = decode(
            'unit_missile_weapon_junctions_tables',
            self.files['db\\unit_missile_weapon_junctions_tables\\wh3pt_native_ror'],
        )
        mw_ids = [r['id'] for r in mw_rows]
        self.assertEqual(len(mw_ids), len(set(mw_ids)))
        self.assertTrue(all(1_910_000_000 <= i <= 2_147_483_647 for i in mw_ids))

        card_xml = ET.fromstring(self.files['ui\\wh3pt\\card.twui.xml'].decode('utf-8'))
        card_node = next(el for el in card_xml.iter('card') if el.find('states') is not None)
        raise_state = card_node.find('states/raise')
        self.assertIsNotNone(raise_state)
        self.assertEqual(raise_state.attrib.get('interactive'), 'true')

    def test_pre_battle_dialog_completes_apply_synchronously_and_clear_undo_restores_native_ror_selections(self):
        self.g.flush()  # Finish the first-tick mod scan before opening the dialog.
        self.assertEqual(len(self.g.queue), 0)
        # 1. With popup_pre_battle visible, apply completes immediately without queueing cm:callback or stranding busy.
        self.lua.execute("root:CreateComponent('popup_pre_battle', 'ui/wh3pt/card')")
        defn = self.feature('growth')
        self.api.apply('growth', True, 200)
        self.assertFalse(self.api.busy)
        self.assertEqual(len(self.g.queue), 0)
        self.assertEqual(self.api.read(defn), (True, 200))
        self.lua.execute("widgets['popup_pre_battle']:SetVisible(false)")

        # 2. Clear -> Undo restores per-unit native_excluded and cross-faction native_selected.
        self.strategic_fixture()
        own_idx = next(i for i, d in self.api.strategic.units.items()
                       if self.api.regiment_belongs(d, self.g.cm.get_faction(self.g.cm, 'player')))
        cross_idx = next(i for i, d in self.api.strategic.units.items() if '_tmb_' in d.id)
        own_unit = self.api.strategic.units[own_idx]
        cross_unit = self.api.strategic.units[cross_idx]

        self.api.native_toggle(True); self.native_flush()
        self.api.native_select(own_idx); self.native_flush()   # exclude own RoR
        self.api.native_select(cross_idx); self.native_flush() # select cross-faction RoR
        self.assertEqual(self.g.native_pool[own_unit.native_key].count, 0)
        self.assertEqual(self.g.native_pool[cross_unit.native_key].count, 20)

        self.api.click('open'); self.api.click('rail_count')
        self.api.click('clear'); self.api.click('clear'); self.native_flush(); self.g.flush()
        self.assertFalse(self.g.saved['wh3pt_player_native_ror_enabled'])
        self.api.click('undo'); self.native_flush(); self.g.flush()
        self.assertTrue(self.g.saved['wh3pt_player_native_ror_enabled'])
        self.assertEqual(self.g.native_pool[own_unit.native_key].count, 0)
        self.assertEqual(self.g.native_pool[cross_unit.native_key].count, 20)

    def test_open_list_rebuilds_viewport_when_pagination_appears_or_disappears(self):
        # Start with exactly 50 matching units (1 page), then add a 51st while keeping the first 50 identical.
        units = self.api.strategic.units
        target = self.lua.table()
        for i in range(1, 51):
            target[i] = units[i]
        extra = units[51]
        self.api.strategic.units = target
        self.api.click('open')
        self.api.click('tab_精英')
        self.api.click('strategy_filter')  # all factions
        single_view = self.g.widgets['wh3pt_list']
        single_h = single_view.h
        self.assertIsNone(self.g.widgets['wh3pt_strategy_prev'])
        target[51] = extra
        self.api.views.refresh()
        paged_view = self.g.widgets['wh3pt_list']
        self.assertNotEqual(paged_view.seq, single_view.seq)
        self.assertLess(paged_view.h, single_h)
        self.assertIsNotNone(self.g.widgets['wh3pt_strategy_prev'])
        self.assertLessEqual(paged_view.y + paged_view.h, self.g.widgets['wh3pt_strategy_prev'].y)
        # Shrinking back to 50 restores full viewport height and hides pager.
        target[51] = None
        self.api.views.refresh()
        restored_view = self.g.widgets['wh3pt_list']
        self.assertNotEqual(restored_view.seq, paged_view.seq)
        self.assertEqual(restored_view.h, single_h)
        self.assertTrue(self.g.widgets['wh3pt_strategy_prev'].dead)

    def test_selection_listeners_scope_refresh_and_include_faction_page(self):
        self.lua.globals()._test_api = self.api
        self.lua.execute("""
            _refresh_count = 0
            local _orig_refresh = _test_api.views.refresh
            _test_api.views.refresh = function(...) _refresh_count = _refresh_count + 1; return _orig_refresh(...) end
            function _fire(event, ctx)
                core:trigger_event(event, ctx)
            end
            function _char_ctx(cqi, fname)
                return {character = function()
                    return {
                        is_null_interface = function() return false end,
                        cqi = function() return cqi end,
                        faction = function()
                            return {is_null_interface = function() return false end, name = function() return fname end}
                        end,
                    }
                end}
            end
            function _settle_ctx(rname, fname)
                return {garrison_residence = function()
                    return {region = function()
                        return {
                            is_null_interface = function() return false end,
                            name = function() return rname end,
                            is_abandoned = function() return false end,
                            owning_faction = function()
                                return {is_null_interface = function() return false end, name = function() return fname end}
                            end,
                        }
                    end}
                end}
            end
        """)
        self.api.click('open')
        # On 精英, selection changes must not trigger panel refresh.
        self.api.click('tab_精英')
        self.lua.execute("_refresh_count = 0")
        self.lua.execute("_fire('CharacterSelected', _char_ctx(101, 'player'))")
        self.lua.execute("_fire('SettlementSelected', _settle_ctx('r1', 'player'))")
        self.lua.execute("_fire('SettlementDeselected', {})")
        self.assertEqual(self.lua.globals()._refresh_count, 0)
        # On 阵营专属, CharacterSelected -> CharacterDeselected must refresh once each.
        self.api.click('tab_阵营专属')
        self.lua.execute("_refresh_count = 0")
        self.lua.execute("_fire('CharacterSelected', _char_ctx(202, 'player'))")
        self.assertEqual(self.lua.globals()._refresh_count, 1)
        self.lua.execute("_fire('CharacterSelected', _char_ctx(202, 'player'))")
        self.assertEqual(self.lua.globals()._refresh_count, 1)
        self.lua.execute("_fire('CharacterDeselected', {})")
        self.assertEqual(self.lua.globals()._refresh_count, 2)
        # Switching from army to settlement on 阵营专属 refreshes once (no double refresh).
        self.lua.execute("_fire('CharacterSelected', _char_ctx(203, 'player'))")
        self.lua.execute("_refresh_count = 0")
        self.lua.execute("_fire('SettlementSelected', _settle_ctx('r2', 'player'))")
        self.assertEqual(self.lua.globals()._refresh_count, 1)
        # On 内政, selecting a settlement refreshes once (not twice).
        self.api.click('tab_内政')
        self.lua.execute("_refresh_count = 0")
        self.lua.execute("_fire('SettlementSelected', _settle_ctx('r3', 'player'))")
        self.assertEqual(self.lua.globals()._refresh_count, 1)
        self.lua.execute("_fire('SettlementSelected', _settle_ctx('r3', 'player'))")
        self.assertEqual(self.lua.globals()._refresh_count, 1)

    def test_ancillary_row_button_updates_in_place_without_redundant_refit(self):
        self.api.click('open')
        self.api.click('tab_神器')
        self.api.click('anc_faction')
        first_idx = next(
            int(k.split('_')[-1]) for k in self.g.widgets.keys()
            if k.startswith('wh3pt_anc_do_') and not self.g.widgets[k].dead
        )
        btn = self.g.widgets[f'wh3pt_anc_do_{first_idx}']
        seq = btn.seq
        self.assertEqual(btn.text, '发入宝库')
        # Count SetStateText calls on that button widget during unchanged vs changed refresh.
        self.lua.execute(f"""
            _btn_sets = 0
            local w = widgets['wh3pt_anc_do_{first_idx}']
            local orig = w.SetStateText
            w.SetStateText = function(self, s) _btn_sets = _btn_sets + 1; return orig(self, s) end
        """)
        self.api.views.refresh()
        self.assertEqual(self.lua.globals()._btn_sets, 0)
        self.api.model.selected_cqi = 777
        self.api.views.refresh()
        self.assertEqual(btn.seq, seq)
        self.assertEqual(btn.text, '赐予角色')
        self.assertGreater(self.lua.globals()._btn_sets, 0)
        # Subsequent unchanged refresh skips refit again.
        self.lua.execute("_btn_sets = 0")
        self.api.views.refresh()
        self.assertEqual(self.lua.globals()._btn_sets, 0)

    def test_ai_end_turn_skips_autoresolve_log_and_ai_skill_events(self):
        self.lua.execute("""
            local function empty_list() return {num_items = function() return 0 end} end
            local function party(fname)
                return {faction = function() return {name = function() return fname end} end}
            end
            _pb_att, _pb_def = 'ai_a', 'ai_b'
            local orig_model = cm.model
            function cm:model()
                local m = orig_model and orig_model(self) or {}
                return setmetatable({pending_battle = function()
                    return {
                        is_null_interface = function() return false end,
                        has_attacker = function() return true end,
                        has_defender = function() return true end,
                        attacker = function() return party(_pb_att) end,
                        defender = function() return party(_pb_def) end,
                        secondary_attackers = empty_list,
                        secondary_defenders = empty_list,
                    }
                end}, {__index = m})
            end
        """)
        before = len(self.g.logs)
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return true end})")
        self.assertEqual(len(self.g.logs), before)
        self.lua.execute("_pb_att = 'player'")
        self.lua.execute("core:trigger_event('BattleBeingFought', {is_autoresolved=function() return true end})")
        self.assertTrue(any('autoresolve: no combat' in msg for msg in list(self.g.logs.values())[before:]))
        # AI CharacterRankUp / CharacterSkillPointAllocated must be rejected by listener condition.
        self.lua.execute("""
            _ai_rank_checked = 0
            _ai_ch = {
                is_null_interface = function() return false end,
                faction = function() return {is_null_interface = function() return false end, is_human = function() return false end, name = function() return 'ai_a' end} end,
                rank = function() _ai_rank_checked = _ai_rank_checked + 1; return 5 end,
                cqi = function() _ai_rank_checked = _ai_rank_checked + 1; return 999 end,
                has_military_force = function() return false end,
            }
            core:trigger_event('CharacterRankUp', {character = function() return _ai_ch end, ranks_gained = function() return 1 end})
            core:trigger_event('CharacterSkillPointAllocated', {character = function() return _ai_ch end})
        """)
        self.assertEqual(self.lua.globals()._ai_rank_checked, 0)


if __name__ == '__main__': unittest.main()
