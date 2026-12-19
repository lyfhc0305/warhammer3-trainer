"""Exercise the real compiled faction page using the campaign interface mock."""
from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

from tests import ROOT, requires_game, test_ingame
from tests.pack_sources import source_files
from build_ingame import build_ingame
from database import decode
from faction_data import CHIEFS, COOLDOWNS, FESTUS, FLOORS, PERKS, POOL_LABELS, TAMURKHAN, _ritual_matches
from pack_io import read_pack
from trainer_core import GAME

STARTS = json.loads((ROOT / 'tests/faction_starts_906.json').read_text(encoding='utf8'))
MOCK = (ROOT / 'tests/faction_mock.lua').read_text(encoding='utf8')
NUR = 'wh3_main_sc_nur_nurgle'
KUGATH = 'wh3_main_nur_poxmakers_of_nurgle'
DOM = 'wh3_dlc25_chieftain_dominance'
INFECTIONS = 'wh3_main_nur_infections'
SKRYRE = 'wh2_main_skv_clan_skryre'
FOOD = 'skaven_food'
SKV = 'wh2_main_sc_skv_skaven'
HUMAN = {f: race for _, f, race, _ in STARTS}


@requires_game
class FactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        payload, cls.report = build_ingame()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'faction.pack'
            path.write_bytes(payload)
            cls.files = read_pack(path)
            cls.sources = source_files(cls.files, cls.report)

    def setUp(self):
        self.panel = test_ingame.InGameTests()
        self.panel.files = self.files
        self.panel.new_campaign()
        self.api, self.g, self.lua = self.panel.api, self.panel.g, self.panel.lua
        self.lua.execute(MOCK)
        self.service = self.api.faction_actions()
        self.data = self.api.strategic

    def tearDown(self):
        self.assertEqual(list(self.g.stale_ui_calls.values()), [])

    def launch(self):
        self.api.start()
        self.api.click('open')
        self.api.click('tab_阵营专属')
        self.service = self.api.faction_actions()
        self.assertEqual(list(self.g.logs.values()), [])

    def start(self, key, values=None):
        self.g.mock_faction(key, HUMAN[key], self.lua.table_from(values or {}))
        self.launch()

    def tamurkhan(self, count=1):
        self.g.mock_tamurkhan(self.data, count)
        self.launch()

    def flush(self, n=3):
        for _ in range(n):
            self.g.flush()

    def widget(self, key):
        w = self.g.widgets['wh3pt_fac_' + key]
        self.assertTrue(w and not w.dead, key)
        return w

    def edit(self, key, text):
        w = self.widget('input_' + key)
        w.SetStateText(w, str(text))

    def index(self, resource):
        return next(i for i, r in self.data.resources.items() if r.id == resource)

    def perk(self, title):
        return next(i for i, p in self.data.faction_perks.items() if p.label == title)

    def pool(self, title):
        return next(i for i, p in self.data.faction_pools.items() if p.label == title)

    def test_all_playable_start_positions(self):
        # Start-position metadata from the installed 9.0.6 campaigns. Keep the
        # faction/culture and resource IDs only. No character or save data.
        self.assertEqual(Counter(row[0] for row in STARTS),
                         {'wh3_main_combi': 109, 'wh3_main_chaos': 25, 'wh3_main_prologue': 1})
        self.assertEqual(len(HUMAN), 110)
        featured, raced, perks, pools = set(), set(), set(), set()
        self.g.regiment_group_keys = self.lua.table()
        for campaign, key, culture, ids in STARTS:
            with self.subTest(campaign=campaign, faction=key):
                self.g.mock_faction(key, culture, self.lua.table_from({k: 5 for k in ids}))
                model = self.service.model()
                self.assertEqual((model.key, model.culture), (key, culture))
                self.assertNotIn('wh', model.race_name)
                self.assertNotEqual(model.name, key)
                if campaign == 'wh3_main_prologue':
                    self.assertEqual(len(model.perks) + len(model.resources) + len(model.actions), 0)
                else:
                    self.assertTrue(len(model.perks) or len(model.resources) or len(model.actions))
                if campaign == 'wh3_main_combi':
                    featured.add(key)
                    raced.add(model.race)
                for row in model.resources.values():
                    self.assertTrue(row['def'].id in ids or row['def'].kind == 'influence' and model.race == 'hef')
                    self.assertFalse(row['def'].overview_only)
                    self.assertIn(row['def'].faction, (None, key))
                self.assertEqual(len(model.chiefs), 6 if key == TAMURKHAN else 0)
                for row in model.perks.values():
                    self.assertTrue({key, model.race}.intersection(row['def'].gates.values()))
                    if row['def'].requires:
                        self.assertIn(row['def'].requires, ids)
                    perks.add(row.index)
                for row in model.actions.values():
                    if row.id.startswith('pool_'):
                        index = int(row.id[5:])
                        self.assertTrue(self.data.faction_pools[index].owners[key])
                        pools.add(index)
        self.assertEqual((len(featured), len(raced)), (109, 25))
        self.assertEqual(len(perks), len(self.data.faction_perks))
        self.assertEqual(len(pools), len(self.data.faction_pools))
        self.assertEqual(list(self.g.transactions.values()), [])

    def test_all_ritual_modifiers_use_only_exact_new_keys_and_native_base_lengths(self):
        native = {}
        tables = ('rituals_tables', 'effects_tables', 'effect_bundles_to_effects_junctions_tables')
        for name, data in read_pack(Path(GAME) / 'data/db.pack',
                                    lambda n: n.startswith('db\\') and n.split('\\')[1] in tables).items():
            table = name.split('\\')[1]
            native.setdefault(table, []).extend(decode(table, data)[1])
        scopes = {(r['effect_key'], r['effect_scope']) for r in native[tables[2]]}
        def shipped(table):
            return decode(table, self.sources['db\\' + table + '\\wh3pt_faction'])[1]
        effects = shipped('effects_tables')
        ids = {r['effect'] for r in effects}
        self.assertEqual(len(ids), len(effects))
        self.assertTrue(ids.isdisjoint(r['effect'] for r in native[tables[1]]))
        self.assertTrue(all(r['category'] == 'campaign' and r['effect'].startswith('wh3pt_cd_') for r in effects))
        self.assertFalse(any(n.startswith('db\\rituals_tables\\') for n in self.files))
        links = shipped('effect_bonus_value_ritual_junctions_tables')
        self.assertTrue(all(r['bonus_value_id'] == 'cooldown_mod' for r in links))
        self.assertEqual({r['effect'] for r in links}, ids)
        perks = list(self.data.faction_perks.values())
        self.assertEqual(len(set(d.id for d in perks)), len(PERKS) + len(COOLDOWNS))
        observed = 0
        for d in perks:
            if not d.count:
                self.assertIn((d.effects[1].key, d.effects[1].scope), scopes)
                continue
            gate, title, cats, fragment = next(c for c in COOLDOWNS
                if c[1] + '免冷却' == d.label and set(c[0].split()) == set(d.gates.values()))
            actual = {(r['ritual'], -effect.multiplier) for effect in d.effects.values()
                      for r in links if r['effect'] == effect.key}
            expect = {(r['key'], r['cooldown_time']) for r in native[tables[0]] if _ritual_matches(r, cats, fragment)}
            self.assertEqual(actual, expect, title)
            self.assertEqual(len(actual), d.count)
            self.assertTrue(all(0 < day <= 100 for _, day in actual))
            observed += len(actual)
        self.assertEqual(observed, len(links))

    def test_catalog_is_complete_and_uses_real_factor_directions(self):
        table = 'pooled_resource_factor_junctions_tables'
        factors = {}
        for data in read_pack(Path(GAME) / 'data/db.pack', lambda n: n.startswith('db\\' + table + '\\')).values():
            for r in decode(table, data)[1]:
                factors.setdefault((r['resource'], r['factor']), []).append(r)
        floors = set()
        for r in self.data.resources.values():
            if r.faction_only:
                self.assertIsNone(r.income_effect)
            if r.floor and not r.kind:
                floors.add(r.id)
            if r.kind:
                continue
            self.assertTrue(r.gain or r.loss)
            if r.gain:
                self.assertTrue(any(i['maximum'] == r.gain_max > 0 for i in factors[r.id, r.gain]))
            if r.loss:
                self.assertTrue(any(i['minimum'] == r.loss_min < 0 for i in factors[r.id, r.loss]))
        self.assertEqual(floors, FLOORS)
        self.assertEqual(len(self.data.chieftains), len(CHIEFS))
        self.assertEqual({u for ch in self.data.chieftains.values() for u in ch.units.values()},
                         set(self.data.chieftain_units.values()))
        self.assertEqual({p.id for p in self.data.faction_pools.values()}, set(POOL_LABELS))

    def test_live_resources_use_separate_factors_and_drafts(self):
        self.tamurkhan()
        self.assertEqual(self.widget('identity').text, '纳垢 · 蛆虫军团')
        key = 'r' + str(self.index(DOM))
        self.assertEqual(self.widget('input_' + key).text, '2')
        self.edit(key, 70)
        self.api.click('fac_filter_4')
        self.api.click('fac_filter_2')
        self.assertEqual(self.widget('input_' + key).text, '70')
        self.api.click('fac_set_' + key)
        self.assertTrue(self.api.model.busy)
        with self.assertRaises(Exception): self.service.set(self.index(DOM), 7)
        self.flush()
        self.assertEqual((self.g.balances[DOM], self.g.transactions[1].factor), (70, 'wh3_dlc25_dominance_gain'))
        self.edit(key, 7)
        self.api.click('fac_set_' + key)
        self.flush()
        self.assertEqual((self.g.balances[DOM], self.g.transactions[2].factor), (7, 'wh3_dlc25_dominance_loss_events'))
        self.assertEqual(self.g.balances[INFECTIONS], 110)
        self.assertFalse(self.api.model.status_error)

    def test_grant_one_stage_only_and_preserve_final_mission(self):
        self.tamurkhan()
        d = self.data.chieftains[1]
        self.assertEqual(self.widget('do_chief_1').text, '升至 7')
        self.api.click('fac_expand')
        self.assertTrue(self.widget('do_chief_2').disabled)
        with self.assertRaises(Exception): self.service.act('chief_2')
        for n in (7, 20):
            self.api.click('fac_do_chief_1')
            self.flush()
            self.assertEqual(self.g.balances[d.id], n)
            self.assertFalse(self.api.model.status_error)
        self.assertEqual(self.widget('do_chief_1').text, '任务战')
        self.assertTrue(self.widget('do_chief_1').disabled)
        with self.assertRaises(Exception): self.service.act('chiefs')
        self.assertEqual(len(self.g.transactions), 2)
        self.assertIsNone(self.g.bundles[d.id + '_tier_4'])

    def test_six_chiefs_and_wounded_guard(self):
        self.tamurkhan(6)
        defs = list(self.data.chieftains.values())
        self.g.chief_agents[defs[2].id].ch.wounded = True
        self.api.click('fac_advance')
        self.flush()
        self.assertEqual(len(self.g.transactions), 5)
        self.assertEqual(self.g.balances[defs[2].id], 0)
        self.g.chief_agents[defs[2].id].ch.wounded = False
        self.service.act('chiefs')
        self.flush()
        for i, d in enumerate(defs):
            self.assertEqual(self.g.balances[d.id], d.second if i == 2 else d.third)
        self.assertEqual(self.service.model().chief_ready, 1)

    def test_delayed_or_missing_native_event_never_double_spends(self):
        self.tamurkhan()
        self.g.delay_promotion = True
        self.service.act('chief_1')
        self.g.flush()
        self.assertTrue(self.api.model.busy)
        self.g.pending_promotion()
        self.g.flush()
        self.assertFalse(self.api.model.busy)
        self.assertFalse(self.api.model.status_error)
        self.assertEqual(len(self.g.transactions), 1)
        self.g.skip_promotion = True
        self.service.act('chief_1')
        self.flush()
        self.assertTrue(self.api.model.status_error)
        self.assertEqual(len(self.g.transactions), 2)
        with self.assertRaises(Exception): self.service.act('chief_1')

    def test_plague_only_native_components_and_unlocked_blessings(self):
        self.tamurkhan()
        self.api.click('fac_do_bless')
        self.flush()
        self.assertEqual(set(self.g.blessed.keys()), {'wh3_dlc25_nur_battle_1'})
        self.api.click('fac_do_symptoms')
        self.flush()
        self.assertEqual(len(list(self.g.unlocked)), 17)
        self.assertNotIn('wh3_dlc25_nur_force_5_festus', self.g.unlocked)
        self.assertIn('wh3_dlc25_nur_settlement_3', self.g.unlocked)
        self.api.click('fac_do_bless')
        self.flush()
        self.assertEqual(len(list(self.g.blessed)), 18)
        self.assertNotIn('wh3_dlc25_nur_mutation_1', self.g.blessed)
        self.assertNotIn('wh3_dlc25_nur_battle_22', self.g.blessed)
        with self.assertRaises(Exception): self.service.act('symptoms')
        self.assertFalse(self.api.model.status_error)

    def test_festus_symptom_variants_and_no_chief_access(self):
        self.start(FESTUS, {INFECTIONS: 20, DOM: 50})
        self.g.mock_plague(True)
        self.service.act('symptoms')
        self.flush()
        self.assertNotIn('wh3_dlc25_nur_force_5', self.g.unlocked)
        self.assertIn('wh3_dlc25_nur_force_5_festus', self.g.unlocked)
        self.assertIn('wh3_dlc25_nur_settlement_3_festus', self.g.unlocked)
        self.assertEqual(len(self.service.model().chiefs), 0)
        with self.assertRaises(Exception): self.service.set(self.index(DOM), 10)
        with self.assertRaises(Exception): self.service.act('chief_1')
        with self.assertRaises(Exception): self.service.perk(self.perk('酋长能力免冷却'), 1)
        with self.assertRaises(Exception): self.service.act('pool_' + str(self.pool('酋长部队')))

    def test_pools_do_not_resize_add_or_fill_locked_or_foreign_entries(self):
        self.tamurkhan()
        pool = 'pool_' + str(self.pool('酋长部队'))
        self.service.act(pool)
        self.flush()
        self.assertEqual(sum(entry.count for entry in self.g.native_pool.values()), 2)
        self.assertTrue(all(entry.max == 2 for entry in self.g.native_pool.values()))
        self.assertEqual(len(self.g.registrations), 0)
        first, second, third = [self.data.chieftains[1].units[i] for i in (1, 2, 3)]
        self.assertEqual(self.g.chief_context['wh3pt_chief_' + first], 2)
        self.service.act('chief_1')
        self.flush()
        self.g.excluded_unit[second] = True
        with self.assertRaises(Exception): self.service.act(pool)
        self.g.excluded_unit[second] = None
        self.service.act(pool)
        self.flush()
        self.assertEqual((self.g.native_pool[second].count, self.g.native_pool[third].count), (2, 0))
        self.g.native_pool[first].count = 0
        self.g.regiment_group_keys[len(self.g.regiment_group_keys)+1] = first
        with self.assertRaises(Exception): self.service.act(pool)
        self.assertEqual(self.g.native_pool[first].count, 0)
        self.assertEqual(len(self.g.registrations), 0)

    def test_rejected_stock_and_symptoms_report_failure(self):
        self.tamurkhan()
        self.g.reject_pool = True
        self.service.act('pool_' + str(self.pool('酋长部队')))
        self.flush()
        self.assertTrue(self.api.model.status_error)
        self.assertIn('库存回读', self.api.model.status)
        self.g.reject_plague = True
        self.service.act('symptoms')
        self.flush()
        self.assertFalse(self.api.model.busy)
        self.assertIn('未确认的症状', self.api.model.status)
        self.assertFalse(list(self.g.unlocked))

    def test_owner_only_floor_dynamic_cap_and_deactivation(self):
        self.start(SKRYRE, {FOOD: 60})
        self.g.capacities[FOOD] = 300
        index = self.index(FOOD)
        for bad in (0, -1, 'abc', 3.4, 301):
            with self.assertRaises(Exception): self.service.floor(index, bad)
        self.service.floor(index, 240)
        self.g.mock_turn(False)
        self.flush()
        self.assertEqual(self.g.balances[FOOD], 60)
        self.g.capacities[FOOD] = 110
        self.g.mock_turn(True)
        self.flush()
        self.assertEqual(self.g.balances[FOOD], 110)
        self.g.capacities[FOOD] = 300
        self.g.mock_turn(True)
        self.flush()
        self.assertEqual(self.g.balances[FOOD], 240)
        self.g.balances[FOOD] = 250
        self.g.mock_turn(True)
        self.flush()
        self.assertEqual(self.g.balances[FOOD], 250)
        self.assertEqual(len(self.g.transactions), 2)
        self.service.floor(index, False)
        self.g.balances[FOOD] = 1
        self.g.mock_turn(True)
        self.flush()
        self.assertEqual(self.g.balances[FOOD], 1)
        self.assertEqual(self.service.count(), 0)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_high_elf_influence_has_its_own_transaction_and_floor(self):
        self.start('wh2_main_hef_eataine')
        index = self.index('wh3pt_hef_influence')
        self.service.set(index, 550)
        self.flush()
        self.assertEqual(self.g.influence, 550)
        self.service.set(index, 10)
        self.flush()
        self.assertEqual(self.g.influence, 10)
        self.service.floor(index, 230)
        self.g.mock_turn(True)
        self.flush()
        self.assertEqual(self.g.influence, 230)
        self.assertEqual(len(self.g.transactions), 0)

    def test_switch_stops_pending_and_releases_old_bundle(self):
        self.start(KUGATH, {INFECTIONS: 1})
        self.service.perk(self.perk('新瘟疫持续时间'), 10)
        self.service.floor(self.index(INFECTIONS), 150)
        self.g.mock_turn(True)
        self.g.mock_switch(SKRYRE, SKV, self.lua.table_from({FOOD: 25}))
        self.api.click('fac_filter_2')
        self.flush()
        self.assertIsNone(self.g.old_bundles.wh3pt_faction)
        self.assertIsNone(self.g.bundles.wh3pt_faction)
        self.assertEqual(self.service.count(), 0)
        self.assertEqual(len(self.g.transactions), 0)
        self.assertEqual(self.service.model().key, SKRYRE)
        self.assertNotIn('感染', [w.text for w in self.panel.live()])
        self.assertEqual(self.g.balances[FOOD], 25)
        with self.assertRaises(Exception): self.service.perk(self.perk('新瘟疫持续时间'), 10)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_invalid_inputs_and_non_player_guards(self):
        self.tamurkhan()
        for raw in (0, -1, 1.5, 'NaN', '100000000000', '', None):
            with self.assertRaises(Exception): self.service.perk(self.perk('新瘟疫持续时间'), raw)
        self.g.enemy_turn = True
        for name, args in [('act', ['chief_1']), ('set', [self.index(DOM), 20]), ('floor', [self.index(DOM), 30]),
                           ('perk', [self.perk('酋长能力免冷却'), 1])]:
            with self.assertRaises(Exception): self.service[name](*args)
        self.g.enemy_turn = False
        self.g.multiplayer = True
        with self.assertRaises(Exception): self.service.model()
        with self.assertRaises(Exception): self.service.act('symptoms')
        with self.assertRaises(Exception): self.service.set(self.index(DOM), 20)
        self.assertIsNone(self.g.bundles.wh3pt_faction)
        self.assertEqual(len(self.g.transactions), 0)

    def test_perks_round_trip_clear_undo_and_profile_isolation(self):
        self.tamurkhan()
        first = 'p' + str(self.perk('新瘟疫持续时间'))
        second = 'p' + str(self.perk('酋长能力免冷却'))
        balance = 'r' + str(self.index(INFECTIONS))
        self.edit(balance, '500')
        self.api.click('fac_floor_' + balance)
        self.api.click('fac_filter_4')
        self.edit(first, 12)
        self.api.click('fac_apply_' + first)
        self.api.click('fac_toggle_' + second)
        self.assertEqual(self.service.count(), 3)
        self.assertEqual(self.g.bundles.wh3pt_faction.entries[1].value(), 12)
        self.assertLess(self.g.bundles.wh3pt_faction.entries[2].value(), 0)
        self.assertIsNone(self.api.snapshot(True).faction_special)
        self.assertEqual(self.api.snapshot(False).faction_special[INFECTIONS], 500)
        self.api.click('fac_filter_5')
        self.assertIn('500', self.widget('floor_' + balance).text)
        self.api.start()
        self.service = self.api.faction_actions()
        self.assertEqual(self.service.count(), 3)
        self.assertEqual(self.g.balances[INFECTIONS], 110)
        self.g.bundles.wh3pt_faction = None
        self.g.mock_turn(True)
        self.flush()
        self.assertIsNotNone(self.g.bundles.wh3pt_faction)
        self.assertEqual(self.g.balances[INFECTIONS], 500)
        self.api.click('sheet_open')
        self.api.click('clear')
        self.api.click('clear')
        self.flush()
        self.assertEqual(self.service.count(), 0)
        self.assertIsNone(self.g.bundles.wh3pt_faction)
        self.api.click('undo')
        self.flush()
        self.assertEqual(self.service.count(), 3)
        self.assertIsNotNone(self.g.bundles.wh3pt_faction)
        self.api.click('off_faction_special')
        self.assertEqual(self.service.count(), 0)
        self.assertEqual(self.g.balances[INFECTIONS], 500)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_scoped_army_transactions_and_stale_target(self):
        self.start('wh3_main_ogr_goldtooth')
        self.g.mock_local_target()
        key = 'wh3_main_ogr_meat'
        self.g.scoped[key] = 10
        with self.assertRaises(Exception): self.service.act('meat', 900, 101)
        self.g.choose_army(1)
        self.edit('meat', 650)
        self.g.choose_army(2)
        with self.assertRaises(Exception): self.service.act('meat', 100, 101)
        self.assertNotEqual(self.widget('input_meat').text, '650')
        self.g.choose_army(1)
        self.assertEqual(self.widget('input_meat').text, '650')
        self.api.click('fac_do_meat')
        self.g.choose_army(2)
        self.flush()
        self.assertFalse(self.api.model.status_error)
        self.assertEqual(self.g.scoped[key], 650)
        self.assertEqual(self.g.local_calls[1].factor, 'events')
        self.g.choose_army(3)
        self.assertTrue(self.widget('do_meat').disabled)
        self.g.choose_army(4)
        self.assertTrue(self.widget('do_meat').disabled)
        self.assertEqual(len(self.g.local_calls), 1)
        self.assertEqual(len(self.g.transactions), 0)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_chd_labour_and_geographic_corruption_use_different_scopes(self):
        self.start(next(k for k in HUMAN if '_chd_' in k))
        self.g.mock_local_target()
        labour, corruption = 'wh3_dlc23_chd_labour', 'wh3_main_corruption_chaos'
        self.g.scoped[labour] = 230
        self.g.scoped[corruption] = 5
        self.g.choose_town()
        self.assertEqual(self.api.ops().selected_region(), 'town')
        self.assertFalse(self.widget('do_labour').disabled)
        self.edit('labour', 800)
        self.api.click('fac_do_labour')
        self.flush()
        self.assertEqual(self.g.scoped[labour], 800)
        self.assertEqual(self.g.local_calls[1].factor, 'other')
        with self.assertRaises(Exception): self.service.act('corruption', 101, 'town')
        self.service.act('corruption', 90, 'town')
        self.flush()
        self.assertEqual(self.g.scoped[corruption], 90)
        self.g.enemy_town = True
        with self.assertRaises(Exception): self.service.act('labour', 0, 'town')
        with self.assertRaises(Exception): self.service.act('corruption', 50, 'town')
        self.g.enemy_town, self.g.rubble = False, True
        with self.assertRaises(Exception): self.service.act('labour', 10, 'town')
        self.assertEqual(self.g.scoped[labour], 800)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_vampire_province_manager_is_not_created_by_rendering(self):
        self.start('wh3_dlc29_vmp_neferata')
        self.g.mock_local_target()
        key = 'wh3_dlc29_vmp_corpses'
        self.g.scoped[key] = 10
        self.g.choose_town()
        self.api.click('fac_filter_3')
        self.api.click('fac_refresh')
        self.service.model()
        self.assertEqual(self.g.created, 0)
        with self.assertRaises(Exception): self.service.act('corpses', 'bad', 'town')
        self.assertEqual(self.g.created, 0)
        self.edit('corpses', 4000)
        self.api.click('fac_do_corpses')
        self.flush()
        self.assertEqual(self.g.scoped[key], 4000)
        self.assertEqual(self.g.local_calls[1].factor, 'hidden')
        self.assertFalse(self.api.model.status_error)
        self.assertEqual(len(self.g.transactions), 0)

    def test_masque_tempo_only_in_masque_army(self):
        self.start('wh3_dlc27_sla_masque_of_slaanesh')
        self.g.mock_local_target()
        key = 'wh3_dlc27_sla_tempo'
        self.g.scoped[key] = 300
        self.g.choose_army(1)
        with self.assertRaises(Exception): self.service.act('tempo', 3701, 101)
        self.service.act('tempo', 3700, 101)
        self.flush()
        self.assertEqual(self.g.scoped[key], 3700)
        self.assertEqual(self.g.local_calls[1].factor, 'wh3_dlc27_slaanesh_tempo_army_stance')
        self.g.mock_switch('wh3_dlc27_sla_the_tormentors', HUMAN['wh3_dlc27_sla_the_tormentors'], self.lua.table())
        self.api.click('fac_refresh')
        self.g.choose_army(1)
        with self.assertRaises(Exception): self.service.act('tempo', 100, 101)
        self.assertEqual(len(self.g.local_calls), 1)

    def test_changed_army_same_selected_character_is_rejected(self):
        self.start('wh3_main_ogr_goldtooth')
        self.g.mock_local_target()
        self.g.scoped.wh3_main_ogr_meat = 30
        self.g.choose_army(1)
        self.lua.execute("""
            force_id=401
            local force=characters[1]:military_force()
            function force:command_queue_index() return force_id end
            characters[1].military_force=function() return force end
        """)
        self.api.click('fac_refresh')
        self.g.force_id = 402
        with self.assertRaisesRegex(Exception, '目标已变化'):
            self.api.click('fac_do_meat')
        self.assertEqual(len(self.g.local_calls), 0)
        self.api.click('fac_refresh')
        self.api.click('fac_do_meat')
        self.flush()
        self.assertEqual(self.g.scoped.wh3_main_ogr_meat, 1000)

    def test_failed_bundle_or_save_preserves_previous_selection(self):
        self.start(SKRYRE, {FOOD: 60})
        self.service.perk(self.perk('粮食储存上限'), 70)
        k = self.data.faction_perks[self.perk('粮食储存上限')].id
        self.g.ignore_apply = True
        with self.assertRaises(Exception): self.service.perk(self.perk('粮食储存上限'), 90)
        self.assertEqual(self.service.snapshot()[k], 70)
        self.g.ignore_apply = False
        self.lua.execute("""
            local save = cm.set_saved_value
            function cm:set_saved_value(k, v)
                if not k:match('_faction_options$') then save(self,k,v) end
            end
        """)
        with self.assertRaises(Exception): self.service.perk(self.perk('粮食储存上限'), 95)
        self.assertEqual(self.service.snapshot()[k], 70)
        self.assertEqual(self.g.bundles.wh3pt_faction.entries[1].value(), 70)
        self.assertFalse(self.api.model.busy)

    def test_malformed_saves_and_unsupported_cross_faction_options(self):
        self.g.mock_faction(KUGATH, NUR, self.lua.table_from({INFECTIONS: 15, DOM: 1}))
        other = self.data.faction_perks[self.perk('酋长能力免冷却')].id
        key = self.data.faction_perks[self.perk('新瘟疫持续时间')].id
        stored = f'wh3pt_{KUGATH}_faction_options'
        self.g.saved[stored] = f'junk=1,{other}=1,{INFECTIONS}=500,{DOM}=99,{key}=100000,{key}=3.7'
        self.launch()
        self.assertEqual(self.g.saved[stored], f'{INFECTIONS}=500')
        self.assertIsNone(self.g.bundles.wh3pt_faction)
        self.assertEqual(self.service.count(), 1)
        self.assertEqual(self.g.balances[INFECTIONS], 15)
        self.assertEqual(self.g.balances[DOM], 1)

    def test_faction_layout_filters_recreate_and_selection(self):
        self.tamurkhan()
        for width, height in test_ingame.RESOLUTIONS:
            for scale in test_ingame.TEXT_SCALES:
                self.g.screen_width, self.g.screen_height, self.g.text_scale = width, height, scale
                self.api.start()
                self.api.click('tab_阵营专属')
                self.api.click('fac_expand')
                self.assertIn('未招募', self.widget('do_chief_6').text)
                for i in (1, 2, 3, 4, 5):
                    self.api.click('fac_filter_' + str(i))
                    self.panel.assert_layout(width, height, scale, (width, height, scale, i))
                self.g.recreate_ui_root()
                self.api.click('fac_filter_1')
                self.assertIn('蛆虫军团', self.widget('identity').text)
        self.assertEqual(list(self.g.logs.values()), [])

    def test_all_perk_groups_round_trip_through_native_mock(self):
        visited = set()
        for _, key, culture, ids in STARTS:
            self.g.mock_faction(key, culture, self.lua.table_from({k: 5 for k in ids}))
            m = self.service.model()
            if all(row.index in visited for row in m.perks.values()):
                continue
            want = self.lua.table_from({row['def'].id: row['def'].default for row in m.perks.values()})
            self.service.apply(want)
            self.assertEqual(self.service.count(), len(m.perks))
            expected = {e.key: row['def'].default * e.multiplier for row in m.perks.values()
                        for e in row['def'].effects.values()}
            actual = {e.key(): e.value() for e in self.g.bundles.wh3pt_faction.entries.values()}
            self.assertEqual(expected, actual, key)
            visited.update(row.index for row in m.perks.values())
            self.service.apply(self.lua.table())
            self.assertIsNone(self.g.bundles.wh3pt_faction)
        self.assertEqual(len(visited), len(self.data.faction_perks))
