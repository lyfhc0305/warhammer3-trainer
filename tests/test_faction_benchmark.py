"""Validate generated rosters, active Lua roles and cross-faction regression inputs."""
from collections import Counter
from itertools import combinations
import unittest

from tests import GAME, requires_game
from tools import faction_benchmark as fb
from tests import test_general as g


@requires_game
class FactionDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles, cls.pools = fb.database(GAME)
        cls.factions = fb.playable(cls.pools)

    def test_complete_faction_pairs_and_drills(self):
        scenarios = list(fb.schedule(self.pools, 83))
        pairs = {tuple(sorted((a.faction,b.faction))) for a,b,*_ in scenarios}
        self.assertEqual(pairs, set(combinations(self.factions, 2)))
        self.assertEqual(len(pairs), len(scenarios))
        self.assertGreaterEqual(len(self.factions), 24)
        self.assertEqual({a.style for row in scenarios for a in row[:2]}, set(fb.STYLES))
        self.assertEqual({len(a.units) for a,*_ in scenarios}, set(fb.SIZES))
        self.assertGreater(len({c.key for row in scenarios for a in row[:2] for c in a.units}), 1000)
        self.check_sides(scenarios, False)

    def check_sides(self, scenarios, allied, repeated=False):
        legal = {name: {c.key for c in pool} for name,pool in self.pools.items()}
        for a,b,*conditions in scenarios:
            self.assertEqual(a.price,b.price)
            self.assertEqual(len(a.units),len(b.units))
            self.assertNotEqual(a.faction,b.faction)
            for army in (a,b):
                if repeated:
                    counts = Counter(c.land for c in army.units)
                    self.assertEqual(sum(n > 1 for n in counts.values()), 1)
                    self.assertIn(max(counts.values()), range(3,7))
                    for card in army.units:
                        self.assertLessEqual(counts[card.land],card.repeat_cap)
                else:
                    self.assertEqual(len(army.units),len({c.land for c in army.units}))
                self.assertEqual(sum(c.role=='lord' for c in army.units),1)
                self.assertEqual(bool(army.allied),allied)
                guests = {key:name for name,key in army.allied}
                for card in army.units:
                    self.assertIn(card.key,legal[guests.get(card.key,army.faction)])
                    self.assertIn(card.key,self.profiles)
                    self.assertGreater(card.stats['hp_each'],0)
                    self.assertGreater(card.stats['speed'],0)
                    if card.stats['ammo']:
                        self.assertGreater(card.stats['reach'],0)

    def test_allied_cards_remain_distinct_and_the_same_cost(self):
        self.check_sides(list(fb.schedule(self.pools,317,True)), True)

    def test_repeated_core_stays_together_through_price_matching(self):
        for allied in (False,True):
            scenarios = list(fb.schedule(self.pools,727,allied,repeat_core=True))
            self.assertEqual(len(scenarios),len(self.factions)*(len(self.factions)-1)//2)
            self.check_sides(scenarios,allied,True)

    def test_swap_keeps_units_map_and_budget(self):
        pair = next(fb.schedule(self.pools, 83))
        left,right = list(fb.tasks([pair]))
        self.assertIs(left[2],right[3])
        self.assertIs(left[3],right[2])
        self.assertEqual(left[4:],right[4:])
        fb.prepare(self.profiles,{})
        for task in (left,right):
            result = fb.duel(task)
            self.assertIn(result['结果'],('胜','平','负'))
            self.assertGreater(result['命令数'],0)

    def test_all_unused_character_variants_can_be_scheduled(self):
        available = {c.key for name in self.factions for c in self.pools[name]}
        units = set(available)
        sample = sorted({c.key for name in self.factions for c in self.pools[name]
                         if c.role in ('lord','hero')})[::23]
        units.difference_update(sample)
        pairs = list(fb.finish_characters(self.pools, units, 223))
        self.check_sides(pairs,False)
        units.update(c.key for row in pairs for army in row[:2] for c in army.units)
        self.assertEqual(units, available)

    def test_live_profiles_supply_ranged_and_artillery_data(self):
        units = {c.key:c for v in self.pools.values() for c in v}
        self.assertGreater(units['wh_main_emp_art_mortar'].stats['reach'],200)
        self.assertGreater(self.profiles['wh_main_emp_inf_handgunners'][15],50)
        self.assertGreater(units['wh_main_emp_cav_empire_knights'].stats['speed'],
                           units['wh_main_emp_inf_spearmen_0'].stats['speed'])

    def test_crew_does_not_multiply_a_single_mount_or_machine(self):
        _,old = fb.database(GAME,legacy_crew=True)
        before = {c.key:c for group in old.values() for c in group}
        after = {c.key:c for group in self.pools.values() for c in group}
        self.assertEqual(set(before),set(after))
        for key,c in after.items():
            self.assertEqual((c.role,c.price,c.land),
                             (before[key].role,before[key].price,before[key].land))
        for key in ['wh3_dlc25_dwf_veh_thunderbarge','wh2_dlc13_lzd_mon_dread_saurian_1']:
            self.assertGreater(before[key].stats['men'],1)
            self.assertEqual(after[key].stats['men'],1)
            self.assertEqual(after[key].stats['initial'],1)
        gun = 'wh2_dlc11_cst_art_queen_bess'
        self.assertEqual(after[gun].stats['men'],before[gun].stats['men'])
        self.assertLess(after[gun].stats['hp_each'],before[gun].stats['hp_each'])
        self.assertEqual(before['wh_main_emp_inf_swordsmen'],after['wh_main_emp_inf_swordsmen'])

    def test_hybrid_ammunition_change_works_on_real_cards(self):
        units = {c.key:c for v in self.pools.values() for c in v}
        for key in ['wh2_main_hef_inf_lothern_sea_guard_0','wh3_main_ksl_inf_ice_guard_0',
                    'wh3_dlc23_chd_inf_infernal_guard_fireglaives']:
            with self.subTest(key=key):
                m = g.GeneralTests()
                m.setUp()
                m.g.DATA.units[key] = m.table(self.profiles[key])
                unit = m.player(key,0,0,**units[key].stats)
                target = m.enemy('swords',0,75)
                m.go('attack')
                m.run_ticks(2,walk=False)
                m.assertTargets(unit,target)
                self.assertFalse(m.order(unit).melee_mode)
                unit.ammo = 0
                m.run_ticks(5,walk=False)
                self.assertTrue(m.order(unit).melee_mode)
                unit.ammo = 10
                m.run_ticks(5,walk=False)
                self.assertFalse(m.order(unit).melee_mode)


class ForceTests(unittest.TestCase):
    def setUp(self):
        self.m = g.GeneralTests()
        self.m.setUp()
        self.addCleanup(self.m.doCleanups)

    def test_identical_cards_can_receive_different_orders(self):
        m = self.m
        left = m.shooter('archers',x=-120)
        right = m.shooter('archers',x=120)
        first = m.enemy('swords',-120,80)
        second = m.enemy('swords',120,80)
        m.go('hold')
        m.run_ticks(2,walk=False)
        m.assertTargets(left,first)
        m.assertTargets(right,second)
        self.assertNotEqual(left.id,right.id)

    def test_a_few_throws_do_not_change_a_melee_unit_into_a_shooter(self):
        m = self.m
        m.g.DATA.units['axe'] = m.table(g.row(['hybrid','melee','brace'],800,80))
        unit = m.player('axe',0,0,ammo=2,start_ammo=2,reach=60)
        target = m.enemy('swords',0,50)
        m.go('attack')
        m.run_ticks(2,walk=False)
        m.assertTargets(unit,target)
        self.assertTrue(m.order(unit).melee_mode)

    def test_projectile_bonus_changes_target_preference(self):
        m = self.m
        m.g.DATA.units['hunters'] = m.table(g.row(['ranged'],600,30)+[70,20,0])
        hunters = m.shooter('hunters')
        m.enemy('swords',0,100)
        m.g.DATA.units['big'] = m.table(g.row(['large','melee'],500,40))
        beast = m.enemy('big',0,115)
        m.go('hold')
        m.run_ticks(1,walk=False)
        m.assertTargets(hunters,beast)

    def test_non_hybrid_guard_with_bonus_can_meet_a_large_charge(self):
        m = self.m
        m.g.DATA.units['guard'] = m.table(g.row(['melee','brace'],850,80,vs_large=18))
        guard = m.player('guard',0,0)
        rider = m.enemy('knights',0,75,speed=9)
        m.go('attack')
        m.run_ticks(1,walk=False)
        rider.z = 64
        m.run_ticks(1,walk=False)
        self.assertEqual(m.order(guard).kind,'move')
        self.assertEqual(m.order(guard).z,guard.z)

    def test_direct_heavy_keeps_fighting_in_a_winnable_contact(self):
        m = self.m
        m.g.DATA.units['heavy'] = m.table(g.row(['large','ranged'],1900,100,attack=60,
                                               defence=50,hp=7500,damage=180,ap=340,splash=5))
        unit = m.shooter('heavy',men=1,initial=1,speed=7)
        target = m.enemy('rabble',0,23)
        m.go('attack')
        m.run_ticks(1,walk=False)
        m.assertTargets(unit,target)
        self.assertTrue(m.order(unit).melee_mode)

    def test_close_support_skips_a_long_flank_when_the_wing_is_tied_down(self):
        m = self.m
        rider = m.player('knights',0,0,class_='cav_shk',speed=9)
        m.player('swords',0,92,fighting=True)
        for x in (-160,-100,110,170):
            m.player('swords',x,0)
        foe = m.enemy('swords',0,95,fighting=True)
        m.go('attack')
        m.run_ticks(1,walk=False)
        m.assertTargets(rider,foe)
        self.assertTrue(m.order(rider).run)

    def test_mounted_shooter_can_support_a_pinned_front(self):
        m = self.m
        m.g.DATA.units['mounted'] = m.table(g.row(['large','ranged'],1600,90,attack=50,
                                              defence=45,hp=7600,damage=150,ap=240,splash=5))
        unit = m.shooter('mounted',men=1,initial=1,speed=7)
        m.player('swords',0,85,fighting=True)
        enemy = m.enemy('swords',0,88,fighting=True)
        m.go('attack')
        m.run_ticks(1,walk=False)
        m.assertTargets(unit,enemy)
        self.assertTrue(m.order(unit).melee_mode)

    def test_a_fresh_spear_wall_does_not_draw_in_the_mounted_shooter(self):
        m = self.m
        m.g.DATA.units['mounted'] = m.table(g.row(['large','ranged'],1600,90,attack=50,
                                              defence=45,hp=7600,damage=150,ap=240,splash=5))
        unit = m.shooter('mounted',men=1,initial=1,speed=7)
        enemy = m.enemy('spears',0,80)
        m.go('attack')
        m.run_ticks(1,walk=False)
        m.assertTargets(unit,enemy)
        self.assertFalse(m.order(unit).melee_mode)

    def test_reinforcement_changes_overall_fire_advantage(self):
        m = self.m
        path = m.journalled()
        for x in [-60,-20,20,60]:
            m.player('swords',x,0)
        for x in [-30,30]:
            m.enemy('archers',x,300,reach=160,ammo=15,start_ammo=15)
        m.go('attack')
        m.run_ticks(1,walk=False)
        self.assertIn('outgunned',m.rows(path,'field')[-1])
        for x in [-60,-20,20,60]:
            m.shooter(x=x,z=-40,reach=200)
        m.run_ticks(12,walk=False)
        state = m.rows(path,'field')[-1]
        self.assertNotIn('outgunned',state)
        self.assertIn('fire_edge',state)
