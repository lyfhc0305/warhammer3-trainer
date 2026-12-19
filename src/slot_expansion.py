"""Append native settlement slots to WH3 start positions or a separate save copy."""
import hashlib
import lzma
import os
from pathlib import Path
import re
import tempfile

from elite_save import check, length_bytes, u32, unpack_campaign
from trainer_core import running

CAMPAIGNS = ('wh3_main_combi', 'wh3_main_chaos', 'wh3_main_prologue')
EXPANDED = 'cr_combi_expanded'
MAJOR, MINOR = 'wh3pt_slots_major', 'wh3pt_slots_minor'
START, SAVE = 'CAMPAIGN_STARTPOS', 'CAMPAIGN_SAVE_GAME'


def targets(capital=10, minor=6):
    check(all(not isinstance(x, bool) and int(x) == x and 4 <= x <= 16
              for x in (capital, minor)), '城镇目标格数必须是 4 到 16 的整数')
    return int(capital), int(minor)


def uint(x):
    return b'\x08' + u32(x)


def integers(field, doc):
    width = {0x48: 4, 0x56: 1, 0x57: 2, 0x58: 3}.get(field.tag)
    check(width and (field.end - field.body) % width == 0, '战役索引数组格式不匹配')
    return [int.from_bytes(doc.data[i:i+width], 'big' if width == 3 else 'little')
            for i in range(field.body, field.end, width)]


