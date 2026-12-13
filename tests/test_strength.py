"""Frozen budget and deployment invariants for mirrors and stronger armies."""
import unittest
from collections import Counter
from itertools import combinations, permutations

from tests import GAME, requires_game
from tests import test_general as g
from tools import strength_benchmark as drill


@requires_game
class StrengthDrills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles, cls.pools = drill.fb.database(GAME)
        cls.schedule = list(drill.schedule(cls.pools, 3989))
        cls.by_tier = {tier: [task for k, task in cls.schedule if k == tier] for tier in drill.TIERS}

    def test_equal_mirrors_match_every_card_and_position(self):
        mirrors = self.by_tier[drill.TIERS[0]]
        pairs = self.by_tier[drill.TIERS[1]]
        self.assertEqual(len(mirrors), len(pairs))
        for same, cross in zip(mirrors, pairs):
            i, side, a, b, terrain, foe, seed = same
            self.assertEqual(a.units, b.units)
            self.assertEqual(a.units, cross[2].units)
            self.assertEqual(a.price, cross[3].price)
            self.assertNotEqual(b.faction, cross[3].faction)
            gap, _ = drill.fb.arena.MAPS[terrain]
            self.assertEqual(list(drill.fb.formation(a, gap, seed)), list(drill.fb.formation(b, gap, seed)))
            self.assertEqual((terrain, foe, seed), cross[4:])

    def test_every_faction_plays_every_opponent_in_both_directions(self):
        names = drill.fb.playable(self.pools)
        for tier in drill.TIERS[1:]:
            pairs = self.by_tier[tier]
            self.assertEqual(Counter((t[2].faction, t[3].faction) for t in pairs),
                             Counter(permutations(names, 2)))
            self.assertEqual({t[2].style for t in pairs}, set(drill.fb.STYLES))
            self.assertEqual({t[5] for t in pairs}, {'proxy', 'groups'})
            self.assertEqual({t[4] for t in pairs}, set(drill.fb.arena.MAPS))

    def test_advantage_is_from_unmodified_cards_and_budgets(self):
        for tier in drill.TIERS[2:]:
            for _, _, a, b, *_ in self.by_tier[tier]:
                self.assertGreater(a.price, b.price)
                self.assertEqual(len(a.units) == len(b.units), tier == drill.TIERS[2])
                self.assertGreaterEqual(len(a.units), len(b.units))
                for army in (a, b):
                    self.assertEqual(sum(u.stats['value'] for u in army.units), army.price)
                    self.assertEqual(sum(u.role == 'lord' for u in army.units), 1)

    def test_default_and_reversed_unequal_match_rejected(self):
        task = self.by_tier[drill.TIERS[3]][0]
        for kw in ({}, {'underdog': True}, {'advantage': True, 'underdog': True}):
            with self.assertRaises(AssertionError):
                drill.fb.duel(task, **kw)
        with self.assertRaises(ValueError):
            drill.battle((drill.TIERS[0], self.by_tier[drill.TIERS[1]][0]))

    def test_advantage_uses_identical_combat_math(self):
        m = g.GeneralTests()
        m.setUp()
        self.addCleanup(m.doCleanups)
        for code in drill.fb.arena.MOCK:
            m.lua.execute(code)
        # Both units are in melee at the start. Only the test price differs.
        stats = dict(hp_each=80, attack=32, defence=32, vs_large=0, vs_inf=0,
                     interval=4.3, damage=21, ap=7, armour=40, charge=14, fighting=True)
        a = m.player('swords', 0, 0, value=800, **stats)
        b = m.enemy('swords', 0, 6, value=200, **stats)
        m.go('auto')
        own, other, _, _ = m.g.duel(m.general, 'groups', 1, False, True)
        self.assertLess(own, 1)
        self.assertGreater(own, 0)
        self.assertAlmostEqual(own, other)
        self.assertAlmostEqual(a.hp, b.hp)

    def test_pack_override_includes_its_own_profile_values(self):
        data = 'local GENERAL_DATA = {["units"]={["soldier"]={2,450,3.5}},["uses"]={}}'
        scripts = drill.fb.arena.PackedCommander(data + '\n-- Battle commander\n-- Separate battle runtime:')
        self.assertEqual(scripts.units, {'soldier': [2, 450, 3.5]})
        self.assertFalse(scripts.free_fire_default)
        enabled = data.replace('["units"]', '["friendly_fire_off"]=true,["units"]')
        preset = drill.fb.arena.PackedCommander(enabled + '\n-- Battle commander\n-- Separate battle runtime:')
        self.assertTrue(preset.free_fire_default)
        self.assertEqual(preset.units, scripts.units)
        broken = data.replace('["soldier"]={2,450,3.5}', '["soldier"]=nil')
        with self.assertRaises(ValueError):
            drill.fb.arena.PackedCommander(broken + '\n-- Battle commander\n-- Separate battle runtime:')

    def test_known_card_price_is_not_the_most_expensive_variant(self):
        for row in drill.fb._rows(GAME, 'main_units_tables'):
            if row['unit'] in self.profiles and row['num_men'] and not row['is_naval'] and row['multiplayer_cost'] > 0:
                self.assertEqual(self.profiles[row['unit']][1], row['multiplayer_cost'], row['unit'])

    def test_ranged_metadata_is_per_model_and_per_engine(self):
        from general_data import ranged_rate
        projectile = dict(damage=40, ap_damage=10, shots_per_volley=2, projectile_number=3, base_reload_time=10)
        blast = dict(detonation_damage=25, detonation_damage_ap=5)
        self.assertEqual(ranged_rate(projectile, blast), 48)
        self.assertEqual(ranged_rate(dict(projectile, base_reload_time=0), {}), 0)
        gun = self.profiles['wh_main_emp_art_great_cannon']
        self.assertGreater(gun[18], 0)
        self.assertGreater(gun[19], 0)
        self.assertGreater(gun[20], 0)
        self.assertGreater(gun[21], 0)

    def test_saved_toggle_takes_precedence_over_automatic_pack_default(self):
        from unittest.mock import patch

        class WithAddon(dict):
            free_fire_default = True

        task = self.by_tier[drill.TIERS[0]][0]
        drill.fb.prepare(self.profiles, WithAddon())
        self.addCleanup(drill.fb.prepare, self.profiles, {})
        for saved, expected in ((None, True), (False, False), (True, True)):
            game = g.GeneralTests()
            self.addCleanup(game.doCleanups)
            with patch.object(drill.fb.arena, 'GeneralTests', return_value=game):
                drill.battle((drill.TIERS[0], task), free_fire=saved)
            self.assertIs(game.g.free_fire, expected)

    def test_settings_are_isolated_from_opponent_and_shared_roster(self):
        from unittest.mock import patch
        drill.fb.prepare(self.profiles, {})
        task = next(t for t in self.by_tier[drill.TIERS[0]] if any(u.stats['reach'] for u in t[2].units))
        original = [dict(u.stats) for u in task[2].units]
        expected = sorted(row['reach'] for row in original)
        for bonus, free in [(100, True), (1000, False), (0, True), (0, False)]:
            game = g.GeneralTests()
            self.addCleanup(game.doCleanups)
            with patch.object(drill.fb.arena, 'GeneralTests', return_value=game):
                outcome = drill.battle((drill.TIERS[0], task), range_bonus=bonus, free_fire=free)
            ours = game.g.player_armies[1]['items']
            theirs = game.g.enemy_armies[1]['items']
            self.assertEqual(sorted(u.reach for u in theirs.values()), expected)
            self.assertEqual(sorted(u.reach for u in ours.values()), [v*(1+bonus/100) for v in expected])
            self.assertIs(game.g.free_fire, free)
            self.assertEqual(outcome['我方预算'], outcome['对方预算'])
            self.assertEqual([u.stats for u in task[2].units], original)
        for bonus in [-1, 1001, float('nan')]:
            with self.assertRaises(ValueError):
                drill.fb.duel(task, range_bonus=bonus)


