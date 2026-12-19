"""Read the installed game's purple/crafted/rare ancillaries and build cross-faction clones."""
from pathlib import Path
import re

from database import decode, encode, table_version
from mod_text import ModText
from pack_io import read_pack
from shop_addon import decode_loc, encode_loc
from strategic_data import chinese_labels, native_image_paths

CATALOG_TABLES = frozenset({
    'ancillaries_tables',
    'ancillary_to_effects_tables',
    'ancillary_uniqueness_groupings_tables',
    'ancillaries_included_agent_subtypes_tables',
    'ancillary_sets_tables',
    'ancillary_set_ancillary_junctions_tables',
    'ancillary_set_effect_junctions_tables',
    'banners_tables',
    'effect_bundles_to_effects_junctions_tables',
    'effects_tables',
})
SOURCE_TABLES = CATALOG_TABLES | {'ancillary_info_tables'}

_RACE_TOKENS = (
    '_emp_', '_dwf_', '_hef_', '_def_', '_wef_', '_lzd_', '_skv_', '_vmp_',
    '_cst_', '_tmb_', '_grn_', '_brt_', '_chd_', '_chs_', '_cth_', '_ksl_',
    '_ogr_', '_nor_', '_bst_', '_nag_', '_kho_', '_tze_', '_nur_', '_sla_', '_dae_',
)

SLOTS = {
    'weapon': ('武器', 1, 'ui/skins/default/equipment_items_weapon.png'),
    'armour': ('护甲', 2, 'ui/skins/default/equipment_items_armour.png'),
    'talisman': ('护符', 3, 'ui/skins/default/equipment_items_talisman.png'),
    'enchanted_item': ('魔法物品', 4, 'ui/skins/default/equipment_items_enchanted.png'),
    'arcane_item': ('奥术物品', 5, 'ui/skins/default/equipment_items_arcane.png'),
    'banner': ('战旗', 6, 'ui/skins/default/banners_header.png'),
    'follower': ('随从', 7, 'ui/campaign ui/ancillaries/0_placeholder_active_ancillaries.png'),
}

RARITIES = {
    'legendary': ('传奇紫装', '传奇', 3),
    'crafted': ('锻造金装', '金装', 4),
    'rare': ('稀有蓝装', '稀有', 1),
    'custom': ('自定义品质', '自定义', 0),
}

RARITY_FRAMES = {
    'legendary': 'ui/skins/default/equipment_items_frame_legendary.png',
    'crafted': 'ui/skins/default/equipment_items_frame_crafted.png',
    'rare': 'ui/skins/default/equipment_items_frame_rare.png',
}

_TR_PATTERN = re.compile(r'\{\{tr:([^{}]+)\}\}')
_IMG_PAIR_PATTERN = re.compile(r'\[\[img:[^\]]*\]\]\[\[/img\]\]')
_TAG_PATTERN = re.compile(r'\[\[(?:/)?[a-zA-Z0-9_:]+(?:\s+[^\]]*)?\]\]')


def _clean_text(raw, labels):
    if not raw:
        return ''
    text = raw
    for _ in range(3):
        updated = _TR_PATTERN.sub(
            lambda m: labels.get('ui_text_replacements_localised_text_' + m.group(1), ''),
            text,
        )
        if updated == text:
            break
        text = updated
    if '{{' in text:
        return ''
    text = _IMG_PAIR_PATTERN.sub('', text)
    text = _TAG_PATTERN.sub('', text)
    text = text.replace('\\n', '\n')
    lines = [' '.join(part.split()) for part in text.splitlines()]
    return '\n'.join(line for line in lines if line)