class Expansion:
    def __init__(self, doc):
        self.doc = doc
        self.player_id = None
        self._region_fields = None
        env = doc.child(doc.root, 'CAMPAIGN_ENV')
        self.model = doc.child(env, 'CAMPAIGN_MODEL')
        self.world = doc.child(self.model, 'WORLD')
        self.campaign = doc.string(self.fields(doc.child(env, 'CAMPAIGN_SETUP'))[0])
        check(self.campaign in CAMPAIGNS or (self.campaign == EXPANDED and doc.root.name == START),
              '旧档扩容仅支持原版地图，扩展地图请新开战役')
        self.cai = doc.child(self.model, 'CAI_INTERFACE')
        self.ai = doc.child(self.cai, 'CAI_WORLD')

    def fields(self, node):
        # Cloning and validation inspect the same immutable ESF records many
        # times. Keep only one region's parsed fields per worker.
        if self._region_fields is None:
            return list(self.doc.children(node))
        if node.start not in self._region_fields:
            self._region_fields[node.start] = list(self.doc.children(node))
        return self._region_fields[node.start]

    def raw(self, n):
        return bytes(self.doc.data[n.start:n.end])

    def wrap(self, n, body, count=None):
        header = bytes(self.doc.data[n.start:n.prefix_end]) + length_bytes(len(body))
        return header + (length_bytes(count) if count is not None else b'') + body

    def clone(self, n, edits):
        parts = [self.raw(i) for i in self.fields(n)]
        for index, raw in edits.items():
            parts[index] = raw
        return self.wrap(n, b''.join(parts), n.count)

    def append(self, n, extra):
        body = bytes(self.doc.data[n.body:n.end]) + b''.join(extra)
        return self.wrap(n, body, n.count + len(extra))

    def check_player(self, faction):
        d = self.doc
        humans = integers(self.fields(d.child(self.model, 'HUMAN_FACTIONS'))[0], d)
        check(len(humans) == 1, '仅支持单人存档')
        for entry in d.children(d.child(self.world, 'FACTION_ARRAY')):
            fields = d.children(d.child(entry, 'FACTION'))
            if d.uint(next(fields)) == humans[0]:
                check(d.string(next(fields)) == faction, '存档玩家与派系不匹配')
                ids = [d.uint(next(d.children(d.child(i, 'CAI_BDI_COMPONENT'))))
                       for i in d.children(d.child(self.ai, 'CAI_WORLD_FACTIONS'))
                       if d.uint(self.fields(d.child(i, 'CAI_FACTION'))[6]) == humans[0]]
                check(len(ids) == 1, '玩家的战役归属索引不明确')
                self.player_id = ids[0]
                return
        raise ValueError('未找到存档玩家')

    def map_slots(self, region, count, delta, activate):
        d = self.doc
        sm = d.child(d.child(region, 'SETTLEMENT'), 'SETTLEMENT_EXPANSION_MANAGER')
        layout = d.child(sm, 'SETTLEMENT_EXPANSION_MAP_DATA')
        second = d.child(layout, 'SECONDARY_SLOT_ARRAY')
        base = count - second.count
        check(base in (1, 2) and second.count > 0, '不支持该城镇地图布局')
        fixed = self.fields(layout)[1:1+base]
        entries = self.fields(second)
        records = fixed + [d.child(i, 'SLOT_MAP_DATA') for i in entries]
        start = second.count + 2  # Map index one is reserved for the port even inland.
        old = set(range(start)) - ({1} if base == 1 else set())
        new = list(range(start, start + delta))
        before = sum(1 << i for i in old)
        after = before + sum(1 << i for i in new)
        check({d.uint(self.fields(r)[0]) for r in records} == old, '原有地图建筑槽索引不匹配')
        for record in records:
            fields = self.fields(record)
            bit = 1 << d.uint(fields[0])
            check(d.uint(fields[-1]) == before ^ bit, '原有地图建筑槽掩码不匹配')
            if delta and record in fixed:
                d.replace(fields[-1], uint(after ^ bit))
        if delta:
            extra = [self.wrap(entries[-1], self.clone(records[-1], {0: uint(i), -1: uint(after ^ (1 << i))}))
                     for i in new]
            # Existing masks and new items belong to the same array.
            parts = [self.wrap(entry, self.clone(r, {-1: uint(after ^ (1 << d.uint(self.fields(r)[0])))}))
                     for entry, r in zip(entries, records[base:])]
            d.replace(second, self.wrap(second, b''.join(parts + extra), second.count + delta))
        live = d.child(sm, 'SLOTS_ARRAY')
        steps = d.child(sm, 'SLOT_EXPANSION_ARRAY')
        if not live.count and not steps.count:
            return
        rows, stages = self.fields(live), self.fields(steps)
        check(len(stages) == second.count and len(rows) == count and
              {d.uint(self.fields(i)[0]) for i in rows} == old, '旧档城镇扩建记录不匹配')
        info = d.child(stages[-1], 'SETTLEMENT_EXPANSION_INFO')
        active, walls, removed = self.fields(info)
        check(active.name == 'ACTIVE_SLOTS_ARRAY' and
              {d.uint(self.fields(i)[0]) for i in self.fields(active)} == old, '旧档激活槽索引不匹配')
        if not delta:
            return
        slot = d.child(rows[-1], 'SETTLEMENT_EXPANSION_SLOT')
        live_rows = []
        for j, i in enumerate(new):
            name = f'{activate}:{count+j}' if activate else ''
            value = self.wrap(slot, d.string_field(name) + uint(0))
            live_rows.append(self.wrap(rows[-1], uint(i) + value))
        d.replace(live, self.append(live, live_rows))
        additions, ids = [], []
        for i in new:
            ids.append(self.wrap(rows[-1], uint(i)))
            step = self.append(active, ids) + self.wrap(walls, b'', 0) + self.wrap(removed, b'', 0)
            additions.append(self.wrap(stages[-1], self.wrap(info, step)))
        d.replace(steps, self.append(steps, additions))

    def ai_slot(self, entry, native_id, bdi_id, owner):
        prop, component, slot = self.fields(entry)
        check(component.name == 'CAI_BDI_COMPONENT' and slot.name == 'CAI_BUILDING_SLOT'
              and len(self.fields(component)) == 9 and len(self.fields(slot)) == 7, 'AI 建筑索引格式不匹配')
        component_data = self.clone(component, {0: uint(bdi_id), 1: b'\x21' + u32(0),
                                    6: b'\x48\x00', 7: self.wrap(self.fields(component)[7], b'', 0),
                                    8: b'\x48\x00'})
        slot_data = self.wrap(slot, uint(native_id) + uint(0)*3 + uint(owner) + uint(0)*2)
        return self.wrap(entry, self.raw(prop) + component_data + slot_data)

    def apply(self, capital, minor):
        d = self.doc
        provinces = d.child(d.child(d.child(self.model, 'CAMPAIGN_MAP_DATA'), 'PROVINCES_DATA'),
                            'PROVINCE_DATA_ARRAY')
        capitals = {d.string(self.fields(d.child(i, 'PROVINCE_DATA'))[2]) for i in d.children(provinces)}
        queue = self.fields(d.child(self.model, 'CAMPAIGN_COMMAND_QUEUE_INDEX_TABLES'))[3]
        pool = self.fields(d.child(self.cai, 'CAI_CENTRAL_BDI_POOL'))[0]
        native, bdi = d.uint(queue), d.uint(pool) + 1
        settlements, links, added = {}, {}, []

        def component_id(entry):
            return d.uint(next(d.children(d.child(entry, 'CAI_BDI_COMPONENT'))))

        for entry in d.children(d.child(self.ai, 'CAI_WORLD_SETTLEMENTS')):
            fields = self.fields(d.child(entry, 'CAI_SETTLEMENT'))
            faction = d.uint(next(d.children(d.child(entry, 'OWNED_DIRECT'))))
            settlements[d.uint(fields[2])] = (component_id(entry), fields[0], faction)
        ai_slots = d.child(self.ai, 'CAI_WORLD_BUILDING_SLOTS')
        for entry in d.children(ai_slots):
            fields = self.fields(d.child(entry, 'CAI_BUILDING_SLOT'))
            key = d.uint(fields[0])
            if key:
                check(key not in links, '重复的 AI 建筑槽')
                links[key] = (component_id(entry), d.uint(fields[4]), entry)
        check(links and max(links) < native and max(v[0] for v in links.values()) < bdi, '建筑槽分配器异常')
        result = {}
        regions = d.child(d.child(self.world, 'REGION_MANAGER'), 'REGIONS_ARRAY')
        for item in d.children(regions):
            self._region_fields = {}
            region = d.child(item, 'REGION')
            fields = d.children(region)
            index, key = d.uint(next(fields)), d.string(next(fields))
            slots = d.child(d.child(region, 'REGION_SLOT_MANAGER'), 'REGION_SLOT_ARRAY')
            rows = self.fields(slots)
            count = len(rows)
            if count <= 2:
                continue
            records = [d.child(i, 'REGION_SLOT') for i in rows]
            primary = d.string(self.fields(records[0])[3])
            if primary in ('wh3_main_cth_bastion_primary', 'wh_dlc05_elf_major_primary_oak_of_ages'):
                continue
            limit, template = (capital, MAJOR) if key in capitals and '_minor_primary' not in primary else (minor, MINOR)
            delta = max(0, limit - count)
            owner, ref, faction = settlements[index]
            ids = integers(ref, d)
            last = records[-1]
            tail = self.fields(last)
            check(last.version == 1 and len(tail) == 14 and d.string(tail[4]) == 'secondary',
                  '不支持的副建筑槽：' + key)
            refs = [links[d.uint(self.fields(n)[0])] for n in records]
            check([x[0] for x in refs] == ids and all(x[1] == owner for x in refs), 'AI 槽位关联异常：' + key)
            # An existing, fully unlocked settlement may have no further upgrade
            # to refresh its active flags (including AI ones confederated later).
            # Pair those flags with map IDs; town_tiers.lua still restricts AI.
            activate = self.player_id is not None and all(self.fields(r)[13].tag == 18 for r in records)
            self.map_slots(region, count, delta, key if activate else None)
            if not delta:
                continue
            check(tail[1].name == 'REGION_BUILDING_MANAGER', '不支持的建筑管理器结构：' + key)
            flag_byte = b'\x13'
            for rec in records:
                rm = self.fields(self.fields(rec)[1])
                if len(rm) == 8 and rm[5].tag in (18, 19):
                    flag_byte = bytes([rm[5].tag])
                    break
            empty = self.wrap(tail[1], b'\x16\x04\x13' + d.string_field('') + b'\x14\x13' + flag_byte + b'\x13' + d.string_field(''))
            extra = []
            for j in range(delta):
                clone = self.clone(last, {0: uint(native), 1: empty, 2: d.string_field(f'{key}:{count+j}'),
                                         3: d.string_field(template), 12: b'\x13', 13: b'\x12' if activate else b'\x13'})
                extra.append(self.wrap(rows[-1], clone))
                added.append(self.ai_slot(refs[-1][2], native, bdi, owner))
                ids.append(bdi)
                native += 1
                bdi += 1
            d.replace(slots, self.append(slots, extra))
            d.replace(ref, b'\x48' + length_bytes(4*len(ids)) + b''.join(map(u32, ids)))
            result[key] = delta
        self._region_fields = None
        if added:
            d.replace(queue, uint(native))
            d.replace(pool, uint(bdi))
            d.replace(ai_slots, self.append(ai_slots, added))
        return result


