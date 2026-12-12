"""What the battle commander knows about units and abilities.

Read from the installed game at build time, so a patch or DLC brings its own units
along. The classification is CA's: ai_usage_group for units, ai_usage for abilities.
"""
from pathlib import Path
import re

from database import decode
from pack_io import read_pack

SOURCE_TABLES = frozenset({
    'main_units_tables', 'land_units_tables', 'melee_weapons_tables', 'unit_abilities_tables',
    'battlefield_engines_tables', 'missile_weapons_tables', 'projectiles_tables', 'projectiles_explosions_tables',
    'unit_special_abilities_tables', 'battle_vortexs_tables', 'special_ability_to_invalid_usage_flags_tables',
})

# Role flags, one bit each; battle's general.lua spells out the same names.
FLAGS = {'ranged': 1, 'hybrid': 2, 'mage': 4, 'flanker': 8, 'shock': 16, 'anti_large': 32,
         'high': 64, 'arty': 128, 'large': 256, 'shield': 512, 'harasser': 1024, 'stalker': 2048,
         'melee': 4096, 'direct': 8192, 'brace': 16384, 'fly': 32768}
_ROLE_TOKENS = {'ranged': 'ranged', 'hybrid': 'hybrid', 'mage': 'mage', 'flanker': 'flanker',
                'flankers': 'flanker', 'shock': 'shock', 'highvalue': 'high', 'arty': 'arty',
                'harasser': 'harasser', 'stalkers': 'stalker', 'melee': 'melee', 'direct': 'direct',
                'flying': 'fly'}
_ROLE_PHRASES = {'anti_large': 'anti_large'}

# Abilities a commander has no business firing: they move or remove the caster, or
# exist only for scripted and purchased situations.
_SKIPPED_SOURCES = {'army', 'upgrades', 'replenishments', 'cataclysm', 'quest'}
_SKIPPED_BEHAVIOURS = {'teleport_move', 'changeling_transformation', 'captures_unit',
                       'dig_yourself_out', 'go_underground', 'terrify_target'}

# What an ability is for, by CA's ai_usage. Order matters: first match wins.
_USES = (
    ('heal', r'^(healing|augment_melee_healing)'),
    ('ammo', r'^ammo_replenish'),
    ('rally', r'^augment_morale'),
    ('shooters', r'^augment_ranged'),
    ('cover', r'^augment_defense_ranged'),
    ('self', r'^(augment_melee_self|augment_charge_self|augment_self_area|augment_support_self)'),
    ('bless', r'^(augment_melee|augment_defense_melee|augment_charge)'),
    ('panic', r'^(threatened|being_charged)'),
    ('hex_shooters', r'^hex_ranged(_area)?$'),
    ('hex', r'^hex_(melee|armour|morale|speed|flying)'),
    ('burst', r'^aoe_centred_on_self'),
    ('snipe', r'^(projectile_homing_single|projectile_single|projectile_large|direct_damage_single_entity$)'),
    ('nuke', r'^(vortex|aoe|projectile_explosive|direct_damage)'),
    ('always', r'^always_use_only_land'),
)
# Used when ai_usage says nothing useful.
_TYPE_USES = {
    'wh_type_summon_unit': 'summon', 'wh_type_augment': 'bless', 'wh_type_area_of_augments': 'bless',
    'wh_type_hex': 'hex', 'wh_type_area_of_hexes': 'hex', 'wh_type_regeneration': 'heal',
    'wh_type_area_of_regeneration': 'heal', 'wh_type_ward_save': 'bless',
    'wh_type_area_of_ward_save': 'bless',
}
USES = ('heal', 'ammo', 'rally', 'shooters', 'cover', 'self', 'bless', 'panic', 'hex_shooters', 'hex',
        'burst', 'snipe', 'nuke', 'always', 'summon')

TARGET_SELF, TARGET_FRIEND, TARGET_ENEMY, TARGET_GROUND = 1, 2, 4, 8
# Metres around the aim point that have to be clear of our own men. A moving vortex is
# only followed so far: past that a spell on anything near the front would never fire.
_SAFETY, _MAX_TRAVEL, _BOMBARDMENT_DANGER, _DEFAULT_DANGER = 14, 60, 50, 32


def _rows(game, table):
    entries = read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\' + table + '\\'))
    return [row for data in entries.values() for row in decode(table, data)[1]]


def _suffix(key):
    """armour and shield keys end in their value: wh2_main_plate_90, wh_missile_block_35_wood."""
    numbers = re.findall(r'\d+', key or '')
    return int(numbers[-1]) if numbers else 0


# Size comes from ground_stat_effect_group; some groups (ethereal, elves_wef) do not say,
# and then the category decides.
_LARGE_CATEGORIES = frozenset({'cavalry', 'war_beast', 'war_machine'})


def _is_large(ground, category):
    tokens = (ground or '').split('_')
    if 'large' in tokens:
        return True
    if 'small' in tokens:
        return False
    return category in _LARGE_CATEGORIES


