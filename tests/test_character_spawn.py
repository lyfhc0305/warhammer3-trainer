"""Run the campaign reader on PFH5 fixtures and exercise the engine call boundary."""
import tempfile
import unittest
from pathlib import Path

from lupa.lua51 import LuaRuntime

from tests import SRC
from build_ingame import lua
from character_data import SUBTYPES, TREES, UNITS, _layouts
from database import encode
from pack_io import write_pack


class CharacterSpawnTests(unittest.TestCase):
    def setUp(self):
        self.rt = LuaRuntime(unpack_returned_tuples=True)
        self.g = self.rt.globals()
        src = '\n'.join((SRC / 'ingame' / name).read_text('utf8')
                        for name in ('group_frame.lua', 'mod_list.lua', 'group_index.lua', 'character_spawn.lua'))
        self.g.data = self.rt.eval(lua(dict(stock=[], known={'base': True}, castes={'unit_vanilla_lord': 'lord'}, layouts=_layouts())))
        self.api = self.rt.execute(src + """
            local function list(items)
                return {num_items=function() return #items end,item_at=function(_,i) return items[i+1] end}
            end
            own,other={},{}
            local f={name=function() return 'player' end,character_list=function() return list(own) end,
                has_home_region=function() return true end,home_region=function() return {name=function() return 'home' end} end}
            local enemy={character_list=function() return list(other) end}
            local world={faction_list=function() return list({f,enemy}) end}
            created=0
            cm={model=function() return {world=function() return world end} end,
                is_local_players_turn=function() return not blocked end,
                find_valid_spawn_location_for_character_from_settlement=function() return x or 99,88 end,
                create_force_with_general=function() created=created+1 end}
            function cco(kind,key)
                return {Call=function(_,field)
                    if field=='AssociatedUnitOverride.Key' and key~='missing' then
                        return key=='vanilla_ref' and 'unit_vanilla_lord' or 'unit_'..key
                    end
                    if field=='IsOwned' then return key~='unit_locked' and not locked end
                    if field=='Name' then return 'name_'..key end
                    if field=='UnitDetailsContext.IsCharacter' then return false end
                end}
            end
            local q={}
            function flush() while #q>0 do table.remove(q,1)() end end
            return create_character_spawn({data=data,guard=function(fn)
                local ok,msg=pcall(fn); if not ok then failure=msg end; return ok end,
                trace=function() end,refresh=function() end,callback=function(fn) q[#q+1]=fn end,
                faction=function() return f end,character=function() return nil end,
                busy=function() return false end,prebattle=function() return false end,
                message=function(v) status=v end})
        """)

    def test_mod_join_cross_pack_rejects_unloaded_ambiguous_and_truncated(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            keys = ['lord', 'hero', 'missing', 'locked', 'base', 'unknown', 'ambiguous', 'monster', 'vanilla_ref']
            subtypes = [dict(key=k,
                             associated_unit_override='unit_vanilla_lord' if k=='vanilla_ref' else 'unit_'+k,
                             can_gain_xp=True, auto_generate=k=='lord', recruitable=True) for k in keys]
            trees = [dict(key=k, agent_subtype_key=k, agent_key='wizard' if k=='hero' else 'general')
                     for k in keys + ['broken'] if k != 'unknown']
            trees.append(dict(key='alt', agent_subtype_key='ambiguous', agent_key='spy'))
            units = [dict(unit='unit_'+k,
                          caste='hero' if k=='hero' else 'monster' if k=='monster' else 'lord',
                          land_unit='land_'+k)
                     for k in keys if k != 'vanilla_ref']
            broken = encode(SUBTYPES, 3, [dict(subtypes[0], key='broken', associated_unit_override='unit_broken')])
            (path/'characters.pack').write_bytes(write_pack({
                'db/'+SUBTYPES+'/a': encode(SUBTYPES, 3, subtypes),
                'db/'+SUBTYPES+'/b': broken[:-1],
                'db/'+UNITS+'/a': encode(UNITS, 7, units)}, compress=True))
            (path/'skills.pack').write_bytes(write_pack({'db/'+TREES+'/a': encode(TREES, 0, trees)}))
            (path/'used_mods.txt').write_text('mod "characters.pack";mod "skills.pack";', encoding='utf8')
            self.g.folder = path.as_posix()+'/'
            self.rt.execute("""
                local open=io.open
                os.getenv=function() return 'used_mods.txt' end
                io.open=function(name,how) return open(folder..name:gsub('^data/',''),how) end
            """)
            self.api.scan()
            self.g.flush()
            self.assertIsNone(self.g.failure)
            self.assertTrue(self.api.warning)
            self.assertEqual([(r.id, r.agent, r.special) for r in self.api.mods.values()],
                             [('hero', 'wizard', True), ('lord', 'general', False), ('vanilla_ref', 'general', True)])
            self.g.locked = True
            with self.assertRaisesRegex(Exception, '未拥有'):
                self.api.spawn(self.api.mods[2])
            self.assertEqual(self.g.created, 0)

    def test_large_compressed_units_match_plain_and_reject_truncated_frame(self):
        from pack_io import _compressed_entry
        units = [dict(unit='foo_'+str(i), caste='monster', land_unit='land_'+str(i)) for i in range(1300)]
        units.append(dict(unit='unit_lord', caste='lord', land_unit='land_lord'))
        raw = encode(UNITS, 7, units)
        self.assertGreater(len(raw), 131072)
        frame, flag = _compressed_entry('db\\'+UNITS+'\\a', raw)
        self.assertEqual(flag, 1)
        binary = LuaRuntime(encoding=None)
        decompress = binary.execute((SRC/'ingame'/'group_frame.lua').read_bytes()+b'\nreturn decode_group_frame')
        self.assertEqual(decompress(frame, 1048576), raw)
        for b, limit in ((frame, 131072), (frame[:-8], 1048576),
                         ((1048577).to_bytes(4,'little')+frame[4:],1048576)):
            with self.assertRaises(Exception):
                decompress(b, limit)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            self.g.folder=path.as_posix()+'/'
            (path/'used_mods.txt').write_text('mod "large.pack";', encoding='utf8')
            self.rt.execute("""
                local open=io.open
                os.getenv=function() return 'used_mods.txt' end
                io.open=function(name,how) return open(folder..name:gsub('^data/',''),how) end
            """)
            for compressed in (False,True):
                self.api.reset()
                (path/'large.pack').write_bytes(write_pack({
                    'db/'+UNITS+'/a': raw,
                    'db/'+SUBTYPES+'/a': encode(SUBTYPES,3,[dict(key='lord',associated_unit_override='unit_lord',
                        can_gain_xp=True,auto_generate=True,recruitable=True)]),
                    'db/'+TREES+'/a': encode(TREES,0,[dict(key='lord',agent_key='general',agent_subtype_key='lord')])
                },compress=compressed))
                self.api.scan()
                self.g.flush()
                self.assertFalse(self.api.warning)
                self.assertEqual([r.id for r in self.api.mods.values()],['lord'])

    def test_duplicate_wounded_foreign_role_invalid_location_turn_and_timeout(self):
        lord = self.rt.table_from(dict(id='lord', agent='general', special=True, unit='unit_lord', label='领主'))
        self.rt.execute("""
            other[1]={is_null_interface=function() return false end,is_wounded=function() return true end,
                character_subtype_key=function() return 'lord' end}
        """)
        with self.assertRaisesRegex(Exception, '已有'):
            self.api.spawn(lord)
        self.g.other[1] = None
        self.g.blocked = True
        with self.assertRaisesRegex(Exception, '己方回合'):
            self.api.spawn(lord)
        self.g.blocked, self.g.x = False, -1
        with self.assertRaisesRegex(Exception, '没有可用陆地'):
            self.api.spawn(lord)
        self.g.x = 88
        with self.assertRaisesRegex(Exception, '陆地角色'):
            self.api.spawn(lord, 123)
        self.api.spawn(lord)
        with self.assertRaisesRegex(Exception, '等待'):
            self.api.spawn(lord)
        self.g.flush()
        self.assertEqual(self.g.created, 1)
        self.assertIn('未确认生成', self.g.failure)
        self.assertIsNone(self.api.pending)
