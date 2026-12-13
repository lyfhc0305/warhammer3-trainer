"""Build an opt-in catalog from this game's positive battle phases."""
from collections import defaultdict
from hashlib import sha1
from pathlib import Path
import re

from database import decode, encode
from pack_io import read_pack
from strategic_data import chinese_labels
from trainer_core import allocate_ability_id

PHASE = 'special_ability_phases_tables'
STAT = 'special_ability_phase_stat_effects_tables'
ATTR = 'special_ability_phase_attribute_effects_tables'
LINK = 'special_ability_to_special_ability_phase_junctions_tables'
UNIT = 'unit_abilities_tables'
SPECIAL = 'unit_special_abilities_tables'
SOURCE_TABLES = {PHASE, STAT, ATTR, LINK, UNIT, SPECIAL, 'effects_tables'}
ATTRIBUTES = """invulnerable cannot_die unbreakable fatigue_immune immune_to_psychology
invulnerable_to_effects_enemy ignore_imbue_contact_effects_enemy flanking_immune charge_defense
charge_reflection can_block_missiles_360 causes_fear causes_terror devastating_flanker
glorious_charge strider stalk snipe mounted_fire_move unspottable ignore_trees wallbreaker
hide_forest fatigue_res charge_defense_vs_large""".split()
STATS = set("""stat_melee_attack stat_melee_damage_base stat_morale stat_melee_damage_ap
stat_melee_defence scalar_speed stat_resistance_all stat_armour stat_charge_bonus
stat_resistance_physical scalar_charge_speed scalar_missile_damage_base stat_resistance_missile
scalar_missile_damage_ap stat_reloading stat_resistance_magic stat_missile_block_chance
stat_damage_reflection scalar_spell_mastery stat_accuracy scalar_missile_range stat_bonus_vs_large
stat_mass stat_healing_power stat_resistance_flame stat_bonus_vs_infantry""".split())
CAMPAIGN = [
    ('economy_gdp_mod_all', '全产业收入', 'region_own_regions', 25, '%'),
    ('economy_trade_tariff_mod', '贸易关税', 'faction_own', 25, '%'),
    ('force_all_campaign_upkeep', '部队维护费', 'force_own', -25, '%'),
    ('force_all_campaign_recruitment_cost_all', '部队招募费', 'force_own', -25, '%'),
    ('force_all_campaign_replenishment_rate', '补员速率', 'army_own', 20, '%'),
    ('force_all_campaign_movement_range', '军队行动距离', 'army_own', 20, '%'),
    ('force_all_campaign_experience_base_all', '新兵经验等级', 'army_own', 4, '级'),
    ('province_growth_building', '行省发展', 'province_own', 25, ''),
    ('public_order_characters', '行省控制力', 'province_own', 8, ''),
    ('technology_research_rate_mod', '科技研发速率', 'faction_own', 25, '%'),
    ('unit_recruitment_points', '本地招募容量', 'province_own', 2, ''),
    ('agent_action_cost_mod', '英雄行动花费', 'character_own', -25, '%'),
    ('agent_action_success_chance', '英雄行动成功率', 'character_own', 15, '%'),
    ('building_construction_cost_mod', '建筑建造费用', 'region_own_regions', -25, '%'),
]


