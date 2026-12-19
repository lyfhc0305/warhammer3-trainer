"""Extend the game's minor settlement chains, keeping each settlement's identity."""
from collections import defaultdict
from pathlib import Path

from database import decode, encode, fields_of
from pack_io import read_pack
from shop_addon import encode_loc
from strategic_data import chinese_labels


LEVELS = 'building_levels_tables'
UP = 'building_upgrades_junction_tables'
DOWN = 'building_downgrade_junctions_tables'
SLOTS = 'campaign_building_chain_slot_unlocks_tables'
SETS = 'building_chain_sets_tables'
ITEMS = 'building_chain_set_items_tables'
TEMPLATES = 'slot_template_permitted_building_chains_tables'
TYPES = 'settlement_type_to_building_chains_junctions_tables'
VARIANTS = 'building_culture_variants_tables'
DISPLAY = 'campaign_settlement_display_building_ids_tables'
GARRISON = 'building_level_armed_citizenry_junctions_tables'
UNITS = 'building_units_allowed_tables'
CHAINS = 'building_chains_tables'
AVAILABLE = 'building_chain_availability_sets_tables'
RULES = 'building_chain_availabilities_tables'
MEMBERS = 'building_set_to_building_junctions_tables'
FACTORIAL = 'campaign_building_level_factorial_effect_junctions_tables'
STATES = 'building_lifecycle_states_tables'
CYCLES = 'building_levels_lifecycle_states_junctions_tables'
CHAIN_OWNERSHIP = 'building_chain_ownership_content_pack_junctions_tables'
LEVEL_OWNERSHIP = 'building_level_ownership_content_pack_junctions_tables'
CHAIN_LINKS = (AVAILABLE, MEMBERS, TYPES,
               'effect_bonus_value_building_chain_junctions_tables')
LINKS = {
    VARIANTS: 'building', DISPLAY: 'building_level_key', GARRISON: 'building_level',
    UNITS: 'building', 'building_effects_junction_tables': 'building',
    'building_levels_campaign_bmd_layer_group_junctions_tables': 'building_level',
    MEMBERS: 'building_level', FACTORIAL: 'building_level',
    'building_level_ui_position_override_junctions_tables': 'building_level',
    'building_level_required_buildings_tables': 'building_level',
    'building_pooled_resource_effect_constraints_tables': 'building',
}
SOURCE_TABLES = {LEVELS, UP, DOWN, SLOTS, SETS, ITEMS, TEMPLATES, CHAINS, RULES,
                 STATES, CYCLES, CHAIN_OWNERSHIP, LEVEL_OWNERSHIP, *CHAIN_LINKS, *LINKS}
SIDE = 'wh3pt_m_'
FRAGMENT = 'wh3pt_town_tiers'
LOC = 'text\\db\\' + FRAGMENT + '.loc'
REQUIREMENT = 'primary_slot_building_building_level_requirement'
PRIMARY_SETS = {
    'wh3_main_primary_core_generic_minor', 'wh3_main_primary_core_generic_minimal',
    'wh3_main_primary_core_special_minor_elven_colony', 'wh3_main_primary_core_special_minor_norsca',
}
# Script-owned temples, crisis factions and tutorial chains have their own progression.
SKIP = {'wh2_dlc13_lzd_nakai_settlement_minor', 'wh3_main_skv_endgame_settlement',
        'wh2_main_rogue_settlement_minor', 'wh3_main_prologue_NORSCA_settlement_minor',
        'wh3_prologue_building_ksl_minor'}
MINOR = 'wh3_main_secondary_core_generic_minor'
MAJOR = 'wh3_main_secondary_core_generic_major'
FOREST = MAJOR + '_variant_wef_forest'
# Some cultures have a second, explicit allowlist in addition to the slot template.
TOWN_TYPES = {
    'wh3_dlc29_nag_necropolis': ('wh3_dlc29_nag_chambers', 'wh3_dlc29_nag_cove', 'wh3_dlc29_nag_mausoleum'),
    'wh3_dlc23_chd_tower': ('wh3_dlc23_chd_factory', 'wh3_dlc23_chd_outpost'),
    'wh3_dlc27_dechala_pleasure_palace': ('wh3_dlc27_dechala_thrall_camp', 'wh3_dlc27_dechala_war_pit'),
    'wh3_dlc29_woc_glottkin_garden_of_nurgle_major': ('wh3_dlc29_woc_glottkin_garden_of_nurgle_minor',),
}