def _format_effect(row, labels):
    eff_key = row.get('effect') or row.get('effect_key') or ''
    template = _clean_text(labels.get('effects_description_' + eff_key, ''), labels)
    if not template:
        return ''
    val = float(row['value'])
    num = int(round(val)) if abs(val - round(val)) < 1e-4 else round(val, 2)
    signed = f'{num:+g}' if num != 0 else '0'
    plain = f'{num:g}'
    text = template.replace('%+n', signed).replace('%n', plain).replace('%%', '%')
    if row['effect_scope'] != 'character_to_character_own':
        scope = _clean_text(
            labels.get('campaign_effect_scopes_localised_text_' + row['effect_scope'], ''),
            labels,
        )
        if scope and scope not in text:
            text = f'{text} {scope}'
    return text


def _slot_of(row):
    cat = row['category']
    if cat in ('weapon', 'armour', 'talisman', 'enchanted_item', 'arcane_item'):
        return cat
    if cat == 'general':
        return 'banner' if row['provided_banner'] else 'follower'
    return ''


def _rarity_of(row, groupings, *, mod_groups=None):
    score = row['uniqueness_score']
    if mod_groups is not None:
        # A Mod can assign its own score ranges, including zero. Never infer
        # a tier from words in the name, the filename, or the source Mod.
        for group in mod_groups:
            if group['uniqueness_min'] <= score <= group['uniqueness_max']:
                state = group['ui_state'].strip().lower()
                if state in ('gold', 'golden'):
                    return 'crafted'
                return state if state in RARITIES or state in ('common', 'uncommon') else 'custom'
    if score <= 0:
        return ''
    for group in groupings:
        if group['uniqueness_min'] <= score <= group['uniqueness_max']:
            return group['ui_state']
    if mod_groups is not None and not row['legendary_item']:
        return 'custom'
    if row['legendary_item'] or score >= 180:
        return 'legendary'
    if score >= 130:
        return 'rare'
    return ''


def ancillary_catalog(game):
    """Extract high-tier equippable ancillaries (Legendary / Crafted / Rare) with Chinese metadata."""
    tables = {t: [] for t in CATALOG_TABLES}
    for name, data in sorted(read_pack(
        Path(game) / 'data/db.pack',
        lambda n: n.startswith('db\\') and n.split('\\')[1] in CATALOG_TABLES,
    ).items()):
        tables[name.split('\\')[1]].extend(decode(name.split('\\')[1], data)[1])

    return catalog_from_tables(tables, chinese_labels(game), native_image_paths(game))