# Classify the copied mechanics, not a spell's name or its original targets.
CATEGORIES = {
    '近战': 'stat_melee_attack stat_melee_damage_base stat_melee_damage_ap stat_bonus_vs_large '
           'stat_bonus_vs_infantry devastating_flanker wallbreaker',
    '远程': 'scalar_missile_damage_base scalar_missile_damage_ap stat_reloading stat_accuracy '
           'scalar_missile_range mounted_fire_move snipe',
    '冲锋': 'stat_charge_bonus scalar_charge_speed stat_mass glorious_charge charge_reflection '
           'charge_defense charge_defense_vs_large',
    '防御': 'stat_melee_defence stat_armour stat_damage_reflection stat_missile_block_chance '
           'flanking_immune can_block_missiles_360 charge_reflection charge_defense charge_defense_vs_large '
           'invulnerable cannot_die',
    '抗性': 'stat_resistance_all stat_resistance_physical stat_resistance_missile stat_resistance_magic '
           'stat_resistance_flame invulnerable_to_effects_enemy ignore_imbue_contact_effects_enemy invulnerable',
    '士气': 'stat_morale unbreakable immune_to_psychology causes_fear causes_terror',
    '机动': 'scalar_speed strider ignore_trees mounted_fire_move fatigue_immune fatigue_res scalar_charge_speed',
    '隐蔽': 'stalk snipe unspottable hide_forest',
    '魔法': 'scalar_spell_mastery imbue_magical',
    '治疗': 'heal_amount stat_healing_power',
    '复活': 'resurrect',
    '经济': 'economy_gdp_mod_all economy_trade_tariff_mod force_all_campaign_upkeep '
           'force_all_campaign_recruitment_cost_all building_construction_cost_mod agent_action_cost_mod',
    '内政': 'province_growth_building public_order_characters technology_research_rate_mod agent_action_success_chance',
    '军务': 'force_all_campaign_replenishment_rate force_all_campaign_movement_range '
           'force_all_campaign_experience_base_all unit_recruitment_points',
}
CATEGORY_KEYS = {name: set(keys.split()) for name, keys in CATEGORIES.items()}


def classify(keys):
    tags = [name for name, members in CATEGORY_KEYS.items() if members.intersection(keys)]
    if not tags:
        raise ValueError(f'未分类的特殊 Buff 效果 {keys}')
    return ' '.join(tags)


