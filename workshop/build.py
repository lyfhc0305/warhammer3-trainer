"""Offline-only WH3 Workshop build. Never install or publish."""
import argparse
import json
import os
import subprocess
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
import build_ingame as b
from database import decode, encode
from pack_sources import source_files
from shop_addon import decode_loc, encode_loc
from town_tiers_addon import town_tier_entries
from lupa.lua51 import LuaRuntime
from cover import cover
from localization import localize

PANEL = r'script\campaign\mod\wh3pt_panel.lua'
BATTLE = r'script\battle\mod\wh3pt_battle.lua'
TITLES = dict(core='内置修改器', towns='小城五级', slots='城镇扩容', agents='削弱 AI 事务官')
# A core-only revision must not invalidate existing town/slot markers.
CORE_VERSION = '2.47.4-r2' if b.VERSION == '2.47.4' else b.VERSION
TOKEN = 'wh3pt_ws_' + b.VERSION.replace('.', '_')
PROBE = """
    local function active(id)
        local key = 'wh3pt_ws_' .. id
        local ok, result = pcall(function() return common.get_localised_string(key) end)
        if not ok or not result or result == '' or result == key then
            ok, result = pcall(function() return effect.get_localised_string(key) end)
        end
        return ok and result == '%s'
    end
""" % TOKEN
CAMPAIGN = 'do\n' + PROBE + """
    if not active('slots') then STRATEGIC.slot_locks = nil end
    if STRATEGIC.slot_locks or active('towns') then
        STRATEGIC.town_tiers.installed = true
    else
        STRATEGIC.town_tiers = {installed=false, locks={}, routes={}, skipped={}}
    end
end
"""


def replace_once(s, old, new):
    if s.count(old) != 1:
        raise ValueError('Workshop source changed: ' + old)
    return s.replace(old, new)


def adapt(core, game):
    panel = replace_once(core[PANEL].decode(), 'STRATEGIC.town_tiers.installed = true\n', CAMPAIGN)
    for old, new in [
        ('安装器勾选并安装「小城升至五级」', '模组管理器启用小城五级或城镇扩容'),
        ('安装器模块', '工坊附加包'),
        ('请运行安装器重新适配', '请等待工坊版适配后再启用'),
        ('请查看安装器日志，更新后重新适配。', '请检查工坊版本是否适配当前游戏。'),
    ]:
        panel = panel.replace(old, new)
    panel, battle = localize(game, panel, core[BATTLE].decode())
    core[PANEL], core[BATTLE] = panel.encode(), battle.encode()


def army_fragments(core):
    """Keep the retired mod's virtual paths so stale copies overlay the same files."""
    fragments = {name: core.pop(name) for name in list(core)
                 if name.split('\\')[-1].removesuffix('.loc') in ('wh3pt_army', 'wh3pt_quick')}
    table = 'effect_bundles_tables'
    path = 'db\\' + table + '\\wh3pt_runtime'
    version, rows = decode(table, core[path])
    army = [r for r in rows if r['key'] == 'wh3pt_army_refresh']
    if len(army) != 1:
        raise ValueError('Missing army bundle')
    core[path] = encode(table, version, [r for r in rows if r not in army])
    target = 'db\\' + table + '\\wh3pt_army'
    if target in fragments:
        raise ValueError(target)
    fragments[target] = encode(table, version, army)
    for merged in b.merge_generated_tables(fragments):
        fragments[merged + '_army'] = fragments.pop(merged)
    return fragments


def split(game, temp):
    options = dict(town_tiers=True, slots=True, capital_slots=12, minor_slots=6,
                   agent_ai=True, agent_ai_value=100)
    payload, report = b.build_ingame(game, options, workshop=temp)
    if set(report['addons']) != {'agent_ai', 'town_tiers', 'slots'}:
        raise ValueError(report['addons'])
    files = source_files(b._unpack(payload), report)
    for name in (b.MANIFEST, b.MARKER_FILE, 'wh3pt_mode.txt'):
        del files[name]
    packs = {key: {} for key in TITLES}
    packs['towns'], _ = town_tier_entries(game)
    owners = dict(wh3pt_town_tiers='slots', wh3pt_slots='slots', wh3pt_agent_ai='agents',
                  **{'startpos.esf': 'slots'})
    for name, data in files.items():
        leaf = name.split('\\')[-1].lstrip('!').removesuffix('.loc')
        packs[owners.get(leaf, 'core')][name] = data
    core = packs['core']
    embedded = army_fragments(core)
    adapt(core, game)
    for key, content in packs.items():
        if not content:
            raise ValueError(key)
        if key in ('towns', 'slots'):
            content[f'text\\db\\wh3pt_ws_{key}.loc'] = encode_loc([('wh3pt_ws_' + key, TOKEN, False)])
        for merged in b.merge_generated_tables(content):
            content[merged + '_' + key] = content.pop(merged)
        if key == 'core':
            if content.keys() & embedded.keys():
                raise ValueError('Duplicate embedded army paths')
            content.update(embedded)
        b.check_startup_tables(content)
    return packs, report['warnings']


