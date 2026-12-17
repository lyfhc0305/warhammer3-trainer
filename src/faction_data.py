"""Campaign-only choices for the live human faction. No vanilla rows are replaced."""
from collections import defaultdict
from pathlib import Path

from database import decode, encode
from pack_io import read_pack

SOURCE_TABLES = frozenset({
    'rituals_tables', 'effect_bonus_value_ritual_junctions_tables',
    'effect_bundles_to_effects_junctions_tables', 'effects_tables',
})
TAMURKHAN = 'wh3_dlc25_nur_tamurkhan'
FESTUS = 'wh3_dlc20_chs_festus'
NAGASH = 'wh3_dlc29_nag_host_of_nagash'
GLOTTKIN = 'wh3_dlc29_chs_host_of_the_triplets'
MIDDENLAND = 'wh_main_emp_middenland'
TIGER = 'wh3_cp1_cth_tiger_warriors'
KAZYK = 'wh3_dlc25_nur_kayzk_the_befouled'

# Only recurring currencies can have a turn-start floor. Exclude quest trackers,
# alignment, favour tiers, derived scores, and resources of armies and provinces.
FLOORS = frozenset("""
bst_dread bst_herdstone_shard def_slaves dwf_oathgold emp_prestige grn_salvage
lzd_old_ones_favour lzd_sacrificial_offerings lzd_sanctum_points skaven_food skv_mutagen
skv_reactor_core tmb_canopic_jars wardens_supply wef_amber wef_forge_daiths_favour
wh3_cp1_cth_iron_favour wh3_dlc20_chs_souls wh3_dlc23_chd_armaments
wh3_dlc23_chd_conclave_influence wh3_dlc23_chd_raw_materials wh3_dlc24_ksl_spirit_essence
wh3_dlc24_tze_cult_supplies wh3_dlc25_chieftain_dominance wh3_dlc25_emp_arcane_essays
wh3_dlc25_emp_research wh3_dlc26_grn_yooreeka wh3_dlc26_kho_champions_essence_faction
wh3_dlc27_hef_naval_supplies wh3_dlc27_hef_scrolls_of_power wh3_dlc27_nor_kinfolk
wh3_dlc27_nor_spoils wh3_dlc27_sla_thralls wh3_dlc29_emp_fervour wh3_dlc29_skv_warpstone
wh3_dlc29_vmp_power wh3_main_kho_skulls wh3_main_ksl_devotion wh3_main_lzd_sacred_spawning
wh3_main_nur_infections wh3_main_sla_devotees wh3_main_tze_grimoires
""".split())

# The DB field specific_faction_set is a set ID, not necessarily a faction ID.
# Admit those junctions only for the named owner and the audited set.
RESTRICTED = {
    'wh3_dlc24_tze_cult_supplies': ('wh3_dlc24_tze_the_deceivers', 'wh3_dlc24_tze_the_deceivers'),
    'wh3_dlc24_tze_hidden_cultists': ('wh3_dlc24_tze_the_deceivers', 'wh3_dlc24_tze_the_deceivers'),
    'wh3_dlc24_tze_rift_gems': ('wh3_dlc24_tze_the_deceivers', 'wh3_dlc24_tze_the_deceivers'),
    'wh3_dlc27_sla_decadence': ('wh3_dlc27_sla_the_tormentors', 'wh3_dlc27_sla_dechala'),
    'wh3_dlc29_emp_middenland_sacred_flame': (MIDDENLAND, 'wh3_dlc29_emp_middenland'),
    'wh3_dlc29_emp_fervour': (MIDDENLAND, 'wh3_dlc29_emp_middenland'),
    'wh3_dlc29_glott_souls': (GLOTTKIN, 'wh3_dlc29_chs_glottkin'),
    'wh3_dlc29_woc_nurgle_marks_available': (GLOTTKIN, 'wh3_dlc29_chs_glottkin'),
}

