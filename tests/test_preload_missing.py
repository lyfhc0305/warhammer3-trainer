"""Only explicit entries from one saved load order may feed the local pack."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import requires_game, test_elite_preload as base, test_mod_extras
import elite_preload as ep
from pack_io import write_pack
import preload_store as store
import preload_ui as ui


class EnabledOnlyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.apps = self.root / 'steamapps'
        self.game = self.apps / 'common/WH3'
        self.data = self.game / 'data'
        self.data.mkdir(parents=True)
        self.ca = self.root / 'ca'
        self.launcher = self.ca / 'Launcher/20190104-moddata.dat'
        self.launcher.parent.mkdir(parents=True)
        self.order = self.game / 'used_mods.txt'
        self.workshop = self.apps / 'workshop/content/1142710'
        self.enterContext(patch('elite_mods._registry_candidates', return_value=([], [])))

    def pack(self, path, kind=3):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(write_pack({}, kind))
        return path

    def scan(self):
        return ep.selection_for(self.game, self.ca)

    def test_exclusions_empty_order_and_unlisted_movies_are_not_opened(self):
        self.pack(self.data / 'auto.pack', 4)
        self.pack(self.data / 'disabled.pack')
        self.pack(self.workshop / '111/other.pack')
        active = self.pack(self.data / 'enabled.pack', 4)
        original = Path.open

        def only_active(path, *args, **kwargs):
            if path.suffix == '.pack':
                self.assertEqual(path, active)
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', only_active):
            self.assertFalse(self.scan().paths)
            self.order.write_text('mod "disabled.pack"; exclude_pack_file "disabled.pack";'
                                  'mod "enabled.pack"; mod "missing.pack";')
            sel = self.scan()
            self.assertEqual(sel.paths, (active,))
            self.assertEqual(sel.missing, ('missing.pack',))
            self.order.write_text('')
            self.assertFalse(self.scan().paths)

    def test_launcher_does_not_substitute_disabled_subscription_or_local_copy(self):
        self.pack(self.workshop / '111/shared.pack')
        self.pack(self.data / 'shared.pack')
        self.launcher.write_text(json.dumps([
            dict(game='warhammer3', active=False, uuid='111', packfile='shared.pack'),
            dict(game='warhammer3', active=True, uuid='222', packfile='shared.pack'),
            dict(game='warhammer3', active='false', packfile='other.pack')]))
        sel = self.scan()
        self.assertFalse(sel.paths)
        self.assertEqual(len(sel.missing), 1)
        active = self.pack(self.workshop / '222/shared.pack')
        self.assertEqual(self.scan().paths, (active,))

    def test_relocate_only_requested_id_in_another_steam_library(self):
        library = self.root / 'second'
        (self.apps / 'libraryfolders.vdf').write_text(f'"path" "{library.as_posix()}"')
        active = self.pack(library / 'steamapps/workshop/content/1142710/222/shared.pack')
        self.pack(self.workshop / '111/shared.pack')
        old = self.root / 'old/steamapps/workshop/content/1142710/222'
        for order in [f'mod "{old}/shared.pack";', f'add_working_directory "{old}"; mod "shared.pack";']:
            self.order.write_text(order)
            sel = self.scan()
            self.assertEqual(sel.paths, (active,))
            self.assertEqual(len(sel.recovered), 1)
            self.assertFalse(sel.omitted)

    def test_same_name_conflicts_do_not_hide_other_enabled_mods(self):
        a = self.pack(self.workshop / '111/shared.pack')
        b = self.pack(self.workshop / '222/shared.pack')
        good = self.pack(self.data / 'good.pack')
        for order in ['mod "shared.pack";', f'mod "{a}"; mod "{b}";',
                      f'working_directory "{a.parent}"; working_directory "{b.parent}"; mod "shared.pack";']:
            self.order.write_text(order + 'mod "good.pack";')
            sel = self.scan()
            self.assertEqual(sel.paths, (good,))
            self.assertEqual(len(sel.ambiguous), 1)
            self.assertFalse(sel.issues)


@requires_game
class PartialPreloadTests(unittest.TestCase):
    def test_omissions_do_not_change_valid_content_or_overwrite_after_list_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            game, ca = Path(tmp) / 'game', Path(tmp) / 'ca'
            base.setup(game)
            self.enterContext(patch.object(ep, 'game_version', return_value=ep.GAME_VERSION))
            self.enterContext(patch.object(store, 'running', return_value=False))
            self.enterContext(patch.object(store, 'user_data_dir', return_value=ca))
            data, order = game / 'data', game / 'used_mods.txt'
            (data / 'extra.pack').write_bytes(test_mod_extras.fixture())
            good = base.ORDER + 'mod "extra.pack";'
            order.write_text(good)
            baseline = store.review(game, ca).preview
            self.assertTrue(baseline.units and baseline.gear and baseline.buffs)
            missing = ['!!!DelfReborn.pack', '!!!DelfRebornVariants.pack', '@Slaanesh_Zealots.pack',
                       '!!!Slaanesh_Zealots.pack', '!!!ccl_gaojinglongqishi.pack', '!!!!!SensicalBanners.pack',
                       '!!!!!UniqueCurrencyGalore.pack', '!!!!!!UniqueCurrencyGalore_cn.pack']
            for name, dep in [('child', missing[0]), ('second', 'child.pack'), ('third', 'unused.pack')]:
                (data / f'{name}.pack').write_bytes(base.add_dependency(write_pack({}, 3), dep))
            mixed = good + ''.join(f'mod "{name}";' for name in missing + ['second.pack', 'child.pack', 'third.pack'])
            order.write_text(mixed)
            review = store.review(game, ca)
            self.assertTrue(review.can_save, review.error)
            sel = review.preview.inputs.selection
            self.assertEqual(list(sel.missing), missing)
            self.assertEqual(len(sel.blocked), 3)
            self.assertEqual(review.preview.payload, baseline.payload)
            result = '\n'.join(s for s, _ in ui.describe(review.preview, 'DelfReborn'))
            self.assertIn('未找到的 Mod', result)
            self.assertNotIn(missing[-1], result)
            order.write_text(mixed + 'mod "later.pack";')
            with self.assertRaisesRegex(ValueError, '重新扫描'):
                store.save(game, review.preview, ca)
            self.assertFalse((data / ep.NAME).exists())
            order.write_text(mixed)
            target = store.save(game, review.preview, ca)
            order.write_text(base.ENABLE + mixed)
            store.check_launch(game, ca)
            self.assertTrue(store.review(game, ca).matches)
            order.write_text(base.ENABLE + 'mod "gone.pack";')
            self.assertIn('gone.pack', store.review(game, ca).error)
            self.assertEqual(target.read_bytes(), baseline.payload)
