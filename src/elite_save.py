"""Seed empty elite slots in a separate single-player campaign save.

WH3 persists the faction mercenary roster in the ESF, including slots with
zero capacity. Loading a changed DB does not rebuild this roster in old saves.
Walk only the paths we edit. All other node bodies and string IDs are copied.
"""
from collections import defaultdict
from dataclasses import dataclass
import lzma
import os
from pathlib import Path
import re
import struct
import tempfile

from database import decode
from pack_io import read_pack
from trainer_core import running


def check(condition, message):
    if not condition:
        raise ValueError(message)


def u32(value):
    return struct.pack('<I', value)


def length_bytes(value):
    parts = [value & 127]
    value >>= 7
    while value:
        parts.append(128 | (value & 127))
        value >>= 7
    return bytes(reversed(parts))


def read_length(data, pos, limit):
    value = 0
    for _ in range(5):
        check(pos < limit, '存档记录长度被截断')
        byte = data[pos]
        pos += 1
        value = value * 128 + (byte & 127)
        if byte < 128:
            return value, pos
    raise ValueError('无效的存档记录长度')


@dataclass(eq=False)
class Node:
    start: int
    prefix_end: int
    body: int
    end: int
    tag: int
    parent: object = None
    name: str = ''
    version: int = 0
    count: int | None = None


# Byte lengths for fixed-width ESF scalar types, including optimized numbers.
WIDTH = {1:1, 2:1, 3:2, 4:4, 5:8, 6:1, 7:2, 8:4, 9:8, 10:4, 11:8,
         12:8, 13:12, 14:4, 15:4, 16:2, 18:0, 19:0, 20:0, 21:0,
         22:1, 23:2, 24:3, 25:0, 26:1, 27:2, 28:3, 29:0, 33:4, 35:1, 36:2, 37:4}


