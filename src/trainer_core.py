from pathlib import Path
from functools import wraps
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, asdict, field
from pack_io import read_pack, write_pack, db_header
from database import decode, encode, SCHEMA
from game_compat import MANIFEST, MARKER, MARKER_FILE, make_manifest, read_manifest, seal_manifest, verify_contents
from attributes import ATTRIBUTES, NEGATIVE, SCOPE_CORRECTIONS, templates, validate_value
from shop_addon import SHOP_FILENAME, safe_shop_entries
from ballistic_addon import BALLISTIC_FILENAME, safe_ballistic_entries

VERSION = '2.48.2'
PACK_NAME = 'zz_wh3_personal_trainer.pack'
CAP_VALUE_RANGE = (0, 100000000)  # healing_percentage_cap, as a multiple of unit health
ROOT = Path(__file__).parent
FROZEN = getattr(sys, 'frozen', False)
# Frozen: beside the exe, with bundled data unpacked to ROOT. From source: the repository.
HOME = Path(sys.executable).parent if FROZEN else ROOT.parent
RESOURCE_DIR = ROOT if FROZEN else HOME
REFERENCE = RESOURCE_DIR / 'reference'
OUTPUT = HOME / 'output'
BUNDLE = (ROOT if FROZEN else HOME) / 'output/ingame' / PACK_NAME
MODS = {
    'building': ('2789869874', 'cpecific_building_quick_upgrade.pack'),
    'cap': ('2789900649', 'no regen cap.pack'),
    'blood': ('2935493705', '@!!!blood_returning+12.5.pack'),
}
EFFECTS = {
    'vigour': 'wh2_dlc10_effect_attribute_enable_perfect_vigour',
    'unbreakable': 'wh_main_effect_attribute_enable_unbreakable',
    'vanguard': 'wh_main_effect_attribute_enable_vanguard_deployment',
    'attrition': 'wh_main_effect_force_army_campaign_attrition_all_immunity',
    'foreign_replenishment': 'wh2_twa03_effect_blood_voyage_foreign_replenishment',
    'replenishment_cap': 'wh_main_ignore_replenishment_cap',
}
# These exact source->target layouts were inspected against the local game.
REVIEWED_MIGRATIONS = frozenset({
    ('special_ability_phases_tables', 41, 44),
    ('special_ability_phases_tables', 40, 44),
    ('unit_special_abilities_tables', 66, 74),
    ('rituals_tables', 0, 4),
    ('battle_vortexs_tables', 17, 20),
    ('projectiles_tables', 51, 53),
})


def additive_change(table, old, new):
    """Only new columns: every old column survives with its type, so rows carry over."""
    current = {f['name']: f['type'] for f in SCHEMA[table][str(new)]}
    return all(current.get(f['name']) == f['type'] for f in SCHEMA[table][str(old)])


def migrate_fields(table, old, current, rows, base_rows):
    previous = {f['name'] for f in SCHEMA[table][str(old)]}
    fields = SCHEMA[table][str(current)]
    added = [f['name'] for f in fields if f['name'] not in previous]
    if not added:
        return
    keys = [f['name'] for f in fields if f.get('is_key')]
    if not keys or not set(keys).issubset(previous):
        raise ValueError(f'需要人工迁移：{table} v{old} → v{current} 缺少可匹配的完整主键')
    originals = {}
    for record in base_rows:
        key = tuple(record[k] for k in keys)
        values = {k: record[k] for k in added}
        if key in originals and originals[key] != values:
            raise ValueError(f'原版表的主键对应多组新增值：{table} {key}')
        originals[key] = values
    for row in rows:
        row.update(originals.get(tuple(row[k] for k in keys), {}))


def native_ability_ids(game):
    table = 'unit_special_abilities_tables'
    parts = read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\' + table + '\\'))
    return {row['unique_id'] for data in parts.values() for row in decode(table, data)[1]}


def allocate_ability_id(occupied, preferred):
    while preferred in occupied:
        preferred += 1
    occupied.add(preferred)
    return preferred


