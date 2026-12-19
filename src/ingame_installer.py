"""Standalone installer for the bundled native campaign panel (dark-gold wizard)."""
from collections import defaultdict
from dataclasses import dataclass, replace
import json
import math
import re
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from attributes import ATTRIBUTES
from trainer_core import (BUNDLE, CAP_VALUE_RANGE, FROZEN, GAME, HOME, PACK_NAME, REFERENCE, RESOURCE_DIR, VERSION,
                          Options, atomic_write, discover_game, install, uninstall, game_path, owned, steam_game_dir,
                          pack_target, quarantine_conflict, newer_version, user_data_dir)
from game_compat import ADDON_KEYS, ADDON_VALUES, addon_record, check as check_compatibility, check_startup_tables, manifest_addons, read_manifest, verify_contents
from pack_io import read_pack, db_header, write_pack
from game_compat import MANIFEST
import install_cache
import mixer_slots
from elite_mods import discover_enabled
import preload_store
import preload_ui
import slot_resume
import ui_kit as ui
from ui_kit import THEME, px

SETTINGS = user_data_dir() / 'settings.json'
HISTORY_DIR = (user_data_dir() if FROZEN else HOME) / 'history'

ADDON_SPECS = [
    ('cap', '全局战斗回血上限', '累计回血池为单位最大生命的若干倍，并非无限，也影响敌方'),
    ('agent_ai', '敌方间谍成功率减益', '按百分点降低 AI 事务官的行动成功率'),
    ('town_tiers', '小城升至五级', '仅当前单人玩家，适用所有战役。取消后重新安装，保留已建和在建建筑'),
    ('slots', '城镇建筑扩容', '原建筑栏 4～16 格，仅单人玩家可建。自动识别已启用的 MIXER 和 IEE，兼容地图限新战役。原版地图会先备份再适配旧档。切换地图模组后请重新安装。'),
]
VALUE_OWNERS = {'capital_slots': 'slots', 'minor_slots': 'slots'}
ADDON_NAMES = {key: title for key, title, _ in ADDON_SPECS}
assert tuple(ADDON_NAMES) == ADDON_KEYS
TOWN_SAVE_WARNING = ('扩容存档需要保留「城镇建筑扩容」模块。卸载后请从「打开存档备份」取回原档。\n'
                     '使用过「小城升至五级」的存档可能依赖新增建筑。卸载后可能无法载入。'
                     '只想停止升级时，在安装器取消勾选「小城升至五级」并重新安装。\n\n')


@dataclass(frozen=True)
class ValueSpec:
    """A module parameter the installer asks for; the range is the one the build checks."""
    key: str      # addons dict key given to build_ingame
    label: str
    unit: str
    minimum: float
    maximum: float
    default: float
    step: float
    width: int = 6


ADDON_VALUE_SPECS = {
    'capital_slots': ValueSpec('capital_slots', '首府', '格', 4, 16, 10, 1),
    'minor_slots': ValueSpec('minor_slots', '小城', '格', 4, 16, 6, 1),
    'cap': ValueSpec(ADDON_VALUES['cap'], '倍数', '倍', *CAP_VALUE_RANGE, Options.cap_value, 5, width=9),
    'agent_ai': ValueSpec(ADDON_VALUES['agent_ai'], '减益', ATTRIBUTES['agent_ai'][6],
                          0, ATTRIBUTES['agent_ai'][4], ATTRIBUTES['agent_ai'][5], 5),
}


def parse_value(key, text):
    """The number typed for a module parameter; ValueError names the allowed range."""
    spec = ADDON_VALUE_SPECS[key]
    try:
        value = float(str(text).strip())
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or not spec.minimum <= value <= spec.maximum:
        raise ValueError(f'{ADDON_NAMES[VALUE_OWNERS.get(key, key)]}的{spec.label}必须在 '
                         f'{ui.fmt_number(spec.minimum)}～{ui.fmt_number(spec.maximum)} 之间')
    if key in VALUE_OWNERS:
        if not value.is_integer():
            raise ValueError(f'{spec.label}格数必须是整数')
        return int(value)
    return value


def verify_game(game, package=BUNDLE):
    game = game_path(game)
    if isinstance(package, (bytes, bytearray)):
        with tempfile.TemporaryDirectory() as tmp:
            temp_pack = Path(tmp) / PACK_NAME
            temp_pack.write_bytes(package)
            return verify_game(game, temp_pack)
    files = read_pack(package)
    if files.get('wh3pt_mode.txt') != b'ingame-v2':
        raise ValueError('缺少游戏内面板安装包，请重新构建')
    manifest = None
    if MANIFEST in files:
        try:
            loaded = json.loads(files[MANIFEST])
            if isinstance(loaded, dict) and isinstance(loaded.get('tables'), dict):
                manifest = loaded
        except ValueError:
            manifest = None
    verify_contents(package, manifest, files)
    check_startup_tables(files)
    versions = {}
    for n, b in files.items():
        if n.startswith('db\\'):
            table = n.split('\\')[1]
            ver = db_header(b)[0]
            if table in versions and versions[table] != ver:
                raise ValueError(f'修改器包内表版本不一致：{table}')
            versions[table] = ver
    base = read_pack(game / 'data/db.pack', lambda n: n.startswith('db\\') and n.split('\\')[1] in versions)
    found = set()
    for name, data in base.items():
        table = name.split('\\')[1]
        if versions[table] != db_header(data)[0]:
            raise ValueError('游戏表版本发生变化，请重新适配：' + table)
        found.add(table)
    if found != set(versions):
        raise ValueError('游戏缺少面板所需数据表')
    return Path(package).read_bytes()


def previous_buff_ids(path):
    if not path.is_file():
        return None
    panel = r'script\campaign\mod\wh3pt_panel.lua'
    try:
        files = read_pack(path, lambda n: n == MANIFEST)
        scan = json.loads(files.get(MANIFEST, b'{}')).get('buff_scan')
        if isinstance(scan, dict):
            ids = scan.get('ids' if scan.get('enabled') else 'previous_ids')
            return set(ids) if isinstance(ids, list) and all(isinstance(i, str) for i in ids) else None
        # Older installers embedded the catalog only in the first Lua line.
        panel_files = read_pack(path, lambda n: n == panel)
        header = panel_files.get(panel, b'').partition(b'\n')[0]
        catalog = header.partition(b'["buffs"]=')[2].partition(b'["build"]=')[0]
        return set(i.decode() for i in re.findall(rb'\["id"\]="([acp]_[a-zA-Z0-9_]+)"', catalog)) or None
    except (ValueError, OSError, AttributeError, KeyError, struct.error):
        return None