EXTRA = {
    'lzd_sanctum_gems': ('wh2_dlc17_lzd_oxyotl', '静默圣所宝石'),
    'wh3_cp1_cth_court_bhashiva': (TIGER, '白虎预知'),
    'wh3_cp1_cth_court_military': (TIGER, '卡茂教诲'),
    'wh3_cp1_cth_court_spiritual': (TIGER, '千神之道'),
    'wh3_dlc26_kho_champions_essence_faction': ('wh3_dlc26_kho_skulltaker', '勇士精粹'),
    'wh3_dlc27_nor_sayl_dark_ritual': ('wh3_dlc27_nor_sayl', '黑暗仪式'),
    'wh3_dlc29_glott_souls': (GLOTTKIN, '已获取的灵魂'),
    'wh3_dlc29_woc_nurgle_marks_available': (GLOTTKIN, '纳垢印记启用上限'),
    'wh3_main_ksl_support_tracker_ice_court': (None, '冰雪王廷支持度'),
    'wh3_main_ksl_support_tracker_orthodoxy': (None, '大正教会支持度'),
    'wh3_dlc25_chieftain_dominance': (TAMURKHAN, '霸权'),
    'nur_epidemius_tally_of_pestilence': ('wh3_dlc25_nur_epidemius', '瘟疫计患'),
    'wh3_dlc29_nag_necromantic_energy': (NAGASH, '亡灵术能量'),
}

# A first milestone crossed in the same transaction as the second is skipped
# by the native if/else listener. Keep them separate, including for batch actions.
CHIEFS = (
    ('kazyk', KAZYK, 7, 20, '『玷污者』凯兹克'),
    ('bray_shaman', 'wh3_dlc25_nur_bray_shaman_wild_chieftain', 10, 30, '格鲁克摩尔·三重角'),
    ('castellan', 'wh3_dlc25_nur_castellan_chieftain', 10, 30, '伊萨尔·毁灭魔矢'),
    ('exalted_hero', 'wh3_dlc25_nur_exalted_hero_chieftain', 10, 25, '『疯子』喀尔甘'),
    ('fimir_balefiend', 'wh3_dlc25_nur_fimir_balefiend_shadow_chieftain', 10, 25, '凯扎克·费米迪拉赫'),
    ('werekin', 'wh3_dlc25_nur_skin_wolf_werekin_chieftain', 10, 30, '哀丧嚎叫'),
)

# Same order as the three unit rituals attached to each native chieftain.
CHIEF_UNITS = {
    'kazyk': ('cav_chaos_chariot_mnur', 'cav_rot_knights', 'mon_toad_dragon'),
    'bray_shaman': ('inf_centigors_1', 'inf_cygor_0', 'mon_ghorgon'),
    'castellan': ('inf_chaos_dwarf_blunderbusses', 'inf_infernal_guard_fireglaives', 'veh_dreadquake_mortar'),
    'exalted_hero': ('inf_aspiring_champions_0', 'art_hellcannon', 'mon_dragon_ogre_shaggoth'),
    'fimir_balefiend': ('mon_fimir_0', 'mon_fimir_1', 'mon_frost_wyrm_0'),
    'werekin': ('mon_skinwolves_0', 'mon_war_mammoth_0', 'mon_war_mammoth_1'),
}

# Labels with placeholders and missing icons must not discard real resources.
# Conversely, a resource in the manager can track another faction's influence.
EXCLUDE = {'wh3_dlc29_vmp_corpses_CAI', 'wh3_dlc23_chd_labour_global_temp'}
OVERVIEW_ONLY = {'wh3_main_sla_seductive_influence', 'wh3_main_khorne_realm_points'}


def factor_for(rows, default, positive, preferred=None):
    eligible = [r for r in rows if (r['maximum'] > 0 if positive else r['minimum'] < 0)]
    if not eligible:
        return None
    return min(eligible, key=lambda r: (
        r['factor'] != preferred,
        -(r['maximum'] if positive else -r['minimum']),
        not (r['minimum'] < 0 < r['maximum']), r['factor'] not in ('other', 'events'),
        r['factor'] != default, r['factor']))


