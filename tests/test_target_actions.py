from pathlib import Path
import unittest
from lupa.lua51 import LuaRuntime

from tests import ROOT, SRC, REFERENCE


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute('''
            current_player='player'; saved={}; queue={}; notices={}
            core={remove_listener=function() end,add_listener=function() end}
            function out() end
            function UIComponent(c) return c end
            function wrap(data)
                function data:Call(key,...)
                    local v=self[key]
                    assert(v~=nil, 'undefined CCO field '..key)
                    if type(v)=='function' then return v(self,...) else return v end
                end
                return data
            end
            f={name=function() return current_player end}
            owner=wrap({Key='player'})
            cd={is_null_interface=function() return false end}
            ch={cqi=function() return 101 end,
                character_subtype_key=function() return 'emp_lord' end,
                character_details=function() return cd end,
                is_null_interface=function() return false end,faction=function() return f end,
                is_wounded=function() return wounded==true end,has_military_force=function() return not no_force end}
            raw_points=0; is_player_char=true; uncommitted=false
            skills={
                {Key='choice_mount',Level=0,TotalLevels=1,IsBackgroundSkill=false,Status='active'},
                {Key='skill1',Level=0,TotalLevels=3,IsBackgroundSkill=false,Status='active'},
                {Key='skill2',Level=0,TotalLevels=3,IsBackgroundSkill=false,Status='inactive'},
                {Key='skill_locked',Level=0,TotalLevels=2,IsBackgroundSkill=false,Status='locked_due_to_rank'},
                {Key='bg_skill',Level=1,TotalLevels=1,IsBackgroundSkill=true,Status='active'},
            }
            function spendable_points()
                local cap=0
                for _,s in ipairs(skills) do
                    if not s.IsBackgroundSkill and (s.Status=='active' or s.Status=='inactive') then
                        cap=cap+math.max(0,s.TotalLevels-s.Level)
                    end
                end
                return math.min(raw_points,cap)
            end
            common={get_context_value=function(kind,cqi,expr)
                assert(kind=='CcoCampaignCharacter' and cqi==101)
                if unreadable then return nil end
                if expr=='IsPlayerCharacter' then return is_player_char end
                if expr=='HasUncommitedSkills' then return uncommitted end
                if expr=='SkillPointsAvailable' then return spendable_points() end
                if expr=='SkillList.Size' then return #skills end
                local idx,field=string.match(expr,'^SkillList%.At%((%d+)%)%.(.+)$')
                if idx then
                    local s=skills[tonumber(idx)+1]
                    return s and s[field]
                end
                error('unexpected expression '..tostring(expr))
            end}
            contexts={}
            native={}
            for i=1,4 do
                local id=i
                contexts[i]=wrap({UniqueUiId='unit_'..id,Name='Same type',FactionContext=owner,IsCharacter=false,ExperienceLevel=1,
                    DevLevelUp=function(self,delta) if not reject_rank then self.ExperienceLevel=self.ExperienceLevel+delta end end})
                native[i]={command_queue_index=function() return id end,
                    is_null_interface=function() return false end, faction=function() return f end,
                    has_unit_commander=function() return id==3 end,
                    associated_character=function() return {is_null_interface=function() return id~=4 end} end,
                    experience_level=function() return contexts[id].ExperienceLevel end}
            end
            units={num_items=function() return #native end,item_at=function(_,i) return native[i+1] end}
            function ch:military_force() return {unit_list=function() return units end,is_armed_citizenry=function() return garrison==true end} end
            function f:character_list() return {num_items=function() return 1 end,item_at=function() return ch end} end
            function cco(kind,id) assert(kind=='CcoCampaignUnit'); return contexts[id] end
            function component(kind, value) return {GetContextObject=function(_,requested) if requested==kind then return value end end} end
            local function find_skill(key)
                for _,s in ipairs(skills) do if s.Key==key then return s end end
            end
            cm={}
            function cm:get_saved_value(key) return saved[key] end
            function cm:set_saved_value(key,value) saved[key]=value end
            function cm:char_lookup_str(id) return 'character_cqi:'..tostring(id) end
            function cm:get_character_by_cqi(id) assert(id==101); return ch end
            function cm:add_experience_to_unit(u,delta)
                if not reject_rank and u:command_queue_index()~=reject_unit then local c=contexts[u:command_queue_index()]; c.ExperienceLevel=c.ExperienceLevel+delta end
            end
            function cm:character_details_add_skill_point(details,key)
                assert(details==cd)
                local s=assert(find_skill(key))
                assert(s.Level<s.TotalLevels)
                if not reject_skill_points then s.Level=s.Level+1 end
            end
            function cm:add_skill(c,key,ignore_requirements,ignore_points)
                if ignore_points==true then
                    assert(c==ch and ignore_requirements==true)
                    return self:character_details_add_skill_point(cd,key)
                end
                assert(c==ch and ignore_requirements==true and ignore_points==false)
                local s=assert(find_skill(key))
                assert((s.Status=='active' or s.Level>0) and s.Level<s.TotalLevels and raw_points>0)
                if not reject_skill_points then
                    s.Level=s.Level+1
                    raw_points=raw_points-1
                end
            end
            function cm:remove_skill_point(lookup,key,refund)
                assert(lookup=='character_cqi:101')
                local s=assert(find_skill(key))
                if not reject_skill_points then
                    assert(s.Level>0)
                    s.Level=s.Level-1
                    if refund~=false then raw_points=raw_points+1 end
                end
            end
            env={faction=function() return f end,
                character=function() if not no_selection then return ch end end,
                setting=function(id,field) return current_player..'_'..id..'_'..field end,
                data={complete=true,exclusive={emp_lord={choice_mount=true}}},
                message=function(text) notices[#notices+1]=text end,
                callback=function(fn) queue[#queue+1]=fn end,
                guard=function(fn) local ok,err=pcall(fn); if not ok then notices[#notices+1]=tostring(err) end; return ok end,
                render=function() render_count=(render_count or 0)+1 end,
                journal=function(name) journal_name=name; return function(text) journal[#journal+1]=text end end}
            journal={}
            function flush() local q=queue; queue={}; for _,fn in ipairs(q) do fn() end end
        ''')
        self.lua.execute((SRC / 'ingame/auto_skills.lua').read_text(encoding='utf-8')
                         + '\nworker=create_auto_skills(env); env.adjust_points=worker.adjust_points')
        factory = self.lua.execute((SRC / 'ingame/target_actions.lua').read_text(encoding='utf-8') + '\nreturn create_target_actions')
        self.g = self.lua.globals()
        self.api = factory(self.g.env)

    def card(self, index=1):
        return self.g.component('CcoCampaignUnit', self.g.contexts[index])

    def test_all_regular_and_elite_units_change_but_lord_and_hero_do_not(self):
        self.api.rank(9);self.g.flush()
        self.assertEqual([self.g.contexts[i].ExperienceLevel for i in range(1,5)],[9,9,1,1])
        self.api.rank(3);self.g.flush()
        self.assertEqual([self.g.contexts[i].ExperienceLevel for i in range(1,5)],[3,3,1,1])
        self.assertIn('2',self.api.summary())

    def test_missing_wounded_garrison_and_detached_character_rejected(self):
        for flag in ['no_selection','wounded','garrison','no_force']:
            self.g[flag]=True
            with self.assertRaises(Exception):self.api.rank(9)
            self.g[flag]=False
        self.assertEqual(self.g.contexts[1].ExperienceLevel,1)

    def test_rank_rejection_bad_values_and_partial_failure(self):
        for rank in (-1,10,1.5):
            with self.assertRaises(Exception):self.api.rank(rank)
        self.g.reject_unit=2
        self.api.rank(9);self.g.flush()
        self.assertIn('1/2',self.g.notices[1])
        self.assertEqual(self.g.contexts[2].ExperienceLevel,1)

    def test_callback_checks_original_army_after_selection_changes(self):
        self.api.rank(8)
        self.g.no_selection=True
        self.g.flush()
        self.assertIn('2',self.g.notices[1])
        self.assertEqual(self.g.contexts[3].ExperienceLevel,1)

    def settle(self):
        for _ in range(100):
            if not self.g.queue[1]:
                return
            self.g.flush()
        self.fail('target_actions callbacks did not finish')

    def test_skill_points_increase_and_decrease_preserve_learned_levels(self):
        self.api.skill_points(5); self.settle()
        self.assertEqual(self.g.spendable_points(), 5)
        self.assertEqual([self.g.skills[i].Level for i in range(1, 6)], [0, 0, 0, 0, 1])
        self.assertIn('设为 5 点', list(self.g.notices.values())[-1])
        self.assertEqual(self.g.journal_name, 'wh3pt_skills.log')
        self.assertIn('skill_points: character 101: 0 -> target 5 via skill1', list(self.g.journal.values()))

        # Decreasing when raw_points exceeds spendable cap drains across ticks down to exact target.
        self.g.raw_points = 20
        self.assertEqual(self.g.spendable_points(), 7)
        self.api.skill_points(2); self.settle()
        self.assertEqual(self.g.spendable_points(), 2)
        self.assertEqual(self.g.raw_points, 2)
        self.assertEqual([self.g.skills[i].Level for i in range(1, 6)], [0, 0, 0, 0, 1])

        # Roaming hero (no military force) is valid for skill point modification.
        self.g.no_force = True
        self.api.skill_points(0); self.settle()
        self.assertEqual(self.g.spendable_points(), 0)

    def test_skill_points_decrease_with_deferred_engine_queue_never_overshoots(self):
        # In the real WH3 campaign engine, cm:add_skill and cm:remove_skill_point execute
        # asynchronously between ticks rather than mutating SkillPointsAvailable inline.
        self.lua.execute('''
            pending_cmds = {}; add_skill_calls = 0
            local sync_add = cm.add_skill
            local sync_remove = cm.remove_skill_point
            local sync_details = cm.character_details_add_skill_point
            function cm:add_skill(c, key, ir, ip)
                add_skill_calls = add_skill_calls + 1
                pending_cmds[#pending_cmds + 1] = function()
                    if raw_points > 0 then sync_add(cm, c, key, ir, ip) end
                end
            end
            function cm:remove_skill_point(lookup, key, refund)
                pending_cmds[#pending_cmds + 1] = function()
                    for _, s in ipairs(skills) do
                        if s.Key == key and s.Level > 0 then sync_remove(cm, lookup, key, refund); break end
                    end
                end
            end
            function cm:character_details_add_skill_point(details, key)
                pending_cmds[#pending_cmds + 1] = function() sync_details(cm, details, key) end
            end
            function flush()
                local cmds = pending_cmds; pending_cmds = {}
                for _, fn in ipairs(cmds) do fn() end
                local q = queue; queue = {}
                for _, fn in ipairs(q) do fn() end
            end
        ''')
        self.g.raw_points = 5
        self.api.skill_points(2)
        self.assertEqual(self.g.add_skill_calls, 1)  # only one paid level until the result is read
        self.assertEqual(len(self.g.pending_cmds), 1)
        self.settle()
        self.assertEqual(self.g.add_skill_calls, 3)
        self.assertEqual(self.g.raw_points, 2)
        self.assertEqual(self.g.spendable_points(), 2)
        self.assertIn('设为 2 点', list(self.g.notices.values())[-1])

        # Deferred excess pool (raw_points=20, spendable=7 -> target=2) takes exactly 18 paid steps.
        self.g.raw_points = 20
        self.g.add_skill_calls = 0
        self.api.skill_points(2)
        self.settle()
        self.assertEqual(self.g.add_skill_calls, 18)
        self.assertEqual(self.g.raw_points, 2)
        self.assertEqual(self.g.spendable_points(), 2)

    def test_skill_points_decrease_fallbacks_when_no_active_unmaxed_skill(self):
        # Fallback to multi-level inactive skill when active skills are maxed/absent.
        self.g.skills[1].Status = 'locked_by_skill'
        self.g.skills[2].Status = 'inactive'
        self.g.raw_points = 4
        self.api.skill_points(1); self.settle()
        self.assertEqual(self.g.spendable_points(), 1)
        self.assertEqual(self.g.skills[2].Level, 0)

    def test_displayed_excess_points_can_be_reduced_above_new_tree_capacity(self):
        self.lua.execute('raw_points=12; function spendable_points() return raw_points end')
        self.api.skill_points(9)
        self.settle()
        self.assertEqual(self.g.raw_points, 9)

    def test_skill_points_rejects_invalid_targets_and_reports_failed_readback(self):
        for bad in (-1, 100, 1.5, 8):  # 8 exceeds spendable cap of 7
            with self.assertRaises(Exception): self.api.skill_points(bad)
        for flag in ('no_selection', 'wounded', 'garrison', 'uncommitted', 'unreadable'):
            self.g[flag] = True
            with self.assertRaises(Exception): self.api.skill_points(3)
            self.g[flag] = False
        self.g.is_player_char = False
        with self.assertRaises(Exception): self.api.skill_points(3)
        self.g.is_player_char = True
        self.g.reject_skill_points = True
        self.api.skill_points(4); self.settle()
        self.assertIn('回读不一致', list(self.g.notices.values())[-1])

    def test_rejected_manual_increase_and_decrease_never_remove_a_learned_level(self):
        self.lua.execute("""
            raw_points=1; skills[2].Level=1; skills[3].Level=3
            calls=0
            function cm:character_details_add_skill_point() end
            function cm:add_skill() end
            function cm:remove_skill_point() calls=calls+1 end
        """)
        for target in (2, 0):
            self.api.skill_points(target)
            self.settle()
            self.assertEqual(self.g.calls, 0)
            self.assertEqual((self.g.skills[2].Level, self.g.raw_points), (1, 1))
            self.assertIn('回读不一致', list(self.g.notices.values())[-1])

    def test_manual_adjustment_cannot_overlap_and_never_uses_choice_as_fallback(self):
        self.api.skill_points(3)
        with self.assertRaisesRegex(Exception, '核对'):
            self.api.skill_points(1)
        self.settle()
        self.assertEqual(self.g.raw_points, 3)
        self.g.skills[2].Status = self.g.skills[3].Status = 'locked_by_skill'
        with self.assertRaisesRegex(Exception, '普通技能'):
            self.api.skill_points(0)
        self.assertEqual((self.g.skills[1].Level, self.g.raw_points), (0, 3))


if __name__ == '__main__':
    unittest.main()
