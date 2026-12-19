"""Optional, data-only equipment and positive passives for the local preloader."""
from collections import defaultdict
from math import isfinite
import re

import ancillary_data as anc
import elite_safety as safety
import special_buffs as buffs
from database import decode, fields_of
from pack_io import read_pack
from shop_addon import decode_loc, encode_loc
from strategic_data import chinese_labels, native_image_paths, read_labels
from trainer_core import sha

ANC = 'ancillaries_tables'
SETS = 'ancillary_sets_tables'
EFFECT = 'effects_tables'
GRANT = 'effect_bonus_value_unit_ability_junctions_tables'
BUNDLES = 'effect_bundles_tables'
TYPES = 'ancillary_types_tables'
SET_GRANT = 'effect_bonus_value_unit_set_unit_ability_junctions_tables'
SET_ABILITY = 'unit_set_unit_ability_junctions_tables'
GEAR_SOURCES = anc.SOURCE_TABLES | {GRANT, BUNDLES, TYPES, SET_GRANT, SET_ABILITY, 'unit_sets_tables'}
BUFF_SOURCES = buffs.SOURCE_TABLES | {GRANT}
COMBINED_2470 = anc.SOURCE_TABLES | BUFF_SOURCES | {BUNDLES}


def _ability_tables():
    # Use the same ability, projectile and model checks as elite recruitment,
    # without loading recruitment data when only equipment is requested.
    pending, seen = ['unit_abilities'], set()
    while pending:
        table = pending.pop()
        if table in seen:
            continue
        seen.add(table)
        pending.extend(safety.LINKS.get(table, {}).values())
        pending.extend(t for t, (parent, _) in safety.CHILDREN.items() if parent == table)
    return {t + '_tables' for t in seen}


ABILITY_TABLES = _ability_tables()
STOCK_SCOPES = {'character_skill_level_to_effects_junctions_tables', 'trait_level_effects_tables'}
OUTPUT = (buffs.SOURCE_TABLES | {GRANT, ANC, SETS, 'ancillary_info_tables',
          'ancillary_to_effects_tables', 'ancillary_set_ancillary_junctions_tables',
          'ancillary_set_effect_junctions_tables'})
LOC = r'text\db\wh3pt_mod_extras.loc'
ALLOWED = {f'db\\{t}\\wh3pt_mod_extras' for t in OUTPUT} | {LOC}
MAX_ROWS = 4096
KEY = re.compile(r'[A-Za-z0-9_.-]{1,220}')
PREFIXES = ('ancillaries_', 'ancillary_sets_', 'effects_description_', 'unit_abilities_onscreen_name_',
            'ui_text_replacements_localised_text_', 'unit_stat_localisations_onscreen_name_')


def safe_text(value, limit=200):
    return re.sub(r'[\x00-\x1f|{}\[\]~]', ' ', str(value or '')).strip()[:limit]


def _record(row, equipment):
    if equipment:
        fields = [row['id'], row['native_key'], row['label'], row['mod'], row['slot'],
                  row['slot_label'], row['slot_order'], row['rarity'], row['rarity_label'],
                  row['rarity_short'], row['rarity_rank'], row['icon'], row['frame'],
                  row['faction_set'], row['details'][:1400]]
    else:
        fields = [row['id'], row['key'], row['label'], row['mod'], row['group'], row['tags'], row['hint']]
        for k in ('native_phases', 'native_single', 'native_multi', 'native_self', 'aliases'):
            fields.append(','.join(row.get(k, [])))
    line = '|'.join(safe_text(field, 8192) for field in fields) + '|'
    if len(line.encode()) > 16384:
        raise ValueError('装备或 Buff 目录行过长 ' + row['id'])
    return line


def _directory(kind, rows):
    values = [_record(r, kind == 'gear') for r in rows]
    token = sha('\n'.join(values).encode())[:16]
    prefix = 'wh3pt_mod_' + kind
    return [(prefix + '_manifest', f'1|9.0.6|{len(values)}|{token}', False)] + [
        (f'{prefix}_{token}_{i}', v, False) for i, v in enumerate(values, 1)]


