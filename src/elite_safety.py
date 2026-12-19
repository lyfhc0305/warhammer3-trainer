"""Follow the data a Mod regiment actually needs, in launcher priority order."""
from collections import defaultdict, deque
import math
from pathlib import Path
import re

from database import fields_of
from pack_io import read_pack

# Short DB names. Every direct target has one primary key. One-to-many
# junctions are traversed from their owner via CHILDREN below. Do not walk
# back from a shared weapon, faction, etc. into unrelated regiments.
LINKS = {
    'main_units': {
        'land_unit': 'land_units', 'mount': 'campaign_mounts',
        'caste': 'unit_castes', 'weight': 'unit_weights', 'naval_unit': 'naval_units',
        'porthole_camera': 'unit_porthole_camera_settings', 'audio_voiceover_actor_group': 'audio_vo_actor_groups',
        'ui_unit_group_land': 'ui_unit_groupings', 'ui_unit_group_naval': 'ui_unit_groupings'},
    'ui_unit_groupings': {'parent_group': 'ui_unit_group_parents'},
    'campaign_mounts': {'variant': 'variants'},
    'land_units': {
        'primary_melee_weapon': 'melee_weapons', 'primary_missile_weapon': 'missile_weapons',
        'man_entity': 'battle_entities', 'man_animation': 'battle_animations_table',
        'mount': 'mounts', 'engine': 'battlefield_engines', 'articulated_record': 'land_unit_articulated_vehicles',
        'armour': 'unit_armour_types', 'shield': 'unit_shield_types', 'spacing': 'unit_spacings',
        'class': 'unit_class', 'category': 'unit_category', 'attribute_group': 'unit_attributes_groups',
        'ground_stat_effect_group': 'ground_type_stat_effect_groups', 'ai_usage_group': 'ai_usage_groups',
        'capture_tier': 'capture_tier_to_power', 'key_building_capture_tier': 'capture_tier_to_power',
        'score_capture_tier': 'capture_tier_to_power', 'harmony_amplification_type': 'harmony_amplification_types',
        'first_person': 'first_person_engines'},
    'unit_attributes_to_groups_junctions': {'attribute': 'unit_attributes'},
    'unit_variants': {'variant': 'variants', 'faction': 'factions'},
    'mounts': {'entity': 'battle_entities', 'variant': 'variants', 'animation': 'battle_animations_table'},
    'battle_animations_table': {'skeleton': 'battle_skeletons'},
    'battle_entities': {'size': 'battle_entities_size_enums', 'size_for_animation_lod': 'battle_entities_size_enums',
                        'locomotion_constants': 'battle_entity_locomotion_constants',
                        'porthole_camera': 'unit_porthole_camera_settings'},
    'land_units_to_extra_engines': {'battle_engine': 'battlefield_engines'},
    'land_unit_articulated_vehicles': {
        'articulated_entity': 'battle_entities', 'ammo_caisson_entity': 'battle_entities',
        'ammo_caisson_model': 'warscape_animated', 'ammo_caisson_destruction': 'warscape_animated'},
    'battlefield_engines': {
        'battle_entity': 'battle_entities', 'missile_weapon': 'missile_weapons',
        'gun_animation_table': 'battle_animations_table', 'variant': 'variants',
        'model': 'warscape_animated', 'destruction_animation': 'warscape_animated'},
    'unit_missile_weapon_junctions': {
        'missile_weapon': 'missile_weapons', 'battle_entity_stats_override': 'battle_entity_stats'},
    'battle_entity_stats': {
        'primary_melee_weapon': 'melee_weapons', 'primary_missile_weapon': 'missile_weapons'},
    'melee_weapons': {
        'splash_attack_target_size': 'battle_entities_size_enums', 'scaling_damage': 'projectiles_scaling_damages'},
    'missile_weapons': {'default_projectile': 'projectiles'},
    'missile_weapons_to_projectiles': {'projectile': 'projectiles'},
    'projectiles': {
        'explosion_type': 'projectiles_explosions', 'overhead_stat_effect': 'special_ability_phases',
        'spawned_vortex': 'battle_vortexs', 'homing_params': 'projectile_homing_params',
        'projectile_penetration': 'projectile_penetration_junctions', 'scaling_damage': 'projectiles_scaling_damages',
        'projectile_display': 'projectile_displays', 'shot_type': 'projectile_shot_type_enum',
        'projectile_shot_type_display': 'projectile_shot_type_displays',
        'first_person_params': 'projectile_first_person_params'},
    'projectiles_explosions': {
        'contact_phase_effect': 'special_ability_phases', 'shrapnel': 'projectile_shrapnels',
        'explosion_particle_effect': 'particle_effects', 'explosion_particle_effect_on_ground': 'particle_effects'},
    'projectile_shrapnels': {'projectile': 'projectiles'},
    'battle_vortexs': {'contact_effect': 'special_ability_phases', 'subsequent_vortex': 'battle_vortexs'},
    'land_units_to_unit_abilites_junctions': {'ability': 'unit_abilities'},
    'unit_abilities': {'overpower_option': 'unit_abilities', 'type': 'unit_ability_types',
                       'source_type': 'unit_ability_source_types'},
    'unit_special_abilities': {
        'activated_projectile': 'projectiles', 'miscast_explosion': 'projectiles_explosions',
        'vortex': 'battle_vortexs', 'bombardment': 'projectile_bombardments',
        'parent_ability': 'unit_special_abilities', 'spawned_unit': 'land_units'},
    'projectile_bombardments': {'projectile_type': 'projectiles'},
    'special_ability_to_special_ability_phase_junctions': {'phase': 'special_ability_phases'},
    'special_ability_phases': {'imbue_contact': 'special_ability_phases'},
    'special_ability_phase_stat_effects': {'stat': 'modifiable_unit_stats'},
    'unit_purchasable_effect_sets': {'purchasable_effect': 'unit_purchasable_effects'},
    'unit_purchasable_effects': {'effect_bundle': 'effect_bundles', 'cost': 'resource_costs',
                                 'category': 'unit_purchasable_effects_categories',
                                 'pre_requisite_set': 'unit_purchasable_effect_prerequisite_sets'},
}
CHILDREN = {
    'unit_variants': ('land_units', 'unit'),
    'land_units_to_extra_engines': ('land_units', 'land_unit'),
    'land_units_to_unit_abilites_junctions': ('land_units', 'land_unit'),
    'unit_attributes_to_groups_junctions': ('unit_attributes_groups', 'attribute_group'),
    'unit_missile_weapon_junctions': ('main_units', 'unit'),
    'unit_purchasable_effect_sets': ('main_units', 'unit'),
    'missile_weapons_to_projectiles': ('missile_weapons', 'missile_weapon'),
    # Passive abilities need not have a special-ability record.
    'unit_special_abilities': ('unit_abilities', 'key'),
    'special_ability_to_special_ability_phase_junctions': ('unit_special_abilities', 'special_ability'),
    'special_ability_phase_stat_effects': ('special_ability_phases', 'phase'),
}
POTENTIAL = {
    'main_units': ('melee_cp', 'missile_cp'),
    'unit_special_abilities': ('additional_melee_cp', 'additional_missile_cp'),
    'unit_stats_land_experience_bonuses': ('additional_melee_cp', 'additional_missile_cp'),
}
REQUIRED = {
    'main_units': ('caste', 'land_unit', 'ui_unit_group_land'),
    'land_units': ('primary_melee_weapon', 'man_entity', 'class', 'category', 'armour', 'shield', 'spacing'),
    'mounts': ('entity', 'variant', 'animation'),
    'unit_variants': ('variant',),
    'land_units_to_extra_engines': ('battle_engine',),
    'battlefield_engines': ('battle_entity',),
    'unit_missile_weapon_junctions': ('missile_weapon',),
    'missile_weapons': ('default_projectile',),
    'missile_weapons_to_projectiles': ('projectile',),
    'projectile_shrapnels': ('projectile',),
    'land_units_to_unit_abilites_junctions': ('ability',),
    'unit_purchasable_effect_sets': ('purchasable_effect',),
    'unit_attributes_to_groups_junctions': ('attribute',),
    'special_ability_to_special_ability_phase_junctions': ('phase',),
    'campaign_map_attrition_unit_immunities': ('attrition',),
    'unit_set_to_unit_junctions': ('unit_set',),
    'effect_bonus_value_unit_record_junctions': ('effect', 'bonus_value_id'),
    'effect_bonus_value_missile_weapon_junctions': ('effect', 'bonus_value_id'),
    'ui_unit_bullet_point_unit_overrides': ('bullet_point',),
}
TABLES = {t + '_tables' for t in set(LINKS) | set(CHILDREN) | set(POTENTIAL) |
          {target for links in LINKS.values() for target in links.values()}}
