"""Read the installed game's faction resources and Regiments of Renown."""
from pathlib import Path
import re
import struct
import faction_data
from mod_text import ModText
from database import SCHEMA, decode, encode, table_version
from pack_io import read_pack

CATALOG_TABLES = frozenset({
    'pooled_resources_tables', 'pooled_resource_factor_junctions_tables', 'main_units_tables', 'mercenary_pools_tables',
    'mercenary_pool_to_groups_junctions_tables', 'mercenary_unit_groups_tables', 'faction_to_mercenary_set_junctions_tables',
    'land_units_tables', 'unit_variants_tables', 'melee_weapons_tables', 'ui_unit_groupings_tables', 'ui_unit_group_parents_tables',
})
ROR_JUNCTION_FIELDS = {
    'main_units_tables': 'unit',
    'unit_set_to_unit_junctions_tables': 'unit_record',
    'campaign_map_attrition_unit_immunities_tables': 'unit',
    'unit_purchasable_effect_sets_tables': 'unit',
    'unit_missile_weapon_junctions_tables': 'unit',
    'effect_bonus_value_unit_record_junctions_tables': 'unit_record_key',
    'ui_unit_bullet_point_unit_overrides_tables': 'unit_key',
    'unit_banner_unit_height_offsets_tables': 'unit_record',
}
CAP_BONUS_IDS = frozenset({'unit_cap', 'faction_mercenary_cap_mod'})
SOURCE_TABLES = CATALOG_TABLES | set(ROR_JUNCTION_FIELDS) | {
    'effect_bonus_value_missile_weapon_junctions_tables',
    'campaign_mercenary_unit_character_level_restrictions_tables',
}


_UI_PACK_RE = re.compile(r'ui\d*(?:_[a-z0-9]+)?\.pack', re.I)
_LABELS_CACHE = {}
_IMAGES_CACHE = {}


def localisation_path(game):
    path = Path(game) / 'data/local_cn.pack'
    if path.is_file():
        return path
    return min(path.parent.glob('local_*.pack'), default=None)


def chinese_labels(game):
    path = localisation_path(game)
    if path is None:
        return {}
    st = path.stat()
    cache_key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    cached = _LABELS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    labels = read_labels(read_pack(path, lambda n: n.endswith('.loc')).values())
    _LABELS_CACHE[cache_key] = labels
    return labels


def read_labels(blobs, prefixes=None):
    labels = {}
    for data in blobs:
        if data[:6] != b'\xff\xfeLOC\x00':
            raise ValueError('Unsupported localisation header')
        pos = 14
        for _ in range(struct.unpack_from('<I', data, 10)[0]):
            fields = []
            for field in range(2):
                size = struct.unpack_from('<H', data, pos)[0] * 2
                pos += 2
                fields.append(data[pos:pos+size].decode('utf-16-le'))
                pos += size
            pos += 1
            if not prefixes or fields[0].startswith(prefixes):
                labels[fields[0]] = fields[1]
        if pos != len(data):
            raise ValueError('Localisation length mismatch')
    return labels


def native_image_paths(game):
    # Read only Pack indexes; game textures stay in the game's own archives.
    data_dir = Path(game) / 'data'
    if not data_dir.is_dir():
        return set()
    packs = sorted(p for p in data_dir.iterdir() if p.is_file() and _UI_PACK_RE.fullmatch(p.name))
    sig = tuple((str(p.resolve()), p.stat().st_mtime_ns, p.stat().st_size) for p in packs)
    cached = _IMAGES_CACHE.get(sig)
    if cached is not None:
        return cached
    names = set()
    for path in packs:
        try:
            with path.open('rb') as stream:
                header = stream.read(28)
                if len(header) != 28 or header[:4] != b'PFH5':
                    continue
                flags, _, dependencies_size, count, index_size, _ = struct.unpack('<6I', header[4:])
                stream.seek(dependencies_size, 1)
                index = stream.read(index_size)
                pos = 0
                for _ in range(count):
                    pos += 5 + (4 if flags & 64 else 0)
                    end = index.index(0, pos)
                    names.add(index[pos:end].decode('utf-8').replace('\\', '/'))
                    pos = end + 1
        except (OSError, struct.error, ValueError):
            continue
    _IMAGES_CACHE[sig] = names
    return names


