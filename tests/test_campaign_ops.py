import unittest
from lupa.lua51 import LuaRuntime

from trait_data import negative_traits
from trainer_core import GAME
from tests import requires_game, SRC

HARNESS = r'''
player = 'wh_main_emp_empire'
players_turn = true
multiplayer = false
busy = false
messages, errors, queue, journal_log, listeners = {}, {}, {}, {}, {}

function out(_) end
ModLog = out

common = {
    get_localised_string = function(k)
        local map = {
            regions_onscreen_reg_altdorf = '阿尔道夫',
            regions_onscreen_reg_grunburg = '格伦堡',
            regions_onscreen_reg_middenheim = '米登海姆',
            regions_onscreen_reg_ruin = '荒芜废墟',
            factions_screen_name_wh_main_emp_middenland = '米登领',
        }
        return map[k] or ''
    end,
    get_context_value = function(kind, cqi, expr)
        assert(kind == 'CcoCampaignCharacter')
        if cqi ~= 101 or skill_unreadable then return nil end
        if expr == 'IsPlayerCharacter' then return true end
        if expr == 'HasUncommitedSkills' then return uncommitted == true end
        if expr == 'SkillPointsAvailable' then return avail_pts end
        if expr == 'SkillList.Size' then return #char_skills end
        local idx, field = string.match(expr, '^SkillList%.At%((%d+)%)%.(.+)$')
        if idx then
            local s = char_skills[tonumber(idx) + 1]
            return s and s[field]
        end
        return nil
    end,
}

factions = {}
regions = {}
chars = {}

function make_faction(name, dead, rebel)
    local f = {dead = dead == true, rebel = rebel == true, wars = {}, trades = {}, vassal_of = nil}
    function f:name() return name end
    function f:is_null_interface() return false end
    function f:is_dead() return self.dead end
    function f:is_rebels() return self.rebel end
    function f:at_war_with(other) return self.wars[other:name()] == true end
    function f:is_vassal() return self.vassal_of ~= nil end
    function f:master()
        return self.vassal_of and factions[self.vassal_of] or {is_null_interface = function() return true end}
    end
    function f:character_list()
        local arr = {}
        for _, ch in pairs(chars) do
            if ch:faction():name() == name then arr[#arr + 1] = ch end
        end
        table.sort(arr, function(a, b) return a:cqi() < b:cqi() end)
        return {num_items = function() return #arr end, item_at = function(_, i) return arr[i + 1] end}
    end
    factions[name] = f
    return f
end

player_f = make_faction(player, false, false)
midden_f = make_faction('wh_main_emp_middenland', false, false)
rebel_f = make_faction('wh_main_emp_empire_rebels', false, true)
player_f.wars['wh_main_emp_middenland'] = true
midden_f.wars[player] = true

function make_region(rname, pname, owner_name, level, capital, corruption, abandoned)
    local r = {owner = owner_name, level = level or 1, capital = capital ~= false, corruption = corruption or 0, abandoned = abandoned == true, dev_pts = 0}
    function r:name() return rname end
    function r:province_name() return pname end
    function r:is_null_interface() return false end
    function r:is_abandoned() return self.abandoned end
    function r:owning_faction()
        if self.abandoned or not self.owner then return {is_null_interface = function() return true end} end
        return factions[self.owner]
    end
    function r:settlement()
        return {
            is_null_interface = function() return false end,
            is_province_capital = function() return r.capital end,
            region = function() return r end,
            primary_slot = function()
                return {
                    region = function() return r end,
                    has_building = function() return not r.abandoned end,
                    building = function()
                        return {
                            building_level = function() return r.level end,
                            chain = function() return r.chain end,
                            name = function() return r.key or ('town_' .. r.level) end,
                        }
                    end,
                }
            end,
        }
    end
    regions[rname] = r
    return r
end

make_region('reg_altdorf', 'prov_reikland', player, 2, true, 45, false)
make_region('reg_grunburg', 'prov_reikland', player, 1, false, 45, false)
make_region('reg_middenheim', 'prov_middenland', 'wh_main_emp_middenland', 3, true, 10, false)
make_region('reg_ruin', 'prov_wasteland', nil, 0, false, 0, true)

avail_pts = 1
char_skills = {
    {Key = 'bg_innate', Level = 1, IsBackgroundSkill = true, Indent = 0},
    {Key = 'route_marcher', Level = 1, IsBackgroundSkill = false, Indent = 0},
    {Key = 'quartermaster', Level = 3, IsBackgroundSkill = false, Indent = 2},
}

function make_char(cqi, owner_f, wounded, garrison, traits_list, unit_hps)
    local c = {wounded = wounded == true, traits = traits_list or {}, units = {}}
    for idx, hp in ipairs(unit_hps or {}) do
        local u = {hp = hp}
        function u:is_null_interface() return false end
        function u:percentage_proportion_of_full_strength() return self.hp end
        c.units[idx] = u
    end
    function c:cqi() return cqi end
    function c:is_null_interface() return false end
    function c:faction() return owner_f end
    function c:is_wounded() return self.wounded end
    function c:has_military_force() return #self.units > 0 or garrison == true end
    function c:military_force()
        return {
            is_null_interface = function() return false end,
            is_armed_citizenry = function() return garrison == true end,
            unit_list = function()
                return {num_items = function() return #c.units end, item_at = function(_, i) return c.units[i + 1] end}
            end,
        }
    end
    function c:all_traits() return self.traits end
    chars[cqi] = c
    return c
end

make_char(101, player_f, false, false, {'wh2_main_trait_lazy', 'wh2_main_trait_wins_against_chaos', 'wh_dlc07_trait_brt_lord_bad_coward'}, {35, 60, 100})
make_char(102, player_f, true, false, {}, {})
make_char(103, player_f, true, false, {}, {})
make_char(201, midden_f, false, false, {}, {80})
selected_cqi = 101

cm = {
    is_multiplayer = function() return multiplayer end,
    is_local_players_turn = function() return players_turn end,
    char_lookup_str = function(_, cqi) return 'character_cqi:' .. tostring(cqi) end,
    get_character_by_cqi = function(_, cqi) return chars[cqi] end,
    get_region = function(_, rname) return regions[rname] end,
    get_faction = function(_, fname) return factions[fname] end,
    instantly_set_settlement_primary_slot_level = function(_, st, lv)
        if reject_ops then return end
        local r = st:region()
        local cap = r.cap or (r.capital and 5 or 3)
        r.level = math.min(lv, cap)
    end,
    instantly_upgrade_building_in_region = function(_, slot, key)
        local r = slot:region()
        assert(key == 'town_' .. (r.level + 1))
        r.steps = (r.steps or 0) + 1
        if not reject_upgrade then r.level = r.level + 1 end
    end,
    add_development_points_to_region = function(_, rname, pts)
        if reject_ops then return end
        regions[rname].dev_pts = regions[rname].dev_pts + pts
    end,
    get_total_corruption_value_in_region = function(_, reg)
        return reg.corruption
    end,
    change_corruption_in_province_by = function(_, pname, ctype, val, factor)
        assert(ctype == nil and val == 100 and factor == 'post_battle_corruption_swing')
        if reject_ops then return end
        for _, r in pairs(regions) do
            if r:province_name() == pname then r.corruption = 0 end
        end
    end,
    transfer_region_to_faction = function(_, rname, fname)
        if reject_ops then return end
        local r = regions[rname]
        r.abandoned = false
        r.owner = fname
    end,
    set_unit_hp_to_unary_of_maximum = function(_, u, unary)
        assert(unary == 1)
        if not reject_ops then u.hp = 100 end
    end,
    stop_character_convalescing = function(_, cqi)
        if not reject_ops and chars[cqi] then chars[cqi].wounded = false end
    end,
    remove_skill_point = function(_, lookup, key, refund)
        assert(lookup == 'character_cqi:101' and refund == true)
        if reject_ops then return end
        for _, s in ipairs(char_skills) do
            if s.Key == key and s.Level > 0 then
                s.Level = s.Level - 1
                avail_pts = avail_pts + 1
                break
            end
        end
    end,
    force_remove_trait = function(_, lookup, tkey)
        assert(lookup == 'character_cqi:101')
        if reject_ops then return end
        local list = chars[101].traits
        local kept = {}
        for _, t in ipairs(list) do
            if t ~= tkey then kept[#kept + 1] = t end
        end
        chars[101].traits = kept
    end,
    force_make_peace = function(_, a, b)
        if reject_ops then return end
        factions[a].wars[b] = false
        factions[b].wars[a] = false
    end,
    faction_has_trade_agreement_with_faction = function(_, fa, fb)
        return fa.trades[fb:name()] == true
    end,
    force_make_trade_agreement = function(_, a, b)
        if reject_ops then return end
        factions[a].trades[b] = true
        factions[b].trades[a] = true
    end,
    force_make_vassal = function(_, master, vassal)
        if reject_ops then return end
        factions[master].wars[vassal] = false
        factions[vassal].wars[master] = false
        factions[vassal].vassal_of = master
    end,
    force_confederation = function(_, absorbing, target)
        if reject_ops then return end
        factions[target].dead = true
        for _, r in pairs(regions) do
            if r.owner == target then r.owner = absorbing end
        end
    end,
}

core = {
    remove_listener = function(_, name) listeners[name] = nil end,
    add_listener = function(_, name, event, cond, fn) listeners[name] = {event = event, cond = cond, fn = fn} end,
}

function trigger(event, ctx)
    for _, l in pairs(listeners) do
        if l.event == event and (l.cond == true or l.cond(ctx)) then l.fn(ctx) end
    end
end

function select_settlement(rname)
    trigger('SettlementSelected', {region = function() return regions[rname] end})
end

env = {
    traits = {negative = {wh2_main_trait_lazy = '拖沓', wh_dlc07_trait_brt_lord_bad_coward = '胆小'}},
    faction = function() return player_f end,
    character = function() return selected_cqi and chars[selected_cqi] or nil end,
    set_busy = function(flag) busy = flag end,
    message = function(msg) messages[#messages + 1] = msg end,
    callback = function(fn) queue[#queue + 1] = fn end,
    guard = function(fn)
        local ok, err = pcall(fn)
        if not ok then errors[#errors + 1] = tostring(err) end
        return ok
    end,
    render = function() end,
    journal = function() return function(line) journal_log[#journal_log + 1] = line end end,
}

function flush()
    local batch = queue
    queue = {}
    for _, fn in ipairs(batch) do fn() end
end
'''


class CampaignOpsTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.g = self.lua.globals()
        self.lua.execute(HARNESS)
        self.lua.execute((SRC / 'ingame/campaign_ops.lua').read_text('utf-8') + '\nops = create_campaign_ops(env)')
        self.ops = self.g.ops

    @requires_game
    def test_live_db_negative_traits_extracts_harmful_traits_without_false_positives(self):
        data = negative_traits(GAME)
        neg = data['negative']
        self.assertGreaterEqual(len(neg), 50)
        self.assertEqual(neg.get('wh2_main_trait_lazy'), '拖沓')
        self.assertEqual(neg.get('wh_dlc07_trait_brt_lord_bad_coward'), '胆小')
        self.assertFalse(any('_trait_defeated_' in k or 'lord_trait' in k or 'dummy' in k for k in neg))

    def test_settlement_level_upgrades_capital_and_respects_minor_settlement_cap(self):
        self.g.select_settlement('reg_altdorf')
        self.assertIn('阿尔道夫', self.ops.summary())
        self.ops.settlement_level(5)
        self.g.flush()
        self.assertEqual(self.g.regions['reg_altdorf'].level, 5)
        self.assertIn('5 级', self.g.messages[1])

        # Minor settlement caps at tier 3 without raising a false error.
        self.g.select_settlement('reg_grunburg')
        self.ops.settlement_level(5)
        self.g.flush()
        self.assertEqual(self.g.regions['reg_grunburg'].level, 3)
        self.assertEqual(len(self.g.errors), 0)
        self.assertIn('上限 3 级', self.g.messages[2])
        self.assertIn('小城升至五级', self.g.messages[2])

    def start_town_upgrade(self, cap, goal=5):
        self.lua.execute("env.town_tiers = {minor={'town_1','town_2','town_3','town_4','town_5'}}")
        self.g.select_settlement('reg_grunburg')
        r = self.g.regions['reg_grunburg']
        r.cap, r.chain = cap, 'minor'
        self.ops.settlement_level(goal)
        return r

    def test_skipped_town_uses_native_limit_and_reports_incompatibility(self):
        self.lua.execute("env.town_tiers = {}; env.skipped_towns = {minor='升级路线不完整'}")
        self.g.select_settlement('reg_grunburg')
        r = self.g.regions['reg_grunburg']
        r.chain = 'minor'
        self.ops.settlement_level(5)
        self.g.flush()
        self.assertEqual(r.level, 3)
        self.assertIn('升级路线不兼容', self.g.messages[1])
        self.assertFalse(self.g.busy)
        self.assertEqual(len(self.g.errors), 0)
        self.g.select_settlement('reg_altdorf')
        self.ops.settlement_level(5)
        self.g.flush()
        self.assertEqual(self.g.regions['reg_altdorf'].level, 5)

    def test_extended_town_reacquires_slots_till_requested_tier(self):
        r = self.start_town_upgrade(1)
        self.g.select_settlement('reg_altdorf')
        for expected in range(2, 6):
            self.g.flush()
            self.assertEqual(r.level, expected)
            self.assertTrue(self.g.busy)
            self.assertEqual(len(self.g.messages), 0)
        self.g.flush()
        self.assertFalse(self.g.busy)
        self.assertEqual(r.steps, 4)
        self.assertIn('格伦堡 主城设为 5 级', self.g.messages[1])
        self.assertEqual(self.g.regions['reg_altdorf'].level, 2)
        self.assertEqual(len(self.g.errors), 0)
        self.g.select_settlement('reg_grunburg')
        self.ops.settlement_level(1)
        self.g.flush()
        self.assertEqual((r.level, r.steps), (1, 4))

    def test_extended_town_stops_at_four_and_never_retries_a_rejected_step(self):
        r = self.start_town_upgrade(3, 4)
        self.g.flush()
        self.g.flush()
        self.assertEqual((r.level, r.steps), (4, 1))
        self.g.reject_upgrade = True
        r.level = 3
        self.ops.settlement_level(5)
        self.g.flush()
        self.g.flush()
        self.assertFalse(self.g.busy)
        self.assertEqual((r.level, r.steps), (3, 2))
        self.assertIn('当前 3 级', self.g.errors[1])
        self.assertEqual((len(self.g.queue), len(self.g.messages)), (0, 1))

    def test_extended_town_stops_on_ownership_key_or_turn_change(self):
        for change in ('owner', 'key', 'turn'):
            with self.subTest(change=change):
                r = self.start_town_upgrade(3)
                if change == 'turn':
                    self.g.players_turn = False
                else:
                    r[change] = 'wh_main_emp_middenland'
                self.g.flush()
                self.assertFalse(self.g.busy)
                self.assertIsNone(r.steps)
                self.assertEqual(len(self.g.messages), 0)
                self.g.players_turn, r.owner, r.key = True, self.g.player, None
        self.assertEqual(len(self.g.errors), 3)

    def test_town_toggle_blocks_direct_setting_and_delayed_fallback_but_not_capital(self):
        self.lua.execute("env.permits = function(k) return k == 'town_1' or k == 'town_2' or k == 'town_3' end")
        with self.assertRaisesRegex(Exception, '小城升至五级'):
            self.start_town_upgrade(3)
        self.assertEqual(self.g.regions['reg_grunburg'].level, 1)
        self.g.select_settlement('reg_altdorf')
        self.ops.settlement_level(5)
        self.g.flush()
        self.assertEqual(self.g.regions['reg_altdorf'].level, 5)
        self.lua.execute("env.permits = function() return true end")
        r = self.start_town_upgrade(3)
        self.lua.execute("env.permits = function() return false end")
        self.g.flush()
        self.assertEqual(r.level, 3)
        self.assertIsNone(r.steps)
        self.assertIn('已关闭', self.g.errors[1])

    def test_native_setter_reaching_tier_five_needs_no_fallback(self):
        r = self.start_town_upgrade(5)
        self.g.flush()
        self.assertIsNone(r.steps)
        self.assertIn('5 级', self.g.messages[1])
        self.assertFalse(self.g.busy)

    def test_province_growth_purify_and_region_transfer_including_ruins(self):
        self.g.select_settlement('reg_altdorf')
        self.ops.province_growth_add(10)
        self.g.flush()
        self.assertEqual(self.g.regions['reg_altdorf'].dev_pts, 10)

        self.ops.province_purify()
        self.g.flush()
        self.assertEqual(self.g.regions['reg_altdorf'].corruption, 0)
        self.assertEqual(self.g.regions['reg_grunburg'].corruption, 0)

        with self.assertRaisesRegex(Exception, '已归属我方'):
            self.ops.region_transfer()

        self.g.select_settlement('reg_middenheim')
        self.assertEqual(self.ops.selected_faction(), 'wh_main_emp_middenland')
        self.ops.region_transfer()
        self.g.flush()
        self.assertEqual(self.g.regions['reg_middenheim'].owner, 'wh_main_emp_empire')

        self.g.select_settlement('reg_ruin')
        self.ops.region_transfer()
        self.g.flush()
        self.assertFalse(self.g.regions['reg_ruin'].abandoned)
        self.assertEqual(self.g.regions['reg_ruin'].owner, 'wh_main_emp_empire')
        self.assertIn('废墟', list(self.g.messages.values())[-1])

    def test_respec_skips_all_writes_when_tree_or_points_are_incomplete(self):
        for damage in ('char_skills[2].Level=nil', 'char_skills[3].Key=char_skills[2].Key',
                       'char_skills[1].IsBackgroundSkill=nil', 'avail_pts=nil', 'uncommitted=true'):
            with self.subTest(damage=damage):
                self.lua.execute("calls=0; function cm:remove_skill_point() calls=calls+1 end")
                self.lua.execute(damage)
                with self.assertRaises(Exception):
                    self.ops.respec_skills()
                self.assertEqual(self.g.calls, 0)
                self.lua.execute("char_skills[2].Level=1; char_skills[3].Key='quartermaster'; "
                                 "char_skills[1].IsBackgroundSkill=true; avail_pts=1; uncommitted=false")

    def test_respec_never_reports_a_refund_on_missing_or_mismatched_readback(self):
        for damage in ('skill_unreadable=true', 'char_skills[2].Level=nil', "char_skills[3].Key='changed'",
                       'avail_pts=nil', 'avail_pts=1', 'uncommitted=true', 'table.remove(char_skills,3)'):
            with self.subTest(damage=damage):
                self.lua.execute('before_reset={}; for i,s in ipairs(char_skills) do '
                                 'local t={}; for k,v in pairs(s) do t[k]=v end; before_reset[i]=t end')
                self.g.reject_ops = damage == 'skill_unreadable=true'
                self.ops.respec_skills()
                self.lua.execute(damage)
                self.g.flush()
                self.assertIn('洗点结果未确认', list(self.g.errors.values())[-1])
                self.assertEqual(list(self.g.messages.values()), [])
                self.assertFalse(self.g.busy)
                self.lua.execute('char_skills=before_reset; avail_pts=1; uncommitted=false; '
                                 'skill_unreadable=false; errors={}')

    def test_respec_never_removes_the_same_underlying_skill_twice_for_a_duplicate_node(self):
        self.lua.execute("""
            char_skills[4]=char_skills[3]
            local remove=cm.remove_skill_point
            calls=0
            function cm:remove_skill_point(...)
                calls=calls+1
                return remove(self,...)
            end
        """)
        self.ops.respec_skills()
        self.g.flush()
        self.assertEqual(self.g.calls, 4)
        self.assertEqual(self.g.avail_pts, 5)
        self.assertIn('退还 4 点', self.g.messages[1])
        self.assertEqual(list(self.g.errors.values()), [])

    def test_respec_keyed_readback_survives_reorder_and_reports_partial_success(self):
        self.lua.execute("""
            local remove=cm.remove_skill_point
            function cm:remove_skill_point(lookup,key,refund)
                if key=='quartermaster' then return false end
                return remove(self,lookup,key,refund)
            end
        """)
        self.ops.respec_skills()
        self.lua.execute('char_skills[2],char_skills[3]=char_skills[3],char_skills[2]')
        self.g.flush()
        self.assertEqual(self.g.avail_pts, 2)
        self.assertEqual(self.g.char_skills[2].Level, 3)
        self.assertIn('部分技能未重置，确认退还 1 点', self.g.messages[1])
        self.assertEqual(list(self.g.errors.values()), [])

    def test_army_heal_revive_wounded_respec_skills_and_clean_traits(self):
        self.ops.heal_army()
        self.g.flush()
        self.assertEqual([self.g.chars[101].units[i].hp for i in (1, 2, 3)], [100, 100, 100])

        self.ops.revive_wounded()
        self.g.flush()
        self.assertFalse(self.g.chars[102].wounded)
        self.assertFalse(self.g.chars[103].wounded)
        self.assertIn('2 名', list(self.g.messages.values())[-1])

        self.ops.respec_skills()
        self.g.flush()
        self.assertEqual(self.g.char_skills[1].Level, 1)  # background skill untouched
        self.assertEqual(self.g.char_skills[2].Level, 0)
        self.assertEqual(self.g.char_skills[3].Level, 0)
        self.assertEqual(self.g.avail_pts, 5)
        self.assertIn('退还 4 点', list(self.g.messages.values())[-1])

        self.ops.clean_traits()
        self.g.flush()
        remaining = list(self.g.chars[101].traits.values())
        self.assertEqual(remaining, ['wh2_main_trait_wins_against_chaos'])
        self.assertIn('拖沓', list(self.g.messages.values())[-1])
        self.assertIn('胆小', list(self.g.messages.values())[-1])

    def test_cannot_make_own_overlord_a_vassal_or_absorb_it(self):
        self.lua.execute("""trigger('CharacterSelected',{character=function() return chars[201] end})
            factions.wh_main_emp_empire.vassal_of='wh_main_emp_middenland'""")
        for command in (self.ops.diplo_vassal, self.ops.diplo_confed):
            with self.assertRaisesRegex(Exception, '目标宗主'):
                command()

    def test_diplomacy_peace_trade_vassal_confederation_and_readback_rejection(self):
        self.lua.execute("trigger('CharacterSelected', {character = function() return chars[201] end})")
        self.assertEqual(self.ops.selected_faction(), 'wh_main_emp_middenland')

        with self.assertRaisesRegex(Exception, '战争状态'):
            self.ops.diplo_trade()

        self.ops.diplo_peace()
        self.g.flush()
        self.assertFalse(self.g.player_f.wars['wh_main_emp_middenland'])

        self.ops.diplo_trade()
        self.g.flush()
        self.assertTrue(self.g.player_f.trades['wh_main_emp_middenland'])

        self.ops.diplo_vassal()
        self.g.flush()
        self.assertEqual(self.g.midden_f.vassal_of, 'wh_main_emp_empire')

        self.g.reject_ops = True
        self.ops.diplo_confed()
        self.g.flush()
        self.assertEqual(len(self.g.errors), 1)
        self.assertIn('强制合邦未生效', self.g.errors[1])

        self.g.reject_ops = False
        self.ops.diplo_confed()
        self.g.flush()
        self.assertTrue(self.g.midden_f.dead)
        self.assertIsNone(self.ops.selected_faction())

    def test_confed_blocks_cross_race_allows_greenskin_subcultures_and_blocks_quest_factions(self):
        self.lua.execute('''
            function player_f:subculture() return 'wh_main_sc_grn_greenskins' end
            savage_f = make_faction('wh_main_grn_top_knotz', false, false)
            function savage_f:subculture() return 'wh_main_sc_grn_savage_orcs' end
            dwarf_f = make_faction('wh_main_dwf_dwarfs', false, false)
            function dwarf_f:subculture() return 'wh_main_sc_dwf_dwarfs' end
            quest_f = make_faction('wh_main_emp_quest_battle', false, false)
            function quest_f:is_quest_battle_faction() return true end
            make_char(301, savage_f, false, false, {}, {100})
            make_char(302, dwarf_f, false, false, {}, {100})
            make_char(303, quest_f, false, false, {}, {100})
        ''')
        # Quest battle faction cannot be selected/operated on as a diplomatic target.
        self.lua.execute("trigger('CharacterSelected', {character = function() return chars[303] end})")
        with self.assertRaisesRegex(Exception, '任务战斗临时势力'):
            self.ops.diplo_peace()

        # Cross-race confederation (Greenskins -> Dwarfs) is blocked cleanly before calling engine.
        self.lua.execute("trigger('CharacterSelected', {character = function() return chars[302] end})")
        with self.assertRaisesRegex(Exception, '仅支持合邦同文化种族派系'):
            self.ops.diplo_confed()

        # Greenskins <-> Savage Orcs cross-subculture confederation is permitted.
        self.lua.execute("trigger('CharacterSelected', {character = function() return chars[301] end})")
        self.ops.diplo_confed()
        self.g.flush()
        self.assertTrue(self.g.savage_f.dead)


if __name__ == '__main__':
    unittest.main()
