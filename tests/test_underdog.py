"""Unequal budgets, initial formation, release conditions and explicit doctrines."""
import unittest
from collections import Counter
from itertools import permutations

from tests import GAME, requires_game
from tests import test_general as g
from tools import underdog_benchmark as weak


@requires_game
class UnequalBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data,cls.pools=weak.fb.database(GAME)
        cls.draw=list(weak.schedule(cls.pools,3989))

    def test_both_directions_of_all_faction_pairs_have_real_deficits(self):
        names=weak.fb.playable(self.pools)
        expected=Counter(permutations(names,2))
        for tier in weak.TIERS:
            games=[pair for k,pair in self.draw if k==tier]
            self.assertEqual(Counter((t[2].faction,t[3].faction) for t in games),expected)
            for _,side,a,b,*_ in games:
                self.assertLess(a.price,b.price)
                self.assertLessEqual(len(a.units),len(b.units))
                if tier==weak.TIERS[0]:
                    self.assertEqual(len(a.units),len(b.units))
                else:
                    self.assertLess(len(a.units),len(b.units))
                for army in (a,b):
                    self.assertEqual(sum(c.role=='lord' for c in army.units),1)
                    self.assertEqual(army.price,sum(c.stats['value'] for c in army.units))

    def test_normal_duels_still_reject_unequal_budgets(self):
        with self.assertRaises(AssertionError):
            weak.fb.duel(self.draw[1][1])

    def test_unequal_arena_normalises_each_side_separately(self):
        m=g.GeneralTests()
        m.setUp()
        self.addCleanup(m.doCleanups)
        for code in weak.fb.arena.MOCK:
            m.lua.execute(code)
        m.player('swords',0,0,value=200,hp_each=80)
        m.enemy('swords',0,500,value=800,hp_each=80)
        m.go('auto')
        ours,theirs,_,_=m.g.duel(m.general,'groups',1,True)
        self.assertEqual((ours,theirs),(1,1))


