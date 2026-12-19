"""Replay a built Workshop pack against the game's real language tables."""
import argparse
from pathlib import Path
import re
import sys

from lupa.lua51 import LuaRuntime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import GAME
from tests.test_battle import BattleCase
from build_ingame import mock_font_lua
from database import decode
from pack_io import read_pack
from strategic_data import read_labels

PANEL = r'script\campaign\mod\wh3pt_panel.lua'
BATTLE = r'script\battle\mod\wh3pt_battle.lua'
EXPECTED = {
    'cn': ('战斗', '军队技能刷新', '补满弹药', '无限魔法之风：关'),
    'zh': ('戰鬥', '軍隊技能刷新', '補滿彈藥', '無限魔法之風：關'),
    'en': ('Battle', 'Army Ability Refresh', 'Refill ammo', 'Max magic: Off'),
}


def campaign(files, labels, mode='normal', scale=1):
    vm = LuaRuntime(unpack_returned_tuples=True)
    vm.execute((ROOT/'tests/runtime_mock.lua').read_text(encoding='utf8'))
    vm.execute(mock_font_lua())
    g = vm.globals()
    g.text_scale = scale
    g.screen_width, g.screen_height = int(1920*scale), int(1080*scale)
    vm.execute("""common={get_context_value=function(kind,key,prop)
        if kind=='CcoMainUnitRecord' and prop=='IsOwned' then return true end end}""")
    g.known_bundle_keys = vm.table_from({r['key']: True for n, data in files.items()
        if n.startswith('db\\effect_bundles_tables\\') for r in decode('effect_bundles_tables', data)[1]})
    if mode == 'normal':
        g.common.get_localised_string = labels.get
    if mode == 'fallback':
        vm.execute("common.get_localised_string=function(k) error('unavailable') end")
        g.effect = vm.table(get_localised_string=labels.get)
    api = vm.execute(files[PANEL].decode())
    g.first_tick()
    if mode == 'late':
        g.common.get_localised_string = labels.get
    api.click('open')
    return vm, api


def replay(files, labels, lang, mode='normal', scale=1):
    tab, name, ammo, magic = EXPECTED.get(lang, EXPECTED['en'])
    vm, api = campaign(files, labels, mode, scale)
    g = vm.globals()
    w = g.widgets
    assert w['wh3pt_tab_战斗'].text == tab, (lang, w['wh3pt_tab_战斗'].text)
    for page in ('总览', '阵营专属', '内政', '军队', '精英', '神器', '特殊Buff', '战斗'):
        api.click('tab_' + page)
        if page == '精英':
            api.click('strategy_filter')
        if page == '神器':
            api.click('anc_faction')
        if lang == 'en':
            for key, widget in w.items():
                if not widget.dead and widget.visible and key.startswith('wh3pt_'):
                    for field in (widget.text, widget.tooltip):
                        assert not re.search('[一-鿿]', field or ''), (page, key, field)
    assert not list(g.logs.values()), list(g.logs.values())[:3]
    if mode == 'normal' and labels:
        unit, item = api.strategic.units[1], api.strategic.ancillaries[1]
        for d, key in ((unit, unit.loc), (item, 'ancillaries_onscreen_name_' + item.id)):
            if labels.get(key) and '{{' not in labels[key]:
                assert d.label.startswith(labels[key].strip()), (lang, key, d.label)
    assert w.wh3pt_name_army_refresh.text == name
    api.click('search_open')
    w.wh3pt_search.text = name.lower()
    api.click('search_go')
    assert w.wh3pt_search.text == name.lower()
    assert not w.wh3pt_name_army_refresh.dead and w.wh3pt_name_army_refresh.text == name
    api.click('toggle_army_refresh')
    definition = next(d for d in api.catalog.values() if d.id == 'army_refresh')
    assert api.read(definition) == (True, 1)
    vm.execute("core:trigger_event('BattleBeingFought',{is_autoresolved=function() return false end})")
    assert g.svr.wh3pt_quick_enabled and g.bundles.wh3pt_army_refresh
    vm.execute("core:trigger_event('BattleCompleted',{})")
    assert not g.svr.wh3pt_quick_enabled and not g.bundles.wh3pt_army_refresh
    assert not list(g.stale_ui_calls.values())
    case = BattleCase()
    case.setUp()
    h = case.lua.globals()
    h.common = case.lua.table(get_localised_string=labels.get)
    battle = case.lua.execute(files[BATTLE].decode()).new(h.bm)
    battle.start()
    battle.ui()
    assert h.widgets.wh3pt_battle_ammo.text == ammo
    assert h.widgets.wh3pt_battle_magic.text == magic, h.widgets.wh3pt_battle_magic.text
    case.lua.execute("core:trigger_event('ComponentLClickUp',{string='wh3pt_battle_magic'})")
    assert battle.magic_state()[0]
    assert h.widgets.wh3pt_battle_magic.text != magic
    case.tearDown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('pack', type=Path)
    parser.add_argument('--game', type=Path, default=Path(GAME))
    args = parser.parse_args()
    files = read_pack(args.pack)
    verified = []
    for loc in sorted((args.game/'data').glob('local_*.pack')):
        lang = loc.stem[6:]
        labels = read_labels(read_pack(loc, lambda n: n.endswith('.loc')).values())
        replay(files, labels, lang)
        if lang in EXPECTED:
            replay(files, labels, lang, scale=1.5)
            replay(files, labels, lang, scale=2)
        if lang == 'zh':
            replay(files, labels, lang, mode='late')
            replay(files, labels, lang, mode='fallback')
        verified.append(lang)
        print(lang, 'OK', flush=True)
    assert set(EXPECTED).issubset(verified)
    print('Languages verified:', len(verified))
