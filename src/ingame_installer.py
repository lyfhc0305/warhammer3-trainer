"""Standalone installer for the bundled native campaign panel (dark-gold wizard)."""
from dataclasses import dataclass, replace
import json
import math
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from attributes import ATTRIBUTES
from siege_supply_addon import DEFAULT_SIEGE_SUPPLY_RATE, SIEGE_SUPPLY_RATE_RANGE
from trainer_core import (BUNDLE, CAP_VALUE_RANGE, GAME, HOME, PACK_NAME, REFERENCE, RESOURCE_DIR, VERSION, Options,
                          atomic_write, discover_game, install, uninstall, game_path, owned,
                          pack_target, quarantine_conflict, newer_version, user_data_dir)
from game_compat import ADDON_KEYS, ADDON_VALUES, addon_record, check as check_compatibility, check_startup_tables, manifest_addons, read_manifest, verify_contents
from pack_io import read_pack, db_header
import ui_kit as ui
from ui_kit import THEME, px, launch_game_or_dir

SETTINGS = user_data_dir() / 'settings.json'

ADDON_SPECS = [
    ('building', '建筑快捷升级菜单', '复用 cpecific 快捷建造菜单脚本'),
    ('cap', '全局战斗回血上限', '累计回血池为单位最大生命的若干倍，并非无限，也影响敌方'),
    ('agent_ai', '敌方间谍成功率减益', '按百分点降低 AI 事务官的行动成功率'),
    ('shop', '基斯里夫祈祷神器奖励', '支持军队／行省四神祈祷，启动时获神器；保留原生消耗与效果'),
    ('ballistic', '旧版全局弹道 / 爆炸覆盖', '兼容移植旧数值，含加强/削弱且影响敌方；旧独有键跳过'),
    ('friendly_fire', '关闭友军伤害', '弹丸、爆炸和漩涡不再伤自己人，也影响敌方；治疗不受影响，数值不变'),
    ('siege_supply', '守城补给增长倍速', '按倍数调整守城与次级城镇战实时补给增速，守方同效（攻城时敌方守军同样加速；仅我方生效请在战役 F9 开启「守城防御补给」）'),
    ('town_tiers', '小城升至五级', '仅当前单人玩家，适用所有战役。取消后重新安装，保留已建和在建建筑'),
]
ADDON_NAMES = {key: title for key, title, _ in ADDON_SPECS}
assert tuple(ADDON_NAMES) == ADDON_KEYS
TOWN_SAVE_WARNING = ('使用过「小城升至五级」的存档可能依赖新增建筑。卸载后可能无法载入。'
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
    'cap': ValueSpec(ADDON_VALUES['cap'], '倍数', '倍', *CAP_VALUE_RANGE, Options.cap_value, 5, width=9),
    'agent_ai': ValueSpec(ADDON_VALUES['agent_ai'], '减益', ATTRIBUTES['agent_ai'][6],
                          0, ATTRIBUTES['agent_ai'][4], ATTRIBUTES['agent_ai'][5], 5),
    'siege_supply': ValueSpec(ADDON_VALUES['siege_supply'], '倍速', '倍',
                              *SIEGE_SUPPLY_RATE_RANGE, DEFAULT_SIEGE_SUPPLY_RATE, 1, width=7),
}


def parse_value(key, text):
    """The number typed for a module parameter; ValueError names the allowed range."""
    spec = ADDON_VALUE_SPECS[key]
    try:
        value = float(str(text).strip())
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or not spec.minimum <= value <= spec.maximum:
        raise ValueError(f'{ADDON_NAMES[key]}的{spec.label}必须在 '
                         f'{ui.fmt_number(spec.minimum)}～{ui.fmt_number(spec.maximum)} 之间')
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
    verify_contents(package, read_manifest(package), files)
    check_startup_tables(files)
    versions = {n.split('\\')[1]: db_header(b)[0] for n, b in files.items() if n.startswith('db\\')}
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


def prepare_payload(game, addons=None, package=BUNDLE):
    """The bundled Pack while it matches the game, otherwise one built from the game as installed.

    addons: {key: True, ...} for the chosen modules, plus 'cap_value' / 'agent_ai_value'.
    """
    if not addons and Path(package).is_file():
        comp = check_compatibility(game_path(game), package)
        recorded = manifest_addons(comp.manifest)
        if comp.usable and comp.manifest.get('trainer_version') == VERSION and not (recorded and recorded['enabled']):
            return verify_game(game, package)
    from build_ingame import build_ingame
    return verify_game(game, build_ingame(game, addons=addons or None, local_dir=REFERENCE)[0])


def smoke_test(path, game_dir=None):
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
            (test_game / 'Warhammer3.exe').touch()
            shutil.copyfile(game / 'data/db.pack', data / 'db.pack')
            history = Path(sandbox) / 'history'
            target = install(test_game, verify_game(game), history)
            if detect_installed_mode(test_game).kind != 'ok':
                raise ValueError('隔离安装回读失败')
            damaged = b'PFH5'
            target.write_bytes(damaged)
            if not detect_installed_mode(test_game).conflict:
                raise ValueError('未识别截断的安装包')
            original = quarantine_conflict(test_game)
            install(test_game, payload, history)
            recorded = manifest_addons(check_compatibility(test_game, target).manifest)
            if not recorded or recorded['enabled'] != list(ADDON_KEYS):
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
                      addons=ADDON_KEYS, recovery_verified=True)
    except Exception as exc:
        result = dict(error=f'{type(exc).__name__}: {exc}')
    Path(path).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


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