def catalog_from_tables(tables, labels, images, *, mod_groups=None, rejected=None, observed=None):
    if mod_groups is not None and not isinstance(labels, ModText):
        labels = ModText({}, labels)
    valid_effects = {r['effect'] for r in tables['effects_tables']}
    groupings = tables['ancillary_uniqueness_groupings_tables']

    effects_by_anc = {}
    seen_eff = set()
    for row in tables['ancillary_to_effects_tables']:
        if row['effect'] not in valid_effects:
            continue
        sig = (row['ancillary'], row['effect'], row['effect_scope'])
        if sig in seen_eff:
            continue
        seen_eff.add(sig)
        effects_by_anc.setdefault(row['ancillary'], []).append(row)

    banner_bundles = {
        r['banner']: r['effect_bundle']
        for r in tables['banners_tables']
        if r.get('banner') and r.get('effect_bundle')
    }
    bundle_effects = {}
    seen_bundle_eff = set()
    for row in tables['effect_bundles_to_effects_junctions_tables']:
        if row['effect_key'] not in valid_effects:
            continue
        sig = (row['effect_bundle_key'], row['effect_key'], row['effect_scope'])
        if sig in seen_bundle_eff:
            continue
        seen_bundle_eff.add(sig)
        bundle_effects.setdefault(row['effect_bundle_key'], []).append(row)

    subtypes_by_anc = {}
    for row in tables['ancillaries_included_agent_subtypes_tables']:
        subtypes_by_anc.setdefault(row['ancillary'], []).append(row['agent_subtype'])

    rows_by_key = {}
    for row in tables['ancillaries_tables']:
        rows_by_key[row['key']] = row

    eligible = {}
    for key, row in sorted(rows_by_key.items()):
        if row['mp_exclusive'] or row['is_wife_ancillary']:
            continue
        slot = _slot_of(row)
        if not slot:
            continue
        rarity = _rarity_of(row, groupings, mod_groups=mod_groups)
        if observed and key in observed:
            rarity = observed[key][0]
        if rarity not in RARITIES:
            if rejected is not None:
                rejected[key] = f"未收录的品质 {rarity or row['uniqueness_score']}"
            continue
        label = labels.get('ancillaries_onscreen_name_' + key, '').strip()
        if mod_groups is not None and ('{{' in label or '[[' in label):
            label = _clean_text(label, labels)
        if observed and key in observed and observed[key][1]:
            label = observed[key][1]
        if not label or '{{' in label:
            if rejected is not None:
                rejected[key] = '缺少可用的装备名称'
            continue
        eff_rows = effects_by_anc.get(key, [])
        if not eff_rows and not row['provided_banner']:
            if rejected is not None:
                rejected[key] = '缺少可复制的装备效果'
            continue
        eligible[key] = (row, slot, rarity, label, eff_rows)

    valid_sets = {r['key'] for r in tables['ancillary_sets_tables']}
    set_members = {}
    for row in tables['ancillary_set_ancillary_junctions_tables']:
        skey, akey = row['set_key'], row['ancillary_key']
        if skey in valid_sets and akey not in set_members.setdefault(skey, []):
            set_members[skey].append(akey)
    set_effects = {}
    seen_set_eff = set()
    for row in tables['ancillary_set_effect_junctions_tables']:
        if row['set_key'] not in valid_sets or row['effect_key'] not in valid_effects:
            continue
        sig = (row['set_key'], row['effect_key'], row['effect_scope'])
        if sig in seen_set_eff:
            continue
        seen_set_eff.add(sig)
        set_effects.setdefault(row['set_key'], []).append(row)

    set_info_by_anc = {}
    for skey, members in sorted(set_members.items()):
        if not members or not all(m in eligible for m in members):
            continue
        effs = set_effects.get(skey, [])
        if not effs:
            continue
        set_name = _clean_text(labels.get('ancillary_sets_name_' + skey, ''), labels)
        set_lines = []
        for eff in effs:
            line = _format_effect(eff, labels)
            if line and line not in set_lines:
                set_lines.append(line)
        for member in members:
            set_info_by_anc[member] = (skey, set_name, len(members), set_lines)

    items = []
    for key, (row, slot, rarity, label, eff_rows) in eligible.items():
        slot_label, slot_order, fallback_icon = SLOTS[slot]
        rarity_label, rarity_short, rarity_rank = RARITIES[rarity]
        candidates = [
            'ui/campaign ui/ancillaries/' + row['type'] + '.png',
            'ui/campaign ui/ancillaries/' + key + '.png',
            fallback_icon,
        ]
        icon = next((p for p in candidates if p in images), '')
        frame_path = RARITY_FRAMES.get(rarity, '')
        frame = frame_path if frame_path in images else ''

        effect_lines = []
        for eff in eff_rows:
            line = _format_effect(eff, labels)
            if line and line not in effect_lines:
                effect_lines.append(line)
        if not effect_lines and row['provided_banner']:
            bundle_key = banner_bundles.get(row['provided_banner'], '')
            for eff in bundle_effects.get(bundle_key, []):
                line = _format_effect(eff, labels)
                if line and line not in effect_lines:
                    effect_lines.append(line)
        if not effect_lines and row['provided_banner']:
            effect_lines.append('战旗效果：战斗前指派给麾下部队生效')

        colour_text = _clean_text(labels.get('ancillaries_colour_text_' + key, ''), labels)
        detail_parts = list(effect_lines)
        set_meta = set_info_by_anc.get(key)
        if set_meta and set_meta[1] and set_meta[3]:
            detail_parts.append(f'套装【{set_meta[1]}】（{set_meta[2]}件）：' + '；'.join(set_meta[3]))
        if colour_text:
            detail_parts.append(colour_text)

        fset = row.get('faction_set') or 'all'
        entry = dict(
            id=key,
            native_key='wh3pt_anc_' + key,
            label=label,
            slot=slot,
            slot_label=slot_label,
            slot_order=slot_order,
            rarity=rarity,
            rarity_label=rarity_label,
            rarity_short=rarity_short,
            rarity_rank=rarity_rank,
            score=row['uniqueness_score'],
            subcategory=row['subcategory'] or '',
            faction_set=fset,
            icon=icon,
            frame=frame,
            summary=effect_lines[0] if effect_lines else slot_label,
            details='\n'.join(detail_parts),
        )
        if set_meta:
            entry['set_key'] = 'wh3pt_set_' + set_meta[0]
            if set_meta[1]:
                entry['set_label'] = set_meta[1]
        if fset == 'all' and key in subtypes_by_anc:
            subs = subtypes_by_anc[key]
            races = sorted({tok for sub in subs for tok in _RACE_TOKENS if tok in sub})
            if races and all(any(tok in sub for tok in _RACE_TOKENS) for sub in subs):
                entry['agent_races'] = races
        items.append(entry)

    items.sort(key=lambda it: (-it['rarity_rank'], -it['score'], it['slot_order'], it['id']))
    return items


