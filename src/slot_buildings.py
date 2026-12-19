"""Dedicated secondary building routes for player-reserved original-bar slots."""
from collections import defaultdict
from pathlib import Path

from database import decode, encode, fields_of
from pack_io import read_pack
from shop_addon import encode_loc
from strategic_data import chinese_labels
import town_tiers_addon as t
from slot_expansion import MAJOR, MINOR

PREFIX = 'wh3pt_x_'
TEMPLATES = 'slot_templates_tables'
FRAGMENT = 'wh3pt_slots'
DARK_FORTRESS = 'wh3_dlc20_secondary_addon_woc_dark_fortress'
EXCLUDED_FOREST = frozenset({'wh_dlc05_wef_garrison'})


def permitted(data, levels, *, town_tiers=False):
    def members(key, remove=False):
        return {r['chain'] for r in data[t.ITEMS] if r['set'] == key and r['chain'] and r['remove'] == remove}

    minor = members(t.MINOR)
    major = (minor | members(t.MAJOR) | members(DARK_FORTRESS) | (members(t.FOREST) - EXCLUDED_FOREST)) - members(t.MAJOR, True)
    excluded = t._restricted_chains(data)
    cycles = {r['building_level'] for r in data[t.CYCLES]}
    for row in data[t.LEVELS]:
        if (row['faction_unique'] or row['first_in_world_bundle'] or row['level_name'] in cycles
                or 'mortarch' in row['level_name'] or 'gravecall' in row['level_name']):
            excluded.add(row['chain'])
    eligible = {r['key'] for r in data[t.CHAINS] if not r['is_foreign_slot_chain']
                and r['can_be_dismantled'] and levels[r['key']]}
    safe = t._safe_secondary(data, levels, ((major | minor) & eligible) - excluded, {})
    major_safe = major & safe
    minor_safe = minor & safe
    if town_tiers:
        minor_safe = minor_safe | {c for c in major_safe - minor_safe
                                   if any(r[t.REQUIREMENT] >= 4 for r in levels[c])}
    return {MAJOR: major_safe, MINOR: minor_safe}


def unlocks(data, levels, capital, minor, routes):
    # Preserve progression before the natural final level and never lower a
    # vanilla unlock. Extended minor tiers must retain the same capacity.
    existing = {(r['building_chain'], r['level']): r['active_slot_count'] for r in data[t.SLOTS]}
    by_chain = defaultdict(list)
    for (c, l), n in existing.items():
        if l > 0:
            by_chain[c].append((l, n))
    wanted = {}
    for row in data[t.ITEMS]:
        chain = row['chain']
        if not chain or row['remove'] or chain in t.SKIP:
            continue
        tier = max((r['level'] for r in levels[chain]), default=0)
        min_tier = 1 if chain == 'wh_dlc05_settlement_wef_outpost' else 3
        if tier < min_tier:
            continue
        neg = existing.get((chain, -1))
        if neg is not None and neg <= 0:
            continue
        pos = [n for l, n in by_chain.get(chain, ()) if l <= tier]
        s = row['set']
        if '_primary_' in s and '_major' in s:
            base = max(pos) if pos else (neg * tier if neg is not None else 7)
            if base < 7:
                continue
            limit = capital
        elif '_primary_' in s and '_minor' in s:
            base = max(pos) if pos else (neg * tier if neg is not None else 3)
            if base < 3:
                continue
            limit = minor
        else:
            continue
        if limit - 1 <= base:
            continue
        for level in range(tier, max(tier, len(routes.get(chain, ()))) + 1):
            key = chain, level
            if limit - 1 > existing.get(key, 0):
                wanted[key] = max(wanted.get(key, 0), limit - 1)
    return [dict(building_chain=c, level=l, active_slot_count=n) for (c, l), n in sorted(wanted.items())]


def building_files(game, capital, minor, routes, town_files, *, town_tiers=False):
    data, versions = t._read(game)
    for name, raw in read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\' + TEMPLATES + '\\')).items():
        versions[TEMPLATES], rows = decode(TEMPLATES, raw)
        data[TEMPLATES].extend(rows)
    levels, out, copies = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in data[t.LEVELS]:
        levels[row['chain']].append(row)
    groups = permitted(data, levels, town_tiers=town_tiers)
    for key, chains in groups.items():
        if not chains:
            raise ValueError('未找到可用的扩容建筑：' + key)
        out[TEMPLATES].append(dict(key=key, resource=None))
        out[t.SETS].append(dict(key=key, parent_set=None))
        out[t.TEMPLATES].append(dict(slot_template=key, chain_set=key, chain=None, super_chain=None, remove=False))
        for chain in sorted(chains):
            out[t.ITEMS].append(dict(chain=PREFIX + chain, super_chain=None, set=key, remove=False))
    t._clone_secondary(data, out, levels, set.union(*groups.values()), routes if town_tiers else {}, copies, PREFIX)
    for row in out[t.LEVELS]:
        row['can_convert'] = False
    names = t._copy_links(data, out, copies, chinese_labels(game), prefix_side=PREFIX,
                          first_id=2000000000, skip_cross_prereqs=True)
    names.append(('wh3pt_slots_locked', '扩容建筑仅供当前单人战役玩家建造。', False))
    files = {'text\\db\\wh3pt_slots.loc': encode_loc(names)}
    for table, rows in out.items():
        version = versions[table]
        keys = [f['name'] for f in fields_of(table, version) if f.get('is_key')]
        seen = {tuple(r[k] for k in keys) for r in data[table]}
        for row in rows:
            identity = tuple(row[k] for k in keys)
            if not keys or identity in seen:
                raise ValueError(f'扩容建筑键冲突：{table} {identity}')
            seen.add(identity)
        files[f'db\\{table}\\{FRAGMENT}'] = encode(table, version, rows)
    updates = unlocks(data, levels, capital, minor, routes)
    # Merge unlocks that the optional town tiers already introduce.
    town_key = f'db\\{t.SLOTS}\\{t.FRAGMENT}'
    if updates and town_key in town_files:
        version, rows = decode(t.SLOTS, town_files[town_key])
        extra = {(r['building_chain'], r['level']): r for r in rows}
        for row in updates:
            prior = extra.get((row['building_chain'], row['level']))
            if prior:
                prior['active_slot_count'] = max(prior['active_slot_count'], row['active_slot_count'])
        town_files[town_key] = encode(t.SLOTS, version, rows)
        updates = [r for r in updates if (r['building_chain'], r['level']) not in extra]
    if updates:
        files[f'db\\{t.SLOTS}\\!{FRAGMENT}'] = encode(t.SLOTS, versions[t.SLOTS], updates)
    return files, t._lock_groups(data, out, PREFIX)