def prepare_payload(game, addons=None, package=BUNDLE):
    # Old settings and pack manifests can still contain the retired switches.
    selected = {key: True for key in ADDON_KEYS if (addons or {}).get(key)}
    for key, spec in ADDON_VALUE_SPECS.items():
        if VALUE_OWNERS.get(key, key) in selected and spec.key in addons:
            selected[spec.key] = addons[spec.key]
    payload = _prepare_payload(game, selected, package)
    if selected.get('slots'):
        from build_ingame import _unpack
        mixer_slots.check_mode(game, json.loads(_unpack(payload)[MANIFEST]))
    previous = previous_buff_ids(pack_target(game))
    if previous is None:
        return payload
    from build_ingame import _unpack
    files = _unpack(payload)
    manifest = json.loads(files[MANIFEST])
    scan = manifest.get('buff_scan')
    if not scan:
        return payload
    if scan['enabled']:
        current = set(scan['ids'])
        scan.update(added=len(current - previous), removed=len(previous - current))
    else:
        scan['previous_ids'] = sorted(previous)
    files[MANIFEST] = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode()
    return write_pack(files, compress=True)


def buff_notes(scan):
    if not scan:
        return ()
    if not scan.get('enabled'):
        return ('特殊 Buff 暂停，原有选择已保留。' + scan.get('reason', ''),)
    diff = f"新增 {scan['added']}，移除 {scan['removed']}" if 'added' in scan else '无旧目录可比较'
    return (f"特殊 Buff 可用 {len(scan['ids'])}，{diff}，异常跳过 {scan['skipped']}，安全过滤 {scan['filtered']}",
            *scan.get('examples', []))


def _prepare_payload(game, addons=None, package=BUNDLE):
    """The bundled Pack while it matches the game, otherwise one built from the game as installed.

    addons: {key: True, ...} for the chosen modules, plus 'cap_value' / 'agent_ai_value'.
    """
    from build_ingame import build_ingame
    game = game_path(game)
    addons = addons or {}
    if not addons and Path(package).is_file():
        comp = check_compatibility(game, package)
        recorded = manifest_addons(comp.manifest)
        if (comp.usable and comp.manifest.get('trainer_version') == VERSION
                and not comp.manifest.get('elite_mods')
                and comp.manifest.get('buff_scan', {}).get('enabled') is not False
                and not (recorded and recorded['enabled'])):
            return verify_game(game, package)
    source = mixer_slots.resolve(game) if addons.get('slots') else None
    key = None
    try:
        cache = install_cache.cache_path('pack', game)
        key = install_cache.pack_key(game, addons, REFERENCE, mixer=source)
        cached = install_cache.read(cache, key)
        if cached:
            return _verified_cached_pack(game, cached, addons, source)
    except Exception:
        # An unreadable entry or an incompatible pack is a cache miss.
        # Normal generation and its validation below must still succeed.
        pass
    payload, report = build_ingame(game, addons=addons or None, local_dir=REFERENCE)
    if source:
        try:
            payload = mixer_slots.adapt(game, source, payload)
        except Exception as exc:
            raise ValueError(f'{source.label} 兼容地图生成失败，原包未改动。{exc}') from exc
    payload = verify_game(game, payload)
    if key and report.get('buff_scan', {}).get('enabled'):
        try:
            if key == install_cache.pack_key(game, addons, REFERENCE, mixer=source):
                install_cache.write(cache, key, payload)
        except (OSError, ValueError):
            pass
    return payload


def _verified_cached_pack(game, payload, addons, source=None):
    addons = addons or {}
    expected = dict(addons)
    for field, spec in ADDON_VALUE_SPECS.items():
        if VALUE_OWNERS.get(field, field) in addons:
            expected.setdefault(spec.key, spec.default)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / PACK_NAME
        path.write_bytes(payload)
        owned(path)
        status = check_compatibility(game, path)
        manifest = status.manifest
        if (status.state != 'current' or manifest.get('trainer_version') != VERSION
                or manifest.get('elite_mods')
                or mixer_slots.mismatch(manifest, source)
                or not manifest.get('buff_scan', {}).get('enabled')
                or manifest_addons(manifest) != addon_record(expected, expected)):
            raise ValueError('缓存包与当前安装选项或游戏数据不匹配')
        return verify_game(game, path)


def smoke_test(report_path, game_dir=None):
    """Build-time check of a frozen exe: bundled data and a full rebuild, nothing is installed."""
    try:
        from build_ingame import build_ingame
        game = game_path(game_dir or GAME or discover_game())
        with tempfile.TemporaryDirectory() as empty_workshop:
            payload, report = build_ingame(game, local_dir=REFERENCE, workshop=empty_workshop,
                                          addons=dict.fromkeys(ADDON_KEYS, True))
        with tempfile.TemporaryDirectory() as sandbox:
            test_game = Path(sandbox) / 'game'
            data = test_game / 'data'
            data.mkdir(parents=True)
            order = test_game / 'used_mods.txt'
            order.write_text('', encoding='utf-8')
            (test_game / 'Warhammer3.exe').touch()
            shutil.copyfile(game / 'data/db.pack', data / 'db.pack')
            from game_compat import UI_FINGERPRINT_ENTRIES
            ui_targets = defaultdict(set)
            for ui_pack, ui_entry in UI_FINGERPRINT_ENTRIES:
                ui_targets[ui_pack].add(ui_entry)
            for ui_pack, targets in ui_targets.items():
                src_ui = game / 'data' / ui_pack
                if src_ui.is_file():
                    entries = read_pack(src_ui, lambda n, t=targets: n in t)
                    if entries:
                        (data / ui_pack).write_bytes(write_pack(entries, pack_type=1))
            from slot_expansion import CAMPAIGNS
            for campaign in CAMPAIGNS:
                map_path = Path('campaigns') / campaign / 'startpos.esf'
                (data / map_path).parent.mkdir(parents=True)
                shutil.copyfile(game / 'data' / map_path, data / map_path)
            history = Path(sandbox) / 'history'
            target = install(test_game, verify_game(game), history)
            if detect_installed_mode(test_game).kind != 'ok':
                raise ValueError('隔离安装回读失败')
            # Changing profiles must not invalidate the pack or add third-party DB keys.
            (data / 'sample.pack').write_bytes(write_pack({r'db\main_units_tables\sample': b'ignored'}, pack_type=3))
            order.write_text('mod "sample.pack";', encoding='utf-8')
            clean = target.read_bytes()
            if (detect_installed_mode(test_game).kind != 'ok' or read_manifest(target).get('elite_mods')
                    or b'create_runtime_elites' not in read_pack(target)[r'script\campaign\mod\wh3pt_panel.lua']):
                raise ValueError('战役内精英扫描隔离检查失败')
            order.write_text('', encoding='utf-8')
            if detect_installed_mode(test_game).kind != 'ok' or target.read_bytes() != clean:
                raise ValueError('更换模组后主包发生变化')
            damaged = b'PFH5'
            target.write_bytes(damaged)
            if not detect_installed_mode(test_game).conflict:
                raise ValueError('未识别截断的安装包')
            original = quarantine_conflict(test_game)
            options = dict.fromkeys(ADDON_KEYS, True)
            cache = Path(sandbox) / 'pack-cache.bin'
            key = install_cache.pack_key(test_game, options, REFERENCE)
            install_cache.write(cache, key, payload)
            cached = install_cache.read(cache, install_cache.pack_key(test_game, options, REFERENCE))
            if cached != payload or _verified_cached_pack(game, cached, options) != payload:
                raise ValueError('隔离缓存回读校验失败')
            install(test_game, cached, history)
            rebuilt = check_compatibility(test_game, target)
            recorded = manifest_addons(rebuilt.manifest)
            if not rebuilt.usable or not recorded or recorded['enabled'] != list(ADDON_KEYS):
                raise ValueError('成品重建的安装包缺少附加模块')
            if verify_game(test_game, target) != payload or not uninstall(test_game, history):
                raise ValueError('重新安装或卸载失败')
            if target.exists() or original.read_bytes() != damaged:
                raise ValueError('冲突包隔离回读失败')
        for resource in ['docs/使用说明.txt', 'docs/内置修改器说明.txt', 'SCHEMA-LICENSE.txt']:
            source = RESOURCE_DIR / resource
            if not source.is_file() and resource == 'SCHEMA-LICENSE.txt':
                source = Path(__file__).with_name(resource)
            if not source.read_bytes():
                raise ValueError('内置资源为空：' + resource)
        result = dict(version=VERSION, bundle=check_compatibility(game, BUNDLE).state,
                      bundle_bytes=len(verify_game(game, BUNDLE)), rebuilt_bytes=len(verify_game(game, payload)),
                      features=len(report['features']), warnings=report['warnings'],
                      addons=ADDON_KEYS, recovery_verified=True, cache_verified=True, elite_mods_verified=True)
    except Exception as exc:
        result = dict(error=f'{type(exc).__name__}: {exc}')
    Path(report_path).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