def _read(game):
    data, versions = defaultdict(list), {}
    for name, block in read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\')
                                 and n.split('\\')[1] in SOURCE_TABLES).items():
        table = name.split('\\')[1]
        version, rows = decode(table, block)
        if versions.setdefault(table, version) != version:
            raise ValueError('小城建筑表版本不一致：' + table)
        data[table].extend(rows)
    if missing := SOURCE_TABLES - versions.keys():
        raise ValueError('缺少小城建筑表：' + ', '.join(sorted(missing)))
    return data, versions


def _restricted_chains(data):
    # Ownership junctions must stay in the base game. Exclude the entire
    # chain so no cloned level can lose a content requirement or cycle link.
    gated = {r['building_level'] for r in data[LEVEL_OWNERSHIP]}
    return ({r['building_chain'] for r in data[CHAIN_OWNERSHIP]}
            | {r['chain'] for r in data[LEVELS] if r['level_name'] in gated})


def _live_secondary_levels(data, levels, chains, variants):
    referenced = set()
    for table in (UP, DOWN):
        for row in data[table]:
            referenced.add(row['from'])
            referenced.add(row['to'])
    for row in data[CYCLES]:
        referenced.add(row['building_level'])
    for row in data[STATES]:
        referenced.add(row['shadowed_building_level'])
    return {
        chain: [r for r in levels[chain]
                if r['visible_in_ui'] or r['level_name'] in variants or r['level_name'] in referenced]
        for chain in chains
    }


def _safe_secondary(data, levels, advanced, skipped):
    # A cloned upgrade must point to another cloned level. Removing one chain
    # can invalidate another, so resolve dependencies before writing any rows.
    variants = {r['building'] for r in data[VARIANTS]}
    live = _live_secondary_levels(data, levels, advanced, variants)
    owners = {r['level_name']: chain for chain in advanced for r in live[chain]}
    states = {r['state_key']: r['shadowed_building_level'] for r in data[STATES]}
    required = defaultdict(set)
    for table in (UP, DOWN):
        for row in data[table]:
            if row['from'] in owners:
                required[owners[row['from']]].add(row['to'])
    for row in data[CYCLES]:
        if row['building_level'] in owners:
            required[owners[row['building_level']]].add(states.get(row['lifecycle_state']))
    valid = set(advanced)
    for chain in advanced:
        if not live[chain]:
            skipped[chain] = '副建筑缺少可用等级'
            valid.discard(chain)
    for level, chain in owners.items():
        if level not in variants:
            skipped[chain] = '副建筑缺少文化关联'
            valid.discard(chain)
    while True:
        invalid = {c for c in valid if any(owners.get(level) not in valid for level in required[c])}
        if not invalid:
            return valid
        for chain in invalid:
            skipped[chain] = '副建筑升级、降级或周期路线不完整'
        valid -= invalid


def _secondary(data, out, levels, extended, copies, skipped=None):
    if skipped is None:
        skipped = {}
    # Attach a separate set to ordinary minor slots only. Editing the minor set
    # itself would also change everything inheriting it, including capital slots.
    present = {r['chain'] for r in data[ITEMS] if r['set'] == MINOR}
    advanced = {r['chain'] for r in data[ITEMS] if r['set'] in (MAJOR, FOREST)
                and r['chain'] and not r['remove'] and r['chain'] not in present
                and any(b[REQUIREMENT] >= 4 for b in levels[r['chain']])}
    advanced -= _restricted_chains(data)
    advanced.difference_update(skipped)
    templates = {r['slot_template'] for r in data[TEMPLATES] if r['chain_set'] == MINOR and not r['remove']}
    if not templates:
        for chain in advanced:
            skipped[chain] = '缺少小城副槽模板'
        return
    advanced = _safe_secondary(data, levels, advanced, skipped)
    if not advanced:
        return
    out[SETS].append(dict(key=FRAGMENT, parent_set=None))
    for chain in sorted(advanced):
        out[ITEMS].append(dict(chain=SIDE + chain, super_chain=None, set=FRAGMENT, remove=False))
    for template in sorted(templates):
        out[TEMPLATES].append(dict(slot_template=template, chain_set=FRAGMENT, chain=None,
                                   super_chain=None, remove=False))
    _clone_secondary(data, out, levels, advanced, extended, copies, SIDE)


