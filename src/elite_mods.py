"""Installer-only WH3 mod selection. Never infer activation from subscriptions."""
from dataclasses import dataclass
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import struct

from database import decode, fields_of
from pack_io import read_pack
from strategic_data import ROR_JUNCTION_FIELDS, SOURCE_TABLES, read_labels
from trainer_core import PACK_NAME

# Match the command itself even if its argument is malformed. A half-read
# load order must not silently replace a previously working preloaded roster.
_DIRECTIVE = re.compile(
    r'(?im)(?:^|;)[ \t]*(?:(?://|#|--)[^\r\n]*|'
    r'(add_working_directory|working_directory|mod|exclude_pack_file)\b'
    r'(?:[ \t]++(?:"([^"\r\n]+)"|([^;"\r\n]++))(?=[ \t]*(?:;|\r?$)))?)')


@dataclass(frozen=True)
class Selection:
    paths: tuple
    source: str
    signature: str
    issues: tuple
    requested: tuple = ()


def _read(path):
    if path.stat().st_size > 16_000_000:
        raise ValueError('清单过大')
    raw = path.read_bytes()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = raw.decode('utf-16')
    elif len(raw) >= 2 and raw[1:2] == b'\0':
        text = raw.decode('utf-16-le')
    elif len(raw) >= 2 and raw[:1] == b'\0' and raw[1:2] != b'\0':
        text = raw.decode('utf-16-be')
    else:
        text = raw.decode('utf-8-sig')
    if '\0' in text:
        raise ValueError('清单编码异常或含空字符')
    return text


def _parse_text_list(path, content, ca):
    names, dirs, excluded = [], [], set()
    for command, quoted, plain in _DIRECTIVE.findall(content):
        if not command:
            continue  # comment, including any semicolons in it
        command, value = command.lower(), (quoted or plain.strip())
        if not value.strip() or '\0' in value:
            raise ValueError(f'{path.name} 中的 {command} 指令不完整，无法确认模组加载顺序')
        if command == 'mod':
            names.append(value)
        elif command == 'exclude_pack_file':
            excluded.add(Path(value).name.casefold())
        else:
            dirs.append(value)
    source = 'TWMM/used_mods.txt' if path.parent == ca / 'TWMM' else path.name
    return source, names, dirs, excluded


