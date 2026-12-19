"""Build an opt-in catalog from this game's positive battle phases."""
from collections import defaultdict
from hashlib import sha1
from pathlib import Path
import math
import re
import struct

from database import decode, encode
from mod_text import ModText
from pack_io import read_pack
from strategic_data import chinese_labels, localisation_path
from trainer_core import allocate_ability_id

PHASE = 'special_ability_phases_tables'
STAT = 'special_ability_phase_stat_effects_tables'
ATTR = 'special_ability_phase_attribute_effects_tables'
LINK = 'special_ability_to_special_ability_phase_junctions_tables'
UNIT = 'unit_abilities_tables'
SPECIAL = 'unit_special_abilities_tables'
SOURCE_TABLES = {PHASE, STAT, ATTR, LINK, UNIT, SPECIAL, 'effects_tables'}
# Only these stock records use the untranslated Greenskin battle cry in local_cn.
WAAAGH_KEYS = {
    'wh2_dlc15_army_abilities_waaagh',
    'wh3_dlc26_unit_abilities_waaagh_in_combat',
    'wh_main_character_abilities_waaagh',
}
SPOTTERS = 'wh3_cp1_unit_passive_spotters'
RECOVERED_CN_KEYS = WAAAGH_KEYS | {SPOTTERS}
HIDDEN_HELPERS = {
    'wh2_dlc10_unit_passive_unbreakable_hidden',
    'wh3_dlc20_quest_passive_daemonblade_mages',
    *(f'wh3_main_hidden_dummy_ogre_pre_battle_meat_{i}' for i in range(1, 6)),
}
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


def scan(game, templates, occupied, files):
    """Commit the optional tables together. Core tables are validated separately."""
    pending, skipped, filtered = {}, {}, set()
    local_occupied = occupied.copy()
    try:
        catalog = generate(game, templates, local_occupied, pending, skipped, filtered)
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, struct.error, OSError) as exc:
        return [], dict(enabled=False, reason=str(exc)[:240], skipped=0, ids=[])
    files.update(pending)
    occupied.update(local_occupied)
    errors = list(skipped.values())
    return catalog, dict(enabled=True, skipped=len(errors), filtered=len(filtered), examples=errors[:5],
                         ids=[entry['id'] for entry in catalog])


def generate(game, templates, occupied, files, skipped=None, filtered=None):
    if filtered is None:
        filtered = set()
    if skipped is None:
        skipped = {}

    data, versions = defaultdict(list), {}
    for name, raw in read_pack(Path(game) / 'data/db.pack',
                               lambda k: k.startswith('db\\') and k.split('\\')[1] in SOURCE_TABLES).items():
        table = name.split('\\')[1]
        version, rows = decode(table, raw)
        if versions.setdefault(table, version) != version:
            raise ValueError('特殊 Buff 表版本不一致 ' + table)
        data[table].extend(rows)
    if missing := SOURCE_TABLES - versions.keys():
        raise ValueError('缺少特殊 Buff 数据表 ' + ', '.join(sorted(missing)))
    loc = chinese_labels(game)
    use_cjk = (localisation_path(game) or Path()).name == 'local_cn.pack'
    return build_catalog(data, versions, loc, templates, occupied, files, skipped, filtered, use_cjk)


