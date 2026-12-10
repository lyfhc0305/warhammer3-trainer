import unittest
from lupa.lua51 import LuaRuntime

from tests import requires_game, SRC
from ancillary_data import ancillary_catalog, native_ancillary_files, validate_ancillary_files
from database import decode
from trainer_core import GAME

HARNESS = r'''
player = 'wh_main_emp_empire'
players_turn = true
busy = false
messages, errors, queue, journal_log = {}, {}, {}, {}
owned = {}
selected = nil
reject_char_equip = false
reject_pool_grant = false

function out(_) end
ModLog = out

common = {
    get_localised_string = function(k)
        if k == 'names_name_karl' then return '卡尔' end
        if k == 'names_name_franz' then return '弗兰兹' end
        return ''
    end,
}

cm = {
    is_local_players_turn = function() return players_turn end,
    force_add_ancillary = function(_, _, key, _, _)
        if not reject_char_equip then
            owned[key] = (owned[key] or 0) + 1
        end
    end,
    add_ancillary_to_faction = function(_, _, key, _)
        if not reject_pool_grant then
            owned[key] = (owned[key] or 0) + 1
        end
    end,
}

local faction_obj = {
    is_null_interface = function() return false end,
    name = function() return player end,
    num_ancillaries_owned = function(_, key) return owned[key] or 0 end,
}

function make_char(cqi, owner, wounded)
    return {
        cqi = function() return cqi end,
        is_null_interface = function() return false end,
        is_wounded = function() return wounded == true end,
        get_forename = function() return 'names_name_karl' end,
        get_surname = function() return 'names_name_franz' end,
        faction = function()
            return {is_null_interface = function() return false end, name = function() return owner or player end}
        end,
    }
end

items = {
    {id = 'wh2_dlc10_anc_weapon_the_widowmaker_3', native_key = 'wh3pt_anc_wh2_dlc10_anc_weapon_the_widowmaker_3',
     label = '凯恩魔剑', slot = 'weapon', rarity = 'legendary', subcategory = '', faction_set = 'anc_set_exclusive_high_elves'},
    {id = 'wh2_dlc17_anc_rune_personal_ancestor_rune_of_grimnir', native_key = 'wh3pt_anc_wh2_dlc17_anc_rune_personal_ancestor_rune_of_grimnir',
     label = '格里姆尼尔先祖符文', slot = 'arcane_item', rarity = 'legendary', subcategory = 'character_rune', faction_set = 'anc_set_exclusive_dwarfs'},
    {id = 'wh_main_anc_weapon_ghal_maraz', native_key = 'wh3pt_anc_wh_main_anc_weapon_ghal_maraz',
     label = '碎颅者盖尔·玛拉兹', slot = 'weapon', rarity = 'legendary', subcategory = '', faction_set = 'anc_set_exclusive_sc_empire'},
    {id = 'wh2_dlc15_anc_weapon_axe_of_grom', native_key = 'wh3pt_anc_wh2_dlc15_anc_weapon_axe_of_grom',
     label = '咕噜的斧头', slot = 'weapon', rarity = 'legendary', subcategory = '', faction_set = 'all', agent_races = {'_grn_'}},
}

env = {
    items = items,
    faction = function() return faction_obj end,
    character = function() return selected end,
    callback = function(fn, delay) queue[#queue + 1] = {fn = fn, delay = delay} end,
    guard = function(fn)
        local ok, err = pcall(fn)
        if not ok then errors[#errors + 1] = tostring(err) end
        return ok
    end,
    message = function(msg) messages[#messages + 1] = msg end,
    render = function() end,
    set_busy = function(flag) busy = flag end,
    journal = function() return function(line) journal_log[#journal_log + 1] = line end end,
}

function flush()
    local batch = queue
    queue = {}
    for _, item in ipairs(batch) do item.fn() end
end

function current_faction() return faction_obj end
'''