def resources(tables, labels, images):
    skins = defaultdict(list)
    for path in sorted(images):
        if path.startswith('ui/skins/') and path.endswith('.png'):
            skins[path.rsplit('/', 1)[-1]].append(path)

    def image_for(path):
        if not path:
            return ''
        tail = path.replace('\\', '/').lower()
        for skin in ('default', 'warhammer3', 'warhammer2'):
            candidate = 'ui/skins/' + skin + '/' + tail
            if candidate in images:
                return candidate
        if tail in ('icon_mos_steel.png', 'icon_mos_stone.png') and 'ui/skins/wh3_main_cth_cathay/' + tail in images:
            return 'ui/skins/wh3_main_cth_cathay/' + tail
        if len(skins[tail]) == 1:
            return skins[tail][0]
        fallback = {'lzd_silent_sanctum.png': 'icon_silent_sanctum.png', 'plague.png': 'icon_plague.png'}
        candidate = 'ui/skins/default/' + fallback.get(tail, '')
        return candidate if candidate in images else ''

    factors = defaultdict(list)
    for r in tables['pooled_resource_factor_junctions_tables']:
        specific = r['specific_faction_set']
        if not specific or RESTRICTED.get(r['resource'], (None, None))[1] == specific:
            factors[r['resource']].append(r)
    catalog, chiefs = [], []
    by_id = {r['key']: r for r in tables['pooled_resources_tables']}
    for key, row in by_id.items():
        regional = key == 'wh3_dlc29_nag_necromantic_energy'
        if row['scope'] != ('REGION_GROUP' if regional else 'FACTION') or row['reset_before_income']:
            continue
        loc = 'pooled_resources_display_name_' + key
        faction, label = EXTRA.get(key, (RESTRICTED.get(key, (None,))[0], labels.get(loc, '')))
        icon = row['optional_icon_path']
        if key in EXCLUDE or not label or '{{' in label or (not icon and key not in EXTRA and key not in RESTRICTED):
            continue
        gain = loss = None
        if key == 'wh3_dlc25_chieftain_dominance':
            gain, loss = 'wh3_dlc25_dominance_gain', 'wh3_dlc25_dominance_loss_events'
        elif key == 'nur_epidemius_tally_of_pestilence':
            gain = 'plague_tally_hidden_bonus'
        elif key.startswith('wh3_cp1_cth_court_'):
            gain = 'wh3_cp1_court_resource_' + key.split('_')[-1] + '_permanent'
        plus = factor_for(factors[key], row['default_factor'], True, gain)
        minus = factor_for(factors[key], row['default_factor'], False, loss)
        if not (plus or minus):
            continue
        # Preserve the overview and the scope of the existing income slider.
        # Additional faction-specific junctions and counters are opt-in here.
        original_label = labels.get(loc, '')
        in_overview = (icon and original_label and '{{' not in original_label
                       and any(not r['specific_faction_set'] for r in factors[key]))
        catalog.append(dict(id=key, min=row['minimum'], max=row['maximum'], loc=loc, label=label,
                            gain=plus['factor'] if plus else None, gain_max=plus['maximum'] if plus else 0,
                            loss=minus['factor'] if minus else None, loss_min=minus['minimum'] if minus else 0,
                            floor=bool(plus and key in FLOORS), faction=faction, overview_only=key in OVERVIEW_ONLY,
                            faction_only=not in_overview,
                            region_group='land_of_the_dead' if regional else None,
                            icon=image_for(icon)))
    for token, agent, second, third, label in CHIEFS:
        key = 'wh3_dlc25_chieftain_deference_' + token
        row = by_id.get(key)
        grant = 'wh3_dlc25_chieftain_deference_factor_' + token + '_gained_events'
        if (row and row['scope'] == 'FACTION' and not row['reset_before_income']
                and row['minimum'] == 0 and row['maximum'] == third
                and any(r['factor'] == grant and r['maximum'] >= third for r in factors[key])):
            chiefs.append(dict(id=key, agent=agent, label=label, second=second, third=third, gain=grant,
                               units=['wh3_dlc25_nur_chieftain_' + u for u in CHIEF_UNITS[token]],
                               trait='wh3_dlc25_trait_chieftain_' + token))
    catalog.append(dict(id='wh3pt_hef_influence', kind='influence', race='hef', label='影响力',
                        min=0, max=1000000, floor=True, faction_only=True, icon=''))
    return catalog, chiefs


