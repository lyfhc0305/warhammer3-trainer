from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from lupa.lua51 import LuaRuntime

from general_data import FLAGS, USES, ability_use, flag_names, role_flags, tactical_role, unit_profiles
from tests import requires_game, ROOT, SRC


def flags(*names):
    return sum(FLAGS[n] for n in names)


def row(names, value, armour, vs_large=0, vs_inf=0, block=0, attack=32, defence=32, charge=14, hp=60,
        damage=21, ap=7, interval=4.3, splash=1, morale=60):
    """A unit_profiles row, with the numbers of Empire swordsmen as the baseline."""
    return [flags(*names), value, armour, vs_large, vs_inf, block, attack, defence, charge, hp,
            damage, ap, interval, splash, morale]


UNITS = {
    'swords': row(['melee', 'shield', 'brace'], 500, 40, block=35),
    'spears': row(['melee', 'anti_large', 'shield', 'brace'], 450, 40, vs_large=16, block=30, attack=26,
                  defence=42, damage=8, ap=20, interval=5.6),
    'knights': row(['melee', 'flanker', 'shock', 'large', 'shield'], 1100, 100, block=30, attack=34, defence=31,
                   charge=62, hp=100, damage=28, ap=12, interval=5.1),
    'archers': row(['ranged'], 450, 15, attack=18, defence=18, hp=50, damage=12, ap=4),
    'guns': row(['ranged', 'direct'], 600, 20, attack=18, defence=18, hp=55, damage=12, ap=4),
    'raiders': row(['ranged', 'harasser', 'flanker', 'large'], 500, 20, attack=20, defence=22, hp=80),
    'mortar': row(['ranged', 'arty'], 700, 15, attack=10, defence=10, hp=50),
    'cannon': row(['ranged', 'arty', 'direct'], 900, 15, attack=10, defence=10, hp=50),
    'streltsi': row(['hybrid'], 800, 70, damage=9, ap=25, hp=75),
    'wizard': row(['mage', 'high'], 700, 20, attack=20, defence=20, hp=3000, damage=30, ap=10, interval=4, splash=3),
    'battle_mage': row(['melee', 'mage', 'high'], 1100, 50, attack=45, defence=35, hp=4000, damage=90, ap=160,
                       interval=4, splash=4),
    'lord': row(['melee', 'high'], 1500, 90, vs_inf=10, attack=65, defence=45, charge=65, hp=4280, damage=140,
                ap=330, interval=4, splash=5),
    'dragon': row(['melee', 'high', 'large'], 2500, 120, vs_large=20, attack=64, defence=50, charge=45, hp=9416,
                  damage=145, ap=435, interval=3.8, splash=6),
    # Live HEF star dragon profile: flanker+large+melee, no high (21:27 fair log).
    'star_dragon': row(['melee', 'flanker', 'large'], 2500, 120, vs_large=20, attack=64, defence=50, charge=45,
                       hp=9416, damage=145, ap=435, interval=3.8, splash=6),
    # Ground single large flanker (brood horror / snow leopard class): not a cavalry pack.
    'brood_horror': row(['melee', 'flanker', 'large'], 1600, 90, vs_large=10, attack=55, defence=40, charge=40,
                        hp=7200, damage=120, ap=280, interval=4, splash=5),
    'rider_hero': row(['melee', 'flanker', 'shock', 'high', 'large'], 1300, 90, attack=60, defence=45, charge=50,
                      hp=4000, damage=120, ap=250, interval=4, splash=4),
    'giant': row(['melee', 'large'], 1400, 50, attack=65, defence=30, charge=40, hp=12612, damage=200, ap=500,
                 interval=4, splash=7),
    'plate': row(['melee'], 900, 120, attack=46, defence=60, charge=26, hp=123, damage=34, ap=14, interval=3.8),
    'rabble': row(['melee'], 150, 0, attack=14, defence=14, hp=40, damage=10, ap=2),
}
# key -> [use index, mask, range, area, mana, recharge, uses, wind up, duration, danger]
SELF, FRIEND, ENEMY, GROUND = 1, 2, 4, 8


def ability(use, mask, reach=120, area=0, mana=0, recharge=30, uses=-1, wind=0, danger=32):
    return [USES.index(use) + 1, mask, reach, area, mana, recharge, uses, wind, 20, danger]


ABILITIES = {
    'cure': ability('heal', SELF | FRIEND),
    'smite': ability('nuke', ENEMY | GROUND, 200, 20, 8),
    'smite_upgraded': ability('nuke', ENEMY | GROUND, 200, 20, 20),
    'curse': ability('hex', ENEMY, 150),
    'aura': ability('bless', 0, 0, 40),
    'rage': ability('self', 0, 0, 0),
    'bolt': ability('snipe', ENEMY, 300, 0, 5),
    'raise': ability('summon', GROUND, 150),
    'wall': ability('nuke', GROUND, 100, 30),
    'rally_cry': ability('rally', 0, 0, 50),
    'once': ability('hex', ENEMY, 150, uses=1),
    'storm': ability('nuke', ENEMY | GROUND, 150, 10, 13),
    'storm_upgraded': ability('nuke', ENEMY | GROUND, 150, 10, 19),
    'long_bolt': ability('snipe', ENEMY, 300, mana=5),
    'hail': ability('nuke', ENEMY, 200, 0, 8, recharge=1),
    'drift': ability('nuke', ENEMY | GROUND, 200, 10, danger=80),
    'harmless': ability('nuke', ENEMY | GROUND, 200, 10, danger=0),
    'slow_cast': ability('snipe', ENEMY, 300, wind=5),
    'spin': ability('always', ENEMY | GROUND, 120),
    'lash': ability('self', ENEMY, 100),
    'ground_buff': ability('self', GROUND, 100),
    'own_ward': ability('bless', SELF | GROUND, 100),
}


class GeneralTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute((ROOT / 'tests/battlefield_mock.lua').read_text(encoding='utf-8'))
        self.lua.execute((SRC / 'ingame/general.lua').read_text(encoding='utf-8') + '\n'
                         + (SRC / 'ingame/general_tactics.lua').read_text(encoding='utf-8')
                         + '\nNEW_GENERAL = new_general; EDGE = combat_edge\n'
                         + 'TUNE = setmetatable({}, {__index=function(_, k)\n'
                         + '    if TACTICS_TUNE[k] ~= nil then return TACTICS_TUNE[k] end\n'
                         + '    return GENERAL_TUNE[k]\nend})\n'
                         + 'JOURNAL = GENERAL_JOURNAL; NEW_JOURNAL = new_general_journal\n')
        self.g = self.lua.globals()
        self.g.DATA = self.table({'flags': FLAGS, 'uses': list(USES), 'units': UNITS, 'abilities': ABILITIES})
        self.g.env_logs = self.lua.table()
        self.general = self.lua.execute('''
            return NEW_GENERAL(bm, {data=DATA, log=function(t) env_logs[#env_logs+1]=t end,
                report=function(t) reported=t end, free_cooldowns=function() return free_cooldowns end,
                free_winds=function() return free_winds end,
                free_fire=function() return free_fire end})
        ''')

    def table(self, value):
        if isinstance(value, dict):
            return self.lua.table_from({k: self.table(v) for k, v in value.items()})
        if isinstance(value, (list, tuple)):
            return self.lua.table_from([self.table(v) for v in value])
        return value

    def extras(self, extra):
        if 'class_' in extra:
            extra['class'] = extra.pop('class_')
        return self.table(extra)

    def player(self, key, x, z, **extra):
        return self.g.add_player(key, x, z, self.extras(extra))

    def enemy(self, key, x, z, **extra):
        return self.g.add_enemy(key, x, z, self.extras(extra))

    def shooter(self, key='archers', x=0, z=0, reach=160, **extra):
        return self.player(key, x, z, reach=reach, ammo=30, start_ammo=30, class_='inf_mis', **extra)

    def run_ticks(self, count=1, walk=True, gap=1000):
        for _ in range(count):
            self.g.clock = self.g.clock + gap
            self.general.tick()
            if walk:
                self.g.march(gap / 1000)

    def go(self, doctrine=None):
        self.general.set_mode('all')
        while doctrine and self.general.doctrine() != doctrine:
            self.general.cycle_doctrine()

    def order(self, unit):
        return self.g.orders[unit.id]

    def target(self, unit):
        order = self.order(unit)
        return order and order.target

    def assertTargets(self, unit, target):
        self.assertIsNotNone(self.order(unit), 'no order')
        self.assertEqual(self.order(unit).kind, 'attack')
        self.assertEqual(self.target(unit).id, target.id)

    # Handing over -------------------------------------------------------------------
    def test_nothing_happens_while_switched_off(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 40)
        self.run_ticks(3)
        self.assertEqual(len(self.g.order_log), 0)

    def test_orders_leave_units_with_the_player(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(unit).kind, 'attack')
        self.assertFalse(unit.script_held)

    def test_all_but_lord_leaves_the_commander_alone(self):
        lord = self.player('lord', 0, 0, lord=True)
        line = self.player('swords', 30, 0)
        self.enemy('swords', 0, 50)
        self.general.set_mode('no_lord')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(lord))
        self.assertIsNotNone(self.order(line))

    def test_reinforcements_mode_only_takes_later_arrivals(self):
        first = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.general.set_mode('reinforcements')
        self.run_ticks(1, walk=False)
        late = self.player('swords', 30, 0)
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(first))
        self.assertIsNotNone(self.order(late))

    def test_reinforcements_are_those_arriving_after_the_start_not_after_the_click(self):
        first = self.player('swords', 0, 0)
        waiting = self.player('swords', 0, -300, deployed=False)
        self.enemy('swords', 0, 50)
        self.run_ticks(1, walk=False)           # the battle starts with the commander off
        late = self.player('swords', 30, 0)
        self.run_ticks(2, walk=False)
        self.general.set_mode('reinforcements')
        waiting.deployed = True
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(first))
        self.assertIsNotNone(self.order(late))
        self.assertIsNotNone(self.order(waiting))

    def test_allied_armies_are_never_ordered(self):
        self.g.add_ally('swords', 30, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(2, walk=False)
        self.assertEqual(len(self.g.order_log), 0)

    def test_deployment_and_cutscenes_give_no_orders(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.g.is_conflict = False
        self.run_ticks(1, walk=False)
        self.g.is_conflict = True
        self.g.in_cutscene = True
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.order_log), 0)
        self.g.in_cutscene = False
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.order_log), 1)

    def test_units_not_controllable_are_skipped(self):
        for extra in ({'controllable': False}, {'routing': True}, {'rampaging': True}):
            unit = self.player('swords', 0, 0, **extra)
            self.enemy('swords', 0, 50)
            self.go()
            self.run_ticks(1, walk=False)
            self.assertIsNone(self.order(unit), extra)
            self.g.reset_field()

    def test_a_locked_group_is_left_alone_and_the_rest_carry_on(self):
        stuck = self.player('swords', 0, 0, locked=True)
        self.g.locked_test_unit = stuck
        self.lua.execute("""
            local army=locked_test_unit:army()
            local create=army.create_unit_controller
            partial_releases,partial_clears=0,0
            function army:create_unit_controller()
                local uc=create(self)
                local add=uc.add_units
                function uc:add_units(u)
                    if u==locked_test_unit then
                        self.release_control=function() partial_releases=partial_releases+1 end
                        self.clear_all=function() partial_clears=partial_clears+1 end
                    end
                    return add(self,u)
                end
                return uc
            end
        """)
        self.give(stuck, 'rage')
        free = self.player('swords', 30, 0)
        self.enemy('swords', 0, 20)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(stuck))
        self.assertIsNotNone(self.order(free))
        self.assertIn('编组跳过 1 队', self.general.status())
        self.assertEqual((self.g.partial_releases, self.g.partial_clears), (1, 1))
        calls = len(self.g.order_log)
        refusals = len(self.g.env_logs)
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.order_log), calls)
        self.assertEqual(len(self.g.env_logs), refusals)

    # The player stays in command ----------------------------------------------------
    def test_a_players_order_wins_for_a_while(self):
        unit = self.player('swords', 0, 0)
        other = self.player('swords', 30, 0)
        foe = self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.selected_ids[unit.id] = True
        self.g.clock = self.g.clock + 700
        self.general.player_order()
        before = len(self.g.order_log)
        self.g.orders[unit.id] = None
        unit.idle = True
        other.idle = False
        self.run_ticks(3, walk=False)
        self.assertIsNone(self.order(unit))
        self.g.selected_ids[unit.id] = None
        self.run_ticks(14, walk=False)
        self.assertIsNotNone(self.order(unit))
        self.assertTargets(unit, foe)
        self.assertGreater(len(self.g.order_log), before)

    def test_orders_the_engine_echoes_at_once_are_not_the_players(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.g.echo_handler = self.general.player_order
        self.g.echo_mode = 'sync'
        self.go()
        self.g.selected_ids[unit.id] = True
        self.run_ticks(1, walk=False)
        self.assertFalse(self.general.paused(unit.id))

    def test_each_order_of_ours_comes_back_once_and_is_not_the_players(self):
        unit = self.player('swords', 0, 0)
        self.player('swords', 30, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.g.selected_ids[unit.id] = True
        self.run_ticks(1, walk=False)   # one order each
        self.g.clock = self.g.clock + 300
        self.general.player_order()
        self.general.player_order()
        self.assertFalse(self.general.paused(unit.id))
        self.general.player_order()     # nothing of ours is out any more: the player
        self.assertTrue(self.general.paused(unit.id))

    def test_abilities_come_back_like_orders(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True)
        self.give(wizard, 'bolt')
        self.enemy('lord', 0, 200, men=1, initial=1, fighting=True)
        self.player('swords', 50, 198, fighting=True)
        self.go('hold')
        self.g.selected_ids[wizard.id] = True
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.casts), 1)
        self.g.clock = self.g.clock + 300
        self.general.player_order()
        self.assertFalse(self.general.paused(wizard.id))

    def test_a_click_just_before_an_echo_still_holds_the_unit(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.selected_ids[unit.id] = True
        self.g.clock = self.g.clock + 100
        self.general.player_order()     # takes the place of the echo still on its way
        self.g.clock = self.g.clock + 200
        self.general.player_order()     # which then counts as the click
        self.assertTrue(self.general.paused(unit.id))

    def test_an_echo_that_never_comes_stops_being_waited_for(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.selected_ids[unit.id] = True
        self.g.clock = self.g.clock + self.g.TUNE.echo_wait + 100
        self.general.player_order()
        self.assertTrue(self.general.paused(unit.id))

    def test_an_order_given_while_paused_is_the_players_however_recent_ours_was(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.selected_ids[unit.id] = True
        self.g.game_speed = 0           # the clock stands still from here on
        self.general.player_order()
        self.assertTrue(self.general.paused(unit.id))

    def test_selected_units_can_be_handed_over_and_taken_back(self):
        unit = self.player('swords', 0, 0)
        other = self.player('swords', 30, 0)
        self.enemy('swords', 0, 50)
        self.g.selected_ids[unit.id] = True
        self.assertEqual(self.general.toggle_selected(), (True, 1))
        self.run_ticks(1, walk=False)
        self.assertTrue(self.general.managed(unit.id))
        self.assertIsNotNone(self.order(unit))
        self.assertIsNone(self.order(other))
        self.assertEqual(self.general.toggle_selected(), (False, 1))
        self.run_ticks(1, walk=False)
        self.assertFalse(self.general.managed(unit.id))

    def test_a_choice_shows_before_the_units_have_followed(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.g.selected_ids[unit.id] = True
        self.general.toggle_selected()
        self.assertTrue(self.general.managed(unit.id))
        self.assertEqual(self.general.toggle_selected(), (False, 1))
        self.assertFalse(self.general.managed(unit.id))

    def test_a_unit_taken_back_stays_out_of_the_all_mode(self):
        unit = self.player('swords', 0, 0)
        other = self.player('swords', 30, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.selected_ids[unit.id] = True
        self.general.toggle_selected()
        self.g.order_log = self.lua.table()
        self.run_ticks(4, walk=False)
        self.assertFalse(self.general.managed(unit.id))
        self.assertTrue(self.general.managed(other.id))

    def test_nothing_selected_is_reported_back(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.assertIsNone(self.general.toggle_selected())

    def test_a_broken_context_only_costs_the_selection_features(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.g.context_broken = True
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(unit))
        self.general.player_order()
        self.assertIsNone(self.general.toggle_selected())

    def test_switching_off_returns_what_the_commander_changed(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': True, 'skirmish': True, 'defend': False})
        self.player('swords', 0, 90)
        self.enemy('swords', 0, 92, fighting=True)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertFalse(archers.behaviours.skirmish)
        self.assertTrue(archers.behaviours.defend)
        self.assertFalse(archers.behaviours.fire_at_will)
        self.general.set_mode('off')
        released = archers.released
        self.run_ticks(1, walk=False)
        self.assertTrue(archers.behaviours.skirmish)
        self.assertFalse(archers.behaviours.defend)
        self.assertTrue(archers.behaviours.fire_at_will)
        self.assertGreater(archers.released, released)
        self.assertFalse(self.general.managed(archers.id))

    # Who fights whom ----------------------------------------------------------------
    def test_spears_take_the_cavalry_and_swords_the_infantry(self):
        spears = self.player('spears', 0, 0)
        swords = self.player('swords', 40, 0)
        cavalry = self.enemy('knights', 0, 60)
        infantry = self.enemy('swords', 40, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(spears, cavalry)
        self.assertTargets(swords, infantry)

    def test_cavalry_does_not_charge_a_free_spear_wall(self):
        knights = self.player('knights', 0, 0, class_='cav_shk', speed=9)
        self.player('swords', 60, 0)
        wall = self.enemy('spears', 0, 60)
        archers = self.enemy('archers', 120, 90, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        self.player('swords', 62, 58, fighting=True)
        self.enemy('swords', 64, 60, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotEqual(self.target(knights).id if self.target(knights) else None, wall.id)
        self.assertIsNotNone(self.order(knights))
        self.assertIsNotNone(archers)

    def test_ground_troops_ignore_flyers_they_cannot_reach(self):
        unit = self.player('swords', 0, 0)
        self.enemy('dragon', 0, 20, flying=True, flies=True)
        walker = self.enemy('swords', 0, 200)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, walker)

    def test_a_flyer_can_take_on_a_flyer(self):
        unit = self.player('dragon', 0, 0, flying=True, flies=True)
        foe = self.enemy('dragon', 0, 30, flying=True, flies=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, foe)

    def test_units_spread_over_the_enemy_instead_of_piling_on(self):
        ours = [self.player('swords', x, 0) for x in (0, 40, 80)]
        theirs = [self.enemy('swords', x, 60) for x in (0, 40, 80)]
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual({self.target(u).id for u in ours}, {u.id for u in theirs})

    def test_a_unit_keeps_its_target_instead_of_dithering(self):
        unit = self.player('swords', 0, 0)
        first = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, first)
        self.enemy('plate', 0, 55)
        self.run_ticks(3, walk=False)
        self.assertTargets(unit, first)

    def test_nobody_is_pulled_out_of_a_fight(self):
        unit = self.player('swords', 0, 0, fighting=True)
        self.enemy('swords', 0, 2, fighting=True)
        self.enemy('archers', 0, 100, reach=160, ammo=10, start_ammo=10)
        self.go('attack')
        self.run_ticks(3, walk=False)
        self.assertIsNone(self.order(unit))

    def test_a_routing_target_is_dropped_for_one_still_fighting(self):
        unit = self.player('swords', 0, 0)
        runner = self.enemy('swords', 0, 40)
        stand = self.enemy('swords', 30, 90)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, runner)
        runner.routing = True
        self.run_ticks(4, walk=False)
        self.assertTargets(unit, stand)

    def test_enemies_on_our_shooters_are_dealt_with_first(self):
        guard = self.player('swords', 0, 0)
        self.shooter(x=0, z=-30, fighting=True)
        raider = self.enemy('swords', 5, -28, fighting=True)
        self.enemy('plate', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(guard, raider)

    def test_cavalry_rides_around_a_fight_and_then_charges(self):
        knights = self.player('knights', 0, -120, class_='cav_shk', speed=9)
        self.player('swords', 0, 95, fighting=True)
        foe = self.enemy('swords', 0, 100, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        first = self.order(knights)
        self.assertEqual(first.kind, 'move')
        self.assertTrue(first.run)
        self.assertGreater(abs(first.x), 30)
        self.assertGreater(first.z, 100)
        widest = 0
        for _ in range(40):
            self.run_ticks(1)
            if knights.z > 80:
                widest = max(widest, abs(knights.x))
        self.assertGreater(widest, 30)    # came in from the side, not through the front
        self.assertTrue(any(o.unit == knights.id and o.order.kind == 'attack' and o.order.target.id == foe.id
                            for o in self.g.order_log.values()))

    def test_cavalry_goes_straight_in_when_the_way_around_is_blocked(self):
        knights = self.player('knights', 0, -120, class_='cav_shk', speed=9, no_path=True)
        self.player('swords', 0, 95, fighting=True)
        foe = self.enemy('swords', 0, 100, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(knights, foe)

    def test_cavalry_waits_for_the_lines_to_meet_unless_something_is_exposed(self):
        # 8s of riding against 12s of marching, and further off than a charge: it waits.
        knights = self.player('knights', 40, 0, class_='cav_shk', speed=9)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    def test_cavalry_further_out_leaves_early_to_land_with_the_line(self):
        # 13s of riding against 12s of marching: it goes now and arrives as the swords do.
        knights = self.player('knights', 100, 0, class_='cav_shk', speed=9)
        self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(knights, foe)

    def test_cavalry_too_far_to_land_with_the_line_waits_for_contact(self):
        knights = self.player('knights', 300, 0, class_='cav_shk', speed=9)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    def test_cavalry_rides_out_for_exposed_artillery(self):
        knights = self.player('knights', 100, 0, class_='cav_shk', speed=9)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        gun = self.enemy('mortar', 150, 300, reach=300, ammo=10, start_ammo=10, class_='art_fld')
        self.go('attack')
        self.run_ticks(1, walk=False)
        order = self.order(knights)
        self.assertTrue(order.kind == 'move' or self.target(knights).id == gun.id)

    def test_an_all_cavalry_army_does_not_wait_for_infantry(self):
        knights = self.player('knights', 0, 0, class_='cav_shk', speed=9)
        foe = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(knights))
        self.run_ticks(14)
        self.assertTrue(any(o.unit == knights.id and o.order.kind == 'attack' and o.order.target.id == foe.id
                            for o in self.g.order_log.values()))

    # Who the line goes for -----------------------------------------------------------
    def test_a_line_fights_the_line_and_leaves_what_is_behind_it_to_the_cavalry(self):
        ours = [self.player('swords', x, 0) for x in (0, 40, 80)]
        front = [self.enemy('swords', x, 70) for x in (0, 40, 80)]
        self.enemy('archers', 40, 100, reach=160, ammo=10, start_ammo=10)
        self.enemy('lord', 0, 95, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual({self.target(u).id for u in ours}, {u.id for u in front})

    def test_cavalry_is_who_goes_for_what_stands_behind_the_line(self):
        self.player('swords', 0, 60, fighting=True)
        self.enemy('swords', 0, 63, fighting=True)
        knights = self.player('knights', 120, 60, class_='cav_shk', speed=9)
        archers = self.enemy('archers', 120, 130, reach=160, ammo=10, start_ammo=10)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(knights, archers)

    def test_infantry_does_not_run_after_faster_skirmishers(self):
        unit = self.player('swords', 0, 0)
        self.enemy('raiders', 0, 60, speed=9, reach=100, ammo=10, start_ammo=10, class_='cav_mis')
        foe = self.enemy('swords', 40, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, foe)

    def test_a_skirmisher_within_reach_is_fair_game(self):
        unit = self.player('swords', 0, 0)
        raiders = self.enemy('raiders', 0, 30, speed=9, reach=100, ammo=10, start_ammo=10, class_='cav_mis')
        self.enemy('swords', 40, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, raiders)

    def test_units_take_what_stands_in_front_of_them_rather_than_cross_paths(self):
        left = self.player('swords', -60, 0)
        right = self.player('swords', 60, 0)
        ahead_left = self.enemy('swords', -60, 70)
        ahead_right = self.enemy('swords', 60, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(left, ahead_left)
        self.assertTargets(right, ahead_right)

    def test_with_a_choice_of_equal_distance_a_unit_takes_the_fight_it_wins(self):
        unit = self.player('swords', 0, 0)
        self.enemy('plate', -30, 60)
        soft = self.enemy('rabble', 30, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, soft)

    def test_the_numbers_behind_a_fight(self):
        edge = self.lua.eval('''function(a_key, a_men, a_hp, e_key, e_men, e_hp)
            local function rec(key, men, strength)
                local row, s = DATA.units[key], {}
                s.attack, s.defence, s.hp, s.damage, s.ap_damage, s.interval, s.splash = row[7], row[8], row[10], row[11], row[12], row[13], row[14]
                s.armour, s.vs_large, s.vs_inf = row[3], row[4], row[5]
                s.single, s.large, s.initial = men == 1, row[1] % 512 >= 256, men
                return {s=s, men=men, strength=strength}
            end
            return EDGE(rec(a_key, a_men, a_hp), rec(e_key, e_men, e_hp))
        end''')
        self.assertGreater(edge('lord', 1, 1, 'swords', 100, 1), 2)
        self.assertLess(edge('lord', 1, 1, 'giant', 1, 1), 1)
        self.assertGreater(edge('plate', 100, 1, 'swords', 100, 1), 1.5)
        self.assertGreater(edge('swords', 100, 1, 'swords', 100, .3), 1.5)      # a beaten unit is easy
        self.assertEqual(round(edge('swords', 100, 1, 'swords', 100, 1), 5), 1)

    def test_a_lord_does_not_pick_a_fight_it_cannot_win(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.player('swords', 80, 40, fighting=True)
        self.enemy('swords', 80, 43, fighting=True)
        giant = self.enemy('giant', 0, 60, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotEqual(self.target(lord).id if self.target(lord) else None, giant.id)

    def test_a_lord_goes_where_its_men_are_fighting_when_nothing_suits_it(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.player('swords', 80, 60, fighting=True)
        self.enemy('giant', 80, 63, fighting=True, men=1, initial=1)
        self.enemy('giant', 0, 40, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(lord).kind, 'move')
        self.assertLess(abs(self.order(lord).x - 80), 30)

    def test_a_lord_takes_a_fight_it_wins(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        foe = self.enemy('swords', 0, 50)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(lord, foe)

    # Charging again -------------------------------------------------------------------
    def melee_knights(self, enemy='swords', **extra):
        knights = self.player('knights', 0, 0, class_='cav_shk', speed=9, fighting=True, **extra)
        foe = self.enemy(enemy, 0, 3, fighting=True)
        self.go('attack')
        return knights, foe

    def test_shock_cavalry_rides_out_of_a_melee_and_charges_again(self):
        knights, foe = self.melee_knights()
        self.run_ticks(5, walk=False)
        self.assertIsNone(self.order(knights))
        self.run_ticks(2, walk=False)
        order = self.order(knights)
        self.assertEqual(order.kind, 'move')
        self.assertTrue(order.run)
        self.assertLess(order.z, -30)
        knights.fighting = False
        foe.fighting = False
        self.run_ticks(9)
        self.assertTargets(knights, foe)
        self.assertTrue(self.order(knights).run)

    def test_spears_make_cavalry_ride_out_sooner(self):
        knights, _ = self.melee_knights('spears')
        self.run_ticks(6, walk=False)
        self.assertEqual(self.order(knights).kind, 'move')

    def test_cavalry_stays_to_finish_what_is_breaking(self):
        knights, foe = self.melee_knights()
        foe.wavering = True
        self.run_ticks(12, walk=False)
        self.assertIsNone(self.order(knights))
        foe.wavering = False
        foe.hp = .2
        self.run_ticks(12, walk=False)
        self.assertIsNone(self.order(knights))

    def test_blown_horses_stay_where_they_are(self):
        knights, _ = self.melee_knights(fatigue='threshold_exhausted')
        self.run_ticks(12, walk=False)
        self.assertIsNone(self.order(knights))

    def test_cavalry_stays_in_when_there_is_nowhere_to_ride(self):
        knights, _ = self.melee_knights(no_path=True)
        self.run_ticks(12, walk=False)
        self.assertIsNone(self.order(knights))

    def test_only_shock_cavalry_rides_out(self):
        foot = self.player('swords', 0, 0, fighting=True)
        self.enemy('swords', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(15, walk=False)
        self.assertIsNone(self.order(foot))

    def test_cavalry_does_not_yo_yo(self):
        knights, _ = self.melee_knights()
        self.run_ticks(30, walk=False)
        moves = [o for o in self.g.order_log.values() if o.unit == knights.id and o.order.kind == 'move']
        self.assertLessEqual(len(moves), 2)

    # Who rides when -------------------------------------------------------------------
    def lines_close(self):
        """Infantry 70m apart, so the battle has begun but nobody has met anybody."""
        line = self.player('swords', 100, 0)
        foe = self.enemy('swords', 100, 70)
        return line, foe

    def mortar(self, x, z):
        return self.enemy('mortar', x, z, class_='art_fld', reach=300, ammo=20, start_ammo=20)

    def test_cavalry_does_not_ride_through_the_enemy_for_what_is_behind_it(self):
        self.lines_close()
        knights = self.player('knights', 0, 0, speed=9)
        self.enemy('spears', 0, 75)
        gun = self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotAfter(knights, gun)
        order = self.order(knights)
        self.assertFalse(order and order.kind == 'move' and abs(order.x) < 45 and order.z > 60)

    def test_a_ride_along_the_flank_is_still_open(self):
        self.lines_close()
        knights = self.player('knights', -200, 0, speed=9)
        gun = self.mortar(-300, 200)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(knights))
        self.assertEqual(self.order(knights).target.id if self.order(knights).kind == 'attack' else gun.id, gun.id)

    def test_flyers_go_over_what_stands_in_the_way(self):
        self.lines_close()
        knights = self.player('knights', 0, 0, speed=9, flies=True)
        self.enemy('spears', 0, 75)
        self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(knights))

    def test_cavalry_does_not_go_in_ahead_of_the_line(self):
        self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        self.enemy('swords', -90, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    def test_only_men_on_foot_getting_stuck_in_releases_the_cavalry(self):
        self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        other = self.player('knights', -300, 0, speed=9, fighting=True)
        self.enemy('swords', -300, 3, fighting=True)
        self.enemy('swords', -90, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))
        self.assertIsNone(self.order(other))

    def test_cavalry_goes_once_the_line_has_met_them(self):
        line, foe = self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        self.go('attack')
        line.fighting, foe.fighting = True, True
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(knights))

    def test_cavalry_does_not_wait_for_ever(self):
        self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        self.enemy('swords', -90, 70)
        self.go('attack')
        self.run_ticks(int(self.g.TUNE.charge_wait / 1000), walk=False)
        self.assertIsNone(self.order(knights))
        self.run_ticks(2, walk=False)
        self.assertIsNotNone(self.order(knights))

    def test_cavalry_rides_to_stop_what_is_coming_for_our_casters(self):
        self.lines_close()
        wizard = self.player('wizard', 40, -60, men=1, initial=1, magic=True)
        knights = self.player('knights', -150, 0, speed=9)
        raider = self.enemy('knights', 0, 100, speed=9, aimed_at=wizard)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.target(knights).id, raider.id)

    def test_cavalry_meets_horse_that_comes_close_but_not_spears(self):
        self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        rider = self.enemy('knights', -150, 60, speed=9)
        self.enemy('spears', -180, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.target(knights).id, rider.id)

    def test_spears_alone_nearby_do_not_draw_the_cavalry_early(self):
        self.lines_close()
        knights = self.player('knights', -150, 0, speed=9)
        self.enemy('spears', -150, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    # Riding down the routed ----------------------------------------------------------
    def fight_elsewhere(self):
        self.player('swords', 300, 0, fighting=True)
        return self.enemy('swords', 300, 3, fighting=True)

    def assertNotAfter(self, unit, target):
        order = self.order(unit)
        self.assertFalse(order and order.kind == 'attack' and order.target.id == target.id)

    def test_fast_units_ride_down_what_can_still_rally(self):
        self.fight_elsewhere()
        rider = self.player('knights', 0, 0, speed=9)
        runner = self.enemy('swords', 0, 60, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(rider, runner)
        self.assertTrue(self.order(rider).run)

    def test_the_shattered_are_left_to_run(self):
        self.fight_elsewhere()
        rider = self.player('knights', 0, 0, speed=9)
        runner = self.enemy('swords', 0, 60, routing=True, shattered=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotAfter(rider, runner)

    def test_nobody_rides_far_after_a_runner(self):
        self.fight_elsewhere()
        rider = self.player('knights', 0, 0, speed=9)
        runner = self.enemy('swords', 0, self.g.TUNE.hunt_reach + 20, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotAfter(rider, runner)

    def test_nobody_rides_after_what_it_cannot_catch(self):
        self.fight_elsewhere()
        rider = self.player('knights', 0, 0, speed=9)
        runner = self.enemy('knights', 0, 60, routing=True, speed=9)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotAfter(rider, runner)

    def test_one_rider_for_each_runner(self):
        self.fight_elsewhere()
        first = self.player('knights', 0, 0, speed=9)
        second = self.player('knights', 30, 0, speed=9)
        runner = self.enemy('swords', 15, 60, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        after = [u for u in (first, second) if self.order(u) and self.order(u).kind == 'attack'
                 and self.order(u).target.id == runner.id]
        self.assertEqual(len(after), 1)

    def test_a_runner_behind_their_line_is_not_worth_the_ride(self):
        self.fight_elsewhere()
        rider = self.player('knights', 0, 0, speed=9)
        self.enemy('spears', 0, 50)
        runner = self.enemy('swords', 0, 95, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotAfter(rider, runner)

    def test_what_threatens_our_men_comes_before_any_runner(self):
        self.fight_elsewhere()
        wizard = self.player('wizard', 40, -60, men=1, initial=1, magic=True)
        rider = self.player('knights', 0, 0, speed=9)
        self.enemy('swords', 0, 60, routing=True, speed=5)
        raider = self.enemy('knights', -60, 60, speed=9, aimed_at=wizard)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.target(rider).id, raider.id)

    def test_leaders_and_men_on_foot_stay_out_of_the_hunt(self):
        self.fight_elsewhere()
        hero = self.player('rider_hero', 0, 0, speed=9, men=1, initial=1)
        foot = self.player('swords', 60, 0, speed=9)
        runner = self.enemy('swords', 30, 40, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        for unit in (hero, foot):
            self.assertNotAfter(unit, runner)

    def test_horse_archers_with_nothing_else_shoot_the_runners(self):
        raiders = self.shooter('raiders', 0, 0, speed=9)
        self.fight_elsewhere()
        runner = self.enemy('swords', 0, 80, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(raiders, runner)
        self.assertTrue(self.order(raiders).run)

    def test_holding_means_nobody_leaves_to_shoot_runners(self):
        raiders = self.shooter('raiders', 0, 0, speed=9)
        self.fight_elsewhere()
        self.enemy('swords', 0, 80, routing=True, speed=5)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(raiders))

    # Standing against a charge --------------------------------------------------------
    def ride(self, unit, ticks=1, step=8):
        """Ticks in which this unit covers ground, as a horse at a charge does."""
        for i in range(ticks):
            self.run_ticks(1, walk=False)
            unit.z = unit.z - step if i % 2 == 0 else unit.z + step

    def test_spears_stand_and_turn_to_face_a_charge(self):
        spears = self.player('spears', 0, 0, facing=0)
        knights = self.enemy('knights', 50, 68, speed=9, facing=220)
        self.enemy('swords', 0, 400)
        self.go('attack')
        self.ride(knights)
        self.run_ticks(1, walk=False)
        order = self.order(spears)
        self.assertEqual((order.kind, order.x, order.z), ('move', 0, 0))
        self.assertAlmostEqual(order.facing, 39.8, 0)

    def test_a_horse_standing_still_is_no_charge(self):
        spears = self.player('spears', 0, 0, facing=0)
        knights = self.enemy('knights', 0, 40, speed=9)
        self.go('attack')
        self.run_ticks(3, walk=False)
        self.assertTargets(spears, knights)

    def test_a_charge_that_never_arrives_is_given_up_on(self):
        spears = self.player('spears', 0, 0)
        knights = self.enemy('knights', 0, 40, speed=5)
        self.go('attack')
        self.ride(knights, 15)
        self.assertTargets(spears, knights)

    def test_spears_do_not_brace_against_what_is_not_coming_for_them(self):
        spears = self.player('spears', 0, 0)
        knights = self.enemy('knights', 0, 40, speed=5, facing=0)
        self.go('attack')
        self.ride(knights, 2)
        self.run_ticks(1, walk=False)
        self.assertTargets(spears, knights)

    def test_other_infantry_meets_a_charge_head_on(self):
        swords = self.player('swords', 0, 0)
        knights = self.enemy('knights', 0, 40, speed=5)
        self.go('hold')
        self.ride(knights, 2)
        self.run_ticks(1, walk=False)
        self.assertTargets(swords, knights)

    # What counts as a threat -----------------------------------------------------------
    def support_under_fire(self, shooter_key='archers', **extra):
        archers = self.shooter('archers', 0, -40)
        line = self.player('swords', 0, 0)
        front = self.enemy('swords', 0, 60)
        return line, front, self.enemy(shooter_key, 30, 130, aimed_at=archers, **extra)

    def test_bowmen_aiming_at_our_archers_do_not_draw_the_line(self):
        line, front, _ = self.support_under_fire(reach=160, ammo=30, start_ammo=30, class_='inf_mis')
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(line, front)

    def test_a_caster_aiming_at_our_archers_does_not_draw_the_line(self):
        line, front, _ = self.support_under_fire('wizard', men=1, initial=1, magic=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(line, front)

    def test_a_gun_on_our_flank_does_not_count_as_turning_it(self):
        gun = self.mortar(120, 130)
        line = self.player('swords', 0, 0, left_threat=gun)
        front = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(line, front)

    def test_what_comes_for_our_archers_on_foot_is_still_met(self):
        archers = self.shooter('archers', 0, -40)
        line = self.player('swords', 0, 0)
        self.enemy('swords', -30, 60)
        raider = self.enemy('swords', 60, 130, aimed_at=archers)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(line, raider)

    # Reacting -------------------------------------------------------------------------
    def test_a_wavering_enemy_draws_the_attack(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', -20, 60)
        shaken = self.enemy('swords', 20, 60, wavering=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, shaken)

    def test_an_enemy_on_a_flank_draws_whoever_is_free(self):
        free = self.player('swords', 0, 0)
        self.enemy('swords', -30, 60)
        raider = self.enemy('swords', 30, 62)
        self.player('swords', 90, 60, right_threat=raider)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(free, raider)

    def test_something_making_for_our_shooters_is_met_before_it_gets_there(self):
        guard = self.player('swords', 0, 40)
        archers = self.shooter(x=60, z=-20)
        self.enemy('swords', -30, 100)
        raider = self.enemy('swords', 30, 102, aimed_at=archers)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(guard, raider)

    def test_threat_readings_that_fail_cost_nothing(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.lua.execute("function broken_threat() error('not supported') end")
        unit.is_left_flank_threatened = self.g.broken_threat
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(unit))

    def army_of_eight(self):
        # reserve_size is 12: fair 10-unit A/B fights must not sit a helm out.
        line = [self.player('swords', x, 0) for x in range(-240, 241, 48)]
        horse = self.player('knights', 0, -30, class_='cav_shk', speed=9)
        return line, horse

    def test_a_large_army_keeps_horse_and_foot_back_until_they_are_needed(self):
        line, horse = self.army_of_eight()
        for x in range(-200, 201, 50):
            self.enemy('swords', x, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        idle = [u for u in line + [horse] if not self.order(u)]
        self.assertEqual(len(idle), 2)
        self.assertIn(horse.id, [u.id for u in idle])

    def test_a_small_army_keeps_nothing_back(self):
        ours = [self.player('swords', x, 0) for x in (0, 40, 80)]
        self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTrue(all(self.order(u) for u in ours))

    def test_a_fair_ten_unit_army_keeps_nothing_back(self):
        # Fair HEF/CST A/B is 10 managed; sitting a helm out lost the mid-fight trade.
        ours = [self.player('swords', x, 0) for x in range(-160, 161, 40)]
        horse = self.player('knights', 0, -30, class_='cav_shk', speed=9)
        for x in range(-160, 161, 40):
            self.enemy('swords', x, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(len(ours) + 1, 10)
        self.assertIsNotNone(self.order(horse))
        self.assertTrue(all(self.order(u) for u in ours))

    def test_the_reserve_goes_in_when_the_enemy_turns_a_flank(self):
        line, horse = self.army_of_eight()
        foe = self.enemy('swords', -60, 60)
        self.enemy('swords', 60, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        kept = [u for u in line if not self.order(u)][0]
        line[0].left_threat = foe
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(kept))

    def test_the_reserve_goes_in_at_the_latest_after_a_minute(self):
        line, _ = self.army_of_eight()
        self.enemy('swords', -60, 60)
        self.enemy('swords', 60, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        kept = [u for u in line if not self.order(u)][0]
        self.run_ticks(62, walk=False)
        self.assertIsNotNone(self.order(kept))

    def test_a_reserve_that_gets_attacked_fights(self):
        line, _ = self.army_of_eight()
        self.enemy('swords', -60, 60)
        self.enemy('swords', 60, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        kept = [u for u in line if not self.order(u)][0]
        kept.fighting = True
        self.run_ticks(2, walk=False)
        kept.fighting = False
        self.run_ticks(4, walk=False)
        self.assertIsNotNone(self.order(kept))

    # Shooting -----------------------------------------------------------------------
    def test_shooters_stay_put_while_the_enemy_nearby_is_busy_with_our_line(self):
        archers = self.shooter(x=0, z=-25)
        self.player('swords', 0, 0, fighting=True)
        foe = self.enemy('swords', 0, 3, fighting=True, speed=4)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, foe)

    def test_a_cannon_goes_for_the_dragon_and_a_mortar_for_the_block(self):
        cannon = self.player('cannon', 0, 0, reach=400, ammo=20, start_ammo=20, class_='art_fld')
        mortar = self.player('mortar', 40, 0, reach=400, ammo=20, start_ammo=20, class_='art_fld')
        dragon = self.enemy('dragon', -20, 250, men=1, initial=1)
        block = self.enemy('swords', 60, 250)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(cannon, dragon)
        self.assertTargets(mortar, block)

    def test_archers_prefer_soft_shooters_to_shielded_armour(self):
        archers = self.shooter()
        self.enemy('plate', 0, 100)
        soft = self.enemy('archers', 30, 110, reach=160, ammo=10, start_ammo=10)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, soft)
        self.assertEqual(archers.melee_mode, False)

    def test_a_free_target_comes_before_one_tied_up_with_friends(self):
        archers = self.shooter()
        self.player('swords', 0, 100, fighting=True)
        tied = self.enemy('swords', 0, 102, fighting=True)
        free = self.enemy('archers', 60, 140, reach=160, ammo=10, start_ammo=10)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, free)
        self.assertNotEqual(self.target(archers).id, tied.id)

    def test_arcing_shots_carry_on_into_a_melee_from_behind_our_line(self):
        archers = self.shooter(behaviours={'fire_at_will': True})
        self.player('swords', 0, 100, fighting=True)
        tied = self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, tied)
        self.assertTrue(archers.behaviours.fire_at_will)

    def test_flat_shots_never_go_through_our_own_men(self):
        guns = self.shooter('guns', reach=150)
        self.player('swords', 0, 60)
        free = self.enemy('swords', 0, 120)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertNotEqual(self.target(guns).id if self.target(guns) else None, free.id)

    def test_guns_walk_along_the_line_for_an_open_shot(self):
        guns = self.shooter('guns', x=10, z=-10, reach=150, behaviours={'fire_at_will': True})
        self.player('swords', 0, 60, fighting=True)
        foe = self.enemy('swords', 0, 63, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(guns).kind, 'move')
        self.assertFalse(guns.behaviours.fire_at_will)
        self.run_ticks(45)
        self.assertTargets(guns, foe)
        self.assertGreater(guns.x, 60)

    def test_fire_comes_back_on_when_a_target_opens_up(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': True})
        self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertFalse(archers.behaviours.fire_at_will)
        self.enemy('swords', 90, 130)
        self.run_ticks(3, walk=False)
        self.assertEqual(self.order(archers).kind, 'attack')
        self.assertTrue(archers.behaviours.fire_at_will)

    def test_a_dragon_in_a_melee_can_still_be_shot(self):
        archers = self.shooter()
        self.player('swords', 0, 100, fighting=True)
        dragon = self.enemy('dragon', 0, 103, fighting=True, men=1, initial=1)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, dragon)

    def test_guns_stop_when_friends_step_into_the_line_of_fire(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': True})
        foe = self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, foe)
        self.player('swords', 0, 98, fighting=True)
        foe.fighting = True
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'halt')
        self.assertFalse(archers.behaviours.fire_at_will)

    def test_artillery_stops_shelling_what_is_tied_up_with_friends(self):
        gun = self.player('mortar', 0, 0, reach=300, ammo=20, start_ammo=20, class_='art_fld',
                          behaviours={'fire_at_will': True})
        foe = self.enemy('swords', 0, 200)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(gun, foe)
        self.player('swords', 0, 198, fighting=True)
        foe.fighting = True
        self.run_ticks(3, walk=False)
        self.assertEqual(self.order(gun).kind, 'halt')
        self.assertFalse(gun.behaviours.fire_at_will)

    # Friendly fire off ---------------------------------------------------------------
    def test_with_friendly_fire_off_flat_shots_go_straight_past_our_men(self):
        self.g.free_fire = True
        guns = self.shooter('guns', reach=150, behaviours={'fire_at_will': True})
        self.player('swords', 0, 60)
        foe = self.enemy('swords', 0, 120)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(guns, foe)
        self.assertTrue(guns.behaviours.fire_at_will)

    def test_with_friendly_fire_off_nobody_walks_for_an_angle(self):
        self.g.free_fire = True
        guns = self.shooter('guns', x=10, z=-10, reach=150, behaviours={'fire_at_will': True})
        self.player('swords', 0, 60, fighting=True)
        foe = self.enemy('swords', 0, 63, fighting=True)
        self.go('hold')
        self.run_ticks(5, walk=False)
        self.assertTargets(guns, foe)
        self.assertEqual((guns.x, guns.z), (10, -10))

    def test_with_friendly_fire_off_shells_land_in_a_melee(self):
        self.g.free_fire = True
        gun = self.player('mortar', 0, 0, reach=300, ammo=20, start_ammo=20, class_='art_fld',
                          behaviours={'fire_at_will': True})
        self.player('swords', 0, 198, fighting=True)
        foe = self.enemy('swords', 0, 200, fighting=True)
        self.go('hold')
        self.run_ticks(3, walk=False)
        self.assertTargets(gun, foe)
        self.assertTrue(gun.behaviours.fire_at_will)

    def melee_or_open_target(self):
        archers = self.shooter()
        self.player('swords', 0, 100, fighting=True)
        tied = self.enemy('swords', 0, 102, fighting=True)
        free = self.enemy('swords', 60, 140)
        self.go('hold')
        self.run_ticks(1, walk=False)
        return archers, tied, free

    def test_friends_next_to_a_target_normally_count_against_it(self):
        archers, _, free = self.melee_or_open_target()
        self.assertTargets(archers, free)

    def test_with_friendly_fire_off_they_do_not(self):
        self.g.free_fire = True
        archers, tied, _ = self.melee_or_open_target()
        self.assertTargets(archers, tied)

    def test_switching_friendly_fire_off_mid_battle_opens_fire_again(self):
        guns = self.shooter('guns', behaviours={'fire_at_will': True})
        self.player('swords', 0, 100, fighting=True)
        foe = self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertFalse(guns.behaviours.fire_at_will)
        self.g.free_fire = True
        self.run_ticks(3, walk=False)
        self.assertTargets(guns, foe)
        self.assertTrue(guns.behaviours.fire_at_will)

    def test_switching_it_back_stops_shots_through_our_men(self):
        self.g.free_fire = True
        guns = self.shooter('guns', behaviours={'fire_at_will': True})
        self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.g.free_fire = False
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(guns).kind, 'halt')
        self.assertFalse(guns.behaviours.fire_at_will)

    def test_spells_keep_clear_of_friends_with_friendly_fire_off_too(self):
        self.g.free_fire = True
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'drift')
        self.player('swords', 60, 150, fighting=True)
        self.enemy('swords', 60, 152, fighting=True)
        self.enemy('swords', 0, 150)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])

    def test_an_empty_gun_is_left_alone(self):
        gun = self.player('mortar', 0, 0, reach=300, ammo=0, start_ammo=20, class_='art_fld')
        self.enemy('swords', 0, 200)
        self.go('hold')
        self.run_ticks(6, walk=False)
        self.assertEqual(len(self.g.order_log), 0)
        self.assertIsNotNone(gun)

    def test_a_vehicle_with_a_gun_drives_with_the_army(self):
        tank = self.player('steam_tank', 0, 0, reach=120, ammo=20, start_ammo=20, class_='chariot')
        self.player('swords', 40, 0)
        self.enemy('swords', 0, 400)
        self.go('attack')
        self.run_ticks(60)
        self.assertGreater(tank.z, 100)

    def test_fire_at_will_does_not_flicker_as_a_target_drifts(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': True})
        friend = self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        for i in range(10):
            friend.z = 100 if i % 2 == 0 else 60
            self.run_ticks(1, walk=False)
        self.assertLessEqual(archers.fire_changes, 5)

    def test_a_unit_set_not_to_fire_at_will_stays_that_way(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': False})
        friend = self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(4, walk=False)
        friend.z = 40
        self.run_ticks(4, walk=False)
        self.assertFalse(archers.behaviours.fire_at_will)

    def test_targets_out_of_range_are_not_ordered_and_the_shooter_stays_behind_the_line(self):
        archers = self.shooter(x=0, z=-40, reach=100)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 150)
        self.go('attack')
        self.run_ticks(60)
        self.assertLess(archers.z, 80)

    def test_artillery_never_moves_and_shoots_what_is_clear(self):
        gun = self.player('mortar', 0, 0, reach=300, ammo=20, start_ammo=20, class_='art_fld')
        blob = self.enemy('swords', 0, 200)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(gun, blob)
        self.g.reset_field()
        self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA})')
        gun = self.player('mortar', 0, 0, reach=100, ammo=20, start_ammo=20, class_='art_fld')
        self.enemy('swords', 0, 200)
        self.go('attack')
        self.run_ticks(20)
        self.assertEqual((gun.x, gun.z), (0, 0))

    def test_artillery_shells_infantry_rather_than_a_lone_hero(self):
        gun = self.player('mortar', 0, 0, reach=300, ammo=20, start_ammo=20, class_='art_fld')
        self.enemy('wizard', 0, 150, men=1, initial=1)
        blob = self.enemy('swords', 40, 180)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(gun, blob)

    def test_a_shooter_without_ammunition_joins_the_melee(self):
        archers = self.player('archers', 0, 0, reach=160, ammo=0, start_ammo=30)
        foe = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, foe)
        self.assertEqual(archers.melee_mode, True)

    def test_hybrids_shoot_first_and_fight_when_it_gets_close(self):
        hybrid = self.player('streltsi', 0, 0, reach=120, ammo=20, start_ammo=20)
        foe = self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(hybrid.melee_mode, False)
        foe.z = 30
        self.run_ticks(4, walk=False)
        self.assertEqual(hybrid.melee_mode, True)

    def test_foot_archers_back_away_from_a_slow_melee_threat(self):
        archers = self.shooter(x=0, z=0)
        self.enemy('swords', 0, 20, speed=4)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'move')
        self.assertLess(self.order(archers).z, 0)

    def test_even_speed_retreat_bends_to_cover_then_makes_a_stand(self):
        archer = self.shooter()
        self.player('swords', -65, -5)
        pursuer = self.enemy('swords', 0, 24, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        start = self.order(archer)
        self.assertEqual(start.kind, 'move')
        self.run_ticks(10, walk=False)
        self.assertLess(self.order(archer).x, start.x)
        self.assertLess(self.order(archer).z, 0)
        self.run_ticks(10, walk=False)
        self.assertTargets(archer, pursuer)
        # Losing contact long enough permits a new escape.
        pursuer.z = 90
        self.run_ticks(6, walk=False)
        pursuer.z = 24
        self.run_ticks(3, walk=False)
        self.assertEqual(self.order(archer).kind, 'move')

    def test_faster_skirmisher_does_not_use_the_foot_retreat_timeout(self):
        bow = self.shooter(speed=8)
        self.enemy('swords', 0, 24, speed=5)
        self.go('attack')
        self.run_ticks(22, walk=False)
        self.assertEqual(self.order(bow).kind, 'move')

    def test_stalled_melee_order_takes_a_waypoint_and_rejoins(self):
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 80)
        self.go('attack')
        self.run_ticks(10, walk=False)
        self.assertTargets(unit, foe)
        self.run_ticks(8, walk=False)
        step = self.order(unit)
        self.assertEqual(step.kind, 'move')
        self.assertGreater(abs(step.x), 30)
        unit.x, unit.z = step.x, step.z
        self.run_ticks(4, walk=False)
        self.assertTargets(unit, foe)

    def test_stalled_unit_without_reachable_flank_keeps_its_target(self):
        unit = self.player('swords', 0, 0, no_path=True)
        foe = self.enemy('swords', 0, 80)
        self.go('attack')
        self.run_ticks(22, walk=False)
        self.assertTargets(unit, foe)

    def test_progress_towards_the_target_does_not_trigger_a_detour(self):
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 100)
        self.go('attack')
        for _ in range(20):
            unit.z += 1
            self.run_ticks(1, walk=False)
            self.assertTargets(unit, foe)

    def approaching_formation(self):
        left = self.player('swords', -80, 0)
        self.player('swords', -35, 0)
        self.player('swords', 35, 0)
        self.player('knights', 80, 0, speed=9)
        for x in (-80, -35, 35, 80):
            self.enemy('swords', x, 190)
        return left

    def test_small_army_forms_before_contact_but_advances_against_static_targets(self):
        left = self.approaching_formation()
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertGreater(self.order(left).x, left.x)
        self.assertEqual(self.order(left).z, left.z)
        self.run_ticks(12, walk=False)
        self.assertGreater(self.order(left).z, left.z)

    def test_distant_archer_target_does_not_pull_the_line_off_a_nearby_enemy(self):
        archers = self.shooter(z=-110)
        line = self.player('swords', 0, 0)
        self.player('swords', -150, -100)
        self.player('swords', 150, -100)
        near = self.enemy('swords', -15, 38)
        raider = self.enemy('swords', 45, 60, aimed_at=archers)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(line, near)
        raider.z = 5
        self.run_ticks(8, walk=False, gap=500)
        self.assertTargets(line, raider)

    def test_detour_is_cancelled_when_another_enemy_closes(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 80)
        self.go('attack')
        self.run_ticks(36, walk=False, gap=500)
        self.assertEqual(self.order(unit).kind, 'move')
        foe = self.enemy('swords', 0, 12)
        self.run_ticks(8, walk=False, gap=500)
        self.assertTargets(unit, foe)

    def test_spare_spear_covers_the_open_side_of_the_battery(self):
        guard = self.player('spears', -105, 0)
        screen = self.player('spears', 105, 0)
        foot = self.player('swords', -45, 0)
        self.player('swords', 45, 0)
        self.shooter(x=-25, z=-40)
        self.shooter(x=25, z=-40)
        for x in (-105, 105, -45, 45):
            self.enemy('swords', x, 190)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertLess(self.order(guard).x, 0)
        self.assertGreater(self.order(guard).x, guard.x)
        self.assertEqual(self.order(guard).z, guard.z)
        self.assertGreater(self.order(screen).z, screen.z)
        self.assertEqual(self.order(foot).z, foot.z)

    def test_small_front_does_not_split_to_cover_both_flanks(self):
        left = self.player('spears', -105, 0)
        right = self.player('spears', 105, 0)
        self.shooter(x=-25, z=-40)
        self.shooter(x=25, z=-40)
        for x in (-105, 105):
            self.enemy('swords', x, 190)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(left).z, left.z)
        self.assertEqual(self.order(right).z, right.z)
        self.assertLess(self.order(right).x - self.order(left).x, right.x - left.x)

    def test_enemy_artillery_disables_compact_setup(self):
        left = self.approaching_formation()
        self.enemy('cannon', 0, 230, ammo=20, start_ammo=20, reach=290)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertGreater(self.order(left).z, left.z)

    def test_hold_never_sends_the_wing_across_the_formation(self):
        left = self.approaching_formation()
        self.go('hold')
        self.run_ticks(10, walk=False)
        self.assertIsNone(self.order(left))

    def test_skirmish_is_switched_on_for_those_who_have_it(self):
        horse = self.shooter(behaviours={'skirmish': False, 'fire_at_will': True}, speed=8)
        self.enemy('swords', 0, 300)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTrue(horse.behaviours.skirmish)

    # The line -----------------------------------------------------------------------
    def test_a_line_marches_in_step_and_keeps_its_formation(self):
        left = self.player('swords', -60, 0, walk=3)
        right = self.player('swords', 60, 0, walk=4)
        self.enemy('swords', 0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(left).z, self.order(right).z)
        self.assertEqual(self.order(left).x, -60)
        self.assertEqual(self.order(right).x, 60)
        self.assertFalse(self.order(left).run)
        self.assertLessEqual(self.order(left).facing, 5)

    def test_marching_gives_one_order_per_step_not_one_per_tick(self):
        self.player('swords', -60, 0)
        self.player('swords', 60, 0)
        self.enemy('swords', 0, 600)
        self.go('attack')
        self.run_ticks(30)
        # Faster march (native-matched interval) still must not re-order every 500 ms tick.
        self.assertLessEqual(len(self.g.order_log), 2 * 6)

    def test_the_line_charges_when_it_gets_close(self):
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 200)
        self.go('attack')
        self.run_ticks(80)
        self.assertTargets(unit, foe)
        self.assertTrue(self.order(unit).run or unit.fighting)
        self.assertEqual(self.general.phase(), 'battle')

    def test_automatic_defender_with_better_shooters_waits(self):
        unit = self.player('swords', 0, 0)
        self.shooter(x=0, z=-20)
        self.enemy('swords', 0, 400)
        self.go()
        self.run_ticks(5)
        self.assertEqual(self.general.phase(), 'hold')
        self.assertIsNone(self.order(unit))

    def test_holding_ends_by_itself_when_nothing_happens(self):
        self.player('swords', 0, 0)
        self.shooter(x=0, z=-20)
        self.enemy('swords', 0, 600)
        self.go()
        self.run_ticks(100, walk=False)
        self.assertEqual(self.general.phase(), 'hold')
        self.run_ticks(60, walk=False)
        self.assertEqual(self.general.phase(), 'advance')

    def test_holding_lasts_as_long_as_the_enemy_keeps_coming(self):
        self.player('swords', 0, 0)
        self.shooter(x=0, z=-20)
        foe = self.enemy('swords', 0, 900)
        self.go()
        for _ in range(100):
            foe.z = foe.z - 5
            self.run_ticks(3, walk=False)
            foe.z = foe.z - 2
        self.assertEqual(self.general.phase(), 'hold')

    def test_holding_lasts_as_long_as_our_shooters_have_something_to_do(self):
        self.player('swords', 0, 0)
        self.shooter(x=0, z=-20, reach=400)
        self.enemy('swords', 0, 300)
        self.go()
        self.run_ticks(200, walk=False)
        self.assertEqual(self.general.phase(), 'hold')

    def test_automatic_attacker_advances_at_once(self):
        self.g.attacker_side = True
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 400)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')

    def assertOpeningHoldsGround(self, units, foes, seconds=4):
        # Check actual movement each second. A few units can change ranks or evade.
        starts = {u.id: u.z for u in units}
        forward = 1 if foes[0].z > units[0].z else -1
        self.go('auto')
        for second in range(1, seconds + 1):
            for foe in foes:
                foe.z -= forward * 3
            self.run_ticks()
            behind = [u.id for u in units if forward * (u.z - starts[u.id]) < -1]
            self.assertLess(2 * len(behind), len(units), f'falling back at {second}s: {behind}')
        self.assertNotIn('tick failed', '\n'.join(self.g.env_logs.values()))

    def test_auto_opening_stronger_infantry_closes_on_approaching_foes(self):
        self.g.attacker_side = True
        line = [self.player('swords', x, 0) for x in range(-70, 71, 20)]
        foes = [self.enemy('swords', x, 270) for x in range(-30, 31, 20)]
        self.assertOpeningHoldsGround(line, foes, seconds=12)
        self.assertGreater(sum(u.z for u in line), 0)

    def test_auto_opening_extended_range_with_friendly_fire_off(self):
        self.g.attacker_side = True
        self.g.free_fire = True
        self.g.DATA.units.archers[21] = 160
        line = [self.player('swords', x, 0) for x in range(-75, 76, 15)]
        archers = [self.shooter(x=x, z=-24, reach=640, behaviours={'fire_at_will': True})
                   for x in (-45, -15, 15, 45)]
        foes = [self.enemy('swords', x, 225) for x in range(-110, 111, 20)]
        self.assertOpeningHoldsGround(line + archers, foes, seconds=2)
        for archer in archers:
            self.assertIsNotNone(self.target(archer))
            self.assertFalse(self.order(archer).melee_mode)

    def test_auto_opening_outnumbered_line_facing_negative_z(self):
        self.g.attacker_side = True
        line = [self.player('swords', x, 0) for x in range(-30, 31, 20)]
        foes = [self.enemy('swords', x, -270) for x in range(-60, 61, 20)]
        self.assertOpeningHoldsGround(line, foes)

    def test_auto_opening_defender_keeps_deployed_line(self):
        self.g.attacker_side = False
        line = [self.player('swords', x, 0) for x in (-40, 0, 40)]
        archers = [self.shooter(x=x, z=-24) for x in (-40, 0, 40)]
        foes = [self.enemy('swords', x, 270) for x in range(-60, 61, 20)]
        self.assertOpeningHoldsGround(line + archers, foes)
        self.assertEqual(self.general.phase(), 'hold')

    def test_auto_opening_exposed_archers_can_still_evade(self):
        self.g.attacker_side = True
        line = [self.player('swords', x, 0) for x in range(20, 121, 25)]
        archers = self.shooter(x=-120)
        foes = [self.enemy('swords', -120, 18, speed=4)]
        foes += [self.enemy('swords', x, 200) for x in (30, 50, 70, 90)]
        self.assertOpeningHoldsGround(line + [archers], foes, seconds=1)
        self.assertLess(archers.z, 0)

    def test_a_much_stronger_army_advances(self):
        self.player('swords', 0, 0)
        self.player('swords', 40, 0)
        self.enemy('swords', 0, 400)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')

    def test_a_skirmisher_out_in_front_does_not_slow_the_march(self):
        unit = self.player('swords', 0, 0, walk=3)
        self.enemy('raiders', 0, 120, speed=9, reach=100, ammo=10, start_ammo=10, class_='cav_mis')
        self.enemy('swords', 0, 700)
        self.go('attack')
        self.run_ticks(1, walk=False)
        # Step length = walk * march_seconds (skirmishers do not shrink the enemy line).
        self.assertEqual(self.order(unit).z, 3 * int(self.g.TUNE.march_seconds))

    def test_horsemen_out_in_front_do_not_stop_the_march_either(self):
        unit = self.player('swords', 0, 0, walk=3)
        self.enemy('knights', 200, 120, speed=9)
        self.enemy('swords', 0, 700)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(unit).kind, 'move')
        self.assertEqual(self.general.phase(), 'advance')

    def test_something_about_to_hit_the_column_is_met(self):
        unit = self.player('swords', 0, 0)
        knights = self.enemy('knights', 0, 40, speed=5)
        self.enemy('swords', 0, 700)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, knights)

    def test_stragglers_run_to_catch_up(self):
        self.player('swords', 0, 400)
        late = self.player('swords', 0, 0)
        self.enemy('swords', 0, 900)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTrue(self.order(late).run)
        self.assertGreater(self.order(late).z, 250)

    def test_stragglers_run_into_a_battle_too(self):
        self.player('swords', 0, 400, fighting=True)
        self.enemy('swords', 0, 403, fighting=True)
        late = self.player('swords', 0, 0)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTrue(self.order(late).run)

    def test_being_shelled_without_answer_ends_the_waiting(self):
        self.player('swords', 0, 0, shot_at=True)
        self.player('swords', 40, 0, shot_at=True)
        self.enemy('mortar', 0, 500, class_='art_fld', reach=600, ammo=10, start_ammo=10)
        self.enemy('mortar', 40, 500, class_='art_fld', reach=600, ammo=10, start_ammo=10)
        self.enemy('mortar', 80, 500, class_='art_fld', reach=600, ammo=10, start_ammo=10)
        self.go()
        self.run_ticks(2, walk=False)
        self.assertEqual(self.general.phase(), 'advance')

    def test_the_march_always_ends_in_contact_whatever_the_distance(self):
        for distance in (120, 127, 150, 160, 200, 203, 260, 333, 500):
            self.g.reset_field()
            self.g.clock = 0
            general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA})')
            self.general = general
            unit = self.player('swords', 0, 0)
            foe = self.enemy('archers', 0, distance, reach=60, ammo=10, start_ammo=10, walk=0, speed=0)
            self.go('attack')
            self.run_ticks(150)
            self.assertEqual(general.phase(), 'battle', distance)
            self.assertTargets(unit, foe)

    def test_battle_goes_looking_for_enemies_that_dropped_out_of_sight(self):
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 50)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        foe.visible = False
        foe.z = 500
        self.g.orders[unit.id] = None
        unit.idle = True
        self.run_ticks(20)
        self.assertEqual(self.general.phase(), 'advance')
        self.assertGreater(unit.z, 30)

    def test_the_last_visible_enemies_running_off_the_map_does_not_end_the_search(self):
        unit = self.player('swords', 0, 0)
        runner = self.enemy('swords', 0, 100, routing=True)
        self.enemy('swords', 50, 700, visible=False)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'pursuit')
        runner.men = 0
        self.g.orders[unit.id] = None
        unit.idle = True
        self.run_ticks(20)
        self.assertGreater(unit.z, 30)

    def test_casters_march_with_the_army_when_nothing_is_in_sight(self):
        wizard = self.player('wizard', 0, -20, men=1, initial=1)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 900, visible=False)
        self.go('attack')
        self.run_ticks(60)
        self.assertGreater(wizard.z, 100)

    def test_an_army_of_casters_can_still_cross_the_map(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.enemy('swords', 0, 900, visible=False)
        self.go('attack')
        self.run_ticks(60)
        self.assertGreater(wizard.z, 100)

    def test_automatic_does_not_rush_an_enemy_it_cannot_see(self):
        self.player('swords', 0, 0)
        self.enemy('dragon', 0, 900, visible=False)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'hold')

    def test_a_routing_enemy_rallying_does_not_break_the_hold_doctrine(self):
        near = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 300, routing=True)
        self.go('hold')
        self.run_ticks(2, walk=False)
        self.assertEqual(self.general.phase(), 'hold')
        foe.routing = False
        self.run_ticks(3, walk=False)
        self.assertEqual(self.general.phase(), 'hold')
        self.assertIsNone(self.order(near))

    def test_hold_means_hold_for_a_shooter_out_of_ammunition_too(self):
        archers = self.player('archers', 0, 0, reach=160, ammo=0, start_ammo=30)
        self.enemy('swords', 0, 400)
        self.go('hold')
        self.run_ticks(3, walk=False)
        self.assertIsNone(self.order(archers))

    def test_a_shooter_out_of_ammunition_keeps_marching_with_the_line(self):
        archers = self.player('archers', 0, 0, reach=160, ammo=0, start_ammo=30)
        self.player('swords', 40, 0)
        self.enemy('swords', 0, 500)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'move')

    def test_switching_to_hold_stops_a_marching_line(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 900)
        self.go('attack')
        self.run_ticks(1)
        self.assertEqual(self.order(unit).kind, 'move')
        self.general.cycle_doctrine()
        self.run_ticks(4)
        self.assertEqual(self.order(unit).kind, 'halt')
        count = len(self.g.order_log)
        self.run_ticks(5)
        self.assertEqual(len(self.g.order_log), count)

    def test_a_held_line_only_fights_what_comes_close(self):
        near = self.player('swords', 0, 0)
        far = self.player('swords', 400, 0)
        foe = self.enemy('swords', 0, 40)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(near, foe)
        self.assertIsNone(self.order(far))
        self.assertEqual(self.general.phase(), 'hold')

    def test_marching_direction_comes_from_enemies_out_of_sight(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 900, visible=False)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(unit).kind, 'move')
        self.assertGreater(self.order(unit).z, 0)

    def test_changing_the_doctrine_mid_march_takes_effect(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 900)
        self.go('attack')
        self.run_ticks(1)
        self.assertEqual(self.general.phase(), 'advance')
        self.general.cycle_doctrine()
        self.assertEqual(self.general.doctrine(), 'hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'hold')
        self.assertIsNotNone(unit)

    # Leaders ------------------------------------------------------------------------
    def test_a_hurt_lord_gets_out_and_comes_back_when_healed(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, hp=.2, fighting=True)
        self.player('swords', 40, 0)
        self.enemy('swords', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(lord).kind, 'move')
        self.assertTrue(self.order(lord).run)
        self.assertLess(self.order(lord).z, 0)
        lord.hp = .8
        lord.fighting = False
        self.run_ticks(4, walk=False)
        self.assertEqual(self.order(lord).kind, 'attack')

    def test_a_hurt_lord_stays_out_until_it_is_healed(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, hp=.2, fighting=True)
        self.player('swords', 40, 0, fighting=True)
        foe = self.enemy('swords', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        lord.fighting = False
        foe.fighting = False
        foe.z = 300
        self.run_ticks(30)
        self.assertEqual(self.order(lord).kind if self.order(lord) else 'none', 'none')
        self.assertLess(lord.z, 0)
        self.assertTrue(all(o.order.kind != 'attack' or o.unit != lord.id
                            for o in self.g.order_log.values()))

    def test_a_resting_lord_does_not_get_new_orders_every_few_seconds(self):
        lord = self.player('lord', 0, -60, lord=True, men=1, initial=1, hp=.2, fighting=True)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, -57, fighting=True)
        self.go('attack')
        self.run_ticks(30)
        moves = [o for o in self.g.order_log.values() if o.unit == lord.id]
        self.assertLessEqual(len(moves), 6)

    def test_casters_keep_back_from_the_fighting(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, speed=5)
        self.enemy('swords', 0, 22, speed=4)
        self.player('swords', 80, 10)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(wizard).kind, 'move')
        self.assertLess(self.order(wizard).z, 0)

    # Abilities ----------------------------------------------------------------------
    def give(self, unit, *keys):
        unit.abilities = self.lua.table_from(list(keys))

    def cast_list(self):
        return [self.g.casts[i + 1] for i in range(len(self.g.casts))]

    @requires_game
    def test_burning_wrath_skips_shrouded_lord_and_rechecks_after_effect_expires(self):
        from general_data import ability_catalog
        from trainer_core import GAME
        key = 'wh3_dlc23_spell_hashut_burning_wrath'
        self.g.DATA.abilities[key] = self.table(ability_catalog(GAME)[key])
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, key)
        lord = self.enemy('lord', 0, 70, men=1, initial=1, lord=True)
        lord.attributes['shrouded'] = True
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        other = self.enemy('giant', 0, 100, men=1, initial=1)
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, other.id)
        lord.attributes['shrouded'] = False
        other.attributes['shrouded'] = True
        self.run_ticks(1, walk=False, gap=40000)
        self.assertEqual(self.cast_list()[-1].target.id, lord.id)

    def test_shrouded_target_allows_ground_cast_only_on_permitted_side(self):
        self.g.DATA.abilities['smite'][11] = 0
        self.g.DATA.abilities['smite'][12] = FRIEND
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'smite')
        foe = self.enemy('swords', 0, 120)
        foe.attributes['shrouded'] = True
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        self.g.DATA.abilities['smite'][12] = ENEMY
        self.run_ticks(1, walk=False, gap=11000)
        cast = self.cast_list()[0]
        self.assertIsNone(cast.target)
        self.assertEqual(cast.ground.z, foe.z)

    def test_shrouded_friend_can_still_receive_a_nonspell_ability(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        friend = self.player('swords', 0, 40, fighting=True)
        friend.attributes['shrouded'] = True
        self.enemy('swords', 0, 42)
        self.give(wizard, 'own_ward')
        ward = self.g.DATA.abilities['own_ward']
        ward[2], ward[11], ward[12] = FRIEND, 0, 0
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        ward[12] = None
        self.run_ticks(1, walk=False, gap=11000)
        self.assertEqual(self.cast_list()[0].target.id, friend.id)

    def test_area_spell_goes_where_the_enemy_is_dense_and_ours_are_not(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True)
        self.give(wizard, 'smite')
        self.player('swords', -150, 130, fighting=True)
        self.enemy('swords', -150, 132, fighting=True)
        dense = self.enemy('swords', 20, 150)
        self.enemy('swords', 25, 158)
        self.enemy('swords', 30, 164)
        self.go('hold')
        self.run_ticks(1, walk=False)
        casts = self.cast_list()
        self.assertEqual(len(casts), 1)
        self.assertEqual(casts[0].key, 'smite')
        self.assertLess(abs(casts[0].target.x - dense.x), 15)

    def test_spells_wait_for_enough_winds(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'smite')
        wizard.owner.current = 3
        self.enemy('swords', 0, 150)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])

    def test_a_spell_respects_its_recharge_when_the_bar_cannot_be_read(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'bolt')
        self.enemy('wizard', 0, 200, men=1, initial=1)
        self.go('hold')
        self.run_ticks(10, walk=False)
        self.assertEqual(len(self.cast_list()), 1)
        self.run_ticks(25, walk=False)
        self.assertEqual(len(self.cast_list()), 2)

    def test_the_ability_bar_decides_when_it_can_be_read(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'bolt')
        self.enemy('wizard', 0, 200, men=1, initial=1)
        self.g.ready_text = 'something_else'
        self.go('hold')
        self.run_ticks(3, walk=False)
        self.assertEqual(self.cast_list(), [])
        self.g.ready_text = 'something_else,bolt'
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_limited_uses_run_out(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'once')
        self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(60, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_overcasts_wait_for_plentiful_winds(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'smite_upgraded')
        wizard.owner.current = 25
        self.enemy('swords', 0, 150)
        self.go('hold')
        self.run_ticks(2, walk=False)
        self.assertEqual(self.cast_list(), [])
        wizard.owner.current = 40
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_healing_goes_to_a_hurt_friend_in_range(self):
        priest = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(priest, 'cure')
        hurt = self.player('swords', 50, 0, hp=.4)
        self.player('swords', 80, 0)
        self.enemy('swords', 0, 400)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, hurt.id)

    def test_hexes_go_on_what_our_men_are_fighting(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'curse')
        self.player('swords', 0, 100, fighting=True)
        tied = self.enemy('swords', 0, 102, fighting=True)
        self.enemy('plate', 90, 110)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, tied.id)

    def test_a_target_is_not_hexed_twice_in_a_row(self):
        for x in (0, 30):
            wizard = self.player('wizard', x, 0, men=1, initial=1)
            self.give(wizard, 'curse')
        self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(3, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_auras_fire_when_friends_around_the_caster_are_fighting(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.give(lord, 'aura')
        self.player('swords', 15, 0, fighting=True)
        self.enemy('swords', 15, 3, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        cast = self.cast_list()[0]
        self.assertEqual(cast.key, 'aura')
        self.assertEqual(cast.target.id, lord.id)

    def test_a_refused_ability_costs_that_ability_and_not_the_unit(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True)
        self.give(wizard, 'aura', 'bolt')
        self.g.refused_abilities.aura = True
        self.player('swords', 15, 0, fighting=True)
        self.enemy('swords', 15, 3, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual([c.key for c in self.cast_list()], ['bolt'])
        self.assertEqual(self.general.mode(), 'all')
        self.g.ready_text = 'aura,bolt'
        refusals = lambda: [t for t in self.g.env_logs.values() if 'refused' in t]
        self.assertIn('aura', refusals()[0])
        self.run_ticks(5, walk=False)
        self.assertEqual(len(refusals()), 1)

    def test_a_refused_ability_is_tried_again_after_a_while(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True)
        self.give(wizard, 'aura')
        self.g.refused_abilities.aura = True
        self.player('swords', 15, 0, fighting=True)
        self.enemy('swords', 15, 3, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.g.refused_abilities.aura = None
        self.run_ticks(int(self.g.TUNE.refused_gap / 1000) + 2, walk=False)
        self.assertEqual([c.key for c in self.cast_list()][:1], ['aura'])

    def test_a_unit_refusing_an_ability_can_still_be_given_orders(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True, speed=6)
        self.give(wizard, 'aura')
        self.g.refused_abilities.aura = True
        self.player('swords', 15, 0, fighting=True)
        self.enemy('swords', 15, 3, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        raider = self.enemy('knights', 0, 30, speed=9)
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(raider)
        self.assertEqual(self.order(wizard).kind, 'move')

    def test_self_buffs_fire_on_contact_not_before(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.give(lord, 'rage')
        foe = self.enemy('swords', 0, 300)
        self.go('hold')
        self.run_ticks(2, walk=False)
        self.assertEqual(self.cast_list(), [])
        foe.z = 20
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].key, 'rage')

    def test_ground_spells_use_the_ground_order(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'wall')
        self.enemy('swords', 0, 80)
        self.go('hold')
        self.run_ticks(1, walk=False)
        cast = self.cast_list()[0]
        self.assertEqual(cast.ground.z, 80)
        self.assertEqual(cast.bearing, 0)

    def test_summons_land_short_of_the_enemy(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'raise')
        self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].ground.z, 75)

    def test_rally_needs_someone_wavering(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.give(lord, 'rally_cry')
        shaken = self.player('swords', 20, 0)
        self.enemy('swords', 0, 300)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        shaken.wavering = True
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].key, 'rally_cry')

    def test_a_drifting_spell_keeps_clear_of_friends_by_its_whole_reach(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'drift')
        self.player('swords', 60, 150, fighting=True)
        self.enemy('swords', 60, 152, fighting=True)
        close = self.enemy('swords', 0, 150)    # 60m from a friend: inside the drift
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        close.x = -40                           # 100m away: clear
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_a_spell_that_spares_allies_may_land_next_to_them(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'harmless')
        self.player('swords', 0, 150, fighting=True)
        self.enemy('swords', 0, 152, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_nothing_interrupts_a_wind_up(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'slow_cast')
        self.enemy('wizard', 0, 280, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)
        count = len([o for o in self.g.order_log.values() if o.unit == wizard.id])
        self.run_ticks(4, walk=False)
        self.assertEqual(len([o for o in self.g.order_log.values() if o.unit == wizard.id]), count)

    def test_abilities_are_aimed_the_way_their_table_row_allows(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, fighting=True)
        self.give(lord, 'spin')
        foe = self.enemy('swords', 0, 80)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, foe.id)

    def test_an_enemy_only_self_buff_needs_an_enemy_in_range(self):
        self.lua.execute('math.huge=nil')
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, fighting=True)
        self.give(lord, 'lash')
        foe = self.enemy('swords', 0, 300)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        foe.z = 60
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, foe.id)
        self.assertFalse(any('tick failed' in line for line in self.g.env_logs.values()))

    def test_a_ground_only_ability_goes_to_the_ground(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, fighting=True)
        self.give(lord, 'ground_buff')
        self.enemy('swords', 0, 60)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.cast_list()[0].ground)

    def test_a_self_and_ground_ability_reaches_a_friend_by_the_ground_order_only(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1)
        self.give(lord, 'own_ward')
        self.player('swords', 50, 0, fighting=True)
        self.enemy('swords', 50, 3, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        cast = self.cast_list()[0]
        self.assertIsNone(cast.target)
        self.assertEqual(cast.ground.x, 50)

    def test_a_caster_stands_where_its_shortest_attack_spell_reaches(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'long_bolt', 'storm')
        self.player('swords', 0, 300)
        self.enemy('swords', 0, 400)
        self.go('attack')
        self.run_ticks(3, walk=False)
        self.g.orders[wizard.id] = None
        wizard.idle = True
        self.run_ticks(4, walk=False)
        self.assertGreater(self.order(wizard).z, 230)

    def test_a_caster_far_behind_the_line_runs_to_get_its_spells_in_before_contact(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'storm')
        self.player('swords', 0, 200, fighting=True)
        self.enemy('swords', 0, 203, fighting=True)
        self.go('attack')
        self.run_ticks(2, walk=False)
        self.g.orders[wizard.id] = None
        wizard.idle = True
        self.run_ticks(4, walk=False)
        self.assertTrue(self.order(wizard).run)

    def test_a_caster_that_can_fight_is_still_a_caster(self):
        mage = self.player('battle_mage', 0, 0, men=1, initial=1)
        self.give(mage, 'storm')
        self.player('swords', 0, 200, fighting=True)
        foe = self.enemy('plate', 0, 40)
        self.enemy('swords', 0, 203, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotEqual(self.target(mage).id if self.target(mage) else None, foe.id)

    def test_a_caster_that_can_fight_takes_on_what_it_clearly_beats(self):
        mage = self.player('battle_mage', 0, 0, men=1, initial=1)
        self.player('swords', 80, 0, fighting=True)
        self.enemy('swords', 80, 3, fighting=True)
        rabble = self.enemy('rabble', 0, 20)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(mage, rabble)

    def test_a_hurt_caster_does_not_join_in(self):
        mage = self.player('battle_mage', 0, 0, men=1, initial=1, hp=.5)
        self.player('swords', 80, 0, fighting=True)
        self.enemy('swords', 80, 3, fighting=True)
        rabble = self.enemy('rabble', 0, 20)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertNotEqual(self.target(mage).id if self.target(mage) else None, rabble.id)

    def hail_of_spells(self, winds):
        for i in range(4):
            wizard = self.player('wizard', i * 10, 0, men=1, initial=1)
            self.give(wizard, 'hail')
            wizard.owner.current = winds
        for x in (-60, -50, 0, 10, 60, 70):
            self.enemy('swords', x, 150)
        self.go('hold')

    def test_winds_are_spent_over_time_not_all_at_once(self):
        self.hail_of_spells(30)
        self.run_ticks(5, walk=False)
        self.assertEqual(len(self.cast_list()), 1)     # 8 of a budget of 12, a second one would overdraw
        self.run_ticks(9, walk=False)
        self.assertEqual(len(self.cast_list()), 2)

    def test_a_full_pool_may_be_spent_faster(self):
        self.hail_of_spells(100)
        self.run_ticks(5, walk=False)
        self.assertEqual(len(self.cast_list()), 5)

    def test_unlimited_winds_lift_the_budget(self):
        self.g.free_winds = True
        self.hail_of_spells(30)
        self.run_ticks(5, walk=False)
        self.assertGreater(len(self.cast_list()), 4)

    def test_overcasts_come_first_when_the_winds_are_plentiful(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'storm', 'storm_upgraded')
        wizard.owner.current = 60
        self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].key, 'storm_upgraded')

    def test_the_plain_version_comes_first_otherwise(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'storm', 'storm_upgraded')
        wizard.owner.current = 25
        self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].key, 'storm')

    def test_single_target_spells_go_on_ordinary_units_when_the_winds_can_bear_it(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'bolt')
        self.enemy('swords', 0, 200)
        wizard.owner.current = 10
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        wizard.owner.current = 25
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_hexes_reach_out_for_big_things_coming_at_us(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'curse')
        self.player('swords', 0, 30)
        giant = self.enemy('giant', 0, 110, men=1, initial=1)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list()[0].target.id, giant.id)

    def test_with_a_choice_of_targets_a_blast_has_to_catch_more_than_one(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'smite')
        for x in (-150, -60, 60, 150):
            self.enemy('swords', x, 120)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        self.enemy('swords', 65, 125)
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)

    def test_only_a_few_casts_per_second_so_the_winds_are_not_dumped(self):
        for x in range(5):
            wizard = self.player('wizard', x * 10, 0, men=1, initial=1)
            self.give(wizard, 'smite')
        for x in range(5):
            self.enemy('swords', x * 60, 150)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertLessEqual(len(self.cast_list()), 2)

    def test_abilities_the_tables_do_not_know_are_left_alone(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'unknown_transformation')
        self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(3, walk=False)
        self.assertEqual(self.cast_list(), [])

    def test_free_cooldowns_let_spells_repeat(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'bolt')
        self.enemy('wizard', 0, 200, men=1, initial=1)
        self.enemy('wizard', 30, 200, men=1, initial=1)
        self.g.free_cooldowns = True
        self.go('hold')
        self.run_ticks(8, walk=False)
        self.assertEqual(len(self.cast_list()), 2)

    def test_self_and_aura_abilities_are_not_recast_while_still_active(self):
        lord = self.player('lord', 0, 0, lord=True, men=1, initial=1, fighting=True)
        self.give(lord, 'rage', 'aura')
        self.enemy('swords', 0, 3, fighting=True)
        self.g.free_cooldowns = True
        self.g.ready_text = 'rage,aura'
        self.go('hold')
        self.run_ticks(10, walk=False)
        self.assertEqual([c.key for c in self.cast_list()], ['aura', 'rage'])
        self.run_ticks(15, walk=False)
        self.assertGreaterEqual(len(self.cast_list()), 4)

    # After the battle ---------------------------------------------------------------
    def test_pursuit_sends_the_fast_after_the_routed(self):
        knights = self.player('knights', 0, 0, class_='cav_shk', speed=9)
        swords = self.player('swords', 40, 0, speed=4)
        runner = self.enemy('swords', 0, 100, routing=True, speed=5)
        self.go('attack')
        self.general.victory()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'pursuit')
        self.assertTargets(knights, runner)
        self.assertIsNone(self.order(swords))

    def test_all_routing_counts_as_pursuit_before_the_game_says_so(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 100, routing=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'pursuit')

    def test_a_late_stand_returns_to_battle(self):
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 100, routing=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        foe.routing = False
        self.run_ticks(4, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        self.assertTargets(unit, foe)

    def test_shooters_fire_on_the_run_in_pursuit(self):
        archers = self.shooter()
        runner = self.enemy('swords', 0, 100, routing=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, runner)
        self.assertEqual(archers.melee_mode, False)

    def test_stop_gives_everything_back(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 80)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.general.stop()
        count = len(self.g.order_log)
        self.run_ticks(3, walk=False)
        self.assertEqual(len(self.g.order_log), count)
        self.assertFalse(self.general.managed(unit.id))

    # The game's own AI --------------------------------------------------------------
    def test_native_doctrine_hands_units_to_the_planner_and_back(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.assertEqual(len(self.g.order_log), 0)
        self.assertTrue(self.general.managed(unit.id))
        self.general.cycle_doctrine()
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.assertIsNotNone(self.order(unit))

    def control_events(self, unit):
        return [e for e in self.g.control_log.values() if e.endswith(str(unit.id))]

    def assertReleasedThenRemoved(self, unit):
        events = self.control_events(unit)
        self.assertIn('remove %d' % unit.id, events)
        self.assertLess(events.index('release %d' % unit.id), events.index('remove %d' % unit.id))

    def test_leaving_the_planner_gives_control_back_on_every_path(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 500)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.general.set_mode('off')           # mode off
        self.run_ticks(1, walk=False)
        self.assertReleasedThenRemoved(unit)
        self.g.control_log = self.lua.table()
        self.general.set_mode('all')
        self.run_ticks(1, walk=False)
        self.general.cycle_doctrine()          # back to the commander
        self.run_ticks(1, walk=False)
        self.assertReleasedThenRemoved(unit)
        self.g.control_log = self.lua.table()
        while self.general.doctrine() != 'native':
            self.general.cycle_doctrine()
        self.run_ticks(1, walk=False)
        self.general.stop()                    # end of battle
        self.assertReleasedThenRemoved(unit)

    def test_a_unit_the_planner_refuses_does_not_stop_the_rest(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 500)
        self.go('native')
        self.g.planner_refuses = True
        self.run_ticks(4, walk=False)
        self.assertEqual(self.general.mode(), 'all')

    def test_the_native_ai_hands_over_for_the_pursuit(self):
        unit = self.player('swords', 0, 0, speed=9)
        foe = self.enemy('swords', 0, 100, routing=True, speed=5)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.general.victory()
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.assertTargets(unit, foe)

    def test_melee_mode_is_given_back_with_the_unit(self):
        hybrid = self.player('streltsi', 0, 0, reach=120, ammo=20, start_ammo=20)
        self.enemy('swords', 0, 20)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(hybrid.melee_mode, True)
        self.general.set_mode('off')
        self.run_ticks(1, walk=False)
        self.assertEqual(hybrid.melee_mode, False)

    def test_a_unit_first_seen_by_the_planner_restores_cleanly_later(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': False})
        friend = self.player('swords', 0, 100, fighting=True)
        self.enemy('swords', 0, 102, fighting=True)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.general.cycle_doctrine()
        self.run_ticks(3, walk=False)
        self.general.set_mode('off')
        self.run_ticks(1, walk=False)
        self.assertFalse(archers.behaviours.fire_at_will)
        self.assertIsNotNone(friend)

    def test_pursuit_opens_fire_again(self):
        archers = self.shooter('guns', behaviours={'fire_at_will': True})
        self.player('swords', 0, 100, fighting=True)
        foe = self.enemy('swords', 0, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertFalse(archers.behaviours.fire_at_will)
        foe.fighting = False
        foe.routing = True
        foe.z = 140
        self.general.victory()
        self.run_ticks(4, walk=False)
        self.assertTrue(archers.behaviours.fire_at_will)

    # Casters and their cover --------------------------------------------------------
    def test_cavalry_far_ahead_does_not_pull_the_casters_forward(self):
        wizard = self.player('wizard', 0, -100, men=1, initial=1, magic=True)
        self.player('swords', 0, 0)
        self.player('knights', 0, 250)
        self.enemy('swords', 0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(wizard).kind, 'move')
        self.assertAlmostEqual(self.order(wizard).z, -self.g.TUNE.caster_setback, 0)

    def test_an_army_of_riders_still_has_a_front(self):
        self.player('knights', 0, 0)
        self.player('knights', 0, 230)
        self.enemy('swords', 0, 290)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')

    def test_a_caster_who_cannot_fight_leaves_a_melee_for_cover(self):
        wizard = self.player('wizard', -50, 20, men=1, initial=1, magic=True, fighting=True)
        line = self.player('swords', 100, 0)
        self.enemy('knights', -50, 22, fighting=True)
        self.enemy('swords', 100, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        order = self.order(wizard)
        self.assertEqual((order.kind, order.run), ('move', True))
        self.assertLess(abs(order.x - line.x), 40)
        self.assertLess(order.z, line.z)

    def test_a_caster_makes_for_cover_before_it_is_caught(self):
        wizard = self.player('wizard', -50, 0, men=1, initial=1, magic=True, speed=5)
        self.player('swords', 100, 0)
        self.enemy('knights', -50, 40, speed=9)
        self.enemy('swords', 100, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual((self.order(wizard).kind, self.order(wizard).run), ('move', True))

    def test_a_caster_already_behind_its_men_stays_and_casts(self):
        wizard = self.player('wizard', 0, -30, men=1, initial=1, magic=True, fighting=True)
        self.give(wizard, 'curse')
        self.player('swords', 0, 0, fighting=True)
        self.enemy('swords', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(wizard))
        self.assertEqual(len(self.g.casts), 1)

    def test_a_caster_that_can_fight_stays_in_the_melee(self):
        mage = self.player('battle_mage', -50, 20, men=1, initial=1, magic=True, fighting=True)
        self.player('swords', 100, 0)
        self.enemy('knights', -50, 22, fighting=True)
        self.enemy('swords', 100, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(mage))

    def test_a_lone_caster_still_gets_away(self):
        wizard = self.player('wizard', 0, 0, men=1, initial=1, magic=True, fighting=True)
        self.enemy('knights', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertLess(self.order(wizard).z, 0)

    def test_no_spell_on_the_way_out(self):
        wizard = self.player('wizard', -50, 20, men=1, initial=1, magic=True, fighting=True)
        self.give(wizard, 'curse')
        self.player('swords', 100, 0)
        self.enemy('knights', -50, 22, fighting=True)
        self.enemy('swords', 100, 70)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(wizard).kind, 'move')
        self.assertEqual(len(self.g.casts), 0)
        wizard.idle = True
        self.g.order_log = self.lua.table()
        wizard.x, wizard.z = 0, -10
        wizard.fighting = False
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.casts), 1)

    # Men on foot with a bow ------------------------------------------------------------
    def test_foot_archers_leave_riders_to_fire_at_will(self):
        archers = self.shooter('archers', behaviours={'fire_at_will': True})
        rider = self.enemy('knights', 0, 100, speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, rider)
        rider.x = 12
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'halt')
        self.assertTrue(archers.behaviours.fire_at_will)

    def test_foot_archers_stay_on_what_stands_or_walks(self):
        archers = self.shooter('archers', behaviours={'fire_at_will': True})
        foe = self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        foe.z = 97
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, foe)

    def test_horse_archers_may_aim_at_what_rides(self):
        raiders = self.shooter('raiders', speed=9)
        rider = self.enemy('knights', 0, 170, speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(raiders))
        rider.z = 150
        self.run_ticks(1, walk=False)
        self.assertTargets(raiders, rider)

    def test_a_target_walking_out_of_range_is_not_walked_after(self):
        archers = self.shooter('archers', reach=160)
        foe = self.enemy('swords', 0, 155)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(archers, foe)
        foe.z = 170
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'halt')

    def test_a_shooter_dragged_along_by_a_melee_stops_following(self):
        archers = self.shooter('archers')
        self.enemy('knights', 0, 100, speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        archers.fighting = True
        archers.z = 8
        self.g.clock = self.g.clock + 2500
        self.run_ticks(1, walk=False)
        self.assertEqual(self.order(archers).kind, 'halt')

    def test_a_shooter_standing_in_a_melee_is_left_to_it(self):
        archers = self.shooter('archers')
        self.enemy('knights', 0, 100, speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        archers.fighting = True
        self.run_ticks(3, walk=False)
        self.assertEqual(self.order(archers).kind, 'attack')

    def test_a_shooter_gone_silent_changes_target(self):
        archers = self.shooter('archers')
        self.enemy('swords', -40, 100)
        self.enemy('swords', 40, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        first = self.target(archers).id
        self.run_ticks(int(self.g.TUNE.silent_limit / 1000) + 1, walk=False)
        self.assertNotEqual(self.target(archers).id, first)

    def test_a_shooter_using_up_arrows_keeps_its_target(self):
        archers = self.shooter('archers')
        archers.ammo, archers.start_ammo = 500, 500
        self.enemy('swords', -40, 100)
        self.enemy('swords', 40, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        first = self.target(archers).id
        for _ in range(30):
            archers.ammo = archers.ammo - 1
            self.run_ticks(1, walk=False)
        self.assertEqual(self.target(archers).id, first)

    def test_a_shooter_with_endless_arrows_counts_its_hits(self):
        archers = self.shooter('archers')
        self.enemy('swords', -40, 100)
        self.enemy('swords', 40, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        first = self.target(archers).id
        for tick in range(30):
            archers.kills = tick
            self.run_ticks(1, walk=False)
        self.assertEqual(self.target(archers).id, first)

    def test_the_only_target_going_silent_leaves_them_where_they_are(self):
        archers = self.shooter('archers')
        self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(int(self.g.TUNE.silent_limit / 1000) + 2, walk=False)
        self.assertEqual(self.order(archers).kind, 'halt')

    def test_a_silent_target_is_given_another_chance_later(self):
        archers = self.shooter('archers')
        foe = self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(int((self.g.TUNE.silent_limit + self.g.TUNE.silent_skip) / 1000) + 3, walk=False)
        self.assertTargets(archers, foe)

    # Walled sieges ------------------------------------------------------------------
    def siege(self, walled=True):
        self.g.walled_battle = walled
        self.general = self.lua.execute('''
            return NEW_GENERAL(bm, {data=DATA, walled=function() return walled_battle end})
        ''')

    def test_a_walled_siege_goes_to_the_planner_whatever_the_doctrine(self):
        for doctrine in ('auto', 'attack', 'hold'):
            self.siege()
            unit = self.player('swords', 0, 0)
            self.enemy('swords', 0, 40)
            self.go(doctrine)
            self.run_ticks(2, walk=False)
            self.assertEqual(len(self.g.order_log), 0)
            self.assertIsNotNone(self.g.planner_units[unit.id])
            self.assertTrue(self.general.managed(unit.id))
            self.assertIn('城墙战由原生 AI 指挥', self.general.status())

    def test_an_open_field_is_commanded_as_ever(self):
        self.siege(walled=False)
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 40)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(unit))

    def test_leaving_the_native_ai_in_a_walled_siege_keeps_the_planner(self):
        self.siege()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 40)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.general.cycle_doctrine()
        self.assertEqual(self.general.doctrine(), 'auto')
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.assertEqual(len(self.g.order_log), 0)

    def test_selected_units_can_be_handed_over_in_a_walled_siege(self):
        self.siege()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 40)
        self.general.set_mode('off')
        self.g.selected_ids[unit.id] = True
        self.assertEqual(self.general.toggle_selected(), (True, 1))
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])

    # The planner is watched in walled sieges -----------------------------------------
    def window(self):
        # The first tick hands the units over, the watch starts on the second.
        return int(self.g.TUNE.watch_window / 1000) + 1

    def test_a_unit_standing_about_on_the_planner_is_sent_at_the_nearest_enemy(self):
        self.siege()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 500)
        near = self.enemy('swords', 100, 300)
        self.go()
        self.run_ticks(self.window(), walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.assertTargets(unit, near)
        self.assertTrue(self.order(unit).run)
        self.assertIn('督促 1 队', self.general.status())

    def test_a_unit_that_kills_or_shoots_is_left_with_the_planner(self):
        self.siege()
        killer = self.player('swords', 0, 0)
        archers = self.shooter('archers', 50, 0)
        self.enemy('swords', 0, 300)
        self.go()
        for tick in range(self.window() + 5):
            killer.kills = tick
            archers.ammo = 1000 - tick
            self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[killer.id])
        self.assertIsNotNone(self.g.planner_units[archers.id])
        self.assertEqual(len(self.g.order_log), 0)

    def test_a_unit_walking_away_from_the_enemy_is_turned_round(self):
        self.siege()
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 200)
        self.go()
        for _ in range(self.window() + 1):
            unit.z = unit.z - 4
            self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.assertTargets(unit, foe)

    def test_a_nudged_unit_goes_back_once_fighting_or_after_its_time(self):
        self.siege()
        first = self.player('swords', 0, 0)
        second = self.player('swords', 60, 0)
        self.enemy('swords', 0, 300)
        self.go()
        self.run_ticks(self.window() + 1, walk=False)
        self.assertIsNone(self.g.planner_units[first.id])
        first.fighting = True
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[first.id])
        self.assertIsNone(self.g.planner_units[second.id])
        self.run_ticks(int(self.g.TUNE.nudge_time / 1000), walk=False)
        self.assertIsNotNone(self.g.planner_units[second.id])

    def test_a_caster_is_only_brought_into_spell_range(self):
        self.siege()
        mage = self.player('wizard', 0, 0, men=1, initial=1, magic=True)
        self.enemy('swords', 0, 400)
        self.go()
        self.run_ticks(self.window() + 1, walk=False)
        plan = self.order(mage)
        self.assertEqual(plan.kind, 'move')
        self.assertGreater(plan.z, 100)
        self.assertLess(plan.z, 400)

    def test_horse_waits_for_the_gate_until_someone_fights(self):
        self.siege()
        horse = self.player('knights', 0, 0, class_='cav_shk', large=True)
        swords = self.player('swords', 60, 0)
        self.enemy('swords', 0, 300)
        self.go()
        self.run_ticks(self.window() + 1, walk=False)
        self.assertIsNotNone(self.g.planner_units[horse.id])
        swords.fighting = True
        self.run_ticks(self.window(), walk=False)
        self.assertIsNone(self.g.planner_units[horse.id])

    def test_riders_going_round_are_not_walking_away(self):
        self.siege()
        horse = self.player('knights', 0, 0, class_='cav_shk')
        self.enemy('swords', 0, 200)
        self.go()
        for _ in range(self.window() + 1):
            horse.z = horse.z - 4
            self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.g.planner_units[horse.id])

    def test_the_planner_is_not_watched_in_an_open_field(self):
        self.siege(walled=False)
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 300)
        self.go('native')
        self.run_ticks(self.window() + 5, walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.assertEqual(len(self.g.order_log), 0)

    def test_a_won_walled_siege_is_still_chased(self):
        self.siege()
        unit = self.player('swords', 0, 0, speed=9)
        foe = self.enemy('swords', 0, 100, routing=True, speed=5)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.g.order_log), 0)
        self.assertIsNotNone(self.g.planner_units[unit.id])
        self.general.victory()
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.assertTargets(unit, foe)

    # The journal --------------------------------------------------------------------
    def journalled(self, name='general.log'):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / name
        self.g.journal_path = str(path)
        self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA, journal_file=journal_path})')
        return path

    @staticmethod
    def rows(path, event):
        lines = path.read_text(encoding='utf-8').splitlines()
        rows = [line.split('\t') for line in lines]
        return [dict(part.split('=', 1) for part in row[2:]) for row in rows if row[1] == event]

    def test_the_journal_is_on_disk_after_every_tick(self):
        path = self.journalled()
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        battle = self.rows(path, 'battle')[0]
        self.assertEqual((battle['mode'], battle['doctrine'], battle['type']), ('all', 'auto', 'land_normal'))
        self.assertEqual((battle['friends'], battle['enemies']), ('1', '1'))
        order = self.rows(path, 'order')[0]
        self.assertEqual((order['unit'], order['kind'], order['key']), (str(unit.id), 'attack', 'swords'))
        self.assertEqual(order['target'], str(foe.id))

    def test_nothing_is_written_while_the_commander_is_off(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.run_ticks(3, walk=False)
        self.general.stop()
        self.assertFalse(path.exists())

    def test_the_whole_field_is_pictured_every_five_seconds(self):
        path = self.journalled()
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 50, hp=.5, kills=7)
        self.go()
        self.run_ticks(11, walk=False)
        self.assertEqual(len(self.rows(path, 'field')), 3)
        units = self.rows(path, 'unit')
        self.assertEqual(len(units), 6)
        ours, theirs = units[-2], units[-1]
        self.assertEqual((ours['side'], ours['id'], ours['ai']), ('us', str(unit.id), 'true'))
        self.assertEqual((ours['order'], ours['target']), ('attack', str(foe.id)))
        self.assertEqual((theirs['side'], theirs['hp'], theirs['kills']), ('them', '0.50', '7'))
        self.assertNotIn('ai', theirs)

    def test_a_walled_siege_is_on_file_too(self):
        path = self.journalled()
        self.lua.execute('''
            local name = journal_path
            journalled_siege = NEW_GENERAL(bm, {data=DATA, journal_file=name, walled=function() return true end})
        ''')
        self.general = self.g.journalled_siege
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(2, walk=False)
        self.assertEqual(self.rows(path, 'battle')[0]['walled'], 'true')
        self.assertIn('原生 AI', self.rows(path, 'field')[0]['status'])

    def test_a_unit_going_to_the_planner_is_on_file_before_the_call(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        seen = []
        self.g.planner_hook = lambda _: seen.append(len(self.rows(path, 'planner')))
        self.go('native')
        self.run_ticks(1, walk=False)
        self.assertEqual(seen, [1])

    def test_echoes_and_player_orders_are_told_apart(self):
        path = self.journalled()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.g.echo_handler = self.general.player_order
        self.g.echo_mode = 'sync'
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.rows(path, 'echo')[0]['when'], 'inside')
        self.g.echo_mode = None
        self.g.clock = self.g.clock + 150
        self.general.player_order()     # nothing selected: an echo, a moment late
        self.g.selected_ids[unit.id] = True
        self.g.clock = self.g.clock + 700
        self.general.player_order()     # the player's
        self.run_ticks(1, walk=False)
        self.assertEqual(self.rows(path, 'player')[0], {'selected': '1', 'taken': '1'})

    def test_an_echo_on_time_is_on_file_with_its_delay(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.g.clock = self.g.clock + 300
        self.general.player_order()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.rows(path, 'echo')[0], {'when': 'later', 'gap': '300'})

    def test_real_speed_and_silence_are_on_file(self):
        path = self.journalled()
        archers = self.shooter('archers')
        foe = self.enemy('swords', 0, 100)
        self.go('hold')
        self.run_ticks(1, walk=False)
        foe.z = 103
        self.run_ticks(int(self.g.TUNE.silent_limit / 1000) + 2, walk=False)
        self.assertEqual(self.rows(path, 'silent')[0], {'unit': str(archers.id), 'key': 'archers', 'target': str(foe.id)})
        self.assertEqual(self.rows(path, 'unit')[1]['pace'], '0.0')

    def test_casts_and_held_fire_are_on_file(self):
        path = self.journalled()
        self.player('wizard', 0, -80, abilities=self.lua.table_from(['bolt']))
        archers = self.shooter('guns', x=200, z=0, behaviours={'fire_at_will': True})
        self.player('swords', 200, 100, fighting=True)
        self.enemy('lord', 200, 102, fighting=True)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.rows(path, 'cast')[0]['ability'], 'bolt')
        # The engine's target is on file, not only the unit the choice was made against.
        self.assertIn(self.rows(path, 'cast')[0]['aim'], ('unit', 'ground', 'self'))
        self.assertEqual(self.rows(path, 'fire')[0], {'unit': str(archers.id), 'key': 'guns', 'hold': 'true'})

    def test_the_end_of_a_battle_is_written_once(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.general.victory()
        self.general.stop()
        self.general.stop()
        self.assertEqual(self.rows(path, 'end'), [{'orders': '1', 'casts': '0'}])
        self.assertEqual(len(self.rows(path, 'victory')), 1)
        self.assertEqual(len(self.rows(path, 'field')), 2)

    def test_a_folder_it_cannot_write_to_costs_nothing(self):
        path = self.journalled()
        self.g.journal_path = str(path.parent / 'missing' / 'general.log')
        self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA, journal_file=journal_path})')
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(5, walk=False)
        self.assertEqual(self.general.mode(), 'all')
        self.assertIsNotNone(self.order(unit))

    def test_a_broken_journal_never_stands_the_commander_down(self):
        self.journalled()
        self.lua.execute("io.open = function() error('disk on fire') end")
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(5, walk=False)
        self.assertEqual(self.general.mode(), 'all')
        self.assertIsNotNone(self.order(unit))

    def test_a_failed_picture_never_costs_a_tick(self):
        path = self.journalled()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        unit.number_of_enemies_killed = None
        self.go()
        self.run_ticks(5, walk=False)
        self.assertEqual(self.general.mode(), 'all')
        self.assertEqual(len(self.rows(path, 'order')), 1)
        self.assertEqual([n for n in self.rows(path, 'note') if 'failed' in n['text']], [])

    def test_battles_add_up_in_one_file(self):
        path = self.journalled()
        path.write_text('0\told\n', encoding='utf-8')
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(path.read_text(encoding='utf-8').splitlines()[0], '0\told')

    def test_an_oversized_file_is_started_over_once(self):
        path = self.journalled()
        self.g.JOURNAL.limit = 5
        path.write_text('0\told battle\n', encoding='utf-8')
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 50)
        self.go()
        self.run_ticks(3, walk=False)
        text = path.read_text(encoding='utf-8')
        self.assertNotIn('old battle', text)
        self.assertEqual(len(self.rows(path, 'battle')), 1)
        self.assertGreaterEqual(len(self.rows(path, 'order')), 1)

    def test_every_event_stays_on_one_line(self):
        path = self.journalled()
        journal = self.g.NEW_JOURNAL(str(path))
        journal.add(5, 'note', 'text', 'two\nlines\twith a tab', 'gone', None, 'kept', False)
        journal.save()
        self.assertEqual(path.read_text(encoding='utf-8'), '5\tnote\ttext=two lines with a tab\tkept=false\n')

    def test_units_owned_stay_owned_when_the_engine_stops_calling_them_the_players(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 80)
        self.go('native')
        self.run_ticks(1, walk=False)
        unit.player = False
        self.run_ticks(1, walk=False)
        self.assertTrue(self.general.owns(unit))
        self.assertIsNotNone(self.g.planner_units[unit.id])

    def test_units_leaving_the_mode_leave_the_planner(self):
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 80)
        self.go('native')
        self.run_ticks(1, walk=False)
        self.general.set_mode('off')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])

    # Keeping itself out of trouble --------------------------------------------------
    def test_order_rate_stays_bounded_in_a_large_battle(self):
        for i in range(40):
            self.player('swords', i * 30 - 600, 0)
            self.enemy('swords', i * 30 - 600, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertLessEqual(len(self.g.order_log), self.g.TUNE.orders_per_tick)

    def test_no_order_churn_once_everyone_has_a_job(self):
        for x in (0, 40, 80):
            self.player('swords', x, 0)
            self.enemy('plate', x, 500, walk=0, speed=0)
        self.go('attack')
        self.run_ticks(60, walk=False)
        self.assertLessEqual(len(self.g.order_log), 12)

    def test_a_mod_unit_missing_from_the_tables_still_gets_a_role(self):
        horse = self.player('modded_knights', 0, 0, class_='cav_shk', speed=9)
        foot = self.player('modded_men', 80, 0)
        foe = self.enemy('modded_men', 80, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, foe)
        self.assertIsNotNone(horse)

    def test_running_with_no_tables_at_all_still_commands(self):
        general = self.lua.execute('return NEW_GENERAL(bm, {})')
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        general.set_mode('all')
        while general.doctrine() != 'attack':
            general.cycle_doctrine()
        self.g.clock = 1000
        general.tick()
        self.assertEqual(self.order(unit).kind, 'attack')

    def test_repeated_failures_stand_the_commander_down_and_report(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('attack')
        self.lua.execute("function bm:get_non_player_alliance() error('engine went away') end")
        self.run_ticks(3, walk=False)
        self.assertEqual(self.general.mode(), 'off')
        self.assertIn('engine went away', self.g.reported)

    def test_a_single_failure_does_not_stop_it(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('attack')
        self.lua.execute('''
            real = bm.get_non_player_alliance
            function bm:get_non_player_alliance() bm.get_non_player_alliance = real; error('hiccup') end
        ''')
        self.run_ticks(2, walk=False)
        self.assertEqual(self.general.mode(), 'all')

    def test_the_whole_thing_plays_out_without_errors(self):
        # Two armies walking into each other: nothing may throw, nobody is left standing idle.
        ours = [self.player('swords', x, 0) for x in (-80, -40, 0, 40, 80)]
        ours.append(self.shooter(x=0, z=-40, reach=150))
        ours.append(self.player('knights', 160, 0, class_='cav_shk', speed=9))
        ours.append(self.player('mortar', 0, -80, reach=300, ammo=20, start_ammo=20, class_='art_fld'))
        lord = self.player('lord', 40, -30, lord=True, men=1, initial=1)
        self.give(lord, 'aura', 'rage')
        theirs = [self.enemy('swords', x, 420) for x in (-80, -40, 0, 40, 80)]
        theirs.append(self.enemy('archers', 0, 460, reach=150, ammo=20, start_ammo=20))
        self.g.attacker_side = True
        self.go()
        self.run_ticks(200)
        self.assertEqual(list(self.g.env_logs.values()).count('tick failed'), 0)
        self.assertFalse([t for t in self.g.env_logs.values() if 'failed' in t])
        self.assertEqual(self.general.phase(), 'battle')
        engaged = [u for u in ours if u.fighting or self.order(u)]
        self.assertGreaterEqual(len(engaged), len(ours) - 1)

    def test_empty_ready_string_with_non_empty_ability_list_skips_unready_abilities(self):
        self.lua.execute('''
            ready_text = ''
            local orig = common.get_context_value
            function common.get_context_value(kind, id, expression)
                if expression == 'BattleAbilityList.IsEmpty' then return false end
                return orig(kind, id, expression)
            end
        ''')
        wizard = self.player('wizard', 0, 0, men=1, initial=1)
        self.give(wizard, 'bolt')
        self.enemy('wizard', 0, 120, men=1, initial=1)
        self.go('hold')
        self.run_ticks(2, walk=False)
        self.assertEqual(self.cast_list(), [])

    def test_cloned_ror_prefix_inherits_base_unit_profile_and_invalid_usage_flags_block_cast(self):
        ABILITIES['air_only_strike'] = [USES.index('snipe') + 1, ENEMY, 300, 0, 0, 30, -1, 0, 20, 32, 1]
        self.g.DATA = self.table({'flags': FLAGS, 'uses': list(USES), 'units': UNITS, 'abilities': ABILITIES})
        self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA})')
        hero = self.player('wh3pt_ror_dragon', 0, 0, men=1, initial=1, flies=True, flying=False)
        self.give(hero, 'air_only_strike')
        foe = self.enemy('lord', 0, 120, men=1, initial=1)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.cast_list(), [])
        hero.flying = True
        self.run_ticks(1, walk=False)
        casts = self.cast_list()
        self.assertEqual(len(casts), 1)
        self.assertEqual(casts[0].key, 'air_only_strike')
        self.assertEqual(casts[0].target.id, foe.id)
        del ABILITIES['air_only_strike']

    # Rebuilt combat intelligence -----------------------------------------------------
    def test_march_runs_under_fire_or_close_and_keeps_flyers_behind_infantry(self):
        foot = self.player('swords', 0, 0, walk=3, speed=5)
        dragon = self.player('dragon', 40, -20, walk=5, speed=10, flies=True, men=1, initial=1)
        self.enemy('swords', 0, 350)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertFalse(self.order(foot).run)
        self.assertLessEqual(self.order(dragon).z, self.order(foot).z - 15)
        self.run_ticks(5)
        foot.shot_at = True
        self.run_ticks(1, walk=False)
        self.assertTrue(self.order(foot).run)
        self.assertTrue(self.order(dragon).run)
        self.assertLessEqual(self.order(dragon).z, self.order(foot).z)

    def test_foot_shooters_guard_and_mobile_shooters_skirmish(self):
        foot = self.shooter('archers', 0, 0, behaviours={'fire_at_will': True, 'skirmish': True, 'defend': False})
        raider = self.shooter('raiders', 40, 0, speed=9, behaviours={'fire_at_will': True, 'skirmish': False})
        self.enemy('swords', 0, 300)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTrue(foot.behaviours.defend)
        self.assertFalse(foot.behaviours.skirmish)
        self.assertTrue(raider.behaviours.skirmish)

    def test_guarded_and_flying_shooters_keep_firing_at_moving_targets(self):
        foot = self.shooter('archers', 0, 0, reach=180, behaviours={'fire_at_will': True, 'defend': False})
        flyer = self.shooter('raiders', 30, 0, reach=180, speed=9, flies=True, behaviours={'fire_at_will': True})
        mover = self.enemy('swords', 0, 120, speed=6)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, mover)
        self.assertTargets(flyer, mover)
        mover.x = 6
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, mover)
        self.assertTargets(flyer, mover)

    def test_melee_keeps_committed_target_when_enemy_front_shifts(self):
        foot = self.player('swords', 0, 0)
        first = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, first)
        first.z = 85
        self.enemy('swords', 20, 20)
        self.run_ticks(2, walk=False)
        self.assertTargets(foot, first)

    def test_melee_runs_to_engage_and_walks_only_when_exhausted(self):
        foot = self.player('swords', 0, 0, speed=5)
        foe = self.enemy('swords', 0, 120)
        self.player('swords', 200, 120, fighting=True)
        self.enemy('swords', 200, 122, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, foe)
        self.assertTrue(self.order(foot).run)
        before = len(self.g.order_log)
        self.run_ticks(4, walk=False)
        self.assertEqual(len(self.g.order_log), before)
        foot.fatigue = 'threshold_exhausted'
        self.run_ticks(4, walk=False)
        self.assertEqual(len(self.g.order_log), before + 1)
        self.assertTargets(foot, foe)
        self.assertFalse(self.order(foot).run)

    def test_melee_does_not_run_across_the_field_to_a_fight(self):
        # A fight off to the side: not ahead of foot, so foot is not lagging behind the front.
        foot = self.player('swords', 0, 0, speed=5)
        self.player('swords', 200, 0, fighting=True)
        foe = self.enemy('swords', 200, 2, fighting=True)
        self.enemy('swords', 0, 600)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(foot, foe)
        self.assertFalse(self.order(foot).run)

    def test_flankers_charge_shooters_directly_and_stay_pinned_in_melee(self):
        knights = self.player('knights', 0, 0, class_='cav_shk', speed=9)
        self.player('swords', 80, 0, fighting=True)
        self.enemy('swords', 80, 3, fighting=True)
        archers = self.enemy('archers', 0, 120, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(knights, archers)
        self.assertTrue(self.order(knights).run)
        knights.fighting = True
        archers.fighting = True
        archers.z = 3
        self.run_ticks(12, walk=False)
        self.assertNotEqual(self.order(knights).kind, 'move')

    def test_airborne_caster_does_not_flee_from_ground_infantry(self):
        mage = self.player('wizard', 0, 0, men=1, initial=1, magic=True, flying=True, flies=True, speed=9)
        self.player('swords', 80, 0)
        self.enemy('swords', 0, 25)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(mage))

    def test_phase_ignores_brief_rout_flicker_and_overwhelming_defender_advances(self):
        self.player('swords', 0, 0)
        self.player('swords', 40, 0)
        self.player('swords', 80, 0)
        self.shooter(x=0, z=-20)
        foe = self.enemy('swords', 0, 300)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        self.g.reset_field()
        self.g.clock = 0
        self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA})')
        self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 50)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        foe.routing = True
        self.run_ticks(2, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        foe.routing = False
        self.run_ticks(2, walk=False)
        self.assertEqual(self.general.phase(), 'battle')

    def test_native_planner_receives_directives_and_aborts_stuck_nudges(self):
        self.siege()
        self.g.attacker_side = True
        unit = self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertGreaterEqual(len(self.g.planner_orders), 1)
        self.assertEqual(self.g.planner_orders[1].kind, 'attack')
        self.assertEqual(self.g.planner_orders[1].target.id, foe.id)
        self.run_ticks(self.window(), walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        self.run_ticks(int(self.g.TUNE.nudge_check / 1000), walk=False)
        self.assertIsNotNone(self.g.planner_units[unit.id])

    def test_wall_attackers_go_for_the_enemy_nearest_any_of_our_units(self):
        self.siege()
        self.g.attacker_side = True
        self.player('swords', 0, 0)
        self.player('swords', 300, 0)
        self.enemy('swords', 150, 120)
        near_flank = self.enemy('swords', 300, 90)
        self.enemy('swords', 0, 200, routing=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.g.planner_orders[1].kind, 'attack')
        self.assertEqual(self.g.planner_orders[1].target.id, near_flank.id)

    def test_walled_attack_splits_flanks_with_independent_owners(self):
        self.siege()
        self.g.attacker_side = True
        self.lua.execute("""
            local alliance=bm:get_player_alliance()
            local template=alliance:create_ai_unit_planner()
            siege_owners,siege_targets={},{}
            function alliance:create_ai_unit_planner()
                local p=setmetatable({}, {__index=template})
                function p:add_units(u) siege_owners[u.id]=self end
                function p:remove_units(u)
                    if siege_owners[u.id]==self then siege_owners[u.id]=nil end
                end
                function p:attack_unit(u) siege_targets[self]=u.id end
                return p
            end
            function bm:get_player_alliance() return alliance end
        """)
        units = [self.player('swords', x, 0) for x in (-180, -160, -140, -120, 120, 140, 160, 180)]
        left = self.enemy('swords', -120, 100)
        right = self.enemy('swords', 120, 100)
        self.go('attack')
        self.run_ticks(1, walk=False)
        for r in units:
            owner = self.g.siege_owners[r.id]
            self.assertEqual(self.g.siege_targets[owner], (left if r.x < 0 else right).id)
        self.general.set_mode('off')
        self.run_ticks(1, walk=False)
        self.assertEqual(list(self.g.siege_owners.keys()), [])

    def test_wall_attackers_with_no_enemy_in_sight_march_towards_them(self):
        self.siege()
        self.g.attacker_side = True
        self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 300, visible=False)
        self.go('attack')
        self.run_ticks(3, walk=False)
        self.assertEqual([self.g.planner_orders[i].kind for i in range(1, len(self.g.planner_orders) + 1)], ['move'])
        foe.visible = True
        self.run_ticks(1, walk=False)
        self.assertEqual(self.g.planner_orders[len(self.g.planner_orders)].kind, 'attack')

    def test_wall_defenders_are_told_to_hold_whatever_the_doctrine(self):
        for doctrine in ('auto', 'attack', 'hold'):
            self.siege()
            self.player('swords', 0, 0)
            self.enemy('swords', 0, 300)
            self.go(doctrine)
            self.run_ticks(1, walk=False)
            kinds = {self.g.planner_orders[i].kind for i in range(1, len(self.g.planner_orders) + 1)}
            self.assertEqual(kinds, {'defend'}, doctrine)
            self.g.reset_field()

    def test_the_native_doctrine_gives_the_planner_no_objectives(self):
        for attacker in (False, True):
            self.siege()
            self.g.attacker_side = attacker
            self.player('swords', 0, 0)
            self.enemy('swords', 0, 300)
            self.go('native')
            self.run_ticks(3, walk=False)
            self.assertEqual(len(self.g.planner_orders), 0)
            self.g.reset_field()

    def test_a_nudged_unit_finding_its_way_round_is_not_stuck(self):
        self.siege()
        unit = self.player('swords', 0, 0)
        self.enemy('swords', 0, 300)
        self.go()
        self.run_ticks(self.window() + 1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])
        # Sideways along the wall: no closer to the enemy, but on the move.
        for _ in range(int(self.g.TUNE.nudge_check / 1000) + 2):
            unit.x = unit.x + 3
            self.run_ticks(1, walk=False)
        self.assertIsNone(self.g.planner_units[unit.id])

    # Micro --------------------------------------------------------------------------
    def attacked(self, unit, target):
        return any(o.unit == unit.id and o.order.kind == 'attack' and o.order.target.id == target.id
                   for o in self.g.order_log.values())

    def test_riders_go_round_the_end_of_their_line_for_the_bowmen_behind_it(self):
        self.player('swords', 0, 0)
        for x in (-40, 0, 40):
            self.enemy('swords', x, 100)
        archers = self.enemy('archers', 0, 160, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        knights = self.player('knights', 120, 0, class_='cav_shk', speed=9)
        self.go('attack')
        self.run_ticks(1, walk=False)
        first = self.order(knights)
        self.assertEqual(first.kind, 'move')
        self.assertTrue(first.run)
        self.assertGreater(first.x, 80)          # outside the end of their line, not through it
        for _ in range(60):
            self.run_ticks(1)
            if self.attacked(knights, archers):
                break
        self.assertTrue(self.attacked(knights, archers))
        self.assertGreater(knights.z, 140)       # and in from behind their line

    def test_flyers_go_straight_for_the_guns_from_the_start(self):
        self.lines_close()
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        self.enemy('spears', 0, 75)
        gun = self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(flyer, gun)
        self.assertTrue(self.order(flyer).run)

    def test_a_star_dragon_is_not_sent_on_raid_micro(self):
        path = self.journalled()
        self.lines_close()
        dragon = self.player('dragon', 0, 0, speed=10, flies=True, men=1, initial=1)
        gun = self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(20, walk=False)
        raids = [r for r in self.rows(path, 'raid') if r.get('unit') == str(dragon.id)]
        self.assertEqual(raids, [])
        self.assertNotAfter(dragon, gun)

    def test_a_flanker_tagged_star_dragon_is_not_sent_on_raid(self):
        # 21:27 fair log: live star dragon is flanker+large without high → 474 raid jots.
        path = self.journalled()
        self.lines_close()
        dragon = self.player('star_dragon', 0, 0, speed=10, flies=True, men=1, initial=1)
        gun = self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(20, walk=False)
        raids = [r for r in self.rows(path, 'raid') if r.get('unit') == str(dragon.id)]
        self.assertEqual(raids, [])
        self.assertNotAfter(dragon, gun)
        roles = [r.get('role') for r in self.rows(path, 'unit') if r.get('id') == str(dragon.id)]
        self.assertTrue(roles and all(role == 'hero' for role in roles))

    def test_a_single_ground_flanker_monster_is_not_sent_on_raid(self):
        # Same CA pattern as dragons, but on foot: brood horror / snow leopard / black coach.
        path = self.journalled()
        self.lines_close()
        beast = self.player('brood_horror', 0, 0, speed=8, men=1, initial=1)
        gun = self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(20, walk=False)
        raids = [r for r in self.rows(path, 'raid') if r.get('unit') == str(beast.id)]
        self.assertEqual(raids, [])
        self.assertNotAfter(beast, gun)
        roles = [r.get('role') for r in self.rows(path, 'unit') if r.get('id') == str(beast.id)]
        self.assertTrue(roles and all(role == 'hero' for role in roles))

    @requires_game
    def test_roster_archetypes_do_not_crash_the_commander(self):
        """One tick per category×role sample from the live roster — no unit-key specials."""
        from database import decode
        from pack_io import read_pack
        from pathlib import Path
        from trainer_core import GAME

        def rows(table):
            entries = read_pack(Path(GAME) / 'data/db.pack',
                                lambda n, t=table: n.startswith('db\\' + t + '\\'))
            out = []
            for data in entries.values():
                out.extend(decode(table, data)[1])
            return out

        live = unit_profiles(GAME)
        land = {r['key']: r for r in rows('land_units_tables')}
        men_by_land = {}
        for r in rows('main_units_tables'):
            lu, men = r['land_unit'], r['num_men'] or 100
            prev = men_by_land.get(lu)
            if prev is None or men < prev:
                men_by_land[lu] = men

        samples = {}
        for key, row in land.items():
            profile = live.get(key)
            if not profile:
                continue
            bits = profile[0]
            single = men_by_land.get(key, 100) == 1
            has_ammo = (row.get('primary_ammo') or 0) > 0
            role = tactical_role(bits, single=single, has_ammo=has_ammo)
            bucket = (row['category'], role)
            if bucket not in samples:
                samples[bucket] = (key, profile, row, single, has_ammo, role)
        self.assertGreaterEqual(len(samples), 12, sorted(samples))

        units = dict(UNITS)
        for key, profile, *_ in samples.values():
            units[key] = profile
        self.g.DATA = self.table({'flags': FLAGS, 'uses': list(USES), 'units': units, 'abilities': ABILITIES})
        self.g.env_logs = self.lua.table()
        self.general = self.lua.execute('''
            return NEW_GENERAL(bm, {data=DATA, log=function(t) env_logs[#env_logs+1]=t end,
                report=function(t) reported=t end, free_cooldowns=function() return free_cooldowns end,
                free_winds=function() return free_winds end,
                free_fire=function() return free_fire end})
        ''')
        path = self.journalled()
        x = -200
        for key, profile, row, single, has_ammo, role in samples.values():
            names = flag_names(profile[0])
            extra = {
                'men': 1 if single else 80,
                'initial': 1 if single else 80,
                'speed': 8 if 'flanker' in names else 5,
            }
            if has_ammo:
                extra.update(
                    ammo=20, start_ammo=20, reach=160,
                    class_='art_fld' if role == 'arty' else (
                        'inf_mis' if row['category'] == 'inf_ranged' else 'cav_mis'),
                )
            elif role == 'cavalry':
                extra['class_'] = 'cav_shk'
            if 'fly' in names:
                extra['flies'] = True
            self.player(key, x, 0, **extra)
            x += 40
        self.enemy('swords', 0, 140)
        self.enemy('swords', 80, 150)
        self.mortar(0, 280)
        self.go('attack')
        self.run_ticks(5, walk=False)
        self.assertTrue(self.rows(path, 'field'))
        raiders = {r.get('unit') for r in self.rows(path, 'raid')}
        for rec in self.rows(path, 'unit'):
            if rec.get('side') == 'us' and rec.get('role') == 'hero':
                self.assertNotIn(rec.get('id'), raiders, rec.get('key'))

    def test_holding_still_sends_a_rider_after_the_guns_but_not_the_bowmen(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 100)
        self.enemy('archers', 150, 250, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        gun = self.mortar(-150, 250)
        knights = self.player('knights', 0, -20, class_='cav_shk', speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(knights, gun)

    def test_holding_with_only_bowmen_about_keeps_the_riders_home(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 100)
        self.enemy('archers', 150, 250, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        knights = self.player('knights', 0, -20, class_='cav_shk', speed=9)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    def test_a_raider_moves_on_to_the_next_gun_once_its_target_breaks(self):
        self.lines_close()
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        first = self.mortar(0, 300)
        second = self.mortar(200, 320)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(flyer, first)
        first.routing = True
        self.run_ticks(4, walk=False)
        self.assertTargets(flyer, second)

    def test_a_raid_is_not_reissued_every_tick(self):
        # Live log: 814 raid events at 500ms gaps while the dragon never showed job=raid.
        path = self.journalled()
        self.lines_close()
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(40, walk=False)
        raids = self.rows(path, 'raid')
        self.assertGreaterEqual(len(raids), 1)
        self.assertLessEqual(len(raids), 3)
        self.assertTrue(any(r.get('unit') == str(flyer.id) for r in raids))

    def test_a_raid_is_not_reissued_while_fighting_something_else(self):
        path = self.journalled()
        self.lines_close()
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        gun = self.mortar(0, 300)
        blocker = self.enemy('swords', 5, 20)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(flyer, gun)
        flyer.fighting, blocker.fighting = True, True
        self.run_ticks(50, walk=False)
        raids = self.rows(path, 'raid')
        self.assertLessEqual(len(raids), 4)

    def test_a_dragon_raid_is_not_reissued_every_tick(self):
        path = self.journalled()
        self.lines_close()
        dragon = self.player('dragon', 0, 0, speed=10, flies=True, men=1, initial=1)
        self.mortar(0, 300)
        self.go('attack')
        self.run_ticks(80, walk=False)
        raids = [r for r in self.rows(path, 'raid') if r.get('unit') == str(dragon.id)]
        self.assertLessEqual(len(raids), 4)

    def test_cavalry_on_a_wing_does_not_charge_while_the_line_is_still_marching(self):
        # Fair log: silver helms hit spirit hosts ~25s before the infantry line closed.
        # Keep the enemy front past commit_gap so this is still an advance, not contact.
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 280)
        knights = self.player('knights', 100, 100, class_='cav_shk', speed=9)
        wing = self.enemy('swords', 120, 220)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        order = self.order(knights)
        self.assertFalse(order and order.kind == 'attack' and order.target and order.target.id == wing.id)

    def test_charge_wait_does_not_release_cavalry_during_advance(self):
        # 21:09 log: free_charge flipped true ~18s after deployment and horse charged alone.
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 300)
        knights = self.player('knights', 40, 0, class_='cav_shk', speed=9)
        self.enemy('swords', 60, 250)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        self.run_ticks(int(self.g.TUNE.charge_wait / 1000) + 5, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        order = self.order(knights)
        self.assertFalse(order and order.kind == 'attack')

    def test_under_fire_inside_wary_range_commits_to_battle(self):
        # Past commit_gap (~175) the army must still enter battle once shot at inside wary.
        line = self.player('swords', 0, 0)
        self.enemy('swords', 0, 180)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        line.shot_at = True
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')

    def test_commit_gap_starts_battle_before_contact(self):
        # Native CONTACT band ~175 m; waiting for contact=115 lost the fair fight a minute late.
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 160)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')

    def test_stop_and_shoot_halts_the_line_while_bows_work(self):
        # Two actual firing solutions may delay a sector, even with a moving front.
        path = self.journalled()
        line = self.player('swords', 0, 0)
        self.shooter('archers', -20, -20, reach=160, behaviours={'fire_at_will': True})
        self.shooter('archers', 20, -20, reach=160, behaviours={'fire_at_will': True})
        foe = self.enemy('swords', 0, 130)
        self.go('attack')
        self.run_ticks(1, walk=False)
        fields = self.rows(path, 'field')
        self.assertIn(fields[-1].get('stop_shoot'), ('true', True, '1', 1))
        self.assertIsNone(self.order(line))
        # No ammunition was spent. The line must not wait indefinitely.
        self.run_ticks(16, walk=False)
        self.assertTargets(line, foe)

    def test_out_of_range_archers_advance_to_firing_range(self):
        for distance in (200, 245, 270, 300):
            with self.subTest(distance=distance):
                self.g.reset_field()
                self.g.clock = 0
                self.general = self.lua.execute('return NEW_GENERAL(bm, {data=DATA})')
                line = self.player('swords', 0, 0)
                bows = [self.shooter('archers', x, -20, reach=160) for x in (-20, 20)]
                foe = self.enemy('swords', 0, distance)
                self.go('attack')
                self.run_ticks(1, gap=500)
                self.assertEqual(self.order(line).kind, 'move')
                for tick in range(119):
                    self.run_ticks(1, gap=500)
                    if tick % 16 == 0:
                        for bow in bows:
                            if self.target(bow) and bow.unit_in_range(bow, foe):
                                bow.ammo -= 1
                self.assertGreater(line.z, 40)
                for bow in bows:
                    self.assertTrue(bow.unit_in_range(bow, foe))
                    self.assertTargets(bow, foe)

    def test_volley_in_one_wing_does_not_stop_other_wing(self):
        left = self.player('swords', -160, 0)
        right = self.player('swords', 160, 0)
        bows = [self.shooter('archers', x, -10, reach=160) for x in (-175, -145)]
        target = self.enemy('swords', -160, 125)
        other = self.enemy('swords', 160, 125)
        self.go('attack')
        self.run_ticks(1, walk=False)
        for bow in bows:
            self.assertTargets(bow, target)
        self.assertIsNone(self.order(left))
        self.assertTargets(right, other)

    def test_free_self_ability_can_be_used_without_winds(self):
        unit = self.player('swords', 0, 0, abilities=['rage'], fighting=True)
        unit.owner.current = 0
        self.enemy('swords', 0, 4, fighting=True)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual([c.key for c in self.cast_list()], ['rage'])

    def test_casters_compete_for_one_cast_on_target_benefit(self):
        self.player('swords', 0, 0, abilities=['rage'], fighting=True)
        healer = self.player('wizard', 0, -70, men=1, initial=1, abilities=['cure'])
        wounded = self.player('lord', 20, 0, hp=.45, lord=True, men=1, initial=1)
        self.enemy('swords', 0, 5, fighting=True)
        self.go()
        self.run_ticks(1, walk=False)
        self.assertEqual(len(self.cast_list()), 1)
        self.assertEqual(self.cast_list()[0].caster.id, healer.id)
        self.assertEqual(self.cast_list()[0].target.id, wounded.id)


    def test_stop_and_shoot_blocks_raids(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        self.shooter('archers', -20, -20, reach=160)
        self.shooter('archers', 20, -20, reach=160)
        self.player('knights', -80, 0, class_='cav_shk', speed=9)
        self.enemy('swords', 0, 200)
        self.mortar(-200, 220)
        self.go('attack')
        self.run_ticks(3, walk=False)
        self.assertEqual(self.rows(path, 'raid'), [])

    def test_assault_composition_releases_cavalry(self):
        # Native INITIAL ASSAULT at ≥30% in melee frees the hammer.
        self.player('swords', -20, 55, fighting=True)
        self.player('swords', 20, 55, fighting=True)
        held = self.enemy('swords', 0, 60, fighting=True)
        self.enemy('swords', 80, 120)
        knights = self.player('knights', 100, 0, class_='cav_shk', speed=9)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        order = self.order(knights)
        self.assertIsNotNone(order)
        self.assertIn(order.kind, ('attack', 'move'))

    def test_a_dragon_does_not_dive_the_enemy_lord_during_advance(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 300)
        dragon = self.player('dragon', 0, 0, speed=10, flies=True, men=1, initial=1)
        lord = self.enemy('lord', 0, 280, men=1, initial=1)
        self.go('attack')
        self.run_ticks(20, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        self.assertNotAfter(dragon, lord)

    def test_a_dragon_joins_the_line_fight_instead_of_opening_another(self):
        # 21:09: dragon opened a private war on syreens while spirit hosts stood free.
        self.player('swords', 0, 55, fighting=True)
        held = self.enemy('swords', 0, 60, fighting=True)
        open_ = self.enemy('plate', 80, 160, men=45)
        dragon = self.player('dragon', 0, 0, speed=10, flies=True, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        self.assertTargets(dragon, held)
        self.assertNotAfter(dragon, open_)

    def test_flyers_do_not_raid_across_the_field_while_marching_up(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 300)
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        gun = self.mortar(0, 450)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        self.assertNotAfter(flyer, gun)

    def test_cavalry_may_raid_guns_once_the_gap_is_inside_wary_range(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 120)
        knights = self.player('knights', -80, 0, class_='cav_shk', speed=9)
        gun = self.mortar(-200, 180)
        self.go('attack')
        self.run_ticks(1, walk=False)
        # Gap ~120 is inside wary (and may already be battle with contact=105).
        self.assertIn(self.general.phase(), ('advance', 'battle'))
        self.assertTargets(knights, gun)

    def battery_front(self, z=150):
        """Mixed line with two wings, a guarded cannon and two longer-ranged rifles."""
        self.g.attacker_side = True
        for x in (-28, 0, 28):
            self.player('swords', x, 0)
            self.enemy('spears', x, z)
        bows = [self.shooter(x=x, z=-25) for x in (-18, 18)]
        wings = [self.player('knights', x, -20, speed=9) for x in (-95, 95)]
        guns = [self.enemy('guns', x, z+25, reach=245, ammo=20, start_ammo=20) for x in (-20, 20)]
        battery = self.mortar(0, z+50)
        return bows, wings, guns, battery

    def test_auto_advances_an_assembled_line_when_the_battery_can_already_fire(self):
        path = self.journalled()
        self.battery_front(235)
        self.go('auto')
        self.run_ticks(walk=False)
        self.assertEqual(self.rows(path, 'regroup'), [])
        self.assertEqual(self.rows(path, 'advance')[0]['reason'], 'outranged')
        self.assertGreater(sum(1 for r in self.rows(path, 'order')
                               if r['kind'] == 'move' and float(r['z']) > 0), 1)

    def test_auto_splits_interception_from_pressure_and_records_observed_target(self):
        path = self.journalled()
        bows, wings, guns, battery = self.battery_front()
        enemy = self.enemy('knights', 85, 3, speed=8)
        enemy.aimed_at = bows[1]
        guns[0].aimed_at = bows[0]
        self.go('auto')
        self.run_ticks(walk=False)
        self.assertTargets(wings[1], enemy)
        self.assertEqual(self.rows(path, 'escort')[0]['cover'], str(bows[1].id))
        pressure = self.rows(path, 'press')
        self.assertEqual([(r['unit'], r['target']) for r in pressure], [(str(wings[0].id), str(battery.id))])
        observed = {r['id']: r.get('aim') for r in self.rows(path, 'unit')}
        self.assertEqual(observed[str(guns[0].id)], str(bows[0].id))
        self.assertEqual(observed[str(enemy.id)], str(bows[1].id))

    def test_auto_abandons_guns_when_the_path_closes(self):
        path = self.journalled()
        _, wings, _, battery = self.battery_front()
        self.go('auto')
        self.run_ticks(walk=False)
        start = self.rows(path, 'press')[0]
        rider = next(u for u in wings if str(u.id) == start['unit'])
        self.assertEqual(start['target'], str(battery.id))
        self.assertEqual(self.order(rider).kind, 'move')
        rider.no_path = True
        self.run_ticks(3, walk=False)
        self.assertEqual(self.rows(path, 'disengage')[0]['unit'], str(rider.id))
        self.assertEqual(sum(r['unit'] == str(rider.id) for r in self.rows(path, 'press')), 1)

    def raid_at_last_turn(self):
        path = self.journalled()
        bows, wings, _, battery = self.battery_front()
        self.go('auto')
        self.run_ticks(walk=False)
        raid = self.rows(path, 'press')[0]
        rider = next(u for u in wings if str(u.id) == raid['unit'])
        turn = self.order(rider)
        rider.x, rider.z = turn.x, turn.z
        self.run_ticks(walk=False)
        rider.z = battery.z + 30
        bows[0].rear_unit = self.g.enemy_armies[1]['items'][1]
        return path, rider, battery, bows[0].rear_unit

    def test_remote_alarm_does_not_recall_a_clear_final_approach_to_a_live_battery(self):
        path, rider, battery, _ = self.raid_at_last_turn()
        self.run_ticks(3, walk=False)
        self.assertTargets(rider, battery)
        self.assertFalse(self.rows(path, 'press_end'))
        battery.ammo = 0
        self.run_ticks(walk=False)
        self.assertEqual(self.rows(path, 'press_end')[0]['reason'], 'target')

    def test_alarm_recalls_a_raid_if_the_last_approach_is_blocked(self):
        path, rider, battery, spears = self.raid_at_last_turn()
        spears.x, spears.z = (rider.x + battery.x) / 2, (rider.z + battery.z) / 2
        self.run_ticks(3, walk=False)
        self.assertEqual(self.rows(path, 'press_end')[0]['reason'], 'recall')
        self.assertNotAfter(rider, battery)

    def mixed_battery(self, front_z, thin=False):
        path = self.journalled()
        self.g.attacker_side = True
        pikes = self.player('spears', 0, 0)
        self.player('swords', -30, 10)
        if not thin:
            self.player('swords', 30, 10)
        wing = self.player('knights', 30, -55, speed=8)
        bows = [self.shooter(x=x, z=-20) for x in (0, 25)]
        guns = [self.player('cannon', x, -75, class_='art_fld', reach=400, ammo=20, start_ammo=20)
                for x in (-10, 10)]
        riders = [self.enemy('knights', x, 180, speed=9, flies=x == 0, flying=x == 0)
                  for x in (-40, 0, 40, 60)]
        self.mortar(0, 250)
        self.enemy('swords', 0, front_z)
        self.go('auto')
        self.run_ticks(walk=False)
        self.assertFalse(self.rows(path, 'guard'))
        for unit in riders:
            unit.z -= 25
        self.run_ticks(walk=False)
        return path, pikes, wing, bows, guns, riders

    def test_two_infantry_must_not_be_split_for_advance_guard_duty(self):
        path, *_ = self.mixed_battery(260, thin=True)
        self.assertFalse(self.rows(path, 'guard'))

    def test_close_start_keeps_the_screen_local(self):
        path, _, _, bows, _, riders = self.mixed_battery(130)
        riders[0].x, riders[0].z = 0, 5
        riders[0].aimed_at = bows[0]
        self.run_ticks(2, walk=False)
        self.assertFalse(self.rows(path, 'guard'))
        self.assertEqual(self.rows(path, 'escort')[0]['target'], str(riders[0].id))

    def test_automatic_guards_stage_at_both_ranged_groups_before_flyers_land(self):
        path, pikes, wing, bows, guns, riders = self.mixed_battery(260)
        guards = {g['unit']: g for g in self.rows(path, 'guard')}
        self.assertEqual(set(guards), {str(pikes.id), str(wing.id)})
        self.assertIn(guards[str(pikes.id)]['cover'], {str(u.id) for u in bows})
        self.assertIn(guards[str(wing.id)]['cover'], {str(u.id) for u in guns})
        self.assertEqual(self.order(wing).kind, 'move')
        self.assertLess(self.order(wing).z, 0)
        self.assertFalse(any(r['unit'] == str(wing.id) for r in self.rows(path, 'raid')))
        riders[1].flying = False
        riders[1].z = 6
        self.run_ticks(3, walk=False)
        # Keep the charge defence while they land, attack once they are tied.
        self.assertEqual((self.order(pikes).x, self.order(pikes).z), (pikes.x, pikes.z))
        riders[1].fighting = True
        riders[1].z = -10
        self.run_ticks(4, walk=False)
        self.assertTargets(pikes, riders[1])

    def test_unsupported_foot_runs_across_long_artillery_approach(self):
        self.g.attacker_side = True
        foot = [self.player('swords', x, 0, shot_at=True, speed=3) for x in (-30, 0, 30)]
        self.player('knights', 0, 210, speed=9, fighting=True)
        self.enemy('swords', 0, 225, fighting=True)
        self.enemy('swords', 40, 250)
        self.mortar(-50, 285)
        self.mortar(50, 285)
        self.go('auto')
        self.run_ticks(3, walk=False)
        self.assertTrue(all(self.order(u).run for u in foot))
        self.assertTrue(any(self.target(u) and self.target(u).z > 235 for u in foot))

    def test_auto_hold_and_unarmed_batteries_do_not_trigger_long_detours(self):
        path = self.journalled()
        _, _, guns, battery = self.battery_front()
        self.go('hold')
        self.run_ticks(walk=False)
        self.assertFalse(self.rows(path, 'press'))
        for gun in guns+[battery]:
            gun.ammo = 0
        self.go('auto')
        self.run_ticks(4, walk=False)
        self.assertFalse(self.rows(path, 'press'))

    def test_auto_short_pursuit_ends_before_the_main_line_is_abandoned(self):
        path = self.journalled()
        self.g.attacker_side = True
        rider = self.player('knights', -95, 0, speed=9)
        gun = self.mortar(-95, 35)
        for x in (40, 70, 100):
            self.player('swords', x, 0, fighting=True)
            self.enemy('swords', x, 8, fighting=True)
        self.go('auto')
        self.run_ticks(1, walk=False)
        self.assertTargets(rider, gun)
        gun.routing = True
        self.run_ticks(4, walk=False)
        self.assertTargets(rider, gun)
        self.assertEqual(len(self.rows(path, 'pursue')), 1)
        self.run_ticks(8, walk=False)
        self.assertEqual(self.order(rider).kind, 'halt')
        self.assertEqual(len(self.rows(path, 'pursue')), 1)
        self.run_ticks(4, walk=False)
        self.assertNotEqual(getattr(self.target(rider), 'id', None), gun.id)

    def test_auto_melee_allows_a_switch_but_not_an_immediate_reversal(self):
        self.battery_front(235)
        self.go('auto')
        self.run_ticks(walk=False)
        line = self.g.player_armies[1]['items'][1]
        foes = self.g.enemy_armies[1]['items']
        a, b = foes[1], foes[2]
        line.fighting = a.fighting = b.fighting = True
        a.z = b.z = 2
        a.x, b.x = line.x-3, line.x+3
        a.hp = .90
        self.run_ticks(walk=False, gap=3000)
        self.assertTargets(line, a)
        b.hp = .75
        self.run_ticks(walk=False, gap=3000)
        self.assertTargets(line, b)
        a.hp = .60
        self.run_ticks(2, walk=False, gap=3000)
        self.assertTargets(line, b)
        self.run_ticks(walk=False, gap=3000)
        self.assertTargets(line, a)

    def test_auto_does_not_send_the_flying_commander_after_a_battery(self):
        path = self.journalled()
        self.battery_front(150)
        lord = self.player('star_dragon', 0, 95, flies=True, lord=True, initial=1, men=1, speed=9)
        self.go('auto')
        self.run_ticks(3, walk=False)
        self.assertFalse([r for r in self.rows(path, 'press') if r['unit'] == str(lord.id)])

    def test_field_power_discounts_battered_regiments_on_both_sides(self):
        path = self.journalled()
        self.player('swords', 0, 0, hp=.10, men=10)
        self.enemy('swords', 0, 100, hp=.10, men=10)
        self.go('auto')
        self.run_ticks(walk=False)
        field = self.rows(path, 'field')[0]
        self.assertEqual((int(field['power']), int(field['enemy_power'])), (52, 52))

    def test_a_raid_survives_brushing_into_another_fight(self):
        self.lines_close()
        flyer = self.player('knights', 0, 0, speed=9, flies=True)
        gun = self.mortar(0, 300)
        blocker = self.enemy('swords', 10, 40)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(flyer, gun)
        flyer.fighting, blocker.fighting = True, True
        before = len(self.g.order_log)
        self.run_ticks(8, walk=False)
        self.assertTrue(self.attacked(flyer, gun) or (
            self.order(flyer) and self.order(flyer).target and self.order(flyer).target.id == gun.id))
        # Must not thrash a fresh raid/attack every tick while stuck in the wrong melee.
        gun_orders = [o for o in list(self.g.order_log.values())[before:]
                      if o.unit == flyer.id and o.order.kind == 'attack' and o.order.target
                      and o.order.target.id == gun.id]
        self.assertLessEqual(len(gun_orders), 3)

    def test_shooters_walk_up_to_range_instead_of_sprinting_in(self):
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 220)
        bows = self.shooter('archers', 0, -30, reach=160, speed=9)
        self.enemy('archers', 40, 200, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        order = self.order(bows)
        if order and order.kind == 'move':
            self.assertFalse(order.run)

    def test_a_mobile_shooter_in_range_does_not_keep_closing(self):
        # Skycutter fair log: close_in every few seconds walked it into the guns.
        self.lines_close()
        chariot = self.player('raiders', 0, 0, reach=180, ammo=30, start_ammo=30,
                              speed=9, class_='cav_mis')
        self.enemy('swords', 0, 120)
        self.go('attack')
        self.run_ticks(1, walk=False)
        order = self.order(chariot)
        self.assertFalse(order and order.kind == 'move' and bool(order.run)
                         and getattr(order, 'z', None) is not None and order.z > chariot.z + 5)
        self.run_ticks(6, walk=False)
        closes = [o for o in self.g.order_log.values()
                  if o.unit == chariot.id and o.order.kind == 'move' and o.order.run
                  and o.order.z is not None and o.order.z > 30]
        self.assertEqual(closes, [])

    def test_archers_behind_the_line_halt_once_gap_is_in_bow_range(self):
        # 21:09 fair log: court guards marched with full ammo through contact (~136s).
        # Native was already spending arrows near ~230m; halt at 1.45×reach.
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 220)
        bows = self.shooter('archers', 0, -40, reach=160)
        self.go('attack')
        self.run_ticks(8, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        marches = [o for o in self.g.order_log.values()
                   if o.unit == bows.id and o.order.kind == 'move' and o.order.run
                   and o.order.z is not None and o.order.z > bows.z + 20]
        self.assertEqual(marches, [])

    def test_halted_shooters_turn_fire_at_will_back_on(self):
        # hold_fire(false) no-op'd when not holding; FAW stayed off and quivers stayed full.
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 140)
        bows = self.shooter('archers', 0, -40, reach=160, behaviours={'fire_at_will': True})
        self.go('attack')
        self.run_ticks(1, walk=False)
        bows.behaviours.fire_at_will = False
        self.run_ticks(4, walk=False)
        self.assertTrue(bows.behaviours.fire_at_will)

    def test_idle_archers_shoot_when_engine_range_lags_a_finished_move(self):
        # 21:27: court guards sat idle under a stale move; unit_in_range stayed false.
        self.player('swords', 0, 50, fighting=True)
        foe = self.enemy('swords', 0, 55, fighting=True)
        bows = self.shooter('archers', 0, 0, reach=160, behaviours={'fire_at_will': True})
        bows.ignore_range = True
        self.go('attack')
        self.run_ticks(2, walk=False)
        bows.idle = True
        self.run_ticks(3, walk=False)
        self.assertTargets(bows, foe)

    def test_fair_opening_keeps_dragon_back_and_bows_shooting(self):
        # Condensed HEF/CST fair open: dragon must not dive; bows must shoot, not sprint.
        line = [self.player('swords', x, 0) for x in (-40, 0, 40)]
        bows = [self.shooter('archers', x, -40, reach=160, behaviours={'fire_at_will': True})
                for x in (-20, 20)]
        horse = self.player('knights', 80, -20, class_='cav_shk', speed=9)
        dragon = self.player('dragon', -80, -20, speed=10, flies=True, men=1, initial=1)
        for x in (-40, 0, 40):
            self.enemy('swords', x, 220)
        guns = self.enemy('archers', 60, 260, reach=160, ammo=40, start_ammo=40, class_='inf_mis')
        self.enemy('archers', -60, 260, reach=160, ammo=40, start_ammo=40, class_='inf_mis')
        self.go('attack')
        self.run_ticks(12, walk=False)
        self.assertEqual(self.general.phase(), 'advance')
        self.assertNotAfter(dragon, guns)
        self.assertFalse(self.order(horse) and self.order(horse).kind == 'attack')
        for b in bows:
            order = self.order(b)
            self.assertFalse(order and order.kind == 'move' and order.run
                             and getattr(order, 'z', None) is not None and order.z > b.z + 30)
            self.assertTrue(b.behaviours.fire_at_will or (order and order.kind == 'attack'))
        # Stop-and-shoot may halt the line once bows are in band; nobody sprints past.
        for u in line:
            order = self.order(u)
            self.assertFalse(order and order.kind == 'move' and order.run
                             and getattr(order, 'z', None) is not None and order.z > 80)

    def test_cavalry_is_released_once_only_enemy_bows_remain(self):
        # Fair finish dragged on while horse waited; with no enemy line left, free the hammer.
        self.player('swords', 0, 0, fighting=True)
        guns = self.enemy('archers', 40, 80, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        self.enemy('archers', -40, 90, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        knights = self.player('knights', 60, -40, class_='cav_shk', speed=9)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual(self.general.phase(), 'battle')
        order = self.order(knights)
        self.assertIsNotNone(order)
        self.assertIn(order.kind, ('attack', 'move'))
        self.assertTrue(self.attacked(knights, guns) or (order.target and order.target.id == guns.id)
                        or order.kind == 'move')

    def test_a_small_held_elite_does_not_soak_the_whole_line(self):
        # 21:09: lions+pelts+helms+dragon all on one syreen while spirit hosts stood free.
        ours = [self.player('swords', x, 0) for x in (-40, -20, 0, 20, 40)]
        elite = self.enemy('plate', 0, 60, men=45, fighting=True)
        self.player('swords', 0, 57, fighting=True)
        free = self.enemy('rabble', 80, 70, men=120)
        self.go('attack')
        self.run_ticks(1, walk=False)
        on_elite = sum(1 for u in ours if self.target(u) and self.target(u).id == elite.id)
        on_free = sum(1 for u in ours if self.target(u) and self.target(u).id == free.id)
        self.assertLessEqual(on_elite, 2)
        self.assertGreaterEqual(on_free, 1)

    def test_a_held_enemy_is_charged_from_behind(self):
        knights = self.player('knights', 0, -120, class_='cav_shk', speed=9)
        self.player('swords', 0, 95, fighting=True)
        foe = self.enemy('swords', 0, 100, fighting=True)
        self.go('attack')
        at = None
        for _ in range(60):
            self.run_ticks(1)
            if self.attacked(knights, foe):
                at = knights.z
                break
        self.assertIsNotNone(at)
        self.assertGreater(at, 115)              # the charge starts from behind it, not beside it

    def test_riding_out_turns_aside_from_what_stands_behind(self):
        knights, _ = self.melee_knights()
        self.enemy('swords', 0, -50)
        self.run_ticks(7, walk=False)
        order = self.order(knights)
        self.assertEqual(order.kind, 'move')
        self.assertGreater(abs(order.x), 20)
        self.assertLess(order.z, 0)

    def test_shooters_concentrate_their_fire(self):
        shooters = [self.shooter('archers', x, 0) for x in (-20, 0, 20)]
        self.enemy('swords', -30, 120)
        self.enemy('swords', 30, 120)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertEqual(len({self.target(u).id for u in shooters}), 1)

    def test_fire_spreads_once_a_target_has_enough(self):
        shooters = [self.shooter('archers', x, 0) for x in (-40, -20, 0, 20, 40)]
        self.enemy('swords', -30, 120)
        self.enemy('swords', 30, 120)
        self.go('hold')
        self.run_ticks(1, walk=False)
        per_target = {}
        for u in shooters:
            per_target[self.target(u).id] = per_target.get(self.target(u).id, 0) + 1
        self.assertEqual(sorted(per_target.values()), [2, 3])

    def test_bowmen_shooting_at_us_are_shot_first(self):
        mine = self.shooter('archers', 0, 0)
        self.enemy('archers', -30, 120, reach=160, ammo=20, start_ammo=20, class_='inf_mis')
        angry = self.enemy('archers', 30, 120, reach=160, ammo=20, start_ammo=20, class_='inf_mis', aimed_at=mine)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertTargets(mine, angry)

    def test_a_wavering_unit_is_relieved_and_pulls_back(self):
        tired = self.player('swords', 0, 0, fighting=True, wavering=True, hp=.6)
        foe = self.enemy('swords', 0, 3, fighting=True)
        fresh = self.player('swords', 50, -20)
        self.go('attack')
        self.run_ticks(1, walk=False)
        back = self.order(tired)
        self.assertEqual(back.kind, 'move')
        self.assertTrue(back.run)
        self.assertLess(back.z, -20)
        self.assertTargets(fresh, foe)
        self.assertTrue(self.order(fresh).run)

    def test_a_wavering_unit_holding_two_enemies_is_not_pulled_out(self):
        tired = self.player('swords', 0, 0, fighting=True, wavering=True, hp=.6)
        self.enemy('swords', 0, 3, fighting=True)
        self.enemy('swords', 10, 3, fighting=True)
        self.player('swords', 50, -20)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(tired))

    def test_with_nobody_fresh_nearby_a_wavering_unit_stays(self):
        tired = self.player('swords', 0, 0, fighting=True, wavering=True, hp=.6)
        self.enemy('swords', 0, 3, fighting=True)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(tired))

    # The battle plan -----------------------------------------------------------------
    def test_a_friend_getting_the_worse_of_a_fight_is_helped_first(self):
        self.player('swords', 0, 0, fighting=True, hp=.3)
        beater = self.enemy('swords', 0, 3, fighting=True)
        helper = self.player('swords', 40, 0)
        self.enemy('swords', 40, 30)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(helper, beater)

    def test_an_even_fight_does_not_pull_a_unit_off_its_own_enemy(self):
        self.player('swords', 0, 0, fighting=True)
        self.enemy('swords', 0, 3, fighting=True)
        unit = self.player('swords', 40, 0)
        own = self.enemy('swords', 40, 30)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, own)

    def test_the_reserve_goes_in_when_one_of_ours_is_being_beaten(self):
        line, horse = self.army_of_eight()
        self.enemy('swords', -60, 60)
        self.enemy('swords', 60, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(horse))
        line[3].fighting, line[3].hp = True, .3
        self.enemy('swords', line[3].x, 3, fighting=True)
        self.run_ticks(1, walk=False)
        self.assertIsNotNone(self.order(horse))

    def test_two_units_do_not_both_take_the_easy_fight(self):
        ours = [self.player('swords', 0, 0), self.player('swords', 20, 0)]
        easy = self.enemy('rabble', 10, 60)
        hard = self.enemy('plate', 60, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertEqual({self.target(u).id for u in ours}, {easy.id, hard.id})

    def test_a_mission_is_not_dropped_for_one_only_a_little_better(self):
        self.fight_elsewhere()
        unit = self.player('swords', 0, 0)
        first = self.enemy('swords', 0, 130)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, first)
        self.enemy('rabble', 0, 128)
        self.run_ticks(12, walk=False)
        self.assertTargets(unit, first)

    def test_a_mission_survives_a_spell_of_melee(self):
        # KEEP while fighting used to wipe assigned, so the next free tick re-auctioned.
        unit = self.player('swords', 0, 0)
        first = self.enemy('swords', 0, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, first)
        unit.fighting, first.fighting = True, True
        self.run_ticks(6, walk=False)
        unit.fighting = False
        self.enemy('rabble', 30, 55)
        self.run_ticks(2, walk=False)
        self.assertTargets(unit, first)

    def test_a_mission_survives_when_the_auction_has_no_room(self):
        # When every mark is already taken, spare used to nil assigned and the unit wandered.
        unit = self.player('swords', 80, 0)
        first = self.enemy('swords', 80, 60)
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(unit, first)
        holders = [self.player('swords', x, 0) for x in (-40, -20, 0, 20, 40)]
        self.enemy('swords', 0, 60)
        self.enemy('swords', -40, 60)
        self.run_ticks(8, walk=False)
        self.assertTargets(unit, first)
        self.assertGreaterEqual(sum(self.order(u) is not None for u in holders), 3)

    def test_a_held_tarpit_does_not_eat_the_whole_army(self):
        ours = [self.player('swords', x, 0) for x in (-40, -20, 0, 20, 40)]
        mob = self.enemy('rabble', 0, 60, men=120, fighting=True)
        self.player('swords', 0, 57, fighting=True)
        lord = self.enemy('lord', 80, 70, men=1, initial=1)
        self.go('attack')
        self.run_ticks(1, walk=False)
        on_mob = sum(1 for u in ours if self.target(u) and self.target(u).id == mob.id)
        on_lord = sum(1 for u in ours if self.target(u) and self.target(u).id == lord.id)
        self.assertLessEqual(on_mob, 2)
        self.assertGreaterEqual(on_lord, 1)

    def test_a_wounded_lord_is_finished_ahead_of_the_tarpit(self):
        free = self.player('swords', 40, 0)
        self.player('swords', 0, 57, fighting=True)
        self.enemy('rabble', 0, 60, men=120, fighting=True)
        lord = self.enemy('lord', 45, 55, men=1, initial=1)
        lord.hp = 0.3
        self.go('attack')
        self.run_ticks(1, walk=False)
        self.assertTargets(free, lord)

    def test_holding_cavalry_does_not_ride_at_their_line_on_timing(self):
        knights = self.player('knights', 100, 0, class_='cav_shk', speed=9)
        self.player('swords', 0, 0)
        self.enemy('swords', 0, 60)
        self.go('hold')
        self.run_ticks(1, walk=False)
        self.assertIsNone(self.order(knights))

    def test_routed_enemies_get_one_rider_each_and_nobody_else_waits_on_them(self):
        self.fight_elsewhere()
        riders = [self.player('knights', x, 0, speed=9) for x in (0, 20, 40)]
        runner = self.enemy('swords', 20, 60, routing=True, speed=5)
        self.go('attack')
        self.run_ticks(1, walk=False)
        after = [u for u in riders if self.order(u) and self.order(u).kind == 'attack'
                 and self.order(u).target.id == runner.id]
        self.assertEqual(len(after), 1)
        self.assertTrue(all(self.order(u) for u in riders))

    def test_each_units_mission_is_on_file(self):
        path = self.journalled()
        self.player('swords', 0, 0)
        foe = self.enemy('swords', 0, 50)
        self.go('attack')
        self.run_ticks(1, walk=False)
        ours = [u for u in self.rows(path, 'unit') if u['side'] == 'us']
        self.assertEqual(ours[-1]['job'], 'strike:' + str(foe.id))

    def test_march_walks_when_shot_at_from_far_off(self):
        foot = self.player('swords', 0, 0, walk=3, speed=5)
        self.enemy('swords', 0, 600)
        self.go('attack')
        foot.shot_at = True
        self.run_ticks(1, walk=False)
        self.assertFalse(self.order(foot).run)

    def test_auto_opening_equal_infantry_engages_at_100_metres(self):
        self.g.attacker_side = True
        positions = (-50, -30, -10, 10, 30, 50)
        line = [self.player('swords', x, 0) for x in positions]
        for x in positions:
            self.enemy('swords', x, 100)
        self.go('auto')
        self.run_ticks(walk=False)
        self.assertGreater(sum(self.target(u) is not None for u in line), len(line) // 2)

    def test_auto_opening_stronger_mixed_line_engages_while_firing_at_135_metres(self):
        self.g.attacker_side = True
        line = [self.player('swords', x, 0) for x in (-50, -30, -10, 10, 30, 50)]
        archers = [self.shooter(x=x, z=-20, reach=190) for x in (-30, -10, 10, 30)]
        for x in (-40, -20, 0, 20, 40):
            self.enemy('swords', x, 135)
        self.go('auto')
        self.run_ticks(2, walk=False)
        self.assertTrue(any(self.target(u) and not self.order(u).melee_mode for u in archers))
        self.assertGreater(sum(self.target(u) is not None for u in line), len(line) // 2)

    def test_auto_opening_lateral_movement_does_not_trigger_countercharge_wait(self):
        # A weakened line still considers waiting for a countercharge.
        self.g.attacker_side = True
        line = [self.player('swords', x, 0, hp=.45) for x in (-30, -10, 10, 30)]
        foes = [self.enemy('swords', x, 90) for x in (-20, 0, 20)]
        self.go('auto')
        self.run_ticks(walk=False)
        for _ in range(5):
            for foe in foes:
                foe.x += 4
            self.run_ticks(walk=False)
        self.assertGreater(sum(self.target(u) is not None for u in line), len(line) // 2)


class GeneralDataTests(unittest.TestCase):
    def test_role_tokens(self):
        self.assertEqual(role_flags('ranged_harasser_flanker', 'small', 'none'),
                         flags('ranged', 'harasser', 'flanker'))
        self.assertEqual(role_flags('flying_melee_flanker_shock_highvalue', 'large', 'none'),
                         flags('melee', 'flanker', 'shock', 'high', 'large', 'fly'))
        self.assertEqual(role_flags('melee_anti_large', 'small', 'wh_missile_block_35_wood'),
                         flags('melee', 'anti_large', 'shield'))
        self.assertEqual(role_flags('ranged_indirect_arty', 'large_bst', 'none'),
                         flags('ranged', 'arty', 'large'))
        self.assertEqual(role_flags('melee_flanker_shock', 'ethereal', 'none', 'cavalry'),
                         flags('melee', 'flanker', 'shock', 'large'))
        self.assertEqual(role_flags('melee', 'small', 'none', 'war_beast'), flags('melee'))
        self.assertEqual(role_flags('melee', 'ethereal', 'none', 'inf_melee'), flags('melee'))
        self.assertEqual(role_flags('melee', 'elves_wef_large', 'none', 'inf_melee'), flags('melee', 'large'))

    def test_tactical_role_is_attribute_driven(self):
        self.assertEqual(tactical_role(flags('melee', 'flanker', 'large'), single=True), 'hero')
        self.assertEqual(tactical_role(flags('melee', 'flanker', 'large', 'fly'), single=True), 'hero')
        self.assertEqual(tactical_role(flags('melee', 'flanker', 'shock', 'large'), single=False), 'cavalry')
        self.assertEqual(tactical_role(flags('ranged'), has_ammo=True), 'shooter')
        self.assertEqual(tactical_role(flags('ranged', 'arty'), has_ammo=True), 'arty')
        self.assertEqual(tactical_role(flags('mage', 'high'), single=True), 'caster')
        self.assertEqual(tactical_role(flags('melee', 'high'), single=True), 'hero')
        self.assertEqual(tactical_role(flags('melee', 'shield', 'brace')), 'line')

    def test_every_use_is_handled_by_the_commander(self):
        text = (SRC / 'ingame/general.lua').read_text(encoding='utf-8')
        for use in USES:
            self.assertIn('function choose.' + use + '(', text)

    def test_ability_uses(self):
        def use(usage, kind='wh_type_hex', spawned=None):
            return ability_use({'ai_usage': usage, 'spawned_unit': spawned}, kind)
        self.assertEqual(use('augment_melee_self'), 'self')
        self.assertEqual(use('augment_melee_area'), 'bless')
        self.assertEqual(use('augment_ranged_area'), 'shooters')
        self.assertEqual(use('augment_defense_ranged'), 'cover')
        self.assertEqual(use('healing_area'), 'heal')
        self.assertEqual(use('hex_ranged'), 'hex_shooters')
        self.assertEqual(use('hex_armour_area'), 'hex')
        self.assertEqual(use('vortex_breath_ap'), 'nuke')
        self.assertEqual(use('direct_damage_single_entity'), 'snipe')
        self.assertEqual(use('direct_damage_single_entity_area'), 'nuke')
        self.assertEqual(use('projectile_homing_single_ap'), 'snipe')
        self.assertEqual(use('aoe_centred_on_self'), 'burst')
        self.assertEqual(use('vortex', 'wh_type_summon_unit'), 'summon')
        self.assertEqual(use(None, 'x', spawned='some_unit'), 'summon')
        self.assertIsNone(use('upgrade_weapons', 'wh_type_magic_missile'))
        self.assertIsNone(use(None, 'wh_type_transform'))

    def test_a_table_we_cannot_read_does_not_stop_the_build(self):
        import build_ingame
        from pathlib import Path
        self.assertEqual(build_ingame.general_tables(Path('Z:/missing'))['units'], {})
        with patch.object(build_ingame, 'general_data', side_effect=TypeError('layout changed')):
            self.assertEqual(build_ingame.general_tables('anything')['abilities'], {})


@requires_game
class LiveTableTests(unittest.TestCase):
    """Against the installed game: the numbers the commander lives on."""

    @classmethod
    def setUpClass(cls):
        from trainer_core import GAME
        cls.units = unit_profiles(GAME)

    def test_cannons_shoot_flat_and_spears_can_brace(self):
        self.assertTrue(self.units['wh_main_emp_art_great_cannon'][0] & FLAGS['direct'])
        self.assertFalse(self.units['wh_main_emp_art_mortar'][0] & FLAGS['direct'])
        self.assertTrue(self.units['wh_main_emp_inf_handgunners'][0] & FLAGS['direct'])
        self.assertTrue(self.units['wh_main_emp_inf_spearmen_0'][0] & FLAGS['brace'])

    def test_only_true_guns_stand_still(self):
        self.assertTrue(self.units['wh_main_emp_art_mortar'][0] & FLAGS['arty'])
        for vehicle in ('wh3_dlc23_chd_veh_magma_cannon', 'wh2_dlc13_emp_veh_steam_tank_driver_ror_0'):
            self.assertFalse(self.units[vehicle][0] & FLAGS['arty'], vehicle)

    def test_spell_danger_comes_from_the_vortex_table(self):
        from general_data import ability_catalog
        from trainer_core import GAME
        catalog = ability_catalog(GAME)
        drifting = catalog['wh_main_spell_fire_the_burning_head']
        self.assertGreater(drifting[9], 70)
        self.assertLessEqual(drifting[9], 100)
        bombardment = catalog['wh_main_spell_heavens_comet_of_casandora']
        self.assertEqual(bombardment[9], 50)

    def test_quest_battle_summons_are_never_cast(self):
        from general_data import USES, ability_catalog
        from trainer_core import GAME
        catalog = ability_catalog(GAME)
        for key in ('wh_dlc08_quest_abilities_master_of_souls', 'wh_dlc04_quest_abilities_servant_of_nagash',
                    'wh2_dlc10_quest_passive_the_rats_overwhelm'):
            self.assertNotIn(key, catalog)
        # Ordinary summons, including those that call up ordinary units, stay.
        for key in ('wh3_main_lord_abilities_nurgling_tide', 'wh3_dlc29_lord_abilities_raise_legion'):
            self.assertEqual(USES[catalog[key][0] - 1], 'summon')

    def test_known_units(self):
        halberds = self.units['wh_main_emp_inf_halberdiers']
        self.assertTrue(halberds[0] & FLAGS['anti_large'] and halberds[0] & FLAGS['brace'])
        self.assertEqual(halberds[3], 16)          # bonus v large
        self.assertEqual(halberds[6:8], [26, 42])  # attack, defence
        self.assertEqual(halberds[10:15], [8, 20, 5.6, 1, 70])     # blow, how often, men hit, morale
        franz = self.units['wh_main_emp_cha_karl_franz_0']
        self.assertEqual(franz[9], 4280)
        self.assertEqual(franz[10:14], [140, 330, 4.0, 5])
        reiksguard = self.units['wh_main_emp_cav_reiksguard']
        self.assertTrue(reiksguard[0] & FLAGS['large'] and reiksguard[0] & FLAGS['shock'])
        self.assertEqual(self.units['wh_main_dwf_inf_ironbreakers'][2], 125)
        self.assertTrue(self.units['wh_main_emp_art_mortar'][0] & FLAGS['arty'])

    def test_newest_dlc_is_covered_without_hand_written_lists(self):
        self.assertTrue(any('_dlc29_' in key for key in self.units))

    def test_every_land_unit_gets_an_attribute_driven_role(self):
        """Offline stand-in for in-game A/B: classify the whole db.pack roster."""
        from collections import Counter
        from database import decode
        from pack_io import read_pack
        from pathlib import Path
        from trainer_core import GAME

        def rows(table):
            entries = read_pack(Path(GAME) / 'data/db.pack',
                                lambda n, t=table: n.startswith('db\\' + t + '\\'))
            out = []
            for data in entries.values():
                out.extend(decode(table, data)[1])
            return out

        land = {r['key']: r for r in rows('land_units_tables')}
        men_by_land = {}
        for r in rows('main_units_tables'):
            lu, men = r['land_unit'], r['num_men'] or 100
            prev = men_by_land.get(lu)
            if prev is None or men < prev:
                men_by_land[lu] = men

        counts = Counter()
        bad = []
        for key, row in land.items():
            profile = self.units.get(key)
            if not profile:
                continue
            bits = profile[0]
            names = flag_names(bits)
            single = men_by_land.get(key, 100) == 1
            has_ammo = (row.get('primary_ammo') or 0) > 0
            role = tactical_role(bits, single=single, has_ammo=has_ammo)
            counts[role] += 1
            if single and 'large' in names and 'flanker' in names and role == 'cavalry':
                bad.append(key)
            if role == 'cavalry' and single and 'large' in names:
                bad.append(key)
            if 'arty' in names and role != 'arty':
                bad.append(('arty', key, role))
        self.assertEqual(bad, [], bad[:20])
        self.assertGreater(counts['line'], 100)
        self.assertGreater(counts['cavalry'], 50)
        self.assertGreater(counts['hero'], 100)
        self.assertGreater(counts['shooter'], 50)
        self.assertGreater(counts['caster'], 50)
        self.assertGreater(counts['arty'], 10)
        # Live monsters that used to be mis-raided as cavalry.
        for key in ('wh2_main_hef_mon_star_dragon', 'wh2_dlc16_skv_mon_brood_horror_0',
                    'wh_main_vmp_veh_black_coach', 'wh3_main_ksl_mon_snow_leopard_summoned_0'):
            if key not in land:
                continue
            bits = self.units[key][0]
            self.assertEqual(
                tactical_role(bits, single=men_by_land.get(key, 1) == 1,
                              has_ammo=(land[key].get('primary_ammo') or 0) > 0),
                'hero', key)
