import unittest
from lupa.lua51 import LuaRuntime
from tests import SRC


class TeleportTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(r'''
            player='player'; players_turn=true; multiplayer=false; reject_teleport=false
            cam_x, cam_y = 300.0, 200.0
            spawn_xy = {120, 80}
            messages, notices, logs, journal, queue, listeners = {}, {}, {}, {}, {}, {}
            selected_cqi = 101
            function out(s) logs[#logs+1]=s end
            ModLog = out
            f = {name=function() return player end, is_null_interface=function() return false end}
            enemy_f = {name=function() return 'enemy' end, is_null_interface=function() return false end}
            function make_char(cqi, owner_f, x, y, wounded, garrison)
                local c = {pos_x=x, pos_y=y}
                function c:cqi() return cqi end
                function c:is_null_interface() return false end
                function c:faction() return owner_f end
                function c:is_wounded() return wounded == true end
                function c:has_military_force() return garrison ~= nil end
                function c:military_force()
                    return {is_null_interface=function() return false end,
                            is_armed_citizenry=function() return garrison == true end}
                end
                function c:logical_position_x() return self.pos_x end
                function c:logical_position_y() return self.pos_y end
                return c
            end
            chars = {
                [101] = make_char(101, f, 10, 20, false, false),
                [102] = make_char(102, enemy_f, 95, 65, false, false),
                [103] = make_char(103, f, 15, 25, true, false),
                [104] = make_char(104, f, 18, 28, false, true),
            }
            cm = {}
            function cm:is_multiplayer() return multiplayer end
            function cm:is_local_players_turn(force) assert(force==true); return players_turn end
            function cm:char_lookup_str(cqi) return 'character_cqi:' .. tostring(cqi) end
            function cm:get_character_by_cqi(cqi) return chars[cqi] end
            function cm:get_camera_position() return cam_x, cam_y end
            function cm:dis_to_log(dx, dy) return dx / 2, dy / 2 end
            function cm:find_valid_spawn_location_for_character_from_position(owner, lx, ly, same_reg, dist)
                assert(owner == player)
                if same_reg and fallback_only then return -1, -1 end
                return spawn_xy[1], spawn_xy[2]
            end
            function cm:find_valid_spawn_location_for_character_from_settlement(owner, region, sea, same_reg, dist)
                assert(owner == player and region == 'wh3_main_reg_altdorf')
                if same_reg and fallback_only then return -1, -1 end
                return spawn_xy[1], spawn_xy[2]
            end
            function cm:find_valid_spawn_location_for_character_from_character(owner, lookup, same_reg, dist)
                assert(owner == player and lookup == 'character_cqi:102')
                if same_reg and fallback_only then return -1, -1 end
                return spawn_xy[1], spawn_xy[2]
            end
            function cm:teleport_to(lookup, x, y)
                assert(lookup == 'character_cqi:101')
                if not reject_teleport then
                    chars[101].pos_x, chars[101].pos_y = x, y
                end
            end
            core = {}
            function core:remove_listener(name) listeners[name] = nil end
            function core:add_listener(name, event, cond, fn, persistent)
                listeners[name] = {event=event, cond=cond, fn=fn}
            end
            function trigger(event, ctx)
                for _, l in pairs(listeners) do
                    if l.event == event and (l.cond == true or l.cond(ctx)) then l.fn(ctx) end
                end
            end
            env = {
                faction = function() return f end,
                character = function() return selected_cqi and chars[selected_cqi] or nil end,
                reselect = function(cqi) reselected = cqi; selected_cqi = cqi end,
                message = function(s) messages[#messages+1] = s end,
                callback = function(fn) queue[#queue+1] = fn end,
                guard = function(fn) local ok, err = pcall(fn); if not ok then notices[#notices+1] = tostring(err) end; return ok end,
                render = function() renders = (renders or 0) + 1 end,
                journal = function(name) journal_name = name; return function(t) journal[#journal+1] = t end end,
            }
            function flush() local q = queue; queue = {}; for _, fn in ipairs(q) do fn() end end
        ''')
        factory = self.lua.execute((SRC / 'ingame/teleport.lua').read_text(encoding='utf-8') + '\nreturn create_teleport')
        self.g = self.lua.globals()
        self.api = factory(self.g.env)

    def test_camera_teleport_converts_coordinates_uses_fallback_and_verifies_readback(self):
        self.g.fallback_only = True
        self.api.to_camera()
        self.g.flush()
        self.assertEqual((self.g.chars[101].pos_x, self.g.chars[101].pos_y), (120, 80))
        self.assertIn('镜头中心 (120, 80)', list(self.g.messages.values())[-1])
        self.assertEqual(self.g.reselected, 101)

    def test_click_target_settlement_teleports_armed_character_even_after_selection_clears(self):
        self.assertTrue(self.api.toggle())
        self.assertTrue(self.api.enabled())
        self.g.selected_cqi = None  # simulates SettlementSelected clearing M.selected_cqi
        self.lua.execute('''
            trigger('SettlementSelected', {garrison_residence=function()
                return {is_null_interface=function() return false end,
                        region=function() return {is_null_interface=function() return false end,
                                                  name=function() return 'wh3_main_reg_altdorf' end} end}
            end})
        ''')
        self.assertFalse(self.api.enabled())
        self.g.flush()
        self.assertEqual((self.g.chars[101].pos_x, self.g.chars[101].pos_y), (120, 80))
        self.assertEqual(self.g.selected_cqi, 101)
        self.assertIn('目标城镇旁 (120, 80)', list(self.g.messages.values())[-1])

    def test_click_target_character_ignores_self_and_teleports_to_other_army(self):
        self.api.toggle()
        # Re-clicking the armed character itself does not consume or cancel the armed state.
        self.lua.execute("trigger('CharacterSelected', {character=function() return chars[101] end})")
        self.assertTrue(self.api.enabled())
        # Clicking another army/hero teleports next to it and disarms.
        self.lua.execute("trigger('CharacterSelected', {character=function() return chars[102] end})")
        self.assertFalse(self.api.enabled())
        self.g.flush()
        self.assertEqual((self.g.chars[101].pos_x, self.g.chars[101].pos_y), (120, 80))
        self.assertIn('目标角色旁 (120, 80)', list(self.g.messages.values())[-1])

    def test_rejects_invalid_selection_off_turn_no_spawn_and_failed_readback(self):
        for bad_cqi in (None, 102, 103, 104):
            self.g.selected_cqi = bad_cqi
            with self.assertRaises(Exception):
                self.api.toggle()
            with self.assertRaises(Exception):
                self.api.to_camera()
        self.g.selected_cqi = 101
        self.g.players_turn = False
        with self.assertRaisesRegex(Exception, '己方回合'):
            self.api.to_camera()
        self.g.players_turn = True
        self.g.spawn_xy = self.lua.table(-1, -1)
        with self.assertRaisesRegex(Exception, '没有可用的通行落点'):
            self.api.to_camera()
        self.g.spawn_xy = self.lua.table(140, 90)
        self.g.reject_teleport = True
        self.api.to_camera()
        self.g.flush()
        self.assertIn('传送未生效', list(self.g.notices.values())[-1])

    def test_failed_click_teleport_restores_mover_selection_for_retry(self):
        self.api.toggle()
        self.g.selected_cqi = None
        self.g.spawn_xy = self.lua.table(-1, -1)
        self.lua.execute('''
            trigger('SettlementSelected', {garrison_residence=function()
                return {is_null_interface=function() return false end,
                        region=function() return {is_null_interface=function() return false end,
                                                  name=function() return 'wh3_main_reg_altdorf' end} end}
            end})
        ''')
        self.assertIn('没有可用的通行落点', list(self.g.notices.values())[-1])
        self.assertEqual(self.g.selected_cqi, 101)

        self.api.toggle()
        self.g.selected_cqi = None
        self.g.spawn_xy = self.lua.table(140, 90)
        self.g.reject_teleport = True
        self.lua.execute("trigger('CharacterSelected', {character=function() return chars[102] end})")
        self.g.flush()
        self.assertIn('传送未生效', list(self.g.notices.values())[-1])
        self.assertEqual(self.g.selected_cqi, 101)


if __name__ == '__main__':
    unittest.main()
