"""Round-trip the player-only town tables against the locally installed game."""
from collections import Counter
from pathlib import Path
import tempfile
import shutil
from unittest.mock import patch
import unittest

from lupa.lua51 import LuaRuntime
from tests import default_ingame, requires_game
from build_ingame import build_ingame, rebuild_ui_only
from database import decode, encode, fields_of
from game_compat import ADDON_KEYS, manifest_addons, read_manifest, seal_manifest
from ingame_installer import detect_installed_mode, prepare_payload, verify_game
from pack_io import read_pack, write_pack
from shop_addon import decode_loc
from trainer_core import GAME, install, uninstall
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

    KHO = 'wh3_main_kho_settlement_minor'

    def build_variant(self, changes):
        with patch.object(town, '_read', return_value=({**self.native, **changes}, self.versions)):
            return town.town_tier_entries(GAME)

    def test_unknown_khorne_route_skips_only_its_own_rows(self):
        self.assertFalse(self.config['skipped'])
        first, second, last, fourth, fifth = self.routes[self.KHO]
        changes = {
            'missing_edge': {town.UP: [r for r in self.native[town.UP] if (r['from'],r['to']) != (second,last)]},
            'missing_downgrade': {town.DOWN: [r for r in self.native[town.DOWN] if r['from'] != last]},
            'extra_branch': {town.UP: self.native[town.UP]+[{'from':last, 'to':'unexpected'}]},
            'ambiguous_downgrade': {town.DOWN: self.native[town.DOWN]+[{'from':last, 'to':first}]},
            'missing_level': {town.LEVELS: [r for r in self.native[town.LEVELS] if r['level_name'] != second]},
            'duplicate_level': {town.LEVELS: self.native[town.LEVELS]+[dict(self.levels[last],level_name='alternate')]},
            'missing_garrison': {town.GARRISON: [r for r in self.native[town.GARRISON] if r['building_level'] != last]},
            'missing_variant': {town.VARIANTS: [r for r in self.native[town.VARIANTS] if r['building'] != last]},
        }
        for label, changeset in changes.items():
            with self.subTest(label=label):
                files, config = self.build_variant(changeset)
                self.assertEqual(set(config['skipped']), {self.KHO})
                self.assertEqual(config['routes'], {k:v for k,v in self.routes.items() if k != self.KHO})
                self.assertIn('wh3_dlc29_kho_settlement_minor_a', config['routes'])
                expected = [v for group in self.config['locks'].values() for v in group if v not in (fourth,fifth)]
                self.assertCountEqual([v for group in config['locks'].values() for v in group], expected)
                for key in (fourth, fifth):
                    self.assertFalse(any(key.encode() in raw or key.encode('utf-16-le') in raw for raw in files.values()))
                slots = decode(town.SLOTS, files[f'db\\{town.SLOTS}\\{town.FRAGMENT}'])[1]
                self.assertFalse(any(r['building_chain']==self.KHO for r in slots))

    def test_multiple_invalid_and_no_remaining_primary_routes(self):
        for subset in ([self.KHO,'wh3_main_cth_settlement_minor'], list(self.routes)):
            terminals = {next(k for k in reversed(self.routes[c]) if not k.startswith('wh3pt_')) for c in subset}
            files, config = self.build_variant({town.DOWN: [r for r in self.native[town.DOWN] if r['from'] not in terminals]})
            self.assertEqual(set(config['skipped']),set(subset))
            self.assertEqual(set(config['routes']), set(self.routes)-set(subset))
            self.assertIn(town.LOC, files)
            self.assertTrue(config['locks'])

    def test_broken_secondary_route_skipped_without_dangling_references(self):
        source = next(r for r in self.out[town.LEVELS] if r['chain'].startswith(town.SIDE))
        chain = source['chain'].removeprefix(town.SIDE)
        level = source['level_name'].removeprefix(town.SIDE)
        files, config = self.build_variant({town.UP:self.native[town.UP]+[{'from':level,'to':'unknown'}]})
        self.assertIn(chain, config['skipped'])
        self.assertEqual(config['routes'], self.routes)
        def rows(table):
            return decode(table, files[f'db\\{table}\\{town.FRAGMENT}'])[1]
        levels = {r['level_name'] for r in rows(town.LEVELS)}
        self.assertNotIn(source['level_name'],levels)
        self.assertNotIn(source['chain'],{r['key'] for r in rows(town.CHAINS)})
        for table in (town.UP,town.DOWN):
            for edge in rows(table):
                if edge['from'].startswith(town.SIDE):
                    self.assertIn(edge['from'],levels)
                    self.assertIn(edge['to'],levels)

    def test_incompatible_db_installs_with_and_without_addons(self):
        # Use a private copy of the game's pack. Remove only Khorne's II -> III.
        with tempfile.TemporaryDirectory() as temp:
            game, history = Path(temp)/'game', Path(temp)/'history'
            data = game/'data'
            data.mkdir(parents=True)
            (game/'used_mods.txt').write_text('', encoding='utf8')
            (game/'Warhammer3.exe').touch()
            shutil.copyfile(Path(GAME)/'data/local_cn.pack',data/'local_cn.pack')
            from collections import defaultdict
            from game_compat import UI_FINGERPRINT_ENTRIES
            ui_targets = defaultdict(set)
            for archive, entry in UI_FINGERPRINT_ENTRIES:
                ui_targets[archive].add(entry)
            for archive, targets in ui_targets.items():
                (data/archive).write_bytes(write_pack(read_pack(Path(GAME)/'data'/archive, lambda n, t=targets: n in t)))
            db = read_pack(Path(GAME)/'data/db.pack')
            second, third = self.routes[self.KHO][1:3]
            for name, raw in db.items():
                if name.startswith(f'db\\{town.UP}\\'):
                    version, rows = decode(town.UP, raw)
                    kept = [r for r in rows if (r['from'],r['to']) != (second,third)]
                    if len(kept) < len(rows):
                        db[name] = encode(town.UP, version, kept)
            (data/'db.pack').write_bytes(write_pack(db))
            del db
            from slot_expansion import CAMPAIGNS
            for campaign in CAMPAIGNS:
                path = Path('campaigns') / campaign / 'startpos.esf'
                (data/path).parent.mkdir(parents=True)
                shutil.copyfile(Path(GAME)/'data'/path, data/path)
            for addons in ({},dict.fromkeys(ADDON_KEYS, True)):
                with self.subTest(addons=bool(addons)), patch('trainer_core.running', return_value=False):
                    with patch('install_cache.user_data_dir', return_value=game/'profile'):
                        payload = prepare_payload(game, addons, package=game/'missing.pack')
                    target = install(game, payload, history)
                    self.assertEqual(verify_game(game,target),payload)
                    status = detect_installed_mode(game)
                    self.assertEqual(status.kind,'ok',status.desc)
                    self.assertIn('已跳过 1 条',status.desc)
                    self.assertEqual(len(status.town_warnings),1)
                    self.assertIn(self.KHO,status.town_warnings[0])
                    self.assertEqual(status.addons['enabled'],list(addons))
                    files = read_pack(target)
                    script = files[r'script\campaign\mod\wh3pt_panel.lua'].decode()
                    lua = LuaRuntime()
                    lua.compile(script)
                    strategic = lua.execute(script.splitlines()[0]+';return STRATEGIC')
                    self.assertIsNone(strategic.town_tiers.routes[self.KHO])
                    self.assertEqual(len(strategic.town_tiers.routes['wh3_main_cth_settlement_minor']),5)
                    self.assertGreater(len(strategic.buffs),1000)
                    self.assertEqual('STRATEGIC.town_tiers.installed = true' in script,bool(addons))
                    self.assertTrue(uninstall(game, history))
                    self.assertFalse(target.exists())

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
        payload, report = default_ingame()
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
