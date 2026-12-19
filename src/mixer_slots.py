"""Local, single-player MIXER slot integration. Never used by the Workshop builder."""
from dataclasses import dataclass
import hashlib
import json
import lzma
from pathlib import Path
import struct

from database import decode
from elite_mods import discover_enabled
from elite_save import check, length_bytes, unpack_campaign
from game_compat import MANIFEST, seal_manifest
from pack_io import read_pack, write_pack
import slot_expansion as slots
import town_tiers_addon as towns

MAPS = {f'campaigns\\{c}\\startpos.esf': c for c in ('wh3_main_combi', 'wh3_main_chaos')}
PRIVATE = {slots.MAJOR, slots.MINOR}
NAME = '!b_mixer.pack'
WORKSHOP_ID = '2859968660'
EXPANDED_NAME = '!cr_immortal_empires_expanded.pack'
EXPANDED_ID = '3007996493'
EMPIRES = r'campaigns\wh3_main_combi\startpos.esf'
EXPANDED = r'campaigns\cr_combi_expanded\startpos.esf'


@dataclass(frozen=True)
class Mixer:
    path: Path
    digest: str
    expanded: Path | None = None
    expanded_digest: str | None = None

    @property
    def label(self):
        return 'MIXER + IEE' if self.expanded else 'MIXER'

    @property
    def identity(self):
        return {'expected_sha256': self.digest, 'iee_sha256': self.expanded_digest}


def file_digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def resolve(game, selection=None):
    """Use one actual launch profile. A subscription alone never selects MIXER."""
    enabled = selection or discover_enabled(game)
    problems = [s for s in enabled.issues if NAME in s.casefold() or WORKSHOP_ID in s
                or s.startswith('无法读取启用清单')]
    check(not problems, '无法确认 MIXER 的启用状态，请保存模组清单后重试。' + '；'.join(problems))
    matches = [p for p in enabled.paths if p.name.casefold() == NAME or p.parent.name == WORKSHOP_ID]
    if not matches:
        return None
    check(not any(EXPANDED_NAME in s.casefold() or EXPANDED_ID in s for s in enabled.issues),
          '无法读取已启用的 IEE 扩展地图，请核对模组清单')
    check(len(matches) == 1, '检测到多个已启用的 MIXER，请只保留一份')
    mixer = matches[0]
    variants = [p for p in enabled.paths if p.name.casefold() == EXPANDED_NAME or p.parent.name == EXPANDED_ID]
    check(len(variants) <= 1, '检测到多个 IEE 地图包，请只保留一份')
    expanded = variants[0] if variants else None
    for path in enabled.paths:
        names = set()
        def inspect(name):
            name = name.casefold()
            if name in MAPS or name == EXPANDED:
                names.add(name)
            return False
        try:
            read_pack(path, inspect, mod_scan=True)
        except (OSError, ValueError, struct.error) as exc:
            raise ValueError(f'MIXER 兼容检查无法读取 {path.name}，请核对模组文件') from exc
        if path == mixer:
            check(set(MAPS).issubset(names), '已启用的 MIXER 缺少超凡帝国或混沌魔域地图')
        elif path == expanded:
            check(names == {EMPIRES, EXPANDED}, 'IEE 地图结构已变化，需要重新核对兼容性')
        elif names:
            raise ValueError(f'{path.name} 也替换了战役地图，无法确认 MIXER 玩家专属扩容')
    return Mixer(mixer, file_digest(mixer), expanded, file_digest(expanded) if expanded else None)


def mismatch(manifest, source):
    """Changing the enabled map set or updating either source requires new maps."""
    record = manifest.get('mixer_compat')
    if source is None:
        return 'MIXER 已停用，需重新安装原版地图扩容' if record is not None else ''
    if record is None:
        return 'MIXER 已启用，需重新安装玩家专属兼容版'
    if not isinstance(record, dict) or record.get('expected_sha256') != source.digest:
        return 'MIXER 已更新，需重新生成兼容地图'
    if record.get('iee_sha256') != source.expanded_digest:
        return 'MIXER 的 IEE 扩展地图已切换或更新，需重新生成兼容地图'
    return ''


