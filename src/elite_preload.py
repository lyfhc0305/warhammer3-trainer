"""Data-only, local WH3 Mod pack. No core rewrites and no executable content."""
from collections import Counter
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
import struct

from database import decode, fields_of
from elite_mods import ModRegiments, Selection, discover_enabled
import elite_safety as safety
import gear_scan
import mod_extras
import mod_army
from mod_orders import TRAINER_PACKS as OWN
from game_compat import check_startup_tables, content_digest, database_digest, game_version, read_manifest
from pack_io import read_pack, write_pack
from shop_addon import decode_loc, encode_loc
from strategic_data import (CAP_BONUS_IDS, ROR_JUNCTION_FIELDS, SOURCE_TABLES,
                            native_recruitment_files, read_labels, strategic_catalog)
from trainer_core import PACK_NAME, VERSION, game_path, sha

NAME = 'wh3pt_mod_elites.pack'
MARKER = 'wh3pt_mod_elites.json'
LOC = r'text\db\wh3pt_mod_elites.loc'
TOKEN = 'wh3pt_mod_elites_manifest'
API = 1
GAME_VERSION = '9.0.6'
MAX_UNITS = 2048
SPECIAL = 'deer_shanhai'
TABLES = set(ROR_JUNCTION_FIELDS) | {
    'effect_bonus_value_missile_weapon_junctions_tables', 'campaign_mercenary_unit_character_level_restrictions_tables',
    'mercenary_pools_tables', 'mercenary_unit_groups_tables', 'mercenary_pool_to_groups_junctions_tables',
    'faction_to_mercenary_set_junctions_tables'}
ALLOWED = {f'db\\{t}\\wh3pt_mod_elites' for t in TABLES} | {LOC}

# Validate shared targets against the enabled records, never all subscriptions.
# The main unit still borrows its original land unit and default appearance.
REFERENCES = {
    'main_units_tables': {
        'land_unit': ('land_units_tables', 'key'),
        'caste': ('unit_castes_tables', 'caste'), 'weight': ('unit_weights_tables', 'key'),
        'naval_unit': ('naval_units_tables', 'key'),
        'ui_unit_group_land': ('ui_unit_groupings_tables', 'key'),
        'porthole_camera': ('unit_porthole_camera_settings_tables', 'key'),
        'mount': ('campaign_mounts_tables', 'model'),
        'audio_voiceover_actor_group': ('audio_vo_actor_groups_tables', 'name')},
    'unit_set_to_unit_junctions_tables': {
        'unit_set': ('unit_sets_tables', 'key'), 'unit_caste': ('unit_castes_tables', 'caste'),
        'unit_category': ('unit_category_tables', 'key'), 'unit_class': ('unit_class_tables', 'key')},
    'campaign_map_attrition_unit_immunities_tables': {'attrition': ('campaign_map_attritions_tables', 'key')},
    'unit_purchasable_effect_sets_tables': {'purchasable_effect': ('unit_purchasable_effects_tables', 'key')},
    'unit_missile_weapon_junctions_tables': {
        'missile_weapon': ('missile_weapons_tables', 'key'),
        'battle_entity_stats_override': ('battle_entity_stats_tables', 'key')},
    'effect_bonus_value_unit_record_junctions_tables': {'effect': ('effects_tables', 'effect')},
    'effect_bonus_value_missile_weapon_junctions_tables': {'effect': ('effects_tables', 'effect')},
    'ui_unit_bullet_point_unit_overrides_tables': {'bullet_point': ('ui_unit_bullet_point_enums_tables', 'key')},
    'faction_to_mercenary_set_junctions_tables': {'faction': ('factions_tables', 'key')},
    'mercenary_pools_tables': {'recruitment_source': ('recruitment_sources_tables', 'key')},
}
TARGETS = {target for fields in REFERENCES.values() for target in fields.values()} | {
    ('variants_tables', 'variant_name'), ('melee_weapons_tables', 'key'), ('main_units_tables', 'unit'),
    ('mercenary_unit_groups_tables', 'key'), ('mercenary_pools_tables', 'key')}
