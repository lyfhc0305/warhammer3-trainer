import lzma
from pathlib import Path
import struct
import tempfile
import unittest

from elite_save import compatible_save_copy, length_bytes, unpack_campaign, reserve_keys
from database import encode
from pack_io import write_pack


def sample_save(path, pool_version=6, padding=b'', strip_end=False, size_delta=0):
    names = ('CAMPAIGN_SAVE_GAME', 'SAVE_GAME_HEADER', 'CAMPAIGN_ENV', 'CAMPAIGN_MODEL',
             'WORLD', 'FACTION_ARRAY', 'FACTION', 'FACTION_MERCENARY_POOL', 'MERCENARY_POOL',
             'MERCENARY_POOL_UNIT_ARRAY', 'COMPRESSED_DATA', 'COMPRESSED_DATA_INFO')

    def record(name, body, count=None, version=0):
        tag = 0xa0 if count is None else 0xe0
        head = struct.pack('<BHB', tag, names.index(name), version)
        return head + length_bytes(len(body)) + (length_bytes(count) if count is not None else b'') + body

    def string_table(values, encoding):
        result = struct.pack('<I', len(values))
        for i, text in enumerate(values):
            value = text.encode(encoding)
            result += struct.pack('<I', len(text)) + value + struct.pack('<I', i)
        return result

    def document(parts):
        tree = record('CAMPAIGN_SAVE_GAME', parts)
        name_table = b''.join(struct.pack('<H', len(n)) + n.encode() for n in names)
        return (struct.pack('<4I', 0xabcb, 0, 1234, 16 + len(tree)) + tree
                + struct.pack('<H', len(names)) + name_table
                + string_table(['战役'], 'utf-16-le') + string_table(['player', 'other'], 'utf-8'))

    def faction(index):
        pool = record('MERCENARY_POOL_UNIT_ARRAY', b'', 0, pool_version)
        pool = record('FACTION_MERCENARY_POOL', record('MERCENARY_POOL', pool))
        f = record('FACTION', b'\x15\x0f' + struct.pack('<I', index) + pool)
        return length_bytes(len(f)) + f

    header = record('SAVE_GAME_HEADER', b'\x0f\0\0\0\0' + b'\x14' * 10 + b'\x0e\0\0\0\0')
    state = record('FACTION_ARRAY', faction(1) + faction(0), 2)
    for name in ('WORLD', 'CAMPAIGN_MODEL', 'CAMPAIGN_ENV'):
        state = record(name, state)
    inner = document(header + state)
    compressed = lzma.compress(inner + padding, format=lzma.FORMAT_ALONE)
    if strip_end:
        compressed = compressed[:-5]
    stream = b'\x46' + length_bytes(len(compressed) - 13) + compressed[13:]
    info = record('COMPRESSED_DATA_INFO', b'\x08' + struct.pack('<I', len(inner) + size_delta) + b'\x46\x05' + compressed[:5])
    path.write_bytes(document(header + record('COMPRESSED_DATA', stream + info)))


class TestEliteSave(unittest.TestCase):
    def test_markerless_one_byte_padding_and_invalid_lengths(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / 'old.save'
            sample_save(p, padding=b'\0', strip_end=True)
            outer, campaign, *_ = unpack_campaign(p.read_bytes())
            self.assertEqual(outer.header()[0], campaign.header()[0])
            for options in (dict(padding=b'\0'), dict(padding=b'\0\0', strip_end=True), dict(size_delta=1)):
                sample_save(p, **options)
                with self.assertRaisesRegex(ValueError, '长度不匹配'):
                    unpack_campaign(p.read_bytes())

    def test_v4_additional_eligible_keys_keep_one_suffix_and_source_intact(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / 'old.123.save'
            sample_save(p, pool_version=4)
            first, _ = compatible_save_copy(p, ['wh3pt_ror_a'])
            before = first.read_bytes()
            second, n = compatible_save_copy(first, ['wh3pt_ror_a','wh3pt_ror_b'])
            self.assertEqual((n, second.name.count('（精英兼容）')), (1, 1))
            self.assertEqual(first.read_bytes(), before)
            inner = unpack_campaign(second.read_bytes())[1]
            self.assertEqual(inner.player_pool('player').count, 2)
            self.assertEqual(compatible_save_copy(second, ['wh3pt_ror_a','wh3pt_ror_b']), (second, 0))

    def test_only_explicitly_owned_original_units_are_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            pack = Path(temp) / 'test.pack'
            table = 'mercenary_unit_groups_tables'
            import database
            v = max(map(int, database.SCHEMA[table]))
            rows = [dict(key='wh3pt_ror_'+key, unit_record='wh3pt_ror_'+key, max_count=0) for key in ('a','b')]
            pack.write_bytes(write_pack({f'db\\{table}\\wh3pt_native_ror': encode(table,v,rows)}))
            self.assertEqual(reserve_keys(pack, ['b']), ['wh3pt_ror_b'])
            self.assertEqual(reserve_keys(pack, []), [])

    def test_player_only_copy_and_repeat_with_existing_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / '战役.123.save'
            sample_save(source)
            original = source.read_bytes()
            keys = [f'wh3pt_ror_unit_{i}' for i in range(135)]
            copy, count = compatible_save_copy(source, keys)
            self.assertEqual(count, 135)
            self.assertEqual(copy.name, '战役（精英兼容）.123.save')
            outer, inner, *_ = unpack_campaign(copy.read_bytes())
            self.assertEqual(outer.string(outer.header()[1]), '战役（精英兼容）')
            self.assertEqual(inner.string(inner.header()[1]), '战役（精英兼容）')
            self.assertEqual(inner.player_pool('other').count, 0)
            rows = [list(inner.children(row)) for row in inner.children(inner.player_pool('player'))]
            self.assertEqual([inner.string(row[0]) for row in rows], sorted(keys))
            self.assertEqual([inner.uint(row[7]) for row in rows], list(range(135)))
            for row in rows:
                self.assertEqual(inner.string(row[0]), inner.string(row[12]))
                self.assertEqual([inner.string(f) for f in row[8:11]], ['', '', ''])
                self.assertEqual((row[2].tag, inner.uint(row[4]), inner.uint(row[6])), (0x1d, 0, 0))
            self.assertEqual(compatible_save_copy(copy, keys), (copy, 0))
            self.assertEqual(compatible_save_copy(source, keys), (copy, 135))
            copy.write_bytes(b'existing file to preserve')
            other, _ = compatible_save_copy(source, keys)
            self.assertNotEqual(copy, other)
            self.assertEqual(copy.read_bytes(), b'existing file to preserve')
            self.assertEqual(source.read_bytes(), original)

    def test_unknown_pool_version_stops_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'legacy.save'
            sample_save(source, pool_version=42)
            with self.assertRaisesRegex(ValueError, '招募池版本'):
                compatible_save_copy(source, ['wh3pt_ror_test'])
            self.assertEqual(list(source.parent.iterdir()), [source])
