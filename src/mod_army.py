"""Data-only extension of the army refresh roster for the selected Mod list."""
from collections import Counter, defaultdict
import math
import re

import army_refresh as ar
from database import decode, encode, fields_of
from mod_extras import _inputs, safe_text
from shop_addon import decode_loc, encode_loc
from trainer_core import allocate_ability_id, sha

LINKS = {t: field for t, field in ar.LINKS.items() if t != ar.SCALE}
LINKS[ar.FLAGS] = 'special_ability'
OUTPUT = {ar.ARMY, ar.UNIT, ar.SPECIAL, ar.BONUS, *LINKS}
METERS = {ar.COST, ar.SCALE, ar.ROC}
SOURCES = OUTPUT | METERS
LOC = r'text\db\wh3pt_mod_army.loc'
PREFIX = 'wh3pt_mod_army'
ALLOWED = {f'db\\{t}\\{PREFIX}' for t in OUTPUT} | {LOC}
MAX = 128


def _valid(key):
    return bool(key and re.fullmatch(r'[a-zA-Z0-9_.-]{1,240}', key)
                and not key.lower().startswith('wh3pt_'))


def _copy_key(native):
    return 'wh3pt_mod_repeat_' + sha(native.encode())[:16]


def _eligible(k, u, s):
    if (not u or not s or u.get('source_type') != 'army' or u.get('is_hidden_in_ui', True)
            or not all(f in s for f in ('passive', 'num_uses', 'mana_cost', 'spawn_is_transformation',
                                        'spawned_unit', 'behaviour', 'recharge_time', 'target_ground',
                                        'target_enemies', 'target_friends', 'bombardment', 'vortex', 'activated_projectile'))
            or s['passive'] or s['num_uses'] == 0 or s['mana_cost'] or s['spawn_is_transformation']
            or not math.isfinite(s['recharge_time']) or (u.get('is_unit_upgrade', True) and s['spawned_unit'])
            or (s['behaviour'] and s['behaviour'] != 'missile_mirror')
            or not (s['num_uses'] > 0 or s['recharge_time'] > 0)
            or k.endswith('_ai') or any(t in k for t in ('_qb', '_scripted', '_quest_', '_final_battle_'))):
        return False
    return ar.target_kind(s) != 'own' or not any(
        s[f] for f in ('bombardment', 'vortex', 'activated_projectile', 'spawned_unit'))


def _directory(lines):
    tag = sha('\n'.join(lines).encode())[:16]
    return [(PREFIX + '_manifest', f'1|9.0.6|{len(lines)}|{tag}', False)] + [
        (f'{PREFIX}_{tag}_{i}', line, False) for i, line in enumerate(lines, 1)]