LOOKUPS = {t for t, _ in TARGETS} | {'unit_variants_tables', 'land_units_tables'}
LEGACY_TABLES = SOURCE_TABLES | LOOKUPS
INPUT_TABLES = LEGACY_TABLES | safety.TABLES


@dataclass(frozen=True)
class Inputs:
    selection: Selection
    sources: list
    database: str
    signature: str
    legacy_signature: str = ''
    combined_signature: str = ''
    gear_signature: str = ''

    @property
    def enabled(self):
        return NAME in self.selection.requested


@dataclass(frozen=True)
class Modules:
    elites: bool = True
    gear: bool = False
    buffs: bool = False
    army: bool = False

    @property
    def extras(self):
        return self.gear or self.buffs

    @classmethod
    def for_preview(cls, meta=None):
        # 2.46 packs predate the gear and buff options. Only the preview
        # offers the new defaults. Launch checks must use the actual contents.
        if not meta or (meta.get('version', '').startswith('2.46.')
                        and 'modules' not in meta and 'extras' not in meta):
            return cls(elites=True, gear=True, buffs=True, army=True)
        selected = cls.from_pack(meta)
        return selected if 'army' in meta.get('modules', {}) else replace(selected, army=True)

    @classmethod
    def from_pack(cls, meta):
        # Pre-2.47 packs had elites only. 2.47.0 used one combined switch.
        if not meta or 'modules' not in meta:
            both = bool(meta and 'extras' in meta)
            return cls(True, both, both)
        opts = meta['modules']
        if (type(opts) is not dict or set(opts) not in ({'elites', 'gear', 'buffs'}, {'elites', 'gear', 'buffs', 'army'})
                or any(type(v) is not bool for v in opts.values()) or not any(opts.values())):
            raise ValueError('预加载开关记录无效')
        return cls(**opts)


@dataclass(frozen=True)
class Preview:
    game: Path
    inputs: Inputs
    units: list
    skipped: list
    payload: bytes
    previous: str
    content: str = ''
    warnings: tuple = ()
    gear: tuple = ()
    buffs: tuple = ()
    modules: Modules = Modules()
    notes: tuple = ()
    scan: gear_scan.Scan | None = None
    army: tuple = ()


def selection_for(game, ca=None, *, order=None):
    return discover_enabled(game, ca, ignore=OWN, preload=True, order=order)


def _dependencies(path):
    # PFH5 dependencies are names, never paths to open.
    with path.open('rb') as stream:
        header = stream.read(28)
        if len(header) != 28 or header[:4] != b'PFH5':
            raise ValueError('无效的 PFH5 包')
        count, size = struct.unpack_from('<II', header, 8)
        if size > 1048576 or count > 16384:
            raise ValueError('依赖清单过大')
        raw = stream.read(size)
    if len(raw) != size:
        raise ValueError('依赖清单被截断')
    parts = raw.split(b'\0')
    if len(parts) != count + 1 or parts[-1]:
        raise ValueError('依赖清单损坏')
    return [v.decode('utf-8').casefold() for v in parts[:-1]]


def _stock_dependencies(data, required):
    """Check only dependencies named in the game's stock manifest."""
    if not required:
        return set()
    stock = {'db.pack'}
    try:
        manifest = (data / 'manifest.txt').read_text(encoding='utf-8-sig')
        stock.update(line.split('\t', 1)[0].casefold() for line in manifest.splitlines())
    except (OSError, UnicodeError):
        pass
    present = set()
    for name in required & stock:
        if Path(name).name != name or not name.endswith('.pack') or ':' in name:
            continue
        try:
            path = data / name
            if path.resolve().parent != data:
                continue
            with path.open('rb') as stream:
                head = stream.read(8)
            if len(head) == 8 and head[:4] == b'PFH5' and (head[4] & 7) in (0, 1, 2):
                present.add(name)
        except OSError:
            continue
    return present


