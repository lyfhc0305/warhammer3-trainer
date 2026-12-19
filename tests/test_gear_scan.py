"""Exercise campaign export, source binding and deterministic save/restore without a live campaign."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from lupa.lua51 import LuaRuntime
from tests import GAME, SRC, requires_game, test_elite_preload
from database import encode, table_version
import elite_preload as ep
import gear_scan as gs
import mod_extras as mx
from pack_io import read_pack_bytes, write_pack
import preload_store as store
from shop_addon import encode_loc, decode_loc

BASE = 'wh2_dlc09_anc_armour_armour_skull_cap_of_the_moon'


def campaign(stamp, fallback=False, *, snapshot=None):
    lua = LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    g.stamp, g.base, g.fallback = stamp, BASE, fallback
    g.snapshot = snapshot
    lua.execute((SRC.parent / 'tests/runtime_mock.lua').read_text('utf8'))
    lua.execute((SRC / 'ingame/gear_scan.lua').read_text('utf8') + """
    common={get_localised_string=function(k) if k=='wh3pt_gear_source' then return stamp end end}
    local records,bykey={},{}
    local function item(key,label,state,score,category)
        local fields={Key=key,OnscreenName=label,RarityState=state,UniquenessScore=score,
                      ['CategoryContext.Category']=category or 'weapon'}
        local record={Call=function(_,prop) return fields[prop] end}
        records[#records+1]=record
        bykey[key]=record
    end
    for i=1,60 do item('seed_'..i,'测试','common',40) end
    item('wh3pt_mod_anc_example','副本','legendary',200)
    item(base,'强化月之颅盔','legendary',200,'armour')
    item('unnamed','无名\\t神器','legendary',200)
    item('low_score','天外铸造','crafted',0)
    item('broken','不可复制','legendary',200)
    item('unrelated','不在启用包内','legendary',200)
    item('invalid_score','评分冲突','legendary',199)
    function cco(kind,key)
        if kind=='CcoAncillaryRecord' then return bykey[key] end
        local list='DatabaseRecords("CcoAncillaryRecord")'
        return {Call=function(_,prop)
            if fallback then if prop==list then return records end; return end
            if prop==list..'.Size' then return #records end
            local i=prop:match('At%((%d+)%)$')
            if i then return records[tonumber(i)+1] end
        end}
    end
    model={}
    scan=create_gear_scan({model=model,game='9.0.6',seed='seed_1',
        callback=function(fn,d) cm:callback(fn,d) end,message=function(s) result=s end,refresh=function() end})
    local orig_open = io.open
    io.open = function(name, how)
        if snapshot and name == 'wh3pt_gear_scan.txt' and how == 'rb' then
            return {read = function(_, n) return string.sub_lua(snapshot, 1, n) end, close = function() end}
        end
        return orig_open(name, how)
    end
    scan.request(false)
    if not snapshot then scan.request(true) end
    """)
    return g


class CensusTests(unittest.TestCase):
    def test_no_preload_pack_supports_auto_and_manual_scan(self):
        g = campaign(None)
        self.assertTrue(g.model.gear_scanning)
        g.flush()
        g.flush()
        text = g.written_files[gs.FILE]
        self.assertTrue(text.startswith('WH3PT-GEAR-2\t9.0.6\tcampaign\n'))
        self.assertNotIn('wh3pt_mod_', text)
        self.assertTrue(text.endswith('END\t66\n'))
        g.scan.request(True)
        g.flush()
        g.flush()
        self.assertIn('已扫描 66', g.result)
        g.model.gear_incompatible = True
        g.scan.request(True)
        self.assertEqual(len(g.queue), 0)
        g.model.gear_incompatible = False
        g.multiplayer = True
        g.scan.request(True)
        self.assertEqual(len(g.queue), 0)

    def test_auto_scan_skips_when_matching_signed_snapshot_exists(self):
        stamp = 'a' * 64
        origin = campaign(stamp)
        origin.flush(); origin.flush()
        for newline in ('\n', '\r\n'):
            payload = origin.written_files[gs.FILE].replace('\n', newline)
            g = campaign(stamp, snapshot=payload)
            self.assertEqual(len(g.queue), 0)
            self.assertFalse(g.model.gear_scanning)
            self.assertIn('已扫描', g.model.gear_scan_status)
            g.scan.request(True)
            self.assertEqual(len(g.queue), 1)
            self.assertTrue(g.model.gear_scanning)

    def test_auto_scan_replaces_incomplete_or_invalid_snapshot_for_desktop(self):
        stamp = 'a' * 64
        header = f'WH3PT-GEAR-1\t9.0.6\t{stamp}\n'
        row = 'seed_1\t测试\tcommon\t40\tweapon\t\t\t\t\n'
        valid = header + row + 'END\t1\n'
        cases = {
            'header only': header, 'missing footer': header + row, 'partial row': header + row[:10],
            'missing newline': valid[:-1], 'wrong count': valid.replace('END\t1', 'END\t2'),
            'empty': header + 'END\t0\n', 'trailing data': valid + row,
            'duplicate': header + row * 2 + 'END\t2\n', 'columns': valid.replace('weapon\t', ''),
            'invalid score': valid.replace('40', '4.1'), 'other game': valid.replace('9.0.6', '9.0.7'),
            'other profile': valid.replace(stamp, 'b' * 64), 'reserved': valid.replace('seed_1', 'wh3pt_x'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, snapshot in cases.items():
                with self.subTest(name=name):
                    g = campaign(stamp, snapshot=snapshot)
                    self.assertTrue(g.model.gear_scanning)
                    g.flush(); g.flush()
                    (Path(tmp) / gs.FILE).write_bytes(g.written_files[gs.FILE].encode())
                    scan = gs.Scan(stamp)
                    scan.read(Path(tmp), '9.0.6', None)
                    self.assertEqual(len(scan.live), 66)

    def test_override_replaces_one_row_and_reverts_after_unload(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        g = lua.globals()
        lua.execute((SRC/'ingame/mod_catalog.lua').read_text('utf8') + """
        catalog={{id='old',label='原版'}}
        common={get_localised_string=function(k) return labels[k] end}
        function load() return load_mod_catalog('gear',catalog) end
        """)
        def row(k):
            return dict(id=k,native_key='wh3pt_mod_anc_'+'1'*20,label='强化装备',mod='sample.pack',
                        slot='weapon',slot_label='武器',slot_order=1,rarity='legendary',rarity_label='传奇',
                        rarity_short='传奇',rarity_rank=3,icon='',frame='',faction_set='all',details='')
        g.labels=lua.table_from({k:v for k,v,_ in mx._directory('gear',[row('old'),row('new')])})
        for _ in range(2):
            self.assertEqual(g.load(),2)
            self.assertEqual(len(g.catalog),2)
            self.assertEqual(g.catalog[1].label,'强化装备')
        g.labels=lua.table()
        g.load()
        self.assertEqual(len(g.catalog),1)
        self.assertEqual(g.catalog[1].label,'原版')

    def test_paged_and_list_export_skip_copies_and_do_not_publish_partial(self):
        for fallback in (False, True):
            g = campaign('a'*64, fallback)
            self.assertEqual(len(g.queue), 1)
            g.flush()
            self.assertIsNone(g.written_files[gs.FILE])
            g.flush()
            payload = g.written_files[gs.FILE]
            self.assertNotIn('wh3pt_mod_', payload)
            self.assertTrue(payload.endswith('END\t66\n'))
            self.assertIn('无名 神器', payload)
            self.assertFalse(g.model.gear_scanning)
            g.scan.request(True)
            g.flush()
            g.stamp = 'b'*64
            g.flush()
            self.assertIn('未完成', g.result)
            self.assertEqual(g.written_files[gs.FILE], payload)
            g.multiplayer = True
            g.scan.request(True)
            self.assertEqual(len(g.queue), 0)

    def test_reject_incomplete_duplicate_stale_and_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            stamp = 'a'*64
            g = campaign(stamp)
            g.flush(); g.flush()
            valid = g.written_files[gs.FILE]
            for text in (valid[:-3], valid.replace('seed_1\t','seed_2\t'), valid.replace('9.0.6','9.0.7'),
                         valid.replace(stamp, 'b'*64), valid.replace('seed_2','wh3pt_anc_sword')):
                (game / gs.FILE).write_bytes(text.encode())
                scan = gs.Scan(stamp)
                scan.read(game, '9.0.6', None)
                self.assertFalse(scan.live)
                self.assertIn('忽略', scan.status)


@requires_game
class SupplementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.game, self.ca = Path(tmp.name)/'game', Path(tmp.name)/'ca'
        test_elite_preload.setup(self.game)
        self.enterContext(patch.object(ep, 'game_version', return_value='9.0.6'))
        self.enterContext(patch.object(store, 'running', return_value=False))
        self.enterContext(patch.object(store, 'user_data_dir', return_value=self.ca))
        (self.game / 'used_mods.txt').write_text('mod "gear.pack";')
        def db(t, rows):
            return {f'db\\{t}\\sample': encode(t, table_version(GAME,t),rows)}
        ids = ['ordinary','unnamed','low_score','broken','invalid_score',BASE]
        self.files = {
            **db(mx.ANC,[dict(key=k,category='armour' if k==BASE else 'weapon',
                              type='wh_main_anc_armour' if k==BASE else 'wh_main_anc_weapon',
                              uniqueness_score=0 if k=='low_score' else 200,faction_set='all') for k in ids]),
            **db('ancillary_to_effects_tables',[dict(ancillary=k,effect='missing' if k=='broken' else
                'wh_main_effect_character_stat_magic_resistance',effect_scope='character_to_character_own',
                value=5) for k in ids if k!=BASE]),
            r'text\db\gear.loc':encode_loc([(mx.NAME+'ordinary','原有神器',False)])}
        (self.game/'data/gear.pack').write_bytes(write_pack(self.files,3))
        self.modules=ep.Modules(False,True,False)

    def test_first_campaign_supplements_only_verified_enabled_rows(self):
        g = campaign(None)
        g.flush()
        g.flush()
        snapshot = self.game / gs.FILE
        text = g.written_files[gs.FILE]
        snapshot.write_bytes(text.encode())
        review = store.review(self.game, self.ca, modules=self.modules)
        self.assertTrue(review.can_save, review.error)
        preview = review.preview
        self.assertTrue(preview.scan.independent)
        self.assertFalse(preview.previous)
        self.assertEqual(set(preview.scan.used), {'unnamed', 'low_score', BASE})
        self.assertNotIn('unrelated', str(preview.scan.unresolved))
        self.assertEqual({row['id'] for row in preview.gear}, {'ordinary', 'unnamed', 'low_score', BASE})
        for invalid in [text.replace('campaign', 'invalid'), text.replace('9.0.6', '9.0.7'),
                        text[:-4], text.replace('seed_2\t', 'seed_1\t')]:
            snapshot.write_bytes(invalid.encode())
            scan = gs.Scan(preview.inputs.gear_signature)
            scan.read(self.game, ep.GAME_VERSION, None, selection=preview.inputs.selection)
            self.assertFalse(scan.live)
        snapshot.write_bytes(text.encode())
        os.utime(snapshot, (100, 100))
        stale = store.review(self.game, self.ca, modules=self.modules).preview
        self.assertIn('忽略', stale.scan.status)
        self.assertFalse(stale.scan.used)
        snapshot.write_bytes(text.encode())
        path = store.save(self.game, preview, self.ca)
        self.assertTrue(path.exists())
        (self.game/'used_mods.txt').write_text(base_order := test_elite_preload.ENABLE+'mod "gear.pack";')
        store.check_launch(self.game, self.ca)
        self.assertTrue(store.review(self.game, self.ca).matches)
        (self.game/'used_mods.txt').write_text(base_order.replace('gear.pack','support.pack'))
        self.assertFalse(store.review(self.game, self.ca).preview.gear)

    def test_twmm_session_saved_after_scan_still_accepts_same_order_and_reuses_saved_status(self):
        import os
        import time
        import mod_orders
        now = time.time()
        launch = self.ca / mod_orders.TWMM_LAUNCH
        session = self.ca / mod_orders.TWMM_SESSION
        launch.parent.mkdir(parents=True, exist_ok=True)
        session.parent.mkdir(parents=True, exist_ok=True)
        (self.game / 'used_mods.txt').unlink(missing_ok=True)
        # db.pack and gear.pack were written before t1.
        t1 = now + 10
        t2 = now + 20
        t3 = now + 30
        launch.write_text('mod "data/gear.pack";\n', encoding='utf-8')
        os.utime(launch, (t1, t1))
        g = campaign(None)
        g.flush()
        g.flush()
        snapshot = self.game / gs.FILE
        snapshot.write_bytes(g.written_files[gs.FILE].encode())
        os.utime(snapshot, (t2, t2))
        # TWMM saves wh3.twmods on exit (t3 > t2) with identical enabled mods.
        session.write_text('# TW Mod Profile\nmod_lookup_key://no_checksum_available@game_dir:data/gear.pack\n',
                           encoding='utf-8')
        os.utime(session, (t3, t3))
        review = store.review(self.game, self.ca, modules=self.modules)
        self.assertTrue(review.can_save, review.error)
        self.assertTrue(review.preview.scan.independent)
        self.assertEqual(set(review.preview.scan.used), {'unnamed', 'low_score', BASE})
        # Changing the newer session to a different mod list must still reject the scan.
        session.write_text('# TW Mod Profile\nmod_lookup_key://no_checksum_available@game_dir:data/gear.pack\n'
                           'mod_lookup_key://no_checksum_available@game_dir:data/other.pack\n', encoding='utf-8')
        os.utime(session, (t3, t3))
        self.game.joinpath('data/other.pack').write_bytes(write_pack({}, 3))
        os.utime(self.game / 'data/other.pack', (t1 - 5, t1 - 5))
        rejected = store.review(self.game, self.ca, modules=self.modules)
        self.assertFalse(rejected.preview.scan.used)
        self.assertIn('忽略', rejected.preview.scan.status)
        # Revert session to match the saved pack, then tick wh3pt_mod_elites.pack at t4 > t2.
        session.write_text('# TW Mod Profile\nmod_lookup_key://no_checksum_available@game_dir:data/gear.pack\n',
                           encoding='utf-8')
        os.utime(session, (t3, t3))
        saved_preview = store.review(self.game, self.ca, modules=self.modules).preview
        store.save(self.game, saved_preview, self.ca)
        t4 = now + 40
        launch.write_text(test_elite_preload.ENABLE + 'mod "data/gear.pack";\n', encoding='utf-8')
        os.utime(launch, (t4, t4))
        session.write_text('# TW Mod Profile\n'
                           'mod_lookup_key://no_checksum_available@game_dir:data/wh3pt_mod_elites.pack\n'
                           'mod_lookup_key://no_checksum_available@game_dir:data/gear.pack\n', encoding='utf-8')
        os.utime(session, (t4, t4))
        rechecked = store.review(self.game, self.ca)
        self.assertTrue(rechecked.matches)
        self.assertIn('已沿用', rechecked.preview.scan.status)
        self.assertNotIn('忽略', rechecked.preview.scan.status)

    def test_export_preview_refresh_recheck_restore_and_stale_mod(self):
        first=store.review(self.game,self.ca,modules=self.modules).preview
        self.assertEqual([r['id'] for r in first.gear],['ordinary'])
        path=store.save(self.game,first,self.ca)
        (self.game/'used_mods.txt').write_text(test_elite_preload.ENABLE+'mod "gear.pack";')
        loc={k:v for k,v,_ in decode_loc(read_pack_bytes(first.payload)[mx.LOC])}
        g=campaign(loc[gs.SOURCE])
        g.flush(); g.flush()
        snapshot=self.game/gs.FILE
        snapshot.write_bytes(g.written_files[gs.FILE].encode())
        store.check_launch(self.game,self.ca)
        review=store.review(self.game,self.ca)
        preview=review.preview
        self.assertTrue(review.can_save)
        rows={r['id']:r for r in preview.gear}
        self.assertEqual(set(rows),{'ordinary','unnamed','low_score',BASE})
        self.assertEqual(rows['unnamed']['label'],'无名 神器')
        self.assertEqual(rows['low_score']['rarity'],'crafted')
        self.assertEqual(rows[BASE]['label'],'强化月之颅盔')
        self.assertIn('missing',' '.join(preview.skipped))
        self.assertIn('invalid_score',' '.join(preview.scan.unresolved))
        self.assertIn('unrelated',' '.join(preview.scan.unresolved))
        self.assertEqual(len(preview.scan.used),3)
        snapshot.write_bytes(b'partial')
        with patch.object(store,'running',return_value=True),self.assertRaises(ValueError):
            store.save(self.game,preview,self.ca)
        self.assertEqual(path.read_bytes(),first.payload)
        store.save(self.game,preview,self.ca)
        self.assertTrue(store.review(self.game,self.ca).matches)
        store.check_launch(self.game,self.ca)
        old=next(store.backups(self.game).glob('*.pack'))
        store.restore(self.game,old,store.current(self.game)[0],self.ca)
        self.assertEqual(path.read_bytes(),first.payload)
        snapshot.write_bytes(g.written_files[gs.FILE].encode())
        self.files[r'text\db\more.loc']=encode_loc([('new_text','变更',False)])
        (self.game/'data/gear.pack').write_bytes(write_pack(self.files,3))
        changed=store.review(self.game,self.ca).preview
        self.assertFalse(changed.scan.used)
        self.assertIn('忽略',changed.scan.status)
