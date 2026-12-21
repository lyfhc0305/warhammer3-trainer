"""Campaign characters. A skill tree supplies the agent type, even for hidden heroes."""
from collections import defaultdict
from pathlib import Path

from database import SCHEMA, decode
from mod_text import ModText
from pack_io import read_pack
from strategic_data import chinese_labels

SUBTYPES = 'agent_subtypes_tables'
TREES = 'character_skill_node_sets_tables'
UNITS = 'main_units_tables'
SOURCE_TABLES = {SUBTYPES, TREES, UNITS}


def _layouts():
    """Bounded Mod reader instructions, shared with the game's PFH5 indexer."""
    plans = {}
    kinds = dict(Boolean='b', I32='i', F32='f', I64='q', StringU8='s', OptionalStringU8='o')
    for table, keep in (
        (SUBTYPES, {'key', 'auto_generate', 'associated_unit_override', 'recruitable',
                    'can_gain_xp', 'cap', 'recruitment_category'}),
        (TREES, {'agent_key', 'agent_subtype_key'}),
        (UNITS, {'unit', 'caste'}),
    ):
        plans[table] = {}
        for version, fields in SCHEMA[table].items():
            if not keep.issubset({f['name'] for f in fields}):
                continue
            plans[table][int(version)] = [
                [kinds[f['type']], f['name'] if f['name'] in keep else ''] for f in fields]
    return plans


def character_catalog(game):
    blobs = read_pack(Path(game) / 'data/db.pack',
                      lambda n: n.startswith('db\\') and n.split('\\')[1] in SOURCE_TABLES)

    def rows(table):
        return [r for n, blob in blobs.items() if n.split('\\')[1] == table
                for r in decode(table, blob)[1]]

    types = defaultdict(set)
    for tree in rows(TREES):
        types[tree['agent_subtype_key']].add(tree['agent_key'])
    units = {r['unit']: r for r in rows('main_units_tables')}
    labels = ModText(chinese_labels(game), {})
    stock, known = [], {}
    for r in rows(SUBTYPES):
        key, unit = r['key'], r['associated_unit_override']
        known[key] = True
        if (not r['recruitable'] or not r['can_gain_xp'] or len(types[key]) != 1
                or unit not in units or key.startswith(('wh3_main_pro_', 'wh3_survival_', 'wh3_demo_'))
                or '_black_ark' in key or '_qb_' in unit):
            continue
        agent = next(iter(types[key]))
        if units[unit]['caste'] != ('lord' if agent == 'general' else 'hero'):
            continue
        land = units[unit]['land_unit']
        stock.append(dict(id=key, unit=unit, agent=agent,
                          label=labels.get('land_units_onscreen_name_' + land) or key,
                          special=not r['auto_generate'] or r['cap'] == 1
                          or r['recruitment_category'] == 'legendary_lords'))
    if not stock:
        raise ValueError('未找到可用的领主和英雄，请检查游戏数据表')
    castes = {u: r['caste'] for u, r in units.items() if r['caste'] in ('lord', 'hero')}
    return dict(stock=stock, known=known, castes=castes, layouts=_layouts())