def _usable_sources(sel, data, dependencies):
    """Recompute the dependency closure after dropping unreadable sources."""
    available = {path.name.casefold() for path in dependencies}
    required = {name for deps in dependencies.values() for name in deps}
    available.update(_stock_dependencies(data, required - available))
    while True:
        drop = {path.name.casefold() for path, deps in dependencies.items()
                if path.name.casefold() in available and not available.issuperset(deps)}
        if not drop:
            break
        available.difference_update(drop)
    keep, blocked = [], []
    for path, deps in dependencies.items():
        missing = sorted(set(deps) - available)
        if missing:
            blocked.append(f'{path.name}  缺少已启用的前置包 ' + '、'.join(missing))
        else:
            keep.append(path)
    filtered = replace(sel, paths=tuple(keep), blocked=tuple(blocked))
    if not keep and filtered.omitted:
        raise ValueError('没有可读取的来源包，原预加载包已保留。\n' + filtered.diagnostics())
    return filtered

def _database_or_text(name, wanted):
    parts = name.lower().split('\\')
    return ((len(parts) == 3 and parts[0] == 'db' and parts[1] in wanted)
            or (parts[0] == 'text' and parts[-1].endswith('.loc')))


def _extract(files, index, source=''):
    for name, data in files.items():
        parts = name.lower().split('\\')
        if safety.is_appearance(name.lower()):
            index.add_asset(name, data)
        elif len(parts) == 3 and parts[0] == 'db':
            table = parts[1]
            if table in LOOKUPS or table in safety.TABLES:
                version, rows = decode(table, data)
                if table in LOOKUPS:
                    index.catalog[table].extend(rows)
                if table in safety.TABLES:
                    index.add(table, version, rows, source)


def _read_source(path, wanted_tables, modules):
    """Stage a pack without changing any shared source, icon or model index."""
    appearance = modules.elites or modules.gear
    models, icons, maps = {}, set(), []
    examples, count = [], 0
    invalid_costs = False
    selected = False
    reserved = False

    def report(name, reason):
        nonlocal count, invalid_costs
        if modules.army and name.lower().startswith(tuple('db\\' + t + '\\' for t in mod_army.METERS)):
            invalid_costs = True
        count += 1
        if len(examples) < 5:
            examples.append(f'{name[:200]}  {str(reason)[:180]}')

    def collect(name, size):
        nonlocal reserved
        low = name.casefold()
        if low in ALLOWED or low in mod_extras.ALLOWED or low in mod_army.ALLOWED:
            reserved = True
        if appearance and low.endswith(safety.MODELS):
            models[low] = bool(size) and models.get(low, True)
        parts = low.split('\\')
        if len(parts) == 3 and parts[0] == 'campaigns' and parts[2] == 'startpos.esf':
            maps.append(parts[1])
        elif (parts[:2] == ['ui', 'units'] or (modules.gear and parts[:3] == ['ui', 'campaign ui', 'ancillaries'])) and parts[-1].endswith('.png'):
            icons.add('/'.join(parts))

    def wanted(name):
        nonlocal selected
        use = bool(wanted_tables) and (_database_or_text(name, wanted_tables)
                                       or (appearance and safety.is_appearance(name.lower())))
        selected |= use
        return use

    files = read_pack(path, wanted, mod_scan=True, index_entry=collect, on_skip=report)
    # Validate one entire table/loc before exposing any of its rows to other
    # mods. Invalid records cannot leave half a table in a shared index.
    for name in list(files):
        parts = name.lower().split('\\')
        try:
            if parts[0] == 'text' and parts[-1].endswith('.loc'):
                read_labels([files[name]])
            elif parts[0] == 'db' and len(parts) == 3 and parts[1] in wanted_tables:
                table = parts[1]
                version, _ = decode(table, files[name])
                fields = fields_of(table, version)
                if not any(f.get('is_key') for f in fields):
                    raise ValueError('缺少数据主键')
                if table == 'main_units_tables' and not any(f['name'] == 'is_renown' for f in fields):
                    raise ValueError('缺少精英标记')
        except (ValueError, KeyError, IndexError, struct.error) as exc:
            report(name, exc)
            del files[name]
    if invalid_costs:
        # Never turn a damaged charge table into an unmetered army ability.
        for name in list(files):
            if name.lower().startswith('db\\army_special_abilities_tables\\'):
                del files[name]
    note = ''
    if count:
        note = f'{path.name}  跳过 {count} 项  ' + '；'.join(examples)
        if selected and not files and not reserved:
            raise ValueError('所选内容均无法读取。' + '；'.join(examples))
    return files, icons, maps, models, note, reserved


