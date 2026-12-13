"""Round-trip the player-only town tables against the locally installed game."""
from collections import Counter
from pathlib import Path
import tempfile
import unittest

from lupa.lua51 import LuaRuntime
from tests import requires_game
from build_ingame import build_ingame, rebuild_ui_only
from database import decode, fields_of
from game_compat import manifest_addons, read_manifest, seal_manifest
from ingame_installer import verify_game
from pack_io import read_pack, write_pack
from shop_addon import decode_loc
from trainer_core import GAME
import town_tiers_addon as town


@requires_game
class TownTierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native, cls.versions = town._read(GAME)
        files, cls.config = town.town_tier_entries(GAME)
        cls.routes = cls.config['routes']
        cls.names = dict((k, v) for k, v, _ in decode_loc(files[town.LOC]))
        cls.out = {n.split('\\')[1]: decode(n.split('\\')[1], block)[1]
                   for n, block in files.items() if n.startswith('db\\')}
        cls.levels = {r['level_name']: r for r in cls.native[town.LEVELS] + cls.out[town.LEVELS]}

    def test_routes_reach_five_without_overwriting_vanilla_rows(self):
        for table, rows in self.out.items():
            fields = [f['name'] for f in fields_of(table, self.versions[table]) if f.get('is_key')]
            self.assertTrue(fields)
            keys = [tuple(r[f] for f in fields) for r in rows]
            self.assertEqual(len(keys), len(set(keys)), table)
            self.assertTrue(set(keys).isdisjoint(tuple(r[f] for f in fields) for r in self.native[table]), table)
        self.assertIn('wh3_main_cth_settlement_minor', self.routes)
        self.assertIn('wh3_dlc29_nag_settlement_chambers', self.routes)
        self.assertNotIn('wh_main_EMPIRE_settlement_major', self.routes)
        self.assertNotIn('wh3_main_ogr_camp_town_centre', self.routes)
        self.assertNotIn('wh3_main_skv_endgame_settlement', self.routes)
        edges = {(r['from'], r['to']) for r in self.native[town.UP] + self.out[town.UP]}
        down = {r['from']: r['to'] for r in self.out[town.DOWN]}
        for chain, path in self.routes.items():
            self.assertEqual([self.levels[k]['level'] for k in path], [1, 2, 3, 4, 5], chain)
            self.assertEqual({self.levels[k]['chain'] for k in path}, {chain})
            self.assertTrue(set(zip(path, path[1:])) <= edges)
            for old, new in zip(path, path[1:]):
                if new.startswith('wh3pt_'):
                    self.assertIn(down[new], (old, new))
        self.assertEqual(set(down), {r['level_name'] for r in self.out[town.LEVELS]
                                     if not r['chain'].startswith(town.SIDE)})

    def test_content_restricted_buildings_stay_native(self):
        self.assertNotIn(town.LEVEL_OWNERSHIP, self.out)
        self.assertNotIn(town.CHAIN_OWNERSHIP, self.out)
        restricted = {r['building_level'] for r in self.native[town.LEVEL_OWNERSHIP]}
        chains = {r['building_chain'] for r in self.native[town.CHAIN_OWNERSHIP]}
        chains.update(r['chain'] for r in self.native[town.LEVELS] if r['level_name'] in restricted)
        copied = {r['chain'].removeprefix(town.SIDE) for r in self.out[town.LEVELS]}
        self.assertTrue(chains.isdisjoint(copied))
        self.assertNotIn('wh3_main_nur_4', copied)
        self.assertFalse(any('wh3pt_m_wh3_main_nur_4_' in str(row)
                             for rows in self.out.values() for row in rows))

    def test_extended_buildings_keep_minor_effects_garrisons_and_recruitment(self):
        for table, column in town.LINKS.items():
            ignored = {column}
            if table in (town.DISPLAY, town.UNITS, town.FACTORIAL):
                ignored.add('key')
            if table == town.GARRISON:
                ignored.add('id')
            def index(rows):
                result = {}
                for row in rows:
                    values = tuple(v for k, v in row.items() if k not in ignored)
                    result.setdefault(row[column], Counter())[values] += 1
                return result
            base, new = index(self.native[table]), index(self.out.get(table, []))
            for row in self.out[town.LEVELS]:
                key = row['level_name']
                if key.startswith(town.SIDE):
                    self.assertEqual(base.get(key.removeprefix(town.SIDE)), new.get(key), (table, key))
            for path in self.routes.values():
                source = [k for k in path if not k.startswith('wh3pt_')][-1]
                for key in path:
                    if key.startswith('wh3pt_'):
                        self.assertEqual(base.get(source), new.get(key), (table, key))
        for row in self.out[town.VARIANTS]:
            loc = 'building_culture_variants_name_' + ''.join(
                row[k] or '' for k in ('building', 'culture', 'subculture', 'faction'))
            self.assertTrue(self.names[loc])
            if not row['building'].startswith(town.SIDE):
                self.assertIn(f"{self.levels[row['building']]['level']}级", self.names[loc])
        empire = self.routes['wh_main_EMPIRE_settlement_minor']
        for tier in (4, 5):
            new = self.levels[empire[tier - 1]]
            self.assertEqual(new['building_instance_key'], self.levels[empire[2]]['building_instance_key'])
            for field in ('create_cost', 'create_time', 'development_point_cost'):
                self.assertEqual(new[field], self.levels[f'wh_main_emp_settlement_major_{tier}'][field])
        self.assertEqual(len([k for k in self.routes['wh_dlc05_settlement_wef_outpost']
                              if k.startswith('wh3pt_')]), 4)

    def test_advanced_construction_uses_minor_slots_and_respects_exclusions(self):
        slots = {r['slot_template'] for r in self.out[town.TEMPLATES]}
        self.assertIn('wh_main_human_minor_secondary', slots)
        self.assertNotIn('wh_main_human_major_secondary', slots)
        self.assertTrue(all(r['chain_set'] == town.FRAGMENT and not r['remove']
                            for r in self.out[town.TEMPLATES]))
        self.assertTrue(all(r['chain'].startswith(town.SIDE) for r in self.out[town.ITEMS]))
        chains = {r['chain'].removeprefix(town.SIDE) for r in self.out[town.ITEMS]}
        self.assertTrue({'wh_main_EMPIRE_wizards', 'wh2_main_hef_dragons', 'wh_dlc05_wef_flying'} <= chains)
        self.assertNotIn('wh_main_EMPIRE_settlement_major', chains)
        self.assertTrue(chains <= {r['chain'] for r in self.native[town.LEVELS] if r[town.REQUIREMENT] >= 4})
        allowed = {(r['building_chain'], r['settlement_type']) for r in self.out[town.TYPES]}
        self.assertIn((town.SIDE + 'wh3_dlc29_nag_necropolis_military_melee', 'wh3_dlc29_nag_chambers'), allowed)
        self.assertNotIn((town.SIDE + 'wh3_dlc20_woc_dark_fortress_income', 'wh3_dlc29_chs_altar'),
                         {(r['building_chain'], r['settlement_type']) for r in self.out[town.TYPES] if not r['exclude']})
        self.assertTrue(all(r['building_chain'] in self.routes for r in self.out[town.SLOTS]))

    def test_toggle_covers_every_added_level_and_no_vanilla_building(self):
        locks = self.config['locks']
        keys = {key for group in locks.values() for key in group}
        self.assertEqual(keys, {r['level_name'] for r in self.out[town.LEVELS]})
        self.assertTrue(keys.isdisjoint(r['level_name'] for r in self.native[town.LEVELS]))
        self.assertTrue(all(k.startswith('wh3pt_') for k in keys))
        self.assertFalse(any(self.levels[k]['only_in_capital'] for k in keys))
        self.assertIn('wh3pt_town_locked', self.names)
        self.assertIn(town.SIDE + 'wh_main_emp_wizards_1', locks['wh_main_emp_empire'])
        self.assertIn(self.routes['wh_dlc05_settlement_wef_outpost'][1], locks['wh_dlc05_wef_wood_elves'])
        self.assertIn(town.SIDE + 'wh_main_vmp_necromancers_1', locks['*'])

    def test_side_buildings_keep_chain_gates_upgrades_and_lifecycle(self):
        chains = {r['key'].removeprefix(town.SIDE) for r in self.out[town.CHAINS]}
        levels = {r['level_name'] for r in self.native[town.LEVELS] if r['chain'] in chains}
        for name in levels:
            source = self.levels[name]
            self.assertEqual(self.levels[town.SIDE + name], dict(
                source, level_name=town.SIDE + name, chain=town.SIDE + source['chain']))
        for table in (town.UP, town.DOWN):
            edges = {(r['from'], r['to']) for r in self.native[table] if r['from'] in levels}
            self.assertEqual({(town.SIDE + a, town.SIDE + b) for a, b in edges},
                             {(r['from'], r['to']) for r in self.out[table] if r['from'].startswith(town.SIDE)})
        for table in town.CHAIN_LINKS:
            if table == town.TYPES:
                continue  # includes additional minor settlement types
            expected = [dict(r, building_chain=town.SIDE + r['building_chain'])
                        for r in self.native[table] if r['building_chain'] in chains]
            # Building sets can refer to a chain or to a single level. The
            # level links are compared separately in the LINKS test.
            self.assertCountEqual([r for r in self.out.get(table, []) if r['building_chain']], expected, table)
        states = {r['state_key']: r for r in self.out[town.STATES]}
        for r in self.out[town.CYCLES]:
            self.assertIn(states[r['lifecycle_state']]['shadowed_building_level'], self.levels)
            self.assertIn(dict(r, building_level=r['building_level'].removeprefix(town.SIDE),
                               lifecycle_state=r['lifecycle_state'].removeprefix(town.SIDE)),
                          self.native[town.CYCLES])

    def test_default_pack_preserves_f9_routes_across_ui_refresh(self):
        payload, report = build_ingame()
        self.assertEqual(report['addons'], [])
        with tempfile.TemporaryDirectory() as temp:
            pack = Path(temp) / 'towns.pack'
            pack.write_bytes(payload)
            manifest = read_manifest(pack)
            self.assertTrue(town.SOURCE_TABLES <= manifest['tables'].keys())
            self.assertEqual(manifest_addons(manifest), {'enabled': [], 'values': {}})
            for iteration in range(2):
                self.assertEqual(verify_game(GAME, pack), pack.read_bytes())
                files = read_pack(pack)
                panel = files[r'script\campaign\mod\wh3pt_panel.lua'].decode()
                lua = LuaRuntime()
                lua.compile(panel)
                routes = lua.execute(panel.splitlines()[0] + '\nreturn STRATEGIC.town_tiers.routes')
                self.assertEqual({k: list(v.values()) for k, v in routes.items()}, self.routes)
                if not iteration:
                    pack.write_bytes(rebuild_ui_only(pack))
            for table in (town.LEVEL_OWNERSHIP, town.CHAIN_OWNERSHIP, 'main_unit_ownership_content_pack_junctions_tables'):
                with self.subTest(table=table):
                    # A correctly sealed pack can still be rejected by the engine at boot.
                    unsafe = dict(files)
                    unsafe[f'db\\{table}\\wh3pt_town_tiers'] = files[f'db\\{town.LEVELS}\\{town.FRAGMENT}']
                    seal_manifest(unsafe)
                    pack.write_bytes(write_pack(unsafe))
                    with self.assertRaisesRegex(ValueError, '归属表'):
                        verify_game(GAME, pack)
                    with self.assertRaisesRegex(ValueError, '归属表'):
                        rebuild_ui_only(pack)