def self_restoration_rows(table, rows, ability_key):
    """Remove inherited aura/CP/recharge side effects for one known ability."""
    if table == 'unit_special_abilities_tables':
        key_field = 'key'
        changes = dict(effect_range=0, num_effected_friendly_units=0,
                       update_targets_every_frame=False, additional_melee_cp=0)
    elif table == 'special_ability_phases_tables':
        key_field, changes = 'id', dict(ability_recharge_change=0)
    elif table == 'special_ability_to_special_ability_phase_junctions_tables':
        key_field, changes = 'special_ability', dict(target_friends=False)
    else:
        return
    for row in rows:
        if row.get(key_field) == ability_key:
            row.update(changes)


def repeating_ammo_rows(table, rows, ability_key, interval):
    """Ammo is granted on phase application, so an infinite phase grants once.

    Native Endless Drum/Unending Volley use finite passive activations and
    unlimited uses. A finite self phase with no cooldown repeats the grant;
    hp_change_frequency controls healing and cannot schedule ammunition.
    """
    self_restoration_rows(table, rows, ability_key)
    if table == 'unit_special_abilities_tables':
        for row in rows:
            if row.get('key') == ability_key:
                row.update(active_time=interval, recharge_time=0, initial_recharge=0,
                           num_uses=-1, passive=True)
    elif table == 'special_ability_phases_tables':
        for row in rows:
            if row.get('id') == ability_key:
                row.update(duration=interval, heal_amount=0, resurrect=False,
                           unbreakable=False, freeze_fatigue=False, freeze_recharge=False,
                           fatigue_change_ratio=0, inspiration_aura_range_mod=0,
                           mana_regen_mod=0, mana_max_depletion_mod=0, damage_amount=0,
                           barrier_heal_amount=0, execute_ratio=0)
    elif table == 'unit_abilities_to_additional_ui_effects_juncs_tables':
        for row in rows:
            if row.get('ability') == ability_key:
                row['effect'] = 'wh2_dlc11_all_replenish_ammo'


def separate_repeating_ammo(files, ability_key, ammo_key, interval, unique_id):
    """Keep healing/stat phases infinite; add one independently cycling ammo ability.

    The existing enable effect grants both abilities, preserving human-only
    handicap scopes and all original preset effects without a second campaign
    effect or a Lua battle timer.
    """
    identities = {
        'unit_special_abilities_tables': 'key',
        'special_ability_phases_tables': 'id',
        'special_ability_to_special_ability_phase_junctions_tables': 'special_ability',
        'unit_abilities_tables': 'key',
        'unit_abilities_to_additional_ui_effects_juncs_tables': 'ability',
        'effect_bonus_value_unit_ability_junctions_tables': 'unit_ability',
    }
    for name, data in list(files.items()):
        if not name.startswith('db\\'):
            continue
        table = name.split('\\')[1]
        identity = identities.get(table)
        if not identity:
            continue
        version, rows = decode(table, data)
        clones = []
        for row in rows:
            if row.get(identity) != ability_key:
                continue
            clone = {key: ammo_key if value == ability_key else value for key, value in row.items()}
            if table == 'special_ability_phases_tables':
                row['replenish_ammo'] = 0
            elif table == 'unit_special_abilities_tables':
                clone['unique_id'] = unique_id
            elif table == 'unit_abilities_tables':
                clone['requires_effect_enabling'] = True
            clones.append(clone)
        if clones:
            repeating_ammo_rows(table, clones, ammo_key, interval)
            files[name] = encode(table, version, rows + clones)