def verify(packs):
    if set(packs) != {'core', 'towns', 'slots', 'agents'}:
        raise ValueError('Unexpected Workshop package set')
    lua = LuaRuntime()
    panel, battle = (packs['core'][name].decode() for name in (PANEL, BATTLE))
    if ("'battle_cooldown', 'army_refresh'" not in panel or
            any(k in panel + battle for k in ("active('army')", 'ws_army'))):
        raise ValueError('Army refresh must be available without an add-on')
    core = packs['core']
    for path in (r'text\db\wh3pt_army.loc', r'text\db\wh3pt_quick.loc',
                 r'db\army_special_abilities_tables\wh3pt_merged_army',
                 r'db\effect_bundles_tables\wh3pt_army'):
        if not core.get(path):
            raise ValueError('Missing core data: ' + path)
    lua.compile(panel)
    lua.compile(battle)
    init = lua.compile(panel.split('local UI_FONTS = ', 1)[0] + """
        local army = false
        for _, d in ipairs(CATALOG) do if d.id == 'army_refresh' then army = true end end
        return STRATEGIC.town_tiers.installed, STRATEGIC.slot_locks ~= nil, army
    """)
    quick = next(line for line in battle.splitlines(True) if line.startswith('local QUICK_DATA = '))
    combat = lua.compile(battle[:battle.index(quick) + len(quick)] +
                         'return #QUICK_DATA.casts > 0 and #QUICK_DATA.passives > 0')
    for settlement, agents in product((None, 'towns', 'slots'), (False, True)):
        paths, loc = set(), {}
        for key in filter(None, ['core', settlement, agents and 'agents']):
            for name, data in packs[key].items():
                if name.lower() in paths:
                    raise ValueError(name)
                paths.add(name.lower())
                if name.startswith('text\\db\\wh3pt_ws_'):
                    loc.update((k, v) for k, v, _ in decode_loc(data))
        if any(n.endswith('startpos.esf') for n in paths) != (settlement == 'slots'):
            raise ValueError('Campaign map mismatch')
        lua.globals().common = lua.table(get_localised_string=loc.get)
        if init() != (bool(settlement), settlement == 'slots', True) or not combat():
            raise ValueError((settlement, agents))
    lua.globals().common = None
    if init() != (False, False, True) or not combat():
        raise ValueError('Missing marker fallback')


def preload_tool(stage, label):
    """Ship only the generator. The local user's third-party DB never enters this ZIP."""
    src = ROOT / 'src'
    name = f'WH3PT-Elite-Preload-{label}'
    dest = stage / 'tools'
    with TemporaryDirectory(dir=stage.parent) as work:
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
                        '--log-level', 'WARN', '--name', name, '--distpath', str(dest),
                        '--specpath', work, '--workpath', str(Path(work) / 'work'),
                        '--exclude-module', 'lupa', '--exclude-module', 'PIL', '--exclude-module', 'numpy',
                        '--hidden-import', 'compression.zstd',
                        '--add-data', f'{src / "schema.json"}{os.pathsep}.',
                        '--add-data', f'{src / "SCHEMA-LICENSE.txt"}{os.pathsep}.',
                        str(src / 'preload_ui.py')], check=True, cwd=ROOT)
    tool = dest / (name + '.exe')
    return dict(file=tool.relative_to(stage).as_posix(), sha256=b.sha(tool.read_bytes()))


def build(game):
    version = b.game_version(game)
    if version != '9.0.6':
        raise ValueError(f'Expected 9.0.6, found {version}')
    label = f'v{CORE_VERSION}-game-{version}'
    dest = ROOT / 'dist' / 'workshop' / label
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        packs, warnings = split(game, stage)
        metadata = dict(version=CORE_VERSION, game=version, warnings=warnings, packs={})
        for key, content in packs.items():
            folder = stage / key
            folder.mkdir()
            path = folder / f'wh3pt_ws_{key}.pack'
            data = b.write_pack(content, pack_type=3, compress=True)
            path.write_bytes(data)
            if data[:8] != b'PFH5\x03\0\0\0' or b.read_pack(path) != content:
                raise ValueError(path)
            cover(path.with_suffix('.png'), key, TITLES[key], CORE_VERSION if key == 'core' else b.VERSION)
            metadata['packs'][key] = dict(title=TITLES[key], bytes=len(data), sha256=b.sha(data),
                                          files=sorted(content))
        verify(packs)
        metadata['elite_tool'] = preload_tool(stage, f'v{b.VERSION}-game-{version}')
        (stage / 'README.md').write_bytes((HERE / 'README.md').read_bytes())
        (stage / 'manifest.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf8')
        archive = stage / f'WH3PT-Workshop-{label}.zip'
        entries = sorted(p for p in stage.rglob('*') if p.is_file())
        with ZipFile(archive, 'w', allowZip64=True) as z:
            for path in entries:
                z.write(path, path.relative_to(stage))
        with ZipFile(archive) as z:
            if z.testzip() is not None:
                raise ValueError('ZIP verification failed')
        for path in entries + [archive]:
            target = dest / path.relative_to(stage)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
        print(dest, warnings, '6 combinations OK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--game', type=Path)
    args = parser.parse_args()
    build(args.game or Path(json.loads((ROOT / 'dist/settings.json').read_text(encoding='utf-8-sig'))['game']))
