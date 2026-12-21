"""Preview, validate and replace only this tool's optional local elite pack."""
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile

import elite_preload as preload
from elite_preload import NAME, Preview, inspect_pack, selection_for
from trainer_core import (atomic_write, exclusive_pack_operation, game_path, running, sha,
                          user_data_dir)


def target_path(game):
    data = game_path(game) / 'data'
    path = data / NAME
    if any(p.is_symlink() or p.is_junction() for p in (data, path)) or (path.exists() and not path.is_file()):
        raise ValueError('扩展包或游戏 data 目录不能是链接，且同名路径必须是常规文件')
    return path


def backups(game):
    key = sha(os.path.normcase(str(game_path(game))).encode('utf-8'))[:16]
    return user_data_dir() / 'elite-backups' / key


def current(game):
    path = target_path(game)
    if not path.exists():
        return '', None
    meta = inspect_pack(path)
    return sha(path.read_bytes()), meta


def scan(game, ca=None):
    previous, info = current(game)
    return preload.generate(game, ca, previous, modules=preload.Modules.from_pack(info), installed=info)


def _same_sources(info, inputs):
    return (info['signature'] == inputs.signature
            or (info.get('version') == '2.47.0' and info['signature'] == inputs.combined_signature)
            or (info.get('version') in ('2.46.0', '2.46.1') and info['signature'] == inputs.legacy_signature))


def _same_result(info, preview):
    return bool(preview.payload and info['content'] == preview.content
                # An older pack with identical content needs no refresh when
                # the new default switches find nothing to add.
                and (preload.Modules.from_pack(info) == preview.modules
                     or (not preview.gear and not preview.buffs and not preview.army
                         and preload.Modules.for_preview(info) == preview.modules))
                and info['units'] == {u['id']: u['mod'] for u in preview.units})


@dataclass(frozen=True)
class Review:
    """One read-only check, reusable in the installer and in the standalone window."""
    preview: Preview | None
    previous: str = ''
    installed: dict | None = None
    error: str = ''
    uncertain: bool = False
    orders: tuple = ()

    @property
    def matches(self):
        # Comparing the input order alone misses a changed generator. Comparing
        # whole packs would force a rewrite for a version-only marker change.
        return bool(self.installed and self.preview and _same_sources(self.installed, self.preview.inputs)
                    and _same_result(self.installed, self.preview))

    @property
    def at_risk(self):
        return self.uncertain or bool(self.preview and self.preview.inputs.enabled and not self.matches)

    @property
    def can_save(self):
        return bool(self.preview and self.preview.payload and not self.matches and not self.uncertain)

    @property
    def show_after_install(self):
        if self.at_risk or self.error:
            return self.at_risk or bool(self.previous)
        sel = self.preview.inputs.selection
        return bool(self.preview.warnings or sel.omitted or sel.partial or sel.fallback) or (
            not self.matches and bool(self.previous or self.preview.payload or self.preview.skipped))

    @property
    def added(self):
        if not self.preview or not self.installed:
            return set()
        return {u['id'] for u in self.preview.units} - self.installed['units'].keys()

    @property
    def removed_extras(self):
        if not self.preview or not self.installed:
            return 0, 0
        ids = self.installed.get('_catalog_ids', {})
        return (len(set(ids.get('gear', ())) - {r['id'] for r in self.preview.gear}),
                len(set(ids.get('buffs', ())) - {r['id'] for r in self.preview.buffs}))

    @property
    def removed(self):
        if not self.preview or not self.installed:
            return {}
        ids = {u['id'] for u in self.preview.units}
        return {key: source for key, source in self.installed['units'].items() if key not in ids}


def review(game, ca=None, *, modules=None, order=None):
    """A broken optional add-on must not invalidate a successfully installed clean core."""
    try:
        game = game_path(game)
    except (OSError, ValueError) as exc:
        return Review(None, error=str(exc))
    previous, installed = '', None
    try:
        previous, installed = current(game)
        if modules is None:
            modules = preload.Modules.for_preview(installed)
        options = {'order': order} if order else {}
        if installed and modules.gear:
            options['installed'] = installed
        preview = preload.generate(game, ca, previous, modules=modules, **options)
        if current(game)[0] != previous:
            raise ValueError('原扩展包在检查期间发生变化，请重新扫描')
        return Review(preview, previous, installed, uncertain=bool(previous and not preview.inputs.selection.source))
    except Exception as exc:
        # Even if no preview can be built, offer backup/removal for a recognised
        # old pack and warn when the launcher may still be loading it.
        try:
            sel = selection_for(game, ca, order=order)
            uncertain = NAME in sel.requested or (target_path(game).exists() and not sel.source)
            orders = sel.orders
        except (OSError, ValueError):
            uncertain = True
            orders = ()
        return Review(None, previous, installed, str(exc) or type(exc).__name__, uncertain, orders)