def generate(game, templates, occupied, files):
    data, versions = defaultdict(list), {}
    for name, raw in read_pack(Path(game) / 'data/db.pack',
                               lambda k: k.startswith('db\\') and k.split('\\')[1] in SOURCE_TABLES).items():
        table = name.split('\\')[1]
        versions[table], rows = decode(table, raw)
        data[table].extend(rows)
    loc = chinese_labels(game)

    def clean(key):
        text = loc.get(key, '')
        for _ in range(3):
            text = re.sub(r'{{tr:([^}]+)}}', lambda m: loc.get(m[1]) or loc.get(
                'ui_text_replacements_localised_text_' + m[1], ''), text)
        return re.sub(r'\[\[.*?\]\]', '', text).strip().replace('\\n', ' ')

    catalog, attributes = [], {}
    for attr in ATTRIBUTES:
        label, _, hint = clean('unit_attributes_bullet_text_' + attr).partition('||')
        if label:
            attributes[attr] = label
            catalog.append(dict(id='a_' + attr, key=attr, attr=attr, tags=classify({attr}), label=label, group='属性', hint=hint or label))
    effects = {r['effect'] for r in data['effects_tables']}
    for suffix, label, scope, value, unit in CAMPAIGN:
        key = 'wh_main_effect_' + suffix
        if key in effects:
            catalog.append(dict(id='c_' + suffix, key=key, label=label, group='战役', tags=classify({suffix}), effect=key,
                                scope='faction_to_' + scope, value=value, hint=f'{label} {value:+d}{unit}'))

    phases = {r['id']: r for r in data[PHASE] if r['effect_type'] == 'positive'}
    skills = {r['key']: r for r in data[UNIT]}
    stats, attrs = defaultdict(list), defaultdict(list)
    for r in data[STAT]:
        if r['stat'] in STATS and r['value'] > {'add': 0, 'mult': 1}.get(r['how'], float('inf')):
            stats[r['phase']].append(r)
    for r in data[ATTR]:
        if r['attribute_type'] == 'positive' and r['attribute'] in attributes:
            attrs[r['phase']].append(r)
    generated = defaultdict(list)
    # Multiple factions can have different records for the same buff. Keep
    # their real phase keys even when the picker collapses duplicate entries.
    seen, names = {}, defaultdict(int)
    phase_sources, self_passives = defaultdict(set), defaultdict(set)
    native = {r['key']: r for r in data[SPECIAL]}
    phase_sets = defaultdict(set)
    for item in data[LINK]:
        key, phase = item['special_ability'], item['phase']
        phase_sets[key].add(phase)
        phase_sources[phase].add(key)
        if item['target_self'] and key in native and native[key]['passive'] and native[key]['affect_self']:
            self_passives[phase].add(key)
    for link in sorted(data[LINK], key=lambda r: (r['special_ability'], r['order'], r['phase'])):
        key, phase = link['special_ability'], link['phase']
        if not (link['target_self'] or link['target_friends']) or phase not in phases or key not in skills:
            continue
        title = clean('unit_abilities_onscreen_name_' + key)
        if not title or not re.search('[一-鿿]', title):
            continue
        raw = phases[phase]
        heal = raw['heal_amount'] if raw['hp_change_frequency'] > 0 and raw['heal_amount'] > 0 else 0
        hints = []
        if heal:
            hints.append(f"每{raw['hp_change_frequency']:.3g}秒恢复{100*heal:.4g}%生命"
                         + ('并复活' if raw['resurrect'] else ''))
        if raw['imbue_magical']:
            hints.append('魔法攻击')
        hints.extend(attributes[row['attribute']] for row in attrs[phase])
        for row in stats[phase]:
            stat = clean('unit_stat_localisations_onscreen_name_' + row['stat']) or row['stat']
            value = row['value']
            hints.append(stat + (f'+{(value-1)*100:.4g}%' if row['how'] == 'mult' else f'+{value:.4g}'))
        signature = title, tuple(sorted(hints))
        if not hints:
            continue
        if signature in seen:
            seen[signature].add(phase)
            continue
        seen[signature] = {phase}
        names[title] += 1
        ident = 'p_' + sha1(f'{key}#{phase}'.encode()).hexdigest()[:12]
        ability = 'wh3pt_buff_' + ident
        mechanics = {r['stat'] for r in stats[phase]} | {r['attribute'] for r in attrs[phase]}
        if heal:
            mechanics.add('heal_amount')
            if raw['resurrect']:
                mechanics.add('resurrect')
        if raw['imbue_magical']:
            mechanics.add('imbue_magical')
        catalog.append(dict(id=ident, key=key, tags=classify(mechanics), label=title if names[title] == 1 else f'{title} · {names[title]}',
                            group='治疗' if heal else '战技', hint='、'.join(hints),
                            ability=ability, effect=ability + '_effect', native_phases=seen[signature]))
        # Clone the trainer's isolated self passive, never the original spell, targets or triggers.
        for (table, version), rows in templates.items():
            if table not in (UNIT, LINK, PHASE, 'unit_special_abilities_tables', 'effects_tables',
                             'effect_bonus_value_unit_ability_junctions_tables'):
                continue
            versions[table] = version
            row = {k: ability if v == 'wh3pt_healing_1' else ability + '_effect'
                   if v == 'wh3pt_healing_1_effect' else v for k, v in rows[0].items()}
            if table == UNIT:
                row.update(icon_name=skills[key]['icon_name'], is_hidden_in_ui=True, is_hidden_in_ui_for_enemy=True)
            elif table == 'unit_special_abilities_tables':
                row.update(unique_id=allocate_ability_id(occupied, 1950000 + len(catalog)),
                           can_be_copied_to_transformation_unit=False)
            elif table == PHASE:
                row.update(heal_amount=heal, hp_change_frequency=raw['hp_change_frequency'] if heal else 0,
                           resurrect=bool(heal and raw['resurrect']), imbue_magical=raw['imbue_magical'],
                           is_hidden_in_ui=True)
            elif table == 'effects_tables':
                row.update(is_positive_value_good=True)
            generated[table].append(row)
        generated[STAT].extend(dict(r, phase=ability) for r in stats[phase])
        generated[ATTR].extend(dict(r, phase=ability) for r in attrs[phase])
    for entry in catalog:
        if not entry.get('ability'):
            continue
        phases = entry['native_phases']
        sources = set().union(*(phase_sources[p] for p in phases))
        # An ability key alone cannot identify which stage of a multi-phase
        # skill is running. Use it only when every stage maps to this entry.
        entry['native_single'] = sorted(k for k in sources if phase_sets[k] <= phases)
        entry['native_multi'] = sorted(sources.difference(entry['native_single']))
        entry['native_self'] = sorted(set().union(*(self_passives[p] for p in phases)))
        entry['native_phases'] = sorted(phases)
    if not generated[PHASE] or len({r['id'] for r in catalog}) != len(catalog):
        raise ValueError('特殊 Buff 数据缺失或重复，请核对游戏版本')
    for table, rows in generated.items():
        if rows:
            files[f'db\\{table}\\wh3pt_buffs'] = encode(table, versions[table], rows)
    return catalog