class FullLineTests(unittest.TestCase):
    def setUp(self):
        self.m = g.GeneralTests()
        self.m.setUp()
        self.addCleanup(self.m.doCleanups)
        self.path = self.m.journalled()
        self.m.general = self.m.lua.execute("""return NEW_GENERAL(bm, {
            data=DATA, journal_file=journal_path, free_fire=function() return free_fire end,
            log=function(t) env_logs[#env_logs+1]=t end})""")
        self.m.g.attacker_side = True

    def deploy(self, ours='swords ' * 8, theirs=None, distance=250, doctrine='auto', before=None):
        m = self.m

        def side(add, roster, z):
            result = []
            for i, key in enumerate(roster.split()):
                params = {}
                if key in ('mortar', 'cannon', 'guns', 'archers'):
                    arty = key in ('mortar', 'cannon')
                    params.update(ammo=30, start_ammo=30, reach=375 if arty else 160,
                                  class_='art_fld' if arty else 'inf_mis')
                result.append(add(key, (i - (len(roster.split()) - 1) / 2) * 33, z, **params))
            return result

        self.ours = side(m.player, ours, 0)
        self.foes = side(m.enemy, theirs or ours, distance)
        if before:
            before()
        m.go(doctrine)
        m.run_ticks(1, walk=False)

    def logs(self, event='regroup'):
        return self.m.rows(self.path, event)

    def advance(self, ticks):
        self.m.run_ticks(ticks, walk=False)
        self.assertFalse(any('tick failed' in line for line in self.m.g.env_logs.values()))

    def test_full_line_uses_distinct_positions_and_returns_to_the_fight(self):
        self.deploy()
        self.assertEqual(self.logs()[0]['formation'], 'compact')
        orders = [self.m.order(r) for r in self.ours]
        self.assertTrue(all(o and o.kind == 'move' and o.z > 0 for o in orders))
        self.assertEqual(len({(round(o.x), round(o.z)) for o in orders}), len(orders))
        self.advance(16)  # a stationary opponent cannot trigger repeat assembly
        state = self.logs('field')[-1]
        self.assertNotIn('regroup', state)
        self.assertNotIn('underdog', state)
        self.assertNotIn('severe', state)
        self.assertIn('counterattack', state)
        self.assertEqual(len(self.logs()), 1)

    def test_indirect_regiments_keep_their_screen(self):
        self.deploy('swords ' * 4 + 'archers ' * 4)
        self.assertEqual(self.logs()[0]['formation'], 'compact')
        orders = [self.m.order(u) for u in self.ours]
        rear = [o.z if o else u.z for o, u in zip(orders[4:], self.ours[4:])]
        self.assertGreaterEqual(min(rear), 0)
        self.assertLess(max(rear), min(o.z for o in orders[:4]))

    def test_twenty_units_resume_march_together_after_opening(self):
        self.deploy('swords ' * 20, distance=360)
        self.m.run_ticks(12, walk=True)
        moving = [u for u in self.ours if self.m.order(u) and self.m.order(u).kind == 'move']
        # The foremost rank can already be at the next waypoint.
        self.assertGreaterEqual(len(moving), 18)
        self.assertTrue(all(self.m.order(u).z > u.z for u in moving))
        self.assertFalse(any(o.get('urgent') and o['kind'] == 'move' for o in self.logs('order')))
        self.advance(5)  # allow for the journal's five-second sampling interval
        self.assertNotIn('regroup', self.logs('field')[-1])

    def check_mixed_positions(self, foot, boundary=None):
        def constrain():
            if boundary is not None:
                for unit in self.ours:
                    unit.can_reach_position = self.m.lua.eval(
                        'function(self,p) return p:get_z() <= ' + str(boundary) + ' end')

        self.deploy('lord ' + 'swords ' * foot + 'archers ' * (19 - foot),
                    distance=360, before=constrain)
        self.assertTrue(self.logs())
        positions = []
        for u in self.ours:
            order = self.m.order(u)
            if order:
                self.assertEqual(order.kind, 'move')
                self.assertGreaterEqual(order.z, u.z)
                if boundary is not None:
                    self.assertLessEqual(order.z, boundary)
            positions.append((order.x, order.z) if order else (u.x, u.z))
        self.assertTrue(any(z > 0 for x, z in positions))
        for (x, z), (x2, z2) in combinations(positions, 2):
            self.assertGreaterEqual((x-x2)**2 + (z-z2)**2, 18**2 - .001)

    def test_sword_and_archer_ranks_do_not_share_clamped_positions(self):
        self.check_mixed_positions(9)

    def test_archer_heavy_opening_spreads_across_the_rear(self):
        self.check_mixed_positions(5)

    def test_shortened_opening_positions_are_spaced_after_projection(self):
        self.check_mixed_positions(13, boundary=31)

    def test_existing_depth_keeps_front_compact_and_support_centred(self):
        def separate():
            for u in self.ours[10:]:
                u.z = -60
            for u in self.foes[10:]:
                u.z = 420
        self.deploy('lord ' + 'swords ' * 9 + 'archers ' * 10, distance=360, before=separate)
        orders = [self.m.order(u) or u for u in self.ours]
        front, rear = orders[:10], orders[10:]
        self.assertGreaterEqual(len({round(o.z) for o in front}), 3)
        self.assertLess(max(o.z for o in rear), min(o.z for o in front))
        self.assertLess(abs(sum(o.x for o in front) - sum(o.x for o in rear)) / 10, 18)
        for a, b in combinations(orders, 2):
            self.assertGreaterEqual((a.x-b.x)**2 + (a.z-b.z)**2, 18**2 - .001)

    def test_direct_regiments_take_the_sides_while_battery_opens_fire(self):
        def different_ranges():
            for side in (self.ours, self.foes):
                side[4].reach = 145
                side[5].reach = 180
        self.deploy('swords ' * 4 + 'guns ' * 3 + 'mortar', before=different_ranges)
        self.assertEqual(self.logs()[0]['formation'], 'crossfire')
        orders = [self.m.order(u) for u in self.ours]
        self.assertEqual(orders[-1].kind, 'attack')
        self.assertFalse(orders[-1].melee_mode)
        self.assertTrue(all(o.z >= self.ours[-1].z for o in orders[4:-1]))
        self.assertLess(max(o.z for o in orders[4:-1]), min(o.z for o in orders[:4]))
        self.assertGreater(max(o.x for o in orders[4:-1]), max(o.x for o in orders[:4]))
        self.assertLess(min(o.x for o in orders[4:-1]), min(o.x for o in orders[:4]))

    def test_fixed_battery_stays_on_station_and_shoots(self):
        def fixed():
            self.ours[-1]['class'] = 'art_fix'
        self.deploy('swords ' * 7 + 'mortar', before=fixed)
        self.assertEqual(self.m.order(self.ours[-1]).kind, 'attack')
        self.advance(35)
        self.assertFalse(any(o.order.kind == 'move' and o.unit == self.ours[-1].id
                             for o in self.m.g.order_log.values()))

    def test_three_matching_direct_regiments_turn_as_a_volley(self):
        self.deploy('swords ' * 4 + 'guns ' * 3 + 'mortar')
        self.assertEqual(self.logs()[0]['formation'], 'pivot')

    def test_pivot_does_not_order_another_lateral_sweep_or_withdrawal(self):
        self.deploy('swords ' * 4 + 'guns ' * 4, 'swords ' * 8, distance=340)
        self.assertEqual(self.logs()[0]['formation'], 'pivot')
        for foe in self.foes:
            foe.z -= 55
        self.advance(46)
        moves = [o.order for o in self.m.g.order_log.values()
                 if o.order.kind == 'move' and o.unit == self.ours[0].id]
        self.assertTrue(moves)
        self.assertTrue(all(o.z >= self.ours[0].z for o in moves))
        self.assertTrue(all(abs(o.x - moves[0].x) <= 50 for o in moves))
        self.advance(55)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.assertEqual(len(self.logs()), 1)

    def test_early_contact_ends_opening_immediately(self):
        self.deploy()
        self.ours[0].fighting = True
        self.foes[0].fighting = True
        self.foes[0].z = 8
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.ours[0].fighting = self.foes[0].fighting = False
        self.foes[0].z = 220
        self.advance(8)
        self.assertEqual(len(self.logs()), 1)

    def test_multiple_units_under_fire_cancel_assembly(self):
        self.deploy()
        for r in self.ours[:3]:
            r.shot_at = True
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])

    def test_blocked_slot_prevents_an_isolated_move(self):
        self.deploy(before=lambda: setattr(self.ours[1], 'no_path', True))
        self.assertFalse(self.logs())

    def test_cannot_trigger_with_only_a_small_player_detachment(self):
        def unavailable():
            for r in self.ours[:5]:
                r.controllable = False
        self.deploy('swords ' * 11, before=unavailable)
        self.assertFalse(self.logs())

    def test_replacement_unit_does_not_inherit_another_slot(self):
        self.deploy()
        self.ours[0].leaving = True
        fresh = self.m.player('swords', 200, -30)
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.assertEqual(len(self.logs()), 1)
        self.assertFalse(self.m.order(fresh) and self.m.order(fresh).kind == 'move'
                         and self.m.order(fresh).z < -100)

    def test_player_can_take_over_mid_assembly(self):
        self.deploy()
        unit = self.ours[0]
        self.m.g.selected_ids[unit.id] = True
        self.m.g.game_speed = 0
        self.m.general.player_order()
        self.m.g.game_speed = 1
        self.assertTrue(self.m.general.paused(unit.id))
        start = len(self.m.g.order_log)
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.assertFalse(any(o.unit == unit.id for o in list(self.m.g.order_log.values())[start:]))

    def test_full_strength_explicit_attack_does_not_form_up(self):
        self.deploy(doctrine='attack')
        self.assertFalse(self.logs())

    def test_full_strength_explicit_hold_does_not_form_up(self):
        self.deploy(doctrine='hold')
        self.assertFalse(self.logs())

    def test_auto_change_to_hold_clears_the_previous_shape(self):
        self.deploy()
        self.m.go('hold')
        self.advance(6)
        state = self.logs('field')[-1]
        self.assertNotIn('formation', state)
        self.assertNotIn('counterattack', state)
        self.assertNotIn('regroup', state)

    def test_enemy_already_in_reach_skips_the_opening(self):
        self.deploy(distance=16)
        self.assertFalse(self.logs())

    def test_clear_numerical_edge_keeps_one_cohesive_group(self):
        self.deploy('swords ' * 12, 'swords ' * 7)
        self.assertEqual(self.logs()[0]['formation'], 'compact')

    def test_reinforcing_enemy_cancels_the_old_opening(self):
        self.deploy()
        for i in range(6):
            self.m.enemy('swords', i*15, 330)
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.assertEqual(len(self.logs()), 1)
        self.assertFalse(any(o and o.kind == 'move' and o.z < -150
                             for o in (self.m.order(r) for r in self.ours)))

    def test_newly_blocked_position_ends_the_entire_assembly(self):
        self.deploy()
        self.ours[0].no_path = True
        self.advance(5)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.ours[0].no_path = False
        self.advance(6)
        self.assertEqual(len(self.logs()), 1)

    def test_no_orders_for_a_rampaging_unit_mid_assembly(self):
        self.deploy()
        self.ours[-1].rampaging = True
        start = len(self.m.g.order_log)
        self.advance(6)
        self.assertNotIn('regroup', self.logs('field')[-1])
        self.assertFalse(any(o.unit == self.ours[-1].id for o in list(self.m.g.order_log.values())[start:]))

    def test_range_refreshes_without_rebuilding_the_army(self):
        shooter = self.m.shooter(behaviours={'fire_at_will': True})
        foe = self.m.enemy('swords', 0, 255)
        self.m.go('hold')
        self.advance(3)
        self.assertFalse(self.m.order(shooter) and self.m.order(shooter).kind == 'attack')
        shooter.reach = 320
        self.advance(4)
        self.m.assertTargets(shooter, foe)
        shooter.reach = 160
        self.advance(4)
        self.assertNotEqual(self.m.order(shooter).kind, 'attack')
        self.assertEqual(self.logs('unit')[-2]['reach'], '160')

    def test_speed_changes_are_independent_of_observed_motion_and_range(self):
        shooter = self.m.shooter(speed=3)
        self.m.enemy('swords', 0, 300)
        self.m.go('hold')
        self.advance(3)
        for speed in (9, 3):
            shooter.speed = speed
            self.advance(6)
            seen = next(r for r in reversed(self.logs('unit')) if r['side'] == 'us')
            self.assertEqual(float(seen['speed']), speed)
            self.assertEqual(float(seen['pace']), 0)
            self.assertEqual(int(seen['reach']), 160)

    def test_actual_unit_range_can_override_an_old_nominal_reading(self):
        shooter = self.m.shooter(behaviours={'fire_at_will': True})
        foe = self.m.enemy('swords', 0, 230)
        shooter.missile_range = self.m.lua.eval('function() return 160 end')
        shooter.reach = 260
        self.m.go('hold')
        self.advance(3)
        self.m.assertTargets(shooter, foe)

    def test_stationary_bow_volley_uses_extended_range_from_first_tick(self):
        self.m.g.DATA.units.archers[21] = 160
        def boost():
            for r in self.ours[4:]:
                r.reach = 320
        self.deploy('swords ' * 4 + 'archers ' * 4, distance=280, before=boost)
        self.assertTrue(all(self.m.order(r).kind == 'attack' for r in self.ours[4:]))
        self.assertIn('range_edge', self.logs('field')[-1])
        self.assertEqual(self.logs()[0]['formation'], 'compact')
        self.assertEqual(int(self.logs()[0]['firing']), 4)
        self.assertTrue(0 < float(self.logs()[0]['advance']) <= 50)
        self.assertTrue(all(self.m.order(r).z > r.z for r in self.ours[:4]))

    def test_boosted_guns_keep_clear_when_friendly_fire_is_possible(self):
        self.m.g.DATA.units.guns[21] = 160

        def setup():
            for r in self.ours[4:]:
                r.reach = 320
                r.x, r.z = 0, 0
            for u in self.foes:
                u.x = 0
            self.ours[0].x, self.ours[0].z = 0, 50

        self.deploy('swords ' * 4 + 'guns ' * 4, distance=265, before=setup)
        gun = self.ours[-1]
        self.assertFalse(self.m.order(gun) and self.m.order(gun).kind == 'attack')
        self.m.g.free_fire = True
        self.advance(4)
        self.assertEqual(self.m.order(gun).kind, 'attack')
        self.m.g.free_fire = False
        self.advance(4)
        self.assertNotEqual(self.m.order(gun).kind, 'attack')

    def test_single_extended_shooter_opens_fire_from_deployment(self):
        self.m.g.DATA.units.archers[21] = 160
        self.deploy('swords ' * 7 + 'archers', distance=260,
                    before=lambda: setattr(self.ours[-1], 'reach', 320))
        shot = self.m.order(self.ours[-1])
        self.assertEqual(shot.kind, 'attack')
        self.assertFalse(shot.melee_mode)
        self.assertFalse(shot.run)
        self.assertGreater(self.m.order(self.ours[0]).z, self.ours[-1].z)

    def test_heavy_mobile_platforms_use_a_battery_screen(self):
        self.m.g.DATA.units.guns[1] += g.FLAGS['large']

        def group():
            for side in (self.ours, self.foes):
                for u in side[4:6]:
                    u.reach, u.initial, u.men = 315, 1, 1

        self.deploy('swords ' * 4 + 'guns guns archers archers', distance=240, before=group)
        self.assertEqual(self.logs()[0]['formation'], 'barrage')
        self.assertTrue(all(self.m.order(r).kind == 'attack' for r in self.ours[4:6]))

    def test_a_larger_force_opens_clear_lanes_for_both_wings(self):
        self.deploy('swords ' * 4 + 'guns ' * 4, 'swords ' * 5, distance=220)
        self.assertEqual(self.logs()[0]['formation'], 'crossfire')
        sides = [self.m.order(u).x if self.m.order(u) else u.x for u in self.ours[4:]]
        screen = [self.m.order(u).x for u in self.ours[:4]]
        self.assertTrue(all(x < min(screen) - 20 for x in sides[:2]))
        self.assertTrue(all(x > max(screen) + 20 for x in sides[2:]))

    def test_already_firing_with_more_units_does_not_require_a_long_pivot(self):
        self.m.g.DATA.units.guns[21] = 160

        def boosted():
            for u in self.ours[4:]:
                u.reach = 320

        self.deploy('swords ' * 4 + 'guns ' * 4, 'swords ' * 5, distance=220, before=boosted)
        self.assertEqual(self.logs()[0]['formation'], 'compact')
        self.assertTrue(all(self.m.order(u).kind == 'attack' for u in self.ours[4:]))

    def test_move_around_an_obstruction_when_only_one_enemy_remains(self):
        self.deploy(distance=150)
        for e in self.foes[1:]:
            e.routing = True
        self.foes[0].x, self.foes[0].z = 0, 80
        r = self.ours[3]
        self.advance(5)
        self.m.assertTargets(r, self.foes[0])
        self.assertIn('finishing', self.logs('field')[-1])
        self.advance(6)
        step = self.m.order(r)
        self.assertEqual(step.kind, 'move')
        self.assertGreater(abs(step.x - r.x), 35)
        r.x, r.z = step.x, step.z
        self.advance(4)
        self.m.assertTargets(r, self.foes[0])

    def blocked_volley(self):
        self.m.g.free_fire = True

        def obstacles():
            for e in self.foes:
                e.x = 0
            for u in (self.ours[3], self.ours[6], self.ours[7]):
                u.x = 0
            self.ours[3].z = 45

        self.deploy('swords ' * 4 + 'guns ' * 4, distance=135, before=obstacles)
        return self.ours[-1]

    def test_unrestricted_fire_repositions_only_after_a_blocked_volley(self):
        gun = self.blocked_volley()
        self.advance(9)
        self.assertEqual(self.m.order(gun).kind, 'attack')
        self.advance(5)
        step = self.m.order(gun)
        self.assertEqual(step.kind, 'move')
        self.assertGreater(abs(step.x - gun.x), 15)
        self.assertLess(abs(step.x - gun.x), 100)

    def test_actual_ammo_use_clears_the_stall_timer(self):
        gun = self.blocked_volley()
        self.advance(9)
        gun.ammo -= 1
        self.advance(9)
        self.assertEqual(self.m.order(gun).kind, 'attack')
        self.advance(7)
        self.assertEqual(self.m.order(gun).kind, 'move')

    def test_unrestricted_guns_cover_infantry_without_a_mobile_wing(self):
        self.m.g.free_fire = True
        self.deploy('swords ' * 6 + 'guns ' * 2, distance=144)
        self.assertEqual(self.logs()[0]['formation'], 'compact')
        self.assertTrue(all(self.m.order(u).kind == 'attack' for u in self.ours[-2:]))

    def test_slow_reload_is_not_mistaken_for_a_blocked_lane(self):
        self.m.g.free_fire = True
        self.m.g.DATA.units.guns[22] = 30
        self.deploy('swords ' * 4 + 'guns ' * 4, distance=140)
        self.advance(25)
        self.assertFalse(self.logs('silent'))
        self.assertTrue(all(self.m.order(r).kind == 'attack' for r in self.ours[4:]))
