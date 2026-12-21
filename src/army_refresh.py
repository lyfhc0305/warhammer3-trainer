"""Native pre-battle modifiers and a separate, dormant battle-only roster."""
from collections import defaultdict
from pathlib import Path
import re

from database import decode, encode
from mod_text import ModText
from pack_io import read_pack
from shop_addon import encode_loc
from strategic_data import chinese_labels
from trainer_core import allocate_ability_id

ARMY = 'army_special_abilities_tables'
FACTIONS = 'army_special_abilities_for_faction_junctions_tables'
COST = 'battle_currency_army_special_abilities_cost_values_tables'
SCALE = 'battle_currency_modifiers_to_army_special_abilities_tables'
BONUS = 'effect_bonus_value_military_force_ability_junctions_tables'
EFFECT = 'effects_tables'
UNIT = 'unit_abilities_tables'
SPECIAL = 'unit_special_abilities_tables'
LINKS = {
    'special_ability_to_special_ability_phase_junctions_tables': 'special_ability',
    'special_ability_to_invalid_target_flags_tables': 'special_ability',
    'unit_abilities_to_additional_ui_effects_juncs_tables': 'ability',
    SCALE: 'item_type',
}
BAR_TABLES = {ARMY, FACTIONS, COST, BONUS, EFFECT, UNIT, SPECIAL, *LINKS}
ROC = 'reign_of_chaos_tables'
FLAGS = 'special_ability_to_auto_deactivate_flags_tables'
GRANT = 'effect_bonus_value_unit_ability_junctions_tables'
SOURCE_TABLES = BAR_TABLES | {ROC, FLAGS, GRANT}
CD, USES, QUICK_ENABLE = 'wh3pt_army_recharge', 'wh3pt_army_uses', 'wh3pt_quick_enable'
REPEAT_ENABLE = 'wh3pt_repeat_enable'
SCOPE = 'faction_to_force_own'


def hidden_unit(unit, key):
    return dict(unit, key=key, requires_effect_enabling=True,
                superseded_abilities_set=None, is_hidden_in_ui=True)


def scripted_special(source, key, uid, *, passive=False, behaviour=None):
    row = dict(source, key=key, unique_id=uid,
               initial_recharge=86400.0 if passive else 0.0, num_uses=1 if passive else -1,
               recharge_time=-1.0 if passive else 0.0, behaviour=behaviour,
               additional_melee_cp=0, additional_missile_cp=0,
               ability_available_ui_event=None, can_be_copied_to_transformation_unit=False)
    if not passive:
        row.update(ai_usage=None, ai_usage_template_group=None, shared_recharge_time=-1)
    if row['target_friends'] and not row['target_enemies']:
        row['only_affect_owned_units'] = True
    return row


def target_kind(row):
    return ('ground' if row['target_ground'] else 'enemy' if row['target_enemies']
            else 'friend' if row['target_friends'] else 'own')


# Only fixed native three-tier bars. Never turn random rolls, lord upgrades,
# scripted summons or an empty roster into grants of new skills.
BARS = {
    'nur': ('curse_of_the_slug', 'fecundity', 'rot_glorious_rot'),
    'kho': ('horn_of_khorne', 'relentless_rage', 'blade_of_khorne'),
    'tze': ('arcane_surge', 'bolt_of_change', 'storm_of_fire'),
    'sla': ('sweet_sorrow', 'narcissism', 'fascination'),
    'ogr': ('dismember', 'massacre', 'butcher'),
}