POOL_LABELS = {
    'wh2_dlc13_emp_elector_counts_merc_pool': '选帝侯部队',
    'wh2_dlc13_emp_elector_counts_merc_pool_non_replenish': '选帝侯部队',
    'wh2_dlc13_emp_elector_counts_merc_pool_volkmar': '选帝侯部队',
    'wh2_dlc13_emp_imperial_supply_pool': '帝国补给',
    'wh2_dlc15_grn_waaagh_pool': '哇！部队',
    'wh2_dlc16_skv_throt_flesh_lab_pool': '血肉实验室',
    'wh2_main_lzd_spawnings_pool': '神佑孵化',
    'wh2_twa03_def_rakarth_merc_pool': '巨兽栏',
    'wh3_cp1_cth_bhashiva_shang_yang_support': '上阳支援',
    'wh3_dlc20_chs_faction_pool': '混沌战帮',
    'wh3_dlc20_coc_faction_pool': '混沌勇士',
    'wh3_dlc25_dwf_book_of_grudges_mercenary_pool': '仇恨清算者',
    'wh3_dlc25_dwf_malakai_feature_mercenary_pool': '马拉凯冒险部队',
    'wh3_dlc25_emp_amethyst_unit_pool': '紫晶部队',
    'wh3_dlc25_nur_tamurkhan_chieftains_pool': '酋长部队',
    'wh3_dlc27_nor_monstrous_arcanum': '诸怪志怪兽',
    'wh3_dlc27_sla_daemonic_attraction': '恶魔吸引',
    'wh3_dlc29_emp_middenland_merc_pool_boris': '尤里克战团',
    'wh3_dlc29_nag_raise_dead_cst_faction_pool': '驱役海岸亡灵',
    'wh3_dlc29_nag_raise_dead_tmb_faction_pool': '驱役古墓亡灵',
    'wh3_dlc29_nag_raise_dead_vmp_faction_pool': '驱役吸血鬼亡灵',
    'wh3_dlc29_vmp_additional_units': '额外亡灵部队',
    'wh3_dlc29_vmp_raise_dead_faction': '驱役亡灵',
    'wh3_dlc29_woc_glottkin_garden_faction_pool': '腐化花园',
    'wh3_main_belakor_faction_pool': '暗影军团',
    'wh3_main_ksl_zealous_conscription': '狂热征召',
    'wh3_main_nur_units': '纳垢枯荣部队',
}


def reinforcement_pools(tables, groups, owners):
    # Only existing native faction pools. Province pools use a different API.
    units = {r['unit'] for r in tables['main_units_tables'] if not r['is_naval'] and r['caste'] not in ('lord', 'hero')}
    pools = defaultdict(list)
    for row in tables['mercenary_pool_to_groups_junctions_tables']:
        pool = row['pool']
        key = groups.get(row['group'])
        if pool not in POOL_LABELS or not owners.get(pool) or key not in units:
            continue
        pools[pool].append(dict(id=key, faction=row['faction_requirement'], subculture=row['subculture_requirement'],
                                tech=row['tech_requirement']))
    return [dict(id=key, label=POOL_LABELS[key], owners={name: True for name in owners[key]}, units=pools[key])
            for key in sorted(pools)]