@dataclass
class Options:
    building: bool = False
    cap: bool = False
    cap_value: float = 50.0
    regeneration: bool = False
    heal_percent: float = 12.5
    resurrection: bool = False
    ammunition: bool = False
    reload: bool = False
    vigour: bool = False
    unbreakable: bool = False
    vanguard: bool = False
    attrition: bool = False
    foreign_replenishment: bool = False
    replenishment_cap: bool = False
    local_mods: list = field(default_factory=list)
    attributes: dict = field(default_factory=dict)
    ammo_percent: float = 50.0
    reload_value: float = 20.0
    foreign_value: float = 100.0

    def validate(self):
        for name, low, high in [('cap_value', *CAP_VALUE_RANGE), ('heal_percent', 0.01, 100), ('ammo_percent', 0, 100), ('reload_value', 0, 500), ('foreign_value', 0, 500)]:
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'{name} 必须在 {low}～{high} 之间')
        for name, value in asdict(self).items():
            if name not in ('cap_value', 'heal_percent', 'local_mods', 'attributes', 'ammo_percent', 'reload_value', 'foreign_value') and type(value) is not bool:
                raise ValueError(f'{name} 必须是开关')
        if self.resurrection and not self.regeneration:
            raise ValueError('复活需要同时开启“持续回血”，请勾选持续回血并设置回复比例')
        if not isinstance(self.local_mods, list) or any(not isinstance(n, str) or Path(n).name != n or '/' in n or '\\' in n for n in self.local_mods):
            raise ValueError('非法本地 Mod 名称')
        if not isinstance(self.attributes, dict):
            raise ValueError('属性配置必须是字典')
        for key, value in self.attributes.items():
            validate_value(key, value)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def game_path(path):
    text = str(path or '').strip().strip('"').strip("'")
    if not text:
        raise ValueError('请选择包含 Warhammer3.exe 和 data/db.pack 的游戏目录')
    path = Path(text).absolute()
    if path.name.lower() == 'data' and (path.parent / 'Warhammer3.exe').is_file():
        path = path.parent
    if not (path / 'Warhammer3.exe').is_file() or not (path / 'data/db.pack').is_file():
        raise ValueError('请选择包含 Warhammer3.exe 和 data/db.pack 的游戏目录')
    return path.resolve()


_VDF_KV_PATTERN = re.compile(r'"([^"]+)"\s+"([^"]+)"')
STEAM_APP_ID = '1142710'
STEAM_FOLDER_NAME = 'Total War WARHAMMER III'


def parse_library_folders(vdf_text):
    """Extract library root paths from Steam's libraryfolders.vdf (v1 and v2 formats)."""
    folders = []
    for key, raw_val in _VDF_KV_PATTERN.findall(vdf_text or ''):
        if key == 'path' or (key.isdigit() and (':' in raw_val or raw_val.startswith('/'))):
            cleaned = raw_val.replace('\\\\', '\\').strip()
            if cleaned and cleaned not in folders:
                folders.append(cleaned)
    return folders


def _steam_manifest_fields(acf_path):
    try:
        text = Path(acf_path).read_text(encoding='utf-8-sig')
    except (OSError, UnicodeError):
        return {}
    return {key.lower(): val.replace('\\\\', '\\').strip()
            for key, val in _VDF_KV_PATTERN.findall(text)}


def steam_game_dir(path):
    """Only allow direct launch for the selected Steam library's own WH3 install."""
    if not path:
        return None
    try:
        game = game_path(path)
    except (OSError, ValueError):
        return None
    common = game.parent
    if common.name.lower() != 'common' or common.parent.name.lower() != 'steamapps':
        return None
    fields = _steam_manifest_fields(common.parent / f'appmanifest_{STEAM_APP_ID}.acf')
    if fields.get('appid') == STEAM_APP_ID and fields.get('installdir', '').casefold() == game.name.casefold():
        return game
    return None


def _valid_game_dir(candidate):
    if not candidate:
        return None
    try:
        p = Path(candidate)
        if p.name.lower() == 'data' and (p.parent / 'Warhammer3.exe').is_file():
            p = p.parent
        if (p / 'Warhammer3.exe').is_file() and (p / 'data/db.pack').is_file():
            return str(p.resolve())
    except OSError:
        return None
    return None