def _clone_secondary(data, out, levels, advanced, extended, copies, prefix):
    # Faction construction locks are keyed by level, not by slot. A normal
    # capital building must never be the target of a trainer restriction.
    for r in data[CHAINS]:
        if r['key'] in advanced:
            out[CHAINS].append(dict(r, key=prefix + r['key'], in_encyclopedia=False))
    for table in CHAIN_LINKS:
        for r in data[table]:
            if r['building_chain'] in advanced:
                out[table].append(dict(r, building_chain=prefix + r['building_chain']))
    variants = {r['building'] for r in data[VARIANTS]}
    live = _live_secondary_levels(data, levels, advanced, variants)
    side_levels = set()
    for chain in sorted(advanced):
        for row in live[chain]:
            source = row['level_name']
            side_levels.add(source)
            out[LEVELS].append(dict(row, level_name=prefix + source, chain=prefix + chain))
            copies[source].append((prefix + source, None))
    for table in (UP, DOWN):
        for r in data[table]:
            if r['from'] in side_levels:
                if r['to'] not in side_levels:
                    raise ValueError('小城副建筑存在跨路线升级：' + r['from'])
                out[table].append({'from': prefix + r['from'], 'to': prefix + r['to']})
    # Cyclical buildings also refer to levels through their lifecycle states.
    states = set()
    for r in data[STATES]:
        if r['shadowed_building_level'] in side_levels:
            states.add(r['state_key'])
            out[STATES].append(dict(r, state_key=prefix + r['state_key'],
                                    shadowed_building_level=prefix + r['shadowed_building_level']))
    for r in data[CYCLES]:
        if r['building_level'] in side_levels:
            if r['lifecycle_state'] not in states:
                raise ValueError('缺少小城建筑周期状态：' + r['lifecycle_state'])
            out[CYCLES].append(dict(r, building_level=prefix + r['building_level'],
                                    lifecycle_state=prefix + r['lifecycle_state']))
    allowed = {r['settlement_type'] for r in data[TYPES] if r['building_chain'] in extended and not r['exclude']}
    existing = {(r['building_chain'], r['settlement_type']) for r in data[TYPES]}
    for r in data[TYPES]:
        chain = r['building_chain']
        if r['exclude'] or chain not in advanced:
            continue
        for town_type in TOWN_TYPES.get(r['settlement_type'], ()):
            if town_type in allowed and (chain, town_type) not in existing:
                existing.add((chain, town_type))
                out[TYPES].append(dict(r, building_chain=prefix + chain, settlement_type=town_type))


def _lock_groups(data, out, prefix=SIDE):
    """Use native availability only to avoid issuing irrelevant locks to every AI.

    No faction is whitelisted. An unrestricted or ambiguous rule goes in '*'.
    The Lua controller decides access exclusively from current human control.
    """
    cultures, sets, groups = defaultdict(set), defaultdict(set), defaultdict(list)
    for r in data[RULES]:
        cultures[r['set_id']].add(r['culture'] or '*')
    for r in data[AVAILABLE]:
        sets[r['building_chain']].update(cultures.get(r['id']) or {'*'})
    for r in out[LEVELS]:
        scope = sets.get(r['chain'].removeprefix(prefix)) or {'*'}
        for culture in ({'*'} if '*' in scope else scope):
            groups[culture].append(r['level_name'])
    return {k: sorted(v) for k, v in groups.items()}


def _extend(data, out, levels, skipped=None):
    if skipped is None:
        skipped = {}
    candidates = {r['chain'] for r in data[ITEMS] if r['set'] in PRIMARY_SETS and not r['remove'] and r['chain']}
    down = defaultdict(set)
    for r in data[DOWN]:
        down[r['from']].add(r['to'])
    variants = {r['building'] for r in data[VARIANTS]}
    garrisons = {r['building_level'] for r in data[GARRISON]}
    edges = {(r['from'], r['to']) for r in data[UP]}
    outgoing = {a for a, _ in edges}
    slots = {(r['building_chain'], r['level']): r for r in data[SLOTS]}
    copies, routes = defaultdict(list), {}
    for chain in sorted(candidates - SKIP - _restricted_chains(data)):
        if not levels[chain]:
            skipped[chain] = '缺少建筑等级记录'
            continue
        live = [r for r in levels[chain] if r['level'] > 0]
        if not live or max(r['level'] for r in live) >= 5:
            continue
        # Only extend a single continuous chain. Never guess between two branches.
        live.sort(key=lambda r: r['level'])
        cap, base = len(live), live[-1]
        source = base['level_name']
        path = [r['level_name'] for r in live]
        # Check the entire route *before* emitting levels, slots, links or
        # locks. Never infer a replacement edge for an unfamiliar chain.
        if [r['level'] for r in live] != list(range(1, cap + 1)) or len(set(path)) != cap:
            skipped[chain] = '建筑等级重复或不连续'
        elif source in outgoing:
            skipped[chain] = '末级已有其他升级路线'
        elif len(down[source]) != 1 or not down[source].issubset(r['level_name'] for r in levels[chain]):
            skipped[chain] = '末级降级路线缺失或不明确'
        elif not set(zip(path, path[1:])) <= edges:
            skipped[chain] = '缺少相邻等级的升级记录'
        elif source not in variants or source not in garrisons:
            skipped[chain] = '末级缺少文化或驻军关联'
        if chain in skipped:
            continue
        major = chain.replace('_settlement_minor', '_settlement_major')
        if chain == 'wh_dlc05_settlement_wef_outpost':
            major = 'wh_dlc05_wef_settlement_major_main'
        costs = {r['level']: r for r in levels.get(major, [])}
        for tier in range(cap + 1, 6):
            key = f'wh3pt_t{tier}_{source}'
            row = dict(base, level_name=key, level=tier)
            if base[REQUIREMENT] == cap:
                row[REQUIREMENT] = tier
            # Use the matching capital's price and time when available. Special
            # currencies, garrisons, walls and effects stay with the minor chain.
            if tier in costs and not base['resource_cost']:
                for field in ('create_time', 'create_cost', 'development_point_cost'):
                    row[field] = costs[tier][field]
            out[LEVELS].append(row)
            out[UP].append({'from': path[-1], 'to': key})
            out[DOWN].append({'from': key, 'to': key if source in down[source] else path[-1]})
            if (chain, cap) in slots and (chain, tier) not in slots:
                out[SLOTS].append(dict(slots[chain, cap], level=tier))
            copies[source].append((key, tier))
            path.append(key)
        routes[chain] = path
    return copies, routes