def describe_addons(record):
    """'全局战斗回血上限（50 倍）、基斯里夫祈祷神器奖励' for a manifest record."""
    parts = []
    for key in record['enabled']:
        text = ADDON_NAMES.get(key, key)
        spec = ADDON_VALUE_SPECS.get(key)
        if spec and spec.key in record['values']:
            text += f'（{ui.fmt_number(record["values"][spec.key])} {spec.unit}）'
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
        if installed != VERSION:
            return InstallStatus('info', f'可更新到 {VERSION}', f'当前安装的是 {installed}。点击「一键安装」更新。', addons)
        ready = '单人战役按 F9，在总览保存配置或一键加载。「小城升至五级」在安装器附加模块中设置。'
        skipped = status.manifest.get('skipped_towns')
        if addons is None:
            title, detail = '已安装游戏内面板', '这个安装包没有记录附加模块，重新安装后会记录。'
        elif addons['enabled']:
            title = f'已安装 · 含 {len(addons["enabled"])} 个附加模块'
            detail = f'附加模块：{describe_addons(addons)}。'
        else:
            title, detail = '已安装 · 纯净面板', '一切就绪：'
        if isinstance(skipped, dict) and skipped:
            notes = tuple(f'已跳过小城路线 {chain}：{reason}' for chain, reason in sorted(skipped.items()))
            detail = f'已跳过 {len(notes)} 条不兼容的小城路线，详见「查看日志」。请备份使用过扩建的旧存档。'
            return InstallStatus('ok', title, detail, addons, town_warnings=notes)
        return InstallStatus('ok', title, detail + ready, addons)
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
            'addon_values': dict(addon_values)}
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
        tk.Label(head, image=ui.disc(head, px(42), THEME['gold_dim'], ring=THEME['sel_line'], ring_w=1.5),
                 text='◆', compound='center', fg=THEME['gold_ink'], bg=THEME['bg'], font=ui.font(self, 'em'),
                 bd=0).pack(side='left')
        names = tk.Frame(head, bg=THEME['bg'])
        names.pack(side='left', padx=(px(14), 0))
        tk.Label(names, text='TOTAL WAR: WARHAMMER III', font=ui.font(self, 'xs'), bg=THEME['bg'], fg=THEME['gold']).pack(anchor='w')
        tk.Label(names, text='游戏内修改面板 · 安装器', font=ui.font(self, 'h1'), bg=THEME['bg'], fg=THEME['ink']).pack(anchor='w')

        self.hero = ui.StatusHero(body)
        self.hero.pack(fill='x')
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
        tk.Label(addon_head, text='附加模块（可选）', font=ui.font(self, 'body_b'), bg=THEME['card'], fg=THEME['ink']).pack(side='left')
        self.addon_summary = ui.Badge(addon_head, '纯净面板', 'neutral', style='xs')
        self.addon_summary.pack(side='left', padx=(px(10), 0))
        self._addon_body = tk.Frame(addon_card, bg=THEME['card'])
        tk.Frame(self._addon_body, bg=THEME['divider'], height=1).pack(fill='x', pady=(px(10), px(4)))
        self.addon_grid = ui.AddonGrid(self._addon_body, ADDON_SPECS, self.addons,
                                       values={k: (self.values[k], spec) for k, spec in ADDON_VALUE_SPECS.items()})
        self.addon_grid.pack(fill='x')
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
        ui.Button(row, '自动查找', self.rediscover, variant='ghost').pack(side='right', padx=(px(6), 0))
        ui.Button(row, '浏览…', self.browse, variant='secondary').pack(side='right', padx=(px(10), 0))
        field = tk.Frame(row, bg=THEME['input_bg'], highlightthickness=1, highlightbackground=THEME['border'],
                         highlightcolor=THEME['sel_line'])
        field.pack(side='left', fill='x', expand=True)
        entry = tk.Entry(field, textvariable=self.path, bd=0, relief='flat', bg=THEME['input_bg'], fg=THEME['ink'],
                         insertbackground=THEME['gold'], font=ui.font(self, 'body'), highlightthickness=0)
        entry.pack(fill='x', padx=px(10), pady=px(8))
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
            if key in chosen:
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
                self.addon_grid.fields[key].set_invalid(self.addons[key].get())
        n = sum(v.get() for v in self.addons.values())
        text = f'已选 {n} / {len(ADDON_SPECS)}' if n else '纯净面板'
        if self.status.kind == 'ok' and self.pending_change():
            text += ' · 未应用'
        self.addon_summary.set(text, 'gold' if n else 'neutral')
        self._refresh_actions()

    # ---------------------------------------------------------------- state
    def _draw_badge(self, status):
        self.status = status
        self.hero.set_state(status.kind, status.title, status.desc)
        self._selection_changed()

    def _refresh_actions(self):
        kind = self.status.kind
        if self.status.conflict:
            self.primary_cta_btn.set_text('隔离并保留冲突文件')
            self.primary_cta_btn.set_command(self.recover)
            self.reinstall_cta_btn.set_text('重新检查')
            self.reinstall_cta_btn.set_command(self.verify_only)
        elif self.status.newer:
            self.primary_cta_btn.set_text('启动游戏')
            self.primary_cta_btn.set_command(self.open_game)
            self.reinstall_cta_btn.set_text('验证安装')
            self.reinstall_cta_btn.set_command(self.verify_only)
        elif kind == 'ok' and self.pending_change():
            self.primary_cta_btn.set_text('重新安装以应用更改')
            self.primary_cta_btn.set_command(self.deploy)
            self.reinstall_cta_btn.set_text('启动游戏')
            self.reinstall_cta_btn.set_command(self.open_game)
        elif kind == 'ok':
            self.primary_cta_btn.set_text('启动游戏')
            self.primary_cta_btn.set_command(self.open_game)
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
        for btn in (self.primary_cta_btn, self.reinstall_cta_btn, self.uninstall_btn):
            btn.set_enabled(not self._busy)

    # -------------------------------------------------------------- actions
    def verify_only(self):
        if self._busy:
            return
        try:
            game = self.path.get()
            status = detect_installed_mode(game)
            if status.kind in ('stale', 'error'):
                self._draw_badge(status)
                self.log('验证未通过：' + status.title + '。' + status.desc)
                return
            target = pack_target(game)
            if target.is_file():
                mode = read_pack(target, lambda n: n == 'wh3pt_mode.txt')
                if mode.get('wh3pt_mode.txt') == b'ingame-v2':
                    verify_game(game, target)
                status = replace(status, title='已安装包与游戏表校验通过')
            else:
                verify_game(game)
                status = replace(status, title='内置包与游戏表匹配，尚未安装')
            self._draw_badge(status)
            self.log(status.title + '：' + game)
        except Exception as exc:
            self._draw_badge(InstallStatus('error', '验证未通过', str(exc)))
            self.log('验证未通过：' + str(exc))
            messagebox.showerror('验证失败', str(exc))

    def _finish_deploy(self, game_dir, target=None, error=None, saved=None):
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
        self._draw_badge(replace(status, desc=detail + status.desc + warning))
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
        if not use_async:
            try:
                target = install(game_dir, prepare_payload(game_dir, chosen), HOME / 'history')
            except Exception as exc:
                self._finish_deploy(game_dir, error=exc)
                return
            self._finish_deploy(game_dir, target=target, saved=saved_snap)
            return

        self._set_busy(True)
        self.hero.set_state('info', '正在编译并安装…', '正在后台校验游戏数据并生成修改器包，请勿关闭窗口或启动游戏…')
        outcome = {}

        def worker():
            try:
                outcome['target'] = install(game_dir, prepare_payload(game_dir, chosen), HOME / 'history')
            except Exception as exc:
                outcome['error'] = exc
            finally:
                outcome['done'] = True

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            if not self.winfo_exists():
                return
            if not outcome.get('done'):
                self.after(50, poll)
                return
            self._finish_deploy(game_dir, target=outcome.get('target'), error=outcome.get('error'), saved=saved_snap)

        self.after(50, poll)

    def recover(self):
        if self._busy or not messagebox.askyesno('保留并隔离冲突文件',
                '将游戏 data 目录中的同名文件改为 .disabled 后缀。原文件保留，游戏将停止加载它。继续吗？'):
            return
        try:
            saved = quarantine_conflict(self.path.get())
        except (OSError, ValueError) as exc:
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
            removed = uninstall(self.path.get(), HOME / 'history')
            self._draw_badge(InstallStatus('info', '已卸载修改器' if removed else '未找到已安装文件',
                                           '已安全移除并备份配置包。' if removed else '当前游戏目录未找到本修改器的包。'))
            self.log('卸载完成' if removed else '无需卸载')
        except Exception as exc:
            messagebox.showerror('卸载失败', str(exc))

    def open_game(self):
        self.refresh_status()
        if self.status.kind in ('stale', 'error'):
            messagebox.showwarning('启动游戏', self.status.title + '。' + self.status.desc)
            return
        if not launch_game_or_dir(self.path.get()):
            messagebox.showinfo('启动游戏', '请先确认游戏安装目录有效。')

    def open_game_dir(self):
        p = Path(self.path.get())
        if p.is_dir():
            os.startfile(p)

    def show_guide(self):
        guide = RESOURCE_DIR / 'docs/使用说明.txt'
        if guide.is_file():
            os.startfile(guide)
        else:
            messagebox.showinfo('使用说明', '进入单人战役后按 F9 或点击顶栏「◆ 修改器」即可打开面板。')

    def show_log(self):
        lines = [*self.logs, *self.status.town_warnings]
        messagebox.showinfo('操作日志', '\n'.join(lines) if lines else '暂无操作记录。')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--smoke']:
        smoke_test(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        ui.enable_dpi_awareness()
        Installer().mainloop()