VMD_ROOT = 'variantmeshes\\variantmeshdefinitions\\'
VMD_EXT = '.variantmeshdefinition'
MODELS = ('.wsmodel', '.rigid_model_v2')
STOCK_PACK = re.compile(r'(?:variants|models)(?:\d+|_other|_bl)?\.pack', re.I)


def is_appearance(name):
    return name.endswith(VMD_EXT)


def _potential_error(table, row):
    # The WH3 schema specifically identifies negative combat potential as
    # a startup failure. Zero is normal, especially for non-ranged units.
    for field in POTENTIAL.get(table, ()):
        value = row.get(field, 0)
        if not math.isfinite(value) or value < 0:
            return f'战力值异常 {field} = {value}'


def invalid_value(table, row):
    """Check the effective source record, not arbitrary zero/negative values."""
    error = _potential_error(table, row)
    if error:
        return error
    for field, value in row.items():
        if isinstance(value, float) and not math.isfinite(value):
            return f'数值不是有限数 {field} = {value}'
        if isinstance(value, str) and '\0' in value:
            return f'{field} 含空字符'
    for field in REQUIRED.get(table, ()):
        if not row.get(field):
            return f'必要字段 {field} 为空'
    if table == 'main_units':
        if row['num_men'] <= 0:
            return f"部队人数异常 num_men = {row['num_men']}"
        for field in ('recruitment_cost', 'upkeep_cost'):
            if row[field] < 0:
                return f'费用异常 {field} = {row[field]}'
    if table == 'land_units':
        for field in ('num_mounts', 'num_engines'):
            if row.get(field, 0) < 0:
                return f'数量异常 {field} = {row[field]}'
        if row.get('rank_depth', 1) <= 0:
            return '队列纵深 rank_depth 必须大于 0'
    if table in ('variants', 'battlefield_engines') and row.get('scale', 1) <= 0:
        return f"模型缩放异常 scale = {row['scale']}"
    if table == 'projectiles' and row.get('is_grapple'):  # older projectile schema (v46)
        return '旧版投射物启用了 is_grapple'