def capture(game, ca=None, *, tables=None, raw_packs=None, modules=Modules(), order=None):
    game = game_path(game)
    if game_version(game) != GAME_VERSION:
        raise ValueError(f'本工具仅支持游戏 {GAME_VERSION}，请核对游戏目录和版本')
    sel = selection_for(game, ca, order=order)
    if sel.issues:
        raise ValueError('清单或文件异常，请先处理\n' + '\n'.join(sel.issues) + '\n' + sel.diagnostics())
    if 'wh3pt_local_elites.pack' in sel.requested:
        raise ValueError('请先停用旧版 wh3pt_local_elites.pack')
    core = game / 'data' / PACK_NAME
    if core.is_file() and (read_manifest(core) or {}).get('elite_mods'):
        raise ValueError('旧版主包已包含第三方精英副本，请先备份旧档并更新主包')
    dependencies, unreadable = {}, list(sel.unreadable)
    for path in sel.paths:
        try:
            dependencies[path] = _dependencies(path)
        except (OSError, ValueError, struct.error) as exc:
            unreadable.append(f'{path.name}  读取依赖失败。{exc}')
    sel = _usable_sources(replace(sel, unreadable=tuple(unreadable)), game / 'data', dependencies)
    db = database_digest(game)
    sources, legacy, combined, equipment = [], [], [], []
    wanted_tables = INPUT_TABLES if modules.elites else frozenset()
    if modules.gear:
        wanted_tables = wanted_tables | mod_extras.GEAR_SOURCES | mod_extras.ABILITY_TABLES
    if modules.buffs:
        wanted_tables = wanted_tables | mod_extras.BUFF_SOURCES
    if modules.army:
        wanted_tables = wanted_tables | mod_army.SOURCES
    appearance = modules.elites or modules.gear
    staged = {}
    for path in sel.paths:
        try:
            staged[path] = _read_source(path, wanted_tables, modules)
        except (OSError, ValueError, struct.error) as exc:
            unreadable.append(f'{path.name}  {exc}')
            del dependencies[path]
    if len(staged) != len(sel.paths):
        sel = _usable_sources(replace(sel, unreadable=tuple(unreadable)), game / 'data', dependencies)
    partial = []
    for path in sel.paths:
        files, icons, maps, models, note, reserved = staged.pop(path)
        if reserved:
            raise ValueError(f'{path.name} 与精英扩展包的内部路径重复，请检查旧版或改名的副本')
        if note:
            partial.append(note)
        deps = dependencies[path]
        if tables is not None and appearance:
            tables.add_models(models)
            _extract(files, tables, path.name)
        if raw_packs is not None:
            raw_packs[path] = (files, icons, maps)
        sources.append(dict(name=path.name, dependencies=deps, sha256=content_digest(files)))
        # A v2.46.0/1 marker only hashed the original subset. A match on
        # this subset also requires identical, newly revalidated output.
        subset = {n: raw for n, raw in files.items() if _database_or_text(n, LEGACY_TABLES)}
        legacy.append(dict(sources[-1], sha256=content_digest(subset)))
        if models:
            sources[-1]['model_index'] = sha(json.dumps(models, sort_keys=True).encode())
        if modules.gear:
            # Optional elite and Buff switches must not invalidate gear observations.
            wanted_gear = mod_extras.GEAR_SOURCES | mod_extras.ABILITY_TABLES
            subset = {n: b for n, b in files.items()
                      if _database_or_text(n, wanted_gear) or safety.is_appearance(n.lower())}
            equipment.append(dict(sources[-1], sha256=content_digest(subset)))
        if modules == Modules(True, True, True):
            # 2.47.0 omitted equipment types and group grants. Only use
            # its digest together with a fresh, byte-identical data check.
            old = INPUT_TABLES | mod_extras.COMBINED_2470
            subset = {n: b for n, b in files.items()
                      if _database_or_text(n, old) or safety.is_appearance(n.lower())}
            combined.append(dict(sources[-1], sha256=content_digest(subset)))
    sel = replace(sel, partial=tuple(partial))
    # Exclude the launcher filename and our own packs. Enabling the result
    # must not invalidate itself. Keep order and hash the effective DB/loc data.
    def signature(items):
        return sha(json.dumps([API, GAME_VERSION, db, items], sort_keys=True).encode())
    return Inputs(sel, sources, db, signature(sources), signature(legacy), signature(combined) if combined else '',
                  signature(equipment) if modules.gear else '')