def _inputs(game, packs, modules, warnings):
    wanted = set()
    if modules.gear:
        wanted.update(GEAR_SOURCES)
    if modules.buffs:
        wanted.update(BUFF_SOURCES)
    reserved, numeric = set(), {}
    stock, extra, origins = defaultdict(list), defaultdict(list), defaultdict(dict)
    versions, seen, labels, icons = {}, defaultdict(set), {}, set()
    for n, b in read_pack(game / 'data/db.pack', lambda n: n.startswith('db\\')
                          and n.split('\\')[1] in wanted | (STOCK_SCOPES if modules.gear else set())).items():
        table = n.split('\\')[1]
        version, rows = decode(table, b)
        if versions.setdefault(table, version) != version:
            raise ValueError('原版表版本不一致 ' + table)
        stock[table].extend(rows)
        if table == buffs.SPECIAL:
            reserved.update(r['unique_id'] for r in rows)
    for path, (files, images, _) in packs.items():
        icons.update(images)
        for name, blob in files.items():
            parts = name.lower().split('\\')
            if parts[0] == 'text' and parts[-1].endswith('.loc'):
                for k, v in read_labels([blob], PREFIXES).items():
                    if v:
                        labels.setdefault(k, v)
            elif len(parts) == 3 and parts[0] == 'db' and parts[1] in wanted:
                table = parts[1]
                version, rows = decode(table, blob)
                keys = [f['name'] for f in fields_of(table, version) if f.get('is_key')]
                if not keys:
                    raise ValueError('缺少数据主键 ' + table)
                for row in rows:
                    # Every definition can win a load-order override. Reserve
                    # its numeric ID even when the catalog already has this key.
                    if table == buffs.SPECIAL:
                        uid, key = row['unique_id'], row['key']
                        reserved.add(uid)
                        if numeric.setdefault(key, uid) != uid:
                            warnings.append(f'{path.name} / {key}  同名技能编号不同，已避开所有来源编号')
                    ident = tuple(row[k] for k in keys)
                    if ident in seen[table]:
                        continue
                    seen[table].add(ident)
                    extra[table].append(row)
                    if len(keys) == 1:
                        origins[table][ident[0]] = path.name
    return stock, extra, versions, origins, {**chinese_labels(game), **labels}, icons, reserved


def _new_keys(stock, origins, table, field='key'):
    base = {r[field].casefold() for r in stock[table]}
    return {k: src for k, src in origins[table].items()
            if KEY.fullmatch(k) and not k.lower().startswith('wh3pt_') and k.casefold() not in base}


def _ability_errors(stock, extra, index, used):
    """Check only effects reachable from equipment, including sets and banners."""
    errors, checked = {}, {}
    unit_sets = {r['key'] for r in stock['unit_sets_tables'] + extra['unit_sets_tables']}
    junctions = {r['key']: r for r in stock[SET_ABILITY] + extra[SET_ABILITY]}
    for table in (GRANT, SET_GRANT):
        for row in stock[table] + extra[table]:
            effect = row['effect']
            if effect not in used or effect in errors:
                continue
            if table == SET_GRANT:
                group = junctions.get(row['unit_set_ability'])
                if not group or group['unit_set'] not in unit_sets:
                    errors[effect] = '缺少兵种组或技能关联 ' + row['unit_set_ability']
                    continue
                ability = group['unit_ability']
            else:
                ability = row['unit_ability']
            if ability not in checked:
                checked[ability] = index.reason_for('unit_abilities', ability)
            reason = checked[ability]
            if (not reason and row['bonus_value_id'] in ('enable', 'enable_overchage')
                    and ('unit_special_abilities', ability) not in index.records):
                reason = '缺少 unit_special_abilities 记录'
            if reason:
                errors[effect] = f'技能 {ability}  {reason}'
    return errors


