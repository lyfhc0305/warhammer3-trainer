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
            if n >= 10 or n <= 2 or 'bastion' in rows[0][1]:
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
        function ai:region_list() return list({region}) end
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
        assert(locked.ai and not locked.player)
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
        assert(removed==2 and locked.ai)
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