# Gates use exact subculture tokens (e.g. _sc_cth_) or full faction IDs.
# Values are the deltas in the native bonus junctions, not absolute limits.
# Only native campaign effects already used at the stated faction scope ship.
F = 'faction_own_unseen'
GODS = (('kho', '恐虐'), ('nur', '纳垢'), ('sla', '色孽'), ('tze', '奸奇'))
REQUIRES = {
    **{'wh3_dlc20_effect_chs_gift_cap_mod_' + token + '_HIDDEN': 'wh3_dlc20_chs_souls_spent_' + token
       for token, _ in GODS},
    'wh3_main_effect_ksl_ice_court_support_faction': 'wh3_main_ksl_support_tracker_ice_court',
    'wh3_main_effect_ksl_orthodoxy_support_faction': 'wh3_main_ksl_support_tracker_orthodoxy',
}
PERKS = (
    ('emp', '选帝侯行省军库存上限', 'wh3_dlc25_effect_faction_merc_capacity_elector_count_state_troops', 'faction_own', 3, 20, '队'),
    (MIDDENLAND, '每回合崇信', 'wh3_dlc29_effect_emp_fervour_gain_add', F, 50, 1000, '点'),
    ('ksl', '每回合冰雪王廷支持', 'wh3_main_effect_ksl_ice_court_support_faction', F, 5, 50, '点'),
    ('ksl', '每回合大正教会支持', 'wh3_main_effect_ksl_orthodoxy_support_faction', F, 5, 50, '点'),
    ('chs', '混沌统合赠礼槽位', 'wh3_dlc20_effect_chs_gift_cap_mod_und', F, 2, 4, '个'),
    *(('chs', name + '赠礼槽位', 'wh3_dlc20_effect_chs_gift_cap_mod_' + token + '_HIDDEN', F, 2, 4, '个')
      for token, name in GODS),
    *(('dae', '每回合' + name + '神耀', 'wh3_dlc29_effect_dae_' + token + '_points_passive_gain_reward', F, 50, 500, '点')
      for token, name in (('khorne', '恐虐'), ('nurgle', '纳垢'), ('slaanesh', '色孽'), ('tzeentch', '奸奇'), ('undivided', '统合'))),
    ('cth', '同时出发的商队', 'wh3_dlc24_effect_cth_caravan_mod_active_caravans', F, 2, 10, '支'),
    ('cth', '商队载货量', 'wh3_main_effect_caravan_cargo_capacity', 'character_own_unseen_lords_only', 100, 500, '%'),
    ('cth', '商队货物价值', 'wh3_main_effect_caravan_cargo_value', 'character_own_unseen', 100, 500, '%'),
    ('chd', '同时出发的车队', 'wh3_dlc23_effect_technology_chd_convoy_mod_active_convoys', F, 2, 10, '支'),
    ('chd', '装具产量', 'wh3_dlc23_pooled_resource_chd_armaments_modifier', F, 100, 500, '%'),
    ('ogr', '营地上限', 'wh3_main_effect_ogr_camp_limit', F, 3, 20, '座'),
    ('ogr', '营地肉食获取', 'wh3_main_effect_ogr_camp_meat_local_sphere_of_influence_mod', 'force_own', 100, 500, '%'),
    ('brt', '佃农经济可用农民', 'wh_dlc07_effect_peasant_increase_base_amount', F, 50, 1000, '人'),
    ('brt', '对宿敌获胜的骑士道', 'wh3_dlc29_effect_increased_chivalry_against_all', F, 20, 500, '点'),
    ('nor', '诸怪志狩猎冷却', 'wh3_dlc27_effect_nor_monst_arcanum_hunt_cooldown_reduction', F, -50, 100, '%'),
    ('nor', '怪兽狩猎资源奖励', 'wh3_dlc27_effect_nor_monst_arcanum_resource_reward_increase', F, 100, 500, '%'),
    ('nor', '诸怪志怪兽容量', 'wh3_dlc27_effect_unit_cap_nor_monst_arcanum_monsters', F, 4, 40, '队'),
    ('wh_dlc08_nor_wintertooth', '巨魔建筑亲族成本', 'wh3_dlc27_effect_building_construction_cost_reduction_nor_troll_buildings_all',
     'region_own_unseen', -50, 100, '%'),
    ('lzd', '灵脉建筑孵化产量', 'wh3_dlc29_effect_pooled_resource_sacred_spawning_mod_geomantic_buildings', 'faction_own', 100, 500, '%'),
    ('tmb', '军队容量', 'wh2_dlc09_effect_increase_army_capacity', F, 5, 30, '支'),
    ('tmb', '每回合脏器罐', 'wh2_dlc09_pooled_resource_canopic_jars_rite', F, 100, 1000, '点'),
    ('tmb', '死灵斯芬克斯容量', 'wh2_dlc09_effect_unit_cap_tmb_mon_necrosphinx_0', F, 10, 50, '队'),
    ('tmb', '神圣泰坦容量', 'wh2_dlc09_effect_unit_cap_tmb_mon_heirotitan_0', F, 10, 50, '队'),
    ('grn', '每回合废料', 'wh2_dlc15_per_turn_salvage_gain', F, 50, 1000, '点'),
    ('dwf', '仇恨清算者单军容量', 'wh3_dlc25_effect_recruitment_source_grudge_settlers', F, 5, 20, '队'),
    ('dwf', '仇恨清算者维持费', 'wh3_dlc25_effect_upkeep_grudge_settlers', 'force_own', -50, 100, '%'),
    ('dwf', '地下通道传送冷却', 'wh3_dlc25_effect_underway_teleport_cooldown_mod', F, -3, 10, '回合'),
    ('wef', '深层根须传送冷却', 'wh2_dlc16_effect_ritual_cooldown_deeproots', F, -5, 10, '回合'),
    ('hef', '每回合影响力', 'wh2_main_effect_hef_influence_gain', F, 20, 500, '点'),
    ('hef', '每回合龙舰补给', 'wh3_dlc27_effect_hef_dragonship_supplies_faction', F, 50, 1000, '点'),
    ('def', '每回合奴隶', 'wh3_main_pooled_resource_def_slaves_buildings_gained', F, 100, 1000, '人'),
    ('hef', '凤凰王恩信上限', 'wh3_dlc27_effect_hef_favour_resourse_max_mod', F, 100, 1000, '点'),
    ('def', '黑色方舟发展', 'wh_main_effect_blackark_growth_core', 'force_own_unseen', 20, 100, '点'),
    ('cst', '海盗船发展', 'wh2_dlc11_cst_ship_growth', 'force_own', 20, 100, '点'),
    ('cst vmp nag', '驱役亡灵招募等级', 'wh2_dlc17_effect_raise_dead_recruitment_rank_mod', F, 5, 9, '级'),
    ('vmp', '招募尸体成本', 'wh3_main_effect_vmp_force_corpse_cost', 'force_own_unseen', -50, 100, '%'),
    ('wh3_dlc29_vmp_neferata', '操控上限', 'wh3_dlc29_effect_manipulation_capacity_increase', F, 50, 500, '点'),
    ('bst', '战兽群发展', 'wh_main_effect_hordebuilding_growth_events_faction', 'force_own', 20, 100, '点'),
    ('skv', '粮食储存上限', 'wh2_main_pooled_resource_skaven_food_cap', F, 100, 1000, '点'),
    ('skv', '每回合粮食', 'wh3_dlc29_effect_skaven_food_per_turn_generated_missions', F, 20, 500, '点'),
    ('wh2_main_skv_clan_skryre', '末日火箭储存上限', 'wh2_dlc12_pooled_resource_nuke_cap', F, 5, 50, '枚'),
    ('kho', '创建血军颅骨成本', 'wh3_dlc26_pooled_resource_skulls_bloodhost_cost', F, -50, 100, '%'),
    ('wh3_dlc26_kho_skulltaker', '传送成本', 'wh3_dlc26_effect_skulltaker_teleport_cost', F, -50, 100, '%'),
    ('wh3_main_sla_seducers_of_slaanesh wh3_dlc27_sla_masque_of_slaanesh', '信徒军队信众维持费', 'wh3_main_effect_sla_devotees_disciple_armies_upkeep_mod', F, -50, 100, '%'),
    ('wh3_dlc27_sla_the_tormentors', '每回合奴工', 'wh3_dlc29_effect_sla_dechala_thralls_events', F, 100, 1000, '人'),
    ('tze wh3_dlc20_chs_vilitch', '万变之道成本', 'wh3_main_effect_tze_cotw_cost_mod_all', F, -50, 100, '%'),
    ('tze', '魔法之风储量上限', 'wh3_main_effect_winds_of_magic_pool_cap', 'force_own', 50, 200, '点'),
    ('tze', '每回合魔典', 'wh3_main_effect_unholy_manifestations_tze_grimoires', F, 50, 1000, '点'),
    ('wh3_dlc24_tze_the_deceivers', '每回合教团补给', 'wh3_dlc24_effect_schemes_tze_cult_supplies', F, 50, 1000, '点'),
    ('nur ' + FESTUS, '每回合感染', 'wh3_main_effect_building_nur_infections', F, 100, 1000, '点'),
    ('wh3_dlc25_nur_epidemius', '瘟疫计患基础值', 'wh3_dlc29_effect_pooled_resource_tally_of_pestilence_minimum_value_mod', F, 5, 50, '点'),
    ('nur ' + FESTUS, '新瘟疫持续时间', 'wh3_dlc25_effect_plague_lifetime_good_faction', 'faction_own', 5, 50, '回合'),
    ('nur ' + FESTUS, '新瘟疫扩散概率', 'wh3_dlc25_effect_plague_infectivity_mod_good_faction', F, 50, 100, '%'),
    ('nur', '基础军事建筑枯荣时间', 'wh3_main_effect_building_cyclical_construction_time_mod_military_basic', 'region_own', -1, 2, '回合'),
    ('nur', '高级军事建筑枯荣时间', 'wh3_main_effect_building_cyclical_construction_time_mod_military_advanced', 'region_own', -1, 2, '回合'),
    (GLOTTKIN, '腐化花园枯荣时间', 'wh3_dlc29_effect_building_cyclical_construction_time_mod_gardens_all', 'region_own', -1, 2, '回合'),
)