def _category_layouts():
    """Describe only the two string columns needed from each enabled Mod table.

    Fold consecutive fixed-size fields into byte skips. The game reads these
    plans as data, never as Lua source, and rejects unknown table versions.
    """
    sizes = {'Boolean': 1, 'I32': 4, 'F32': 4, 'I64': 8}
    layouts = {}
    for table, columns in (
        ('main_units_tables', ('unit', 'ui_unit_group_land')),
        ('ui_unit_groupings_tables', ('key', 'parent_group')),
    ):
        layouts[table] = {}
        for version, fields in SCHEMA[table].items():
            plan = []
            for field in fields:
                name, kind = field['name'], field['type']
                if name in columns:
                    if kind != 'StringU8':
                        raise ValueError(f'{table} v{version} 分类字段格式不支持 {name}')
                    plan.append('key' if name == columns[0] else 'value')
                elif kind in ('StringU8', 'OptionalStringU8'):
                    plan.append('string' if kind == 'StringU8' else 'optional')
                else:
                    if not plan or not isinstance(plan[-1], int):
                        plan.append(0)
                    plan[-1] += sizes[kind]
            if plan.count('key') == plan.count('value') == 1:
                layouts[table][int(version)] = plan
    return layouts


def _elite_categories(tables, labels):
    # Some parents (notably campaign_exclusives) have no vanilla RoR. Keep
    # the full game hierarchy, not just the subset represented by our cards.
    parents = {r['key']: dict(id=r['key'], order=r['order'],
                              label=labels.get('ui_unit_group_parents_onscreen_name_' + r['key']) or r['key'])
               for r in tables['ui_unit_group_parents_tables']}
    groups = {r['key']: r['parent_group'] for r in tables['ui_unit_groupings_tables']}
    classes = {}
    for key, parent in groups.items():
        label = labels.get('ui_unit_groupings_onscreen_' + key)
        if label and '{{' not in label:
            classes.setdefault(label, set()).add(parent)
    # ClassName alone is unreliable when several parent groups share a label.
    return dict(parents=parents, groups=groups, layouts=_category_layouts(),
                classes={k: next(iter(v)) for k, v in classes.items() if len(v) == 1})


# Monster hunt bosses share their LAND records with our recruitable copies.
# Keep the original variant and all faction overrides. Only repair a missing
# default card when the matching ordinary unit has a real card in the game.
_BOSS_CARDS = {
    'wh_dlc08_nor_mon_frost_wyrm_boss': 'wh_dlc08_nor_mon_frost_wyrm_0',
    'wh_dlc08_grn_mon_giant_boss': 'wh_main_grn_mon_giant',
    'wh_dlc08_vmp_mon_terrorgheist_boss': 'wh_main_vmp_mon_terrorgheist',
    'wh_dlc08_wef_forest_dragon_boss': 'wh_dlc05_wef_forest_dragon_0',
}


def _repair_boss_cards(rows, images):
    defaults = {r['unit']: r for r in rows if not r['faction']}
    fixed = []
    for key, donor in _BOSS_CARDS.items():
        boss, ordinary = defaults.get(key), defaults.get(donor)
        if not boss or not ordinary:
            continue
        if (f"ui/units/icons/{boss['unit_card']}.png" not in images
                and f"ui/units/icons/{ordinary['unit_card']}.png" in images):
            boss['unit_card'] = ordinary['unit_card']
            fixed.append(boss)
    return fixed


