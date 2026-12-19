"""Export a local profile to dist/preload for offline inspection. No game writes."""
import argparse
from collections import Counter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
import elite_preload as preload
from trainer_core import GAME, VERSION, sha


def cell(value):
    return str(value).replace('|', '｜').replace('\r', ' ').replace('\n', ' ').replace('<', '＜').replace('>', '＞')


def report(preview):
    sources = Counter(u['mod'] for group in (preview.units, preview.gear, preview.buffs) for u in group)
    count = sum(u['shanhai'] for u in preview.units)
    lines = [f'# 本机 Mod 预加载包 · v{VERSION} · 游戏 {preload.GAME_VERSION}', '',
             f'**{len(preview.units)} 个兵种，其中 {count} 个来自山海池，另有 {len(preview.gear)} 件装备和 {len(preview.buffs)} 个 Buff。** 共读取 {len(preview.inputs.sources)} 个包，跳过 {len(preview.skipped)} 项。',
             '', '仅供本机当前清单使用。先备份存档，安装器和工坊主包只启用一个。安装时自动检查，换 Mod 后退出游戏并点安装器的「Mod 预加载」或使用工坊工具复查。确认刷新后先备份已有扩展。',
             '', '确认清单完全一致且游戏 data 下没有同名文件时，也可复制本目录中的普通 Mod 包到 data，在启动器勾选它并保留源 Mod。进入 F9 → 精英招募 → 全部阵营，搜索「山海池」或兵种名。先用新档测试。',
             '', '更改 Mod、顺序或游戏版本时先停用或刷新。旧档请保留原 Mod 和对应预加载包。第三方记录只供本地生成和测试，请勿上传。',
             '', f'清单来源为 {cell(preview.inputs.selection.source or "本机自动加载包")}。'
             f'来源数据摘要为 `{preview.inputs.signature}`。', '', '## 读取顺序', '']
    lines.extend(f"{i}. {cell(source['name'])}（收录 {sources[source['name']]} 个）"
                 for i, source in enumerate(preview.inputs.sources, 1))
    if preview.warnings:
        lines += ['', '## 原 Mod 启动风险', '', '跳过副本无法修复原 Mod。请先更新或停用相关来源包，再重新检查。',
                  '', *['- ' + cell(row) for row in preview.warnings]]
    lines += ['', '## 兵种明细', '', '| 来源 | 名称 | 类别 | 山海池 | 基础费用 | 维护费 | 原兵种 ID |',
              '|---|---|---|---|---:|---:|---|']
    for u in sorted(preview.units, key=lambda x: (not x['shanhai'], x['mod'], x['id'])):
        fields = [u['mod'], u['label'] or u['id'], u['category_label'], '是' if u['shanhai'] else '',
                  u['recruitment_cost'], u['upkeep_cost'], u['id']]
        lines.append('| ' + ' | '.join(map(cell, fields)) + ' |')
    for title, items in [('装备', preview.gear), ('特殊 Buff', preview.buffs)]:
        if items:
            lines.extend(['', '## ' + title, ''])
            for item in items:
                lines.append('- ' + ' · '.join(cell(s) for s in (item['mod'], item['label'], item.get('key', item['id']))))
    if preview.notes:
        lines += ['', '## 自动适配与过滤', '', *['- ' + cell(row) for row in preview.notes]]
    if preview.skipped:
        lines += ['', '## 跳过记录', '', *['- ' + cell(row) for row in preview.skipped]]
    return '\n'.join(lines) + '\n'


def export(game, *, ca=None, output=None, modules=preload.Modules()):
    preview = preload.generate(game, ca, modules=modules)
    if not preview.payload:
        raise ValueError('没有可导出的预加载内容，已有导出保持不变')
    base = Path(output or ROOT / 'dist/preload')
    label = f'v{VERSION}-game-{preload.GAME_VERSION}'
    digest = sha(preview.payload)
    base.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=base) as folder:
        stage = Path(folder) / label
        stage.mkdir()
        pack = stage / preload.NAME
        pack.write_bytes(preview.payload)
        info = preload.inspect_pack(pack)
        if (info['signature'] != preload.capture(game, ca, modules=modules).signature or sha(pack.read_bytes()) != digest):
            raise ValueError('清单已变化或导出回读不符，请重新生成')
        (stage / '名单与使用说明.md').write_text(report(preview), encoding='utf-8', newline='\n')
        (stage / 'SHA256SUMS.txt').write_text(f'{digest}  {pack.name}\n', encoding='utf-8')
        for dest in (base / label, base / f'{label}-{digest[:12]}'):
            if not dest.exists():
                stage.rename(dest)
                return dest
            if all((dest / f.name).is_file() and (dest / f.name).read_bytes() == f.read_bytes() for f in stage.iterdir()):
                return dest
        raise FileExistsError('已有同版本目录且内容不同，请先检查导出目录')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', default=GAME)
    parser.add_argument('--elites', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--gear', action='store_true')
    parser.add_argument('--buffs', action='store_true')
    args = parser.parse_args()
    print(export(args.game, modules=preload.Modules(args.elites, args.gear, args.buffs)))