@dataclass(frozen=True)
class InstallStatus:
    kind: str    # ok, info, stale or error
    title: str
    desc: str
    # Modules the installed pack records (addon_record shape). None when nothing
    # usable is installed, or the pack predates the record.
    addons: dict = None
    conflict: bool = False
    newer: bool = False
    town_warnings: tuple = ()
    buff_notes: tuple = ()
    mod_notes: tuple = ()
    mod_source: str = ''
    mixer: str = ''


def describe_addons(record):
    """'全局战斗回血上限（50 倍）、小城升至五级' for a manifest record."""
    parts = []
    for key in record['enabled']:
        text = ADDON_NAMES.get(key, key)
        spec = ADDON_VALUE_SPECS.get(key)
        if spec and spec.key in record['values']:
            text += f'（{ui.fmt_number(record["values"][spec.key])} {spec.unit}）'
        if key == 'slots':
            values = record['values']
            text += f"（首府 {values.get('capital_slots', 10):g} 格，小城 {values.get('minor_slots', 6):g} 格）"
        parts.append(text)
    return '、'.join(parts)


def detect_installed_mode(game_dir):
    try:
        g = game_path(game_dir)
        target = pack_target(g)
    except Exception as exc:
        return InstallStatus('error', '游戏目录无效', str(exc))
    if not target.is_file():
        return InstallStatus('info', '尚未安装', f'已定位游戏目录：{g}。点击「一键安装」即可完成部署。')
    try:
        owned(target)
    except ValueError as exc:
        return InstallStatus('error', '检测到同名冲突或损坏文件',
                             f'{exc}。可先隔离并保留原文件，再重新安装。', conflict=True)
    except OSError as exc:
        return InstallStatus('error', '无法读取已安装文件', str(exc))
    try:
        status = check_compatibility(g, target)
        addons = manifest_addons(status.manifest)
        retired = bool(addons and set(addons['enabled']).difference(ADDON_KEYS))
        if retired:
            addons = addon_record([key for key in addons['enabled'] if key in ADDON_KEYS], addons['values'])
        entries = read_pack(target, lambda n: n == 'wh3pt_mode.txt' or 'ownership_content_pack' in n.lower())
        try:
            check_startup_tables(entries)
        except ValueError:
            installed = status.manifest.get('trainer_version') or '未知版本'
            return InstallStatus('stale', '旧包可能导致游戏启动退出',
                                 f'已安装的 {installed} 含有内容归属表。请先更新或卸载，再启动游戏。', addons)
        if not status.usable:
            title = '修改器包需要更新' if status.state == 'unknown' else '游戏已更新，需要重新适配'
            return InstallStatus('stale', title, status.describe() + '请重新适配并安装；暂时无法适配时先卸载，保证游戏能启动。', addons)
        if entries.get('wh3pt_mode.txt') != b'ingame-v2':
            return InstallStatus('info', '已安装旧版静态配置包', '当前安装的是旧版战前静态配置包；重新安装即可切换为游戏内实时面板。')
        installed = status.manifest.get('trainer_version')
        if newer_version(installed, VERSION):
            return InstallStatus('info', f'已安装较新版本 {installed}',
                                 f'本安装器版本为 {VERSION}。请使用较新安装器管理此包。', addons, newer=True)
        if retired:
            return InstallStatus('info', '已安装旧版附加模块',
                                 f'当前安装的是 {installed}。点击「一键安装」更新到 {VERSION}，移除已停用的旧模块，保留其余勾选和参数。', addons)
        selection = discover_enabled(g)
        mixer = None
        if addons and 'slots' in addons['enabled']:
            try:
                mixer = mixer_slots.resolve(g, selection)
                reason = mixer_slots.mismatch(status.manifest, mixer)
            except (ValueError, OSError) as exc:
                return InstallStatus('stale', '无法核对 MIXER 兼容地图', str(exc), addons)
            if reason:
                return InstallStatus('stale', '城镇扩容地图需要更新', reason + '。请先重新适配再启动游戏。', addons)
        if installed != VERSION:
            return InstallStatus('info', f'可更新到 {VERSION}', f'当前安装的是 {installed}。点击「一键安装」更新。' +
                                 ('旧版 Mod 精英存档请备份并保留原包，更新将移除第三方复制兵种。'
                                  if status.manifest.get('elite_mods') else ''), addons)
        if status.manifest.get('elite_mods'):
            return InstallStatus('stale', '旧版精英依赖需要完整更新', '请备份存档并重新安装。', addons)
        # Opening the installer only checks the core. The full Mod scan runs
        # when installing or when explicitly requested with the check button.
        mod_source = selection.source if selection.paths else ''
        mod_notes = ('增删、更新 Mod 或调整顺序后，请点「Mod 预加载」。直接从 Steam 启动不会重新检查。',)
        mod_notice = ''
        if mixer:
            mod_notes += (f'城镇扩容使用 {mixer.label} 地图，专用建筑仅限单人玩家。更换地图模组后请重新安装。',)
            mod_notice = f'{mixer.label} 兼容版，建议新开战役。'
        elif addons and 'slots' in addons['enabled']:
            from slot_expansion import CAMPAIGNS
            expected = {f'campaigns\\{c}\\startpos.esf' for c in CAMPAIGNS}
            for path in selection.paths:
                matches = set()
                def check_map(name):
                    if name.lower() in expected:
                        matches.add(name.lower())
                    return False
                try:
                    read_pack(path, check_map, mod_scan=True)
                except (OSError, ValueError, struct.error):
                    continue
                if matches:
                    mod_notice = '城镇扩容与其他 Mod 同时替换战役地图，详见日志。'
                    mod_notes += (f"{path.name} 与城镇扩容重叠  {', '.join(sorted(matches))}",)
            mod_notes += ('城镇扩容使用原版地图，专用建筑仅限单人玩家。',)
        if any(p.name.casefold() in ('wh3pt_ws_core.pack', 'wh3pt_local_elites.pack') for p in selection.paths):
            mod_notice = '检测到重复主包，请关闭工坊或本地适配主包。' + mod_notice
            mod_notes += ('安装器版会自动加载。请勿同时开启工坊主包和本地适配版。',)
        ready = '单人战役按 F9，在总览保存配置或一键加载。「小城升至五级」在安装器附加模块中设置。'
        skipped = status.manifest.get('skipped_towns')
        if addons is None:
            title, detail = '已安装游戏内面板', '这个安装包没有记录附加模块，重新安装后会记录。'
        elif addons['enabled']:
            title = f'已安装 · 含 {len(addons["enabled"])} 个附加模块'
            if 'slots' in addons['enabled']:
                title = '已安装 · ' + (mixer.label + ' 兼容扩容' if mixer else '原版地图扩容')
            detail = f'附加模块：{describe_addons(addons)}。'
        else:
            title, detail = '已安装 · 纯净面板', '一切就绪：'
        scan = status.manifest.get('buff_scan')
        summary = buff_notes(scan)
        build_warnings = status.manifest.get('build_warnings')
        if isinstance(build_warnings, list) and build_warnings:
            mod_notes += tuple(f'构建告警：{w}' for w in build_warnings if isinstance(w, str))
        notice = mod_notice
        if scan and (not scan['enabled'] or scan['skipped']):
            notice += ('特殊 Buff 暂停' if not scan['enabled'] else f"特殊 Buff 跳过 {scan['skipped']} 项") + '，详见日志。'
        notes = ()
        if isinstance(skipped, dict) and skipped:
            notes = tuple(f'已跳过小城路线 {chain}：{reason}' for chain, reason in sorted(skipped.items()))
            detail = f'已跳过 {len(notes)} 条不兼容的小城路线，详见「查看日志」。请备份使用过扩建的旧存档。'
            ready = ''
        return InstallStatus('ok', title, notice + detail + ready, addons, town_warnings=notes, buff_notes=summary,
                             mod_notes=mod_notes, mod_source=mod_source, mixer=mixer.label if mixer else '')
    except Exception as exc:
        return InstallStatus('error', '已安装包校验失败', str(exc))