def native_ancillary_files(game, ancillaries):
    """Generate isolated wh3pt_anc_* DB and localisation tables without touching vanilla rows."""
    labels = chinese_labels(game)
    wanted = {
        'ancillaries_tables',
        'ancillary_to_effects_tables',
        'ancillary_sets_tables',
        'ancillary_set_ancillary_junctions_tables',
        'ancillary_set_effect_junctions_tables',
        'effects_tables',
    }
    raw = {t: [] for t in wanted}
    versions = {}
    for name, data in sorted(read_pack(
        Path(game) / 'data/db.pack',
        lambda n: n.startswith('db\\') and n.split('\\')[1] in wanted,
    ).items()):
        table = name.split('\\')[1]
        version, rows = decode(table, data)
        if table in versions:
            if versions[table] != version:
                raise ValueError(f'Conflicting native table versions for {table}')
        else:
            versions[table] = version
        raw[table].extend(rows)

    result = clone_files(game, ancillaries, raw, versions, labels)
    validate_ancillary_files(game, result)
    return result


def clone_files(game, ancillaries, raw, versions, labels):
    keys = {a['id']: a['native_key'] for a in ancillaries}
    valid_effects = {r['effect'] for r in raw['effects_tables']}
    source_rows = {}
    for row in raw['ancillaries_tables']:
        if row['key'] in keys:
            source_rows[row['key']] = row

    cloned_anc = []
    cloned_info = []
    loc_rows = []
    for item in ancillaries:
        orig = item['id']
        native_key = item['native_key']
        row = dict(source_rows[orig])
        row.update(
            key=native_key,
            applies_to='.',
            transferrable=True,
            unique_to_world=False,
            unique_to_faction=False,
            legendary_item=False,
            mp_exclusive=False,
            is_wife_ancillary=False,
            turns_before_swap_allowed=0,
            subcategory='banner' if row['provided_banner'] else ('follower' if row['category'] == 'general' else None),
            randomly_dropped=False,
            can_be_stolen=False,
            can_be_destroyed=True,
        )
        if 'faction_set' in row:
            row['faction_set'] = 'all'
        cloned_anc.append(row)
        cloned_info.append(dict(ancillary=native_key))
        loc_rows.append(('ancillaries_onscreen_name_' + native_key, item['label'], True))
        colour = labels.get('ancillaries_colour_text_' + orig, '')
        if colour:
            loc_rows.append(('ancillaries_colour_text_' + native_key, colour, True))

    cloned_effects = []
    seen_eff = set()
    for row in raw['ancillary_to_effects_tables']:
        orig = row['ancillary']
        if orig not in keys or row['effect'] not in valid_effects:
            continue
        native_key = keys[orig]
        sig = (native_key, row['effect'], row['effect_scope'])
        if sig in seen_eff:
            continue
        seen_eff.add(sig)
        copy = dict(row)
        copy['ancillary'] = native_key
        cloned_effects.append(copy)

    set_rows_by_key = {r['key']: r for r in raw['ancillary_sets_tables']}
    set_members = {}
    for row in raw['ancillary_set_ancillary_junctions_tables']:
        skey, akey = row['set_key'], row['ancillary_key']
        if skey in set_rows_by_key and akey not in set_members.setdefault(skey, []):
            set_members[skey].append(akey)
    set_effects = {}
    seen_set_eff = set()
    for row in raw['ancillary_set_effect_junctions_tables']:
        if row['set_key'] not in set_rows_by_key or row['effect_key'] not in valid_effects:
            continue
        sig = (row['set_key'], row['effect_key'], row['effect_scope'])
        if sig in seen_set_eff:
            continue
        seen_set_eff.add(sig)
        set_effects.setdefault(row['set_key'], []).append(row)

    cloned_sets = []
    cloned_set_anc = []
    cloned_set_eff = []
    for orig_set, set_row in sorted(set_rows_by_key.items()):
        members = set_members.get(orig_set, [])
        effs = set_effects.get(orig_set, [])
        if not members or not all(m in keys for m in members) or not effs:
            continue
        cloned_set_key = 'wh3pt_set_' + orig_set
        cloned_sets.append(dict(key=cloned_set_key, icon=set_row['icon']))
        for member in members:
            cloned_set_anc.append(dict(ancillary_key=keys[member], set_key=cloned_set_key))
        for eff in effs:
            copy = dict(eff)
            copy['set_key'] = cloned_set_key
            cloned_set_eff.append(copy)
        set_name = labels.get('ancillary_sets_name_' + orig_set, '').strip() or cloned_set_key
        loc_rows.append(('ancillary_sets_name_' + cloned_set_key, set_name, True))
        set_desc = labels.get('ancillary_sets_description_' + orig_set, '')
        if set_desc:
            loc_rows.append(('ancillary_sets_description_' + cloned_set_key, set_desc, True))

    loc_rows.sort(key=lambda r: r[0])
    result = {
        'db\\ancillaries_tables\\wh3pt_ancillaries': encode(
            'ancillaries_tables', versions['ancillaries_tables'], cloned_anc,
        ),
        'db\\ancillary_info_tables\\wh3pt_ancillaries': encode(
            'ancillary_info_tables', table_version(game, 'ancillary_info_tables'), cloned_info,
        ),
        'db\\ancillary_to_effects_tables\\wh3pt_ancillaries': encode(
            'ancillary_to_effects_tables', versions['ancillary_to_effects_tables'], cloned_effects,
        ),
        'db\\ancillary_sets_tables\\wh3pt_ancillaries': encode(
            'ancillary_sets_tables', versions['ancillary_sets_tables'], cloned_sets,
        ),
        'db\\ancillary_set_ancillary_junctions_tables\\wh3pt_ancillaries': encode(
            'ancillary_set_ancillary_junctions_tables', versions['ancillary_set_ancillary_junctions_tables'], cloned_set_anc,
        ),
        'db\\ancillary_set_effect_junctions_tables\\wh3pt_ancillaries': encode(
            'ancillary_set_effect_junctions_tables', versions['ancillary_set_effect_junctions_tables'], cloned_set_eff,
        ),
        'text\\db\\wh3pt_ancillaries.loc': encode_loc(loc_rows),
    }
    return result