def _equipment(game, stock, extra, versions, origins, labels, icons, skipped, index):
    sources = _new_keys(stock, origins, ANC)
    if not sources:
        return [], {}
    data = {t: list(extra[t]) for t in anc.CATALOG_TABLES}
    for t in (EFFECT, 'banners_tables', 'effect_bundles_to_effects_junctions_tables'):
        data[t].extend(stock[t])
    data['ancillary_uniqueness_groupings_tables'] = stock['ancillary_uniqueness_groupings_tables']
    effects = {r['effect'] for r in data[EFFECT]}
    types = {r['type'] for r in extra[TYPES] + stock[TYPES]}
    bundles = {r['key'] for r in stock[BUNDLES] + extra[BUNDLES]}
    scope_tables = STOCK_SCOPES | {'ancillary_to_effects_tables', 'ancillary_set_effect_junctions_tables',
                                   'effect_bundles_to_effects_junctions_tables'}
    scopes = {r['effect_scope'] for t in scope_tables for r in stock[t]}
    banners = {r['banner']: r['effect_bundle'] for r in stock['banners_tables'] + extra['banners_tables']}
    needed = {banners.get(r['provided_banner']) for r in data[ANC] if r['provided_banner']}
    links = [r for r in data['effect_bundles_to_effects_junctions_tables'] if r['effect_bundle_key'] in needed]
    grants = data['ancillary_to_effects_tables']
    set_links = data['ancillary_set_effect_junctions_tables']
    used = {r['effect'] for r in grants} | {r['effect_key'] for r in set_links + links}
    unsafe = _ability_errors(stock, extra, index, used)

    def errors(rows, field):
        result = {}
        for r in rows:
            effect = r.get('effect') or r.get('effect_key')
            if effect not in effects:
                result[r[field]] = f'缺少效果 {effect}'
            elif not isfinite(r['value']) or abs(r['value']) > 1e7 or r['effect_scope'] not in scopes:
                result[r[field]] = f'{effect} 数值或作用范围异常'
            elif effect in unsafe:
                result[r[field]] = unsafe[effect]
        return result

    bad = errors(grants, 'ancillary')
    bad_bundles = errors(links, 'effect_bundle_key')
    data['effect_bundles_to_effects_junctions_tables'] = links
    invalid_sets = errors(set_links, 'set_key')
    new_sets = _new_keys(stock, origins, SETS)
    for key, reason in invalid_sets.items():
        if key in new_sets:
            skipped.append(f'{new_sets[key]} / 套装 {key}  {reason}')
    data[SETS] = [r for r in data[SETS] if r['key'] in new_sets and r['key'] not in invalid_sets]
    selected = []
    for row in data[ANC]:
        key = row['key']
        if key not in sources or not anc._slot_of(row) or row['mp_exclusive'] or row['is_wife_ancillary']:
            continue
        reason = bad.get(key)
        if not KEY.fullmatch(row['type'] or '') or row['type'] not in types:
            reason = f"缺少或无效的装备类型 {row['type']}"
        elif row['provided_banner']:
            bundle = banners.get(row['provided_banner'])
            if bundle not in bundles:
                reason = f"缺少战旗或效果包 {row['provided_banner']}"
            elif bundle in bad_bundles:
                reason = bad_bundles[bundle]
        if any(row.get(k) for k in ('avatar_skill', 'avatar_special_ability', 'provided_bodyguard_unit')):
            reason = '附属技能或卫队不支持独立发放'
        if reason:
            skipped.append(f'{sources[key]} / {key}  {reason}')
            continue
        selected.append(row)
    data[ANC] = selected
    items = anc.catalog_from_tables(data, labels, native_image_paths(game) | icons)
    for item in items:
        item['native_key'] = 'wh3pt_mod_anc_' + sha(item['id'].encode())[:20]
        item['mod'] = sources[item['id']]
        item['label'] = safe_text(item['label']) or item['id']
    if not items:
        return [], {}
    files = anc.clone_files(game, items, data, versions, labels)
    return items, files


def _templates(versions):
    # Same self-only passive as the core's healing template. Only whitelisted
    # phase fields are copied. Never copy Mod spell triggers, projectiles or summons.
    key = 'wh3pt_healing_1'
    rows = {
        buffs.UNIT: dict(key=key, requires_effect_enabling=True, type='wh_type_augment',
                         icon_name='wh3_dlc20_lord_abilities_healing_elixirs',
                         uniqueness='wh_main_anc_group_uncommon', is_unit_upgrade=False, source_type='passive'),
        buffs.SPECIAL: dict(key=key, active_time=-1, num_uses=-1, recharge_time=-1, affect_self=True,
                            passive=True, initial_recharge=0, voiceover_state='', miscast_global_bonus=False,
                            target_self=False, autoresolver_usage='default', autoresolve_cp_multiplier=1.0),
        buffs.LINK: dict(special_ability=key, phase=key, order=1, target_self=True),
        buffs.PHASE: dict(id=key, duration=-1, effect_type='positive', affects_allies=True, affects_enemies=False),
        EFFECT: dict(effect=key + '_effect', category='battle'),
        GRANT: dict(effect=key + '_effect', unit_ability=key, bonus_value_id='enable'),
    }
    return {(t, versions[t]): [r] for t, r in rows.items()}