def _targets(tables):
    return {(table, field): {r[field] for r in tables[table]} for table, field in TARGETS}


def _missing(table, row, valid):
    for field, target in REFERENCES.get(table, {}).items():
        value = row.get(field)
        if value and value not in valid[target]:
            return f'缺少 {target[0]}.{target[1]} 引用的 {value}'


def _select_units(catalog, mods, index):
    tables = index.catalog
    valid = _targets(tables)
    if 'wh3pt_mod_elite_reserves' in {k.casefold() for k in valid['mercenary_pools_tables', 'key']}:
        raise ValueError('已启用包中存在同名的独立精英预留池')
    # Source packs were scanned in launcher order, followed by the vanilla DB.
    variants = {r['unit']: r['variant'] for r in reversed(tables['unit_variants_tables']) if not r['faction']}
    lands = {r['key']: r for r in reversed(tables['land_units_tables'])}
    main = {r['unit']: r for r in mods.rows['main_units_tables']}
    occupied = {k.casefold() for k in valid['main_units_tables', 'unit'] | valid['mercenary_unit_groups_tables', 'key']}
    counts = Counter(k.casefold() for k in mods.sources)
    dead = {}
    for key in mods.sources:
        if counts[key.casefold()] > 1 or 'wh3pt_ror_' + key.casefold() in occupied:
            dead[key] = '独立精英键存在大小写冲突'
            continue
        model = main[key]['land_unit']
        land = lands.get(model)
        if not land:
            dead[key] = f'缺少陆战记录 land_units.key = {model}'
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,270}', model):
            dead[key] = '陆战记录名称无法写入目录 ' + model
        elif variants.get(model) not in valid['variants_tables', 'variant_name']:
            dead[key] = f'默认外观 {variants.get(model) or model} 无法解析'
        for weapon, tab in [('primary_melee_weapon', 'melee_weapons_tables'),
                            ('primary_missile_weapon', 'missile_weapons_tables')]:
            if land.get(weapon) and land[weapon] not in valid[tab, 'key']:
                dead[key] = '陆战武器无法解析 ' + land[weapon]
    missiles = {}
    for table, key in ROR_JUNCTION_FIELDS.items():
        for row in mods.rows[table]:
            if row[key] in mods.sources:
                if table == 'effect_bonus_value_unit_record_junctions_tables' and row['bonus_value_id'] in CAP_BONUS_IDS:
                    continue  # Removed from the private records.
                if table == 'unit_missile_weapon_junctions_tables':
                    missiles[row['id']] = row[key]
                missing = _missing(table, row, valid) or safety.invalid_value(table.removesuffix('_tables'), row)
                if missing:
                    dead.setdefault(row[key], f'{table} {missing}')
    table = 'effect_bonus_value_missile_weapon_junctions_tables'
    for row in mods.rows[table]:
        unit = missiles.get(row['missile_weapon_junction'])
        if unit:
            missing = _missing(table, row, valid) or safety.invalid_value(table.removesuffix('_tables'), row)
            if missing:
                dead.setdefault(unit, f'{table} {missing}')
    for key in mods.sources:
        if key not in dead and (error := index.reason(key)):
            dead[key] = error
    for key, reason in sorted(dead.items()):
        mods.issues.append(f'{mods.sources.pop(key)} / {key}  {reason}')
    units = []
    groups = {r['key']: r['unit_record'] for r in mods.rows['mercenary_unit_groups_tables']}
    special = {groups.get(r['group']) for r in mods.rows['mercenary_pool_to_groups_junctions_tables']
               if r['pool'] == SPECIAL}
    for unit in catalog['units']:
        if not unit.get('mod') or unit['id'] not in mods.sources:
            continue
        unit['shanhai'] = unit['id'] in special
        category = unit['category']
        if (not re.fullmatch(r'[A-Za-z0-9_.-]{1,230}', category) or category.startswith('wh3pt_')):
            unit.update(category='other', category_order=999, category_label='其他')
        # One oversized eligibility list would invalidate the entire Lua roster.
        if len(_catalog_line(unit).encode()) > 16384:
            key = unit['id']
            mods.issues.append(f'{mods.sources.pop(key)} / {key}  兵种目录条目过长')
            continue
        units.append(unit)
    if len(units) > MAX_UNITS:
        raise ValueError(f'可用精英超过 {MAX_UNITS} 个，请缩小清单后再试')
    return units, valid


