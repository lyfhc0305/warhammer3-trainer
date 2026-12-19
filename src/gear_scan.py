"""Read a bounded campaign snapshot. Only display metadata can cross into the generator."""
from dataclasses import dataclass, field
import re

FILE = 'wh3pt_gear_scan.txt'
SOURCE = 'wh3pt_gear_source'
TIERS = {'legendary', 'crafted', 'rare', 'custom'}
LIMIT = 16_000_000


def validate_saved(rows):
    if type(rows) is not dict or len(rows) > 4096:
        raise ValueError('装备补全清单异常')
    for key, pair in rows.items():
        if (not re.fullmatch(r'[A-Za-z0-9_.-]{1,220}', key) or key.lower().startswith('wh3pt_')
                or type(pair) is not list or len(pair) != 2 or pair[0] not in TIERS
                or type(pair[1]) is not str or len(pair[1]) > 200
                or re.search(r'[\x00-\x1f|{}\[\]~]', pair[1])):
            raise ValueError('装备补全条目异常')
    return rows


@dataclass
class Scan:
    signature: str
    live: dict = field(default_factory=dict)
    saved: dict = field(default_factory=dict)
    used: dict = field(default_factory=dict)
    status: str = ''
    matched: int = 0
    unresolved: list = field(default_factory=list)
    independent: bool = False

    def read(self, game, version, installed, input_signature=None, *, selection=None):
        same = installed and installed.get('_gear_source') == self.signature
        if same:
            self.saved = installed.get('gear_scan', {})
        path = game / FILE
        try:
            if not path.exists():
                self.status = '尚无战役扫描。启用主包和原 Mod 进入单人战役即可扫描，也可在 F9 神器页重扫。'
                return
            if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
                raise ValueError
            with path.open('rb') as stream:
                blob = stream.read(LIMIT + 1)
            if len(blob) > LIMIT or not blob.endswith(b'\n'):
                raise ValueError
            lines = blob.decode('utf-8').replace('\r\n', '\n')[:-1].split('\n')
            if not 3 <= len(lines) <= 50002 or lines[-1] != f'END\t{len(lines)-2}':
                raise ValueError
            header, build, stamp = lines[0].split('\t')
            independent = header == 'WH3PT-GEAR-2' and stamp == 'campaign'
            if not independent and header != 'WH3PT-GEAR-1':
                raise ValueError
            legacy = (installed and 'gear_scan' not in installed and installed['signature'] == input_signature
                      and len(stamp) == 16 and stamp == installed.get('_gear_token'))
            if build != version or not (independent or stamp == self.signature or legacy):
                self.status = '已忽略其他游戏版本或 Mod 配置的扫描。请使用当前方案重新进入战役扫描。'
                return
            if independent:
                # No installed catalog can attest to the input order yet.
                # Reject stale observations and require enabled DB rows below.
                if not selection or not selection.chosen or not selection.paths:
                    self.status = '未确认启用清单，已忽略首次战役扫描。'
                    return
                captured = path.stat().st_mtime_ns
                list_fresh = selection.chosen.stamp <= captured
                if not list_fresh and selection.chosen.packs:
                    list_fresh = any(
                        not o.error and o.stamp <= captured and o.packs == selection.chosen.packs
                        for o in selection.orders
                    )
                if (not list_fresh or (game / 'data/db.pack').stat().st_mtime_ns > captured
                        or any(p.stat().st_mtime_ns > captured for p in selection.paths)):
                    if same and self.saved:
                        self.status = '已沿用当前预加载包内的战役补全记录；如需更新请进战役重扫。'
                    else:
                        self.status = '启用清单或游戏文件晚于本次扫描，已忽略。请用当前方案进战役重扫。'
                    return
            rows = {}
            for line in lines[1:-1]:
                key, label, tier, score, category, slot, effects, skills, group = line.split('\t')
                if not key or len(key) > 512 or key in rows or key.lower().startswith('wh3pt_'):
                    raise ValueError
                if score and not re.fullmatch(r'-?\d{1,10}(?:\.0+)?', score):
                    raise ValueError
                rows[key] = (label, tier.strip().lower(), int(float(score)) if score else None, category)
            self.live = rows
            self.independent = independent
            self.status = ('未加载装备包，' if independent else '') + f'战役扫描共 {len(rows)} 条原始记录'
        except (ValueError, OSError):
            self.status = '扫描文件不完整或无法读取，已忽略。请在 F9 神器页重扫。'

    def candidates(self, extra, stock, safe_text, static_tier):
        """Require a real Mod row. A snapshot never supplies a DB key, effect, skill or path."""
        result = dict(self.saved)
        for row in extra:
            key = row['key']
            if key not in self.live or row['category'] == 'mount':
                continue
            self.matched += 1
            label, tier, score, category = self.live[key]
            if ((self.independent and (not category or score is None))
                    or (category and category != row['category'])
                    or (score is not None and score != row['uniqueness_score'])):
                self.unresolved.append(f'{key}  游戏内分类或评分与本地记录不同，保留静态结果')
                continue
            if tier in ('gold', 'golden'):
                tier = 'crafted'
            if tier in ('common', 'uncommon'):
                continue
            if tier and tier not in TIERS:
                tier = 'custom'
            if not tier:
                tier = static_tier(row)
            if tier not in TIERS:
                self.unresolved.append(f'{key}  未取得可核对的高等级品质')
                continue
            if '{{' in label or label in (key, 'ancillaries_onscreen_name_' + key):
                label = ''
            title = safe_text(re.sub(r'\[\[.*?\]\]', '', label))
            result[key] = [tier, title or self.saved.get(key, ['', ''])[1]]
        if self.independent:
            return result  # Unmatched records have no verified source in this load order.
        for key in self.live.keys() - stock - {r['key'] for r in extra}:
            if self.live[key][1] in TIERS:
                self.unresolved.append(f'{safe_text(key)}  未在本机启用包中找到装备定义')
        return result
