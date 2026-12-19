"""Select the newest autosave per campaign and the most recent local single-player save."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import tempfile

import install_cache
from elite_save import CampaignESF, check
from game_compat import check as check_compatibility, manifest_addons
from slot_expansion import expand
from trainer_core import exclusive_pack_operation, pack_target, running, user_data_dir


# random_localisation_strings_string_auto_save_filename in the game's local_*.pack.
AUTO_NAMES = tuple(name.casefold() for name in (
    '自动保存', '自動儲存', '自动存档', '自動存檔', '自動保存', 'Auto-save', 'Autosave', 'Auto save',
    'Salvamento auto.', 'Automatické uložení', 'Sauvegarde auto', 'Automatisches Speichern',
    'Autosalvataggio', '자동 저장', 'Autozapis', 'Автосохранение', 'Autoguardado', 'Otomatik Kaydetme',
))


def saves_dir():
    appdata = os.environ.get('APPDATA')
    check(appdata and Path(appdata).is_absolute(), '找不到当前用户的游戏存档目录')
    return Path(appdata) / 'The Creative Assembly/Warhammer3/save_games'


def backups_dir():
    return user_data_dir() / 'campaign-backups'


@dataclass(frozen=True)
class Candidate:
    source: Path
    digest: bytes


@dataclass(frozen=True)
class ResumePlan:
    snapshot: tuple
    recent: Path | None
    selected: tuple
    errors: tuple


def _snapshot(folder):
    import stat as stat_mod
    if not folder.exists():
        return ()
    check(not folder.is_symlink() and not folder.is_junction(), '存档目录是链接，请手动选择存档')
    entries = []
    for p in folder.iterdir():
        if p.suffix.lower() != '.save':
            continue
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if stat_mod.S_ISREG(st.st_mode):
            entries.append((st.st_mtime_ns, p))
    return tuple(sorted(entries, reverse=True))


def _auto(name):
    name = name.casefold()
    return any(name == suffix or name.endswith('_' + suffix) for suffix in AUTO_NAMES)


def _campaign_key(source):
    # The file suffix combines the turn and a session number. Read the
    # persistent identifier from the outer ESF instead of splitting digits.
    check(source.stat().st_size >= 20, '存档文件过小或为空')
    with source.open('rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as view:
        with CampaignESF(view) as doc:
            faction, label = doc.header()
            if not _auto(doc.string(label)):
                return None
            header = doc.child(doc.root, 'SAVE_GAME_HEADER')
            session = doc.child(header, 'GAME_PERSISTENT_SESSION_ID')
            identifier = doc.string(next(doc.children(session)))
            check(identifier and identifier != '0', '缺少战役标识')
            return identifier, faction, doc.string(list(doc.children(header))[12])


def _ordinary(path):
    check(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1,
          '存档不是普通独立文件')


def preview():
    snapshot = _snapshot(saves_dir())
    if not snapshot:
        return ResumePlan((), None, (), ())
    recent = snapshot[0][1]
    errors, selected, groups, blocked, failed_sources = [], [], {}, set(), set()
    if len(snapshot) > 1 and snapshot[0][0] == snapshot[1][0]:
        errors.append('多个存档时间并列，无法唯一确定「继续战役」，仅处理时间明确的自动档')
        recent = None
    for stamp, source in snapshot:
        name = re.sub(r'(?:\.\d+)?\.save$', '', source.name, flags=re.I)
        if not _auto(name) or name.casefold() in blocked:
            continue
        try:
            _ordinary(source)
            key = _campaign_key(source)
            if key is None:
                continue
            if key not in groups:
                groups[key] = stamp, source
            elif groups[key][0] == stamp:
                groups[key] = stamp, None
                errors.append(f'{name} 有同一时间的自动档，已跳过该组')
        except Exception as exc:
            # An unreadable newer autosave could belong to the same campaign.
            # Do not silently migrate an older turn in its place.
            blocked.add(name.casefold())
            failed_sources.add(source)
            errors.append(f'{source.name}：{exc}')
    paths = {p for _, p in groups.values() if p}
    if recent and recent not in failed_sources:
        paths.add(recent)
    elif recent in failed_sources:
        recent = None
    for _, path in snapshot:
        if path not in paths:
            continue
        try:
            _ordinary(path)
            with path.open('rb') as f:
                selected.append(Candidate(path, hashlib.file_digest(f, 'sha256').digest()))
        except Exception as exc:
            errors.append(f'{path.name}：{exc}')
    return ResumePlan(snapshot, recent, tuple(selected), tuple(errors))


def _unchanged(plan, item):
    check(_snapshot(item.source.parent) == plan.snapshot, '存档列表或保存时间已变化，请重新安装')
    _ordinary(item.source)
    blob = item.source.read_bytes()
    check(hashlib.sha256(blob).digest() == item.digest, '存档内容已变化，请重新安装')
    return blob


def _write_checked(stream, blob):
    stream.write(blob)
    stream.flush()
    os.fsync(stream.fileno())
    stream.seek(0)
    check(stream.read() == blob, '存档写入校验失败')


def _backup_folder(source):
    root = backups_dir()
    root.mkdir(parents=True, exist_ok=True)
    check(not root.is_symlink() and not root.is_junction()
          and not root.resolve().is_relative_to(source.parent.resolve()), '备份目录不能指向存档目录')
    return Path(tempfile.mkdtemp(dir=root, prefix=datetime.now().strftime('%Y%m%d-%H%M%S-')))


def _publish(plan, item, folder, original, result):
    source = item.source
    backup = folder / source.name
    stat = source.stat()
    times = stat.st_atime_ns, stat.st_mtime_ns
    pending = backup.with_suffix('.tmp')
    try:
        with pending.open('x+b') as f:
            _write_checked(f, original)
        os.utime(pending, ns=times)
        pending.rename(backup)
    finally:
        pending.unlink(missing_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=source.parent, prefix='.wh3pt-', suffix='.tmp',
                                         delete=False) as f:
            temp = Path(f.name)
            _write_checked(f, result)
        # Keep the original ordering even if an older campaign is processed last.
        os.utime(temp, ns=times)
        check(temp.stat().st_mtime_ns == stat.st_mtime_ns, '无法保留原存档时间')
        check(backup.read_bytes() == original, '原档备份校验失败')
        import time
        delays = (0.05, 0.1, 0.2, 0.4, 0.8)
        for attempt, delay in enumerate(delays):
            check(not running(), '游戏已启动，取消存档切换')
            _unchanged(plan, item)
            try:
                os.replace(temp, source)
                temp = None
                break
            except PermissionError:
                if attempt == len(delays) - 1:
                    raise
                time.sleep(delay)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _workers(count):
    # LZMA releases the GIL. Limit concurrent decoded campaigns and leave
    # memory for the game client, OS and compression/verification buffers.
    limit = min(5, os.cpu_count() or 1, max(1, count))
    if os.name != 'nt' or limit == 1:
        return limit
    import ctypes
    stats = (ctypes.c_uint64 * 8)()
    stats[0] = ctypes.sizeof(stats)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stats)):
        return 1
    available = stats[2]
    return max(1, min(limit, (available - 1024**3) // (1024**3)))


def adapt_saves(plan, capital, minor, *, cache_key=None):
    errors, details = list(plan.errors), []
    folder = None
    changed = unchanged = hits = 0
    previous, verified = set(), set()
    if plan.selected and cache_key:
        cache = install_cache.cache_path('saves', plan.selected[0].source.parent)
        previous = install_cache.verified_saves(cache, cache_key)

    # Only the in-memory transformation runs concurrently. The installer
    # thread owns every disk write, backup, final process check and rename.
    pending = deque()

    def finish_one():
        nonlocal folder, changed, unchanged
        item, original, job = pending.popleft()
        try:
            result, changes = job.result()
            if changes:
                if folder is None:
                    folder = _backup_folder(item.source)
                _publish(plan, item, folder, original, result)
                changed += 1
                details.append(f'{item.source.name}：扩容 {len(changes)} 座城镇')
            else:
                unchanged += 1
                details.append(f'{item.source.name}：已达到目标，未重复写入')
            # Never record the old digest for a changed or failed save.
            verified.add(hashlib.sha256(result).hexdigest())
        except Exception as exc:
            errors.append(f'{item.source.name}：{exc}')

    workers = _workers(len(plan.selected))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='campaign') as pool:
        for item in plan.selected:
            if len(pending) >= workers:
                finish_one()
            try:
                check(not running(), '游戏已启动，未处理存档')
                original = _unchanged(plan, item)
                digest = item.digest.hex()
                if digest in previous:
                    verified.add(digest)
                    unchanged += 1
                    hits += 1
                    details.append(f'{item.source.name}：完整校验值与已适配存档一致')
                else:
                    pending.append((item, original, pool.submit(expand, original, capital, minor)))
            except Exception as exc:
                errors.append(f'{item.source.name}：{exc}')
        while pending:
            finish_one()
    if verified and cache_key and verified != previous:
        try:
            install_cache.write(cache, cache_key, json.dumps(sorted(verified)).encode())
        except OSError:
            pass
    if hits:
        details.insert(0, f'已核对 {hits} 份存档的 SHA-256，跳过重复解压。')
    if plan.recent:
        details.insert(0, '最近本地存档：' + plan.recent.name)
    if folder and changed == 0:
        try:
            folder.rmdir()
        except OSError:
            pass
        folder = None
    if folder:
        details.append('原档备份：' + str(folder))
    if not plan.snapshot and not errors:
        summary = '未发现本地单人存档，新战役可直接开局。'
    else:
        summary = f'已备份并扩容 {changed} 份，已有 {unchanged} 份达到目标。'
        summary += '部分存档未处理，详见日志。' if errors else '可直接点「继续战役」。'
    return summary, '\n'.join([*details, *errors]), bool(errors)


@exclusive_pack_operation
def resume_after_install(game, plan, capital, minor):
    """Reacquire the installer lock and verify the exact installed options."""
    status = check_compatibility(game, pack_target(game))
    record = manifest_addons(status.manifest)
    check(status.usable and record and 'slots' in record['enabled']
          and record['values'].get('capital_slots') == capital
          and record['values'].get('minor_slots') == minor, '已安装的扩容设置与本次选择不一致')
    if status.manifest.get('mixer_compat'):
        return 'MIXER 兼容地图用于新战役，未改写现有存档。', '', False
    key = install_cache.save_key(status.manifest, capital, minor)
    return adapt_saves(plan, capital, minor, cache_key=key)
