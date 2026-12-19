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
            hud,roster,calls={}, {}, {}
            common={get_context_value=function(kind,id,q)
                assert(kind=='CcoBattleRoot' and id=='')
                local prop=assert(q:match('^PlayerArmyContext%.(.+)$'))
                if prop=='ArmyAbilitiesList.Size' then return #roster end
                local n=prop:match('ArmyAbilitiesList%.At%((%d+)%)%.RecordKey')
                if n then return roster[tonumber(n)+1] end
                return hud[prop]
            end}
            function player_army:has_currency(k) return self[k]~=nil end
            function player_army:currency_amount(k) return self[k] end
            function player_army:use_special_ability(k,p)
                assert(self.player and self==player_army)
                calls[#calls+1]={k,p and p.name or 'self'}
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

    def start(self, owner='player', enabled=True, fixed=False):
        self.g.svr.wh3pt_magic_owner=owner
        self.g.svr.wh3pt_magic_pending=True
        self.g.svr.wh3pt_quick_enabled=enabled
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
        self.assertEqual({r['army_special_ability'] for r in rows[ar.ARMY]}, {v.key for v in casts})
        self.assertEqual({r['force_ability'] for r in rows[ar.BONUS]}, {v.key for v in casts})
        self.assertEqual({(r['effect'], r['bonus_value_id']) for r in rows[ar.BONUS]},
                         {(ar.QUICK_ENABLE, 'enable')})
        for row in rows[ar.UNIT]:
            self.assertTrue(row['is_hidden_in_ui'])
            self.assertTrue(row['requires_effect_enabling'])
        self.assertEqual({r['unit_ability'] for r in rows[ar.GRANT]}, {p.key for p in self.data.passives.values()})
        self.assertEqual({r['deactivate_flag'] for r in rows[ar.FLAGS]}, {'morale_is_broken_or_lower'})
        for row in rows[ar.SPECIAL]:
            self.assertFalse(row['behaviour'])
            self.assertEqual(row['initial_recharge'],86400 if row['passive'] else 0)
            if row['target_friends'] and not row['target_enemies']:
                self.assertTrue(row['only_affect_owned_units'])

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
        self.assertEqual(self.g.calls[1][2],'self')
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
            self.g.roster[i]=d.base
        self.g.player_army.army_ability_bar_fill=900
        self.g.player_army.ryze_ability_bar_fill=0
        self.tick()
        self.assertTrue(self.button().disabled)
        self.g.player_army.ryze_ability_bar_fill=90
        self.tick()
        self.assertTrue(self.button('page').visible)
        self.g.click('page')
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