def validate_ancillary_files(game, files):
    """Verify foreign keys, isolation invariants, and localisation completeness before packing."""
    valid_effects = set()
    for name, data in read_pack(
        Path(game) / 'data/db.pack',
        lambda n: n.startswith('db\\effects_tables\\'),
    ).items():
        valid_effects.update(r['effect'] for r in decode('effects_tables', data)[1])

    anc_rows = decode('ancillaries_tables', files['db\\ancillaries_tables\\wh3pt_ancillaries'])[1]
    info_rows = decode('ancillary_info_tables', files['db\\ancillary_info_tables\\wh3pt_ancillaries'])[1]
    eff_rows = decode('ancillary_to_effects_tables', files['db\\ancillary_to_effects_tables\\wh3pt_ancillaries'])[1]
    loc_rows = decode_loc(files['text\\db\\wh3pt_ancillaries.loc'])

    anc_keys = [r['key'] for r in anc_rows]
    if len(anc_keys) != len(set(anc_keys)):
        raise ValueError('Duplicate ancillary keys in generated ancillaries_tables')
    anc_set = set(anc_keys)
    for row in anc_rows:
        if not row['key'].startswith('wh3pt_anc_'):
            raise ValueError('Non-isolated ancillary key: ' + row['key'])
        if row['randomly_dropped'] or row['unique_to_world'] or row['unique_to_faction']:
            raise ValueError('Unsafe drop/uniqueness flag on cloned ancillary: ' + row['key'])
        if not row['transferrable'] or not row['can_be_destroyed']:
            raise ValueError('Cloned ancillary must be transferrable and destroyable: ' + row['key'])
        if 'faction_set' in row and row['faction_set'] != 'all':
            raise ValueError('Cloned ancillary faction_set must be all: ' + row['key'])

    info_keys = [r['ancillary'] for r in info_rows]
    if len(info_keys) != len(set(info_keys)) or set(info_keys) != anc_set:
        raise ValueError('ancillary_info_tables mismatch with ancillaries_tables')

    for row in eff_rows:
        if row['ancillary'] not in anc_set:
            raise ValueError('ancillary_to_effects_tables references missing ancillary: ' + row['ancillary'])
        if row['effect'] not in valid_effects:
            raise ValueError('ancillary_to_effects_tables references missing effect: ' + row['effect'])

    loc_map = {k: v for k, v, _ in loc_rows}
    for key in anc_keys:
        if not loc_map.get('ancillaries_onscreen_name_' + key):
            raise ValueError('Missing Chinese onscreen name for cloned ancillary: ' + key)

    if 'db\\ancillary_sets_tables\\wh3pt_ancillaries' in files:
        set_rows = decode('ancillary_sets_tables', files['db\\ancillary_sets_tables\\wh3pt_ancillaries'])[1]
        set_anc_rows = decode(
            'ancillary_set_ancillary_junctions_tables',
            files['db\\ancillary_set_ancillary_junctions_tables\\wh3pt_ancillaries'],
        )[1]
        set_eff_rows = decode(
            'ancillary_set_effect_junctions_tables',
            files['db\\ancillary_set_effect_junctions_tables\\wh3pt_ancillaries'],
        )[1]
        set_keys = [r['key'] for r in set_rows]
        if len(set_keys) != len(set(set_keys)):
            raise ValueError('Duplicate set keys in generated ancillary_sets_tables')
        set_key_set = set(set_keys)
        for skey in set_keys:
            if not skey.startswith('wh3pt_set_'):
                raise ValueError('Non-isolated ancillary set key: ' + skey)
            if not loc_map.get('ancillary_sets_name_' + skey):
                raise ValueError('Missing Chinese name for cloned ancillary set: ' + skey)
        seen_set_anc = set()
        for row in set_anc_rows:
            pair = (row['set_key'], row['ancillary_key'])
            if pair in seen_set_anc:
                raise ValueError('Duplicate set-ancillary junction: ' + str(pair))
            seen_set_anc.add(pair)
            if row['set_key'] not in set_key_set:
                raise ValueError('Set junction references missing set: ' + row['set_key'])
            if row['ancillary_key'] not in anc_set:
                raise ValueError('Set junction references missing ancillary: ' + row['ancillary_key'])
        for row in set_eff_rows:
            if row['set_key'] not in set_key_set:
                raise ValueError('Set effect references missing set: ' + row['set_key'])
            if row['effect_key'] not in valid_effects:
                raise ValueError('Set effect references missing effect: ' + row['effect_key'])
