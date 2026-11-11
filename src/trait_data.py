"""Extract purely negative character traits from the installed game's DB."""
from pathlib import Path

from database import decode
from pack_io import read_pack
from strategic_data import chinese_labels

SOURCE_TABLES = frozenset({
    'character_traits_tables',
    'character_trait_levels_tables',
    'trait_level_effects_tables',
    'effects_tables',
})

_EXCLUDED_SUBSTRINGS = ('dummy', 'lord_trait', 'innate', 'background', '_trait_defeated_')


def negative_traits(game):
    """Return {trait_key: chinese_name} for non-hidden traits whose effects are strictly harmful."""
    tables = {t: [] for t in SOURCE_TABLES}
    for name, data in sorted(read_pack(
        Path(game) / 'data/db.pack',
        lambda n: n.startswith('db\\') and n.split('\\')[1] in SOURCE_TABLES,
    ).items()):
        table = name.split('\\')[1]
        tables[table].extend(decode(table, data)[1])

    labels = chinese_labels(game)
    pos_good = {r['effect']: r['is_positive_value_good'] for r in tables['effects_tables']}
    traits = {r['key']: r for r in tables['character_traits_tables']}
    levels_by_trait = {}
    for row in tables['character_trait_levels_tables']:
        levels_by_trait.setdefault(row['trait'], []).append(row)
    effs_by_level = {}
    for row in tables['trait_level_effects_tables']:
        effs_by_level.setdefault(row['trait_level'], []).append(row)

    bad = {}
    for tkey, trow in sorted(traits.items()):
        if trow['hidden']:
            continue
        low = tkey.lower()
        if any(tok in low for tok in _EXCLUDED_SUBSTRINGS):
            continue
        lvls = sorted(levels_by_trait.get(tkey, []), key=lambda x: x['level'])
        if not lvls:
            continue
        stat_effs = [
            e for lv in lvls
            for e in effs_by_level.get(lv['key'], [])
            if e['value'] != 0 and e['effect'] in pos_good and '_effect_name_epithet_' not in e['effect']
        ]
        if not stat_effs:
            continue
        if all(
            (pos_good[e['effect']] and e['value'] < 0) or (not pos_good[e['effect']] and e['value'] > 0)
            for e in stat_effs
        ):
            name_cn = labels.get('character_trait_levels_onscreen_name_' + lvls[0]['key'], '').strip()
            bad[tkey] = name_cn if (name_cn and name_cn != '.') else tkey
    return {'negative': bad}
