"""Workshop-only UI localization. The installer and serialized game keys stay unchanged."""
import json
from pathlib import Path
import re

from ancillary_data import _format_effect
from build_ingame import lua
from database import decode
from pack_io import read_pack
from special_buffs import STATS
from strategic_data import chinese_labels

HERE = Path(__file__).resolve().parent


def references(game):
    """Store keys, not additional copies of CA's localized strings."""
    cn = chinese_labels(game)
    stats = {re.sub(r'\[\[.*?\]\]', '', cn['unit_stat_localisations_onscreen_name_' + k]).strip(): k
             for k in sorted(STATS) if cn.get('unit_stat_localisations_onscreen_name_' + k)}
    tables = {'ancillary_to_effects_tables', 'ancillary_set_effect_junctions_tables',
              'effect_bundles_to_effects_junctions_tables', 'banners_tables'}
    db = {k: [] for k in tables}
    for path, raw in sorted(read_pack(Path(game) / 'data/db.pack',
                            lambda n: n.startswith('db\\') and n.split('\\')[1] in tables).items()):
        name = path.split('\\')[1]
        db[name].extend(decode(name, raw)[1])
    banners = {r['banner']: r['effect_bundle'] for r in db['banners_tables']}
    bundles = set(banners.values())
    recipes = {}
    # Identify actual effects by their formatted line, including value and scope.
    # Unlike free-text translation this also supports the player's language mods.
    for tab in ('ancillary_to_effects_tables', 'ancillary_set_effect_junctions_tables',
                'effect_bundles_to_effects_junctions_tables'):
        for row in db[tab]:
            if tab.startswith('effect_bundles_') and row['effect_bundle_key'] not in bundles:
                continue
            line = _format_effect(row, cn)
            if line:
                value = float(row['value'])
                value = int(round(value)) if abs(value-round(value)) < 1e-4 else round(value, 2)
                scope = row['effect_scope']
                recipes.setdefault(line, [row.get('effect') or row['effect_key'], f'{value:g}',
                                          '' if scope == 'character_to_character_own' else scope])
    return stats, recipes


def native_catalog(game, panel):
    from lupa.lua51 import LuaRuntime
    # Only evaluate the generated data declaration, before any UI or game code.
    strategic = LuaRuntime().execute(panel.split('\n', 1)[0] + ';return STRATEGIC')
    stats, recipes = references(game)
    cn = chinese_labels(game)
    lookup = {v: k for k, v in cn.items() if v and k.startswith(
        ('unit_description_short_texts_text_', 'ui_unit_groupings_onscreen_'))}
    names = {}
    for unit in strategic.units.values():
        for text in (unit.unit_type, unit.details.split('\n基础属性', 1)[0]):
            if text in lookup:
                names[text] = lookup[text]
    effects = {}
    for item in strategic.ancillaries.values():
        for line in item.details.splitlines():
            sections = line.partition('件）：')[2].split('；') if line.startswith('套装【') else [line]
            for section in sections:
                if section in recipes:
                    effects[section] = recipes[section]
    return stats, dict(names=names, effects=effects)


def once(script, old, new):
    if script.count(old) != 1:
        raise ValueError('Workshop localization hook changed: ' + old)
    return script.replace(old, new)


def localize(game, panel, battle):
    """Bind translation at presentation boundaries, never on inputs, IDs or saved values."""
    texts = json.loads((HERE / 'translations.json').read_text(encoding='utf8'))
    if not all(len(v) == 2 and all(isinstance(s, str) and s for s in v) for v in texts.values()):
        raise ValueError('Invalid Workshop translations')
    stats, catalog = native_catalog(game, panel)
    runtime = (HERE / 'language.lua').read_text(encoding='utf8')
    def inject(script, data):
        return runtime.replace('-- TRANSLATIONS', 'local translations = ' + lua(texts)).replace(
            '-- GAME_DATA', 'local stats, records = ' + lua(stats) + ', ' + lua(data)) + '\n' + script

    fit = "text = tostring(text == nil and '' or text)"
    panel = once(panel, fit, "text = WL.text(tostring(text == nil and '' or text))")
    panel = once(panel, 'u:SetStateText(tostring(text))\n        return 0',
                 'u:SetStateText(WL.text(tostring(text)))\n        return 0')
    # All campaign tooltip calls end in a literal boolean. Refuse unrecognized calls.
    panel, count = re.subn(r':SetTooltipText\((.*?)(,\s*true\))', r':SetTooltipText(WL.text(\1)\2', panel, flags=re.S)
    if count != panel.count(':SetTooltipText(') or ':SetTooltipText(' in panel.replace(':SetTooltipText(WL.text(', ''):
        raise ValueError('Unsupported tooltip call')
    panel = panel.replace('status_ui:SetStateText(tostring(M.status))', 'status_ui:SetStateText(WL.text(tostring(M.status)))')
    panel = once(panel, '    elite.load_catalog()\n', '    WL.campaign(STRATEGIC)\n    elite.load_catalog()\n')
    panel = once(panel, '    function D.ancillaries()', '    function D.ancillaries()\n        WL.gear(STRATEGIC.ancillaries)')
    panel = once(panel, '    function D.buffs()', '    function D.buffs()\n        WL.buffs(STRATEGIC.buffs)')
    panel = once(panel, '    function V.click(id)', '    function V.click(id)\n        WL.campaign(STRATEGIC)')
    panel = once(panel, "width-4, 26, group,\n                ui.buff_group == group and 'selected' or 'chip')",
                 "width-4, 26, WL.group(i,group),\n                ui.buff_group == group and 'selected' or 'chip'):SetTooltipText(WL.text(group),true)")
    # Preserve case-sensitive tag matching for internal categories.
    a, b = panel.index('local function create_views(ctx)'), panel.index('    function D.ancillaries()')
    panel = panel[:a] + once(panel[a:b], 'local literal_find = string.find_lua or string.find',
                              'local literal_find = WL.find') + panel[b:]
    panel = once(panel, 'literal_find(def.tags, ui.buff_group, 1, true)',
                 '(string.find_lua or string.find)(def.tags, ui.buff_group, 1, true)')
    panel = once(panel, 'name=(data.faction_names or {})[name] or name,',
                 "name=WL.native('factions_screen_name_'..name) or (data.faction_names or {})[name] or name,")
    panel = once(panel, 'race_name=(data.subculture_names or {})[culture] or culture,',
                 "race_name=WL.native('cultures_subcultures_name_'..culture) or (data.subculture_names or {})[culture] or culture,")
    battle = once(battle, fit, "text = WL.text(tostring(text == nil and '' or text))")
    battle = once(battle, 'ui.tips[comp_key(u)] = tip', 'tip = WL.text(tip)\n        ui.tips[comp_key(u)] = tip')
    battle = battle.replace('launcher:SetStateText(text)', 'launcher:SetStateText(WL.text(text))').replace(
        'launcher:SetStateText(LAUNCHER_TEXT)', 'launcher:SetStateText(WL.text(LAUNCHER_TEXT))')
    battle = once(battle, '    function api.ui()\n        if panel or not allowed() then return end',
                  '    function api.ui()\n        if panel or not allowed() then return end\n        WL.battle(BUFF_DATA, QUICK_DATA)')
    def search(script):
        return once(script, "return query == '' or find(lower(def.label", "return query == '' or WL.find(lower(def.label")
    return inject(search(panel), catalog), inject(search(battle), {})