def _registry_candidates():
    if os.name != 'nt':
        return [], []
    direct, steam_roots = [], []
    try:
        import winreg
        uninstall_keys = [
            (winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App {STEAM_APP_ID}'),
            (winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Steam App {STEAM_APP_ID}'),
        ]
        for hive, subkey in uninstall_keys:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    loc, _ = winreg.QueryValueEx(k, 'InstallLocation')
                    if isinstance(loc, str) and loc.strip():
                        direct.append(loc.strip())
            except OSError:
                pass
        steam_keys = [
            (winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam', 'SteamPath'),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath'),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Valve\Steam', 'InstallPath'),
        ]
        for hive, subkey, value_name in steam_keys:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, value_name)
                    if isinstance(val, str) and val.strip():
                        steam_roots.append(val.strip())
            except OSError:
                pass
    except Exception:
        pass
    return direct, steam_roots


def user_data_dir():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'WH3PersonalTrainer'


def discover_game(default='', roots=None):
    """Locate Total War: WARHAMMER III across Registry, Steam libraries, and drives."""
    seen_libs = set()
    lib_queue = []

    def enqueue_lib(path):
        if not path:
            return
        norm = os.path.normcase(str(path))
        if norm not in seen_libs:
            seen_libs.add(norm)
            lib_queue.append(Path(path))

    if roots is not None:
        for r in roots:
            hit = _valid_game_dir(r)
            if hit:
                return hit
            enqueue_lib(r)
    else:
        saved_game = None
        try:
            saved_file = user_data_dir() / 'settings.json'
            if saved_file.is_file():
                saved_data = json.loads(saved_file.read_text(encoding='utf-8'))
                if isinstance(saved_data, dict):
                    raw_game = saved_data.get('game') or saved_data.get('game_path')
                    if isinstance(raw_game, str) and raw_game:
                        saved_game = raw_game
        except (OSError, ValueError):
            saved_game = None
        direct_hits, reg_steam_roots = _registry_candidates()
        for cand in ([saved_game] if saved_game else []) + direct_hits + ([default] if default else []):
            hit = _valid_game_dir(cand)
            if hit:
                return hit
        for sroot in reg_steam_roots:
            enqueue_lib(sroot)
        if default:
            p_def = Path(default)
            if p_def.parent.name.lower() == 'common' and p_def.parent.parent.name.lower() == 'steamapps':
                enqueue_lib(p_def.parent.parent.parent)
        for code in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
            drive = f'{code}:\\'
            if os.name == 'nt':
                try:
                    import ctypes
                    if ctypes.windll.kernel32.GetDriveTypeW(drive) != 3:
                        continue
                except (AttributeError, OSError):
                    pass
            if not os.path.exists(drive):
                continue
            for rel in ('SteamLibrary', 'Steam', 'Program Files (x86)\\Steam', 'Program Files\\Steam', 'Games\\Steam'):
                cand_root = Path(drive) / rel
                if cand_root.is_dir():
                    enqueue_lib(cand_root)

    idx = 0
    while idx < len(lib_queue):
        lib = lib_queue[idx]
        idx += 1
        steamapps = lib / 'steamapps' if (lib / 'steamapps').is_dir() else lib
        vdf = steamapps / 'libraryfolders.vdf'
        if vdf.is_file():
            try:
                for extra in parse_library_folders(vdf.read_text(encoding='utf-8', errors='ignore')):
                    enqueue_lib(extra)
            except OSError:
                pass
        acf = steamapps / f'appmanifest_{STEAM_APP_ID}.acf'
        custom_dir = _steam_manifest_fields(acf).get('installdir') if acf.is_file() else None
        folder_names = ([custom_dir] if custom_dir and custom_dir != STEAM_FOLDER_NAME else []) + [STEAM_FOLDER_NAME]
        for folder in folder_names:
            for base in (steamapps / 'common' / folder, lib / 'common' / folder, lib / folder):
                hit = _valid_game_dir(base)
                if hit:
                    return hit

    return default


GAME = os.environ.get('WH3_GAME_DIR') or discover_game()


def discover(game, workshop=None, local_dir=None):
    game = game_path(game)
    root = Path(workshop) if workshop else game.parent.parent / 'workshop/content/1142710'
    local = Path(local_dir) if local_dir else REFERENCE
    found = {}
    for key, (ident, name) in MODS.items():
        bundled, workshop_file = local / 'workshop' / name, root / ident / name
        candidates = [workshop_file, bundled] if workshop else [bundled, workshop_file]
        candidates.append(game / 'data' / name)
        found[key] = next((p for p in candidates if p.is_file()), None)
    return found


def build(game, options, workshop=None, local_dir=None):
    options.validate()
    game = game_path(game)
    local_dir = Path(local_dir) if local_dir else REFERENCE
    found = discover(game, workshop, local_dir)
    files, sources, migrations, warnings, ballistic_migrations = {}, [], [], [], []
    loaded = {}
    def source(key):
        if key not in loaded:
            if not found[key]:
                raise ValueError('缺少本地旧 Mod：' + MODS[key][1])
            data = found[key].read_bytes()
            loaded[key] = read_pack(found[key])
            sources.append({'path': str(found[key]), 'sha256': sha(data)})
        return loaded[key]
    if options.building:
        files.update({n: b for n, b in source('building').items() if not n.endswith('.rpfm_reserved')})
    ability = options.regeneration or options.resurrection or options.ammunition or options.reload
    if ability or any(getattr(options, key) for key in EFFECTS):
        for name, data in source('blood').items():
            if not name.startswith('db\\'):
                continue
            table = name.split('\\')[1]
            if table == '_kv_unit_ability_scaling_rules_tables':
                continue  # cap is independently selected; never merge two conflicting rows
            version, rows = decode(table, data)
            if table == 'campaign_difficulty_handicap_effects_tables':
                keep = {effect for key, effect in EFFECTS.items() if getattr(options, key)}
                if ability:
                    keep.add('blood_returning')
                rows = [r for r in rows if r['human'] and r['effect'] in keep]
                for row in rows:
                    if row['effect'] == EFFECTS['foreign_replenishment']:
                        row['effect_value'] = options.foreign_value
            elif not ability:
                continue
            if table == 'special_ability_phases_tables':
                for row in rows:
                    row.update(heal_amount=options.heal_percent / 100 if options.regeneration else 0,
                               resurrect=options.resurrection, replenish_ammo=options.ammo_percent / 100 if options.ammunition else 0,
                               freeze_fatigue=False, unbreakable=False)
            self_restoration_rows(table, rows, 'blood')
            if table == 'special_ability_phase_stat_effects_tables' and not options.reload:
                continue
            if table == 'special_ability_phase_stat_effects_tables':
                for row in rows:
                    if row['stat'] == 'stat_reloading':
                        row['value'] = options.reload_value
            if rows:
                files['db\\' + table + '\\zz_wh3_personal_trainer'] = encode(table, version, rows)
        if options.ammunition:
            if options.regeneration or options.reload:
                separate_repeating_ammo(files, 'blood', 'wh3pt_static_ammo', 1,
                                        allocate_ability_id(native_ability_ids(game), 1910401))
            else:
                for name, data in list(files.items()):
                    if name.startswith('db\\'):
                        table = name.split('\\')[1]
                        version, rows = decode(table, data)
                        repeating_ammo_rows(table, rows, 'blood', 1)
                        files[name] = encode(table, version, rows)
    if options.cap:
        for name, data in source('cap').items():
            if name.startswith('db\\'):
                table = name.split('\\')[1]
                version, rows = decode(table, data)
                if len(rows) != 1 or rows[0].get('key') != 'healing_percentage_cap':
                    raise ValueError('回血上限 Mod 内容已变化，请重新检查')
                rows[0]['value'] = options.cap_value
                files['db\\' + table + '\\zz_wh3_personal_trainer'] = encode(table, version, rows)
    if options.attributes:
        available = templates(local_dir, warnings)
        edited_rows = []
        for key, value in options.attributes.items():
            if key not in available:
                raise ValueError('缺少属性参考包：' + ATTRIBUTES[key][0])
            path, rows = available[key]
            sources.append({'path': str(path), 'sha256': sha(path.read_bytes()), 'attribute': key})
            edited_rows.extend(dict(row, effect=ATTRIBUTES[key][1], effect_value=-value if key in NEGATIVE else value,
                                    effect_scope=SCOPE_CORRECTIONS.get(key, row['effect_scope'])) for row in rows)
        files['db\\campaign_difficulty_handicap_effects_tables\\zz_custom_attributes'] = encode('campaign_difficulty_handicap_effects_tables', 0, edited_rows)
    for filename in options.local_mods:
        path = local_dir / filename
        if not path.is_file() or path.suffix.lower() != '.pack':
            raise ValueError('找不到所选本地 Mod：' + filename)
        entries = read_pack(path)
        sources.append({'path': str(path), 'sha256': sha(path.read_bytes())})
        if filename == SHOP_FILENAME:
            entries = safe_shop_entries(entries)
            warnings.append('神器附加模块仅为人类基斯里夫四神祈祷奖励，支持现版军队／行省及旧版入口；保留当前游戏的仪式、消耗、冷却与祈祷效果，不包含恐虐或通用商店；已移除旧包在当前游戏中不存在的魔风加成。')
        if filename == BALLISTIC_FILENAME:
            entries, ballistic_report = safe_ballistic_entries(game, entries)
            ballistic_migrations.append(ballistic_report)
            skipped = sum(len(v) for v in ballistic_report['unmigrated_legacy_keys'].values())
            warnings.append(f'弹道包仅向当前原生已有记录移植白名单数值与友伤开关；保留当前合法引用/枚举/新增字段；{skipped} 个未核验旧独有键未合并，可能同时影响敌方，实际游戏表现待验证。')
        for name, data in entries.items():
            if name.endswith('.rpfm_reserved'):
                continue
            if name.startswith('db\\'):
                table = name.split('\\')[1]
                # An explicitly selected cap overrides the bundled cap parameter.
                if table == '_kv_unit_ability_scaling_rules_tables' and options.cap:
                    continue
                if table == 'projectiles_tables' and filename != BALLISTIC_FILENAME:
                    warnings.append(filename + '：全局弹道/爆炸/漩涡覆盖，可能同时影响敌方；保留旧 Mod 数值，游戏效果待验证。')
                unique = sha(filename.encode())[:12]
                name = 'db\\' + table + '\\zz_local_' + unique
            if name in files and files[name] != data:
                raise ValueError('所选 Mod 包含冲突文件：' + name)
            files[name] = data
    if not files:
        raise ValueError('请至少选择一项功能；停用全部功能请使用“卸载本修改器”')
    handicap = 'campaign_difficulty_handicap_effects_tables'
    tables = {n.split('\\')[1] for n in files if n.startswith('db\\')}
    base = read_pack(game / 'data/db.pack', lambda n: n.startswith('db\\') and n.split('\\')[1] in tables)
    versions = {}
    for name, data in base.items():
        table = name.split('\\')[1]
        version = db_header(data)[0]
        if table in versions and versions[table] != version:
            raise ValueError('基础表存在多个版本：' + table)
        versions[table] = version
    for name in list(files):
        if not name.startswith('db\\'):
            continue
        table = name.split('\\')[1]
        old, rows = decode(table, files[name])
        current = versions.get(table)
        if current is None or str(current) not in SCHEMA[table]:
            raise ValueError('当前游戏表版本尚不支持：' + table + ' ' + str(current))
        if old != current:
            if (table, old, current) not in REVIEWED_MIGRATIONS:
                if not additive_change(table, old, current):
                    raise ValueError(f'需要人工迁移：{table} {old} → {current}')
                warnings.append(f'{table} {old} → {current}：已自动补齐新增字段，尚未人工核对。')
            migrations.append(f'{table}: {old} → {current}')
            # Preserve new fields on vanilla rows instead of resetting them to defaults.
            base_rows = []
            for base_name, base_data in base.items():
                if base_name.startswith('db\\' + table + '\\'):
                    base_rows.extend(decode(table, base_data)[1])
            migrate_fields(table, old, current, rows, base_rows)
            removed = {f['name'] for f in SCHEMA[table][str(old)]} - {f['name'] for f in SCHEMA[table][str(current)]}
            if removed:
                warnings.append(f'{table} v{current} 已移除旧字段：' + '、'.join(sorted(removed)))
        files[name] = encode(table, current, rows)
        decode(table, files[name])
    # Merge handicap rows by their actual composite key after migration. Reject conflicting presets.
    merged, handicap_version = {}, versions.get(handicap, 0)
    for name in list(files):
        if name.startswith('db\\' + handicap + '\\'):
            handicap_version, rows = decode(handicap, files.pop(name))
            for row in rows:
                key = tuple((k, v) for k, v in sorted(row.items()) if k != 'effect_value')
                if key in merged and merged[key]['effect_value'] != row['effect_value']:
                    raise ValueError('效果数值冲突，请只保留一种强度：' + row['effect'])
                merged[key] = row
    if merged:
        files['db\\' + handicap + '\\zz_wh3_personal_trainer'] = encode(handicap, handicap_version, list(merged.values()))
    # Detect cross-pack DB key collisions, including differently named preset files.
    table_keys = {}
    for name, data in files.items():
        if not name.startswith('db\\'):
            continue
        table = name.split('\\')[1]
        ver, rows = decode(table, data)
        if table == handicap:
            continue
        key_cols = [f['name'] for f in SCHEMA[table][str(ver)] if f.get('is_key')]
        for row in rows:
            identity = tuple(row[k] for k in key_cols) if key_cols else row.get('key', row.get('id'))
            if identity is not None and identity != ():
                key = (table, identity)
                if key in table_keys:
                    raise ValueError('重复的预设数据，请只选择一种：' + table + '/' + str(identity))
                table_keys[key] = name
    # Marker belongs only to this application and is checked before replacing/removing a pack.
    files[MARKER_FILE] = MARKER
    files[MANIFEST] = make_manifest(game, tables, VERSION)
    seal_manifest(files)
    payload = write_pack(files)
    return payload, {'options': asdict(options), 'sources': sources, 'migrations': migrations,
                     'files': sorted(files), 'sha256': sha(payload), 'warnings': warnings,
                     'ballistic_migrations': ballistic_migrations,
                     'validation': 'Offline only; in-game behavior not verified'}


def atomic_write(path, data):
    import time
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.wh3-trainer-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        delays = (0.05, 0.1, 0.2, 0.4, 0.8)
        for attempt, delay in enumerate(delays):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == len(delays) - 1:
                    raise
                time.sleep(delay)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def running():
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_void_p),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', ctypes.c_long),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    invalid = wintypes.HANDLE(-1).value
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == invalid:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return False
        while True:
            if entry.szExeFile.lower() == 'warhammer3.exe':
                return True
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
        return False
    finally:
        kernel32.CloseHandle(snap)