class OpeningTests(unittest.TestCase):
    def setUp(self):
        self.m=g.GeneralTests()
        self.m.setUp()
        self.addCleanup(self.m.doCleanups)
        self.path=self.m.journalled()

    def start(self,foes=8,doctrine='auto',blocked=False,distance=245,enemy='swords'):
        m=self.m
        self.ours=[m.player('swords',i*40-60,0,no_path=blocked) for i in range(4)]
        self.foes=[m.enemy(enemy,i*35-(foes-1)*17.5,distance) for i in range(foes)]
        m.g.attacker_side=True
        m.go(doctrine)
        m.run_ticks(1,walk=False)

    def logs(self):
        return self.m.rows(self.path,'regroup')

    def test_weak_force_forms_distinct_slots_once(self):
        self.start()
        orders=[self.m.order(u) for u in self.ours]
        self.assertTrue(all(o and o.kind=='move' and o.z>=0 for o in orders))
        self.assertEqual(len({round(o.x) for o in orders}),4)
        self.m.run_ticks(18,walk=False)
        self.assertEqual(len(self.logs()),1)
        self.assertNotIn('regroup',self.m.rows(self.path,'field')[-1])

    def test_quality_disadvantage_also_counts(self):
        self.start(foes=4,enemy='plate')
        self.assertEqual(len(self.logs()),1)

    def test_even_fight_no_regroup(self):
        self.start(foes=4)
        self.assertFalse(self.logs())

    def test_no_space_no_regroup(self):
        self.start(blocked=True)
        self.assertFalse(self.logs())

    def test_enemy_already_close_no_regroup(self):
        self.start(distance=18)
        self.assertFalse(self.logs())

    def test_explicit_attack_keeps_control(self):
        self.start(doctrine='attack')
        self.assertFalse(self.logs())

    def test_explicit_hold_keeps_control(self):
        self.start(doctrine='hold')
        self.assertFalse(self.logs())

    def test_arriving_support_cancels_the_move(self):
        self.start()
        for i in range(5):
            self.m.player('swords',i*20,-40)
        self.m.run_ticks(12,walk=False)
        self.assertEqual(len(self.logs()),1)
        self.assertNotIn('regroup',self.m.rows(self.path,'field')[-1])

    def test_no_second_retreat_when_the_vanguard_closes(self):
        self.start()
        self.foes[0].x,self.foes[0].z=-60,24
        self.m.run_ticks(6,walk=False)
        state=self.m.rows(self.path,'field')[-1]
        self.assertNotIn('regroup',state)
        self.assertIn('counterattack',state)
        self.assertIn('severe',state)
        self.foes[0].z=240
        self.m.run_ticks(6,walk=False)
        self.assertEqual(len(self.logs()),1)

    def test_does_not_walk_away_from_artillery(self):
        gun=self.m.shooter('mortar',x=0,z=-55,reach=360)
        self.start(foes=10)
        self.assertTrue(self.logs())
        self.assertEqual(self.m.order(gun).kind,'attack')
        self.assertTrue(all(self.m.order(u).z>-55 for u in self.ours if self.m.order(u)))

    def test_under_fire_ends_the_assembly(self):
        self.start()
        self.ours[1].shot_at=True
        self.m.run_ticks(8,walk=False)
        self.assertEqual(len(self.logs()),1)
        self.assertNotIn('regroup',self.m.rows(self.path,'field')[-1])

    def test_short_line_requires_both_deficits(self):
        self.start(foes=6)
        # Four out of six makes the cut for both headcount and price.
        self.assertIn('short_line',self.logs()[0])
        positions=[self.m.order(u) for u in self.ours]
        self.assertTrue(all(o.z>=0 for o in positions))
        self.assertLessEqual(max(o.z for o in positions),35)
        self.assertLess(max(o.x for o in positions)-min(o.x for o in positions),40)
        self.assertEqual(len({o.z for o in positions}),2)

    def test_small_gap_preserves_the_wider_front(self):
        self.start(foes=5,enemy='plate')
        self.assertNotIn('short_line',self.logs()[0])
        self.assert_wide_front()

    def test_numerical_gap_alone_preserves_the_wider_front(self):
        self.start(foes=15,enemy='rabble')
        self.assertNotIn('short_line',self.logs()[0])
        self.assert_wide_front()

    def assert_wide_front(self):
        positions=[self.m.order(u) for u in self.ours]
        self.assertTrue(all(o.z>=0 for o in positions))
        self.assertGreater(max(o.x for o in positions)-min(o.x for o in positions),70)
        self.assertEqual(len({o.z for o in positions}),1)

    def test_retarget_a_wavering_unit_in_contact(self):
        self.start()
        line=self.ours[0]
        line.fighting=True
        for foe,z in zip(self.foes[:2],(6,9)):
            foe.fighting=True
            foe.x,foe.z=line.x,z
        self.foes[1].hp=.3
        self.foes[1].wavering=True
        self.m.run_ticks(6,walk=False)
        self.m.assertTargets(line,self.foes[1])
        self.assertIn('short_line',self.m.rows(self.path,'field')[-1])

    def test_archers_keep_shooting_into_a_supported_fight(self):
        bow=self.m.shooter(x=-55,z=-50)
        self.start(foes=10)
        line,foe=self.ours[0],self.foes[0]
        line.fighting=foe.fighting=True
        foe.x,foe.z=line.x,8
        self.m.run_ticks(6,walk=False)
        self.m.assertTargets(bow,foe)
        self.assertFalse(self.m.order(bow).melee_mode)

    def test_support_is_within_reach_of_the_nearest_fight(self):
        self.start()
        line,helper=self.ours[:2]
        line.fighting=True
        foe=self.foes[0]
        foe.x,foe.z,foe.fighting=line.x,8,True
        self.m.run_ticks(6,walk=False)
        self.m.assertTargets(helper,foe)
        self.assertTrue(self.m.order(helper).run)

    def test_rear_rank_stays_clear_of_the_front(self):
        bow=self.m.shooter(x=-55,z=0)
        self.start(foes=10)
        self.assertEqual(self.m.order(bow).kind,'move')
        self.assertLess(self.m.order(bow).z,min(self.m.order(u).z for u in self.ours)-30)

    def test_reset_for_explicit_attack_drops_short_line(self):
        self.start()
        self.m.go('attack')
        self.m.run_ticks(6,walk=False)
        state=self.m.rows(self.path,'field')[-1]
        self.assertNotIn('short_line',state)
        self.assertNotIn('regroup',state)
        self.assertEqual(len(self.logs()),1)

    def test_direct_shooters_get_flank_lanes_outside_the_rear_rank(self):
        gun=self.m.shooter('guns',x=-42,z=0)
        bow=self.m.shooter('archers',x=42,z=0)
        self.start(foes=12)
        a,b=self.m.order(gun),self.m.order(bow)
        self.assertEqual(a.kind,'move')
        if b:
            self.assertEqual(b.kind,'move')
        rear=b or bow
        self.assertGreater(abs(a.x-rear.x),40)
        self.assertGreaterEqual(rear.z,bow.z)
        self.assertLess(rear.z,a.z-20)
        self.assertLess(a.z,min(self.m.order(u).z for u in self.ours))

    def test_ranged_spellcaster_does_not_use_short_line_reinforcement(self):
        mage=self.m.player('battle_mage',-55,-82,men=1,initial=1)
        self.m.give(mage,'storm')
        self.start(foes=12)
        line,foe=self.ours[0],self.foes[0]
        line.fighting=foe.fighting=True
        foe.x,foe.z=line.x,8
        self.m.run_ticks(6,walk=False)
        self.assertIn('short_line',self.m.rows(self.path,'field')[-1])
        self.assertFalse(self.m.target(mage) and self.m.target(mage).id==foe.id)