def _validate_rows(files, ids, valid):
    private = {'wh3pt_ror_' + key for key in ids}
    occupied = valid['main_units_tables', 'unit'] | valid['mercenary_unit_groups_tables', 'key']
    if private & occupied:
        raise ValueError('独立精英键与其他包冲突')
    rows = {}
    for name, raw in files.items():
        table = name.split('\\')[1]
        version, records = decode(table, raw)
        primary = [f['name'] for f in fields_of(table, version) if f.get('is_key')]
        if not primary or len({tuple(r[k] for k in primary) for r in records}) != len(records):
            raise ValueError(f'{table} 的主键重复或未定义')
        for r in records:
            error = _missing(table, r, valid) or safety.invalid_value(table.removesuffix('_tables'), r)
            if error:
                raise ValueError(f'{table} {error}')
        rows[table] = records
    if {r['unit'] for r in rows['main_units_tables']} != private:
        raise ValueError('独立主兵种与预加载目录不一致')
    for r in rows['main_units_tables']:
        if not r['is_renown'] or r['campaign_cap'] != -1 or r['is_naval'] or r['caste'] in ('lord', 'hero'):
            raise ValueError('独立兵种属性无效 ' + r['unit'])
    groups = rows['mercenary_unit_groups_tables']
    pool, = rows['mercenary_pools_tables']
    if (pool['key'] != 'wh3pt_mod_elite_reserves' or pool['recruitment_source'] != 'wh3_main_regiments_of_renown_pool'
            or any(r['mercenary_set'] != pool['key'] for r in rows['faction_to_mercenary_set_junctions_tables'])):
        raise ValueError('独立精英池与派系关联不完整')
    links = rows['mercenary_pool_to_groups_junctions_tables']
    levels = rows['campaign_mercenary_unit_character_level_restrictions_tables']
    if ({r['key'] for r in groups if r['unit_record'] == r['key']} != private
            or {r['group'] for r in links if r['pool'] == 'wh3pt_mod_elite_reserves'
                and r['initial_unit_count'] == 0} != private
            or {r['unit'] for r in levels if r['character_level'] == 0} != private):
        raise ValueError('独立精英招募组、池位或等级限制不完整')


def _text(value, limit=160):
    # The game reads these as localised text. Strip markup/control characters
    # and reserve delimiters. No Lua snippets or mod scripts enter the add-on.
    return re.sub(r'[\x00-\x1f|{}\[\]~]', ' ', str(value or '')).strip()[:limit]


def _catalog_line(unit):
    rules = set()
    for rule in unit['eligibility']:
        faction, culture = rule.get('faction') or '', rule.get('subculture') or ''
        if (faction or culture) and re.fullmatch(r'[\w.-]*', faction + culture, re.ASCII):
            rules.add(faction + ',' + culture)
    fields = [unit['id'], _text(unit['mod'], 240), _text(unit['loc'], 300), _text(unit['label']),
              _text(unit['category']), str(unit['category_order']), _text(unit['category_label'], 48),
              _text(unit['unit_type']), str(unit['recruitment_cost']), str(unit['upkeep_cost']),
              _text(unit['icon'], 400), ';'.join(sorted(rules)), _text(unit['details'], 480),
              '1' if unit['shanhai'] else '0']
    return '|'.join(fields) + '|'


