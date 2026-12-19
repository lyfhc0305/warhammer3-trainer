from pathlib import Path
import re
import unittest
from lupa.lua51 import LuaRuntime

from pack_io import read_pack
from trainer_core import GAME
from tests import requires_game, SRC

# The context system is modelled expression by expression: anything the script asks
# that this table does not know is an error, so a misspelt path cannot pass as "false".
HARNESS = r'''
player='player'; players_turn=true; saved={}; queue={}; messages={}; notices={}; logs={}
listeners={}; commands={}; pending={}; settlements={}; order={}; caps={}; queued_on={}; journal={}
treasury=1000; resources=100; renders=0; last_error=false; reject_commands=false; broken_read=false
function out(s) logs[#logs+1]=s end
ModLog=out
local function list(items)
    return {num_items=function() return #items end, item_at=function(_,i) return items[i+1] end}
end
function slot(target,extra)
    local s={CanUpgrade=true,IsActive=true,IsPlayerFaction=true,IsRegionSlot=true,IsEmpty=false,
        IsBuildingNew=false,IsUpgrading=false,IsConverting=false,IsRepairing=false,IsDismantling=false,
        CanRepair=false,CanConvert=false,lifecycle=false,target=target,built=tostring(target)..'_old',
        cost=100,resource_cost=0,browser=true,buildable=true,points=true,
        episodic=false,by_level=false,by_tech=false}
    s.upgrades={{key=target,ever=true}}
    for k,v in pairs(extra or {}) do s[k]=v end
    return s
end
-- The script side of a slot: the building standing in it, read when asked.
local function script_slot(s)
    return {s=s, is_null_interface=function() return false end, has_building=function() return true end,
        building=function() return {name=function() return s.script_built or s.built end} end}
end
function place(cqi,slots,extra)
    local p={owned=true,siege=false,abandoning=false,slots=slots,script={}}
    for k,v in pairs(extra or {}) do p[k]=v end
    for i,index in ipairs(p.script_order or {}) do p.script[i]=script_slot(slots[index]) end
    if not p.script_order then for i,s in ipairs(slots) do p.script[i]=script_slot(s) end end
    settlements[cqi]=p; order[#order+1]=cqi
end
local function read_level(s,option,fn,path)
    if fn=='Key' then return option.key end
    assert(option.key==s.target,'asked about a branch: '..option.key)
    local a='('..path..')'
    local values={IsLockedByAnyTech=s.by_tech,
        ['IsActiveForBuildingBrowser'..a]=s.browser,['CanBuildInCurrentSlot'..a]=s.buildable,
        ['HasEnoughDevelopmentPoints(this)']=s.points,['CanAfford(this)']=treasury>=s.cost,
        ['CreateCost(this)']=s.cost,
        ['CanAffordResourceCostForSlot'..a]=resources>=s.resource_cost,
        ['IsEpisodicRestricted'..a]=s.episodic,['IsLockedByLevel'..a]=s.by_level,
        ['DoesBuildingExceedCap'..a]=s.cap~=nil and caps[s.cap]==true}
    local value=values[fn]
    assert(value~=nil,'unknown level function: '..fn)
    return value
end
common={}
function common.get_context_value(kind,cqi,e)
    assert(kind=='CcoCampaignSettlement')
    if broken_read then error('context unavailable') end
    local p=assert(settlements[cqi],'unknown settlement')
    if e=='IsPlayerOwned' then return p.owned end
    if e=='IsUnderSiege' then return p.siege end
    if e=='IsAbandoning' then return p.abandoning end
    if e=='BuildingSlotList.Size' then return #p.slots end
    local ever_slot,ever_k,ever_arg=e:match('^BuildingCanEverBeBuilt%(BuildingSlotList%.At%((%d+)%)%.BuildingContext%.BuildingLevelRecordContext%.UpgradesList%.At%((%d+)%), BuildingSlotList%.At%((%d+)%)%)$')
    if ever_slot then
        assert(ever_slot==ever_arg,'level and slot disagree: '..e)
        return assert(p.slots[tonumber(ever_slot)+1].upgrades[tonumber(ever_k)+1],'upgrade out of range: '..e).ever
    end
    local wrapped=e:match('^IsContextValid%(BuildingSlotList%.At%((%d+)%)%.LifecycleStateContext%)$')
    if wrapped then return p.slots[tonumber(wrapped)+1].lifecycle end
    local index,rest=e:match('^BuildingSlotList%.At%((%d+)%)%.(.+)$')
    assert(index,'unknown expression: '..e)
    local s=assert(p.slots[tonumber(index)+1],'slot out of range: '..e)
    if rest=='BuildingContext.BuildingLevelRecordContext.UpgradesList.Size' then return #s.upgrades end
    local k,fn=rest:match('^BuildingContext%.BuildingLevelRecordContext%.UpgradesList%.At%((%d+)%)%.(.+)$')
    if k then return read_level(s,assert(s.upgrades[tonumber(k)+1]),fn,'BuildingSlotList.At('..index..')') end
    if rest=='PossibleUpgradeList(true).FirstContext.Key' then return s.first or s.target end
    if rest=='BuildingContext.BuildingLevelRecordContext.Key' then return s.built end
    if rest=='LifecycleStateContext == false' then
        if s.lifecycle_compare_unreadable then return nil end
        return not s.lifecycle
    end
    local value=s[rest]
    assert(type(value)=='boolean','unknown slot function: '..rest)
    return value
end
-- The outpost-only context command must never come back.
function common.call_context_command(kind,cqi,e) error('context command used: '..e) end
f={name=function() return player end,treasury=function() return treasury end}
function f:region_list()
    local items={}
    for _,cqi in ipairs(order) do
        items[#items+1]={cqi=function() return cqi end, slot_list=function() return list(settlements[cqi].script) end}
    end
    return list(items)
end
cm={}
function cm:add_building_to_settlement_queue(slot,key)
    assert(key==slot.s.target,'queued '..key..' on the slot of '..slot.s.target)
    commands[#commands+1]=key; queued_on[#queued_on+1]=slot.building():name()
    if not reject_commands then pending[#pending+1]=slot.s end
end
function cm:get_saved_value(k) return saved[k] end
function cm:set_saved_value(k,v) assert(v~=nil); saved[k]=v end
function cm:clear_saved_value(k) saved[k]=nil end
function cm:is_local_players_turn(force) assert(force==true); return players_turn end
core={}
function core:remove_listener(k) listeners[k]=nil end
function core:add_listener(k,event,cond,fn,persistent)
    assert(event=='FactionTurnStart' and (cond==true or type(cond)=='function') and persistent==true)
    listeners[k]={cond=cond,fn=fn}
end
function turn_start(name)
    local ctx={faction=function() return {name=function() return name end} end}
    local l=listeners.wh3pt_auto_upgrade_turn
    if l and (l.cond==true or l.cond(ctx)) then l.fn(ctx) end
end
env={faction=function() return f end,
    setting=function(id,field) return 'wh3pt_'..player..'_'..id..'_'..field end,
    message=function(s,e) messages[#messages+1]=s; last_error=e==true end,
    callback=function(fn) queue[#queue+1]=fn end,
    guard=function(fn) local ok,err=pcall(fn); if not ok then notices[#notices+1]=tostring(err) end; return ok end,
    render=function() renders=renders+1 end,
    journal=function(name,limit) journal_name=name; return function(text) journal[#journal+1]=text end end}
-- The game applies a command between ticks: it is paid for and starts only then.
function flush()
    local due=pending; pending={}
    for _,s in ipairs(due) do
        treasury=treasury-s.cost; resources=resources-s.resource_cost
        s.IsUpgrading=true
        if s.cap then caps[s.cap]=true end
    end
    local q=queue; queue={}
    for _,fn in ipairs(q) do fn() end
end
'''


class AutoUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(HARNESS)
        factory = self.lua.execute((SRC / 'ingame/auto_upgrade.lua').read_text(encoding='utf-8') + '\nreturn create_auto_upgrade')
        self.g = self.lua.globals()
        self.api = factory(self.g.env)

    def settle(self):
        for _ in range(100):
            if not self.g.queue[1] and not self.g.pending[1]:
                return
            self.g.flush()
        self.fail('auto upgrade run did not finish')

    def place(self, code):
        self.lua.execute(code)

    def commands(self):
        return list(self.g.commands.values())

    def messages(self):
        return list(self.g.messages.values())

    def enable(self):
        self.api.toggle(True)
        self.g.messages = self.lua.table()

    def run_check(self):
        self.enable()
        self.api.check()
        self.settle()

    def test_single_option_upgrades_when_affordable(self):
        self.place("place(1,{slot('farm_2',{cost=300})})")
        self.run_check()
        self.assertEqual(self.commands(), ['farm_2'])
        self.assertEqual(self.g.treasury, 700)
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 1 项，花费 300 金')
        self.assertEqual(self.g.renders, 1)
        self.assertEqual(list(self.g.notices.values()), [])

    def test_town_permission_is_rechecked_before_each_queued_order(self):
        self.place("""allow=true
            env.permits=function(key) return allow or key=='normal' end
            place(1,{slot('first',{cost=10}),slot('town_upgrade',{cost=10}),slot('normal',{cost=10})})""")
        self.enable()
        self.api.check()
        self.g.allow = False
        self.settle()
        self.assertEqual(self.commands(), ['first', 'normal'])

    def test_every_slot_of_every_settlement_is_visited(self):
        self.place("place(1,{slot('a_2',{cost=10}),slot('b_2',{cost=10})}); place(2,{slot('c_2',{cost=10})})")
        self.run_check()
        self.assertEqual(self.commands(), ['a_2', 'b_2', 'c_2'])

    def test_slots_that_are_not_a_finished_building_with_one_upgrade_are_left_alone(self):
        for case in ["{CanUpgrade=false}", "{IsPlayerFaction=false}",
                     "{IsEmpty=true}", "{IsBuildingNew=true}", "{IsUpgrading=true}", "{IsConverting=true}",
                     "{IsRepairing=true}", "{IsDismantling=true}", "{CanRepair=true}",
                     "{lifecycle=true}", "{lifecycle=true,lifecycle_compare_unreadable=true}",
                     "{upgrades={}}", "{first='a_conversion'}",
                     "{upgrades={{key='farm_2',ever=true},{key='mill_2',ever=true}}}",
                     "{upgrades={{key='farm_2',ever=false}}}",
                     "{browser=false}", "{buildable=false}", "{points=false}", "{episodic=true}",
                     "{by_level=true}", "{by_tech=true}", "{cost=1001}", "{resource_cost=101}"]:
            with self.subTest(case):
                self.place("settlements={}; order={}; place(1,{slot('farm_2'," + case + ")})")
                self.run_check()
                self.assertEqual(self.commands(), [])
                self.assertEqual(self.g.treasury, 1000)

    def test_checks_the_native_arrow_does_not_make_do_not_block(self):
        # 2.18.0 found no slot at all in a real campaign: these are not part of the arrow.
        self.place("place(1,{slot('farm_2',{IsActive=false,IsRegionSlot=false,CanConvert=true})})")
        self.run_check()
        self.assertEqual(self.commands(), ['farm_2'])

    def test_either_way_of_reading_the_lifecycle_will_do(self):
        self.place("place(1,{slot('farm_2',{lifecycle_compare_unreadable=true})})")
        self.run_check()
        self.assertEqual(self.commands(), ['farm_2'])

    def test_slots_left_alone_are_counted_and_a_few_are_shown_in_full(self):
        self.place("place(1,{slot('a_2',{CanUpgrade=false}),slot('b_2',{IsEmpty=true}),slot('c_2',{lifecycle=true}),"
                   "slot('d_2',{upgrades={}}),slot('e_2',{CanUpgrade=false}),slot('f_2',{CanUpgrade=false})})")
        self.run_check()
        lines = list(self.g.journal.values())
        self.assertIn('slots left alone: CanUpgrade=3 IsEmpty=1 LifecycleStateContext=1 options=1', lines)
        shown = [line for line in lines if line.startswith('slot 1 ')]
        self.assertEqual(len(shown), 3)
        self.assertTrue(shown[0].startswith('slot 1 BuildingSlotList.At(0): CanUpgrade=false IsActive=true '))
        self.assertIn('CanConvert=false', shown[0])
        self.assertIn('BuildingContext.BuildingLevelRecordContext.Key=a_2_old', shown[0])
        self.assertTrue(shown[1].startswith('slot 1 BuildingSlotList.At(2): '))
        self.assertTrue(lines[-1].startswith('run: 1 of 1 settlements open, 1 slots free, 0 single upgrades;'))

    def test_a_probe_path_the_game_cannot_follow_is_shown_as_nil(self):
        # The game answers a broken path with no value at all; 2.18.1 stopped every run on it.
        self.lua.execute("local read=common.get_context_value; common.get_context_value=function(k,c,e)"
                         " if e:find('LevelRecordContext.Key',1,true) then return end; return read(k,c,e) end")
        self.place("place(1,{slot('a_2',{CanUpgrade=false}),slot('b_2')})")
        self.run_check()
        lines = list(self.g.journal.values())
        self.assertIn('BuildingContext.BuildingLevelRecordContext.Key=nil', [l for l in lines if l.startswith('slot 1 ')][0])
        self.assertTrue(lines[-1].startswith('run: 1 of 1 settlements open'))

    def test_branch_this_settlement_can_never_build_does_not_count(self):
        self.place("place(1,{slot('farm_2',{upgrades={{key='farm_2_a',ever=false},{key='farm_2',ever=true}}})})")
        self.run_check()
        self.assertEqual(self.commands(), ['farm_2'])

    def test_unavailable_settlements_are_skipped(self):
        for case in ["{owned=false}", "{siege=true}", "{abandoning=true}"]:
            with self.subTest(case):
                self.place("settlements={}; order={}; place(1,{slot('farm_2')}," + case + ")")
                self.run_check()
                self.assertEqual(self.commands(), [])

    def test_each_upgrade_is_judged_against_what_the_last_one_spent(self):
        self.place("place(1,{slot('a_2',{cost=700}),slot('b_2',{cost=700}),slot('c_2',{cost=200})})")
        self.run_check()
        self.assertEqual(self.commands(), ['a_2', 'c_2'])
        self.assertEqual(self.g.treasury, 100)
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 2 项，花费 900 金；1 项暂不满足条件')

    def test_pooled_resource_cost_is_spent_between_upgrades(self):
        self.place("place(1,{slot('a_2',{resource_cost=80}),slot('b_2',{resource_cost=80})})")
        self.run_check()
        self.assertEqual(self.commands(), ['a_2'])
        self.assertEqual(self.g.resources, 20)

    def test_building_cap_filled_by_the_previous_upgrade_stops_the_next(self):
        self.place("place(1,{slot('a_2',{cap='temple'}),slot('b_2',{cap='temple'})})")
        self.run_check()
        self.assertEqual(self.commands(), ['a_2'])

    def test_finished_instantly_counts_as_started(self):
        self.place("place(1,{slot('a_2',{built='a_2_x'})})")
        self.g.reject_commands = True
        self.enable()
        self.api.check()
        self.g.settlements[1].slots[1].built = 'a_2'
        self.settle()
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 1 项')
        self.assertFalse(self.g.last_error)

    def test_command_without_effect_is_reported_and_the_next_still_runs(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.g.reject_commands = True
        self.run_check()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 0 项；2 项未生效，详见 wh3pt_upgrade.log')
        self.assertTrue(self.g.last_error)
        self.assertIn('a_2', list(self.g.logs.values())[0])

    def test_the_queue_gets_the_slot_holding_the_building(self):
        self.place("place(1,{slot('a_2',{built='a_1'}),slot('b_2',{built='b_1'})},{script_order={2,1}})")
        self.run_check()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])
        self.assertEqual(list(self.g.queued_on.values()), ['a_1', 'b_1'])
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 2 项，花费 200 金')

    def test_no_script_slot_with_that_building_is_a_visible_failure(self):
        self.place("place(1,{slot('a_2',{built='a_1',script_built='mill_1'}),slot('b_2',{built='b_1'})})")
        self.run_check()
        self.assertEqual(self.commands(), ['b_2'])
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 1 项，花费 100 金；1 项未生效，详见 wh3pt_upgrade.log')
        self.assertTrue(self.g.last_error)

    def test_a_queue_that_throws_counts_as_failed_and_the_next_still_runs(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.lua.execute("local queue_one=cm.add_building_to_settlement_queue; function cm:add_building_to_settlement_queue(slot,key)"
                         " if key=='a_2' then error('refused') end; return queue_one(self,slot,key) end")
        self.run_check()
        self.assertEqual(self.commands(), ['b_2'])
        self.assertTrue(any('queue refused a_2' in line for line in self.g.journal.values()))

    def test_every_run_and_every_wait_is_written_down(self):
        self.place("place(1,{slot('a_2',{cost=300}),slot('b_2',{cost=5000})}); place(2,{slot('c_2')},{owned=false})")
        self.run_check()
        lines = list(self.g.journal.values())
        self.assertEqual(self.g.journal_name, 'wh3pt_upgrade.log')
        self.assertIn('waits: b_2 in 1 BuildingSlotList.At(1), CanAfford(this)', lines)
        self.assertIn('started: a_2 in 1 BuildingSlotList.At(0)', lines)
        self.assertEqual(lines[-1], 'run: 1 of 2 settlements open, 2 slots free, 2 single upgrades; '
                                    'started 1, waiting 1, failed 0, spent 300')

    def test_slow_command_is_given_time_before_it_counts_as_failed(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.g.reject_commands = True
        self.enable()
        self.api.check()
        for _ in range(3):
            self.g.flush()
        self.assertEqual(self.commands(), ['a_2'])
        self.g.settlements[1].slots[1].IsUpgrading = True
        self.g.reject_commands = False
        self.settle()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])
        self.assertEqual(self.messages()[-1], '建筑自动升级：已开始 2 项，花费 100 金')

    def test_turn_start_only_acts_for_the_player_while_enabled(self):
        self.place("place(1,{slot('a_2')})")
        self.g.turn_start('player')
        self.settle()
        self.assertEqual(self.commands(), [])
        self.enable()
        self.g.turn_start('someone_else')
        self.settle()
        self.assertEqual(self.commands(), [])
        self.g.turn_start('player')
        self.assertEqual(self.commands(), [])
        self.settle()
        self.assertEqual(self.commands(), ['a_2'])

    def test_quiet_turn_says_nothing_and_a_click_always_answers(self):
        self.enable()
        self.g.turn_start('player')
        self.settle()
        self.assertEqual(self.messages(), [])
        self.api.toggle(False)
        self.api.toggle()
        self.assertEqual(self.messages()[-1], '建筑自动升级已开：当前没有符合条件的建筑')
        self.place("place(1,{slot('a_2',{cost=5000})})")
        self.api.toggle(False)
        self.api.toggle()
        self.settle()
        self.assertEqual(self.messages()[-1], '建筑自动升级已开：1 项暂不满足条件')

    def test_click_runs_now_but_an_undo_only_restores_the_switch(self):
        self.place("place(1,{slot('a_2')})")
        self.api.toggle(True)
        self.assertTrue(self.api.enabled())
        self.settle()
        self.assertEqual(self.commands(), [])
        self.api.toggle(False)
        self.api.toggle()
        self.settle()
        self.assertEqual(self.commands(), ['a_2'])

    def test_nothing_is_issued_outside_the_players_turn(self):
        self.place("place(1,{slot('a_2')})")
        self.g.players_turn = False
        self.api.toggle()
        self.settle()
        self.assertEqual(self.commands(), [])
        self.assertTrue(self.api.enabled())

    def test_switching_off_stops_the_remaining_slots(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.enable()
        self.api.check()
        self.api.toggle(False)
        self.settle()
        self.assertEqual(self.commands(), ['a_2'])

    def test_second_check_waits_for_the_run_in_progress(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.enable()
        self.api.check()
        self.api.check()
        self.settle()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])

    def test_switch_is_saved_per_player_and_reset_drops_a_run(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.enable()
        self.assertTrue(self.g.saved['wh3pt_player_auto_upgrade_enabled'])
        self.api.check()
        self.g.player = 'other'
        self.api.reset()
        self.assertFalse(self.api.enabled())
        self.settle()
        self.assertEqual(self.commands(), ['a_2'])
        self.g.player = 'player'
        self.api.reset()
        self.assertTrue(self.api.enabled())
        self.api.check()
        self.settle()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])

    def test_failed_read_is_reported_and_does_not_block_the_next_turn(self):
        self.place("place(1,{slot('a_2'),slot('b_2')})")
        self.enable()
        self.api.check()
        self.g.broken_read = True
        self.settle()
        self.assertIn('context unavailable', list(self.g.notices.values())[0])
        self.g.broken_read = False
        self.api.check()
        self.settle()
        self.assertEqual(self.commands(), ['a_2', 'b_2'])

    def test_unreadable_slot_count_is_an_error_not_an_empty_settlement(self):
        self.place("place(1,{slot('a_2')})")
        self.enable()
        self.lua.execute("local read=common.get_context_value; common.get_context_value=function(k,c,e) if e=='BuildingSlotList.Size' then return nil end; return read(k,c,e) end")
        with self.assertRaisesRegex(Exception, '建筑格子读取失败'):
            self.api.check()

    def test_reserve_gold_floor_is_respected_across_sequential_upgrades_and_saved_per_player(self):
        self.place("place(1,{slot('a_2',{cost=400}),slot('b_2',{cost=400}),slot('c_2',{cost=100}),slot('d_free',{cost=0})})")
        for bad in (-1, 1.5, 10000001, '500'):
            with self.assertRaises(Exception):
                self.api.set_reserve(bad)
        self.api.set_reserve(500)
        self.assertEqual(self.api.reserve(), 500)
        self.assertEqual(self.g.saved['wh3pt_player_auto_upgrade_reserve'], 500)
        # Treasury=1000, reserve=500: a_2 (400 -> 600) fits; b_2 (400 -> 200 < 500) waits;
        # c_2 (100 -> 500 >= 500) fits; d_free (cost=0) still runs even at the floor!
        self.run_check()
        self.assertEqual(self.commands(), ['a_2', 'c_2', 'd_free'])
        self.assertEqual(self.g.treasury, 500)
        self.assertTrue(any('ReserveGold' in line for line in self.g.journal.values()))

        # Lowering the reserve while enabled immediately runs waiting upgrades on the player's turn.
        self.api.set_reserve(100)
        self.settle()
        self.assertEqual(self.commands(), ['a_2', 'c_2', 'd_free', 'b_2'])
        self.assertEqual(self.g.treasury, 100)

        # Saved per player and restored on reset.
        self.g.player = 'other'
        self.api.reset()
        self.assertEqual(self.api.reserve(), 0)
        self.g.player = 'player'
        self.api.reset()
        self.assertEqual(self.api.reserve(), 100)

    @requires_game
    def test_every_context_function_exists_in_the_installed_game(self):
        source = (SRC / 'ingame/auto_upgrade.lua').read_text(encoding='utf-8')
        code = '\n'.join(line for line in source.splitlines() if not line.strip().startswith('--'))
        used = set(re.findall(r'\b(?:Is|Can|Has|Does|Possible|Building|UpgradeTo|Upgrades|Create)[A-Z]\w+', code)) - {'IsContextValid'}
        self.assertGreater(len(used), 20)
        metadata = read_pack(Path(GAME) / 'data/ui.pack', lambda n: n == 'ui\\metadata.json')['ui\\metadata.json']
        known = set(re.findall(r'"name"\s*:\s*"(\w+)"', metadata.decode('utf-8')))
        self.assertEqual(sorted(used - known), [])


if __name__ == '__main__':
    unittest.main()