def role_flags(group, ground, shield, category='artillery', brace=False):
    flags = 0
    tokens = (group or '').split('_')
    for token in tokens:
        name = _ROLE_TOKENS.get(token)
        if name:
            flags |= FLAGS[name]
    for phrase, name in _ROLE_PHRASES.items():
        if phrase in (group or ''):
            flags |= FLAGS[name]
    # Vehicles carrying a gun are in CA's "arty" group too, but they drive.
    if category != 'artillery':
        flags &= ~FLAGS['arty']
    if _is_large(ground, category):
        flags |= FLAGS['large']
    if shield and shield != 'none':
        flags |= FLAGS['shield']
    if brace:
        flags |= FLAGS['brace']
    return flags


def flag_names(bits):
    return {name for name, bit in FLAGS.items() if bits & bit}


def tactical_role(bits, *, single=False, has_ammo=False, starting_ammo=None, reach=None):
    """Mirror general_tactics.role_of from table flags + entity count + ammo.

    Attribute-driven for every land unit: no unit-key special cases. Lone large
    monsters (dragons, brood horrors, black coaches) fight as heroes, not as
    cavalry packs, even when CA tags them flanker.
    """
    names = flag_names(bits)
    if 'arty' in names:
        return 'arty'
    sustained = ('hybrid' in names and (starting_ammo is None or starting_ammo >= 4)
                 and (reach is None or reach >= 50))
    if has_ammo and ('ranged' in names or 'melee' not in names or sustained):
        return 'shooter'
    if 'mage' in names:
        return 'caster'
    if single and ('high' in names or 'large' in names):
        return 'hero'
    if 'flanker' in names:
        return 'cavalry'
    return 'line'


def missile_links(game):
    """Resolve the primary shot for infantry, mounts and crewed artillery."""
    engines = {r['key']: r for r in _rows(game, 'battlefield_engines_tables')}
    weapons = {r['key']: r for r in _rows(game, 'missile_weapons_tables')}
    shots = {r['key']: r for r in _rows(game, 'projectiles_tables')}

    def lookup(unit):
        engine = engines.get(unit['engine'], {})
        weapon = weapons.get(unit['primary_missile_weapon']) or weapons.get(engine.get('missile_weapon'), {})
        shot = shots.get(weapon.get('default_projectile'), {})
        return engine, weapon, shot
    return lookup


def ranged_rate(shot, blast):
    """Per firing model, before reload modifiers, accuracy, shields or armour.

    Count one contact per explosion. The commander uses this as relative pressure,
    not a prediction of casualties in a formation.
    """
    direct = shot.get('damage', 0) + shot.get('ap_damage', 0)
    burst = blast.get('detonation_damage', 0) + blast.get('detonation_damage_ap', 0)
    volley = max(1, shot.get('projectile_number', 1)) * max(1, shot.get('shots_per_volley', 1))
    reload_time = shot.get('base_reload_time') or 0
    return round((direct + burst) * volley / reload_time, 2) if reload_time > 0 else 0


def unit_profiles(game):
    """land unit / main unit key -> [flags, value, armour, bonus v large, bonus v infantry, missile block%,
    attack, defence, charge, hit points per man, damage, armour piercing damage, seconds per blow,
    men hit per blow, morale, ranged AP percent, ranged bonuses vs large and infantry,
    base ranged damage per second, number of engines, nominal range, base reload time].
    Ranged fields are optional."""
    try:
        missile = missile_links(game)
    except (KeyError, ValueError, OSError):
        # Retain the base roster if a patch changes an auxiliary table.
        missile = None
    try:
        blasts = {r['key']: r for r in _rows(game, 'projectiles_explosions_tables')}
    except (KeyError, ValueError, OSError):
        blasts = {}
    weapons = {r['key']: r for r in _rows(game, 'melee_weapons_tables')}
    main_rows = _rows(game, 'main_units_tables')
    worth = {}
    native_price = {}
    for row in main_rows:
        cost = row['multiplayer_cost'] or row['recruitment_cost'] or int((row['melee_cp'] or 0) + (row['missile_cp'] or 0))
        worth[row['land_unit']] = max(worth.get(row['land_unit'], 0), cost)
        # Variants sharing one land template may have a different price.
        # The canonical card keeps its own cost when the main key is known.
        if row['unit'] == row['land_unit'] and row['multiplayer_cost'] > 0:
            native_price[row['unit']] = row['multiplayer_cost']
    worth.update(native_price)
    result = {}
    for row in _rows(game, 'land_units_tables'):
        weapon = weapons.get(row['primary_melee_weapon']) or {}
        result[row['key']] = [
            role_flags(row['ai_usage_group'], row['ground_stat_effect_group'], row['shield'], row['category'],
                       row['can_brace']),
            worth.get(row['key'], 0), _suffix(row['armour']),
            weapon.get('bonus_v_large') or 0, weapon.get('bonus_v_infantry') or 0,
            _suffix(row['shield']) if row['shield'] != 'none' else 0,
            row['melee_attack'], row['melee_defence'], row['charge_bonus'], row['bonus_hit_points'],
            weapon.get('damage') or 0, weapon.get('ap_damage') or 0,
            round(weapon.get('melee_attack_interval') or 0, 1), weapon.get('splash_attack_max_attacks') or 1,
            row['morale'],
        ]
        if missile and row['primary_ammo']:
            _, weapon, shot = missile(row)
            total = shot.get('damage', 0) + shot.get('ap_damage', 0)
            if total > 0 and not weapon.get('precursor'):
                result[row['key']].extend([round(100 * shot['ap_damage'] / total),
                                           shot['bonus_v_large'], shot['bonus_v_infantry'],
                                           ranged_rate(shot, blasts.get(shot.get('explosion_type'), {})),
                                           max(0, row.get('num_engines') or 0),
                                           max(0, shot.get('effective_range') or 0),
                                           round(max(0, shot.get('base_reload_time') or 0), 2)])
    # Battle unit:type() returns main_units.unit; alias the 177 records whose key differs from land_unit.
    for row in main_rows:
        if row['unit'] not in result and row['land_unit'] in result:
            base = list(result[row['land_unit']])
            cost = row['multiplayer_cost'] or row['recruitment_cost'] or int((row['melee_cp'] or 0) + (row['missile_cp'] or 0))
            if cost:
                base[1] = cost
            result[row['unit']] = base
    return result