def strategic_catalog(game, mods=None, *, core_files=None):
    tables = {t: [] for t in CATALOG_TABLES}
    versions = {}
    for name, data in read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\') and n.split('\\')[1] in CATALOG_TABLES).items():
        table = name.split('\\')[1]
        version, rows = decode(table, data)
        versions[table] = version
        tables[table].extend(rows)
    labels = chinese_labels(game)
    images = native_image_paths(game)
    variants = 'unit_variants_tables'
    fixed = _repair_boss_cards(tables[variants], images)
    if fixed and core_files is not None:
        core_files[r'db\unit_variants_tables\!wh3pt_boss_cards'] = encode(
            variants, versions[variants], fixed)
    resources, chiefs = faction_data.resources(tables, labels, images)
    sigil_icon = 'ui/skins/default/dlc29_nag_black_pyramid/icon_mystic_sigil.png'
    if sigil_icon in images:
        resources.append(dict(id='wh3_dlc29_pyramid_initiative_set', kind='sigils',
                              label='可强化符印', min=0, max=10000,
                              faction='wh3_dlc29_nag_host_of_nagash', icon=sigil_icon))
    categories = _elite_categories(tables, labels)
    units, groups, pool_factions = _regiments(tables, labels, images, categories)
    units.sort(key=lambda u: u['id'])
    if mods:
        # Keep vanilla ordering, eligibility and all unrelated faction features intact.
        extra, _, _ = _regiments(mods.catalog_tables(tables), ModText(labels, mods.labels), images | mods.icons)
        for unit in sorted(extra, key=lambda u: u['id']):
            unit['mod'] = mods.sources[unit['id']]
            units.append(unit)
    # The chieftain ritual UI uses main unit keys, not the sometimes different
    # mercenary group keys. Include absent entries so a new game resets them to 0.
    chieftains = sorted({key for key in groups.values() if key.startswith('wh3_dlc25_nur_chieftain_')})
    # A mod may add a junction to a game pool without redefining that pool.
    # Retain even null-source records: CA uses the pool key for those.
    elite_pools = {r['key']: dict(source=r.get('recruitment_source'), ui=r.get('ui_recruitment_info'))
                   for r in tables['mercenary_pools_tables']}
    return dict(resources=sorted(resources, key=lambda r: r['id']), units=units, elite_categories=categories,
                elite_pools=elite_pools,
                base_unit_ids=sorted({r['unit'] for r in tables['main_units_tables']}),
                chieftain_units=chieftains, chieftains=chiefs,
                faction_pools=faction_data.reinforcement_pools(tables, groups, pool_factions),
                faction_names={k.removeprefix('factions_screen_name_'): v for k, v in labels.items()
                               if k.startswith('factions_screen_name_wh') and v and '{{' not in v},
                subculture_names={k.removeprefix('cultures_subcultures_name_'): v for k, v in labels.items()
                                  if k.startswith('cultures_subcultures_name_wh') and v and '{{' not in v})