def _active_list(game, ca):
    # Launchers can leave an old load order behind. Never union profiles.
    candidates = [game / 'used_mods.txt', game / 'mod_list.txt', ca / 'TWMM/used_mods.txt',
                  ca / 'Warhammer3/scripts/user.script.txt', ca / 'Launcher/20190104-moddata.dat']
    found = sorted((p for p in candidates if p.is_file()), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    if not found:
        return '', [], [], set()
    # user.script.txt often holds non-mod graphics/threading tweaks only; do not
    # let a graphics-only user.script.txt mask an actual launcher mod list.
    path = found[0]
    if path.name.lower() == 'user.script.txt' and len(found) > 1:
        content = _read(path)
        source, names, dirs, excluded = _parse_text_list(path, content, ca)
        if not names and not dirs and not excluded:
            path = found[1]
            content = _read(path)
        else:
            return source, names, dirs, excluded
    else:
        content = _read(path)
    if path.suffix == '.dat':
        rows = json.loads(content)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError('启动器清单格式异常')
        active = [r for r in rows if r.get('game') == 'warhammer3' and r.get('active') is True]
        active.sort(key=lambda r: r['order'] if type(r.get('order')) is int else 0)
        names, dirs = [], []
        for r in active:
            pack = r.get('packfile') or r.get('uuid')
            if not isinstance(pack, str) or not pack:
                raise ValueError('启动器缺少包名')
            uuid = r.get('uuid')
            if isinstance(uuid, str) and uuid.isdigit() and Path(pack).name == pack:
                dirs.append(f'../../workshop/content/1142710/{uuid}')
            names.append(pack)
        return path.name, names, dirs, set()
    return _parse_text_list(path, content, ca)


def discover_enabled(game, ca=None, *, ignore=()):
    game = Path(game).resolve()
    ca = Path(ca) if ca else Path(os.environ.get('APPDATA') or (Path.home() / 'AppData/Roaming')) / 'The Creative Assembly'
    data = game / 'data'
    workshop = game.parent.parent / 'workshop/content/1142710'
    workshop_resolved = workshop.resolve() if workshop.exists() else None
    issues = []
    try:
        source, names, dirs, excluded = _active_list(game, ca)
    except (OSError, ValueError, RecursionError) as exc:
        source, names, dirs, excluded = '', [], [], set()
        issues.append('无法读取启用清单：' + str(exc))
    requested = tuple(Path(n).name.casefold() for n in names if Path(n).name.casefold() not in excluded)
    excluded.add(PACK_NAME.casefold())
    excluded.update(name.casefold() for name in ignore)
    paths, stamps = {}, []
    folders = {data, workshop}
    if workshop_resolved:
        folders.add(workshop_resolved)

    def local(value):
        # Restrict config-supplied paths to this game's data and workshop trees.
        if value.startswith(('\\\\', '//')) or '\0' in value:
            return None
        path = Path(os.path.abspath(game / value))
        if path.parent in folders or path.parent.parent in (workshop, workshop_resolved):
            return path
        return None

    def add(path, movie_only=False):
        if path.name.casefold() in excluded or path in paths:
            return
        if path.suffix.lower() != '.pack' or not path.is_file():
            raise ValueError('文件不存在或不是 Pack')
        resolved = path.resolve()
        in_workshop = resolved.is_relative_to(workshop) or (workshop_resolved is not None and resolved.is_relative_to(workshop_resolved))
        if not (resolved.is_relative_to(data) or in_workshop):
            raise ValueError('不在当前游戏目录或创意工坊内')
        with path.open('rb') as f:
            header = f.read(8)
        kind = header[4] & 7 if len(header) == 8 and header[:4] == b'PFH5' else None
        if movie_only and kind != 4:
            return
        if kind not in (3, 4):
            raise ValueError('不支持的 Mod 包格式')
        stat = path.stat()
        stamps.append((str(resolved), stat.st_size, stat.st_mtime_ns))
        paths[path] = None

    roots = []
    for directory in dirs:
        dummy = local(directory.rstrip('/\\') + '/_.pack')
        if dummy and dummy.parent not in roots:
            roots.append(dummy.parent)
    if data not in roots:
        roots.append(data)
    by_name = None
    for value in names:
        name = Path(value).name
        if name.casefold() in excluded:
            continue
        try:
            path = local(value)
            if value == name:
                path = next((root / name for root in roots if (root / name).is_file()), None)
                if not path and len(roots) == 1:
                    if by_name is None:
                        by_name = {}
                        for file in workshop.glob('*/*.pack'):
                            by_name.setdefault(file.name.casefold(), []).append(file)
                    matches = by_name.get(name.casefold(), [])
                    if len(matches) == 1:
                        path = matches[0]
            if not path:
                raise ValueError('未找到唯一匹配的本地或创意工坊文件')
            add(path)
        except (ValueError, OSError) as exc:
            issues.append(f'{name}：{exc}')
    # Movie packs in data load without a mod directive. Ordinary unlisted
    # Mod packs, and all unlisted workshop files, remain disabled.
    for file in sorted(data.glob('*.pack')):
        try:
            add(file, movie_only=True)
        except (ValueError, OSError) as exc:
            issues.append(f'{file.name}：{exc}')
    signature = hashlib.sha256(json.dumps([source, stamps, issues]).encode()).hexdigest() if stamps or issues else ''
    return Selection(tuple(paths), source, signature, tuple(issues), requested)


_TABLES = SOURCE_TABLES - {'pooled_resources_tables', 'pooled_resource_factor_junctions_tables',
                          'campaign_mercenary_unit_character_level_restrictions_tables'}
_TEXT = ('land_units_onscreen_name_', 'unit_description_short_texts_text_',
         'ui_unit_groupings_onscreen_', 'ui_unit_group_parents_onscreen_name_')
_MISSILES = 'unit_missile_weapon_junctions_tables'
_EFFECTS = 'effect_bonus_value_missile_weapon_junctions_tables'


class ModRegiments:
    """Resolve shared dependencies across the enabled set before selecting new RoRs."""

    def __init__(self, selection, *, extra_pools=(), preloaded=None):
        self.selection = selection
        self.extra_pools = frozenset(extra_pools)
        self.issues = list(selection.issues)
        self.rows = defaultdict(list)
        self.sources, self.labels, self.icons = {}, {}, set()
        self.maps = defaultdict(list)
        seen = defaultdict(set)
        for path in selection.paths:
            self._scan(path, seen, preloaded.get(path) if preloaded else None)

    def _scan(self, path, seen, cached=None):
        def wanted(name):
            parts = name.lower().split('\\')
            if len(parts) == 3 and parts[0] == 'campaigns' and parts[2] == 'startpos.esf':
                self.maps[parts[1]].append(path.name)
            if parts[:2] == ['ui', 'units'] and parts[-1].endswith('.png'):
                self.icons.add('/'.join(parts))
            return ((len(parts) == 3 and parts[0] == 'db' and parts[1] in _TABLES)
                    or (parts[0] == 'text' and parts[-1].endswith('.loc')))

        if cached is not None:
            raw_files, icons, maps = cached
            self.icons.update(icons)
            for campaign in maps:
                self.maps[campaign].append(path.name)
            files = {n: b for n, b in raw_files.items()
                     if ((n.lower().startswith('db\\') and len(n.split('\\')) == 3 and n.lower().split('\\')[1] in _TABLES)
                         or (n.lower().startswith('text\\') and n.lower().endswith('.loc')))}
        else:
            try:
                files = read_pack(path, wanted, mod_scan=True)
            except (ValueError, OSError, struct.error) as exc:
                self.issues.append(f'{path.name}：{exc}')
                return
        for name, blob in files.items():
            try:
                if name.lower().startswith('text\\'):
                    for key, value in read_labels([blob], _TEXT).items():
                        if value:
                            self.labels.setdefault(key, re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', value))
                    continue
                table = name.lower().split('\\')[1]
                version, rows = decode(table, blob)
                fields = fields_of(table, version)
                keys = [f['name'] for f in fields if f.get('is_key')]
                if not keys or (table == 'main_units_tables' and not any(f['name'] == 'is_renown' for f in fields)):
                    raise ValueError('缺少主键或精英标记')
                for row in rows:
                    key = tuple(row[k] for k in keys)
                    if key in seen[table]:
                        continue
                    seen[table].add(key)
                    if table == 'main_units_tables':
                        self.sources[row['unit']] = path.name
                    self.rows[table].append(row)
            except (ValueError, KeyError, IndexError, struct.error) as exc:
                self.issues.append(f'{path.name} / {name}：{exc}')

    def catalog_tables(self, base):
        # Only the new records enter the catalog. In particular a balance mod
        # must never turn a vanilla override into a second trainer main unit.
        tables = {t: rows + self.rows[t] for t, rows in base.items()}
        original = {r['unit'] for r in base['main_units_tables']}
        taken = original | set(self.sources) | {r['key'] for r in tables['mercenary_unit_groups_tables']}
        variants = {r['unit'] for r in tables['unit_variants_tables'] if not r['faction']}
        land = {r['key'] for r in tables['land_units_tables']}
        # Some mods (e.g. Walk with the Dragon) put a regiment into the
        # normal RoR pool without setting main_units.is_renown. Do not
        # extrapolate this to raise-dead or unrelated mission-only pools.
        renown = {r['key'] for r in tables['mercenary_pools_tables']
                  if r.get('ui_recruitment_info') == 'renown'}
        renown.update(self.extra_pools)
        groups = {r['key']: r['unit_record'] for r in tables['mercenary_unit_groups_tables']}
        linked = {groups.get(r['group']) for r in tables['mercenary_pool_to_groups_junctions_tables']
                  if r['pool'] in renown}
        accepted = {}
        for row in self.rows['main_units_tables']:
            key = row['unit']
            if (key in original or not (row['is_renown'] or key in linked) or row['is_naval']
                    or row['caste'] in ('lord', 'hero') or key.startswith('wh3pt_')):
                continue
            if (not re.fullmatch(r'[A-Za-z0-9_.-]+', key) or len(key) + len('wh3pt_ror_') > 240
                    or 'wh3pt_ror_' + key in taken):
                self.issues.append(f'{self.sources[key]}：兵种键无效或冲突 {key}')
            elif row['land_unit'] not in land:
                self.issues.append(f"{self.sources[key]} / {key}  缺少陆战记录 land_units.key = {row['land_unit']}")
            elif row['land_unit'] not in variants:
                self.issues.append(f"{self.sources[key]} / {key}  缺少默认外观 unit_variants.unit = {row['land_unit']}")
            else:
                accepted[key] = self.sources[key]
        self.sources = accepted
        tables['main_units_tables'] = [dict(r, is_renown=True) for r in self.rows['main_units_tables']
                                       if r['unit'] in accepted]
        for row in self.rows['mercenary_pools_tables']:
            row.setdefault('ui_recruitment_info', None)
        return tables

    def extend_links(self, tables):
        # Only copy links that belong to accepted units. Reserve all enabled
        # missile IDs so even unrelated mods cannot collide with ours.
        native_ids = {r['id'] for r in tables[_MISSILES]}
        copied = set()
        for table, field in ROR_JUNCTION_FIELDS.items():
            for row in self.rows[table]:
                if table == _MISSILES:
                    if row['id'] in native_ids:
                        if row[field] in self.sources:
                            self.issues.append(f"{row[field]}：远程武器编号冲突，已跳过该关联")
                        continue
                    if row[field] in self.sources:
                        copied.add(row['id'])
                if row[field] not in self.sources:
                    continue
                tables[table].append(dict(row, is_renown=True) if table == 'main_units_tables' else row)
        tables[_EFFECTS].extend(r for r in self.rows[_EFFECTS] if r['missile_weapon_junction'] in copied)

    def report(self):
        return dict(signature=self.selection.signature, source=self.selection.source,
                    packs=[p.name for p in self.selection.paths], units=self.sources,
                    maps=dict(self.maps), skipped=len(self.issues), examples=self.issues[:12])