def army_refresh(game, occupied):
    tables, versions, out = defaultdict(list), {}, defaultdict(list)
    for path, blob in read_pack(Path(game) / 'data/db.pack',
                                lambda n: n.startswith('db\\') and n.split('\\')[1] in SOURCE_TABLES).items():
        tab = path.split('\\')[1]
        version, rows = decode(tab, blob)
        if versions.setdefault(tab, version) != version:
            raise ValueError('军队技能数据版本不一致：' + tab)
        tables[tab].extend(rows)
    if SOURCE_TABLES - versions.keys():
        raise ValueError('军队技能数据表不完整')
    army = {r['army_special_ability']: r for r in tables[ARMY]}
    units = {r['key']: r for r in tables[UNIT]}
    special = {r['key']: r for r in tables[SPECIAL]}
    effects = {r['effect']: r for r in tables[EFFECT]}
    ids = {r['unique_id'] for r in army.values()}
    occupied.update(ids)
    labels, loc = chinese_labels(game), []

    def effect(key, template):
        if key in effects:
            raise ValueError('军队技能效果重名：' + key)
        out[EFFECT].append(dict(effects[template], effect=key, priority=0))

    def link(key, bonus, skill):
        out[BONUS].append(dict(effect=key, bonus_value_id=bonus, force_ability=skill))

    effect(CD, 'wh3_dlc29_effect_ability_cooldown_black_ark_bombardments')
    effect(USES, 'wh3_dlc25_effect_nur_chieftain_army_ability_uses_mod')
    refreshable = set()
    for key, row in sorted(army.items()):
        base = row['unit_special_ability']
        u, s = units[base], special[base]
        if (s['passive'] or u['is_hidden_in_ui'] or u['source_type'] == 'quest'
                or (u['is_unit_upgrade'] and s['spawned_unit'])
                or s['num_uses'] == 0 or '_qb' in key or '_scripted' in key):
            continue
        # These modifiers only adjust ordinary abilities already on the force.
        # Unit-upgrade summons belong to a lord or unit and can conflict with
        # the engine's per-unit summon setup when rewritten at faction scope.
        # A zero count may be a scripted unlock. Never add uses to it or to -1.
        if s['recharge_time'] > 0:
            link(CD, 'recharge_mod', key)
        if s['num_uses'] > 0:
            link(USES, 'uses_mod', key)
        if s['recharge_time'] > 0 or s['num_uses'] > 0:
            refreshable.add(key)

    rosters = defaultdict(set)
    for r in tables[FACTIONS]:
        if not r['is_hidden_in_ui']:
            rosters[r['faction']].add(r['army_special_ability'])
    costs = {r['item_type']: r for r in tables[COST] if r['currency_type'] == 'army_ability_bar_fill'}
    links_by_key = {}
    for tab, field in LINKS.items():
        idx = defaultdict(list)
        for r in tables[tab]:
            idx[r[field]].append(r)
        links_by_key[tab] = idx
    flags_by_ability = defaultdict(list)
    for r in tables[FLAGS]:
        flags_by_ability[r['special_ability']].append(r)
    by_faction = {}
    for race, suffixes in BARS.items():
        prefix = 'wh3_main_prisoners_' if race == 'ogr' else 'wh3_main_army_abilities_'
        originals = [prefix + suffix for suffix in suffixes]
        group = 'wh3pt_bar_' + race
        effect(group, 'wh3_main_effect_army_ability_enable_curse_of_the_slug_HIDDEN')
        by_faction.update({f: group for f, keys in sorted(rosters.items()) if keys == set(originals)})
        for tier, key in enumerate(originals, 1):
            clone = group + '_' + str(tier)
            base = army[key]['unit_special_ability']
            u, s = units[base], special[base]
            cost = costs[key]
            if (clone in units or clone in army or clone in special or clone in costs
                    or cost['cost_value'] != 100 * tier or s['num_uses'] != -1
                    or s['passive'] or s['behaviour'] or u['source_type'] != 'army'
                    or army[key]['enables_siege_assault'] or u['is_hidden_in_ui']):
                raise ValueError('军队技能充能规则已变更：' + key)
            # Own keys at both levels, including independent IDs. Keep all
            # targeting, phase, projectile, animation and UI references intact.
            index = len(out[ARMY])
            out[ARMY].append(dict(army[key], army_special_ability=clone, unit_special_ability=clone,
                                  unique_id=allocate_ability_id(occupied, 1930000 + index)))
            out[UNIT].append(dict(u, key=clone, requires_effect_enabling=True))
            out[SPECIAL].append(dict(s, key=clone, recharge_time=0.0,
                                     unique_id=allocate_ability_id(occupied, 1940000 + index)))
            out[COST].append(dict(cost, item_type=clone, cost_value=cost['cost_value'] / 10))
            for tab, field in LINKS.items():
                source = key if tab == SCALE else base
                out[tab].extend(dict(r, **{field: clone}) for r in links_by_key[tab].get(source, ()))
            for stem in ('unit_abilities_onscreen_name_', 'unit_abilities_tooltip_text_'):
                if labels.get(stem + base):
                    loc.append((stem + clone, labels[stem + base], False))
            # The same native enable/disable pair used by Waaagh upgrades.
            link(group, 'disable', key)
            link(group, 'enable', clone)
    files = {f'db\\{tab}\\wh3pt_army': encode(tab, versions[tab], rows) for tab, rows in out.items() if rows}
    files[r'text\db\wh3pt_army.loc'] = encode_loc(loc)
    feature = dict(id='army_refresh', label='军队技能刷新', group='特殊', min=1, max=1,
                   default=1, step=1, toggle=True, unit='', manual_battle=True,
                   effect=CD, sign=-100, scope=SCOPE, charge_by_faction=by_faction,
                   also=[dict(effect=USES, scope=SCOPE, amount=999),
                         dict(effect=QUICK_ENABLE, scope=SCOPE, amount=1)],
                   hint='右下角免冷却、次数 +999、充能消耗降至 10%')
    private, charge = _early_access(tables, versions, army, units, special, effects, occupied, labels,
                                    refreshable=refreshable,
                                    links_by_key=links_by_key, flags_by_ability=flags_by_ability)
    files.update(private)
    feature['early_passives'] = {
        'wh2_main_sc_def_dark_elves': 'wh3pt_early_def',
        'wh2_dlc09_sc_tmb_tomb_kings': 'wh3pt_early_tmb',
        'wh3_dlc29_sc_nag_undead_legions': 'wh3pt_early_tmb',
    }
    # No native recharge, use-count or fixed-bar modifiers on the off path.
    feature['standby'] = dict(id='army_standby', label='军队技能准备', sign=1, scope=SCOPE,
                              effect=QUICK_ENABLE, early_passives=feature['early_passives'],
                              also=[dict(effect=REPEAT_ENABLE, scope=SCOPE, amount=1)])
    return files, feature, charge