@requires_game
class AncillaryDispenserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = ancillary_catalog(GAME)
        cls.files = native_ancillary_files(GAME, cls.catalog)

    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.g = self.lua.globals()
        self.lua.execute(HARNESS)
        self.lua.execute((SRC / 'ingame/ancillaries.lua').read_text('utf-8') + '\nanc = create_ancillaries(env)')
        self.anc = self.g.anc

    def test_live_game_catalog_and_generated_db_tables_pass_validation(self):
        self.assertGreater(len(self.catalog), 500)
        rarities = {item['rarity'] for item in self.catalog}
        self.assertEqual(rarities, {'legendary', 'crafted', 'rare'})
        slots = {item['slot'] for item in self.catalog}
        self.assertEqual(slots, {'weapon', 'armour', 'talisman', 'enchanted_item', 'arcane_item', 'banner', 'follower'})
        for item in self.catalog:
            self.assertTrue(item['native_key'].startswith('wh3pt_anc_'))
            self.assertTrue(item['label'])
            self.assertNotIn('{{', item['label'])
            self.assertNotIn('{{', item['details'])
            self.assertNotIn('[[', item['details'])
            self.assertTrue(item['icon'])
        validate_ancillary_files(GAME, self.files)
        banners = [item for item in self.catalog if item['slot'] == 'banner']
        real_banners = [item for item in banners if item['summary'] != '战旗效果：战斗前指派给麾下部队生效']
        self.assertGreaterEqual(len(real_banners), 125)
        set_items = [item for item in self.catalog if item.get('set_key')]
        self.assertGreaterEqual(len(set_items), 150)
        self.assertTrue(any('套装【' in item['details'] for item in set_items))
        anc_rows = decode('ancillaries_tables', self.files['db\\ancillaries_tables\\wh3pt_ancillaries'])[1]
        self.assertTrue(all(r['can_be_destroyed'] for r in anc_rows))
        set_rows = decode('ancillary_sets_tables', self.files['db\\ancillary_sets_tables\\wh3pt_ancillaries'])[1]
        self.assertGreaterEqual(len(set_rows), 70)
        self.assertTrue(all(r['key'].startswith('wh3pt_set_') for r in set_rows))
        by_id = {item['id']: item for item in self.catalog}
        self.assertEqual(by_id['wh2_dlc15_anc_weapon_axe_of_grom'].get('agent_races'), ['_grn_'])
        bad = dict(self.files)
        bad['text\\db\\wh3pt_ancillaries.loc'] = bad['text\\db\\wh3pt_ancillaries.loc'][:14]
        import struct
        bad['text\\db\\wh3pt_ancillaries.loc'] = b'\xff\xfeLOC\0\1\0\0\0' + struct.pack('<I', 0)
        with self.assertRaises(ValueError):
            validate_ancillary_files(GAME, bad)

    def test_grant_equips_selected_character_or_deposits_into_pool(self):
        self.g.selected = self.g.make_char(10, 'wh_main_emp_empire', False)
        self.anc.grant(1)
        self.assertTrue(self.g.busy)
        self.g.flush()
        self.assertFalse(self.g.busy)
        self.assertEqual(len(self.g.errors), 0)
        self.assertEqual(self.g.owned['wh3pt_anc_wh2_dlc10_anc_weapon_the_widowmaker_3'], 1)
        self.assertIn('卡尔·弗兰兹', self.g.messages[1])
        self.assertIn('凯恩魔剑', self.g.messages[1])

        self.g.selected = None
        self.anc.grant(1)
        self.g.flush()
        self.assertEqual(self.g.owned['wh3pt_anc_wh2_dlc10_anc_weapon_the_widowmaker_3'], 2)
        self.assertIn('派系装备库', self.g.messages[2])

    def test_non_caster_arcane_rejection_falls_back_cleanly_to_faction_pool(self):
        self.g.selected = self.g.make_char(10, 'wh_main_emp_empire', False)
        self.g.reject_char_equip = True
        self.anc.grant(2)
        self.g.flush()  # first readback detects rejection -> triggers pool fallback
        self.assertTrue(self.g.busy)
        self.g.flush()  # second readback confirms pool deposit
        self.assertFalse(self.g.busy)
        self.assertEqual(len(self.g.errors), 0)
        self.assertEqual(self.g.owned['wh3pt_anc_wh2_dlc17_anc_rune_personal_ancestor_rune_of_grimnir'], 1)
        self.assertIn('无法直接穿戴', self.g.messages[1])

    def test_dwarf_faction_uses_native_rune_key_and_readback_catches_silent_failure(self):
        self.g.player = 'wh_main_dwf_dwarfs'
        self.anc.reset()
        self.anc.grant(2)
        self.g.flush()
        self.assertEqual(self.g.owned['wh2_dlc17_anc_rune_personal_ancestor_rune_of_grimnir'], 1)
        self.assertEqual(self.anc.owned(self.g['items'][2], self.g.current_faction()), 1)

        self.g.reject_pool_grant = True
        self.anc.grant(2)
        self.g.flush()
        self.assertEqual(len(self.g.errors), 1)
        self.assertIn('未生效', self.g.errors[1])

    def test_faction_filter_matches_own_culture_when_cco_unavailable(self):
        f = self.g.current_faction()
        self.assertFalse(self.anc.can_faction_use(self.g['items'][1], f))
        self.assertFalse(self.anc.can_faction_use(self.g['items'][2], f))
        self.assertTrue(self.anc.can_faction_use(self.g['items'][3], f))
        self.assertFalse(self.anc.can_faction_use(self.g['items'][4], f))

        self.lua.execute('cco = function() return {Call = function() return true end} end')
        self.anc.reset()
        self.assertFalse(self.anc.can_faction_use(self.g['items'][4], f))
        self.g.player = 'wh_main_grn_greenskins'
        self.anc.reset()
        self.assertTrue(self.anc.can_faction_use(self.g['items'][4], f))


if __name__ == '__main__':
    unittest.main()
