"""Partial third-party input recovery must never weaken generated-pack checks."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import requires_game, test_elite_preload as base, test_mod_extras
import elite_preload as ep
from pack_io import read_pack, read_pack_bytes, write_pack
import preload_store as store
import preload_ui


PICTURE = r'ui\mod\images\players\augereau.png'


class EntryRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'sample.pack'
        self.issues = []

    def scan(self):
        return read_pack(self.path, lambda n: n.lower().startswith('db\\'), mod_scan=True,
                         on_skip=lambda n, detail: self.issues.append((n, detail)))

    def test_screenshot_duplicate_ignored_only_in_preload_reader(self):
        data = write_pack({PICTURE: b'a', PICTURE.upper(): b'b', 'db/example/x': b'good'}, 3)
        self.path.write_bytes(data)
        self.assertEqual(self.scan(), {r'db\example\x': b'good'})
        self.assertEqual(self.issues[0][0].lower(), PICTURE)
        for strict in (True, False):
            with self.assertRaisesRegex(ValueError, '重复'):
                read_pack_bytes(data, mod_scan=strict)

    def test_identical_selected_copies_once_conflicting_copies_never_win(self):
        self.path.write_bytes(write_pack({'db/a/keep': b'x', 'DB/A/KEEP': b'x',
                                          'db/a/drop': b'x', 'DB/a/drop': b'y', 'Db/a/drop': b'x'}, 3))
        self.assertEqual(self.scan(), {r'db\a\keep': b'x'})
        self.assertEqual(len(self.issues), 3)

    def test_bad_compression_skips_one_entry_but_unsafe_paths_and_truncation_fail(self):
        data = bytearray(write_pack({'db/a/bad': b'xx', 'db/a/keep': b'good'}, 3))
        data[32] = 1
        self.path.write_bytes(data)
        self.assertEqual(self.scan(), {r'db\a\keep': b'good'})
        self.assertIn('压缩', self.issues[0][1])
        for bad in [data[:-1], write_pack({'../unsafe': b'bad', 'db/a/keep': b'good'}, 3)]:
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.scan()


@requires_game
class MixedSources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.game, self.ca = Path(tmp.name) / 'game', Path(tmp.name) / 'ca'
        base.setup(self.game)
        self.data = self.game / 'data'
        self.order = self.game / 'used_mods.txt'
        self.enterContext(patch.object(ep, 'game_version', return_value=ep.GAME_VERSION))
        self.enterContext(patch.object(store, 'running', return_value=False))
        self.enterContext(patch.object(store, 'user_data_dir', return_value=self.ca))

    def review(self):
        review = store.review(self.game, self.ca)
        self.assertTrue(review.preview, review.error)
        return review

    def test_bad_table_loc_and_duplicate_png_keep_other_records_in_same_mod(self):
        extra = self.data / 'extra.pack'
        extra.write_bytes(test_mod_extras.fixture())
        order = base.ORDER + 'mod "extra.pack";'
        self.order.write_text(order)
        clean = self.review().preview
        files = read_pack(extra)
        files.update({PICTURE: b'x', PICTURE.upper(): b'y', r'text\db\broken.loc': b'bad',
                      r'db\ancillaries_tables\bad': b'bad', r'db\main_units_tables\bad': b'bad'})
        extra.write_bytes(write_pack(files, 3))
        review = self.review()
        preview = review.preview
        self.assertTrue(preview.units and preview.gear and preview.buffs)
        self.assertEqual(preview.payload, clean.payload)
        self.assertFalse(preview.inputs.selection.omitted)
        self.assertIn('augereau.png', preview.inputs.selection.partial[0].lower())
        self.assertIn('已保留可用内容', str(preload_ui.describe(preview, 'extra.pack')))
        self.assertTrue(review.can_save)
        with self.assertRaisesRegex(ValueError, '重新扫描'):
            store.save(self.game, clean, self.ca)
        store.save(self.game, preview, self.ca)
        self.order.write_text(base.ENABLE + order)
        store.check_launch(self.game, self.ca)
        self.assertTrue(self.review().matches)

    def test_structural_failures_remove_dependants_before_shared_indexes(self):
        clean = self.review().preview
        broken = {'header.pack': b'bad', 'deps.pack': b'PFH5\x03\x00\x00\x00',
                  'index.pack': write_pack({'db/main_units_tables/x': b'bad'}, 3)[:-1],
                  'unsafe.pack': write_pack({'../file': b'bad'}, 3),
                  'child.pack': base.add_dependency(test_mod_extras.fixture(), 'index.pack'),
                  'second.pack': base.add_dependency(test_mod_extras.fixture(), 'child.pack')}
        for name, payload in broken.items():
            (self.data / name).write_bytes(payload)
        order = ''.join(f'mod "{n}";' for n in reversed(broken))
        self.order.write_text(order + base.ORDER)
        preview = self.review().preview
        self.assertEqual(preview.payload, clean.payload)
        sel = preview.inputs.selection
        self.assertEqual(len(sel.unreadable), 4)
        self.assertEqual(len(sel.blocked), 2)
        self.assertEqual(sel.paths, clean.inputs.selection.paths)
        target = store.save(self.game, preview, self.ca)
        self.order.write_text(order)
        failed = store.review(self.game, self.ca)
        self.assertFalse(failed.can_save)
        self.assertIn('无法读取，整包跳过', failed.error)
        self.assertEqual(target.read_bytes(), clean.payload)