def build_catalog(data, versions, loc, templates, occupied, files, skipped, filtered, use_cjk, *, mod_sources=None):
    if mod_sources is not None and not isinstance(loc, ModText):
        loc = ModText({}, loc)

    def reject(key, reason):
        name = key if isinstance(key, str) else ' / '.join(dict.fromkeys(key))
        skipped[key] = f'{name[:110]}（{str(reason)[:60]}）'

    def clean(key):
        text = loc.get(key, '')
        if mod_sources is None:
            for _ in range(3):
                text = re.sub(r'{{tr:([^}]+)}}', lambda m: loc.get(m[1]) or loc.get(
                    'ui_text_replacements_localised_text_' + m[1], ''), text)
        return re.sub(r'\[\[.*?\]\]', '', text).strip().replace('\\n', ' ')

    catalog, attributes = [], {}
    def append_simple(key, mechanics, **fields):
        try:
            catalog.append(dict(key=key, tags=classify({mechanics}), **fields))
        except (KeyError, ValueError, TypeError) as exc:
            reject(key, exc)

    for attr in ATTRIBUTES:
        label, _, hint = clean('unit_attributes_bullet_text_' + attr).partition('||')
        if mod_sources is not None:
            attributes[attr] = label or attr
            continue
        if label:
            attributes[attr] = label
            append_simple(attr, attr, id='a_' + attr, attr=attr, label=label, group='属性', hint=hint or label)
        else:
            reject(attr, '无属性名称')
    effects = {r['effect'] for r in data['effects_tables']}
    for suffix, label, scope, value, unit in (CAMPAIGN if mod_sources is None else ()):
        key = 'wh_main_effect_' + suffix
        if key in effects:
            append_simple(key, suffix, id='c_' + suffix, label=label, group='战役', effect=key,
                          scope='faction_to_' + scope, value=value, hint=f'{label} {value:+d}{unit}')
        else:
            reject(key, '战役效果不存在')

    all_phases = {r['id'] for r in data[PHASE]}
    phases = {r['id']: r for r in data[PHASE] if r['effect_type'] == 'positive'}
    skills = {r['key']: r for r in data[UNIT]}
    stats, attrs = defaultdict(list), defaultdict(list)
    invalid = set()
    for r in data[STAT]:
        if not math.isfinite(r['value']) or r['how'] not in ('add', 'mult'):
            invalid.add(r['phase'])
            continue
        if r['stat'] in STATS and r['value'] > {'add': 0, 'mult': 1}.get(r['how'], float('inf')):
            stats[r['phase']].append(r)
    for r in data[ATTR]:
        if r['attribute_type'] == 'positive' and r['attribute'] in attributes:
            attrs[r['phase']].append(r)
    generated = defaultdict(list)
    # Multiple factions can have different records for the same buff. Keep
    # their real phase keys even when the picker collapses duplicate entries.
    seen, names, ids = {}, defaultdict(int), set()
    phase_sources, self_passives = defaultdict(set), defaultdict(set)
    native = {r['key']: r for r in data[SPECIAL]}
    phase_sets = defaultdict(set)
    for item in data[LINK]:
        key, phase = item['special_ability'], item['phase']
        phase_sets[key].add(phase)
        phase_sources[phase].add(key)
        if item['target_self'] and key in native and native[key]['passive'] and native[key]['affect_self']:
            self_passives[phase].add(key)

    def link_order(row):
        # Append recovered skills to preserve existing catalog positions and numeric ability IDs.
        key = row['special_ability']
        return (mod_sources is None and use_cjk and key in RECOVERED_CN_KEYS, key, row['order'], row['phase'])

    for link in sorted(data[LINK], key=link_order):
        key, phase = link['special_ability'], link['phase']
        if mod_sources is not None and key not in mod_sources:
            continue
        try:
            if not (link['target_self'] or link['target_friends']):
                continue
            if phase not in phases:
                if phase not in all_phases:
                    reject((key, phase), '缺少效果阶段')
                continue
            if key not in skills or key not in native or phase in invalid:
                raise ValueError('无效技能或属性值')
            raw = phases[phase]
            if not all(math.isfinite(raw[k]) for k in ('hp_change_frequency','heal_amount')):
                raise ValueError('治疗数值异常')
            if raw['heal_amount'] > 0 and raw['hp_change_frequency'] <= 0:
                raise ValueError('治疗间隔异常')
            for rows, field in ((stats[phase], 'stat'), (attrs[phase], 'attribute')):
                if len(rows) != len({r[field] for r in rows}):
                    raise ValueError('同一阶段的属性重复')
            if mod_sources is None and key in HIDDEN_HELPERS and phase == key and skills[key]['is_hidden_in_ui']:
                filtered.add((key, phase))
                continue
            title = clean('unit_abilities_onscreen_name_' + key)
            if mod_sources is None:
                if use_cjk and key == SPOTTERS and title in ('', 'Spotters'):
                    title = '观察员（Spotters）'
                battle_cry = key in WAAAGH_KEYS and title in ('Waaagh！', 'Waaagh!')
                if not title or (use_cjk and not battle_cry and not re.search('[一-鿿]', title)):
                    reject((key, phase), '无法识别技能名称')
                    continue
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
                filtered.add((key, phase))
                continue
            if not title:
                reject((key, phase), '无法识别技能名称')
                continue
            ident = ('m_' if mod_sources is not None else 'p_') + sha1(f'{key}#{phase}'.encode()).hexdigest()[:12]
            if signature in seen:
                existing = seen[signature]
                existing['native_phases'].add(phase)
                if ident != existing['id']:
                    existing.setdefault('aliases', []).append(ident)
                continue
            ability = 'wh3pt_buff_' + ident
            if ident in ids or ability in skills or ability in native or ability in all_phases or ability + '_effect' in effects:
                raise ValueError('效果编号冲突')
            index = names[title] + 1
            mechanics = {r['stat'] for r in stats[phase]} | {r['attribute'] for r in attrs[phase]}
            if heal:
                mechanics.add('heal_amount')
                if raw['resurrect']:
                    mechanics.add('resurrect')
            if raw['imbue_magical']:
                mechanics.add('imbue_magical')
            entry = dict(id=ident, key=key, tags=classify(mechanics), label=title if index == 1 else f'{title} · {index}',
                                group='治疗' if heal else '战技', hint='、'.join(hints),
                                ability=ability, effect=ability + '_effect', native_phases={phase})
            if mod_sources is not None:
                entry['mod'] = mod_sources[key]
            pending = defaultdict(list)
            # Clone the trainer's isolated self passive, never the original spell, targets or triggers.
            for (table, version), rows in templates.items():
                if table not in (UNIT, LINK, PHASE, 'unit_special_abilities_tables', 'effects_tables',
                                 'effect_bonus_value_unit_ability_junctions_tables'):
                    continue
                versions[table] = version
                row = {k: ability if v == 'wh3pt_healing_1' else ability + '_effect'
                       if v == 'wh3pt_healing_1_effect' else v for k, v in rows[0].items()}
                if table == UNIT:
                    if mod_sources is None:
                        row['icon_name'] = skills[key]['icon_name']
                    row.update(is_hidden_in_ui=True, is_hidden_in_ui_for_enemy=True)
                elif table == 'unit_special_abilities_tables':
                    base = 1950001 if mod_sources is None else 2100001
                    row.update(unique_id=allocate_ability_id(occupied, base + len(catalog)),
                               can_be_copied_to_transformation_unit=False)
                elif table == PHASE:
                    row.update(heal_amount=heal, hp_change_frequency=raw['hp_change_frequency'] if heal else 0,
                               resurrect=bool(heal and raw['resurrect']), imbue_magical=raw['imbue_magical'],
                               is_hidden_in_ui=True)
                elif table == 'effects_tables':
                    row.update(is_positive_value_good=True)
                pending[table].append(row)
            pending[STAT].extend(dict(r, phase=ability) for r in stats[phase])
            pending[ATTR].extend(dict(r, phase=ability) for r in attrs[phase])
            for table, rows in pending.items():
                if rows:
                    encode(table, versions[table], rows)
            catalog.append(entry)
            seen[signature] = entry
            names[title] = index
            ids.add(ident)
            for table, rows in pending.items():
                generated[table].extend(rows)
        except (ValueError, KeyError, TypeError, IndexError, OverflowError, struct.error) as exc:
            reject((key, phase), exc)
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
    if not generated[PHASE] and mod_sources is not None:
        return []
    if not generated[PHASE] or len({r['id'] for r in catalog}) != len(catalog):
        raise ValueError('特殊 Buff 数据缺失或重复，请核对游戏版本')
    for table, rows in generated.items():
        if rows:
            files[f'db\\{table}\\wh3pt_buffs'] = encode(table, versions[table], rows)
    return catalog