def ability_use(row, kind):
    usage = row['ai_usage'] or ''
    if kind == 'wh_type_summon_unit' or row['spawned_unit']:
        return 'summon'
    for use, pattern in _USES:
        if re.match(pattern, usage):
            return use
    return _TYPE_USES.get(kind)


def quest_summon(row, use):
    """Quest battle bosses summon ordinary units their quest battle sets up for them. Cast in
    a campaign battle, Master of Souls crashed the game (2026-11-03), so none is cast."""
    return use == 'summon' and ((row['ai_usage'] or '').startswith('qb_') or '_quest_' in row['key'])


def blast_size(row, vortices):
    """(radius of the effect, how far from the aim point it endangers our own men)."""
    vortex = vortices.get(row['vortex'])
    if vortex:
        radius = max(vortex['goal_radius'], vortex['start_radius'])
        if not vortex['affects_allies']:
            return radius, 0
        travel = (vortex['movement_speed'] or 0) * (vortex['duration'] or 0)
        return radius, radius + min(travel, _MAX_TRAVEL) + _SAFETY
    return row['effect_range'], _BOMBARDMENT_DANGER if row['bombardment'] else _DEFAULT_DANGER


_INVALID_FLAGS = {'grounded': 1, 'flying_currently': 2, 'engaged_in_melee': 4}


def ability_catalog(game):
    """Ability profiles. Slot 12, when present, gives a spell's allowed ground targets by allegiance."""
    kinds = {r['key']: r for r in _rows(game, 'unit_abilities_tables')}
    vortices = {r['vortex_key']: r for r in _rows(game, 'battle_vortexs_tables')}
    invalid_by_ability = {}
    try:
        for row in _rows(game, 'special_ability_to_invalid_usage_flags_tables'):
            bit = _INVALID_FLAGS.get(row['invalid_usage_flag'], 0)
            if bit:
                invalid_by_ability[row['special_ability']] = invalid_by_ability.get(row['special_ability'], 0) | bit
    except Exception:
        pass
    result = {}
    for row in _rows(game, 'unit_special_abilities_tables'):
        info = kinds.get(row['key'])
        if row['passive'] or not info or info['source_type'] in _SKIPPED_SOURCES:
            continue
        if row['spawn_is_transformation'] or row['behaviour'] in _SKIPPED_BEHAVIOURS:
            continue
        # Breath from the caster's own front would go through the line in front of it.
        vortex = vortices.get(row['vortex'])
        if vortex and vortex['launch_source'] == 'activator_front' and vortex['affects_allies']:
            continue
        use = ability_use(row, info['type'])
        if not use or quest_summon(row, use):
            continue
        mask = (TARGET_SELF if row['target_self'] else 0) | (TARGET_FRIEND if row['target_friends'] else 0) \
            | (TARGET_ENEMY if row['target_enemies'] else 0) \
            | (TARGET_GROUND if row['target_ground'] or row['target_ground_under_allies'] or row['target_ground_under_enemies'] else 0)
        area, danger = blast_size(row, vortices)
        entry = [
            USES.index(use) + 1, mask, max(0, round(row['target_intercept_range'])), max(0, round(area)),
            round(row['mana_cost']), max(0, round(row['recharge_time'])), row['num_uses'],
            round(row['wind_up_time'], 1), max(0, round(row['active_time'])), round(danger),
        ]
        inv = invalid_by_ability.get(row['key'], 0)
        spell = info['source_type'] in ('spell', 'bound')
        if inv or spell:
            entry.append(inv)
        if spell:
            ground_mask = 0
            if row['target_ground'] or row['target_ground_under_allies']:
                ground_mask |= TARGET_FRIEND
            if row['target_ground'] or row['target_ground_under_enemies']:
                ground_mask |= TARGET_ENEMY
            entry.append(ground_mask)
        result[row['key']] = entry
    return result


def general_data(game):
    return {'flags': FLAGS, 'uses': list(USES), 'units': unit_profiles(game), 'abilities': ability_catalog(game)}
