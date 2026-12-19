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
import mod_orders
from mod_text import merge_labels
from pack_io import read_pack
from strategic_data import ROR_JUNCTION_FIELDS, SOURCE_TABLES, read_labels
from trainer_core import PACK_NAME, STEAM_APP_ID, _registry_candidates, parse_library_folders


@dataclass(frozen=True)
class Selection:
    paths: tuple
    source: str
    signature: str
    issues: tuple
    requested: tuple = ()
    missing: tuple = ()
    ambiguous: tuple = ()
    recovered: tuple = ()
    searched: tuple = ()
    blocked: tuple = ()
    orders: tuple = ()
    chosen: mod_orders.Order | None = None
    manual: Path | None = None
    fallback: str = ''
    unreadable: tuple = ()
    partial: tuple = ()

    @property
    def omitted(self):
        return self.missing + self.ambiguous + self.blocked + self.unreadable

    def diagnostics(self):
        lines = [f'清单来源：{self.source or "未发现清单"}']
        if self.fallback:
            lines.append(self.fallback)
        lines.extend(o.label for o in self.orders)
        for title, items in [('未找到的 Mod', self.missing), ('同名冲突，未选用', self.ambiguous),
                             ('无法读取，整包跳过', self.unreadable), ('缺少前置，已跳过', self.blocked),
                             ('已保留可用内容', self.partial), ('已重新定位', self.recovered),
                             ('查找目录', self.searched if self.missing or self.ambiguous else ())]:
            if items:
                lines.append(f'{title}（{len(items)}）')
                lines.extend(items)
        return '\n'.join(lines)


def _workshops(game):
    """Use only this installation and local libraries registered with its Steam client."""
    selected = game.parent.parent
    libraries = [selected]
    if selected.name.casefold() == 'steamapps':
        _, clients = _registry_candidates()
        for root in dict.fromkeys([selected.parent, *map(Path, clients)]):
            if not root.is_absolute() or root.drive.startswith('\\\\'):
                continue
            apps = root / 'steamapps'
            try:
                vdf = (apps / 'libraryfolders.vdf').read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError):
                continue
            registered = [p / 'steamapps' for p in map(Path, parse_library_folders(vdf))
                          if p.is_absolute() and not p.drive.startswith('\\\\')]
            if apps == selected or selected in registered:
                libraries.extend([apps, *registered])
    return tuple(p / 'workshop' / 'content' / str(STEAM_APP_ID) for p in dict.fromkeys(libraries))


