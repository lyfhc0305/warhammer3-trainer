"""Offline structural, data and ownership checks. No game files are changed."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lupa.lua51 import LuaRuntime

from tests import GAME, SRC, requires_game
from database import decode
from elite_save import unpack_campaign
from game_compat import addon_record
import slot_buildings as buildings
import slot_expansion as slots
import town_tiers_addon as town


def inventory(blob):
    doc = unpack_campaign(blob, slots.START)[1]
    edit = slots.Expansion(doc)
    regions = doc.child(doc.child(edit.world, 'REGION_MANAGER'), 'REGIONS_ARRAY')
    results = {}
    for entry in doc.children(regions):
        r = doc.child(entry, 'REGION')
        key = doc.string(edit.fields(r)[1])
        rows = doc.child(doc.child(r, 'REGION_SLOT_MANAGER'), 'REGION_SLOT_ARRAY')
        results[key] = [(edit.raw(row), doc.string(edit.fields(doc.child(row, 'REGION_SLOT'))[3]))
                        for row in doc.children(rows)]
    return results


@requires_game
class MapTests(unittest.TestCase):
    def test_default_and_custom_no_shrinking_or_replacing(self):
        campaign = slots.CAMPAIGNS[0]
        source = (Path(GAME) / 'data/campaigns' / campaign / 'startpos.esf').read_bytes()
        original = inventory(source)
        self.assertTrue(any(len(rows) == 12 for rows in original.values()))
        blob, changes = slots.expand(source, 10, 6, campaign=campaign)
        self.assertTrue(changes)
        result = inventory(blob)
        self.assertEqual(result.keys(), original.keys())
        for key, rows in original.items():
            n = len(rows)
            self.assertEqual(rows, result[key][:n])
            if n >= 10 or n <= 2 or 'bastion' in rows[0][1] or 'oak_of_ages' in rows[0][1]:
                self.assertEqual(result[key], rows)
            else:
                target, template = (10, slots.MAJOR) if n == 8 else (6, slots.MINOR)
                self.assertEqual(len(result[key]), target)
                self.assertEqual({v for _, v in result[key][n:]}, {template})
        self.assertEqual(slots.expand(blob, 8, 4, campaign=campaign), (blob, {}))
        larger, more = slots.expand(blob, 13, 7, campaign=campaign)
        self.assertTrue(more)
        for key, rows in inventory(larger).items():
            if key in changes:
                self.assertEqual(len(rows), 13 if len(original[key]) == 8 else 7)
            self.assertEqual(rows[:len(result[key])], result[key])
        self.assertEqual(result['wh3_main_combi_region_the_oak_of_ages'], original['wh3_main_combi_region_the_oak_of_ages'])
        chaos_source = (Path(GAME) / 'data/campaigns' / slots.CAMPAIGNS[1] / 'startpos.esf').read_bytes()
        chaos_orig = inventory(chaos_source)
        chaos_blob, _ = slots.expand(chaos_source, 12, 6, campaign=slots.CAMPAIGNS[1])
        chaos_res = inventory(chaos_blob)
        self.assertEqual(len(chaos_orig['wh3_main_chaos_region_volksgrad']), 4)
        self.assertEqual(len(chaos_res['wh3_main_chaos_region_volksgrad']), 6)
        self.assertEqual({v for _, v in chaos_res['wh3_main_chaos_region_volksgrad'][4:]}, {slots.MINOR})

    def test_only_dedicated_chains_are_assigned_and_locked(self):
        files, settings = town.town_tier_entries(GAME)
        extras, locks = buildings.building_files(GAME, 10, 6, settings['routes'], files)
        def rows(table, group=extras):
            return [r for key, raw in group.items() if key.startswith('db\\' + table + '\\')
                    for r in decode(table, raw)[1]]
        self.assertEqual({r['key'] for r in rows(buildings.TEMPLATES)}, {slots.MAJOR, slots.MINOR})
        self.assertEqual({r['slot_template'] for r in rows(town.TEMPLATES)}, {slots.MAJOR, slots.MINOR})
        self.assertTrue(all(r['chain'].startswith(buildings.PREFIX) for r in rows(town.ITEMS)))
        levels = rows(town.LEVELS)
        self.assertTrue(levels and all(r['level_name'].startswith(buildings.PREFIX)
                                       and not r['can_convert'] for r in levels))
        self.assertEqual({r['level_name'] for r in levels}, set().union(*locks.values()))
        unlocks = rows(town.SLOTS) + rows(town.SLOTS, files)
        lookup = {(r['building_chain'], r['level']): r['active_slot_count'] for r in unlocks}
        self.assertEqual(len(lookup), len(unlocks))
        self.assertEqual(lookup['wh3_main_cth_settlement_major', 5], 9)
        self.assertEqual(lookup['wh3_main_cth_settlement_minor', 3], 5)


class OwnershipTests(unittest.TestCase):
    def test_ai_player_transfers_and_delayed_recapture(self):
        lua = LuaRuntime()
        lua.execute((SRC / 'ingame/town_tiers.lua').read_text('utf8') + """
        local function list(items)
            return {num_items=function() return #items end, item_at=function(_,i) return items[i+1] end}
        end
        local function exists() return false end
        local function faction(name)
            return {name=function() return name end, culture=function() return 'same' end,
                    is_null_interface=exists, is_human=function() return name=='player' end}
        end
        local player, ai = faction('player'), faction('ai')
        local function slot(key)
            return {is_null_interface=exists, has_building=function() return true end,
                    building=function() return {name=function() return key end} end}
        end
        local normal, extra = slot('native'), slot('wh3pt_x_extra')
        local region={is_null_interface=exists, name=function() return 'city' end,
            owning_faction=function() return owner end, slot_list=function() return list({normal,extra}) end}
        local region_list_calls = 0
        function ai:region_list() region_list_calls = region_list_calls + 1; return list({region}) end
        local locked, callbacks, removed = {}, {}, 0
        cm, core = {}, {}
        function cm:is_multiplayer() return false end
        function cm:get_local_faction_name() return 'player' end
        function cm:get_faction() return player end
        function cm:get_region() return region end
        function cm:callback(f) pending=f end
        function cm:model() return {world=function() return {faction_list=function() return list({player, ai}) end} end} end
        function cm:add_event_restricted_building_record_for_faction(k,n)
            assert(k=='wh3pt_x_extra') locked[n]=true
        end
        function cm:remove_event_restricted_building_record_for_faction(k,n)
            assert(n=='player' and k=='wh3pt_x_extra') locked[n]=false
        end
        function cm:region_slot_instantly_dismantle_building(s) assert(s==extra) removed=removed+1 end
        function core:remove_listener() end
        function core:add_listener(id,ev,_,cb) callbacks[ev]=cb end
        local api=create_town_tiers({data={installed=true,locks={same={'wh3pt_x_extra'}}},
            expansion=true,guard=function(f) f() end})
        api.reset()
        assert(not locked.ai and not locked.player)
        -- AI factions are locked lazily on their first turn without scanning region_list().
        callbacks.FactionTurnStart({faction=function() return ai end})
        assert(locked.ai and region_list_calls == 0)
        -- Subsequent turns hit the cached applied entry with zero extra work.
        callbacks.FactionTurnStart({faction=function() return ai end})
        assert(locked.ai and region_list_calls == 0)
        local function transfer(f)
            owner=f
            callbacks.RegionFactionChangeEvent({region=function() return region end})
        end
        transfer(player) pending()
        assert(removed==0 and not locked.player)
        transfer(ai) pending()
        assert(locked.ai and removed==1)
        transfer(ai) owner=player pending()
        assert(removed==1)
        owner=ai
        callbacks.FactionTurnStart({faction=function() return ai end})
        assert(removed==2 and locked.ai and region_list_calls == 0)
        """)

    def test_invalid_save_and_running_game_never_publish(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'test.save'
            source.write_bytes(b'bad')
            for running in (True, False):
                with patch.object(slots, 'running', return_value=running), self.assertRaises(ValueError):
                    slots.expanded_copy(source, 10, 6)
            self.assertEqual(list(Path(folder).iterdir()), [source])
            self.assertEqual(source.read_bytes(), b'bad')

    def test_smoke_report_path_survives_campaign_copy_loop(self):
        import ingame_installer as inst
        with tempfile.TemporaryDirectory() as folder:
            game = Path(folder)
            report = game / 'smoke.json'
            for name in slots.CAMPAIGNS:
                pos = game / 'data/campaigns' / name / 'startpos.esf'
                pos.parent.mkdir(parents=True)
                pos.write_bytes(b'map')
            (game / 'data/db.pack').touch()
            with patch.object(inst, 'game_path', return_value=game), \
                    patch('build_ingame.build_ingame', return_value=(b'pack', {})), \
                    patch.object(inst, 'verify_game', side_effect=ValueError('after maps')):
                inst.smoke_test(report, game)
            self.assertEqual(json.loads(report.read_text('utf8')), {'error': 'ValueError: after maps'})
            for name in slots.CAMPAIGNS:
                self.assertEqual((game / 'data/campaigns' / name / 'startpos.esf').read_bytes(), b'map')

    def test_parameters(self):
        self.assertEqual(slots.targets(), (10, 6))
        for invalid in (3, 4.1, 17, True):
            with self.assertRaises(ValueError):
                slots.targets(10, invalid)
        values = dict(capital_slots=12, minor_slots=8)
        self.assertEqual(addon_record(['slots'], values)['values'], values)
        self.assertEqual(addon_record([], values)['values'], {})

    @requires_game
    def test_non_generic_unlocks_and_bretonnia_prereqs_and_display_keys(self):
        files, settings = town.town_tier_entries(GAME)
        extras, _ = buildings.building_files(GAME, 12, 6, settings['routes'], files)
        def rows(table, group=extras):
            return [r for key, raw in group.items() if key.startswith('db\\' + table + '\\')
                    for r in decode(table, raw)[1]]
        unlocks = {(r['building_chain'], r['level']): r['active_slot_count']
                   for r in rows(town.SLOTS) + rows(town.SLOTS, files)}
        self.assertEqual(unlocks['wh3_dlc20_settlement_woc_dark_fortress', 5], 11)
        self.assertEqual(unlocks['wh3_main_ogr_settlement_minor', 3], 5)
        self.assertEqual(unlocks['wh2_main_special_settlement_colony_minor_hef', 3], 5)
        self.assertGreaterEqual(unlocks['wh_dlc05_settlement_wef_outpost', 1], 5)
        self.assertEqual(unlocks['wh2_dlc15_special_settlement_tor_yvresse_hef', 5], 11)
        self.assertEqual(unlocks['wh3_main_ksl_kislev_city', 5], 11)
        prereq_rows = rows('building_level_required_buildings_tables')
        self.assertFalse(any('wh_main_brt_farm' in r['building_level'] or 'wh_main_brt_industry' in r['building_level']
                             for r in prereq_rows))
        display_rows = rows(town.DISPLAY)
        self.assertEqual(len({r['key'] for r in display_rows}), len(display_rows))

    @requires_game
    def test_special_capitals_secondary_coverage_constraints_and_town_tiers_sync(self):
        files, settings = town.town_tier_entries(GAME)
        extras_10, _ = buildings.building_files(GAME, 10, 6, settings['routes'], dict(files))
        extras_12, _ = buildings.building_files(GAME, 12, 6, settings['routes'], dict(files))
        town_files_copy = dict(files)
        extras_tt, _ = buildings.building_files(GAME, 12, 6, settings['routes'], town_files_copy, town_tiers=True)

        def rows(table, group):
            return [r for key, raw in group.items() if key.startswith('db\\' + table + '\\')
                    for r in decode(table, raw)[1]]

        def unlock_map(group, base_files=None):
            src = rows(town.SLOTS, group) + (rows(town.SLOTS, base_files) if base_files else [])
            return {(r['building_chain'], r['level']): r['active_slot_count'] for r in src}

        u10 = unlock_map(extras_10)
        u12 = unlock_map(extras_12)
        for chain in ('wh_main_special_settlement_altdorf', 'wh2_main_special_settlement_lothern',
                      'wh2_dlc09_special_settlement_khemri_tmb', 'wh3_dlc23_chd_special_settlement_tower'):
            self.assertNotIn((chain, 5), u10)
            self.assertEqual(u12[chain, 5], 11)
        for excluded in ('wh_dlc05_wef_oak_of_ages', 'wh2_main_special_empire_fort_emp'):
            self.assertFalse(any(c == excluded for c, _ in u12))
        self.assertEqual(u12['wh3_main_chs_settlement_minor', 3], 5)

        cloned_levels = {r['level_name'] for r in rows(town.LEVELS, extras_12)}
        self.assertIn('wh3pt_x_wh_main_grn_military_1', cloned_levels)
        self.assertIn('wh3pt_x_wh_main_grn_military_3', cloned_levels)
        self.assertNotIn('wh3pt_x_wh_main_grn_military_4', cloned_levels)
        self.assertIn('wh3pt_x_wh3_dlc20_woc_dark_fortress_knights_1', cloned_levels)
        self.assertIn('wh3pt_x_wh_dlc05_wef_armoury_1', cloned_levels)
        self.assertNotIn('wh3pt_x_wh_dlc05_wef_garrison_1', cloned_levels)

        constraints = {r['building'] for r in rows('building_pooled_resource_effect_constraints_tables', extras_12)}
        self.assertIn('wh3pt_x_wh2_main_def_farm_1', constraints)
        self.assertIn('wh3pt_x_wh3_dlc23_chd_factory_assembly_line_1', constraints)

        minor_12 = {r['chain'] for r in rows(town.ITEMS, extras_12) if r['set'] == slots.MINOR}
        minor_tt = {r['chain'] for r in rows(town.ITEMS, extras_tt) if r['set'] == slots.MINOR}
        self.assertNotIn('wh3pt_x_wh3_main_tze_library', minor_12)
        self.assertIn('wh3pt_x_wh3_main_tze_library', minor_tt)
        self.assertNotIn('wh3pt_x_wh2_main_lzd_slann', minor_tt)