def check_mode(game, manifest):
    if 'slots' in ((manifest or {}).get('addons') or {}).get('enabled', []):
        reason = mismatch(manifest, resolve(game))
        check(not reason, reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def records(files, table):
    prefix = f'db\\{table}\\'.casefold()
    for name, blob in files.items():
        if name.casefold().startswith(prefix):
            yield from decode(table, blob)[1]


def regions(edit):
    doc = edit.doc
    seen = set()
    root = doc.child(doc.child(edit.world, 'REGION_MANAGER'), 'REGIONS_ARRAY')
    for item in doc.children(root):
        region = doc.child(item, 'REGION')
        key = doc.string(edit.fields(region)[1])
        check(key and key not in seen, '地区标识不存在或重复')
        seen.add(key)
        group = doc.child(doc.child(region, 'REGION_SLOT_MANAGER'), 'REGION_SLOT_ARRAY')
        rows = [doc.child(entry, 'REGION_SLOT') for entry in doc.children(group)]
        check(len(rows) == group.count, '槽位数量不符')
        yield key, rows


def plans(trainer_map, campaign):
    # Read the validated private positions for this exact trainer, not the
    # physical tail of MIXER's much longer array. Ports count towards the configured total.
    doc = unpack_campaign(trainer_map, slots.START)[1]
    edit = slots.Expansion(doc)
    check(edit.campaign == campaign, '修改器地图标识不符')
    result = {}
    for key, rows in regions(edit):
        templates = [doc.string(edit.fields(r)[3]) for r in rows]
        result[key] = {i: t for i, t in enumerate(templates) if t in PRIVATE}
    return result


def generic_routes(game, source):
    # Some special regions also support generic chains, even when their
    # physical capacity differs. Numas admits both paths. The Moot has
    # eight physical slots for a minor route. Do not infer access from size.
    routes = {}
    groups = {'wh3_main_primary_core_generic_minor': slots.MINOR,
              'wh3_main_primary_core_generic_major': slots.MAJOR}
    prefix = ('db\\' + towns.TEMPLATES + '\\').casefold()
    for p in (game / 'data/db.pack', source.path, source.expanded):
        if not p:
            continue
        selected = read_pack(p, lambda n: n.casefold().startswith(prefix), mod_scan=True)
        for row in records(selected, towns.TEMPLATES):
            name = row['chain_set'] or ''
            if p == source.expanded and name.startswith('wh3_') and not row['remove']:
                if '_special_fort_' in name:
                    routes.setdefault(row['slot_template'], set())
                elif '_major' in name:
                    groups[name] = slots.MAJOR
                elif '_minor' in name:
                    groups[name] = slots.MINOR
            if name in groups:
                if row['remove']:
                    routes.get(row['slot_template'], set()).discard(groups[name])
                else:
                    routes.setdefault(row['slot_template'], set()).add(groups[name])
    return routes


def require_empty(edit, row, key, index):
    doc = edit.doc
    fields = edit.fields(row)
    reason = f'无法安全接管 {key} 第 {index+1} 格'
    check(index >= 4 and row.version == 1 and len(fields) == 14, reason)
    check(doc.string(fields[2]) == f'{key}:{index}' and doc.string(fields[4]) == 'secondary'
          and fields[12].tag == fields[13].tag == 19, reason)
    m = edit.fields(fields[1])
    # Empty slots have no building record. The sixth field is a separate
    # boolean, constant within each settlement, which must survive unchanged.
    check(fields[1].name == 'REGION_BUILDING_MANAGER' and len(m) == 8 and m[5].tag in (18, 19)
          and [i.tag for i in m] == [22, 19, 15, 20, 19, m[5].tag, 19, 15]
          and doc.uint(m[0]) == 4 and doc.string(m[2]) == doc.string(m[7]) == '', reason)
    return fields[3]


def protected(raw):
    outer, doc, *_ = unpack_campaign(raw, slots.START)
    edit = slots.Expansion(doc)
    def digest(d, n):
        return sha(memoryview(d.data)[n.start:n.end])
    factions = doc.child(edit.world, 'FACTION_ARRAY')
    return {
        'factions': factions.count,
        'faction_records': digest(doc, factions),
        'ai_factions': digest(doc, doc.child(edit.ai, 'CAI_WORLD_FACTIONS')),
        'setup': digest(doc, doc.child(doc.child(doc.root, 'CAMPAIGN_ENV'), 'CAMPAIGN_SETUP')),
        'preopen': digest(outer, outer.child(outer.root, 'CAMPAIGN_PREOPEN_MAP_INFO')),
        'header': digest(outer, outer.child(outer.root, 'SAVE_GAME_HEADER')),
    }

def merge_map(trainer_map, mixer_map, campaign, routes, capital, minor):
    expanded_world = campaign == slots.EXPANDED
    plan = plans(trainer_map, 'wh3_main_combi' if expanded_world else campaign)
    capital, minor = slots.targets(capital, minor)
    before = protected(mixer_map)
    # Most towns have ample space. Use the existing, validated CAI/slot
    # allocator only where MIXER retained a smaller layout.
    expanded, additions = slots.expand(mixer_map, capital, minor, campaign=campaign)
    outer, doc, stream, size, filters = unpack_campaign(expanded, slots.START)
    edit = slots.Expansion(doc)
    changed = 0
    seen = set()
    for key, rows in regions(edit):
        seen.add(key)
        if key not in plan and expanded_world and key.startswith('cr_combi_region_'):
            check(rows, 'IEE 新地区缺少主建筑')
            primary = doc.string(edit.fields(rows[0])[3])
            check(primary in routes, 'IEE 新地区的建筑路线无法确认：' + key)
            plan[key] = {}
        check(key in plan, 'MIXER 出现未识别地区')
        if not rows:
            check(not plan[key], 'MIXER 城镇缺少建筑记录')
            continue
        primary = doc.string(edit.fields(rows[0])[3])
        # On a shared route the original private template has precedence.
        # Use a fixed order for the remainder, including targets above eight.
        for template, start, stop in ((slots.MINOR, 4, minor), (slots.MAJOR, 8, capital)):
            if template in routes.get(primary, ()):
                for i in range(start, stop):
                    plan[key].setdefault(i, template)
        count = 0
        for i, template in plan[key].items():
            check(i < len(rows), 'MIXER 预留格不足')
            field = require_empty(edit, rows[i], key, i)
            if doc.string(field) in PRIVATE:
                check(doc.string(field) == template, '扩容模板不匹配')
                count += 1
            else:
                doc.replace(field, doc.string_field(template, field.tag))
                changed += 1
        check(count == additions.get(key, 0), '新增位置和原扩容计划不符')
    check(seen == set(plan), 'MIXER 地区集合异常')
    if not changed and not additions:
        return None, dict(before, regions=len(plan), reserved=0, extended_regions=0,
                          appended=0, total=0, map_sha256=None)
    raw = doc.serialize()
    fast = dict(filters[0], mode=lzma.MODE_FAST, mf=lzma.MF_HC3, nice_len=32)
    compressed = lzma.compress(raw, format=lzma.FORMAT_RAW, filters=[fast])
    outer.replace(stream, b'\x46' + length_bytes(len(compressed)) + compressed)
    outer.replace(size, slots.uint(len(raw)))
    output = outer.serialize()
    del doc, outer, edit, stream, size, expanded
    check(protected(output) == before, 'MIXER 派系或战役信息变化')
    final = unpack_campaign(output, slots.START)[1]
    verified = slots.Expansion(final)
    check(final.data == raw and not verified.apply(capital, minor), '地图回读或 AI 槽位索引校验失败')
    for key, rows in regions(verified):
        assigned = {}
        for i, row in enumerate(rows):
            template = final.string(verified.fields(row)[3])
            if template in PRIVATE:
                require_empty(verified, row, key, i)
                assigned[i] = template
        check(assigned == plan[key], '专用槽位分布不一致')
    return output, dict(before, regions=len(plan), reserved=changed,
                        extended_regions=len(additions), appended=sum(additions.values()),
                        total=changed + sum(additions.values()), map_sha256=sha(output))


def adapt(game, source, payload):
    """Only overlay two validated maps; keep all generated DB rows and Lua locks."""
    from build_ingame import _unpack
    game = Path(game)
    files = _unpack(payload)
    manifest = json.loads(files[MANIFEST])
    values = manifest['addons']['values']
    capital, minor = slots.targets(values['capital_slots'], values['minor_slots'])
    maps = {k.casefold(): v for k, v in read_pack(
        source.path, lambda n: n.casefold() in MAPS, mod_scan=True).items()}
    check(set(maps) == set(MAPS), 'MIXER 兼容地图读取不完整')
    if source.expanded:
        iee = {k.casefold(): v for k, v in read_pack(
            source.expanded, lambda n: n.casefold() in (EMPIRES, EXPANDED), mod_scan=True).items()}
        check(iee[EMPIRES] == iee[EXPANDED], 'IEE 的两个开局地图不一致，已停止合并')
        maps[EMPIRES] = iee[EMPIRES]
    routes = generic_routes(game, source)
    stats = {}
    for path, campaign in MAPS.items():
        original = files.get(path)
        if original is None:
            original = (game / 'data' / path.replace('\\', '/')).read_bytes()
        if source.expanded and path == EMPIRES:
            campaign = slots.EXPANDED
        merged, stats[campaign] = merge_map(original, maps[path], campaign, routes, capital, minor)
        if merged is None:
            files.pop(path, None)
        else:
            files[path] = merged
            if campaign == slots.EXPANDED:
                files[EXPANDED] = merged
    manifest['mixer_compat'] = dict(source.identity, campaigns=stats)
    files[MANIFEST] = json.dumps(manifest).encode('utf8')
    seal_manifest(files)
    return write_pack(files, compress=True)
