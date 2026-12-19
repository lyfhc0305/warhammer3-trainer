"""Tie a generated Pack to the game data it was built from.

The Pack is a Movie pack: the game always loads it and the launcher cannot turn
it off, so stale tables have to be caught here, before the game runs on them.
"""
from dataclasses import dataclass, field
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

from pack_io import db_header, read_pack

MANIFEST = 'wh3pt_build.json'
MARKER_FILE = 'wh3_personal_trainer_marker.txt'
MARKER = b'WH3-PERSONAL-TRAINER-v2'
# The installer offers only these switches. Keep reading older records so an
# install containing retired modules is never mistaken for a clean bundle.
ADDON_KEYS = ('cap', 'agent_ai', 'town_tiers', 'slots')
_MANIFEST_ADDON_KEYS = ('building', 'cap', 'agent_ai', 'shop', 'ballistic', 'friendly_fire', 'siege_supply', 'town_tiers', 'slots')
ADDON_VALUES = {'cap': 'cap_value', 'agent_ai': 'agent_ai_value', 'siege_supply': 'siege_supply_value'}


def steam_build(game):
    """Steam build id of this install, or None outside a normal Steam library."""
    manifest = Path(game).resolve().parent.parent / 'appmanifest_1142710.acf'
    try:
        match = re.search(r'"buildid"\s+"(\d+)"', manifest.read_text(encoding='utf-8', errors='replace'))
    except OSError:
        return None
    return match[1] if match else None


def game_version(game):
    """Warhammer3.exe version such as 9.0.4, or None where it cannot be read."""
    path = str(Path(game) / 'Warhammer3.exe')
    try:
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL('version')
        api.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        api.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        api.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
        api.GetFileVersionInfoW.restype = wintypes.BOOL
        api.VerQueryValueW.argtypes = [wintypes.LPCVOID, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        api.VerQueryValueW.restype = wintypes.BOOL
        size = api.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        data = ctypes.create_string_buffer(size)
        info, length = ctypes.c_void_p(), wintypes.UINT()
        if not api.GetFileVersionInfoW(path, 0, size, data) \
                or not api.VerQueryValueW(data, '\\', ctypes.byref(info), ctypes.byref(length)):
            return None
        if not info.value or length.value < 16:
            return None
        # VS_FIXEDFILEINFO: signature, struct version, file version MS, file version LS.
        high, low = (ctypes.c_uint32 * 4).from_address(info.value)[2:4]
        return f'{high >> 16}.{high & 0xffff}.{low >> 16}'
    except (AttributeError, OSError):
        return None


def table_fingerprints(game, tables):
    """Version and content digest of native tables, across all their fragments."""
    wanted = set(tables)
    entries = read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\') and n.split('\\')[1] in wanted)
    result = {}
    for name in sorted(entries):
        table = name.split('\\')[1]
        version = db_header(entries[name])[0]
        record = result.get(table)
        if record is None:
            record = result[table] = {'version': version, 'digest': hashlib.sha256()}
        elif record['version'] != version:
            raise ValueError(f'数据表 {table} 分片版本不一致：v{record["version"]} / v{version}')
        record['digest'].update(name.encode('utf-8') + b'\0' + entries[name])
    return {t: {'version': r['version'], 'sha256': r['digest'].hexdigest()} for t, r in result.items()}


def database_digest(game):
    with (Path(game) / 'data/db.pack').open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def addon_record(enabled, values=None):
    """Manifest entry for a pack's optional modules: which are built in, with their parameters."""
    enabled = [key for key in _MANIFEST_ADDON_KEYS if key in enabled]
    values = values or {}
    fields = [ADDON_VALUES[k] for k in enabled if k in ADDON_VALUES]
    if 'slots' in enabled:
        fields.extend(('capital_slots', 'minor_slots'))
    return {
        'enabled': enabled,
        'values': {k: float(values[k]) for k in fields if k in values},
    }


def manifest_addons(manifest):
    """The modules a manifest records, in addon_record's shape; None for a pack from before they were recorded."""
    record = (manifest or {}).get('addons')
    if not isinstance(record, dict) or not isinstance(record.get('enabled'), list):
        return None
    values = record.get('values') if isinstance(record.get('values'), dict) else {}
    return addon_record(record['enabled'], {k: v for k, v in values.items()
                                            if isinstance(v, (int, float)) and not isinstance(v, bool)})


UI_FINGERPRINT_ENTRIES = (
    ('ui.pack', r'ui\cco\dlc25tamurkhan.cco'),
    ('ui3.pack', r'ui\campaign ui\dlc25_tamurkhan_chieftains.twui.xml'),
    ('ui.pack', r'ui\cco\buildings.cco'),
    ('ui3.pack', r'ui\campaign ui\building_construction_popup.twui.xml'),
    ('ui3.pack', r'ui\campaign ui\building_browser.twui.xml'),
    ('ui3.pack', r'ui\campaign ui\settlement_building_slot.twui.xml'),
)


def ui_file_fingerprints(game):
    data = Path(game) / 'data'
    by_pack = defaultdict(set)
    for pack_name, entry in UI_FINGERPRINT_ENTRIES:
        by_pack[pack_name].add(entry)
    result = {}
    for pack_name, targets in by_pack.items():
        pack = data / pack_name
        if pack.is_file():
            try:
                entries = read_pack(pack, lambda n, t=targets: n in t)
                for entry, blob in entries.items():
                    result[f'{pack_name}:{entry}'] = hashlib.sha256(blob).hexdigest()
            except (OSError, ValueError):
                pass
    return result


def make_manifest(game, tables, version, addons=None, *, skipped_towns=None, buff_scan=None, ui_files=None):
    """What this Pack was generated from, stored inside the Pack.

    addons: addon_record() of the modules built in; None for a pack that does
    not track them (the record is optional so older packs still read).
    """
    manifest = {
        'trainer_version': version,
        'game_version': game_version(game),
        'steam_build': steam_build(game),
        'database_sha256': database_digest(game),
        'tables': table_fingerprints(game, tables),
    }
    if addons is not None:
        manifest['addons'] = addons
    if buff_scan is not None:
        manifest['buff_scan'] = buff_scan
    if skipped_towns:
        manifest['skipped_towns'] = skipped_towns
    if ui_files:
        manifest['ui_files'] = ui_files
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')


def read_manifest(pack):
    data = read_pack(pack, lambda n: n == MANIFEST).get(MANIFEST)
    if data is None:
        return None
    try:
        manifest = json.loads(data)
    except ValueError:
        return None
    return manifest if isinstance(manifest, dict) and isinstance(manifest.get('tables'), dict) else None


def content_digest(files):
    digest = hashlib.sha256()
    for name in sorted(files):
        if name != MANIFEST:
            digest.update(name.encode('utf-8') + b'\0' + hashlib.sha256(files[name]).digest())
    return digest.hexdigest()


def check_startup_tables(files):
    """Content ownership is read from the game, never shipped in the Movie pack."""
    for name in files:
        parts = name.replace('/', '\\').lower().split('\\')
        if len(parts) >= 3 and parts[0] == 'db' and parts[1].endswith('_ownership_content_pack_junctions_tables'):
            raise ValueError('此包包含可能导致游戏启动退出的内容归属表，请完整重建修改器包：' + parts[1])


def seal_manifest(files):
    manifest = json.loads(files[MANIFEST])
    manifest['content_sha256'] = content_digest(files)
    files[MANIFEST] = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')


def verify_contents(pack, manifest, files=None):
    expected = (manifest or {}).get('content_sha256')
    if expected is None:
        marker = files if files is not None else read_pack(pack, lambda n: n == MARKER_FILE)
        if marker.get(MARKER_FILE) == MARKER:
            raise ValueError('修改器包缺少内容校验记录，请重新安装')
    elif expected != content_digest(files if files is not None else read_pack(pack)):
        raise ValueError('修改器包内容校验失败，请重新安装或卸载')


@dataclass
class Compatibility:
    state: str  # current, compatible (game patched, our tables intact), stale or unknown
    manifest: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)

    @property
    def usable(self):
        return self.state in ('current', 'compatible')

    def built_for(self):
        version = self.manifest.get('game_version') or '未知版本'
        build = self.manifest.get('steam_build')
        return f'{version}（Steam 构建 {build}）' if build else version

    def describe(self):
        if self.state == 'unknown':
            return '这个修改器包没有适配记录，无法确认它与当前游戏匹配。'
        if self.usable:
            return f'修改器包按游戏 {self.built_for()} 生成，依赖的数据与当前游戏一致。'
        shown = '、'.join(self.changes[:4]) + (f' 等 {len(self.changes)} 处' if len(self.changes) > 4 else '')
        return f'修改器包按游戏 {self.built_for()} 生成，当前游戏数据已变化：{shown}。'