def _asset_key(name):
    name = name.strip().replace('/', '\\').casefold().removeprefix(VMD_ROOT).removesuffix(VMD_EXT)
    return name.strip('\\')


def _appearance_links(data):
    # Game definitions can contain unbalanced tags. Inspect explicit asset
    # attributes only. No entity expansion, external XML or filesystem access.
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        text = data.decode('utf-16', 'replace')
    elif data[1:2] == b'\0':
        text = data.decode('utf-16-le', 'replace')
    else:
        text = data.decode('utf-8-sig', 'replace')
    text = text.casefold()
    refs, models = set(), set()
    found = False
    for i, part in enumerate(text.split('<!--')):
        if i:
            part = part.partition('-->')[-1]
        for tag in re.finditer(r'<variant_mesh(?:_reference)?\b([^<>]*)>', part):
            found = True
            for field, value in re.findall(r"""\b(model|definition)\s*=\s*["']([^"']+)["']""", tag[1]):
                value = value.strip().replace('/', '\\')
                if field == 'definition' and value.endswith(VMD_EXT):
                    refs.add(_asset_key(value))
                elif field == 'model' and value.endswith(MODELS):
                    norm = re.sub(r'\\+', r'\\', value).lstrip('\\')
                    while norm.startswith('.\\'):
                        norm = norm[2:]
                    models.add(norm)
    return (sorted(refs), models) if found else None