def _regiments(tables, labels, images, categories=None):
    groups = {r['key']: r['unit_record'] for r in tables['mercenary_unit_groups_tables']}
    pools = {r['key'] for r in tables['mercenary_pools_tables'] if r['ui_recruitment_info'] == 'renown'}
    pool_factions = {}
    for r in tables['faction_to_mercenary_set_junctions_tables']:
        pool_factions.setdefault(r['mercenary_set'], []).append(r['faction'])
    eligibility = {}
    for r in tables['mercenary_pool_to_groups_junctions_tables']:
        unit = groups.get(r['group'])
        if not unit or r['pool'] not in pools:
            continue
        rules = eligibility.setdefault(unit, [])
        holders = pool_factions.get(r['pool'], [])
        if r['faction_requirement'] or r['subculture_requirement']:
            # A pool one faction holds is that faction's own, even where its rows name a
            # whole subculture: Imrik's dragons are marked for all High Elves.
            only = holders[0] if len(holders) == 1 else None
            rules.append(dict(faction=r['faction_requirement'] or only, subculture=r['subculture_requirement']))
        else:
            rules.extend(dict(faction=f) for f in holders)
    land = {r['key']: r for r in tables['land_units_tables']}
    categories = categories or _elite_categories(tables, labels)
    weapons = {r['key']: r for r in tables['melee_weapons_tables']}
    variants = {}
    for r in tables['unit_variants_tables']:
        if not r['faction'] or r['unit'] not in variants:
            variants[r['unit']] = r['unit_card']
    images_lower = {p.lower(): p for p in images}
    units = []
    for row in tables['main_units_tables']:
        if row['is_renown'] and row['land_unit'] in variants and not row['is_naval'] and row['caste'] not in ('lord', 'hero'):
            detail = land[row['land_unit']]
            # The battle UI grouping is distinct from land_units.category:
            # many monsters are internally inf_melee. Follow the real UI join.
            ui_group = row['ui_unit_group_land']
            parent_key = categories['groups'].get(ui_group, 'other')
            parent = categories['parents'].get(parent_key, {})
            weapon = weapons.get(detail['primary_melee_weapon'], {})
            candidates = ['ui/units/icons/' + variants.get(row['land_unit'], row['land_unit']) + '.png',
                          'ui/units/minspec_portholes/' + row['unit'] + '.png',
                          'ui/units/minspec_portholes/' + row['land_unit'] + '.png']
            icon = next((images_lower[n.lower()] for n in candidates if n.lower() in images_lower), '')
            description = labels.get('unit_description_short_texts_text_' + detail['short_description_text'], '')
            stats = ('基础属性（不含领主、科技及面板加成）\n'
                     f"领导力 {detail['morale']}　近攻 {detail['melee_attack']}　近防 {detail['melee_defence']}\n"
                     f"冲锋 {detail['charge_bonus']}　武器伤害 {weapon.get('damage', 0)} + 破甲 {weapon.get('ap_damage', 0)}\n"
                     f"弹药 {detail['primary_ammo']}　基础维护费 {row['upkeep_cost']}\n")
            units.append(dict(recruitment_cost=row['recruitment_cost'], upkeep_cost=row['upkeep_cost'], id=row['unit'], native_key='wh3pt_ror_' + row['unit'], icon=icon, details=description + '\n' + stats, loc='land_units_onscreen_name_' + row['land_unit'],
                              label=labels.get('land_units_onscreen_name_' + row['land_unit'], ''),
                              category=parent_key,
                              category_label=parent.get('label', '其他'),
                              category_order=parent.get('order', 999),
                              unit_type=labels.get('ui_unit_groupings_onscreen_' + ui_group, ''),
                              eligibility=eligibility.get(row['unit'], [])))
    # An encounter's boss shares its name with the regiment the player really gets, and no
    # script ever grants it. It stays on the elite page as a choice, not as a second card.
    regiments = {u['label'] for u in units if u['label'] and not u['id'].endswith(('_boss', '_mp'))}
    for unit in units:
        if unit['id'].endswith(('_boss', '_mp')) and unit['label'] in regiments:
            unit['eligibility'] = []
            unit['label'] = unit['label'] + (' · 首领版' if unit['id'].endswith('_boss') else ' · 遭遇战版')

    race_labels = {
        '_bst_': '野兽人', '_sla_': '色孽', '_chs_': '混沌勇士', '_woc_': '混沌勇士',
        '_kho_': '恐虐', '_nor_': '诺斯卡', '_nur_': '纳垢', '_tze_': '奸奇',
        '_dae_': '混沌恶魔', '_chd_': '混沌矮人', '_emp_': '帝国', '_dwf_': '矮人',
        '_hef_': '高等精灵', '_def_': '黑暗精灵', '_wef_': '木精灵', '_lzd_': '蜥蜴人',
        '_skv_': '斯卡文鼠人', '_vmp_': '吸血鬼伯爵', '_cst_': '吸血鬼海岸',
        '_tmb_': '古墓王', '_grn_': '绿皮', '_brt_': '巴托尼亚', '_cth_': '震旦',
        '_ksl_': '基斯里夫', '_ogr_': '食人魔', '_nag_': '纳迦什',
    }
    label_counts = {}
    for unit in units:
        if unit['label']:
            label_counts[unit['label']] = label_counts.get(unit['label'], 0) + 1
    for unit in units:
        if label_counts.get(unit['label'], 0) > 1:
            suffix = next((name for tok, name in race_labels.items() if tok in unit['id']), '')
            if suffix:
                unit['label'] = f"{unit['label']} · {suffix}"

    return units, groups, pool_factions