def _early_access(tables, versions, army, units, special, effects, occupied, labels, *, refreshable,
                  links_by_key=None, flags_by_ability=None):
    """Script-only casts and dormant personal passives for hard-coded meters.

    No extra ability is inserted into a native roll, tech, faction or cost list.
    Active copies are invoked only by the local army script after a roster check.
    """
    out, loc, casts, passives = defaultdict(list), [], [], []
    if links_by_key is None:
        links_by_key = {}
        for tab, field in LINKS.items():
            idx = defaultdict(list)
            for r in tables[tab]:
                idx[r[field]].append(r)
            links_by_key[tab] = idx
    if flags_by_ability is None:
        flags_by_ability = defaultdict(list)
        for r in tables[FLAGS]:
            flags_by_ability[r['special_ability']].append(r)
    gods = {r['army_special_ability']: r for r in tables[ROC]}
    seeds = {**army, **units, **special}
    names = ModText(labels, {})

    def copy(base, key, passive=False):
        if key in seeds or base not in units or special[base]['passive'] != passive:
            raise ValueError('专属充能技能无效：' + key)
        seeds[key] = True
        out[UNIT].append(hidden_unit(units[base], key))
        # Keep the original phases, target flags, summoned unit and visuals.
        # Special engine behaviours consume/reset the real meter, so don't
        # attach them to scripted casts. Passive copies wait for a single reset.
        row = scripted_special(special[base], key, allocate_ability_id(occupied, 1970000 + len(out[SPECIAL])),
                               passive=passive)
        out[SPECIAL].append(row)
        for tab, field in LINKS.items():
            if tab != SCALE:
                out[tab].extend(dict(r, **{field: key}) for r in links_by_key[tab].get(base, ()))
        label = names.get('unit_abilities_onscreen_name_' + base, base)
        for stem in ('unit_abilities_onscreen_name_', 'unit_abilities_tooltip_text_'):
            if labels.get(stem + base):
                loc.append((stem + key, labels[stem + base], False))
        return row, label

    def active_copy(k, effect):
        base = army[k]['unit_special_ability']
        key = ('wh3pt_quick_' if effect == QUICK_ENABLE else 'wh3pt_repeat_') + k
        row, label = copy(base, key)
        out[ARMY].append(dict(army[k], army_special_ability=key, unit_special_ability=key,
                              unique_id=allocate_ability_id(occupied, 1980000 + len(out[ARMY]))))
        out[BONUS].append(dict(effect=effect, bonus_value_id='enable', force_ability=key))
        return dict(key=key, native=k, base=base, label=label, target=target_kind(row))

    for effect in (QUICK_ENABLE, REPEAT_ENABLE):
        if effect in effects:
            raise ValueError('军队技能效果重名：' + effect)
        out[EFFECT].append(dict(effects['wh3_main_effect_army_ability_enable_curse_of_the_slug_HIDDEN'],
                                effect=effect, priority=0))
    seen_casts = set()
    for r in sorted(tables[COST], key=lambda x: x['item_type']):
        k = r['item_type']
        if k in seen_casts or k.startswith('wh3_pro10_'):  # Trials of Fate, not campaign
            continue
        army_row = army.get(k)
        if not army_row:
            continue
        base = army_row['unit_special_ability']
        if base not in special or base not in units or special[base]['passive'] or units[base]['is_hidden_in_ui']:
            continue
        if special[base]['behaviour'] == 'waaagh':
            kind = 'waaagh'
        elif r['currency_type'] == 'ryze_ability_bar_fill':
            kind = 'ryze'
        elif k == 'wh2_dlc09_army_abilities_realm_of_souls_ushabti':
            kind = 'ushabti'
        elif k in gods:
            kind = 'god'
        elif k.startswith('wh3_dlc29_army_abilities_mark_'):
            kind = 'mark'
        elif k.startswith('wh3_main_prisoners_'):
            kind = 'prisoner'
        else:
            continue
        seen_casts.add(k)
        if army_row['enables_siege_assault'] or not 0 < r['cost_value'] <= 10000:
            raise ValueError('未知军队技能规则：' + k)
        cast = active_copy(k, QUICK_ENABLE)
        if kind in ('waaagh', 'mark'):
            cast['target'] = 'own'
        god = gods.get(k, {})
        casts.append(dict(cast, kind=kind, cost=r['cost_value'], tier=god.get('tier'), god=god.get('god_type')))
    # Only genuinely unmetered army actions. Never convert an unknown currency
    # action into a free cast, or grant siege assault via a hidden duplicate.
    ordinary = []
    for k in sorted(refreshable - {r['item_type'] for r in tables[COST]}):
        base = army[k]['unit_special_ability']
        s = special[base]
        if (units[base]['source_type'] != 'army' or army[k]['enables_siege_assault']
                or s['behaviour'] or s['mana_cost'] or s['spawn_is_transformation']
                or (not (s['target_ground'] or s['target_enemies'] or s['target_friends'])
                    and (s['bombardment'] or s['vortex'] or s['activated_projectile'] or s['spawned_unit']))
                or k.endswith('_ai') or any(token in k for token in (
                    '_final_battle_', '_endgame_crisis_', '_quest_', '_pro10_', '_theatre_scheme_'))):
            continue
        cast = active_copy(k, REPEAT_ENABLE)
        if cast['label'] == base:
            cast['label'] = {'wh3_dlc29_army_abilities_stormvermin_menace_below': '地底威胁（暴风鼠）'}.get(k, base)
        ordinary.append(cast)
    # Keep the ordinary rout exclusion. Only the hard-coded threshold condition
    # is replaced by our battle-side threshold check.
    seen_passives = set()
    for race, condition, prefix in (
            ('def', 'unit_does_not_have_murderous_prowess', 'murderous_'),
            ('tmb', 'hasnt_realm_of_souls_tier_', 'wh2_dlc09_faction_passive_realm_of_souls_tier_')):
        effect = 'wh3pt_early_' + race
        if effect in effects:
            raise ValueError('军队技能效果重名：' + effect)
        out[EFFECT].append(dict(effects['wh3_main_effect_army_ability_enable_curse_of_the_slug_HIDDEN'],
                                effect=effect, priority=0))
        for flag in tables[FLAGS]:
            base = flag['special_ability']
            if not flag['deactivate_flag'].startswith(condition) or prefix not in base or base in seen_passives:
                continue
            seen_passives.add(base)
            key = 'wh3pt_early_' + base
            copy(base, key, True)
            out[FLAGS].extend(dict(r, special_ability=key) for r in flags_by_ability.get(base, ())
                              if r != flag)
            out[GRANT].append(dict(effect=effect, unit_ability=key, bonus_value_id='enable'))
            if race == 'tmb':
                match = re.search(r'_(\d+)$', base)
                if not match:
                    raise ValueError('无法识别充能被动阶数：' + base)
                tier = int(match.group(1))
            else:
                tier = 1
            passives.append(dict(key=key, native=base, race=race, tier=tier))
    files = {f'db\\{tab}\\wh3pt_quick': encode(tab, versions[tab], rows) for tab, rows in out.items() if rows}
    files[r'text\db\wh3pt_quick.loc'] = encode_loc(loc)
    return files, dict(casts=casts, passives=passives, ordinary=ordinary)