# Each switch references only existing rituals. A separate modifier per base
# length reduces future individual cooldowns exactly, leaving global timers,
# permissions, payment, quest completion and native activation rules untouched.
COOLDOWNS = (
    (TAMURKHAN, '酋长能力', 'TAMURKHAN_CHIEFTAIN_*', '_ritual_nur_special_'),
    ('wh_main_emp_empire', '皇帝敕令', 'EMPERORS_DECREES', ''),
    ('wh_main_emp_empire', '召集选帝侯', 'ELECTOR_COUNTS', ''),
    ('wh_main_emp_wissenland', '黑塔与传送', 'BLACK_TOWER_CREATION ELSPETH_TELEPORT', ''),
    ('wh2_dlc13_emp_golden_order', '魔法学院', 'COM_*', ''),
    ('wh3_dlc24_cth_the_celestial_court', '元伯事务', 'YUAN_BO_ACTION', ''),
    ('wh3_main_ogr_goldtooth', '暴君的要求', 'TYRANTS_DEMANDS', ''),
    ('chs', '邪神注视', 'EYE_OF_THE_GODS', ''),
    (GLOTTKIN, '腐化仪式', 'GLOTTKIN_ROTBORNE_RITUALS', ''),
    ('tze wh3_dlc20_chs_vilitch', '万变之道', 'TZEENTCH_RITUAL', ''),
    ('wh3_dlc24_ksl_daughters_of_the_forest', '妖婆咒术', 'OSTANKYA_HEX_RITUAL', ''),
    ('wh_dlc08_nor_wintertooth', '巨魔仪式', 'THROGG_TROLL_RITUAL', ''),
    ('wh3_dlc27_nor_sayl', '黑暗仪式', 'SAYL_* MARAUDING_RITUAL', ''),
    ('wh3_dlc26_kho_arbaal', '挑战传送', 'ARBAAL_TELEPORT', ''),
    ('wh3_dlc26_kho_skulltaker', '猎首传送', 'SKULLTAKER_TELEPORT', ''),
    ('kho', '颅座仪式', 'SKULLS_RITUAL', ''),
    ('sla', '教团仪式', 'CULT_RITUAL', ''),
    ('wh3_main_sla_seducers_of_slaanesh', '转化领主', 'CONVERT_SEDUCED_LORD', ''),
    ('sla wh3_dlc20_chs_azazel', '强制附庸', 'FORCE_VASSAL', ''),
    ('wh3_dlc27_sla_masque_of_slaanesh', '永恒之舞', 'ETERNAL_DANCE_FINAL_RITUAL', ''),
    ('wh2_dlc17_lzd_oxyotl', '静默圣所与传送', 'OXYOTL_TELEPORT SANCTUM_CREATION', ''),
    ('wh2_main_skv_clan_eshin', '艾辛密谋', 'ESHIN_RITUAL ESHIN_RITUAL_DELAYED', ''),
    ('wh2_main_skv_clan_eshin', '艾辛刺杀祭礼', 'STANDARD_RITUAL', '_ritual_eshin_'),
    ('wh2_main_skv_clan_moulder', '血肉实验室', 'FLASH_LAB_*', ''),
    ('wh2_main_skv_clan_skryre', '禁忌工坊', 'WORKSHOP_RITUAL', ''),
    ('wh2_main_def_hag_graef', '马鲁斯药剂', 'MALUS_RITUAL', ''),
    ('wh2_dlc11_def_the_blessed_dread', '黑色方舟传送', 'BLACK_ARK_TELEPORT', ''),
    ('hef', '宫廷进贡与领主调换', 'HEF_COURT_ACTION_TRIBUTE HEF_COURT_ACTION_SWAP_LORD', ''),
    ('wh2_main_hef_eataine', '泰瑞昂谕令', 'TYRION_IMPERATIVE_*', ''),
    ('wh2_main_hef_order_of_loremasters', '知识卷轴', 'SWT_*', ''),
    ('wh2_dlc16_wef_sisters_of_twilight', '戴斯熔炉', 'DAITH_*', ''),
    ('dwf', '仇恨清算者征召', 'DWARF_RITUAL_UNIT_PACKS', ''),
    *((race, '种族祭礼', 'STANDARD_RITUAL', '_' + race + '_') for race in ('tmb', 'cst', 'lzd', 'skv', 'def', 'hef')),
    *((race, '邪恶显化', 'GREAT_GAME_*', '_' + race + '_gg_') for race in ('kho', 'nur', 'tze', 'sla')),
    ('wh3_main_chs_shadow_legion', '比拉克的显化', 'GREAT_GAME_*', '_belakor_gg_'),
)