def discover_enabled(game, ca=None, *, ignore=(), preload=False, order=None):
    game = Path(game).resolve()
    ca = Path(ca) if ca else Path(os.environ.get('APPDATA') or (Path.home() / 'AppData/Roaming')) / 'The Creative Assembly'
    data = game / 'data'
    workshops = _workshops(game)
    roots_allowed = set(workshops)
    for folder in workshops:
        try:
            if folder.is_dir():
                roots_allowed.add(folder.resolve())
        except OSError:
            continue
    issues = []
    chosen, orders, fallback = None, (), ''
    ignored = {PACK_NAME.casefold(), *(name.casefold() for name in ignore)}
    try:
        chosen, orders, fallback, (names, dirs, excluded) = mod_orders.choose(game, ca, ignored, order)
        source = chosen.source if chosen else ''
        if chosen and chosen.error:
            raise ValueError(f'{source}  {chosen.error}')
    except (OSError, ValueError, RecursionError) as exc:
        source, names, dirs, excluded = '', [], [], set()
        issues.append('无法读取启用清单：' + str(exc))
    requested = tuple(Path(n).name.casefold() for n in names if Path(n).name.casefold() not in excluded)
    excluded.update(ignored)
    paths, stamps = {}, []
    missing, ambiguous, recovered, unreadable = [], [], [], []

    def local(value):
        # Restrict config-supplied paths to this game's data and workshop trees.
        if value.startswith(('\\\\', '//')) or '\0' in value:
            return None
        path = Path(os.path.abspath(game / value))
        if path.parent == data or path.parent in roots_allowed or path.parent.parent in roots_allowed:
            return path
        return None

    def add(path, movie_only=False):
        if path.name.casefold() in excluded or path in paths:
            return
        if path.suffix.lower() != '.pack' or not path.is_file():
            raise ValueError('文件不存在或不是 Pack')
        resolved = path.resolve()
        in_workshop = any(resolved.is_relative_to(root) for root in roots_allowed)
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

    roots, declared_ids = [], []
    for directory in dirs:
        dummy = local(directory.rstrip('/\\') + '/_.pack')
        if dummy and dummy.parent not in roots:
            roots.append(dummy.parent)
        folder = Path(directory)
        if (folder.name.isdigit() and folder.parent.name == str(STEAM_APP_ID)
                and folder.name not in declared_ids):
            declared_ids.append(folder.name)
    if data not in roots:
        roots.append(data)
    workshop_dirs = None

    def alternatives(name, original):
        # Never substitute a different subscription for a known workshop ID.
        nonlocal workshop_dirs
        if original.parent.name.isdigit():
            folders = [root / original.parent.name for root in workshops]
        elif original.name != str(original):
            folders = [data]
        elif declared_ids:
            folders = [root / key for root in workshops for key in declared_ids]
        else:
            # With a bare directive, probe only the requested filename.
            if workshop_dirs is None:
                workshop_dirs = sorted(p for root in workshops for p in root.glob('*') if p.name.isdigit())
            folders = workshop_dirs
        matches = {}
        for folder in folders:
            candidate = folder / name
            if candidate.is_file():
                matches.setdefault(candidate.resolve(), candidate)
        return list(matches.values())

    for value in names:
        name = Path(value).name
        if name.casefold() in excluded:
            continue
        try:
            original = Path(value)
            if (not name or original.suffix.lower() != '.pack' or value.startswith(('\\\\', '//'))
                    or any(c in name for c in ':*?<>|')):
                raise ValueError('清单包含无效或非本地的 Pack 路径')
            path = local(value)
            if value == name and preload and len(roots) > 1:
                candidates = [root / name for root in roots if (root / name).is_file()]
                if len(candidates) > 1:
                    ambiguous.append(f'{value}  →  ' + '、'.join(map(str, candidates)))
                    continue
                path = candidates[0] if candidates else None
            elif value == name:
                path = next((root / name for root in roots if (root / name).is_file()), None)
            if not path or not path.is_file():
                # An obsolete Steam drive may no longer be registered. Use its
                # basename as a hint only, never open a file outside trusted trees.
                hint = original.as_posix().casefold()
                if value != name and not path and not (
                        f'/workshop/content/{STEAM_APP_ID}/' in hint or
                        hint.endswith(f'/common/{game.name.casefold()}/data/{name.casefold()}')):
                    if not preload:
                        raise ValueError('不在当前游戏目录或创意工坊内')
                    if value.startswith('missing/'):
                        missing.append(f'{name}  （TWMM 方案中标记为本地缺失）')
                    else:
                        missing.append(f'{value}  （不在已识别的游戏或工坊目录）')
                    continue
                matches = alternatives(name, original)
                if not matches:
                    missing.append(str(path or value))
                    continue
                if len(matches) != 1:
                    ambiguous.append(f'{value}  →  ' + '、'.join(map(str, matches)))
                    continue
                path = matches[0]
                if value != name or dirs:
                    recovered.append(f'{value}  →  {path}')
            add(path)
        except FileNotFoundError:
            missing.append(str(path or value))
        except (ValueError, OSError) as exc:
            (unreadable if preload else issues).append(f'{name}：{exc}')
    state = [source, stamps, issues]
    if preload:
        grouped = defaultdict(list)
        for path in paths:
            grouped[path.name.casefold()].append(path)
        for name, files in grouped.items():
            if len(files) > 1:
                ambiguous.append(f'{name}  →  ' + '、'.join(map(str, files)))
                for file in files:
                    del paths[file]
        state.extend([missing, ambiguous, recovered, unreadable])
    else:
        # Installer compatibility checks still account for auto-loaded Movies.
        for file in sorted(data.glob('*.pack')):
            try:
                add(file, movie_only=True)
            except (ValueError, OSError) as exc:
                issues.append(f'{file.name}：{exc}')
        issues.extend(f'{s}：文件不存在或不是 Pack' for s in missing)
        issues.extend(f'{s}：未找到唯一匹配的本地或创意工坊文件' for s in ambiguous)
    signature = hashlib.sha256(json.dumps(state).encode()).hexdigest() if any(state[1:]) else ''
    searched = tuple(map(str, dict.fromkeys([*roots, *workshops])))
    return Selection(tuple(paths), source, signature, tuple(issues), requested,
                     tuple(missing), tuple(ambiguous), tuple(recovered), searched,
                     orders=orders, chosen=chosen, manual=order, fallback=fallback, unreadable=tuple(unreadable))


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
                    merge_labels(self.labels, read_labels([blob], None if cached is not None else _TEXT))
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