def setting_enabled(value):
    return str(value).strip().lower() in ('true', '1')


def load_settings(path=None):
    """What the installer remembers: game path, module switches and parameters.

    The retired desktop console kept its own settings.json; its in-game module
    selection and the two parameters are read from that layout too.
    """
    try:
        source = Path(path or SETTINGS)
        if path is None and not source.exists():
            source = HOME / 'settings.json'
        data = json.loads(source.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    switches = data.get('addons')
    if not isinstance(switches, dict):
        switches = data.get('ingame_addons') if isinstance(data.get('ingame_addons'), dict) else {}
    values = data.get('addon_values')
    if not isinstance(values, dict):
        values = {}
        options = data.get('options') if isinstance(data.get('options'), dict) else {}
        if 'cap_value' in options:
            values['cap_value'] = options['cap_value']
        controls = data.get('attribute_controls') if isinstance(data.get('attribute_controls'), dict) else {}
        agent = controls.get('agent_ai')
        if isinstance(agent, dict) and 'value' in agent:
            values['agent_ai_value'] = agent['value']
    return dict(
        game=data['game'] if isinstance(data.get('game'), str) and data['game'] else None,
        addons={key: setting_enabled(switches.get(key, False)) for key in ADDON_KEYS},
        addon_values={spec.key: str(values[spec.key]) for spec in ADDON_VALUE_SPECS.values() if spec.key in values},
    )


def save_settings(game, addons, addon_values, path=None):
    data = {'game': game, 'addons': {key: setting_enabled(addons.get(key, False)) for key in ADDON_KEYS},
            'addon_values': {s.key: addon_values[s.key] for s in ADDON_VALUE_SPECS.values() if s.key in addon_values}}
    atomic_write(path or SETTINGS, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))


