"""Run the packaged battle runtime with a simulated local army and HUD."""
import unittest
from collections import Counter

from tests import default_ingame, default_ingame_files, requires_game, test_battle
from tests.pack_sources import source_files
from build_ingame import build_ingame
from ingame_preview import unpack
from database import decode, fields_of
from pack_io import read_pack
from trainer_core import GAME
from pathlib import Path
import army_refresh as ar


@requires_game
class QuickTests(test_battle.BattleCase):
    @classmethod
    def setUpClass(cls):
        _, report = default_ingame()
        cls.files = default_ingame_files()
        cls.sources = source_files(cls.files, report)

    def setUp(self):
        super().setUp()
        script = self.files[r'script\battle\mod\wh3pt_battle.lua'].decode()
        self.module = self.lua.execute(script)
        self.api = self.module.new(self.g.bm)
        line = next(l for l in script.splitlines() if l.startswith('local QUICK_DATA = '))
        self.data = self.lua.execute(line + ';return QUICK_DATA')
        self.lua.execute("""
            focus={name='camera'}
            function bm:camera() return {target=function() return focus end} end
            function bm:get_player_army() return player_army end
            hud,roster,ryze_roster,calls,context_queries={}, {}, {}, {}, {}
            common={get_context_value=function(kind,id,q)
                assert(kind=='CcoBattleRoot' and id=='')
                local prop=assert(q:match('^PlayerArmyContext%.(.+)$'))
                context_queries[#context_queries+1]=prop
                if prop:match('^ArmyAbilitiesList') then
                    local flag,field=prop:match('^ArmyAbilitiesList%((%a+)%)%.(.+)$')
                    -- The live game returned nil for the old no-argument expression.
                    if flag~='true' and flag~='false' then return nil end
                    local list=roster
                    if flag=='true' then list=ryze_roster end
                    if not list then return nil end
                    if field=='Size' then return #list end
                    local n=field:match('^At%((%d+)%)%.RecordKey$')
                    if n then return list[tonumber(n)+1] end
                    return nil
                end
                return hud[prop]
            end}
            function player_army:has_currency(k) return self[k]~=nil end
            function player_army:currency_amount(k) return self[k] end
            function player_army:use_special_ability(k,p)
                assert(self.player and self==player_army)
                assert(p and p.name,'9.0.6 requires a position even for army-wide casts')
                calls[#calls+1]={k,p.name}
            end
            for _,u in ipairs({ordinary,own,enemy,ally}) do
                function u:is_routing() return false end
                function u:is_shattered() return false end
                function u:is_visible_to_alliance() return not self.hidden end
                function u:is_valid_target() return true end
                function u:position()
                    return {name=tostring(self.id),distance_xz=function() return self.dist or 3 end}
                end
            end
            function click(n)
                core:trigger_event('ComponentLClickUp',{string='wh3pt_battle_quick_'..n})
            end
        """)

    def start(self, owner='player', enabled=True, fixed=False, prepared=False):
        self.g.svr.wh3pt_magic_owner=owner
        self.g.svr.wh3pt_revive_level='0'
        self.g.svr.wh3pt_magic_pending=True
        self.g.svr.wh3pt_quick_enabled=enabled
        self.g.svr.wh3pt_quick_prepared=prepared
        self.g.svr.wh3pt_quick_fixed=fixed
        self.api.start()
        self.api.ui()

    def button(self, n=1):
        return self.g.widgets['wh3pt_battle_quick_'+str(n)]

    def test_package_isolated_from_native_grants_and_sources(self):
        casts=list(self.data.casts.values())
        self.assertEqual(Counter(v.kind for v in casts),
                         dict(waaagh=14, ryze=15, god=12, prisoner=3, mark=2, ushabti=1))
        self.assertEqual(len(self.data.passives),7)
        rows={}
        for path,b in self.sources.items():
            if not path.endswith(r'\wh3pt_quick'):
                continue
            tab=path.split('\\')[1]
            ver,rows[tab]=decode(tab,b)
            fields=[f['name'] for f in fields_of(tab,ver) if f.get('is_key')]
            def keys(items):
                return {tuple(r[k] for k in fields) for r in items}
            self.assertEqual(len(keys(rows[tab])),len(rows[tab]))
            for blob in read_pack(Path(GAME)/'data/db.pack', lambda k:k.split('\\')[1]==tab).values():
                self.assertFalse(keys(decode(tab,blob)[1]) & keys(rows[tab]))
        self.assertFalse({ar.COST,ar.ROC,ar.FACTIONS,ar.SCALE} & rows.keys())
        ordinary=list(self.data.ordinary.values())
        self.assertIn('wh2_main_army_abilities_the_menace_below',{v.native for v in ordinary})
        self.assertIn('wh3_dlc25_army_abilities_pandemicium',{v.native for v in ordinary})
        self.assertEqual(len(ordinary),120)
        self.assertNotIn('wh3_dlc25_army_abilities_gyrocopter_bomb',{v.native for v in ordinary})
        self.assertEqual({r['army_special_ability'] for r in rows[ar.ARMY]}, {v.key for v in casts+ordinary})
        self.assertEqual({(r['force_ability'],r['effect'],r['bonus_value_id']) for r in rows[ar.BONUS]},
                         {(v.key, ar.QUICK_ENABLE, 'enable') for v in casts} |
                         {(v.key, ar.REPEAT_ENABLE, 'enable') for v in ordinary})
        self.assertFalse(any(r['enables_siege_assault'] for r in rows[ar.ARMY]))
        self.assertFalse({d.native for d in ordinary} & {d.native for d in casts})
        for d in ordinary:
            self.assertNotIn('_qb',d.native)
            self.assertFalse(d.native.endswith('_ai'))
        self.assertFalse({'wh2_dlc16_army_abilities_roused_to_wrath_3',
                          'wh3_dlc23_army_abilities_blood_and_fireborn'} & {d.native for d in ordinary})
        for row in rows[ar.UNIT]:
            self.assertTrue(row['is_hidden_in_ui'])
            self.assertTrue(row['requires_effect_enabling'])
        self.assertEqual({r['unit_ability'] for r in rows[ar.GRANT]}, {p.key for p in self.data.passives.values()})
        self.assertEqual({r['deactivate_flag'] for r in rows[ar.FLAGS]}, {'morale_is_broken_or_lower'})
        special_by_key={row['key']:row for row in rows[ar.SPECIAL]}
        for row in rows[ar.SPECIAL]:
            self.assertFalse(row['behaviour'])
            self.assertEqual(row['initial_recharge'],86400 if row['passive'] else 0)
            self.assertEqual(row['additional_melee_cp'],0)
            self.assertEqual(row['additional_missile_cp'],0)
            if not row['passive']:
                self.assertIsNone(row['ai_usage'])
                self.assertEqual((row['num_uses'],row['recharge_time']),(-1,0))
            if row['target_friends'] and not row['target_enemies']:
                self.assertTrue(row['only_affect_owned_units'])
        for d in casts+ordinary:
            if d.target=='own':
                row=special_by_key[d.key]
                for field in ('bombardment','vortex','activated_projectile','spawned_unit'):
                    self.assertFalse(row[field],f'{d.native} has {field}={row[field]}')

    def test_mod_preload_cross_pack_targets_and_live_ownership(self):
        import tempfile
        from unittest.mock import patch
        import elite_preload as ep
        import mod_army
        from tests.test_elite_preload import setup
        from database import encode
        from pack_io import write_pack, read_pack_bytes
        from shop_addon import decode_loc
        names=['test_shield','test_barrage','test_cost','test_upgrade','test_scripted_skill']
        with tempfile.TemporaryDirectory() as folder, patch.object(ep,'game_version',return_value='9.0.6'):
            game=Path(folder)/'game'
            setup(game)
            army=[dict(army_special_ability=k,unit_special_ability=k,unique_id=i,enables_siege_assault=True)
                  for i,k in enumerate(names)]
            units=[dict(key=k,source_type='army',is_unit_upgrade=k=='test_upgrade') for k in names]
            skills=[dict(key=k,unique_id=6600000+i,num_uses=2,recharge_time=30,target_ground=k=='test_barrage',
                         behaviour='missile_mirror' if k=='test_shield' else None,
                         spawned_unit='bad' if k=='test_upgrade' else None) for i,k in enumerate(names)]
            (game/'data/units.pack').write_bytes(write_pack({
                'db/'+ar.ARMY+'/a':encode(ar.ARMY,2,army),'db/'+ar.UNIT+'/a':encode(ar.UNIT,17,units)}))
            (game/'data/support.pack').write_bytes(write_pack({
                'db/'+ar.SPECIAL+'/a':encode(ar.SPECIAL,74,skills),
                'db/'+ar.COST+'/a':encode(ar.COST,0,[dict(item_type='test_cost',currency_type='special',cost_value=5)])}))
            p=ep.generate(game,Path(folder),modules=ep.Modules(False,False,False,True))
            self.assertEqual({r['id'] for r in p.army},set(names[:2]))
            path=game/'data'/ep.NAME
            path.write_bytes(p.payload)
            self.assertEqual(ep.inspect_pack(path)['army'],2)
            files=read_pack_bytes(p.payload)
            def rows(t):
                return decode(t,files['db\\'+t+'\\'+mod_army.PREFIX])[1]
            self.assertTrue(all(not r['enables_siege_assault'] and r['unique_id']>=6600005 for r in rows(ar.ARMY)))
            self.assertEqual({r['behaviour'] for r in rows(ar.SPECIAL)}, {None, 'missile_mirror'})
            self.assertEqual({r['force_ability'] for r in rows(ar.BONUS) if r['effect']==ar.CD},set(names[:2]))
            labels={k:v for k,v,_ in decode_loc(files[mod_army.LOC])}
            self.g.labels=self.lua.table_from(labels)
            self.lua.execute('function common.get_localised_string(k) return labels[k] end')
            self.start(enabled=False,prepared=True)
            self.api.action('army_refresh')
            for i,r in enumerate(p.army,1):
                self.g.roster[1]=r['id']
                self.tick()
                self.g.roster[1]=r['copy']
                self.g.click(1)
                self.assertEqual(len(self.g.calls),i-1)
                self.g.roster[1]=r['id']
                self.g.battle_clock=i*1000
                self.tick()
                self.g.click(1)
                self.assertEqual(list(self.g.calls[i].values()),[r['copy'],'1' if r['target']=='own' else 'camera'])
            files.pop(mod_army.LOC)
            with self.assertRaises((ValueError,KeyError)):
                mod_army.validate(files,2)

    def test_battle_switch_live_roster_repeat_and_shutdown(self):
        self.start(enabled=False,prepared=True)
        switch=self.g.widgets.wh3pt_battle_army_refresh
        self.assertEqual(switch.text,'军队技能刷新：关')
        native='wh2_main_army_abilities_the_menace_below'
        self.g.roster[1]=native
        self.tick()
        self.assertFalse(self.button().visible)
        self.assertFalse(any('ArmyAbilitiesList' in q for q in self.g.context_queries.values()))
        toggle="core:trigger_event('ComponentLClickUp',{string='wh3pt_battle_army_refresh'})"
        self.lua.execute(toggle)
        self.assertEqual(switch.text,'军队技能刷新：开')
        self.tick()
        self.assertTrue(self.button().visible)
        self.g.click(1)
        self.assertEqual(list(self.g.calls[1].values()),['wh3pt_repeat_'+native,'camera'])
        self.g.battle_clock=1000
        self.g.click(1)
        self.assertEqual(len(self.g.calls),2)
        self.g.battle_clock=2000
        self.g.roster[1]='wh3pt_repeat_'+native
        self.g.click(1)
        self.assertFalse(self.button().visible)
        self.g.roster[1]=native
        self.tick()
        self.lua.execute(toggle)
        self.assertFalse(self.button().visible)
        self.g.click(1)
        self.tick()
        self.assertEqual(len(self.g.calls),2)
        self.lua.execute(toggle)
        self.tick()
        self.assertTrue(self.button().visible)
        self.g.phases.VictoryCountdown()
        self.assertFalse(self.button().visible)
        self.assertTrue(switch.disabled)
        self.lua.execute(toggle)
        self.g.click(1)
        self.assertEqual(len(self.g.calls),2)
        self.assertFalse(self.g.svr.wh3pt_quick_enabled)

    def test_each_ordinary_action_resolves_a_live_target_and_requires_ownership(self):
        self.start(enabled=False,prepared=True)
        self.api.action('army_refresh')
        targets={'own':'1','friend':'1','enemy':'4','ground':'camera'}
        for i,d in enumerate(self.data.ordinary.values(),1):
            with self.subTest(skill=d.native):
                self.g.battle_clock=i*1000
                self.g.roster[1]=d.base
                self.tick()
                self.g.click(1)
                self.assertEqual(len(self.g.calls),i)
                self.assertEqual(list(self.g.calls[i].values()),[d.key,targets[d.target]])
                self.g.roster[1]=d.key
                self.tick()
                self.assertFalse(self.button().visible)

    def test_all_army_wide_casts_supply_own_position_without_camera(self):
        self.start(enabled=False,prepared=True)
        self.api.action('army_refresh')
        self.g.own.deployed=False
        self.lua.execute("function bm:camera() error('must not need camera') end")
        self.g.hud.CurrentWaaaghThreshold=100
        skills=[d for d in self.data.casts.values() if d.target=='own']
        self.assertEqual(Counter(d.kind for d in skills),dict(waaagh=14,mark=2))
        for i,d in enumerate(skills,1):
            with self.subTest(skill=d.native):
                self.g.roster[1]=d.native
                self.g.hud.CurrentWaaaghPoints=0
                self.g.player_army.army_ability_bar_fill=0
                self.tick()
                self.g.hud.CurrentWaaaghPoints=10
                self.g.player_army.army_ability_bar_fill=30
                self.g.battle_clock=1000*i
                self.tick()
                self.g.click(1)
                self.assertEqual(len(self.g.calls),i)
                self.assertEqual(list(self.g.calls[i].values()),[d.key,'2'])

    def test_no_position_or_rejection_preserves_charge_toggle_does_not_refill(self):
        self.start(enabled=False,prepared=True)
        self.api.action('army_refresh')
        self.g.roster[1]='wh2_dlc15_army_abilities_waaagh'
        self.g.hud.CurrentWaaaghThreshold=100
        self.g.hud.CurrentWaaaghPoints=10
        self.g.own.men=0
        self.g.ordinary.deployed=False
        self.tick()
        self.g.click(1)
        self.assertEqual(len(self.g.calls),0)
        self.g.ordinary.deployed=True
        self.lua.execute('cast=player_army.use_special_ability; function player_army:use_special_ability() return false end')
        self.g.battle_clock=1000
        self.g.click(1)
        self.lua.execute('player_army.use_special_ability=cast')
        self.g.battle_clock=2000
        self.g.click(1)
        self.assertEqual(len(self.g.calls),1)
        self.api.action('army_refresh')
        self.api.action('army_refresh')
        self.tick()
        self.assertTrue(self.button().disabled)

    def test_standby_requires_owner_and_never_assumes_reduced_cost(self):
        self.start(owner='other',enabled=False,prepared=True)
        self.assertIsNone(self.g.widgets.wh3pt_battle_army_refresh)
        self.api=self.module.new(self.g.bm)
        self.start(enabled=False,prepared=True,fixed=True)
        self.api.action('army_refresh')
        self.g.roster[1]='wh3_main_army_abilities_curse_of_the_slug'
        self.g.player_army.army_ability_bar_fill=10
        self.tick()
        self.g.click(1)
        self.assertEqual(self.g.calls[1][2],'4')

    def test_waaagh_live_gate_spend_and_lifecycle(self):
        self.start()
        self.g.roster[1]='wh2_dlc15_army_abilities_grimgors_big_waaagh'
        self.g.hud.CurrentWaaaghThreshold=250
        self.g.hud.CurrentWaaaghPoints=24
        self.tick()
        self.assertTrue(self.button().disabled)
        self.g.hud.CurrentWaaaghPoints=25
        self.tick()
        self.assertFalse(self.button().disabled)
        self.g.click(1)
        self.assertEqual(self.g.calls[1][1],'wh3pt_quick_'+self.g.roster[1])
        self.assertEqual(self.g.calls[1][2],'1')
        self.assertTrue(self.button().disabled)
        self.g.battle_clock=1500
        self.tick()
        self.g.click(1)
        self.assertEqual(len(self.g.calls),1)
        self.g.hud.CurrentWaaaghPoints=50
        self.tick()
        self.g.roster[1]=None
        self.g.click(1)
        self.assertEqual(len(self.g.calls),1)
        self.g.phases.Complete()
        self.assertFalse(self.button().visible)

    def test_ryze_observes_current_grants_secondary_pool_and_paging(self):
        self.start()
        choices=[d for d in self.data.casts.values() if d.kind=='ryze'][:5]
        for i,d in enumerate(choices,1):
            self.g.ryze_roster[i]=d.base
        self.g.player_army.army_ability_bar_fill=900
        self.g.player_army.ryze_ability_bar_fill=0
        self.tick()
        self.assertTrue(self.button().disabled)
        self.g.player_army.ryze_ability_bar_fill=90
        self.tick()
        self.assertTrue(self.button('page').visible)
        self.assertEqual(self.button('page').text,'1/2›')
        self.g.click('page')
        self.assertEqual(self.button('page').text,'2/2›')
        self.g.click(1)
        self.assertIn(self.g.calls[1][1],{d.key for d in choices})
        self.assertEqual(self.g.calls[1][2],'camera')
        self.assertEqual(self.g.player_army.ryze_ability_bar_fill,90)

    def test_chaos_roll_and_visible_target(self):
        self.start()
        self.g.hud.HasReignOfChaos=True
        for god in ('nurgle','tzeentch','khorne','slaanesh'):
            self.g.hud[f'GodWeighting("{god}")']=1 if god=='nurgle' else 0
        self.g.player_army.army_ability_bar_fill=10
        self.tick()
        self.assertIn('蛞蝓',self.button().text)
        self.assertFalse(self.button(2).visible)
        self.g.enemy.hidden=True
        self.g.click(1)
        self.assertEqual(len(self.g.calls),0)
        self.g.enemy.hidden=False
        self.g.click(1)
        self.assertEqual(self.g.calls[1][2],'4')
        self.assertFalse(self.button().visible)

    def test_early_passives_only_once_on_eligible_player_units(self):
        self.start()
        d=next(p for p in self.data.passives.values() if p.race=='def')
        self.g.hud.HasMurderousProwess=True
        self.g.hud.MurderousProwessScore=9
        self.g.hud.MurderousProwessThresh=100
        for u in (self.g.own,self.g.ally,self.g.enemy):
            u.abilities=self.lua.table_from([d.native,d.key])
        self.g.ordinary.abilities=self.lua.table_from([d.key])
        self.tick()
        self.assertIsNone(self.g.own.cooldowns)
        self.g.hud.MurderousProwessScore=10
        self.tick()
        self.tick()
        self.assertEqual(self.g.own.cooldowns[d.key],0)
        self.assertEqual(len(self.g.player_army.controllers[1].resets),1)
        for u in (self.g.ordinary,self.g.ally,self.g.enemy):
            self.assertIsNone(u.cooldowns)

    def test_souls_progress_and_single_ushabti(self):
        self.start()
        self.g.hud.HasRealmOfSouls=True
        abilities=[]
        for p in self.data.passives.values():
            if p.race=='tmb':
                abilities.extend([p.native,p.key])
        self.g.own.abilities=self.lua.table_from(abilities)
        for i,v in enumerate([150,300,500],1):
            self.g.hud[f'RealmOfSoulsThreshold({i})']=v
        self.g.roster[1]='wh2_dlc09_army_abilities_realm_of_souls_ushabti'
        for i,v in enumerate([15,30,50],1):
            self.g.player_army.army_ability_bar_fill=v
            self.tick()
            self.assertEqual(len(self.g.player_army.controllers[1].resets),i)
        self.g.click(1)
        self.assertEqual(len(self.g.calls),1)
        self.g.player_army.army_ability_bar_fill=100
        self.tick()
        self.assertFalse(self.button().visible)

    def test_disabled_wrong_owner_and_fixed_bar(self):
        for owner, enabled in [('player',False),('other',True)]:
            self.api=self.module.new(self.g.bm)
            self.start(owner,enabled)
            self.assertIsNone(self.button())
        self.api=self.module.new(self.g.bm)
        self.start(fixed=True)
        self.g.roster[1]='wh3_main_army_abilities_fecundity'
        self.g.player_army.army_ability_bar_fill=25
        self.tick()
        self.assertFalse(self.button().visible)
        self.g.roster[1]='wh3_dlc29_army_abilities_mark_plague_spawned'
        self.tick()
        self.assertTrue(self.button().visible)
        self.g.player_army.player=False
        self.g.click(1)
        self.assertEqual(len(self.g.calls),0)

    def test_nurgle_fixed_bar_uses_the_normal_ability_pool(self):
        owner='wh3_dlc25_nur_tamurkhan'
        self.g.player_army.faction=owner
        self.start(owner=owner, fixed=True)
        self.g.roster[1]='wh3_main_army_abilities_curse_of_the_slug'
        self.g.player_army.army_ability_bar_fill=10
        self.tick()
        queries=list(self.g.context_queries.values())
        self.assertIn('ArmyAbilitiesList(false).Size',queries)
        self.assertNotIn('ArmyAbilitiesList.Size',queries)

    def test_missing_invalid_or_stale_data_never_grants_a_cast(self):
        self.start()
        self.g.roster[1]='wh2_dlc15_army_abilities_waaagh'
        self.g.hud.CurrentWaaaghThreshold=100
        for v in (None,-5,float('nan'),float('inf'),1e10,'100'):
            self.g.hud.CurrentWaaaghPoints=v
            self.tick()
            self.assertFalse(self.button().visible)
        self.g.hud.CurrentWaaaghPoints=10
        self.tick()
        self.assertFalse(self.button().disabled)
        self.g.hud.CurrentWaaaghPoints=0
        self.g.click(1)
        self.assertEqual(len(self.g.calls),0)
        self.g.hud.CurrentWaaaghPoints=10
        self.tick()
        self.g.replay=True
        self.g.click(1)
        self.g.replay=False
        self.g.player_army.faction='foreign'
        self.g.click(1)
        self.assertEqual(len(self.g.calls),0)

    def test_daemon_no_weights_never_grants_all_twelve(self):
        self.g.player_army.faction='wh3_main_dae_daemon_prince'
        self.start(owner=self.g.player_army.faction)
        self.g.player_army.army_ability_bar_fill=100
        self.g.roster=self.lua.table_from([d.base for d in self.data.casts.values() if d.kind=='god'])
        self.tick()
        self.assertFalse(self.button().visible)
        self.assertFalse(self.button('page').visible)

    def test_native_spend_subtracts_1x_not_10x(self):
        self.start()
        self.g.roster[1]='wh2_dlc15_army_abilities_grimgors_big_waaagh'
        self.g.hud.CurrentWaaaghThreshold=250
        self.g.hud.CurrentWaaaghPoints=25
        self.tick()  # credit = 250
        self.assertFalse(self.button().disabled)
        self.g.hud.CurrentWaaaghPoints=5   # native spend of 20 -> credit = 250 - 20 = 230
        self.tick()
        self.assertTrue(self.button().disabled)
        self.g.hud.CurrentWaaaghPoints=6   # +1 -> +10 credit = 240 (< 250)
        self.tick()
        self.assertTrue(self.button().disabled)
        self.g.hud.CurrentWaaaghPoints=7   # +1 -> +10 credit = 250 (ready)
        self.tick()
        self.assertFalse(self.button().disabled)

    def test_ai_general_native_controlled_units_remain_eligible_for_target_and_pulse(self):
        self.start(enabled=False,prepared=True)
        self.api.action('army_refresh')
        self.lua.execute("""
            local base_alliance = bm.get_player_alliance
            function bm:get_player_alliance()
                local a = base_alliance(self)
                a.is_attacker = function() return true end
                return a
            end
        """)
        self.api.general.begin()
        self.lua.execute("""
            function own:is_player_controlled() return false end
            function ordinary:is_player_controlled() return false end
        """)
        self.g.roster[1]='wh2_dlc15_army_abilities_waaagh'
        self.g.hud.CurrentWaaaghThreshold=100
        self.g.hud.CurrentWaaaghPoints=10
        self.tick()
        self.g.click(1)
        self.assertEqual(list(self.g.calls[1].values()),['wh3pt_quick_wh2_dlc15_army_abilities_waaagh','1'])

        self.g.battle_clock=1000
        self.g.roster[1]='wh3_main_army_abilities_gluttony'
        self.tick()
        self.g.click(1)
        self.assertEqual(list(self.g.calls[2].values()),['wh3pt_repeat_wh3_main_army_abilities_gluttony','1'])

        d=next(p for p in self.data.passives.values() if p.race=='def')
        for u in (self.g.own,self.g.ally,self.g.enemy):
            u.abilities=self.lua.table_from([d.native,d.key])
        self.g.hud.HasMurderousProwess=True
        self.g.hud.MurderousProwessThresh=100
        self.g.hud.MurderousProwessScore=10
        self.g.battle_clock=2000
        self.tick()
        self.assertEqual(self.g.own.cooldowns[d.key],0)
        self.assertIsNone(self.g.ally.cooldowns)
        self.assertIsNone(self.g.enemy.cooldowns)