def expand(blob, capital, minor, *, campaign=None, label=None):
    capital, minor = targets(capital, minor)
    kind = START if campaign else SAVE
    outer, doc, stream, size, filters = unpack_campaign(blob, kind)
    edit = Expansion(doc)
    if campaign:
        check(edit.campaign == campaign, '初始地图与战役不匹配')
    else:
        # A vanilla pass must never rewrite the reserved or occupied slots of a
        # MIXER campaign after its owner changes the active mod profile.
        check(not any(key.startswith(('mixer_ime_', 'mixer_roc_')) for key in doc.tables[15][3]),
              '存档包含 MIXER 地图，请保留原模组组合，已跳过原版扩容')
        player, name = outer.header()
        inside, inner_name = doc.header()
        check(player == inside, '存档内外层玩家不一致')
        edit.check_player(player)
        if label is None:
            label = outer.string(name)
            check(label and doc.string(inner_name) == label, '存档内外层名称不一致，请手动生成副本')
        else:
            check(label, '缺少副本名称')
            for layer, field in ((outer, name), (doc, inner_name)):
                layer.replace(field, layer.string_field(label, field.tag))
    changes = edit.apply(capital, minor)
    if not changes:
        return blob, changes
    raw = doc.serialize()
    del doc, edit
    fast = dict(filters[0], mode=lzma.MODE_FAST, mf=lzma.MF_HC3, nice_len=32)
    encoded = lzma.compress(raw, format=lzma.FORMAT_RAW, filters=[fast])
    outer.replace(stream, b'\x46' + length_bytes(len(encoded)) + encoded)
    outer.replace(size, uint(len(raw)))
    result = outer.serialize()
    header, verified, *_ = unpack_campaign(result, kind)
    check(verified.data == raw and not Expansion(verified).apply(capital, minor), '扩容回读校验失败')
    if not campaign:
        check(header.string(header.header()[1]) == verified.string(verified.header()[1]) == label,
              '扩容副本名称校验失败')
    return result, changes


