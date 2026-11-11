"""Scales real-time defender supply growth in siege and minor-settlement battles.

Only the defender's recurring supply trickle sources (base income over time and
capture-point holding income) in siege and unfortified-settlement battles are
scaled; starting supplies, domination, survival and army ability bars stay untouched.
"""
import math
from pathlib import Path

from database import decode, encode
from pack_io import read_pack

FRAGMENT = 'wh3pt_siege_supply'
TABLE = 'battle_secondary_currency_sources_links_tables'
SIEGE_SUPPLY_RATE_RANGE = (0.5, 1000)
DEFAULT_SIEGE_SUPPLY_RATE = 5.0
BATTLE_TYPES = frozenset({'siege', 'unfortified_settlement'})
SOURCE_TYPES = frozenset({
    'base_income_over_time',
    'holding_key_building_a_points',
    'holding_key_building_b_points',
    'holding_major_victory_points',
})
KEY_FIELDS = (
    'currency_type', 'faction', 'faction_group', 'source_type', 'battle_type',
    'excluded_battle_type', 'battle_set_pieces', 'battles',
)


def validate_siege_supply_rate(value):
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = math.nan
    lo, hi = SIEGE_SUPPLY_RATE_RANGE
    if not math.isfinite(num) or not lo <= num <= hi:
        raise ValueError(f'守城补给增长倍速必须在 {lo:g}～{hi:g} 之间')
    return num


def _row_key(row):
    return tuple(row.get(k) for k in KEY_FIELDS)


def _is_siege_supply_trickle(row):
    return (
        row.get('currency_type') == 'supplies_currency'
        and row.get('battle_type') in BATTLE_TYPES
        and row.get('source_type') in SOURCE_TYPES
        and row.get('defender') is True
        and not row.get('attacker')
        and row.get('battle_set_pieces') is None
        and row.get('battles') is None
    )


def _native_rows(game):
    entries = read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\' + TABLE + '\\'))
    versions, rows = set(), []
    for data in entries.values():
        version, part = decode(TABLE, data)
        versions.add(version)
        rows.extend(part)
    if len(versions) != 1:
        raise ValueError('守城补给所需的原生表异常：' + TABLE)
    return versions.pop(), rows


def siege_supply_entries(game, files, multiplier=DEFAULT_SIEGE_SUPPLY_RATE):
    """Table files scaling siege defender supply trickle by `multiplier`."""
    mult = validate_siege_supply_rate(multiplier)
    version, native_list = _native_rows(game)
    targets = {_row_key(r): r for r in native_list if _is_siege_supply_trickle(r)}
    if not targets:
        raise ValueError('未找到原生守城补给增长数据行：' + TABLE)
    prefix = 'db\\' + TABLE + '\\'
    result = {}
    overridden = set()
    for name in [n for n in files if n.startswith(prefix)]:
        ver, rows = decode(TABLE, files[name])
        for row in rows:
            key = _row_key(row)
            if key in targets:
                row['source_unitary_value'] = targets[key]['source_unitary_value'] * mult
                overridden.add(key)
        result[name] = encode(TABLE, ver, rows)
    added = [
        dict(row, source_unitary_value=row['source_unitary_value'] * mult)
        for key, row in targets.items() if key not in overridden
    ]
    if added:
        result[prefix + FRAGMENT] = encode(TABLE, version, added)
    return result