def _passives(stock, extra, versions, origins, labels, skipped, reserved):
    sources = _new_keys(stock, origins, buffs.UNIT)
    if not sources:
        return [], {}
    specials = _new_keys(stock, origins, buffs.SPECIAL)
    sources = {k: v for k, v in sources.items() if k in specials}
    data = {t: extra[t] + stock[t] for t in buffs.SOURCE_TABLES}
    occupied = reserved.copy()
    phases = _new_keys(stock, origins, buffs.PHASE, 'id')
    # Only new Mod stages are cloned. Overrides of vanilla stages stay vanilla.
    data[buffs.PHASE] = [r for r in extra[buffs.PHASE] if r['id'] in phases]
    data[buffs.LINK] = [r for r in extra[buffs.LINK] if r['special_ability'] in sources
                        and KEY.fullmatch(r['phase'])]
    data[buffs.STAT] = [r for r in extra[buffs.STAT] if r['phase'] in phases]
    data[buffs.ATTR] = [r for r in extra[buffs.ATTR] if r['phase'] in phases]
    unsafe = {r['phase'] for r in data[buffs.STAT] if not isfinite(r['value'])
              or abs(r['value']) > (100 if r['how'] == 'mult' else 100000)}
    for row in data[buffs.PHASE]:
        if (row['id'] in unsafe or row['heal_amount'] > 1 or
                (row['heal_amount'] > 0 and row['hp_change_frequency'] < .05)):
            row['effect_type'] = 'invalid'
            skipped.append(row['id'] + '  Buff 数值超出范围')
    # Existing stages are known but not candidates for a second copy.
    data[buffs.PHASE].extend(dict(id=r['id'], effect_type='vanilla') for r in stock[buffs.PHASE])
    files, rejected = {}, {}
    items = buffs.build_catalog(data, versions, labels, _templates(versions), occupied, files,
                                rejected, set(), False, mod_sources=sources)
    skipped.extend('Buff / ' + s for s in rejected.values())
    return items, files


def generate(game, packs, skipped, modules, index):
    if not any(n.lower().startswith(('db\\ancillaries_tables\\', 'db\\unit_abilities_tables\\'))
               for files, _, _ in packs.values() for n in files):
        return [], [], {}
    stock, extra, versions, origins, labels, icons, reserved = _inputs(game, packs, modules, index.warnings)
    gear, skills, files, battle = [], [], {}, {}
    if modules.gear:
        gear, files = _equipment(game, stock, extra, versions, origins, labels, icons, skipped, index)
    if modules.buffs:
        skills, battle = _passives(stock, extra, versions, origins, labels, skipped, reserved)
    if not gear and not skills:
        return [], [], {}
    if max(len(gear), len(skills)) > MAX_ROWS:
        raise ValueError('装备或 Buff 超过 4096 项，请缩小 Mod 清单')
    files.update(battle)
    result, loc = {}, []
    for name, blob in files.items():
        if name.endswith('.loc'):
            loc.extend(decode_loc(blob))
            continue
        t = name.split('\\')[1]
        ver, rows = decode(t, blob)
        if not rows:
            continue
        keys = [f['name'] for f in fields_of(t, ver) if f.get('is_key')]
        def pk(r):
            return tuple(str(r[k]).casefold() for k in keys)
        if t == buffs.SPECIAL and any(row['unique_id'] in reserved for row in rows):
            raise ValueError('Buff 数字编号与原技能冲突')
        existing = {pk(r) for r in stock[t] + extra[t]}
        for row in rows:
            if pk(row) in existing:
                raise ValueError(f'{t} 预加载主键冲突 {pk(row)}')
            existing.add(pk(row))
        result[f'db\\{t}\\wh3pt_mod_extras'] = blob
    if modules.gear:
        loc.extend(_directory('gear', gear))
    if modules.buffs:
        loc.extend(_directory('buff', skills))
    result[LOC] = encode_loc(loc)
    validate(result, dict(gear=len(gear), buffs=len(skills)))
    return gear, skills, result