def start_positions(game, capital, minor):
    files, hashes = {}, {}
    for campaign in CAMPAIGNS:
        name = f'campaigns\\{campaign}\\startpos.esf'
        raw = (Path(game) / 'data' / name.replace('\\', '/')).read_bytes()
        hashes[campaign] = hashlib.sha256(raw).hexdigest()
        result, changes = expand(raw, capital, minor, campaign=campaign)
        if changes:
            files[name] = result
    return files, hashes


def expanded_copy(source, capital, minor):
    import time
    source = Path(source)
    check(not running(), '请先退出游戏，再生成扩容副本')
    check(not source.is_symlink() and source.is_file(), '请选择普通的单人战役存档文件')
    check(source.suffix.lower() == '.save', '请选择单人战役的 .save 文件')
    capital, minor = targets(capital, minor)
    suffix = re.search(r'(\.\d+)?\.save$', source.name, re.I).group()
    stem = re.sub(r'(?:（扩容\d+-\d+）(?: \d+)?)+$', '', source.name[:-len(suffix)])
    base = f'{stem}（扩容{capital}-{minor}）'
    label = base
    index = 1
    while (target := source.with_name(label + suffix)).exists():
        index += 1
        label = f'{base} {index}'
    blob = source.read_bytes()
    result, changes = expand(blob, capital, minor, label=label)
    if not changes:
        return source, 0
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=source.parent, prefix='.wh3pt-', suffix='.tmp', delete=False) as f:
            tmp = Path(f.name)
            f.write(result)
            f.flush()
            os.fsync(f.fileno())
        check(tmp.read_bytes() == result and source.read_bytes() == blob, '副本校验失败或源存档已变化')
        delays = (0.05, 0.1, 0.2, 0.4)
        for attempt, delay in enumerate(delays):
            check(not running(), '游戏已启动，已取消生成扩容副本')
            try:
                if os.name == 'nt':
                    tmp.rename(target)
                else:
                    os.link(tmp, target)
                break
            except PermissionError:
                if attempt == len(delays) - 1:
                    raise
                time.sleep(delay)
        return target, len(changes)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