def owned(path):
    entries = read_pack(path, lambda n: n == MARKER_FILE)
    if entries.get(MARKER_FILE) not in (MARKER, b'WH3-PERSONAL-TRAINER-v1'):
        raise ValueError('目标同名文件不属于本修改器，已拒绝覆盖或删除')


def pack_target(game):
    data = game_path(game) / 'data'
    target = data / PACK_NAME
    if any(p.is_symlink() or p.is_junction() for p in (data, target)):
        raise ValueError('修改器包和 data 目录不能是链接或目录联接点')
    if target.exists() and not target.is_file():
        raise ValueError('修改器包路径已被目录占用')
    return target


def backup_pack(target, history):
    old = target.read_bytes()
    digest = sha(old)
    name = digest + '.pack'

    def write_safe(folder):
        folder = Path(folder)
        if folder.is_symlink() or folder.is_junction():
            raise OSError('备份目录不能是链接')
        dest = folder / name
        if dest.is_symlink() or dest.is_junction() or dest.is_dir():
            raise OSError('备份路径异常')
        if dest.is_file() and sha(dest.read_bytes()) == digest:
            return dest
        atomic_write(dest, old)
        return dest

    try:
        return write_safe(history)
    except OSError:
        fallback = user_data_dir() / 'history'
        try:
            return write_safe(fallback)
        except OSError as exc:
            raise OSError(f'备份写入失败，原包已保留。备用位置：{fallback / name}') from exc