class CampaignESF:
    def __init__(self, data, root_name='CAMPAIGN_SAVE_GAME'):
        self.data = memoryview(data)
        try:
            check(len(data) >= 20 and data[:4] in (b'\xcb\xab\0\0', b'\xca\xab\0\0'), '不支持的战役存档格式')
            self.size_fmt = '<I' if data[0] == 0xcb else '<H'
            self.strings_start = struct.unpack_from('<I', data, 12)[0]
            check(16 < self.strings_start < len(data), '存档索引越界')
            pos = self.strings_start

            def integer(fmt):
                nonlocal pos
                value = struct.unpack_from(fmt, data, pos)[0]
                pos += struct.calcsize(fmt)
                return value

            def string(size, encoding):
                nonlocal pos
                check(pos + size <= len(data), '存档字符串被截断')
                value = bytes(self.data[pos:pos + size]).decode(encoding)
                pos += size
                return value

            self.names = [string(integer('<H'), 'utf-8') for _ in range(integer('<H'))]
            self.tables = {}
            self.next_string_id = {}
            for tag, encoding, width in ((14, 'utf-16-le', 2), (15, 'utf-8', 1)):
                start = pos
                count = integer('<I')
                check(count <= (len(data) - pos) // (4 + struct.calcsize(self.size_fmt)), '存档字符串数量异常')
                ids = {}
                for _ in range(count):
                    value = string(integer(self.size_fmt) * width, encoding)
                    index = integer('<I')
                    check(index not in ids, '存档字符串索引重复')
                    ids[index] = value
                self.tables[tag] = (start, pos, ids, {v:k for k,v in ids.items()}, [])
            self.tail = pos
            self.root = self._node(16, self.strings_start, None)
            check(self.root.end == self.strings_start and self.root.name == root_name,
                  '请选择单人战役存档')
            self.changed = {}
            self.branches = defaultdict(dict)
        except (struct.error, IndexError) as exc:
            self.close()
            raise ValueError('存档格式异常或已损坏') from exc
        except Exception:
            self.close()
            raise

    def close(self):
        if self.data is not None:
            try:
                self.data.release()
            finally:
                self.data = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _node(self, start, limit, parent):
        data = self.data
        tag = data[start]
        pos = start + 1
        name, version, count = '', 0, None
        if tag >= 128:
            if tag & 32 or parent is None:
                name_id, version = struct.unpack_from('<HB', data, pos)
                pos += 3
            else:
                name_id = ((tag & 1) << 8) + data[pos]
                version = (tag >> 1) & 15
                pos += 1
            check(name_id < len(self.names), '存档记录名越界')
            name = self.names[name_id]
        prefix_end = pos
        if tag >= 128 or 0x41 <= tag <= 0x5d:
            size, pos = read_length(data, pos, limit)
            if tag >= 128 and tag & 64:
                count, pos = read_length(data, pos, limit)
        else:
            check(tag in WIDTH, f'无法识别存档字段 0x{tag:02x}')
            size = WIDTH[tag]
        check(pos + size <= limit, '存档子记录越界')
        return Node(start, prefix_end, pos, pos + size, tag, parent, name, version, count)

    def children(self, node):
        pos, items = node.body, 0
        while pos < node.end:
            if node.count is None:
                child = self._node(pos, node.end, node)
            else:
                size, body = read_length(self.data, pos, node.end)
                check(body + size <= node.end, '存档数组项越界')
                child = Node(pos, pos, body, body + size, -1, node)
            yield child
            pos = child.end
            items += 1
        check(node.count is None or items == node.count, '存档数组数量不匹配')

    def child(self, node, name):
        matches = [c for c in self.children(node) if c.name == name]
        check(len(matches) == 1, '缺少或重复的存档记录：' + name)
        return matches[0]

    def string(self, node):
        check(node.tag in self.tables, '存档字符串字段类型不符')
        index = struct.unpack_from('<I', self.data, node.body)[0]
        ids = self.tables[node.tag][2]
        check(index in ids, '存档字符串索引不存在')
        return ids[index]

    def string_field(self, text, tag=15):
        start, end, ids, reverse, added = self.tables[tag]
        if text not in reverse:
            # New IDs are append-only. A large expansion can add thousands.
            if tag not in self.next_string_id:
                self.next_string_id[tag] = max(ids, default=-1) + 1
            index = self.next_string_id[tag]
            self.next_string_id[tag] += 1
            ids[index] = text
            reverse[text] = index
            raw = text.encode('utf-16-le' if tag == 14 else 'utf-8')
            size = len(raw) // (2 if tag == 14 else 1)
            added.append(struct.pack(self.size_fmt, size) + raw + u32(index))
        return bytes([tag]) + u32(reverse[text])

    def uint(self, node):
        if node.tag in (0x14, 0x15):
            return node.tag - 0x14
        check(node.tag in (8, 0x16, 0x17, 0x18), '存档整数字段类型不符')
        return int.from_bytes(self.data[node.body:node.end], 'big' if node.tag == 0x18 else 'little')

    def replace(self, node, raw):
        self.changed[node.start] = raw
        while node.parent is not None:
            self.branches[node.parent.start][node.start] = node
            node = node.parent

    def serialize(self):
        data = self.data

        def parts(node):
            if node.start in self.changed:
                return [self.changed[node.start]]
            children = self.branches.get(node.start)
            if not children:
                return [data[node.start:node.end]]
            body = []
            pos = node.body
            for start, child in sorted(children.items()):
                body.append(data[pos:start])
                body.extend(parts(child))
                pos = child.end
            body.append(data[pos:node.end])
            size = length_bytes(sum(map(len, body)))
            if node.count is not None:
                size += length_bytes(node.count)
            return [data[node.start:node.prefix_end], size, *body]

        tree = parts(self.root)
        tables = []
        pos = self.strings_start
        for start, end, ids, reverse, added in self.tables.values():
            tables.extend((data[pos:start], u32(len(ids)), data[start+4:end], *added))
            pos = end
        return b''.join((data[:12], u32(16 + sum(map(len, tree))), *tree, *tables, data[self.tail:]))

    def header(self):
        fields = list(self.children(self.child(self.root, 'SAVE_GAME_HEADER')))
        check(len(fields) > 11 and fields[0].tag == 15 and fields[11].tag == 14, '存档头缺少派系或存档名')
        return self.string(fields[0]), fields[11]

    def player_pool(self, faction):
        node = self.root
        for name in ('CAMPAIGN_ENV', 'CAMPAIGN_MODEL', 'WORLD', 'FACTION_ARRAY'):
            node = self.child(node, name)
        for entry in self.children(node):
            candidate = self.child(entry, 'FACTION')
            fields = iter(self.children(candidate))
            next(fields)
            if self.string(next(fields)) == faction:
                for name in ('FACTION_MERCENARY_POOL', 'MERCENARY_POOL', 'MERCENARY_POOL_UNIT_ARRAY'):
                    candidate = self.child(candidate, name)
                return candidate
        raise ValueError('内层存档中找不到玩家派系：' + faction)


def reserve_keys(pack, owned_units):
    """Map an explicit list of owned original unit keys to the legacy pack's empty slots."""
    table = 'mercenary_unit_groups_tables'
    name = f'db\\{table}\\wh3pt_native_ror'
    raw = read_pack(pack, lambda n: n == name)
    check(name in raw, '请先安装本版修改器包')
    keys = [r['key'] for r in decode(table, raw[name])[1]
            if r['key'] == r['unit_record'] and r['key'].startswith('wh3pt_ror_') and r['max_count'] == 0]
    check(bool(keys) and len(keys) == len(set(keys)), '修改器精英兵种表不完整')
    eligible = {'wh3pt_ror_' + unit for unit in owned_units}
    return sorted(eligible.intersection(keys))


def seed_pool(doc, faction, keys):
    pool = doc.player_pool(faction)
    check(pool.count is not None and pool.version in (4, 6), f'不支持的招募池版本 v{pool.version}')
    existing, indices = set(), set()
    for entry in doc.children(pool):
        fields = list(doc.children(entry))
        check(len(fields) >= 15 and fields[12].tag == 15, '招募池记录结构不符')
        existing.add(doc.string(fields[0]))
        index = doc.uint(fields[7])
        check(index not in indices, '招募池位置号重复')
        indices.add(index)
    missing = sorted(set(keys) - existing)
    if not missing:
        return 0
    source = doc.string_field('wh3_main_regiments_of_renown_pool')
    empty = doc.string_field('')
    rows = []
    first = max(indices, default=-1) + 1
    for index, key in enumerate(missing, first):
        unit = doc.string_field(key)
        # V6 has a trailing count of scripted-capacity modifiers. Empty slots
        # have zero stock, base/current capacity, replenishment and cooldown.
        # The campaign call registers cross-faction units with three empty
        # restrictions. The owning faction is already identified by this pool.
        row = (unit + source + b'\x1d\x1d\x14\x1d\x14\x08' + u32(index)
               + empty * 3 + b'\x13' + unit + b'\x14\x14')
        if pool.version == 6:
            row += b'\x14'
        rows.append(length_bytes(len(row)) + row)
    body = b''.join([doc.data[pool.body:pool.end], *rows])
    doc.replace(pool, bytes(doc.data[pool.start:pool.prefix_end]) + length_bytes(len(body))
                + length_bytes(pool.count + len(missing)) + body)
    return len(missing)


def unpack_campaign(blob, root_name='CAMPAIGN_SAVE_GAME'):
    outer = CampaignESF(blob, root_name)
    compressed = outer.child(outer.root, 'COMPRESSED_DATA')
    stream, info = list(outer.children(compressed))
    size_node, props = list(outer.children(info))
    check(stream.tag == 0x46 and info.name == 'COMPRESSED_DATA_INFO' and props.tag == 0x46
          and props.end - props.body == 5, '无法识别存档压缩参数')
    size = outer.uint(size_node)
    check(0 < size <= 1024 * 1024**2, '解压后的战役数据超过限制')
    prop = blob[props.body]
    dictionary = int.from_bytes(blob[props.body+1:props.end], 'little')
    check(4096 <= dictionary <= 128 * 1024**2 and prop < 225, '无效的存档压缩字典')
    filters = [dict(id=lzma.FILTER_LZMA1, dict_size=dictionary, lc=prop % 9,
                    lp=prop // 9 % 5, pb=prop // 45)]
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filters)
    # Some CA raw streams have no end marker. The last range-coder byte can
    # yield one padding byte once all input is exhausted.
    inner = decoder.decompress(outer.data[stream.body:stream.end], max_length=size + 2)
    if len(inner) == size + 1 and not decoder.eof and decoder.needs_input:
        inner = memoryview(inner)[:size]
    check(len(inner) == size, '存档解压长度不匹配')
    return outer, CampaignESF(inner, root_name), stream, size_node, filters


def compatible_save_copy(source, keys):
    source = Path(source)
    if running():
        raise ValueError('请先退出游戏，再生成旧版兼容副本')
    check(source.suffix.lower() == '.save', '请选择单人战役的 .save 文件')
    blob = source.read_bytes()
    outer, inner, stream, size_node, filters = unpack_campaign(blob)
    faction, name_node = outer.header()
    inner_faction, inner_name = inner.header()
    check(faction == inner_faction, '内外层玩家派系不一致')
    count = seed_pool(inner, faction, keys)
    if not count:
        return source, 0
    # Keep the game's turn/session suffix. Never replace a user's existing copy.
    def compatible_label(name):
        return re.sub(r'(?:（精英兼容）(?: \d+)?)+$', '', name) + '（精英兼容）'
    label = compatible_label(outer.string(name_node))
    suffix_match = re.search(r'(\.\d+)?\.save$', source.name, re.I)
    suffix = suffix_match.group()
    stem = compatible_label(source.name[:-len(suffix)])
    index = 1
    while True:
        counter = '' if index == 1 else f' {index}'
        target = source.with_name(stem + counter + suffix)
        if target == source:
            index += 1
            continue
        if not target.exists():
            for doc, node in ((inner, inner_name), (outer, name_node)):
                doc.replace(node, doc.string_field(label + counter, node.tag))
            new_inner = inner.serialize()
            break
        # Reuse only a copy of exactly this campaign state. A player may
        # have continued playing and subsequently saved over an older copy.
        try:
            prior, campaign, *_ = unpack_campaign(target.read_bytes())
            if prior.string(prior.header()[1]) == label + counter:
                for doc, node in ((inner, inner_name), (outer, name_node)):
                    doc.replace(node, doc.string_field(label + counter, node.tag))
                new_inner = inner.serialize()
                if campaign.data == new_inner:
                    return target, count
        except (ValueError, OSError, IndexError, struct.error, lzma.LZMAError):
            pass
        index += 1
    del inner, blob
    encoded = lzma.compress(new_inner, format=lzma.FORMAT_RAW, filters=filters)
    outer.replace(stream, b'\x46' + length_bytes(len(encoded)) + encoded)
    outer.replace(size_node, b'\x08' + u32(len(new_inner)))
    result = outer.serialize()
    del outer, encoded
    # Reopen the actual temporary file before atomically publishing it. On
    # Windows rename does not overwrite an existing target, even on a race.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=source.parent, prefix='.wh3pt-', suffix='.tmp', delete=False) as f:
            tmp = Path(f.name)
            f.write(result)
            f.flush()
            os.fsync(f.fileno())
        reopened, verified, *_ = unpack_campaign(tmp.read_bytes())
        check(verified.data == new_inner and reopened.string(reopened.header()[1]) == label + counter
              and seed_pool(verified, faction, keys) == 0, '兼容副本回读校验失败')
        if os.name == 'nt':
            tmp.rename(target)
        else:
            os.link(tmp, target)
        return target, count
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