# Only these chains imply recursion. A summoned unit using a shared ability,
# for example, can legitimately lead back to a previously visited record.
CHAIN = {'projectiles': 'explosion_type', 'projectiles_explosions': 'shrapnel',
         'projectile_shrapnels': 'projectile', 'battle_vortexs': 'subsequent_vortex',
         'unit_special_abilities': 'parent_ability', 'unit_abilities': 'overpower_option'}


_STOCK_ASSETS_CACHE = {}


def _read_stock_assets(game):
    data_dir = Path(game) / 'data'
    packs = sorted(p for p in data_dir.glob('*.pack') if STOCK_PACK.fullmatch(p.name))
    stamps = []
    valid_packs = []
    for path in packs:
        try:
            with path.open('rb') as stream:
                header = stream.read(8)
            if len(header) != 8 or header[:4] != b'PFH5' or (header[4] & 7) not in (1, 2):
                continue
            st = path.stat()
            stamps.append((path.name.casefold(), st.st_size, st.st_mtime_ns))
            valid_packs.append(path)
        except OSError:
            continue
    cache_key = (str(data_dir.resolve()).casefold(), tuple(stamps))
    cached = _STOCK_ASSETS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    stock, models = set(), {}

    def index(name, size):
        name = name.casefold()
        if is_appearance(name) and size:
            stock.add(_asset_key(name))
        elif name.endswith(MODELS):
            models.setdefault(name, bool(size))

    for path in valid_packs:
        read_pack(path, lambda _: False, mod_scan=True, index_entry=index)
    result = (frozenset(stock), models)
    if len(_STOCK_ASSETS_CACHE) >= 8:
        _STOCK_ASSETS_CACHE.clear()
    _STOCK_ASSETS_CACHE[cache_key] = result
    return result