def check(game, pack):
    """Compare a Pack's manifest with the game as it is installed right now."""
    manifest = read_manifest(pack)
    verify_contents(pack, manifest)
    if manifest is None:
        return Compatibility('unknown')
    if 'slots' in (manifest_addons(manifest) or {}).get('enabled', ()):
        from slot_expansion import CAMPAIGNS
        for key in CAMPAIGNS:
            path = Path(game) / 'data/campaigns' / key / 'startpos.esf'
            if not path.is_file():
                return Compatibility('stale', manifest, ['战役地图已变化：' + key])
            with path.open('rb') as f:
                digest = hashlib.file_digest(f, 'sha256').hexdigest()
            if manifest.get('startpos', {}).get(key) != digest:
                return Compatibility('stale', manifest, ['战役地图已变化：' + key])
    if 'ui_files' in manifest:
        live_ui = ui_file_fingerprints(game)
        for key, digest in manifest['ui_files'].items():
            if live_ui.get(key) != digest:
                return Compatibility('stale', manifest, ['界面文件已变化：' + key.split(':', 1)[0]])
    same_db = manifest.get('database_sha256') == database_digest(game)
    if 'buff_scan' in manifest:
        # A restored optional table is absent from the previous fingerprints.
        # Even then a database update should offer a fresh scan.
        if not same_db:
            return Compatibility('stale', manifest, ['游戏数据库已变化，需重新扫描特殊 Buff'])
        for key, current in [('game_version', game_version(game)), ('steam_build', steam_build(game))]:
            if current and manifest.get(key) and manifest[key] != current:
                return Compatibility('stale', manifest, ['游戏版本已更新，需重新扫描特殊 Buff'])
    if same_db:
        return Compatibility('current', manifest)
    live = table_fingerprints(game, manifest['tables'])
    changes = []
    for table, built in sorted(manifest['tables'].items()):
        now = live.get(table)
        if now is None:
            changes.append(f'{table} 已不存在')
        elif now['version'] != built['version']:
            changes.append(f"{table} v{built['version']} → v{now['version']}")
        elif now['sha256'] != built['sha256']:
            changes.append(f'{table} 内容变化')
    return Compatibility('stale' if changes else 'compatible', manifest, changes)
