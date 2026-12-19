"""Partial third-party input recovery must never weaken generated-pack checks."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tests import GAME, requires_game, test_elite_preload as base, test_mod_extras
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

    def _compressed_pack(self, entries):
        """Build a PFH5 pack where each (name, raw_bytes, compressed_flag) is stored verbatim."""
        index = bytearray()
        body = bytearray()
        for name, payload, compressed in entries:
            index += struct.pack('<IB', len(payload), compressed) + name.encode('utf-8') + b'\0'
            body += payload
        header = b'PFH5' + struct.pack('<6I', 3, 0, 0, len(entries), len(index), 0)
        return bytes(header + index + body)

    def _lz4_frame(self, blocks, *, b_indep=True, b_checksum=False, c_size=None, c_checksum=False,
                   bd=0x40, dict_id=False, trailing=b''):
        flg = 0x40
        if b_indep:
            flg |= 0x20
        if b_checksum:
            flg |= 0x10
        if c_size is not None:
            flg |= 0x08
        if c_checksum:
            flg |= 0x04
        if dict_id:
            flg |= 0x01
        out = bytearray(b'\x04\x22\x4d\x18' + bytes((flg, bd)))
        if c_size is not None:
            out += struct.pack('<Q', c_size)
        if dict_id:
            out += b'\0\0\0\0'
        out += b'\0'  # header checksum (not validated)
        for data, uncompressed in blocks:
            hdr = len(data) | (0x80000000 if uncompressed else 0)
            out += struct.pack('<I', hdr) + data
            if b_checksum:
                out += b'\0\0\0\0'
        out += struct.pack('<I', 0)
        if c_checksum:
            out += b'\0\0\0\0'
        out += trailing
        return bytes(out)

    def _lz4_varint(self, n):
        out = bytearray()
        while n >= 255:
            out.append(255)
            n -= 255
        out.append(n)
        return bytes(out)

    def _lz4_seq(self, literals, offset=None, match_len=None):
        lit_len = len(literals)
        lit_nib = min(lit_len, 15)
        if offset is None:
            out = bytearray([lit_nib << 4])
            if lit_len >= 15:
                out += self._lz4_varint(lit_len - 15)
            out += literals
            return bytes(out)
        ml_field = match_len - 4
        ml_nib = min(ml_field, 15)
        out = bytearray([(lit_nib << 4) | ml_nib])
        if lit_len >= 15:
            out += self._lz4_varint(lit_len - 15)
        out += literals
        out += struct.pack('<H', offset)
        if ml_field >= 15:
            out += self._lz4_varint(ml_field - 15)
        return bytes(out)

    def test_lz4_frame_valid_variants(self):
        # Overlapping RLE match copy: "ab" * 1000 == 2000 bytes
        rle_expected = b'ab' * 1000
        rle_block = self._lz4_seq(b'ab', offset=2, match_len=1998)
        rle_frame = self._lz4_frame([(rle_block, False)], b_indep=True, c_size=len(rle_expected),
                                    b_checksum=True, c_checksum=True)
        # Dependent blocks referencing across block boundary (>64KB block max = 65536)
        first_part = bytes(range(256)) * 256  # 65536 bytes
        second_block = self._lz4_seq(b'', offset=65535, match_len=32)
        dep_expected = first_part + first_part[1:33]
        dep_frame = self._lz4_frame([(first_part, True), (second_block, False)],
                                    b_indep=False, bd=0x40, c_checksum=True)
        # Empty payload
        empty_frame = self._lz4_frame([], b_indep=True, c_size=0)
        # Uncompressed single block
        raw_expected = b'hello lz4 raw block'
        raw_frame = self._lz4_frame([(raw_expected, True)], b_indep=False)
        pack = self._compressed_pack([
            ('db/a/rle', struct.pack('<I', len(rle_expected)) + rle_frame, 1),
            ('db/a/dep', struct.pack('<I', len(dep_expected)) + dep_frame, 1),
            ('db/a/empty', struct.pack('<I', 0) + empty_frame, 1),
            ('db/a/raw', struct.pack('<I', len(raw_expected)) + raw_frame, 1),
        ])
        expected = {
            r'db\a\rle': rle_expected,
            r'db\a\dep': dep_expected,
            r'db\a\empty': b'',
            r'db\a\raw': raw_expected,
        }
        for strict in (True, False):
            self.assertEqual(read_pack_bytes(pack, mod_scan=strict), expected)

    def test_lz4_frame_rejects_corruption_and_oversized_output(self):
        good = b'keep me'
        valid_seq = self._lz4_seq(b'abcd')
        valid_frame = self._lz4_frame([(valid_seq, False)])
        bad_cases = [
            # Truncated frame
            struct.pack('<I', 4) + valid_frame[:-2],
            # Mismatched expected size
            struct.pack('<I', 5) + valid_frame,
            # Trailing bytes after EndMark
            struct.pack('<I', 4) + valid_frame + b'\x00',
            # Offset == 0
            struct.pack('<I', 8) + self._lz4_frame([(self._lz4_seq(b'abcd', offset=0, match_len=4), False)]),
            # Out-of-block-window offset in independent block
            struct.pack('<I', 10) + self._lz4_frame([
                (b'123456', True),
                (self._lz4_seq(b'', offset=5, match_len=4), False),
            ], b_indep=True),
            # Bomb / output exceeds declared expected length
            struct.pack('<I', 10) + self._lz4_frame([(self._lz4_seq(b'a', offset=1, match_len=50), False)]),
            # External dictionary flag rejected
            struct.pack('<I', 4) + self._lz4_frame([(valid_seq, False)], dict_id=True),
        ]
        for bad in bad_cases:
            pack = self._compressed_pack([('db/a/bad', bad, 1), ('db/a/keep', good, 0)])
            with self.assertRaises(ValueError):
                read_pack_bytes(pack, mod_scan=False)
            self.path.write_bytes(pack)
            self.issues.clear()
            self.assertEqual(self.scan(), {r'db\a\keep': good})
            self.assertEqual(len(self.issues), 1)
            self.assertTrue('LZ4' in self.issues[0][1] or '解压' in self.issues[0][1], self.issues[0][1])

    @requires_game
    def test_real_game_models_pack_lz4_entry(self):
        target = r'rigidmodels\battle_props\brt_ladders\brt_wall_ladder01.wsmodel'
        entries = read_pack(Path(GAME) / 'data/models.pack', lambda n: n.lower() == target)
        self.assertIn(target, entries)
        self.assertGreater(len(entries[target]), 100)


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