def newer_version(installed, candidate):
    def parts(value):
        if isinstance(value, str) and re.fullmatch(r'\d+(?:\.\d+)*', value):
            numbers = [int(n) for n in value.split('.')]
            while numbers and numbers[-1] == 0:
                numbers.pop()
            return tuple(numbers)
        return None
    old, new = parts(installed), parts(candidate)
    return old is not None and new is not None and old > new


def exclusive_pack_operation(operation):
    """Serialize installers working on the same game, including separate EXE processes."""
    @wraps(operation)
    def run(game, *args, **kwargs):
        target = pack_target(game)
        key = sha(os.path.normcase(str(target)).encode('utf-8'))
        lock = Path(tempfile.gettempdir()) / ('wh3pt-' + key + '.lock')
        with lock.open('a+b') as stream:
            stream.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError('该游戏目录正在被另一项安装操作使用，请稍后重试') from exc
            return operation(game, *args, **kwargs)
    return run


@exclusive_pack_operation
def quarantine_conflict(game):
    """Preserve the conflicting file on the same volume, outside the game's *.pack list."""
    target = pack_target(game)
    if running():
        raise ValueError('请先退出游戏，再隔离冲突包')
    try:
        owned(target)
    except ValueError:
        pass
    else:
        raise ValueError('这是可识别的修改器包，请使用卸载或重新安装')
    destination = target.with_name(target.name + '.' + uuid.uuid4().hex[:12] + '.disabled')
    target.rename(destination)
    return destination