class UnitSafety:
    """One read-only index for an entire preview. Add enabled packs first, CA last."""

    def __init__(self):
        self.catalog = defaultdict(list)
        self.records = {}
        self.sources = {}
        self.children = defaultdict(list)
        self.conflicts = {}
        self.warnings = []
        self._stock = set()
        self._assets = {}
        self._models = {}
        self._verified_assets = set()
        self._verified = set()

    def add_asset(self, name, data):
        key = _asset_key(name)
        if key not in self._assets:
            self._assets[key] = _appearance_links(data)

    def add_models(self, models):
        for path, present in models.items():
            self._models.setdefault(path, present)

    def stock_assets(self, game):
        stock, models = _read_stock_assets(game)
        self._stock.update(stock)
        for path, present in models.items():
            self._models.setdefault(path, present)

    def add(self, table, version, rows, source=''):
        name = table.removesuffix('_tables')
        fields = fields_of(table, version)
        keys = [f['name'] for f in fields if f.get('is_key')]
        if not keys:
            raise ValueError(f'{table} v{version} 缺少主键，无法核对引用')
        required = [f['name'] for f in fields if f['name'] in LINKS.get(name, {})
                    and f['type'].startswith('String')]
        for row in rows:
            key = row[keys[0]] if len(keys) == 1 else tuple(row[k] for k in keys)
            node = name, key
            if not source and name == 'variants' and row.get('variant_filename'):
                # The base game also uses special variants outside variants.pack.
                self._stock.add(_asset_key(row['variant_filename']))
            if node in self.records:
                old = self.records[node]
                if source and source == self.sources.get(node) and old != row:
                    self.conflicts[node] = f'{source} 内 {name} 主键 {key} 对应多条不同记录'
                if name == 'unit_missile_weapon_junctions' and old['unit'] != row['unit']:
                    for unit in (old['unit'], row['unit']):
                        self.conflicts['main_units', unit] = f'远程武器编号 {key} 指向不同兵种'
                continue
            self.records[node] = row
            for field in required:
                if not row[field].strip():
                    self.conflicts[node] = f'{source or "原版"} / {name}({key}) 必要字段 {field} 为空'
                    break
            if name in CHILDREN:
                parent, field = CHILDREN[name]
                self.children[parent, row[field]].append(node)
            if source:
                self.sources[node] = source
                # These risks exist in the enabled source even without a copy.
                error = _potential_error(name, row)
                if name == 'projectiles' and row.get('is_grapple'):
                    error = invalid_value(name, row)
                if error:
                    self.warnings.append(f'{source} / {name}({key})  {error}')

    def _appearance_error(self, node, row):
        filename = row.get('variant_filename')
        if not filename:
            if node not in self.sources:  # native dummy / scripted appearance
                return
            filename = row['variant_name']
        key = _asset_key(filename)
        if not key or re.search(r'(^|\\)\.\.?($|\\)|:', key):
            return f'外观文件名异常 {filename}'
        stack, active = [(key, False)], set()
        while stack:
            current, finished = stack.pop()
            if finished:
                active.remove(current)
                self._verified_assets.add(current)
                continue
            if current in self._verified_assets:
                continue
            if current in active:
                return f'外观文件循环引用 {current}{VMD_EXT}'
            if current not in self._assets:
                if current not in self._stock:
                    return f'缺少外观文件 {current}{VMD_EXT}，请检查素材包是否启用'
                continue
            links = self._assets[current]
            if links is None:
                return f'外观文件为空或不是有效定义 {current}{VMD_EXT}'
            refs, models = links
            # Empty slots, null placeholders and some optional ornaments are
            # normal. Reject only a definition with no resolvable model at all.
            if not refs and models and not any(self._models.get(path) for path in models):
                return f'外观 {current}{VMD_EXT} 的模型均缺失，含 {min(models)}'
            active.add(current)
            stack.append((current, True))
            stack.extend((ref, False) for ref in reversed(refs))

    def reason(self, unit):
        """Return one actionable reason. Shared, verified dependencies are cached."""
        return self.reason_for('main_units', unit)

    def reason_for(self, table, key):
        if (table, key) not in self.records:
            return f'缺少 {table} 记录 {key}'
        queue = deque([(table, key)])
        seen, chains = set(), {}
        while queue:
            node = queue.popleft()
            if node in seen or node in self._verified:
                continue
            seen.add(node)
            if node in self.conflicts:
                return self.conflicts[node]
            name, key = node
            row = self.records[node]
            if name == 'land_units' and not any(
                    child[0] == 'unit_variants' and not self.records[child]['faction']
                    for child in self.children.get(node, ())):
                return f'缺少默认外观 unit_variants.unit = {key}'
            error = invalid_value(name, row)
            if not error and name == 'variants':
                error = self._appearance_error(node, row)
            if error:
                return f'{self.sources.get(node, "原版")} / {name}({key})  {error}'
            for field, target in LINKS.get(name, {}).items():
                value = row.get(field)
                if value is None or value == '':
                    continue
                linked = target, value
                if linked not in self.records:
                    return (f'{self.sources.get(node, "原版")} / {name}({key}).{field} '
                            f'缺少 {target} 记录 {value}')
                if CHAIN.get(name) == field:
                    chains[node] = linked
                queue.append(linked)
            queue.extend(self.children.get(node, ()))
        # Consume each chain once, so even a very long malformed chain is linear.
        while chains:
            start = next(iter(chains))
            path = set()
            while start in chains:
                path.add(start)
                start = chains.pop(start)
                if start in path:
                    return f'{start[0]}({start[1]}) 的 {CHAIN[start[0]]} 存在循环引用'
        self._verified.update(seen)
