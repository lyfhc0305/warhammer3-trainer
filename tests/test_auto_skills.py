import unittest
from lupa.lua51 import LuaRuntime

from tests import SRC

# The character context is modelled expression by expression: anything the script asks
# that this table does not know is an error, so a misspelt path cannot pass as "false".
HARNESS = r'''
player='player'; players_turn=true; saved={}; queue={}; messages={}; notices={}; logs={}
listeners={}; chars={}; order={}; pending={}; added={}; refuse={}; journal={}
renders=0; last_error=false; no_context=false
function out(s) logs[#logs+1]=s end
ModLog=out
local function list(items)
    return {num_items=function() return #items end, item_at=function(_,i) return items[i+1] end}
end
function skill(key,x,y,extra)
    local s={key=key,x=x,y=y,level=0,levels=1,status='active',background=false,upgrade_locked=false}
    for k,v in pairs(extra or {}) do s[k]=v end
    return s
end
function hero(cqi,points,skills,extra)
    local c={cqi=cqi,points=points,skills=skills,subtype='wh_main_emp_lord',faction=player,uncommitted=false,valid=true}
    for k,v in pairs(extra or {}) do c[k]=v end
    chars[cqi]=c; order[#order+1]=cqi
    return c
end
function interface(c)
    return {cqi=function() return c.cqi end, character_subtype_key=function() return c.subtype end,
        is_null_interface=function() return not c.valid end,
        rank=function() return c.rank end, character_details=function() return c end,
        has_military_force=function() return false end,
        faction=function() return {name=function() return c.faction end} end}
end
common={}
function common.get_context_value(kind,cqi,e)
    assert(kind=='CcoCampaignCharacter')
    if no_context then error('context unavailable') end
    local c=assert(chars[cqi],'unknown character')
    if e=='SkillPointsAvailable' then return c.points end
    if e=='HasUncommitedSkills' then return c.uncommitted end
    if e=='SkillList.Size' then return #c.skills end
    local index,fn=e:match('^SkillList%.At%((%d+)%)%.([%a%.]+)$')
    assert(index,'unknown expression: '..e)
    local s=assert(c.skills[tonumber(index)+1],'skill out of range: '..e)
    if fn=='NextLevelContext.IsLocked' then
        if s.level>=s.levels or s.next_unread then return nil end
        return s.upgrade_locked==true
    end
    local values={Status=s.status,Key=s.key,Level=s.level,TotalLevels=s.levels,
        IsBackgroundSkill=s.background,Indent=s.x,Tier=s.y}
    local value=values[fn]
    assert(value~=nil,'unknown skill function: '..fn)
    return value
end
f={name=function() return player end}
function f:character_list()
    local items={}
    for _,cqi in ipairs(order) do items[#items+1]=interface(chars[cqi]) end
    return list(items)
end
cm={}
function cm:get_saved_value(k) return saved[k] end
function cm:set_saved_value(k,v) saved[k]=v end
function cm:is_local_players_turn(force) assert(force==true); return players_turn end
function cm:get_character_by_cqi(cqi) local c=chars[cqi]; return c and interface(c) or nil end
function cm:add_skill(ch,key,ignore_requirements,ignore_points)
    if ignore_points==true then
        assert(ignore_requirements==true)
        return self:character_details_add_skill_point(ch:character_details(),key)
    end
    assert(ignore_requirements==true and ignore_points==false,'auto allocation must pay; the tree was checked by the script')
    added[#added+1]=key
    pending[#pending+1]={cqi=ch:cqi(),key=key}
end
core={}
function core:remove_listener(k) listeners[k]=nil end
function core:add_listener(k,event,cond,fn,persistent)
    assert((cond==true or type(cond)=='function') and persistent==true); listeners[k]={event=event,cond=cond,fn=fn}
end
function fire(event,ctx) for _,l in pairs(listeners) do if l.event==event and (l.cond==true or l.cond(ctx)) then l.fn(ctx) end end end
function rank_up(cqi,gained)
    if not gained then chars[cqi].rank=(chars[cqi].rank or 1)+1; gained=1 end
    fire('CharacterRankUp',{character=function() return interface(chars[cqi]) end,ranks_gained=function() return gained end})
end
function cm:character_details_add_skill_point(c,key)
    for _,s in ipairs(c.skills) do
        if s.key==key then
            assert(s.level<s.levels and not s.background and key~='mount_griffon')
            s.level=s.level+1; return
        end
    end
    error('missing skill')
end
function cm:remove_skill_point(lookup,key,refund)
    local c=chars[tonumber(lookup:match('character_cqi:(%d+)'))]
    for _,s in ipairs(c.skills) do
        if s.key==key then
            assert(s.level>0)
            s.level=s.level-1; if refund then c.points=c.points+1 end; return
        end
    end
    error('missing skill')
end
function turn_start(name) fire('FactionTurnStart',{faction=function() return {name=function() return name end} end}) end
env={faction=function() return f end,
    setting=function(id,field) return 'wh3pt_'..player..'_'..id..'_'..field end,
    message=function(s,e) messages[#messages+1]=s; last_error=e==true end,
    callback=function(fn) queue[#queue+1]=fn end,
    guard=function(fn) local ok,err=pcall(fn); if not ok then notices[#notices+1]=tostring(err) end; return ok end,
    render=function() renders=renders+1 end,
    journal=function(name,limit) journal_name=name; return function(text) journal[#journal+1]=text end end,
    data={complete=true, exclusive={wh_main_emp_lord={mount_griffon=true}}, useless={hinder=true}}}
-- The game applies add_skill between ticks, and only what the skill tree would allow.
function flush()
    local due=pending; pending={}
    for _,p in ipairs(due) do
        local c=chars[p.cqi]
        for _,s in ipairs(c.skills) do
            if s.key==p.key and not refuse[p.key] and c.points>0 and s.status=='active'
                and s.level<s.levels and not s.upgrade_locked then
                s.level=s.level+1; c.points=c.points-1
                for _,child in ipairs(s.unlocks or {}) do
                    for _,t in ipairs(c.skills) do if t.key==child then t.status='active' end end
                end
            end
        end
    end
    local q=queue; queue={}
    for _,fn in ipairs(q) do fn() end
end
'''


class AutoSkillTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(HARNESS)
        factory = self.lua.execute((SRC / 'ingame/auto_skills.lua').read_text(encoding='utf-8') + '\nreturn create_auto_skills')
        self.g = self.lua.globals()
        self.api = factory(self.g.env)

    def test_points_per_rank_player_multiple_levels_duplicates_and_reset(self):
        self.lua.execute('''
            hero(1,2,{skill('mount_griffon'),skill('safe',0,0,{levels=30})},{rank=5})
            hero(2,1,{skill('safe')},{rank=3,faction='other'})
        ''')
        self.assertEqual(self.api.per_rank(),1)
        self.api.set_per_rank(3)
        self.api.reset()
        self.g.rank_up(1,2)
        self.g.rank_up(1,2)
        self.g.rank_up(2,1)
        self.settle()
        self.assertEqual(self.g.chars[1].points,6)
        self.assertEqual(self.g.chars[1].skills[2].level,0)
        self.assertEqual(self.g.chars[2].points,1)
        self.api.set_per_rank(10)
        self.lua.execute('chars[1].rank=6; chars[1].points=7; rank_up(1,1)')
        self.settle()
        self.assertEqual(self.g.chars[1].points,16)
        self.api.set_per_rank(1)
        self.lua.execute('chars[1].rank=7; chars[1].points=17; rank_up(1,1)')
        self.settle()
        self.assertEqual(self.g.chars[1].points,17)

    def test_bonus_with_auto_allocation_and_ownership_change(self):
        self.api.toggle(True)
        self.api.set_per_rank(3)
        self.lua.execute('''
            hero(1,1,{skill('safe',0,0,{levels=4})},{rank=2})
            hero(2,1,{skill('safe',0,0)},{rank=2})
            rank_up(1,1);rank_up(2,1);chars[2].faction='other'
        ''')
        self.settle()
        self.assertEqual(self.g.chars[1].skills[1].level,3)
        self.assertEqual(self.g.chars[1].points,0)
        self.assertEqual(self.g.chars[2].points,1)

    def test_max_tree_removes_native_points_even_at_one_and_preserves_skills(self):
        for rate in (1,10):
            self.api.set_per_rank(rate)
            self.lua.execute(f'''hero({rate},3,{{skill('safe',0,0,{{level=3,levels=3}}),
                skill('choice',1,0,{{status='locked_by_skill'}}),skill('bg',2,0,{{background=true}})}},{{rank=8}})
                rank_up({rate},2)''')
            self.settle()
            self.assertEqual(self.g.chars[rate].points,0)
            self.assertEqual(self.g.chars[rate].skills[1].level,3)

    def test_full_tree_hidden_points_and_unpaid_recovery(self):
        self.lua.execute('''
            local read=common.get_context_value
            function common.get_context_value(kind,cqi,path)
                if path=='SkillPointsAvailable' then return 0 end
                return read(kind,cqi,path)
            end
            for i=1,3 do
                hero(i,i-1,{skill('safe',0,0,{level=2,levels=2})},{rank=6})
                rank_up(i,2)
            end
        ''')
        self.settle()
        for i in (1,2,3):
            self.assertEqual(self.g.chars[i].points,0)
            self.assertEqual(self.g.chars[i].skills[1].level,2)

    def test_full_tree_transient_lookup_failure_does_not_repeat_removal(self):
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=3,levels=3})},{rank=8})
            refuse.safe=true; removed=0
            local remove=cm.remove_skill_point
            function cm:remove_skill_point(...) removed=removed+1; return remove(self,...) end
            rank_up(1,1); flush(); no_context=true; flush(); no_context=false
        """)
        self.settle()
        self.assertEqual(self.g.removed, 1)
        self.assertEqual(self.g.chars[1].skills[1].level, 3)
        self.assertEqual(self.g.chars[1].points, 1)
        self.assertEqual(self.g.saved.wh3pt_player_skill_recovery_v1, '')
        self.assertFalse(self.api.busy(1))

    def test_pending_restore_survives_reset_and_reordered_tree_without_another_deduction(self):
        self.lua.execute("""
            hero(1,2,{skill('safe',0,0,{level=3,levels=3}),skill('bg',1,0,{background=true})},{rank=8})
            rank_up(1,2); flush(); no_context=true
        """)
        self.settle()
        self.assertTrue(self.api.busy(1))
        self.assertTrue(self.g.last_error)
        self.assertIn('safe', self.g.saved.wh3pt_player_skill_recovery_v1)
        self.assertEqual(self.g.chars[1].skills[1].level, 2)
        self.lua.execute("no_context=false; local s=chars[1].skills; s[1],s[2]=s[2],s[1]")
        self.api.reset()
        self.settle()
        self.assertEqual(self.g.chars[1].skills[2].level, 3)
        self.assertEqual(self.g.chars[1].points, 2)
        self.assertEqual(self.g.saved.wh3pt_player_skill_recovery_v1, '')
        self.assertFalse(self.api.busy(1))
        self.assertEqual(self.added(), [])

    def test_retained_recovery_requires_same_player_subtype_and_confirmed_selection(self):
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=3,levels=3})},{rank=8})
            rank_up(1,1); flush(); chars[1].faction='other'
        """)
        self.settle()
        for change in ["chars[1].faction=player; chars[1].subtype='different'",
                       "chars[1].subtype='wh_main_emp_lord'; chars[1].uncommitted=true"]:
            self.lua.execute(change)
            self.g.turn_start('player')
            self.settle()
            self.assertEqual(self.g.chars[1].skills[1].level, 2)
            self.assertTrue(self.api.busy(1))
        self.g.chars[1].uncommitted = False
        self.g.turn_start('other')
        self.settle()
        self.assertEqual(self.g.chars[1].skills[1].level, 2)
        self.g.turn_start('player')
        self.settle()
        self.assertEqual(self.g.chars[1].skills[1].level, 3)
        self.assertFalse(self.api.busy(1))
        self.assertEqual(self.added(), [])

    def test_missing_exclusion_table_disables_both_automatic_adjustments(self):
        self.lua.execute("""
            env.data={complete=false,exclusive={}}
            hero(1,1,{skill('mount_griffon',0,0,{level=1})},{rank=7})
            hero(2,1,{skill('safe',0,0,{levels=4})},{rank=4})
        """)
        self.api = self.lua.execute((SRC / 'ingame/auto_skills.lua').read_text(encoding='utf-8')
                                    + '\nreturn create_auto_skills')(self.g.env)
        self.api.set_per_rank(4)
        self.lua.execute("rank_up(1,1); rank_up(2,1); fire('CharacterSkillPointAllocated',"
                         "{character=function() return interface(chars[1]) end})")
        self.settle()
        self.assertEqual(self.added(), [])
        self.assertEqual(self.g.chars[1].skills[1].level, 1)
        self.assertEqual(self.g.chars[2].points, 1)
        self.assertIn('技能互斥表', self.messages()[-1])

    def test_saved_tamurkhan_and_kayzk_keep_skills_and_accept_next_rank_once(self):
        self.lua.execute(r"""
            local lord,hero_type='wh3_dlc25_nur_tamurkhan','wh3_dlc25_nur_kayzk_the_befouled'
            local march,training='wh_main_skill_all_lord_campaign_route_marcher','wh2_main_skill_all_hero_assist_army_training'
            saved.wh3pt_player_points_per_rank_value=3
            saved.wh3pt_player_skill_recovery_v1='12|'..lord..'|'..march..'|0|1|1\n1517|'..hero_type..'|'..training..'|0|3|4'
            hero(12,0,{skill(march,0,0,{level=1}),skill('other',0,1,{levels=6})},{rank=6,subtype=lord})
            hero(1517,0,{skill(training,0,0,{level=1,levels=3}),skill('other',0,1,{levels=6})},{rank=7,subtype=hero_type})
            free,refunds,details=0,0,0
            local grant,remove=cm.character_details_add_skill_point,cm.remove_skill_point
            function cm:character_details_add_skill_point(c,key)
                details=details+1
                grant(self,c,key)
                c.points=c.points-1
            end
            function cm:add_skill(ch,key,ignore_requirements,ignore_points)
                assert(ignore_requirements and ignore_points)
                free=free+1
                env.callback(function() grant(self,ch:character_details(),key) end)
            end
            function cm:remove_skill_point(lookup,key,refund)
                assert(refund)
                refunds=refunds+1
                return remove(self,lookup,key,refund)
            end
        """)
        self.api.reset()
        self.settle()
        self.assertEqual(self.g.saved.wh3pt_player_skill_recovery_v1, '')
        for _ in range(3):
            self.g.turn_start('player')
            self.settle()
        self.assertEqual((self.g.free, self.g.refunds, self.g.details), (0, 0, 0))
        self.assertFalse(any('rank bonus:' in s for s in self.g.journal.values()))
        for i in (12, 1517):
            self.assertFalse(self.api.busy(i))
            self.assertEqual(self.g.chars[i].points, 0)
            self.g.chars[i].points = 1
            self.g.rank_up(i)
            self.g.rank_up(i, 1)
        self.settle()
        self.assertEqual((self.g.free, self.g.refunds, self.g.details), (4, 4, 0))
        for i in (12, 1517):
            self.assertEqual([s.level for s in self.g.chars[i].skills.values()], [1, 0])
            self.assertEqual(self.g.chars[i].points, 3)
            self.assertFalse(self.api.busy(i))
        self.assertEqual(self.g.saved.wh3pt_player_skill_recovery_v1, '')

    def test_unexpected_point_change_during_grant_does_not_repeat_or_remove_on_recovery(self):
        self.api.set_per_rank(3)
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{levels=8})},{rank=2})
            local add=cm.add_skill
            function cm:add_skill(ch,...)
                add(self,ch,...)
                chars[1].points=0
            end
            rank_up(1,1)
        """)
        self.settle()
        self.assertTrue(self.api.busy(1))
        self.assertIn('phase added observed level 1 points 0', self.g.journal[1])
        self.g.turn_start('player')
        self.settle()
        self.assertFalse(self.api.busy(1))
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (1, 0))
        self.assertFalse(any('rank bonus:' in s for s in self.g.journal.values()))

    def test_rank_bonus_noop_grant_never_removes_existing_level(self):
        self.api.set_per_rank(5)
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=1,levels=10})},{rank=8})
            attempts,removed=0,0
            function cm:character_details_add_skill_point(c,key) attempts=attempts+1 end
            function cm:remove_skill_point(...) removed=removed+1 end
            rank_up(1,1)
        """)
        self.settle()
        self.assertEqual((self.g.attempts, self.g.removed), (1, 0))
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (1, 1))
        self.assertTrue(self.g.last_error)
        self.assertFalse(any('rank bonus:' in s for s in self.g.journal.values()))

    def test_duplicate_variant_nodes_count_once_and_do_not_carry_temporary_levels(self):
        self.api.set_per_rank(10)
        self.lua.execute("""
            hero(1,1,{skill('shared'),skill('shared'),skill('safe',0,0,{level=1,levels=3})},{rank=8})
            local add=cm.character_details_add_skill_point
            function cm:character_details_add_skill_point(c,key)
                used=key
                return add(self,c,key)
            end
            rank_up(1,1)
        """)
        self.settle()
        self.assertEqual(self.g.used, 'safe')
        self.assertEqual(self.g.chars[1].points, 3)
        self.assertEqual([s.level for s in self.g.chars[1].skills.values()], [0, 0, 1])

    def test_refused_refund_rolls_back_only_temporary_level_and_stops_batch(self):
        self.api.set_per_rank(5)
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=1,levels=10})},{rank=8})
            local remove=cm.remove_skill_point
            removed={}
            function cm:remove_skill_point(lookup,key,refund)
                removed[#removed+1]=refund
                if refund then return false end
                return remove(self,lookup,key,refund)
            end
            rank_up(1,1)
        """)
        self.settle()
        self.assertEqual(list(self.g.removed.values()), [True, False])
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (1, 1))
        self.assertTrue(self.g.last_error)
        self.assertFalse(any('rank bonus:' in s for s in self.g.journal.values()))
        self.assertFalse(self.api.busy(1))

    def test_rank_bonus_logs_only_verified_points_when_refund_does_not_land(self):
        self.api.set_per_rank(5)
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=1,levels=10})},{rank=8})
            local remove=cm.remove_skill_point
            function cm:remove_skill_point(lookup,key,refund)
                remove(self,lookup,key,chars[1].points==1)
                return true
            end
            rank_up(1,1)
        """)
        self.settle()
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (1, 2))
        self.assertTrue(self.g.last_error)
        self.assertEqual([s for s in self.g.journal.values() if 'rank bonus:' in s], ['rank bonus: character 1 +1'])

    def test_double_refusal_stops_and_retries_compensation_only_if_unchanged(self):
        self.api.set_per_rank(5)
        self.lua.execute("""
            original_remove=cm.remove_skill_point
            function cm:remove_skill_point(...) return false end
            for i=1,3 do
                hero(i,1,{skill('safe',0,0,{level=1,levels=10})},{rank=8})
                rank_up(i,1)
            end
        """)
        self.settle()
        self.assertTrue(self.g.last_error)
        self.assertIn('临时技能未能移除', self.messages()[-1])
        self.assertFalse(any('rank bonus:' in s for s in self.g.journal.values()))
        for i in (1, 2, 3):
            self.assertTrue(self.api.busy(i))
            self.assertEqual((self.g.chars[i].skills[1].level, self.g.chars[i].points), (2, 1))
        self.lua.execute("""
            cm.remove_skill_point=original_remove
            chars[2].rank=9
            fire('CharacterSkillPointAllocated',{character=function() return interface(chars[3]) end})
            turn_start('player')
        """)
        self.settle()
        self.assertFalse(self.api.busy(1))
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (1, 1))
        for i in (2, 3):
            self.assertEqual(self.g.chars[i].skills[1].level, 2)
            self.assertTrue(self.api.busy(i))

    def test_no_write_on_failed_recovery_record_and_no_duplicate_on_failed_remove(self):
        self.lua.execute("""
            local save=cm.set_saved_value
            function cm:set_saved_value(k,v)
                if k=='wh3pt_player_skill_recovery_v1' then return false end
                return save(self,k,v)
            end
            hero(1,1,{skill('safe',0,0,{level=2,levels=2})},{rank=4})
            rank_up(1,1)
        """)
        self.settle()
        self.assertIn('无法保存技能保护记录', self.g.notices[1])
        self.g.notices = self.lua.table()
        self.assertFalse(self.api.busy(1))
        self.assertEqual(self.g.chars[1].skills[1].level, 2)
        self.assertEqual(self.added(), [])
        self.lua.execute("""
            function cm:set_saved_value(k,v) saved[k]=v end
            calls=0
            function cm:remove_skill_point(...) calls=calls+1; return false end
            rank_up(1)
        """)
        self.settle()
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(self.added(), [])
        self.assertTrue(self.g.last_error)
        self.assertFalse(self.api.busy(1))

    def test_rank_bonus_awaits_deferred_engine_and_does_not_overlap_with_auto_picks(self):
        self.api.toggle(True)
        self.api.set_per_rank(4)
        self.lua.execute("""
            hero(1,1,{skill('safe',0,0,{level=1,levels=10})},{rank=8})
            local add,remove,paid=cm.character_details_add_skill_point,cm.remove_skill_point,cm.add_skill
            function cm:add_skill(ch,...)
                paid(self,ch,...)
                fire('CharacterSkillPointAllocated',{character=function() return ch end})
            end
            function cm:character_details_add_skill_point(c,key)
                env.callback(function() env.callback(function() add(self,c,key) end) end)
            end
            function cm:remove_skill_point(lookup,key,refund)
                env.callback(function() env.callback(function() remove(self,lookup,key,refund) end) end)
            end
            rank_up(1,1)
        """)
        self.settle()
        self.assertEqual(self.added(), ['safe'] * 4)
        self.assertEqual((self.g.chars[1].skills[1].level, self.g.chars[1].points), (5, 0))
        self.assertIn('rank bonus: character 1 +3', list(self.g.journal.values()))

    def test_no_drain_when_unconfirmed_or_not_owned(self):
        self.lua.execute('''
            hero(1,2,{skill('safe',0,0,{level=1})},{rank=4,uncommitted=true})
            hero(2,2,{skill('safe',0,0,{level=1})},{rank=4,faction='other'})
            rank_up(1,1);rank_up(2,1)
        ''')
        self.settle()
        self.assertEqual(self.added(),[])
        for i in (1,2):
            self.assertEqual(self.g.chars[i].points,2)
            self.assertEqual(self.g.chars[i].skills[1].level,1)

    def test_rank_arriving_at_either_half_of_a_bonus_is_counted_once(self):
        self.api.set_per_rank(5)
        for tick in range(10):
            with self.subTest(tick=tick):
                cqi = tick + 1
                self.lua.execute(f"""
                    hero({cqi},1,{{skill('safe',0,0,{{level=1,levels=15}})}},{{rank=8}})
                    rank_up({cqi},1)
                    for i=1,{tick} do flush() end
                    chars[{cqi}].points=chars[{cqi}].points+1
                    rank_up({cqi}); rank_up({cqi},1)
                """)
                self.settle()
                self.assertFalse(self.api.busy(cqi))
                self.assertEqual((self.g.chars[cqi].points, self.g.chars[cqi].skills[1].level), (10, 1))

    def test_rank_locked_capacity_is_kept_but_hidden_refunds_are_not_claimed(self):
        self.api.set_per_rank(5)
        self.lua.execute("""
            for i=1,2 do
                hero(i,1,{skill('safe'),skill('future',1,0,{levels=3,status='locked_due_to_rank'})},{rank=8})
            end
            local read=common.get_context_value
            function common.get_context_value(kind,cqi,expr)
                if cqi==2 and expr=='SkillPointsAvailable' then
                    return math.min(chars[cqi].points,1-chars[cqi].skills[1].level)
                end
                return read(kind,cqi,expr)
            end
            rank_up(1,1); rank_up(2,1)
        """)
        self.settle()
        self.assertEqual(self.g.chars[1].points, 4)
        self.assertEqual(self.g.chars[2].points, 2)  # stop after one invisible refund
        for i in (1, 2):
            self.assertEqual(self.g.chars[i].skills[1].level, 0)
            self.assertFalse(self.api.busy(i))
        self.assertEqual([s for s in self.g.journal.values() if 'rank bonus:' in s], ['rank bonus: character 1 +3'])

    def test_nearly_full_and_future_unlocks(self):
        self.api.set_per_rank(10)
        self.lua.execute('''
            hero(1,1,{skill('safe',0,0,{level=1,levels=3})},{rank=8})
            hero(2,1,{skill('safe',0,0,{level=1}),skill('future',1,1,{status='locked_due_to_rank'})},{rank=8})
            rank_up(1,1);rank_up(2,1)
        ''')
        self.settle()
        self.assertEqual(self.g.chars[1].points,2)
        self.assertEqual(self.g.chars[2].points,1)
        self.lua.execute('''chars[1].skills[1].level=3; chars[1].points=4
            fire('CharacterSkillPointAllocated',{character=function() return interface(chars[1]) end})''')
        self.settle()
        self.assertEqual(self.g.chars[1].points,0)
        self.assertEqual(self.g.chars[1].skills[1].level,3)

    def tearDown(self):
        self.assertEqual(list(self.g.notices.values()), [])

    def settle(self):
        for _ in range(200):
            if not self.g.queue[1] and not self.g.pending[1]:
                return
            self.g.flush()
        self.fail('auto skill run did not finish')

    def added(self):
        return list(self.g.added.values())

    def messages(self):
        return list(self.g.messages.values())

    def enable(self):
        self.api.toggle(True)
        self.g.messages = self.lua.table()

    def run_check(self):
        self.enable()
        self.api.check()
        self.settle()

    def save_route(self, keys, policy='wait', cqi=1):
        draft = self.api.editor(cqi)
        draft['keys'] = self.lua.table_from(keys)
        draft.policy = policy
        return self.api.save_template(cqi, draft)[0]

    def test_saved_route_shared_by_subtype_and_only_buys_first_rank(self):
        self.lua.execute("""for i=1,3 do hero(i,3,{skill('default',0,0),skill('fav',2,0,{levels=3}),skill('next',1,0)},
            {subtype=i==3 and 'other' or 'lord'}) end""")
        self.assertTrue(self.save_route(['fav','next']))
        self.api.reset()
        self.run_check()
        self.assertEqual(self.added(), ['fav','next','default'] * 2 + ['default','next','fav'])
        self.assertEqual(list(self.api.editor(2)['keys'].values()), ['fav','next'])

    def test_incomplete_tree_never_spends_points_or_reenables_saved_switch(self):
        self.api.toggle(True)
        self.lua.execute("env.data={complete=false,exclusive={},useless={}}; hero(1,2,{skill('mount_griffon',0,0)})")
        self.api = self.lua.execute((SRC / 'ingame/auto_skills.lua').read_text(encoding='utf-8')
                                    + '\nreturn create_auto_skills')(self.g.env)
        self.assertFalse(self.api.enabled())
        self.api.toggle(True)
        self.api.check()
        self.settle()
        self.assertEqual(self.added(), [])
        self.assertIn('技能互斥表', self.api.editor(1)[1])

    def test_wait_reserves_and_resumes_after_unlock(self):
        self.lua.execute("hero(1,2,{skill('fallback',0,0),skill('planned',1,0,{status='locked'})})")
        self.assertTrue(self.save_route(['planned']))
        self.api.toggle()
        self.settle()
        self.assertEqual(self.added(), [])
        self.assertIn('按模板留点', self.messages()[-1])
        self.lua.execute("chars[1].skills[2].status='active'; rank_up(1)")
        self.settle()
        self.assertEqual(self.added(), ['planned','fallback'])

    def test_skip_locked_try_later_priority_then_default(self):
        self.lua.execute("hero(1,2,{skill('fallback',0,0),skill('locked',1,0,{status='locked'}),skill('next',2,0)})")
        self.assertTrue(self.save_route(['locked','next'], 'skip'))
        self.run_check()
        self.assertEqual(self.added(), ['next','fallback'])

    def test_route_validates_choices_clear_and_missing_variant(self):
        self.lua.execute("""hero(1,0,{skill('mine',0,0),skill('bg',1,0,{background=true}),skill('mount_griffon',2,0)})
            hero(2,1,{skill('other_tree',0,0)})""")
        self.assertEqual(list(self.api.editor(1).options.values()), ['mine'])
        for invalid in (['mine','mine'], ['bg'], ['mount_griffon']):
            self.assertFalse(self.save_route(invalid))
        self.assertTrue(self.save_route(['mine']))
        self.run_check()
        self.assertEqual(self.added(), ['other_tree'])
        self.assertTrue(self.save_route([]))
        self.assertEqual(list(self.api.editor(1)['keys'].values()), [])

    def test_spends_every_point_left_to_right_then_top_to_bottom(self):
        self.lua.execute("hero(1,3,{skill('b',1,0),skill('a',0,1),skill('c',0,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['c', 'a', 'b'])
        self.assertEqual(self.g.chars[1].points, 0)
        self.assertEqual(self.messages(), ['自动加点：1 名角色学习了 3 个技能'])
        self.assertEqual(self.g.renders, 1)

    def test_every_character_with_points_is_visited(self):
        self.lua.execute("hero(1,1,{skill('a',0,0)}); hero(2,0,{skill('b',0,0)}); hero(3,1,{skill('c',0,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['a', 'c'])
        self.assertEqual(self.messages(), ['自动加点：2 名角色学习了 2 个技能'])

    def test_choices_between_options_stay_with_the_player(self):
        self.lua.execute("hero(1,2,{skill('mount_griffon',0,0),skill('blade',1,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['blade'])
        self.assertEqual(self.g.chars[1].points, 1)
        self.assertEqual(self.messages(), ['自动加点：1 名角色学习了 1 个技能；1 名角色的剩余点数只能用在多选一或未解锁的技能上，留给你'])
        self.assertTrue(any('1 choices left to the player' in line for line in self.g.logs.values()))

    def test_a_choice_in_one_tree_is_an_ordinary_skill_in_another(self):
        self.lua.execute("hero(1,1,{skill('mount_griffon',0,0)},{subtype='wh_main_emp_wizard'})")
        self.run_check()
        self.assertEqual(self.added(), ['mount_griffon'])

    def test_useless_skills_come_last(self):
        self.lua.execute("hero(1,1,{skill('hinder',0,0),skill('useful',3,3)})")
        self.run_check()
        self.assertEqual(self.added(), ['useful'])

    def test_skills_unlocked_by_a_point_are_considered_next(self):
        self.lua.execute("hero(1,2,{skill('parent',0,0,{unlocks={'child'}}),skill('child',1,0,{status='locked'})})")
        self.run_check()
        self.assertEqual(self.added(), ['parent', 'child'])

    def test_a_skill_with_levels_takes_points_until_full(self):
        self.lua.execute("hero(1,4,{skill('deep',0,0,{levels=3}),skill('next',1,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['deep', 'deep', 'deep', 'next'])

    def test_locked_complete_and_background_skills_are_left_alone(self):
        self.lua.execute("""hero(1,2,{skill('locked',0,0,{status='inactive'}),skill('rank_locked',0,1,{status='locked_due_to_rank'}),
            skill('upgrade_locked',0,2,{level=1,levels=2,upgrade_locked=true}),
            skill('born',0,3,{background=true}),skill('full',0,4,{level=1}),
            skill('mount_griffon',0,5,{level=1})})""")
        self.api.toggle()
        self.settle()
        self.assertEqual(self.added(), [])
        self.assertEqual(self.messages()[-1], '自动加点已开：1 名角色只剩多选一或未解锁的技能，留给你')
        self.assertTrue(any('0 choices left to the player; active=1 complete=2 inactive=1 locked_due_to_rank=1 locked_upgrade_rank=1' in line for line in self.g.logs.values()))

    def test_a_failed_read_is_one_nil_not_no_value(self):
        self.lua.execute("local read=common.get_context_value; common.get_context_value=function(k,c,e)"
                         " if e:find('Indent',1,true) then error('no indent') end; return read(k,c,e) end;"
                         "hero(1,1,{skill('a',0,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['a'])

    def test_a_next_level_that_cannot_be_read_is_not_taken_for_open(self):
        self.lua.execute("hero(1,1,{skill('a',0,0,{next_unread=true})})")
        self.run_check()
        self.assertEqual(self.added(), [])
        self.assertTrue(any('next_level_unread=1' in line for line in self.g.logs.values()))

    def test_a_refused_skill_is_skipped_and_reported(self):
        self.lua.execute("refuse.a=true; hero(1,1,{skill('a',0,0),skill('b',1,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['a', 'b'])
        self.assertEqual(self.messages(), ['自动加点：1 名角色学习了 1 个技能；1 次未生效，详见 wh3pt_skills.log'])
        self.assertTrue(self.g.last_error)
        self.assertTrue(any('not learned: a' in line for line in self.g.logs.values()))

    def test_a_character_whose_picks_keep_failing_is_given_up(self):
        self.lua.execute("refuse.a=true; refuse.b=true; refuse.c=true; refuse.d=true;"
                         "hero(1,1,{skill('a',0,0),skill('b',1,0),skill('c',2,0),skill('d',3,0)})")
        self.run_check()
        self.assertEqual(self.added(), ['a', 'b', 'c'])

    def test_picks_the_player_has_not_confirmed_win(self):
        self.lua.execute("hero(1,1,{skill('a',0,0)},{uncommitted=true})")
        self.run_check()
        self.assertEqual(self.added(), [])

    def test_points_are_only_spent_on_the_players_turn(self):
        self.lua.execute("players_turn=false; hero(1,1,{skill('a',0,0)})")
        self.run_check()
        self.assertEqual(self.added(), [])

    def test_turn_start_and_rank_up_start_a_run(self):
        self.lua.execute("hero(1,1,{skill('a',0,0)}); hero(2,1,{skill('b',0,0)})")
        self.enable()
        self.g.turn_start('someone_else')
        self.settle()
        self.assertEqual(self.added(), [])
        self.g.turn_start('player')
        self.settle()
        self.assertEqual(self.added(), ['a', 'b'])
        self.lua.execute("chars[2].points=1; chars[2].skills[1+1]=skill('c',1,0)")
        self.g.rank_up(2)
        self.g.rank_up(2)
        self.settle()
        self.assertEqual(self.added(), ['a', 'b', 'c'])

    def test_a_character_ranking_up_after_its_visit_gets_a_second_run(self):
        self.lua.execute("hero(1,1,{skill('a',0,0)}); hero(2,1,{skill('b',0,0)})")
        self.enable()
        self.api.check()
        self.g.flush()  # character 1 is done, character 2 is waiting for its point
        self.lua.execute("chars[1].points=1; chars[1].skills[2]=skill('c',1,0)")
        self.api.check()
        self.settle()
        self.assertEqual(self.added(), ['a', 'b', 'c'])

    def test_switching_off_stops_a_run_in_flight(self):
        self.lua.execute("hero(1,3,{skill('a',0,0),skill('b',1,0),skill('c',2,0)})")
        self.enable()
        self.api.check()
        self.api.toggle(False)
        self.settle()
        self.assertEqual(self.added(), ['a'])
        self.assertEqual(self.messages()[-1], '自动加点已关闭；已学的技能保留')

    def test_unreadable_skill_trees_are_reported(self):
        self.lua.execute("no_context=true; hero(1,1,{skill('a',0,0)})")
        self.api.toggle()
        self.settle()
        self.assertEqual(self.messages()[-1], '自动加点已开，但读不到角色的技能树，详见 wh3pt_skills.log')
        self.assertTrue(self.g.last_error)

    def test_every_run_is_written_down(self):
        self.lua.execute("hero(1,1,{skill('a',0,0)}); hero(2,1,{skill('mount_griffon',0,0)})")
        self.run_check()
        lines = list(self.g.journal.values())
        self.assertEqual(self.g.journal_name, 'wh3pt_skills.log')
        self.assertIn('add_skill a for character 1', lines)
        self.assertEqual(lines[-1], 'run: 2 characters; learned 1 for 1, left to the player 1, failed 0, unreadable 0')

    def test_nothing_to_spend_is_said_on_the_click_only(self):
        self.lua.execute("hero(1,0,{skill('a',0,0)})")
        self.api.toggle()
        self.settle()
        self.assertEqual(self.messages()[-1], '自动加点已开：现在没有待分配的技能点')
        self.g.messages = self.lua.table()
        self.api.check()
        self.settle()
        self.assertEqual(self.messages(), [])

    def test_switch_is_saved_and_read_back_on_reset(self):
        self.api.toggle()
        self.assertTrue(self.g.saved['wh3pt_player_auto_skills_enabled'])
        self.api.reset()
        self.assertTrue(self.api.enabled())
        self.api.toggle()
        self.assertFalse(self.g.saved['wh3pt_player_auto_skills_enabled'])
        self.api.reset()
        self.assertFalse(self.api.enabled())

    def test_delayed_engine_commit_and_concurrent_rank_up_are_counted_as_learned(self):
        self.lua.execute('''
            hero(1, 1, {skill('a', 0, 0, {levels=2}), skill('b', 1, 0)})
            local orig_flush = flush
            delay_ticks = 2
            concurrent_bonus = true
            function flush()
                if delay_ticks > 0 and #pending > 0 then
                    delay_ticks = delay_ticks - 1
                    local q = queue; queue = {}
                    for _, fn in ipairs(q) do fn() end
                    return
                end
                if concurrent_bonus and #pending > 0 then
                    concurrent_bonus = false
                    -- Simulate simultaneous rank-up granting +1 point on the same tick add_skill commits:
                    -- SkillPointsAvailable stays 1 (1 + 1 - 1) while skill 'a' Level increments 0 -> 1.
                    chars[1].points = chars[1].points + 1
                end
                orig_flush()
            end
        ''')
        self.run_check()
        self.assertEqual(self.added(), ['a', 'a'])
        self.assertEqual(self.g.chars[1].skills[1].level, 2)
        self.assertEqual(self.g.chars[1].points, 0)
        self.assertFalse(self.g.last_error)
        self.assertEqual(self.messages(), ['自动加点：1 名角色学习了 2 个技能'])


if __name__ == '__main__':
    unittest.main()
