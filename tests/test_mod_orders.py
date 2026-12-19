"""Official launcher and TWMM order selection, isolated from real user profiles."""
import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from tests import requires_game, test_elite_preload as base
import elite_preload as ep
import mod_orders
from pack_io import write_pack
import preload_store as store
import preload_ui as ui


def save(path, content, stamp=100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8-sig')
    os.utime(path, (stamp, stamp))


def key(item, name, app=1142710):
    return f'mod_lookup_key://{"a"*32}@steam_workshop:{app}/{item}@1779541514/{name}\n'


class OfficialOrders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = self.root / 'steamapps/common/WH3'
        self.data = self.game / 'data'
        self.data.mkdir(parents=True)
        self.ca = self.root / 'ca'
        self.workshop = self.root / 'steamapps/workshop/content/1142710'
        self.old = self.ca / 'Launcher/20190104-moddata.dat'
        self.twmm = self.ca / mod_orders.TWMM
        self.session = self.ca / 'TWMM/config/modprofile_session/warhammer3.txt'
        self.export = self.ca / 'TWMM/modprofiles/unused.twmods'
        self.enterContext(patch('elite_mods._registry_candidates', return_value=([], [])))
        self.a = self.pack(self.data / 'old.pack')
        self.b = self.pack(self.workshop / '123/@active.pack')
        self.c = self.pack(self.workshop / '456/disabled.pack')
        save(self.export, key(456, self.c.name), 999)
        self.legacy()
        self.early()

    def pack(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(write_pack({}, 3))
        return path

    def legacy(self, stamp=100, active=True):
        save(self.old, json.dumps([dict(game='warhammer3', active=active, packfile=str(self.a)),
                                   dict(game='warhammer3', active=False, packfile=str(self.c))]), stamp)

    def early(self, stamp=200):
        save(self.twmm, f'add_working_directory "{self.b.parent}"; mod "{self.b.name}";'
                        f'mod "{self.c.name}"; exclude_pack_file "{self.c.name}";', stamp)

    def scan(self, path=None):
        return ep.selection_for(self.game, self.ca, order=path)

    def test_newer_nonempty_wins_and_other_files_stay_closed(self):
        original = Path.open
        for stamp, expected in [(100, self.b), (300, self.a)]:
            self.legacy(stamp)

            def guard(path, *args, **kwargs):
                if path.suffix in ('.pack', '.twmods'):
                    self.assertEqual(path, expected)
                return original(path, *args, **kwargs)

            with patch.object(Path, 'open', guard):
                sel = self.scan()
            self.assertEqual(sel.paths, (expected,))
            self.assertEqual([o.count for o in sel.orders], [1, 1])
            self.assertFalse(sel.fallback)

    def test_twmm_wh3_launch_and_current_profile_from_official_layout(self):
        session = self.ca / 'TWMM/config/modprofile_session/wh3.twmods'
        launch = self.ca / 'TWMM/games/wh3/used_mods.txt'
        save(self.ca / 'TWMM/games/rome2/used_mods.txt', 'mod "wrong.pack";', 900)
        save(session, '# TW Mod Profile\n\n\n' + key(123, self.b.name) +
             'mod_lookup_key://abcdef@game_dir:data/wh3pt_mod_elites.pack\n', 300)
        self.assertEqual(self.scan().source, mod_orders.TWMM_SESSION)
        self.assertIn(ep.NAME, self.scan().requested)
        self.assertEqual(self.scan().paths, (self.b,))
        save(launch, f'mod "{self.c}";\nmod "{self.a}";\n', 301)
        self.assertEqual(self.scan().source, mod_orders.TWMM_LAUNCH)
        self.assertNotIn(ep.NAME, self.scan().requested)
        self.assertEqual(self.scan().paths, (self.c, self.a))
        self.legacy(400, False)
        self.assertIn('自动使用', self.scan().fallback)
        self.assertEqual(self.scan().paths, (self.c, self.a))
        self.legacy(500)
        self.assertEqual(self.scan().paths, (self.a,))
        save(launch, '', 600)
        self.assertIn('旧版', self.scan().fallback)
        save(session, '# TW Mod Profile\n\n', 610)
        self.legacy(700, False)
        self.assertFalse(self.scan().paths)
        self.assertFalse(self.scan().omitted)

    def test_empty_goes_both_directions_no_merge_and_no_manual_fallback(self):
        self.legacy(300, False)
        self.assertEqual(self.scan().paths, (self.b,))
        self.assertIn('自动使用', self.scan().fallback)
        self.assertFalse(self.scan(self.old).paths)
        save(self.old, '', 350)
        self.assertEqual(self.scan().paths, (self.b,))
        self.legacy(300)
        for content in ['', base.ENABLE, 'mod "disabled.pack";exclude_pack_file "disabled.pack";']:
            save(self.twmm, content, 400)
            self.assertEqual(self.scan().paths, (self.a,))
            self.assertIn('旧版', self.scan().fallback)
        self.legacy(500, False)
        self.assertFalse(self.scan().paths)
        self.assertFalse(self.scan().fallback)

    def test_errors_and_missing_files_are_not_empty_orders(self):
        save(self.twmm, 'mod "missing.pack";', 400)
        self.assertEqual(self.scan().missing, ('missing.pack',))
        self.assertFalse(self.scan().paths)
        save(self.twmm, 'mod "broken', 500)
        self.assertTrue(self.scan().issues)
        self.assertFalse(self.scan().paths)
        self.assertEqual(self.scan(self.old).paths, (self.a,))
        save(self.old, '{', 600)
        self.assertTrue(self.scan().issues)

    def test_newer_game_root_stub_and_saved_exports_do_not_mask_official_pair(self):
        save(self.game / 'used_mods.txt', '', 800)
        self.legacy(300, False)
        self.assertEqual(self.scan().paths, (self.b,))
        self.legacy(400)
        self.assertEqual(self.scan().paths, (self.a,))
        save(self.session.with_name('session_1142710.txt'), key(123, self.b.name), 500)
        self.assertEqual(self.scan().paths, (self.b,))
        save(self.twmm, '', 600)
        self.assertEqual(self.scan().paths, (self.a,))

    def test_newer_nonempty_third_party_list_wins_over_stale_official_pair(self):
        self.legacy(100)
        self.early(200)
        save(self.game / 'used_mods.txt', f'mod "{self.c.name}";\n', 500)
        sel = self.scan()
        self.assertEqual(sel.source, 'used_mods.txt')
        self.assertEqual(sel.paths, (self.c,))
        self.assertFalse(sel.fallback)

    def test_order_label_handles_invalid_timestamp(self):
        order = mod_orders.Order(self.old, mod_orders.LEGACY, -10_000_000_000, count=1)
        self.assertIn('启用 1 个', order.label)

    def test_session_order_is_bound_to_workshop_ids_and_never_combined(self):
        self.pack(self.workshop / '456/@active.pack')
        save(self.session, '# TW Mod Profile\n' + key(123, self.b.name)
             + 'mod_lookup_key://no_checksum_available@game_dir:data/old.pack\n', 300)
        save(self.session.with_name('rome2.txt'), key(456, self.c.name), 400)
        self.assertEqual(self.scan().paths, (self.b, self.a))
        self.assertEqual(self.scan(self.export).paths, (self.c,))
        save(self.session, key(999, self.b.name), 500)
        self.assertTrue(self.scan().missing)
        self.assertFalse(self.scan().paths)
        save(self.session, '', 600)
        self.assertEqual(self.scan().paths, (self.a,))
        self.early(700)
        self.assertEqual(self.scan().paths, (self.b,))

    def test_profile_wrong_game_traversal_or_missing_source_never_opens_namesake(self):
        for line in [key(123, self.b.name, 1234), key(123, '../old.pack'),
                     key(123, '..\\old.pack'), 'broken']:
            save(self.export, key(123, self.b.name) + line)
            sel = self.scan(self.export)
            self.assertTrue(sel.issues)
            self.assertFalse(sel.paths)
        save(self.export, 'mod_lookup_key://no_checksum_missing@local:missing/old.pack')
        missing = self.scan(self.export).missing
        self.assertTrue(missing)
        self.assertIn('TWMM 方案中标记为本地缺失', missing[0])
        self.assertFalse(self.scan(self.export).paths)

    def test_profile_dir_prefers_warhammer3_modprofiles_then_twmm(self):
        empty = self.root / 'empty_ca'
        empty.mkdir()
        self.assertIsNone(ui._profile_dir(empty))
        twmm = empty / 'TWMM'
        twmm.mkdir()
        self.assertEqual(ui._profile_dir(empty), str(twmm))
        twmm_profiles = twmm / 'modprofiles'
        twmm_profiles.mkdir()
        self.assertEqual(ui._profile_dir(empty), str(twmm_profiles))
        wh3_profiles = empty / 'Warhammer3/modprofiles'
        wh3_profiles.mkdir(parents=True)
        self.assertEqual(ui._profile_dir(empty), str(wh3_profiles))

    def test_window_switching_export_and_back_to_auto(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.legacy(300, False)

        def review(game, *, modules, order):
            sel = self.scan(order)
            inputs = ep.Inputs(sel, [dict(name=p.name) for p in sel.paths], 'db', 'fixtures')
            return store.Review(ep.Preview(self.game, inputs, [], [], b'', '', modules=modules or ep.Modules()))

        def wait():
            until = time.monotonic() + 5
            while window.busy and time.monotonic() < until:
                root.update()
                time.sleep(.01)
            self.assertFalse(window.busy)
            return window.preview.inputs.selection

        with patch.object(store, 'review', side_effect=review):
            window = ui.Manager(root, self.game)
            self.assertEqual(wait().paths, (self.b,))
            self.assertIn('自动使用', window.text.get('1.0', 'end'))
            self.assertIn('旧版启动器', window.source_menu.entrycget(2, 'label'))
            window.source_menu.invoke(2)
            self.assertFalse(wait().paths)
            with (patch.object(ui, '_profile_dir', return_value=str(self.export.parent)),
                  patch.object(ui.filedialog, 'askopenfilename', return_value=str(self.export)) as ask):
                window.source_menu.invoke('end')
            self.assertEqual(ask.call_args.kwargs.get('initialdir'), str(self.export.parent))
            self.assertEqual(wait().paths, (self.c,))
            window.scan_btn.invoke()
            self.assertEqual(wait().manual, self.export)
            window.source_menu.invoke(0)
            self.assertEqual(wait().paths, (self.b,))


@requires_game
class OrderRevalidation(unittest.TestCase):
    def test_manual_save_replays_profile_and_auto_rechecks_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            game, ca = Path(tmp) / 'game', Path(tmp) / 'ca'
            base.setup(game)
            self.enterContext(patch.object(ep, 'game_version', return_value=ep.GAME_VERSION))
            self.enterContext(patch.object(store, 'running', return_value=False))
            self.enterContext(patch.object(store, 'user_data_dir', return_value=ca))
            old, twmm = ca / 'Launcher/20190104-moddata.dat', ca / mod_orders.TWMM
            profile = ca / 'manual.twmods'
            save(game / 'used_mods.txt', '', 1)
            save(old, '[]', 300)
            save(twmm, base.ORDER, 200)
            auto = store.review(game, ca)
            self.assertTrue(auto.can_save, auto.error)
            self.assertIn('自动使用', ui.summary(auto))
            save(old, json.dumps([dict(game='warhammer3', active=True, packfile=name)
                                  for name in ('units.pack', 'support.pack')]), 400)
            with self.assertRaisesRegex(ValueError, '来源已切换'):
                store.save(game, auto.preview, ca)
            save(profile, 'mod_lookup_key://no_checksum_available@game_dir:data/units.pack')
            manual = store.review(game, ca, order=profile)
            self.assertTrue(manual.can_save, manual.error)
            self.assertEqual(len(manual.preview.inputs.sources), 1)
            save(profile, 'mod_lookup_key://no_checksum_available@game_dir:data/support.pack')
            with self.assertRaises(ValueError):
                store.save(game, manual.preview, ca)
            save(profile, 'mod_lookup_key://no_checksum_available@game_dir:data/units.pack')
            target = store.save(game, manual.preview, ca)
            self.assertTrue(target.exists())
            self.assertTrue(store.review(game, ca, order=profile).matches)
            self.assertFalse(store.review(game, ca).matches)
            save(old, '[]', 450)
            save(twmm, '', 500)
            self.assertFalse(store.review(game, ca).can_save)
            self.assertEqual(target.read_bytes(), manual.preview.payload)