@exclusive_pack_operation
def install(game, payload, history):
    target = pack_target(game)
    if running():
        raise ValueError('请先退出游戏，再安装或更新功能')
    # Validate payload and ownership using an isolated local file before touching game data.
    with tempfile.TemporaryDirectory() as tmp:
        check = Path(tmp) / PACK_NAME
        check.write_bytes(payload)
        owned(check)
        manifest = read_manifest(check)
        verify_contents(check, manifest)
        incoming = (manifest or {}).get('trainer_version', VERSION)
    if manifest and 'slots' in (manifest.get('addons') or {}).get('enabled', ()):
        # A Steam update or launcher change during a build invalidates its maps.
        from mixer_slots import check_mode
        check_mode(game, manifest)
    saved = None
    if target.exists():
        owned(target)
        try:
            installed = (read_manifest(target) or {}).get('trainer_version')
        except ValueError:
            installed = None  # An intact ownership marker still permits a backed-up repair.
        if newer_version(installed, incoming):
            raise ValueError(f'已安装较新版本 {installed}，请使用对应版本或更新的安装器')
        saved = backup_pack(target, history)
    atomic_write(target, payload)
    if sha(target.read_bytes()) != sha(payload):
        try:
            if saved is not None and saved.is_file():
                atomic_write(target, saved.read_bytes())
            elif target.is_file():
                target.unlink()
        except OSError:
            pass
        raise IOError('安装回读不一致')
    return target


@exclusive_pack_operation
def uninstall(game, history):
    target = pack_target(game)
    if running():
        raise ValueError('请先退出游戏')
    if not target.exists():
        return False
    owned(target)
    backup_pack(target, history)
    target.unlink()
    return True