def native_recruitment_files(game, strategic, mods=None, *, preload=False):
    """Player-only pool entries, sharing native land units, art and unit sets.

    Separate main-unit keys avoid the original unit's rank/ritual/campaign caps
    without overriding global vanilla rows or granting anything to an army.
    Preserve DLC masks, cost, upkeep and all combat data.
    """
    keys = {u['id']: u['native_key'] for u in strategic['units']}
    if preload and (not mods or not keys or set(keys) != set(mods.sources)
                    or len(keys) != len(strategic['units'])
                    or any(v != 'wh3pt_ror_' + k for k, v in keys.items())):
        raise ValueError('独立精英包只能包含已核对的第三方兵种')
    # unit_variants.unit references LAND units. Our main units reuse the native
    # land_unit, so their native variants are already available; do not clone them.
    wanted = set(ROR_JUNCTION_FIELDS) | {'effect_bonus_value_missile_weapon_junctions_tables'}
    raw_by_table = {t: [] for t in wanted}
    versions = {}
    for name, data in sorted(read_pack(
        Path(game) / 'data/db.pack',
        lambda n: n.startswith('db\\') and n.split('\\')[1] in wanted,
    ).items()):
        table = name.split('\\')[1]
        version, rows = decode(table, data)
        if table in versions:
            if versions[table] != version:
                raise ValueError('Conflicting native table versions')
        else:
            versions[table] = version
        raw_by_table[table].extend(rows)

    if mods:
        mods.extend_links(raw_by_table)
    used_mw_ids = {r['id'] for r in raw_by_table['unit_missile_weapon_junctions_tables']}
    if mods:
        used_mw_ids.update(r['id'] for r in mods.rows['unit_missile_weapon_junctions_tables'])
    next_mw_id = 1_920_000_000 if preload else 1_910_000_000
    mw_id_map = {}

    result = {}
    for table, field in ROR_JUNCTION_FIELDS.items():
        if table not in versions:
            continue
        cloned = []
        for row in raw_by_table[table]:
            if row[field] not in keys:
                continue
            if table == 'effect_bonus_value_unit_record_junctions_tables' and row['bonus_value_id'] in CAP_BONUS_IDS:
                continue
            copy = dict(row)
            copy[field] = keys[row[field]]
            if table == 'main_units_tables':
                copy.update(campaign_cap=-1, additional_building_requirement=None, resource_requirement=None)
            elif table == 'unit_missile_weapon_junctions_tables':
                while next_mw_id in used_mw_ids:
                    next_mw_id += 1
                if next_mw_id > 2_147_483_647:
                    raise ValueError('Missile weapon junction ID overflow')
                used_mw_ids.add(next_mw_id)
                mw_id_map[row['id']] = next_mw_id
                copy['id'] = next_mw_id
                next_mw_id += 1
            cloned.append(copy)
        if cloned or table in ('main_units_tables', 'unit_set_to_unit_junctions_tables'):
            result['db\\' + table + '\\wh3pt_native_ror'] = encode(table, versions[table], cloned)

    if mw_id_map and 'effect_bonus_value_missile_weapon_junctions_tables' in versions:
        mw_effects = []
        for row in raw_by_table['effect_bonus_value_missile_weapon_junctions_tables']:
            new_id = mw_id_map.get(row['missile_weapon_junction'])
            if new_id is not None:
                copy = dict(row)
                copy['missile_weapon_junction'] = new_id
                mw_effects.append(copy)
        if mw_effects:
            result['db\\effect_bonus_value_missile_weapon_junctions_tables\\wh3pt_native_ror'] = encode(
                'effect_bonus_value_missile_weapon_junctions_tables',
                versions['effect_bonus_value_missile_weapon_junctions_tables'],
                mw_effects,
            )

    result['db\\mercenary_unit_groups_tables\\wh3pt_native_ror'] = encode('mercenary_unit_groups_tables', table_version(game, 'mercenary_unit_groups_tables'), [
        dict(key=k, unit_record=k, chance_to_replenish=0, max_count=0,
             max_replenish_per_turn=0, use_partial_replenishment=False, ui_order=i)
        for i, k in enumerate(keys.values())])
    # The engine owns these empty groups from campaign initialisation. Lua can
    # change their capacity and stock without replacing a live native record.
    # A togglable add-on must never require a row defined only by the core.
    # Each private, empty pool uses the same native RoR recruitment source.
    pool = 'wh3pt_mod_elite_reserves' if preload else 'wh3pt_elite_reserves'
    pool_tables = {'faction_to_mercenary_set_junctions_tables', 'mercenary_pool_to_groups_junctions_tables'}
    source = {table: [] for table in pool_tables}
    for name, raw in read_pack(Path(game) / 'data/db.pack',
                               lambda n: n.startswith('db\\') and n.split('\\')[1] in pool_tables).items():
        table = name.split('\\')[1]
        source[table].extend(decode(table, raw)[1])
    if mods:
        for table in source:
            source[table].extend(mods.rows[table])
    factions = sorted({r['faction'] for r in source['faction_to_mercenary_set_junctions_tables']})
    used = {r['key'] for r in source['mercenary_pool_to_groups_junctions_tables']}
    junctions = []
    next_id = 1_921_000_000 if preload else 1_911_000_000
    for key in keys.values():
        while next_id in used:
            next_id += 1
        junctions.append(dict(key=next_id, pool=pool, group=key, initial_unit_count=0))
        next_id += 1
    for table, rows in {
        'mercenary_pools_tables': [dict(key=pool, recruitment_source='wh3_main_regiments_of_renown_pool',
                                        ui_recruitment_info='renown')],
        'mercenary_pool_to_groups_junctions_tables': junctions,
        'faction_to_mercenary_set_junctions_tables': [dict(faction=f, mercenary_set=pool) for f in factions],
    }.items():
        result['db\\' + table + '\\wh3pt_native_ror'] = encode(table, table_version(game, table), rows)
    # Explicit rank 0 for our entries; original rank/faction overrides stay intact.
    result['db\\campaign_mercenary_unit_character_level_restrictions_tables\\wh3pt_native_ror'] = encode(
        'campaign_mercenary_unit_character_level_restrictions_tables',
        table_version(game, 'campaign_mercenary_unit_character_level_restrictions_tables'),
        [dict(unit=k, character_level=0, faction_override=None) for k in keys.values()])
    if preload:
        result = {path.removesuffix('wh3pt_native_ror') + 'wh3pt_mod_elites': raw
                  for path, raw in result.items()}
    validate_native_recruitment_files(game, result, mods)
    return result