def validate(files, meta):
    """Cross-check both optional directories with their generated private keys."""
    present = set(files) & ALLOWED
    if meta is None and not present:
        return
    if not isinstance(meta, dict) or set(meta) != {'gear', 'buffs'} or any(
            type(n) is not int or not 0 <= n <= MAX_ROWS for n in meta.values()):
        raise ValueError('无效的 Mod 装备或 Buff 清单')
    if not any(meta.values()) and not present:
        return
    entries = decode_loc(files[LOC])
    loc = {key: value for key, value, _ in entries}
    if len(loc) != len(entries):
        raise ValueError('扩展目录存在重复文本键')

    def directory(kind, size, fields):
        prefix = 'wh3pt_mod_' + kind
        if size == 0 and prefix + '_manifest' not in loc:
            return []
        header = loc[prefix + '_manifest']
        token = header.split('|')[-1]
        values = [loc[f'{prefix}_{token}_{i}'] for i in range(1, size + 1)]
        if (header != f'1|9.0.6|{size}|{sha(chr(10).join(values).encode())[:16]}'
                or any(v.count('|') != fields or not v.endswith('|') for v in values)):
            raise ValueError('装备或 Buff 目录不完整')
        return [v.split('|') for v in values]

    items = directory('gear', meta['gear'], 15)
    skills = directory('buff', meta['buffs'], 12)
    rows = {n.split('\\')[1]: decode(n.split('\\')[1], files[n])[1] for n in present - {LOC}}
    def check(table, field, expected):
        values = [r[field] for r in rows.get(table, [])]
        if len(values) != len(expected) or set(values) != expected:
            raise ValueError('扩展数据与目录不符 ' + table)

    gear = {v[1] for v in items}
    if len(gear) != len(items) or any(v[1] != 'wh3pt_mod_anc_' + sha(v[0].encode())[:20] for v in items):
        raise ValueError('独立装备编号不符')
    check(ANC, 'key', gear)
    check('ancillary_info_tables', 'ancillary', gear)
    for row in rows.get(ANC, []):
        if (row['randomly_dropped'] or row['unique_to_world'] or row['unique_to_faction']
                or not loc.get('ancillaries_onscreen_name_' + row['key'])):
            raise ValueError('独立装备标记异常')
    sets = {r['key'] for r in rows.get(SETS, [])}
    if (any(not k.startswith('wh3pt_set_') for k in sets)
            or any(r['ancillary'] not in gear for r in rows.get('ancillary_to_effects_tables', []))
            or any(r['set_key'] not in sets or r['ancillary_key'] not in gear
                   for r in rows.get('ancillary_set_ancillary_junctions_tables', []))
            or any(r['set_key'] not in sets for r in rows.get('ancillary_set_effect_junctions_tables', []))):
        raise ValueError('装备关联不完整')
    ids = {'wh3pt_buff_' + v[0] for v in skills}
    if len(ids) != len(skills) or any(not re.fullmatch(r'm_[0-9a-f]{12}', v[0]) for v in skills):
        raise ValueError('独立 Buff 编号不符')
    for t, field in ((buffs.UNIT, 'key'), (buffs.SPECIAL, 'key'), (buffs.LINK, 'special_ability'),
                     (buffs.PHASE, 'id'), (GRANT, 'unit_ability')):
        check(t, field, ids)
    check(EFFECT, 'effect', {k + '_effect' for k in ids})
    numeric_ids = {r['unique_id'] for r in rows.get(buffs.SPECIAL, [])}
    if len(numeric_ids) != len(ids) or any(k < 2100001 for k in numeric_ids):
        raise ValueError('独立 Buff 数字编号异常')
    if (any(r['effect'] != r['unit_ability'] + '_effect' or r['bonus_value_id'] != 'enable' for r in rows.get(GRANT, []))
            or any(r['phase'] != r['special_ability'] or not r['target_self'] or r['target_enemies']
                   or r['target_friends'] for r in rows.get(buffs.LINK, []))
            or any(r['phase'] not in ids for t in (buffs.STAT, buffs.ATTR) for r in rows.get(t, []))
            or any(not r['passive'] or not r['affect_self'] or r['spawned_unit'] or r['activated_projectile']
                   for r in rows.get(buffs.SPECIAL, []))):
        raise ValueError('Buff 效果关联异常')
    return {'gear': [v[0] for v in items], 'buffs': [v[0] for v in skills]}