def _copy_links(data, out, copies, labels, *, prefix_side=SIDE, first_id=2100000000, skip_cross_prereqs=False):
    names = []
    taken_display = {r['key'] for r in data[DISPLAY]}
    for table, field in LINKS.items():
        id_field = {GARRISON: 'id', UNITS: 'key', FACTORIAL: 'key'}.get(table)
        taken = {r[id_field] for r in data[table]} if id_field else set()
        next_id = first_id
        for original in data[table]:
            if skip_cross_prereqs and table == 'building_level_required_buildings_tables' and original.get('required') in copies:
                continue
            source = original[field]
            for key, tier in copies.get(source, ()):
                row = dict(original)
                row[field] = key
                if id_field:
                    while next_id in taken:
                        next_id += 1
                    row[id_field] = next_id
                    next_id += 1
                elif table == DISPLAY:
                    base_key = key if original['key'] == source else (prefix_side + original['key'])
                    candidate, suffix_idx = base_key, 1
                    while candidate in taken_display:
                        candidate = f'{base_key}_{suffix_idx}'
                        suffix_idx += 1
                    taken_display.add(candidate)
                    row['key'] = candidate
                elif table == VARIANTS:
                    suffix = ''.join(row[k] or '' for k in ('culture', 'subculture', 'faction'))
                    prefix = 'building_culture_variants_name_'
                    name = labels.get(prefix + source + suffix) or labels.get(prefix + source) or source
                    names.append((prefix + key + suffix, f'{name}（{tier}级）' if tier else name, False))
                out[table].append(row)
    for table in (VARIANTS, GARRISON):
        required = {r['level_name'] for r in out[LEVELS] if table == VARIANTS or not r['chain'].startswith(prefix_side)}
        if not required <= {r[LINKS[table]] for r in out[table]}:
            raise ValueError('小城建筑缺少必要关联：' + table)
    return names


def town_tier_entries(game):
    """Build only new rows. Return the exact same chains for the F9 read-back."""
    data, versions = _read(game)
    levels, out = defaultdict(list), defaultdict(list)
    for r in data[LEVELS]:
        levels[r['chain']].append(r)
    skipped = {}
    copies, routes = _extend(data, out, levels, skipped)
    _secondary(data, out, levels, routes, copies, skipped)
    names = _copy_links(data, out, copies, chinese_labels(game))
    names.append(('wh3pt_town_locked', '仅限单人玩家在安装器勾选「小城升至五级」后建造。', False))
    files = {LOC: encode_loc(names)}
    for table, rows in out.items():
        version = versions[table]
        keys = [f['name'] for f in fields_of(table, version) if f.get('is_key')]
        seen = {tuple(r[k] for k in keys) for r in data[table]}
        for row in rows:
            identity = tuple(row[k] for k in keys)
            if not keys or identity in seen:
                raise ValueError(f'小城建筑键冲突：{table} {identity}')
            seen.add(identity)
        files[f'db\\{table}\\{FRAGMENT}'] = encode(table, version, rows)
    return files, dict(routes=routes, locks=_lock_groups(data, out), skipped=skipped)