def validate_native_recruitment_files(game, files, mods=None):
    """Check foreign keys in every recruitment table we generate, before packing.

    Binary round trips alone cannot detect main-unit vs land-unit reference errors.
    Unchanged native fields retain the source game's references.
    """
    wanted = {'main_units_tables', 'land_units_tables', 'unit_variants_tables', 'unit_missile_weapon_junctions_tables'}
    base = {t: [] for t in wanted}
    for name, data in read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\') and n.split('\\')[1] in wanted).items():
        base[name.split('\\')[1]].extend(decode(name.split('\\')[1], data)[1])
    if mods:
        for table in base:
            base[table].extend(mods.rows[table])
    generated = {}
    for name, data in files.items():
        if name.startswith('db\\'):
            table = name.split('\\')[1]
            generated.setdefault(table, []).extend(decode(table, data)[1])
    main = {r['unit'] for r in base['main_units_tables'] + generated.get('main_units_tables', [])}
    land = {r['key'] for r in base['land_units_tables']}
    variants = {r['unit'] for r in base['unit_variants_tables'] if not r['faction']}
    links = {
        'main_units_tables': ('land_unit', land),
        'unit_variants_tables': ('unit', land),
        'unit_set_to_unit_junctions_tables': ('unit_record', main),
        'mercenary_unit_groups_tables': ('unit_record', main),
        'campaign_mercenary_unit_character_level_restrictions_tables': ('unit', main),
        'campaign_map_attrition_unit_immunities_tables': ('unit', main),
        'unit_purchasable_effect_sets_tables': ('unit', main),
        'unit_missile_weapon_junctions_tables': ('unit', main),
        'effect_bonus_value_unit_record_junctions_tables': ('unit_record_key', main),
        'ui_unit_bullet_point_unit_overrides_tables': ('unit_key', main),
        'unit_banner_unit_height_offsets_tables': ('unit_record', main),
    }
    for table, (field, targets) in links.items():
        for row in generated.get(table, []):
            value = row[field]
            if value is not None and value not in targets:
                raise ValueError(f'{table}.{field}: missing referenced record {value}')
    for row in generated.get('effect_bonus_value_unit_record_junctions_tables', []):
        if row['bonus_value_id'] in CAP_BONUS_IDS:
            raise ValueError('Cloned RoR must not inherit unit cap bonus: ' + row['bonus_value_id'])
    base_mw_ids = {r['id'] for r in base['unit_missile_weapon_junctions_tables']}
    gen_mw_ids = [r['id'] for r in generated.get('unit_missile_weapon_junctions_tables', [])]
    if len(gen_mw_ids) != len(set(gen_mw_ids)):
        raise ValueError('Duplicate generated missile weapon junction IDs')
    for mid in gen_mw_ids:
        if mid in base_mw_ids or not (0 < mid <= 2_147_483_647):
            raise ValueError(f'Invalid or colliding missile weapon junction ID: {mid}')
    gen_mw_set = set(gen_mw_ids)
    for row in generated.get('effect_bonus_value_missile_weapon_junctions_tables', []):
        if row['missile_weapon_junction'] not in gen_mw_set:
            raise ValueError(f"Missing missile_weapon_junction target: {row['missile_weapon_junction']}")
    for row in generated.get('main_units_tables', []):
        if row['land_unit'] not in variants:
            raise ValueError('Missing native default land-unit variant: ' + row['land_unit'])