class Installer(tk.Tk):
    def __init__(self):
        super().__init__()
        ui.setup(self)
        self.title('全面战争：战锤 III 修改器 · 安装器')
        self.minsize(px(720), px(560))
        ui.center_window(self, px(820), px(720))
        self.logs = []
        self.status = InstallStatus('info', '正在检查…', '')
        self._synced_path = None
        self._steam_dir = None
        self._busy = False
        settings = load_settings()
        try:
            initial_game = str(game_path(settings['game'] or ''))
        except (OSError, ValueError):
            initial_game = discover_game()
        self.path = tk.StringVar(value=initial_game)
        self.addons = {k: tk.BooleanVar(value=settings['addons'][k]) for k, _, _ in ADDON_SPECS}
        self.values = {k: tk.StringVar(value=settings['addon_values'].get(spec.key, ui.fmt_number(spec.default)))
                       for k, spec in ADDON_VALUE_SPECS.items()}

        # Footer (fixed)
        footer = tk.Frame(self, bg=THEME['side'], padx=px(28), pady=px(10))
        footer.pack(side='bottom', fill='x')
        tk.Frame(self, bg=THEME['border'], height=1).pack(side='bottom', fill='x')
        tk.Label(footer, text='v' + VERSION, font=ui.font(self, 'xs'), bg=THEME['side'], fg=THEME['faint']).pack(side='right')
        for text, cmd in [('查看日志', self.show_log), ('验证安装', self.verify_only), ('打开游戏目录', self.open_game_dir)]:
            link = tk.Label(footer, text=text, font=ui.font(self, 'sm'), bg=THEME['side'], fg=THEME['gold'], cursor='hand2')
            link.pack(side='right', padx=(0, px(18)))
            link.bind('<Button-1>', lambda _e, fn=cmd: fn())
        tk.Label(footer, text='安装、更新或卸载前请先退出游戏', font=ui.font(self, 'sm'), bg=THEME['side'],
                 fg=THEME['quiet']).pack(side='left')

        area = ui.ScrollArea(self, padx=px(28))
        area.pack(fill='both', expand=True)
        body = area.inner

        head = tk.Frame(body, bg=THEME['bg'], pady=px(22))
        head.pack(fill='x')
        ui.Button(head, '使用说明', self.show_guide, variant='ghost', size='sm').pack(side='right', anchor='n')
        self.preload_btn = ui.Button(head, 'Mod 预加载', self.open_preload, variant='secondary', size='sm')
        self.preload_btn.pack(side='right', anchor='n', padx=(0, px(8)))
        tk.Label(head, image=ui.disc(head, px(42), THEME['gold_dim'], ring=THEME['sel_line'], ring_w=1.5),
                 text='◆', compound='center', fg=THEME['gold_ink'], bg=THEME['bg'], font=ui.font(self, 'em'),
                 bd=0).pack(side='left')
        names = tk.Frame(head, bg=THEME['bg'])
        names.pack(side='left', padx=(px(14), 0))
        tk.Label(names, text='TOTAL WAR: WARHAMMER III', font=ui.font(self, 'xs'), bg=THEME['bg'], fg=THEME['gold']).pack(anchor='w')
        tk.Label(names, text='游戏内修改面板 · 安装器', font=ui.font(self, 'h1'), bg=THEME['bg'], fg=THEME['ink']).pack(anchor='w')

        self.hero = ui.StatusHero(body)
        self.hero.pack(fill='x')
        self.elite_note = ui.label(self.hero, '', 'sm', anchor='w', justify='left', wraplength=px(530))
        self.primary_cta_btn = ui.Button(self.hero.actions, '一键安装', self.deploy, variant='primary', size='lg', min_width=150)
        self.primary_cta_btn.pack(side='left')
        self.reinstall_cta_btn = ui.Button(self.hero.actions, '验证安装', self.verify_only, variant='secondary', size='lg')
        self.reinstall_cta_btn.pack(side='left', padx=(px(10), 0))
        self.uninstall_btn = ui.Button(self.hero.actions, '卸载', self.remove, variant='ghost', size='lg')
        self.uninstall_btn.pack(side='left', padx=(px(6), 0))

        ui.section_title(body, '使用步骤').pack(fill='x', pady=(px(22), px(8)))
        ui.steps_row(body).pack(fill='x')

        # Optional modules (collapsible)
        self._addons_open = False
        addon_card = ui.card(body, padx=18, pady=12)
        addon_card.pack(fill='x', pady=(px(22), 0))
        addon_head = tk.Frame(addon_card, bg=THEME['card'], cursor='hand2')
        addon_head.pack(fill='x')
        self._addon_toggle_btn = ui.Button(addon_head, '展开', self.toggle_addons, variant='ghost', size='sm')
        self._addon_toggle_btn.pack(side='right')
        addon_title = tk.Label(addon_head, text='附加模块（可选）', font=ui.font(self, 'body_b'), bg=THEME['card'], fg=THEME['ink'])
        addon_title.pack(side='left')
        self.addon_summary = ui.Badge(addon_head, '纯净面板', 'neutral', style='xs')
        self.addon_summary.pack(side='left', padx=(px(10), 0))
        for w in (addon_head, addon_title, self.addon_summary):
            w.bind('<Button-1>', lambda _e: not self._busy and self.toggle_addons())
        self._addon_body = tk.Frame(addon_card, bg=THEME['card'])
        tk.Frame(self._addon_body, bg=THEME['divider'], height=1).pack(fill='x', pady=(px(10), px(4)))
        self.addon_grid = ui.AddonGrid(self._addon_body, ADDON_SPECS, self.addons, owners=VALUE_OWNERS,
                                       values={k: (self.values[k], spec) for k, spec in ADDON_VALUE_SPECS.items()})
        self.addon_grid.pack(fill='x')
        save_actions = tk.Frame(self._addon_body, bg=THEME['card'])
        save_actions.pack(fill='x')
        self.slot_copy_btn = ui.Button(save_actions, '手动生成其他存档副本…', self.copy_campaign, variant='ghost', size='sm')
        self.slot_copy_btn.pack(side='right')
        ui.Button(save_actions, '打开存档备份', self.open_backups, variant='ghost', size='sm').pack(side='right')
        ui.label(self._addon_body, '勾选或数值与已安装的面板不同时，主按钮会变为「重新安装以应用更改」。', 'sm',
                 anchor='w').pack(fill='x', pady=(px(6), 0))
        for var in list(self.addons.values()) + list(self.values.values()):
            var.trace_add('write', lambda *_: self._selection_changed())

        # Game directory
        self._path_open = False
        path_card = ui.card(body, padx=18, pady=12)
        path_card.pack(fill='x', pady=(px(12), px(24)))
        path_head = tk.Frame(path_card, bg=THEME['card'])
        path_head.pack(fill='x')
        self._path_toggle_btn = ui.Button(path_head, '修改', self.toggle_path, variant='ghost', size='sm')
        self._path_toggle_btn.pack(side='right')
        tk.Label(path_head, text='游戏目录', font=ui.font(self, 'body_b'), bg=THEME['card'], fg=THEME['ink']).pack(side='left')
        self.path_preview_lbl = ui.EllipsisLabel(path_head, text=self.path.get(), font=ui.font(self, 'sm'),
                                                 fg=THEME['quiet'], bg=THEME['card'])
        self.path_preview_lbl.pack(side='left', fill='x', expand=True, padx=(px(12), px(8)))
        self.path.trace_add('write', lambda *_: self.path_preview_lbl.set_text(self.path.get()))
        self._path_body = tk.Frame(path_card, bg=THEME['card'])
        row = tk.Frame(self._path_body, bg=THEME['card'])
        row.pack(fill='x', pady=(px(10), px(4)))
        self._rediscover_btn = ui.Button(row, '自动查找', self.rediscover, variant='ghost')
        self._rediscover_btn.pack(side='right', padx=(px(6), 0))
        self._browse_btn = ui.Button(row, '浏览…', self.browse, variant='secondary')
        self._browse_btn.pack(side='right', padx=(px(10), 0))
        field = tk.Frame(row, bg=THEME['input_bg'], highlightthickness=1, highlightbackground=THEME['border'],
                         highlightcolor=THEME['sel_line'])
        field.pack(side='left', fill='x', expand=True)
        entry = tk.Entry(field, textvariable=self.path, bd=0, relief='flat', bg=THEME['input_bg'], fg=THEME['ink'],
                         insertbackground=THEME['gold'], font=ui.font(self, 'body'), highlightthickness=0)
        entry.pack(fill='x', padx=px(10), pady=px(8))
        self.path_entry = entry
        entry.bind('<FocusOut>', lambda *_: not self._busy and self.refresh_status())
        entry.bind('<Return>', lambda *_: not self._busy and self.refresh_status())
        ui.label(self._path_body, '需包含 Warhammer3.exe 与 data/db.pack', 'sm', anchor='w').pack(fill='x')

        self.protocol('WM_DELETE_WINDOW', self.close)
        self.refresh_status()

    # -------------------------------------------------------------- toggles
    def toggle_addons(self):
        self._addons_open = not self._addons_open
        if self._addons_open:
            self._addon_body.pack(fill='x')
            self._addon_toggle_btn.set_text('收起')
        else:
            self._addon_body.pack_forget()
            self._addon_toggle_btn.set_text('展开')

    def toggle_path(self):
        self._path_open = not self._path_open
        if self._path_open:
            self._path_body.pack(fill='x')
            self._path_toggle_btn.set_text('收起')
        else:
            self._path_body.pack_forget()
            self._path_toggle_btn.set_text('修改')

    # ------------------------------------------------------------ selection
    def selected_addons(self):
        """The switches' request in prepare_payload's shape; ValueError names a bad parameter."""
        chosen = {k: True for k, v in self.addons.items() if v.get()}
        for key, spec in ADDON_VALUE_SPECS.items():
            if VALUE_OWNERS.get(key, key) in chosen:
                chosen[spec.key] = parse_value(key, self.values[key].get())
        return chosen

    def pending_change(self):
        """True when the switches no longer match the installed pack, or cannot be read."""
        try:
            chosen = self.selected_addons()
        except ValueError:
            return True
        wanted = addon_record(chosen, chosen)
        installed = self.status.addons
        if installed is None:
            return bool(wanted['enabled'])
        return wanted != installed

    def _select(self, record):
        """Point the switches at what a pack records."""
        for key, var in self.addons.items():
            var.set(key in record['enabled'])
        for key, spec in ADDON_VALUE_SPECS.items():
            if spec.key in record['values']:
                self.values[key].set(ui.fmt_number(record['values'][spec.key]))

    def _selection_changed(self):
        for key in ADDON_VALUE_SPECS:
            try:
                parse_value(key, self.values[key].get())
                self.addon_grid.fields[key].set_invalid(False)
            except ValueError:
                # Only a module that is switched on needs a usable number.
                self.addon_grid.fields[key].set_invalid(self.addons[VALUE_OWNERS.get(key, key)].get())
        n = sum(v.get() for v in self.addons.values())
        text = f'已选 {n} / {len(ADDON_SPECS)}' if n else '纯净面板'
        if self.status.kind == 'ok' and self.pending_change():
            text += ' · 未应用'
        self.addon_summary.set(text, 'gold' if n else 'neutral')
        self._refresh_actions()

    # ---------------------------------------------------------------- state
    def _draw_badge(self, status):
        self.elite_note.pack_forget()
        self.status = status
        self._steam_dir = steam_game_dir(self.path.get()) if status.kind == 'ok' or status.newer else None
        self.hero.set_state(status.kind, status.title, status.desc)
        self._selection_changed()

    def _refresh_actions(self):
        kind = self.status.kind
        def set_game_action(button):
            button.set_text('启动游戏' if self._steam_dir else '打开游戏目录')
            button.set_command(self.open_game if self._steam_dir else self.open_game_dir)

        if self.status.conflict:
            self.primary_cta_btn.set_text('隔离并保留冲突文件')
            self.primary_cta_btn.set_command(self.recover)
            self.reinstall_cta_btn.set_text('重新检查')
            self.reinstall_cta_btn.set_command(self.verify_only)
        elif self.status.newer:
            set_game_action(self.primary_cta_btn)
            self.reinstall_cta_btn.set_text('验证安装')
            self.reinstall_cta_btn.set_command(self.verify_only)
        elif kind == 'ok' and self.pending_change():
            self.primary_cta_btn.set_text('重新安装以应用更改')
            self.primary_cta_btn.set_command(self.deploy)
            set_game_action(self.reinstall_cta_btn)
        elif kind == 'ok':
            set_game_action(self.primary_cta_btn)
            self.reinstall_cta_btn.set_text('重新安装 / 更新')
            self.reinstall_cta_btn.set_command(self.deploy)
        else:
            self.primary_cta_btn.set_text('重新适配并安装' if kind == 'stale' else '一键安装')
            self.primary_cta_btn.set_command(self.deploy)
            self.reinstall_cta_btn.set_text('验证游戏目录')
            self.reinstall_cta_btn.set_command(self.verify_only)
            if kind == 'error' and not self._path_open:
                self.toggle_path()

    def log(self, msg):
        self.logs.append(msg)

    def browse(self):
        if self._busy:
            return
        path = filedialog.askdirectory(initialdir=self.path.get())
        if path:
            p = Path(path)
            if p.name.lower() == 'data' and (p.parent / 'Warhammer3.exe').is_file():
                path = str(p.parent)
            self.path.set(path)
            self.refresh_status()

    def rediscover(self):
        if self._busy:
            return
        found = discover_game()
        self.path.set(found)
        self.refresh_status()
        if self.status.kind != 'error':
            self.log('自动定位游戏目录：' + found)

    def refresh_status(self):
        path = self.path.get()
        status = detect_installed_mode(path)
        if path != self._synced_path:
            # A directory looked at for the first time: its pack says which
            # modules are on, so the switches follow it rather than the last session.
            self._synced_path = path
            if status.addons is not None:
                self._select(status.addons)
        self._draw_badge(status)

    def save(self):
        save_settings(self.path.get(), {k: v.get() for k, v in self.addons.items()},
                      {spec.key: self.values[key].get() for key, spec in ADDON_VALUE_SPECS.items()})

    def close(self):
        if self._busy:
            messagebox.showinfo('正在处理', '请等待当前操作完成后再关闭窗口。')
            return
        try:
            self.save()
        except OSError as exc:
            messagebox.showerror('保存设置', f'设置未能保存：{exc}')
        self.destroy()

    def _set_busy(self, busy):
        self._busy = bool(busy)
        for btn in (self.primary_cta_btn, self.reinstall_cta_btn, self.uninstall_btn,
                    self.preload_btn, self.slot_copy_btn, self._addon_toggle_btn, self._browse_btn, self._rediscover_btn):
            btn.set_enabled(not self._busy)
        self.path_entry.configure(state='disabled' if self._busy else 'normal')
        self.addon_grid.set_enabled(not self._busy)

    # -------------------------------------------------------------- actions
    def open_preload(self):
        if not self._busy:
            manager = preload_ui.open_manager(self, self.path.get())
            self.wait_window(manager.win)
            if not self.winfo_exists():
                return
            self.refresh_status()
            if manager.review is not None:
                self._show_elite_result(manager.review)

    def _show_elite_result(self, review):
        if review is None:
            return
        summary = preload_ui.summary(review)
        notes = [summary]
        if review.error:
            notes.append(str(review.error))
        else:
            preview = review.preview
            source = preview.inputs.selection.source or '未发现清单'
            notes.append(f'{source}，读取 {len(preview.inputs.sources)} 个来源包。')
            if (preview.inputs.selection.omitted or preview.inputs.selection.partial or
                    preview.inputs.selection.recovered or preview.inputs.selection.fallback):
                notes.append(preview.inputs.selection.diagnostics())
            if preview.warnings:
                notes.append('原 Mod 仍有启动风险，请先更新或停用相关来源包后再检查。')
                notes.extend(preview.warnings[:6])
            notes.extend(preview.skipped[:6])
            if len(preview.skipped) > 6:
                notes.append('其余跳过原因请在「Mod 预加载」中查看。')
        self.log('\n'.join(notes))
        color = 'red' if review.at_risk or review.error or (review.preview and review.preview.warnings) else 'gold'
        self.elite_note.configure(text=summary, fg=THEME[color])
        self.elite_note.pack(before=self.hero.actions, fill='x', padx=(px(68), 0), pady=(px(8), 0))

    def open_backups(self):
        folder = slot_resume.backups_dir()
        if not folder.is_dir():
            messagebox.showinfo('存档备份', '还没有自动备份。安装时只为实际需要扩容的存档创建备份。')
            return
        try:
            os.startfile(folder)
        except OSError as exc:
            messagebox.showerror('打开存档备份', str(exc))

    def copy_campaign(self):
        if self._busy:
            return
        status = detect_installed_mode(self.path.get())
        try:
            chosen = self.selected_addons()
        except ValueError as exc:
            messagebox.showerror('扩容参数', str(exc))
            return
        if status.mixer:
            messagebox.showinfo('旧档扩容', 'MIXER 兼容扩容适用于新战役，不对旧存档套用原版扩容。')
            return
        if not chosen.get('slots') or status.kind != 'ok' or status.addons != addon_record(chosen, chosen):
            messagebox.showinfo('旧档扩容', '请先勾选「城镇建筑扩容」并安装当前设置，再选择旧档。')
            return
        folder = Path(os.environ.get('APPDATA', '')) / 'The Creative Assembly/Warhammer3/save_games'
        path = filedialog.askopenfilename(title='选择单人战役，原档将保留', initialdir=str(folder),
                                          filetypes=[('单人战役存档', '*.save')])
        if not path:
            return
        self._set_busy(True)
        self.hero.set_state('info', '正在生成扩容副本…', '正在检查城镇索引和存档完整性，请勿启动游戏。')
        outcome = {}

        def worker():
            try:
                from slot_expansion import expanded_copy
                outcome['copy'] = expanded_copy(path, chosen['capital_slots'], chosen['minor_slots'])
            except Exception as exc:
                outcome['error'] = str(exc)

        def poll():
            if not self.winfo_exists():
                return
            if thread.is_alive():
                self.after(150, poll)
                return
            self._set_busy(False)
            self.refresh_status()
            if 'copy' not in outcome:
                error = outcome.get('error') or '无法识别战役结构'
                self.log('扩容失败：' + error)
                messagebox.showerror('未生成副本，原档未改动', error)
                return
            target, count = outcome['copy']
            msg = (f'已扩容 {count} 座城镇。原档已保留，请载入以下副本并保持模块开启。\n{target}'
                   if count else '所有支持的城镇都已达到或超过目标，没有生成重复副本。')
            self.log(msg)
            messagebox.showinfo('旧档扩容', msg)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.after(150, poll)

    def verify_only(self):
        if self._busy:
            return
        game = self.path.get()

        def run_check():
            status = detect_installed_mode(game)
            if status.kind in ('stale', 'error'):
                return status, False, None
            preload_store.check_launch(game)
            target = pack_target(game)
            if target.is_file():
                mode = read_pack(target, lambda n: n == 'wh3pt_mode.txt')
                if mode.get('wh3pt_mode.txt') == b'ingame-v2':
                    verify_game(game, target)
                status = replace(status, title='已安装包与游戏表校验通过')
            else:
                verify_game(game)
                status = replace(status, title='内置包与游戏表匹配，尚未安装')
            return status, True, None

        def apply_result(status, ok, exc):
            if exc is not None:
                self._draw_badge(InstallStatus('error', '验证未通过', str(exc)))
                self.log('验证未通过：' + str(exc))
                messagebox.showerror('验证失败', str(exc))
                return
            self._draw_badge(status)
            if not ok:
                self.log('验证未通过：' + status.title + '。' + status.desc)
            else:
                self.log(status.title + '：' + game)

        if not (isinstance(self, tk.Tk) and self.winfo_viewable()):
            try:
                status, ok, _ = run_check()
                apply_result(status, ok, None)
            except Exception as exc:
                apply_result(None, False, exc)
            return

        self._set_busy(True)
        self.hero.set_state('info', '正在验证安装…', '正在核对安装包、游戏表与已启用 Mod 精英包，请稍候。')
        outcome = {}

        def worker():
            try:
                outcome['res'] = run_check()
            except Exception as exc:
                outcome['err'] = exc
            finally:
                outcome['done'] = True

        def poll():
            if not self.winfo_exists():
                return
            if not outcome.get('done'):
                self.after(50, poll)
                return
            self._set_busy(False)
            if 'err' in outcome:
                apply_result(None, False, outcome['err'])
            else:
                apply_result(*outcome['res'])

        threading.Thread(target=worker, daemon=True).start()
        self.after(50, poll)

    def _finish_deploy(self, game_dir, target=None, error=None, saved=None, resume=None, review=None):
        self._set_busy(False)
        if error is not None:
            self.refresh_status()
            self.log('安装失败：' + str(error))
            messagebox.showerror('安装失败', str(error))
            return
        warning = ''
        try:
            if saved is not None:
                save_settings(game_dir, saved[0], saved[1])
            else:
                self.save()
        except OSError as exc:
            warning = f' 偏好设置未能保存：{exc}'
        # Read the installed pack back: the status card now describes what
        # is really in the game directory.
        self._synced_path = game_dir
        status = detect_installed_mode(game_dir)
        detail = '已写入并通过回读校验。' if status.kind == 'ok' else ''
        if resume:
            summary, notes, failed = resume
            if failed and status.kind == 'ok':
                status = replace(status, title='已安装，存档适配未全部完成')
            detail += summary
            self.log(summary + ('\n' + notes if notes else ''))
        self._draw_badge(replace(status, desc=detail + status.desc + warning))
        if review:
            if status.kind == 'ok' and review.show_after_install:
                manager = preload_ui.open_manager(self, game_dir, review=review)
                self.wait_window(manager.win)
                if not self.winfo_exists():
                    return
                if manager.review is not None:
                    review = manager.review
                if getattr(manager, 'modified', False):
                    self.refresh_status()
            self._show_elite_result(review)
        self.log(('已安装：' if status.kind == 'ok' else status.title + '：') + str(target) + warning)

    def deploy(self, async_mode=None):
        if self._busy:
            return
        try:
            chosen = self.selected_addons()
        except ValueError as exc:
            messagebox.showerror('附加模块参数', str(exc))
            return
        game_dir = self.path.get()
        saved_snap = (
            {k: v.get() for k, v in self.addons.items()},
            {spec.key: self.values[key].get() for key, spec in ADDON_VALUE_SPECS.items()},
        )
        use_async = bool(self.winfo_viewable()) if async_mode is None else bool(async_mode)
        outcome = {}

        def worker():
            try:
                outcome['target'] = install(game_dir, prepare_payload(game_dir, chosen), HISTORY_DIR)
                if chosen.get('slots') and read_manifest(outcome['target']).get('mixer_compat'):
                    outcome['resume'] = ('兼容地图供新战役使用，本次未修改旧存档。', '', False)
                elif chosen.get('slots'):
                    try:
                        plan = slot_resume.preview()
                        outcome['resume'] = slot_resume.resume_after_install(
                            game_dir, plan, chosen['capital_slots'], chosen['minor_slots'])
                    except Exception as exc:
                        outcome['resume'] = ('自动适配未完成，详见日志。', str(exc), True)
                # Upgrade legacy Movie packs before scanning. Third-party units
                # stay in memory until the user confirms the separate Mod file.
                outcome['review'] = preload_store.review(game_dir)
            except Exception as exc:
                outcome['error'] = exc
            finally:
                outcome['done'] = True

        def finish():
            self._finish_deploy(game_dir, target=outcome.get('target'), error=outcome.get('error'),
                                saved=saved_snap, resume=outcome.get('resume'), review=outcome.get('review'))

        if not use_async:
            worker()
            finish()
            return
        self._set_busy(True)
        progress = '正在识别地图模组并校验玩家专属扩容…' if chosen.get('slots') else '正在后台校验游戏数据并生成修改器包…'
        self.hero.set_state('info', '正在安装并检查 Mod 预加载…', progress + '请勿关闭窗口或启动游戏。')
        threading.Thread(target=worker, daemon=True).start()

        def poll():
            if not self.winfo_exists():
                return
            if not outcome.get('done'):
                self.after(50, poll)
                return
            finish()

        self.after(50, poll)

    def recover(self):
        if self._busy or not messagebox.askyesno('保留并隔离冲突文件',
                '将游戏 data 目录中的同名文件改为 .disabled 后缀。原文件保留，游戏将停止加载它。继续吗？'):
            return
        try:
            saved = quarantine_conflict(self.path.get())
        except Exception as exc:
            self.refresh_status()
            messagebox.showerror('隔离失败', str(exc))
            return
        self.refresh_status()
        self._draw_badge(replace(self.status, desc=f'原文件保存在 {saved}。现在可以重新安装。'))
        self.log('已隔离并保留：' + str(saved))

    def remove(self):
        if self._busy:
            return
        if self.status.conflict:
            self.recover()
            return
        if not messagebox.askyesno(
            '卸载修改器',
            TOWN_SAVE_WARNING + '建议先在游戏面板内点击「全关」并保存战役，再退出游戏执行卸载。\n'
            '直接卸载文件不会清除已有存档中的效果包。是否现在卸载？',
        ):
            return
        try:
            removed = uninstall(self.path.get(), HISTORY_DIR)
            note = '已安全移除并备份配置包。' if removed else '当前游戏目录未找到本修改器的包。'
            try:
                if removed and preload_store.target_path(self.path.get()).is_file():
                    note += ' 检测到仍保留可选预加载包 wh3pt_mod_elites.pack，如需停用请点「Mod 预加载」备份移除或在启动器取消勾选。'
            except (OSError, ValueError):
                pass
            self._draw_badge(InstallStatus('info', '已卸载修改器' if removed else '未找到已安装文件', note))
            self.log('卸载完成' if removed else '无需卸载')
        except Exception as exc:
            self.refresh_status()
            messagebox.showerror('卸载失败', str(exc))

    def _launch_steam(self, steam_dir, source):
        try:
            if source.startswith('TWMM/'):
                messagebox.showinfo('请从 TWMM 启动游戏',
                                    f'检测到当前启用清单来自抢先体验版（{source}）。\n'
                                    '请在 Steam 中选择「MOD 管理器（抢先体验）」，核对勾选后启动游戏。')
                return
            if source == '20190104-moddata.dat':
                os.startfile('steam://rungameid/1142710')
            elif source in ('used_mods.txt', 'mod_list.txt'):
                # Keep the launch order local to this game process. Lua
                # cannot otherwise distinguish two leftover root lists.
                subprocess.Popen([str(steam_dir / 'Warhammer3.exe'), source + ';'],
                                 cwd=str(steam_dir), env={**os.environ, 'WH3PT_MOD_LIST': source})
            else:
                os.startfile(steam_dir / 'Warhammer3.exe', cwd=str(steam_dir))
        except OSError as exc:
            messagebox.showerror('启动游戏', str(exc))

    def open_game(self):
        if self._busy:
            return
        # The path or library manifest may have changed since this button was drawn.
        previous = self._steam_dir
        self.refresh_status()
        if self.status.kind in ('stale', 'error'):
            messagebox.showwarning('启动游戏', self.status.title + '。' + self.status.desc)
            return
        if not self._steam_dir:
            self.open_game_dir()
            return
        if self._steam_dir != previous:
            messagebox.showinfo('启动游戏', '检测到游戏目录已更新并已刷新状态，请核对后再次点击「启动游戏」。')
            return
        steam_dir, source = self._steam_dir, self.status.mod_source
        if not (isinstance(self, tk.Tk) and self.winfo_viewable()):
            try:
                preload_store.check_launch(steam_dir)
            except (OSError, ValueError) as exc:
                messagebox.showwarning('请检查 Mod 预加载', str(exc))
                return
            self._launch_steam(steam_dir, source)
            return
        self._set_busy(True)
        self.hero.set_state('info', '正在执行启动前检查…', '正在核对已勾选的 Mod 预加载包，请稍候。')
        outcome = {}

        def worker():
            try:
                preload_store.check_launch(steam_dir)
            except Exception as exc:
                outcome['err'] = exc
            finally:
                outcome['done'] = True

        def poll():
            if not self.winfo_exists():
                return
            if not outcome.get('done'):
                self.after(50, poll)
                return
            self._set_busy(False)
            self._draw_badge(self.status)
            if 'err' in outcome:
                messagebox.showwarning('请检查 Mod 预加载', str(outcome['err']))
                return
            self._launch_steam(steam_dir, source)

        threading.Thread(target=worker, daemon=True).start()
        self.after(50, poll)

    def open_game_dir(self):
        path = self.path.get()
        if not path or not Path(path).is_dir():
            messagebox.showinfo('打开游戏目录', '请先确认游戏安装目录有效。')
            return
        try:
            folder = game_path(path)
        except (OSError, ValueError):
            folder = Path(path)
        try:
            os.startfile(folder)
        except OSError as exc:
            messagebox.showerror('打开游戏目录', str(exc))

    def show_guide(self):
        guide = RESOURCE_DIR / 'docs/使用说明.txt'
        if guide.is_file():
            try:
                os.startfile(guide)
            except OSError as exc:
                messagebox.showerror('使用说明', f'无法打开说明文件：{exc}')
        else:
            messagebox.showinfo('使用说明', '进入单人战役后按 F9 或点击顶栏「◆ 修改器」即可打开面板。')

    def show_log(self):
        lines = [*self.logs, *self.status.mod_notes, *self.status.town_warnings, *self.status.buff_notes]
        text = '\n'.join(lines) if lines else '暂无操作记录。'
        if not (isinstance(self, tk.Tk) and self.winfo_viewable()) or len(lines) <= 18:
            messagebox.showinfo('操作日志', text)
            return
        win = tk.Toplevel(self)
        win.transient(self)
        ui.setup(win)
        win.title('操作日志')
        ui.center_window(win, px(680), px(480))
        frame = tk.Frame(win, bg=THEME['bg'], padx=px(16), pady=px(14))
        frame.pack(fill='both', expand=True)
        scroll = tk.Scrollbar(frame, orient='vertical')
        scroll.pack(side='right', fill='y')
        box = tk.Text(frame, relief='flat', wrap='word', padx=px(10), pady=px(8),
                      bg=THEME['input_bg'], fg=THEME['ink'], font=ui.font(win, 'sm'),
                      yscrollcommand=scroll.set)
        box.insert('1.0', text)
        box.configure(state='disabled')
        box.pack(fill='both', expand=True)
        scroll.configure(command=box.yview)
        ui.Button(win, '关闭', win.destroy, variant='secondary', size='sm').pack(pady=(0, px(12)))
        win.grab_set()


if __name__ == '__main__':
    if sys.argv[1:2] == ['--smoke']:
        smoke_test(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
        if json.loads(Path(sys.argv[2]).read_text(encoding='utf-8')).get('error'):
            raise SystemExit(1)
    elif sys.argv[1:2] == ['--preload-smoke']:
        preload_ui.smoke(sys.argv[2], sys.argv[3])
    else:
        ui.enable_dpi_awareness()
        Installer().mainloop()