def check_launch(game, ca=None):
    """Do not block vanilla play because a disabled optional file is stale."""
    sel = selection_for(game, ca)
    if NAME not in sel.requested:
        if not sel.source and target_path(game).exists():
            raise ValueError('无法确认精英预加载包是否启用，请检查启动器清单')
        return
    previous, info = current(game)
    if not info:
        raise ValueError('启动器仍启用了缺失的精英预加载包，请取消勾选或重新生成')
    live = preload.generate(game, ca, modules=preload.Modules.from_pack(info), replay=info)
    if not live.inputs.enabled or not _same_sources(info, live.inputs):
        raise ValueError('精英预加载包与当前游戏、Mod 或顺序不符。请刷新预加载包或先在启动器停用它。')
    if not _same_result(info, live) or current(game)[0] != previous:
        raise ValueError('独立包与当前兵种安全检查结果不符，请刷新或在启动器停用。')


def _check_target(game, previous):
    path = target_path(game)
    if current(game)[0] != previous:
        raise ValueError('原扩展包在操作期间发生变化，请重新扫描')
    if running():
        raise ValueError('请完全退出战锤 3 后再操作精英预加载包')
    return path


def _backup(game, target, previous):
    if not previous:
        return None
    data = target.read_bytes()
    if sha(data) != previous:
        raise ValueError('原扩展包已变化，已停止备份')
    dest = backups(game) / (previous + '.pack')
    if dest.is_symlink() or dest.is_junction() or dest.is_dir():
        raise ValueError('备份路径不能是链接或目录')
    if not dest.is_file() or dest.read_bytes() != data:
        atomic_write(dest, data)
    if dest.read_bytes() != data:
        raise ValueError('备份校验失败，保留原包')
    return dest


def _replace(game, payload, previous, ca, reviewed=None, order=None):
    path = _check_target(game, previous)
    with tempfile.TemporaryDirectory() as folder:
        probe = Path(folder) / NAME
        probe.write_bytes(payload)
        info = inspect_pack(probe)
    # Rebuild from the active sources. An old backup may contain previously
    # accepted unsafe units even when the enabled packs have never changed.
    live = preload.generate(game, ca, modules=preload.Modules.from_pack(info), replay=info,
                            order=reviewed.manual if reviewed else order)
    current_list = live.inputs.selection
    if reviewed and reviewed.source != current_list.source:
        raise ValueError('启用清单来源已切换，请重新扫描。原包未动。')
    if reviewed and (reviewed.omitted != current_list.omitted or reviewed.recovered != current_list.recovered
                     or reviewed.partial != current_list.partial):
        raise ValueError('跳过、部分读取或重新定位的 Mod 已变化，请重新扫描。原包未动。\n' +
                         current_list.diagnostics())
    if not _same_sources(info, live.inputs):
        raise ValueError('游戏或 Mod 清单已变化，请恢复对应组合或重新扫描。原包未动。')
    if not _same_result(info, live):
        raise ValueError('独立包与当前兵种安全检查结果不符，请重新扫描。原包未动。')
    if previous == sha(payload):
        _check_target(game, previous)
        return path
    saved = _backup(game, path, previous)
    _check_target(game, previous)
    atomic_write(path, payload)
    try:
        if current(game)[0] != sha(payload):
            raise ValueError('精英预加载包写入后校验失败')
    except Exception:
        if saved:
            atomic_write(path, saved.read_bytes())
        elif path.is_file():
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return path


@exclusive_pack_operation
def save(game, preview: Preview, ca=None):
    if not preview.payload or preview.game != game_path(game):
        raise ValueError('目录已改变或未找到可用内容，不写入空包')
    return _replace(game, preview.payload, preview.previous, ca, preview.inputs.selection)


@exclusive_pack_operation
def remove(game, previous):
    if not previous:
        raise ValueError('未检测到可停用的预加载包')
    path = _check_target(game, previous)
    saved = _backup(game, path, previous)
    _check_target(game, previous)
    path.unlink()
    return saved


@exclusive_pack_operation
def restore(game, filename, previous, ca=None, *, order=None):
    path = Path(filename)
    if (path.is_symlink() or path.is_junction() or not path.is_file()
            or path.resolve().parent != backups(game).resolve()):
        raise ValueError('请选择本游戏目录对应的预加载备份')
    inspect_pack(path)
    payload = path.read_bytes()
    if path.name != sha(payload) + '.pack':
        raise ValueError('精英包备份已损坏')
    return _replace(game, payload, previous, ca, order=order)
