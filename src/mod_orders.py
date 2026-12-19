"""Read saved WH3 orders. No pack or subscription is opened during source selection."""
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re

from trainer_core import STEAM_APP_ID

# Match the command itself even if its argument is malformed. A half-read
# load order must not silently replace a previously working preloaded roster.
_DIRECTIVE = re.compile(
    r'(?im)(?:^|;)[ \t]*(?:(?://|#|--)[^\r\n]*|'
    r'(add_working_directory|working_directory|mod|exclude_pack_file)\b'
    r'(?:[ \t]++(?:"([^"\r\n]+)"|([^;"\r\n]++))(?=[ \t]*(?:;|\r?$)))?)')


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


def _parse_text_list(path, content):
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
    return names, dirs, excluded


LEGACY = '20190104-moddata.dat'
TWMM = 'TWMM/used_mods.txt'
TWMM_LAUNCH = 'TWMM/games/wh3/used_mods.txt'
TWMM_SESSION = 'TWMM/config/modprofile_session/wh3.twmods'
TRAINER_PACKS = frozenset({'wh3pt_mod_elites.pack', 'wh3pt_local_elites.pack',
                           *(f'wh3pt_ws_{k}.pack' for k in ('core', 'army', 'agents', 'slots', 'towns'))})


@dataclass(frozen=True)
class Order:
    path: Path
    source: str
    stamp: int
    count: int = 0
    error: str = ''
    packs: tuple = ()

    @property
    def title(self):
        if self.source == LEGACY:
            return '旧版启动器'
        if self.source == TWMM_LAUNCH:
            return '抢先体验版 · 启动清单'
        if self.source == TWMM:
            return '抢先体验版 · 旧路径'
        if self.source.startswith('TWMM/config/'):
            return '抢先体验版 · 当前方案'
        return self.source

    @property
    def label(self):
        try:
            date = datetime.fromtimestamp(self.stamp // 1_000_000_000).strftime('%Y-%m-%d %H:%M:%S') if self.stamp else ''
        except (OSError, OverflowError, ValueError):
            date = ''
        status = '读取失败' if self.error else f'启用 {self.count} 个'
        return f'{self.title}    {status}    {date}'


def _profile(content):
    """TWMM exports one lookup key per enabled entry, in load order."""
    names = []
    for number, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(('#', '//')) or line == 'TW Mod Profile':
            continue
        match = re.fullmatch(r'mod_lookup_key://[^@/\s]+@([^:]+):(.+)/([^/]+\.pack)', line, re.I)
        if not match:
            raise ValueError(f'TWMM 方案第 {number} 行无法识别，请重新导出')
        kind, origin, name = match.groups()
        if any(c in name for c in '\\:*?"<>|') or name != name.strip():
            raise ValueError(f'TWMM 方案第 {number} 行包名无效')
        kind = kind.casefold()
        if kind == 'steam_workshop':
            item = re.fullmatch(r'(\d+)/(\d+)(?:@\d+)?', origin)
            if not item or item[1] != str(STEAM_APP_ID):
                raise ValueError(f'TWMM 方案第 {number} 行不是战锤 3 工坊条目')
            names.append(f'../../workshop/content/{STEAM_APP_ID}/{item[2]}/{name}')
        elif kind in ('local', 'game_dir') and origin.casefold() in ('data', 'warhammer3/data', '1142710/data'):
            names.append(f'data/{name}')
        elif kind == 'local' and origin == 'missing':
            # A TWMM placeholder must never select an unrelated namesake.
            names.append(f'missing/{name}')
        else:
            raise ValueError(f'TWMM 方案第 {number} 行来源不明，请改用启动清单')
    return names, [], set()


def _parse(path, content):
    if not content.strip():
        return [], [], set()
    if path.suffix.lower() == '.twmods' or path.parent.name == 'modprofile_session':
        return _profile(content)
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
            uuid = str(r.get('uuid', ''))
            if uuid.isdigit() and Path(pack).name == pack:
                # A launcher UUID belongs to this item, not every subsequent mod.
                pack = f'../../workshop/content/1142710/{uuid}/{pack}'
            names.append(pack)
        return names, dirs, set()
    result = _parse_text_list(path, content)
    if path.parent.name in ('TWMM', 'wh3') and not any(result) and any(
            line.strip() and not line.lstrip().startswith(('#', '//', '--', ';')) for line in content.splitlines()):
        raise ValueError('抢先体验版清单格式异常，请在 TWMM 中重新保存')
    return result


def choose(game, ca, ignore, manual=None):
    """Compare live snapshots only. Saved profiles are opt-in for this window."""
    twmm = ca / 'TWMM'
    sessions = twmm / 'config/modprofile_session'
    # TWMM saves the active selection on close and writes a separate
    # per-game launch file on Play. Prefer the latter for identical times.
    candidates = [ca / TWMM_LAUNCH, ca / TWMM_SESSION,
                  game / 'used_mods.txt', game / 'mod_list.txt', twmm / 'used_mods.txt',
                  ca / 'Warhammer3/scripts/user.script.txt', ca / 'Launcher' / LEGACY]
    # TWMM shares this folder with other Total War games. Match the title
    # or Steam ID in the session name, even if another game's file contains
    # stale WH3 keys. Never auto-select a saved export from modprofiles.
    for path in sorted(sessions.glob('*.txt')):
        if re.search(r'(?i)(?:^|[_. -])(?:warhammer[ _-]?(?:3|iii)|wh3|1142710)(?:$|[_. -])', path.stem):
            candidates.append(path)
    if manual:
        manual = Path(manual)
        if manual not in candidates:
            if (not manual.is_absolute() or manual.drive.startswith('\\\\')
                    or manual.suffix.casefold() != '.twmods'):
                raise ValueError('请选择本地 TWMM 的 .twmods 方案或已识别的清单')
            candidates.append(manual)
    parsed = {}
    for path in candidates:
        if path != manual and not path.is_file():
            continue
        source = path.relative_to(ca).as_posix() if path.is_relative_to(twmm) else path.name
        if path.suffix.casefold() == '.twmods' and path != ca / TWMM_SESSION:
            source = 'TWMM/' + path.name
        stamp = 0
        try:
            stamp = path.stat().st_mtime_ns
            content = _read(path)
            names, dirs, excluded = _parse(path, content)
            if path.name == 'user.script.txt' and not (names or dirs or excluded) and path != manual:
                continue  # A graphics-only script is not a mod selection.
            skip = excluded | ignore | TRAINER_PACKS
            ordered = tuple(dict.fromkeys(
                Path(n).name.casefold() for n in names if Path(n).name.casefold() not in skip
            ))
            order = Order(path, source, stamp, len(ordered), packs=ordered)
            parsed[order] = (names, dirs, excluded)
        except (OSError, ValueError, RecursionError) as exc:
            parsed[Order(path, source, stamp, error=str(exc))] = ([], [], set())
    orders = tuple(sorted(parsed, key=lambda o: o.stamp, reverse=True))
    if not orders:
        return None, (), '', ([], [], set())
    if manual:
        chosen = next(o for o in orders if o.path == manual)
        return chosen, orders, '', parsed[chosen]
    # Prefer the two official managers when both exist. A game-root
    # used_mods.txt can be an older launcher's duplicate or empty stub.
    legacy = next((o for o in orders if o.source == LEGACY), None)
    early = next((o for o in orders if o.source.startswith('TWMM/')), None)
    chosen, fallback = orders[0], ''
    if legacy and early and (chosen in (legacy, early) or (not chosen.count and not chosen.error)):
        chosen, other = (early, legacy) if early.stamp >= legacy.stamp else (legacy, early)
        if not chosen.count and not chosen.error and other.count:
            fallback = f'{chosen.title}没有启用的第三方 Mod，已自动使用{other.title}。'
            chosen = other
    return chosen, orders, fallback, parsed[chosen]
