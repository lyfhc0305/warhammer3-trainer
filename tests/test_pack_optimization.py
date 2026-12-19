import random
import struct
import tempfile
import unittest
from pathlib import Path

from tests import pack_sources
from build_ingame import merge_generated_tables
from database import decode, encode
from pack_io import read_pack, write_pack


class StartupPackTests(unittest.TestCase):
    def test_compression_is_selective_deterministic_and_lossless(self):
        text = b'repeatable data' * 2000
        files = {r'db\example_tables\test': text, r'script\example.lua': text,
                 r'text\db\example.loc': text, r'campaigns\map\startpos.esf': text,
                 'small.lua': b'a' * 20, 'random.lua': random.Random(11).randbytes(8192),
                 'wh3pt_build.json': text, r'ui\screen.twui.xml': text}
        payload = write_pack(files, compress=True)
        self.assertLess(len(payload), len(write_pack(files)))
        self.assertEqual(write_pack(dict(reversed(list(files.items()))), compress=True), payload)
        self.assertEqual(struct.unpack_from('<I', payload, 4)[0], 4)
        offset = 28 + struct.unpack_from('<I', payload, 20)[0]
        pos = 28
        for name in sorted(files, key=str.lower):
            size, flag = struct.unpack_from('<IB', payload, pos)
            pos += 5 + len(name.encode()) + 1
            if name.startswith(('db\\', 'script\\', 'text\\')):
                self.assertEqual(flag, 1)
                self.assertEqual(struct.unpack_from('<I', payload, offset)[0], len(text))
                self.assertEqual(payload[offset+4:offset+8], b'\x28\xb5\x2f\xfd')
            else:
                self.assertEqual(flag, 0)
            offset += size
        self.assertEqual(offset, len(payload))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'movie.pack'
            path.write_bytes(payload)
            self.assertEqual(read_pack(path), files)
            self.assertEqual(read_pack(path, lambda n: n.endswith('.json')), {'wh3pt_build.json': text})

    def test_damaged_frame_or_untrusted_length_is_rejected(self):
        original = write_pack({'x.lua': b'X'*20000}, compress=True)
        start = 28 + struct.unpack_from('<I', original, 20)[0]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'movie.pack'
            for index in (-1, start, start+3):
                damaged = bytearray(original)
                damaged[index] ^= 128
                path.write_bytes(damaged)
                with self.assertRaises(ValueError):
                    read_pack(path)

    def test_merge_preserves_sources_order_and_override_priority(self):
        table = 'slot_templates_tables'
        prefix = 'db\\' + table + '\\'
        original = {prefix + k: encode(table, 1, [dict(key=k)]) for k in
                    ['wh3pt_town_tiers', 'wh3pt_slots', '!wh3pt_slots', 'foreign']}
        files = dict(original)
        merged = merge_generated_tables(files)
        self.assertEqual(set(files), {prefix+'!wh3pt_slots', prefix+'foreign', prefix+'wh3pt_merged'})
        self.assertEqual([row['key'] for row in decode(table, files[prefix+'wh3pt_merged'])[1]],
                         ['wh3pt_slots', 'wh3pt_town_tiers'])
        self.assertEqual(original, pack_sources.source_files(files, dict(merged_fragments=merged)))

    def test_merge_rejects_mixed_versions_and_key_collisions(self):
        for version in (0, 1):
            files = {r'db\slot_templates_tables\wh3pt_slots': encode('slot_templates_tables', 1, [dict(key='k')]),
                     r'db\slot_templates_tables\wh3pt_town_tiers': encode('slot_templates_tables', version, [dict(key='k')])}
            with self.assertRaisesRegex(ValueError, '主键|版本'):
                merge_generated_tables(files)