def _catalog_loc(units):
    values = [_catalog_line(unit) for unit in units]
    token = sha('\n'.join(values).encode())[:16]
    header = f'{API}|{GAME_VERSION}|{len(values)}|{token}'
    return encode_loc([(TOKEN, header, False)] + [
        (f'wh3pt_elites_{token}_{i}', value, False) for i, value in enumerate(values, 1)])


def _payload(files, metadata):
    if set(files) - ALLOWED - (mod_extras.ALLOWED if metadata.get('extras') else set()) - mod_army.ALLOWED:
        raise ValueError('精英包中出现意外文件')
    check_startup_tables(files)
    marker = {**metadata, 'content': content_digest(files)}
    files[MARKER] = json.dumps(marker, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return write_pack(files, pack_type=3, compress=True), marker['content']


def generate(game, ca=None, previous='', *, modules=Modules(), installed=None, replay=None, order=None):
    """Build a preview in memory only. An empty preview never removes an old pack."""
    game = game_path(game)
    index = safety.UnitSafety()
    raw_packs = {}
    inputs = capture(game, ca, tables=index, raw_packs=raw_packs, modules=modules, order=order)
    if not inputs.sources or not (modules.elites or modules.extras or modules.army):
        return Preview(game, inputs, [], [], b'', previous, modules=modules)
    if modules.elites or modules.gear:
        wanted = (LOOKUPS | safety.TABLES) if modules.elites else mod_extras.ABILITY_TABLES
        _extract(read_pack(game / 'data/db.pack',
                           lambda n: n.startswith('db\\') and n.split('\\')[1] in wanted), index)
        index.stock_assets(game)
    payload, content, files = b'', '', {}
    units, skipped, sources = [], [], {}
    if modules.elites:
        mods = ModRegiments(inputs.selection, extra_pools={SPECIAL}, preloaded=raw_packs)
        if mods.issues:
            raise ValueError('部分启用包无法完整读取\n' + '\n'.join(mods.issues[:8]))
        catalog = strategic_catalog(game, mods)
        units, valid = _select_units(catalog, mods, index)
        skipped = mods.issues
        if units:
            files = native_recruitment_files(game, {'units': units}, mods, preload=True)
            _validate_rows(files, mods.sources, valid)
            files[LOC] = _catalog_loc(units)
            sources = mods.sources
    gear, buffs, notes, scan = [], [], [], None
    # Launch checks, atomic replacement and backup restore must reproduce the
    # selected package, even if a later campaign has overwritten the snapshot.
    if modules.gear and (replay is None or 'gear_scan' in replay):
        scan = gear_scan.Scan(inputs.gear_signature)
        if replay is None:
            scan.read(game, GAME_VERSION, installed, inputs.signature, selection=inputs.selection)
        elif replay['signature'] == inputs.signature:
            scan.saved = replay['gear_scan']
    if modules.extras:
        gear, buffs, extension = mod_extras.generate(game, raw_packs, skipped, modules, index,
                                                    notes, mods.labels if modules.elites else None, scan)
        files.update(extension)
    army = []
    if modules.army:
        army, extension = mod_army.generate(game, raw_packs, modules, skipped, index.warnings,
                                           mods.labels if modules.elites else None)
        files.update(extension)
    if files:
        meta = dict(api=API, version=VERSION, game=GAME_VERSION, signature=inputs.signature,
                    database=inputs.database, sources=inputs.sources, units=sources, modules=asdict(modules))
        if modules.army:
            meta['army'] = len(army)
        if modules.extras:
            meta['extras'] = dict(gear=len(gear), buffs=len(buffs))
            if scan and mod_extras.LOC in files:
                meta['gear_scan'] = gear_scan.validate_saved(scan.used)
        payload, content = _payload(files, meta)
    if selection_for(game, ca, order=order).signature != inputs.selection.signature or database_digest(game) != inputs.database:
        raise ValueError('扫描期间清单或文件发生变化，请重新扫描')
    return Preview(game, inputs, units, skipped, payload, previous, content, tuple(index.warnings),
                   tuple(gear), tuple(buffs), modules, tuple(notes), scan, tuple(army))


def inspect_pack(path):
    """Recognise *only* our own data-only package, including its catalog and input record."""
    path = Path(path)
    with path.open('rb') as stream:
        if stream.read(16) != b'PFH5\x03' + bytes(11) or path.stat().st_size > 64000000:
            raise ValueError('不是本工具生成的普通 Mod 精英包')
    try:
        files = read_pack(path, mod_scan=True)
        meta = json.loads(files.pop(MARKER))
        if (not isinstance(meta, dict) or meta.get('api') != API or meta.get('game') != GAME_VERSION
                or not isinstance(meta.get('version'), str) or not isinstance(meta.get('sources'), list)
                or meta.get('content') != content_digest(files) or set(files) - ALLOWED - mod_extras.ALLOWED - mod_army.ALLOWED):
            raise ValueError('精英包文件或协议不匹配')
        order = sha(json.dumps([API, GAME_VERSION, meta['database'], meta['sources']], sort_keys=True).encode())
        if meta['signature'] != order:
            raise ValueError('精英包来源记录已损坏')
        ids = meta['units']
        modules = Modules.from_pack(meta)
        if modules.army != ('army' in meta):
            raise ValueError('军队技能开关与目录不符')
        mod_army.validate(files, meta.get('army', 0))
        catalog = mod_extras.validate(files, meta.get('extras'))
        # Derived only from the validated local directories, never user metadata.
        meta.pop('_catalog_ids', None)
        meta.pop('_gear_token', None)
        meta.pop('_gear_source', None)
        if catalog:
            meta['_catalog_ids'] = catalog
        if modules.gear and mod_extras.LOC in files:
            labels = {k: v for k, v, _ in decode_loc(files[mod_extras.LOC])}
            meta['_gear_token'] = labels.get('wh3pt_mod_gear_manifest', '').split('|')[-1]
            if 'gear_scan' in meta:
                hints = gear_scan.validate_saved(meta['gear_scan'])
                meta['_gear_source'] = labels.get(gear_scan.SOURCE, '')
                if not re.fullmatch('[0-9a-f]{64}', meta['_gear_source']) or not set(hints) <= set(catalog['gear']):
                    raise ValueError('装备补全与来源不符')
            elif gear_scan.SOURCE in labels:
                raise ValueError('装备补全记录缺失')
        elif 'gear_scan' in meta:
            raise ValueError('缺少装备补全目录')
        counts = meta.get('extras', {})
        if (modules.extras != ('extras' in meta) or (not modules.elites and ids)
                or (not modules.gear and counts.get('gear')) or (not modules.buffs and counts.get('buffs'))):
            raise ValueError('开关和实际预加载内容不符')
        if ids == {} and (mod_extras.LOC in files or mod_army.LOC in files) and not set(files).intersection(ALLOWED):
            return meta
        loc = decode_loc(files[LOC])
        values = [r[1] for r in loc[1:]]
        token = sha('\n'.join(values).encode())[:16]
        table = 'main_units_tables'
        keys = {r['unit'] for r in decode(table, files[f'db\\{table}\\wh3pt_mod_elites'])[1]}
        if (not isinstance(ids, dict) or not 0 < len(ids) <= MAX_UNITS or len(values) != len(ids)
                or loc[0][:2] != (TOKEN, f'{API}|{GAME_VERSION}|{len(ids)}|{token}')
                or any(row[0] != f'wh3pt_elites_{token}_{i}' for i, row in enumerate(loc[1:], 1))
                or any(line.count('|') != 14 or not line.endswith(('|0|', '|1|')) for line in values)
                or {line.split('|', 1)[0] for line in values} != set(ids)
                or keys != {'wh3pt_ror_' + key for key in ids}):
            raise ValueError('精英包目录和兵种记录不符')
        return meta
    except (ValueError, KeyError, TypeError, IndexError, struct.error) as exc:
        raise ValueError(f'同名文件不属于本工具或已损坏，已保留原文件。{exc}') from exc