def _ritual_matches(ritual, categories, fragment):
    # Vanilla uses 9001 / 9999 for effectively one-time crafts and lab rewards.
    return (0 < ritual['cooldown_time'] <= 100 and fragment in ritual['key']
            and any((ritual['category'].startswith(c[:-1]) if c.endswith('*') else ritual['category'] == c)
                    for c in categories.split()))


def faction_files(game, strategic):
    """Build only new wh3pt_ effects and links. Never override vanilla rituals."""
    tables, versions = defaultdict(list), {}
    for name, data in read_pack(Path(game) / 'data/db.pack',
                                lambda n: n.startswith('db\\') and n.split('\\')[1] in SOURCE_TABLES).items():
        table = name.split('\\')[1]
        versions[table], rows = decode(table, data)
        tables[table].extend(rows)
    native = {r['effect']: r for r in tables['effects_tables']}
    scopes = {(r['effect_key'], r['effect_scope']) for r in tables['effect_bundles_to_effects_junctions_tables']}
    perks = []
    for gate, title, key, scope, default, limit, unit in PERKS:
        scope = 'faction_to_' + scope
        if (key, scope) in scopes and native.get(key, {}).get('category') == 'campaign':
            perks.append(dict(id=key, gates=gate.split(), label=title, default=abs(default), max=limit, unit=unit,
                              requires=REQUIRES.get(key),
                              effects=[dict(key=key, scope=scope, multiplier=1 if default > 0 else -1)]))
    effects, links = [], []
    template = next((native.get(r['effect']) for r in tables['effect_bonus_value_ritual_junctions_tables']
                     if r['bonus_value_id'] == 'cooldown_mod' and native.get(r['effect'], {}).get('category') == 'campaign'
                     and (r['effect'], 'faction_to_faction_own_unseen') in scopes), None)
    if template:
        for gate, title, categories, fragment in COOLDOWNS:
            groups = defaultdict(set)
            for r in tables['rituals_tables']:
                if _ritual_matches(r, categories, fragment):
                    groups[r['cooldown_time']].add(r['key'])
            if not groups:
                continue
            token = 'wh3pt_cd_' + gate.split()[0] + '_' + categories.split()[0].rstrip('*').lower()
            items = []
            for days, rituals in sorted(groups.items()):
                key = token + '_' + str(days)
                if key in native or any(e['effect'] == key for e in effects):
                    raise ValueError('阵营专属效果重复：' + key)
                effects.append(dict(template, effect=key, priority=0, is_positive_value_good=False))
                links.extend(dict(effect=key, ritual=ritual, bonus_value_id='cooldown_mod') for ritual in sorted(rituals))
                items.append(dict(key=key, scope='faction_to_faction_own_unseen', multiplier=-days))
            perks.append(dict(id=token, gates=gate.split(), label=title + '免冷却', default=1, max=1, unit='',
                              count=sum(map(len, groups.values())), effects=items))
    strategic['faction_perks'] = perks
    return {f'db\\{table}\\wh3pt_faction': encode(table, versions[table], rows) for table, rows in (
        ('effects_tables', effects), ('effect_bonus_value_ritual_junctions_tables', links)) if rows}