def generate(game, packs, modules, skipped, warnings, shared_labels=None):
    if not any(n.lower().startswith('db\\' + ar.ARMY + '\\') for files, _, _ in packs.values() for n in files):
        return [], {}
    stock, mods, versions, origins, names, _, ids = _inputs(
        game, packs, modules, warnings, shared_labels, only=SOURCES)
    # Resolve cross-pack references after collecting the entire selection.
    def rows(t):
        return stock[t] + mods[t]
    units = {r['key']: r for r in rows(ar.UNIT)}
    specials = {r['key']: r for r in rows(ar.SPECIAL)}
    native = {r['army_special_ability'].lower() for r in stock[ar.ARMY]}
    aliases = Counter(r['unit_special_ability'] for r in rows(ar.ARMY))
    ids.update(r['unique_id'] for r in rows(ar.ARMY))
    costs = {r['item_type'] for t in (ar.COST, ar.SCALE) for r in rows(t)}
    costs.update(r['army_special_ability'] for r in rows(ar.ROC))
    metered_bases = {r['unit_special_ability'] for r in rows(ar.ARMY) if r['army_special_ability'] in costs}
    links = defaultdict(list)
    for table, field in LINKS.items():
        for r in mods[table] + stock[table]:
            links[r[field]].append((table, field, r))
    out, entries, lines = defaultdict(list), [], []
    for a in sorted(mods[ar.ARMY], key=lambda r: r['army_special_ability']):
        k, base = a['army_special_ability'], a['unit_special_ability']
        if k.lower() in native:
            continue
        u, s = units.get(base), specials.get(base)
        if (not _valid(k) or not _valid(base) or k in costs or base in costs or base in metered_bases
                or not _eligible(k, u, s)):
            skipped.append(f'军队技能 {k} 有额外条件、缺少定义或不适合重复施放')
            continue
        if len(entries) >= MAX:
            skipped.append(f'军队技能超过 {MAX} 项，剩余项目未生成')
            break
        key = _copy_key(k)
        if key in units or key in specials or key in origins[ar.ARMY]:
            raise ValueError('军队技能副本键冲突 ' + key)
        # A dormant duplicate must never add siege assault to another force.
        out[ar.ARMY].append(dict(a, army_special_ability=key, unit_special_ability=key,
                                 unique_id=allocate_ability_id(ids, 6600000 + len(entries)),
                                 enables_siege_assault=False))
        out[ar.UNIT].append(ar.hidden_unit(u, key))
        out[ar.SPECIAL].append(ar.scripted_special(s, key, allocate_ability_id(ids, 6610000 + len(entries)),
                                                  behaviour=s['behaviour']))
        seen = set()
        for table, field, r in links[base]:
            pk = (table, tuple(r[f['name']] for f in fields_of(table, versions[table]) if f.get('is_key')))
            if pk not in seen:
                seen.add(pk)
                out[table].append(dict(r, **{field: key}))
        out[ar.BONUS].append(dict(effect=ar.REPEAT_ENABLE, bonus_value_id='enable', force_ability=key))
        for effect, bonus, amount in ((ar.CD, 'recharge_mod', s['recharge_time']), (ar.USES, 'uses_mod', s['num_uses'])):
            if amount > 0:
                out[ar.BONUS].append(dict(effect=effect, bonus_value_id=bonus, force_ability=k))
        label = safe_text(names.get('unit_abilities_onscreen_name_' + base, k)) or k
        source = safe_text(origins[ar.ARMY][k]) or 'Mod'
        target = ar.target_kind(s)
        entries.append(dict(id=k, label=label, mod=source, base=base, target=target, copy=key))
        # A shared unit key cannot identify which army ability was granted.
        lookup = base if aliases[base] == 1 and base.lower() not in native else k
        lines.append('|'.join((k, key, label, source, lookup, target)) + '|')
    if not entries:
        return [], {}
    files = {f'db\\{t}\\{PREFIX}': encode(t, versions[t], data) for t, data in out.items()}
    files[LOC] = encode_loc(_directory(lines))
    validate(files, len(entries))
    return entries, files


def validate(files, count):
    present = set(files) & ALLOWED
    if type(count) is not int or not 0 <= count <= MAX or bool(count) != bool(present):
        raise ValueError('军队技能数量异常')
    if not count:
        return
    loc = decode_loc(files[LOC])
    lines = [v for _, v, _ in loc[1:]]
    if len(lines) != count or loc != _directory(lines):
        raise ValueError('军队技能目录已损坏')
    keys, originals = {}, set()
    for line in lines:
        k, key, label, mod, base, target, end = line.split('|')
        if (not _valid(k) or not _valid(base) or key != _copy_key(k) or key in keys
                or not label or not mod or end or target not in ('own', 'ground', 'friend', 'enemy')):
            raise ValueError('军队技能目录条目无效')
        keys[key] = target
        originals.add(k)
    rows = {}
    for path in present - {LOC}:
        t = path.split('\\')[1]
        rows[t] = decode(t, files[path])[1]
    for t, field in ((ar.UNIT, 'key'), (ar.SPECIAL, 'key'), (ar.ARMY, 'army_special_ability')):
        if len(rows[t]) != count or {r[field] for r in rows[t]} != set(keys):
            raise ValueError('军队技能记录不符')
    if (any(r['enables_siege_assault'] or r['unit_special_ability'] != r['army_special_ability'] for r in rows[ar.ARMY])
            or len({r['unique_id'] for t in (ar.ARMY, ar.SPECIAL) for r in rows[t]}) != count*2
            or any(not r['is_hidden_in_ui'] or not r['requires_effect_enabling'] for r in rows[ar.UNIT])
            or any(r['passive'] or r['num_uses'] != -1 or r['recharge_time'] or r['ai_usage']
                   or r['behaviour'] not in (None, '', 'missile_mirror') or r['additional_melee_cp']
                   or r['additional_missile_cp'] or ar.target_kind(r) != keys[r['key']] for r in rows[ar.SPECIAL])
            or any(r[field] not in keys for t, field in LINKS.items() for r in rows.get(t, []))):
        raise ValueError('军队技能副本异常')
    bonuses = {(r['effect'], r['bonus_value_id'], r['force_ability']) for r in rows[ar.BONUS]}
    required = {(ar.REPEAT_ENABLE, 'enable', key) for key in keys}
    allowed = {(e, b, k) for e, b in ((ar.CD, 'recharge_mod'), (ar.USES, 'uses_mod')) for k in originals}
    if len(bonuses) != len(rows[ar.BONUS]) or not required <= bonuses <= required | allowed:
        raise ValueError('军队技能授权不符')
