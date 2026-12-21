"""Build the self-contained campaign drawer; no writes to the game directory."""
import json
import math
from pathlib import Path
import re
import struct
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zlib
from attributes import ATTRIBUTES, NEGATIVE, PANEL_SCOPES, SCOPE_CORRECTIONS, panel_agent_ai_rows, templates, validate_value
from trainer_core import GAME, Options, EFFECTS, OUTPUT, REFERENCE, VERSION, build, sha, atomic_write, PACK_NAME
from trainer_core import MARKER, MARKER_FILE, allocate_ability_id, native_ability_ids
from database import encode, decode, fields_of, table_version
from friendly_fire_addon import friendly_fire_entries
from game_compat import MANIFEST, addon_record, check_startup_tables, database_digest, game_version, make_manifest, manifest_addons, table_fingerprints, seal_manifest, ui_file_fingerprints
from general_data import FLAGS as GENERAL_FLAGS, USES as GENERAL_USES, SOURCE_TABLES as GENERAL_TABLES, general_data
from pack_io import db_header, read_pack, read_pack_bytes, write_pack
from shop_addon import SHOP_FILENAME
from siege_supply_addon import DEFAULT_SIEGE_SUPPLY_RATE, siege_supply_entries
from skill_data import SOURCE_TABLES as SKILL_TABLES, skill_data
from trait_data import SOURCE_TABLES as TRAIT_TABLES, negative_traits
from faction_data import SOURCE_TABLES as FACTION_TABLES, faction_files
from army_refresh import SOURCE_TABLES as ARMY_TABLES, army_refresh
from ballistic_addon import BALLISTIC_FILENAME
from ui_engine import FONT_SIZES, on_screen

ROOT = Path(__file__).parent

# Design colours as seen on screen; on_screen() converts them to template values
# that survive the engine's colour lift. Neutral near-black surfaces, near-white
# text and one gold accent: solid gold is an action, a gold tint is "in effect".
DESIGN = {
    'Background': '#141517',
    'Side': '#0F1012',
    'Surface': '#1B1C1F',
    'Raise': '#232428',
    'Hover': '#2B2D33',
    'Divider': '#26292E',
    'Line': '#3A3D44',
    'LineStrong': '#4A4E57',
    'TextMain': '#F2F1EC',
    'Muted': '#A6A49C',
    'Hint': '#8C8B85',    # small secondary text: 4.5:1 on cards and gold rows
    'Quiet': '#6F6E69',   # disabled text only
    'Accent': '#E6B45A',
    'AccentInk': '#FFD98A',
    'AccentFill': '#2A2419',
    'AccentLine': '#B28C4B',
    'PrimaryInk': '#1B1207',
    'Danger': '#FF8F85',
    'DangerFill': '#33201E',
    'DangerLine': '#8A443D',
    'DangerSolid': '#A3463E',
    'Ok': '#7EE0A4',
}
# Kept for callers that still name the old tokens.
DESIGN['Copper'] = DESIGN['Line']
DESIGN['SelFill'] = DESIGN['AccentFill']
DESIGN['SelFillBg'] = DESIGN['AccentFill']
DESIGN['SelLine'] = DESIGN['AccentLine']
DESIGN['Teal'] = DESIGN['AccentLine']
DESIGN['Primary'] = DESIGN['Accent']
DESIGN['PrimaryLine'] = DESIGN['Accent']


def _mix(colour, other, amount):
    a, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5)), (int(other[i:i + 2], 16) for i in (1, 3, 5))
    return '#%02X%02X%02X' % tuple(int(round(x + (y - x) * amount)) for x, y in zip(a, b))


PALETTE = {name: on_screen(colour) for name, colour in DESIGN.items()}


def _small(size):
    """Fallback font for panel.lua's text fitting; None when nothing smaller is verified."""
    index = FONT_SIZES.index(size)
    return FONT_SIZES[index - 1] if index else None


# Button states: (fill, text, border, shape). Borderless buttons are filled with
# the surface under them rather than relying on transparency, so nothing about
# hit testing depends on how the engine treats image alpha. Every base state
# gets a hover and a down variant that the state transitions fade into.
_BUTTON_BASE = {
    'active': ('Raise', 'TextMain', 'Line', 'box'),
    'selected': ('AccentFill', 'AccentInk', 'AccentLine', 'pill'),
    'enabled': ('AccentFill', 'AccentInk', 'AccentLine', 'box'),
    'accent': ('Accent', 'PrimaryInk', 'Accent', 'box'),
    'danger': ('DangerFill', 'Danger', 'DangerLine', 'box'),
    'danger_solid': ('DangerSolid', 'TextMain', 'Danger', 'box'),
    'ghost': ('Side', 'Muted', None, 'pill'),
    'ghost_page': ('Background', 'Muted', None, 'box'),
    'ghost_card': ('Surface', 'Muted', None, 'box'),
    'ghost_lit': ('AccentFill', 'Muted', None, 'box'),
    'star': ('Surface', 'Accent', None, 'box'),
    'star_lit': ('AccentFill', 'Accent', None, 'box'),
    'chip': ('Raise', 'TextMain', 'Line', 'pill'),
    'chip_on': ('AccentFill', 'AccentInk', 'AccentLine', 'pill'),
    'inactive': ('Surface', 'Quiet', 'Divider', 'box'),
}


def _variant_names(state):
    """Names of the hover and pressed variants of a base state."""
    if state == 'active':
        return 'hover', 'down'
    return state + '_hover', state + '_down'


def _button_states():
    states = {}
    for state, (fill, text, border, shape) in _BUTTON_BASE.items():
        states[state] = (PALETTE[fill], PALETTE[text], PALETTE[border] if border else None, shape)
        if state == 'inactive':
            continue
        hover, down = _variant_names(state)
        lighter = _mix(DESIGN[fill], '#FFFFFF', 0.08)
        darker = _mix(DESIGN[fill], '#000000', 0.12)
        edge = _mix(DESIGN[border], '#FFFFFF', 0.18) if border else None
        states[hover] = (on_screen(lighter), PALETTE[text], on_screen(edge) if edge else None, shape)
        states[down] = (on_screen(darker), PALETTE[text], PALETTE[border] if border else None, shape)
    return states


BUTTON_FONT = 12
BUTTON_STATES = _button_states()
BUTTON_FONTS = {k: BUTTON_FONT for k in BUTTON_STATES}
# Transitions between a base state and its variants: (from, to, event index, ms).
# Event indices follow the native button templates: 0 mouse on, 1 mouse off,
# 2 press, 3 release.
TRANSITION_MASK = '64'   # colour only; shapes stay put


def button_transitions():
    result = {}
    for state in _BUTTON_BASE:
        if state == 'inactive':
            continue
        hover, down = _variant_names(state)
        result[state] = [(None, hover, '120')]
        result[hover] = [('1', state, '160'), ('2', down, '60')]
        result[down] = [('1', state, '160'), ('3', hover, '100')]
    return result


# Card states: (fill, border, text). The panel background is the frame image
# tinted with the hairline colour; dots and dividers are plain fills.
CARD_STATES = {
    'active': (PALETTE['Surface'], PALETTE['Divider'], PALETTE['TextMain']),
    'panel_bg': (PALETTE['Background'], None, PALETTE['TextMain']),
    'rail_bg': (PALETTE['Side'], None, PALETTE['Muted']),
    'raise': (PALETTE['Raise'], PALETTE['LineStrong'], PALETTE['TextMain']),
    'enabled': (PALETTE['AccentFill'], PALETTE['AccentLine'], PALETTE['AccentInk']),
    'accent': (PALETTE['AccentFill'], PALETTE['AccentLine'], PALETTE['AccentInk']),
    'logo': (PALETTE['Side'], None, PALETTE['Accent']),
    'divider': (PALETTE['Divider'], None, PALETTE['Quiet']),
    'ok_dot': (PALETTE['Ok'], None, PALETTE['Ok']),
    'danger_dot': (PALETTE['Danger'], None, PALETTE['Danger']),
    'busy_dot': (PALETTE['Accent'], None, PALETTE['Accent']),
}
PLAIN_CARDS = {'divider': 'solid', 'ok_dot': 'dot', 'danger_dot': 'dot', 'busy_dot': 'dot'}
CARD_FONT = 12

# Label states: (text colour, font px at 100%, alignment). Only the verified
# even sizes; odd sizes collapse to a fallback font that ignores the UI scale.
_LABEL_BASE = {
    'active': (PALETTE['TextMain'], '14', 'Left'),
    'body': (PALETTE['TextMain'], '12', 'Left'),
    'title': (PALETTE['TextMain'], '16', 'Left'),
    'title_center': (PALETTE['TextMain'], '14', 'Center'),
    'value': (PALETTE['AccentInk'], '18', 'Left'),
    'section': (PALETTE['Muted'], '12', 'Left'),
    'muted': (PALETTE['Muted'], '12', 'Left'),
    'quiet': (PALETTE['Hint'], '12', 'Left'),
    'quiet_right': (PALETTE['Hint'], '12', 'Right'),
    'quiet_center': (PALETTE['Hint'], '12', 'Center'),
    'accent': (PALETTE['AccentInk'], '14', 'Left'),
    'accent_center': (PALETTE['AccentInk'], '12', 'Center'),
    'accent_right': (PALETTE['AccentInk'], '14', 'Right'),
    'center': (PALETTE['TextMain'], '14', 'Center'),
    'ok': (PALETTE['Ok'], '12', 'Left'),
    'danger': (PALETTE['Danger'], '12', 'Left'),
    'danger_right': (PALETTE['Danger'], '14', 'Right'),
}
LABEL_STATES = dict(_LABEL_BASE)
LABEL_STATES.update({
    k + '_sm': (c, str(_small(int(s))), a) for k, (c, s, a) in _LABEL_BASE.items() if _small(int(s))
})
# Calibration probe: panel.lua expects exactly 14px for its 100% reference.
LABEL_STATES['probe'] = (PALETTE['TextMain'], '14', 'Left')
LABEL_STATES['hint'] = (PALETTE['Hint'], '12', 'Left')

HINTS = {
    'vigour': '不累积疲劳，开战后清除开局疲劳',
    'unbreakable': '全军战斗永不白旗溃散',
    'vanguard': '全军获得先锋部署。进攻有城墙的城镇时暂停此加成，保留兵种原生先锋部署。',
    'attrition': '全军免疫战役非战斗损耗',
    'foreign_replenishment': '非己方领土也可补员',
    'replenishment_cap': '突破每回合补员速率上限',
    'chainsword': '击杀越多近战越强的被动',
}


def ui_font_table():
    """Font size (px at 100% UI scale) of every template state, for panel.lua."""
    return {
        'label': {k: int(v[1]) for k, v in LABEL_STATES.items()},
        'button': dict(BUTTON_FONTS),
        'card': {k: CARD_FONT for k in CARD_STATES},
    }


def mock_font_lua():
    """Lua snippet giving tests/runtime_mock.lua the same font table."""
    return 'UI_FONT_TABLE = ' + lua(ui_font_table())


def encode_png(width, height, pixel):
    """RGBA PNG from pixel(x, y) -> (r, g, b, a), stdlib only."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend(pixel(x, y))
        rows.append(bytes(row))
    raw = b''.join(rows)

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def _clamp(value):
    return max(0.0, min(1.0, value))


def _edge_depth(x, y, size, radius):
    """Distance of a pixel centre inside a square with rounded corners (negative outside)."""
    half = size / 2
    qx, qy = abs(x + 0.5 - half) - (half - radius), abs(y + 0.5 - half) - (half - radius)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return -(outside + inside - radius)


PANEL_RADIUS = 10.0


def make_box_png(size=32, radius=6.0):
    """White 9-slice fill with rounded corners; the template colour tints it."""
    def pixel(x, y):
        return 255, 255, 255, int(round(_clamp(_edge_depth(x, y, size, radius) + 0.5) * 255))
    return encode_png(size, size, pixel)


def make_edge_png(size=32, radius=6.0, thickness=1.0):
    """White 9-slice outline matching make_box_png."""
    def pixel(x, y):
        depth = _edge_depth(x, y, size, radius)
        return 255, 255, 255, int(round(_clamp(depth + 0.5) * _clamp(thickness - depth + 0.5) * 255))
    return encode_png(size, size, pixel)


def make_solid_png():
    """Plain white with no corners, for hairlines that must stay thin."""
    return encode_png(4, 4, lambda x, y: (255, 255, 255, 255))


def make_dot_png(size=16):
    def pixel(x, y):
        distance = math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2)
        return 255, 255, 255, int(round(_clamp(size / 2 - distance + 0.5) * 255))
    return encode_png(size, size, pixel)


# Every image is a white mask tinted by its template colour: that is the path
# the colour measurements cover, so the palette holds for the frame too.
UI_IMAGES = {
    'box': make_box_png, 'edge': make_edge_png,
    'pill': lambda: make_box_png(32, 11.0), 'pill_edge': lambda: make_edge_png(32, 11.0),
    'solid': make_solid_png, 'dot': make_dot_png,
    'panel': lambda: make_box_png(64, PANEL_RADIUS), 'frame': lambda: make_edge_png(64, PANEL_RADIUS),
}
# Margins of the 9-slice images; the engine scales them with the UI scale, so a
# component smaller than twice the margin breaks up (see ui_engine.py).
UI_MARGINS = {'box': 8, 'edge': 8, 'pill': 11, 'pill_edge': 11, 'panel': 20, 'frame': 20}
BUTTON_IMAGES = ('box', 'edge', 'pill', 'pill_edge')
CARD_IMAGES = ('box', 'edge', 'panel', 'frame', 'solid', 'dot')


def _state_layers(kind, state):
    """(image, colour) stack and text settings of one template state."""
    if kind == 'button':
        fill, text, border, shape = BUTTON_STATES[state]
        layers = [(shape, fill)] + ([(shape + '_edge' if shape == 'pill' else 'edge', border)] if border else [])
        return layers, text, str(BUTTON_FONTS[state]), 'Center'
    fill, border, text = CARD_STATES[state]
    if state == 'panel_bg':
        layers = [('panel', fill), ('frame', PALETTE['Line'])]
    elif state in PLAIN_CARDS:
        layers = [(PLAIN_CARDS[state], fill)]
    else:
        layers = [('box', fill)] + ([('edge', border)] if border else [])
    return layers, text, str(CARD_FONT), 'Center'


def ui_template(kind):
    """Layout with 9-slice surfaces, multi-state typography and hover transitions."""
    def guid(name):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, 'wh3pt/' + kind + '/' + name)).upper()

    layout = ET.Element('layout', version='142', comment='WH3 DawnTrainer UI', precache_condition='')
    hierarchy = ET.SubElement(layout, 'hierarchy')
    root = ET.SubElement(hierarchy, 'root', this=guid('root'))
    ET.SubElement(root, kind, this=guid(kind))
    components = ET.SubElement(layout, 'components')
    images = {'button': BUTTON_IMAGES, 'card': CARD_IMAGES}.get(kind, ())
    transitions = button_transitions() if kind == 'button' else {}
    for name in ['root', kind]:
        node = ET.SubElement(
            components, name, this=guid(name), id=name, uniqueguid=guid(name),
            currentstate=guid(name + 'active'), defaultstate=guid(name + 'active'),
            priority='100', tooltipslocalised='true',
        )
        is_target = name == kind
        if is_target and kind == 'button':
            cb = ET.SubElement(node, 'callbackwithcontextlist')
            ET.SubElement(cb, 'callback_with_context', callback_id='Button')
        if is_target and images:
            block = ET.SubElement(node, 'componentimages')
            for image in images:
                ET.SubElement(
                    block, 'component_image', this=guid(image), uniqueguid=guid(image),
                    imagepath='ui/wh3pt/' + image + '.png',
                )
        states = ET.SubElement(node, 'states')
        if is_target and kind == 'button':
            state_names = list(BUTTON_STATES)
        elif is_target and kind == 'card':
            state_names = list(CARD_STATES)
        elif is_target and kind == 'label':
            state_names = list(LABEL_STATES)
        else:
            state_names = ['active']
        for state in state_names:
            attrs = dict(
                this=guid(name + state), uniqueguid=guid(name + state),
                name=state, width='200', height='32',
                # The panel and modal raise overlays take the mouse; ordinary row cards let drags pass through.
                interactive=str(is_target and (kind == 'button' or state in ('panel_bg', 'raise'))).lower(),
            )
            if state == 'inactive':
                attrs['disabled'] = 'true'
            st = ET.SubElement(states, state, **attrs)
            if is_target and kind in ('button', 'card'):
                layers, text_colour, font_size, halign = _state_layers(kind, state)
                metrics = ET.SubElement(st, 'imagemetrics')
                for image, colour in layers:
                    extra = {}
                    if image in UI_MARGINS:
                        extra = dict(tile='true', margin='%.2f,%.2f,%.2f,%.2f' % ((UI_MARGINS[image],) * 4))
                    ET.SubElement(
                        metrics, 'image', this=guid('image_' + image + '_' + state),
                        uniqueguid=guid('image_' + image + '_' + state),
                        componentimage=guid(image), width='200', height='32',
                        dockpoint='Center', canresizewidth='true', canresizeheight='true',
                        colour=colour, **extra,
                    )
                if state in transitions:
                    tmap = ET.SubElement(st, 'transitionmap')
                    for index, target, ms in transitions[state]:
                        t_attrs = dict(transition_m_target_state=guid(name + target),
                                       transition_m_transition_time=ms,
                                       transition_m_interpolation_property_mask=TRANSITION_MASK)
                        if index is not None:
                            t_attrs['index'] = index
                        ET.SubElement(tmap, 'transition', **t_attrs)
            elif is_target and kind == 'label':
                text_colour, font_size, halign = LABEL_STATES[state]
            else:
                text_colour, font_size, halign = PALETTE['TextMain'], '14', 'Left'
            # Never split: a long line must reach the truncation in panel.lua, not wrap.
            ET.SubElement(
                st, 'component_text', text='', textvalign='Center',
                texthalign=halign, texthbehaviour='Never split',
                font_m_size=font_size, font_m_colour=text_colour, font_m_leading='2', fontcat_name='body_14',
            )
    return ET.tostring(layout, encoding='utf-8', xml_declaration=True)


def _lua_escape_char(match):
    ch = match.group(0)
    if ch == '\\':
        return '\\\\'
    if ch == '"':
        return '\\"'
    if ch == '\n':
        return '\\n'
    if ch == '\r':
        return '\\r'
    if ch == '\t':
        return '\\t'
    return f'\\{ord(ch):03d}'


_LUA_ESCAPE_RE = re.compile(r'[\x00-\x1f\x7f"\\]')


def lua(value):
    if value is None:
        return 'nil'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f'Lua 不支持非有限数值：{value}')
        return repr(value)
    if isinstance(value, str):
        return '"' + _LUA_ESCAPE_RE.sub(_lua_escape_char, value) + '"'
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: (isinstance(k, str), k))
        return '{' + ','.join('[' + lua(k) + ']=' + lua(value[k]) for k in keys if value[k] is not None) + '}'
    if isinstance(value, (list, tuple)):
        return '{' + ','.join(map(lua, value)) + '}'
    raise TypeError(f'无法序列化为 Lua 字面量：{type(value).__name__}')


def _unpack(payload):
    return read_pack_bytes(payload)


def icon_template():
    root = ET.fromstring(ui_template('button'))
    # A single untinted image, with native hover/tooltip hit testing.
    for state in root.findall('components/button/states/*'):
        metrics = state.find('imagemetrics')
        if metrics is not None:
            for image in list(metrics)[1:]:
                metrics.remove(image)
            for image in metrics:
                image.attrib.pop('margin', None)
                image.attrib.pop('tile', None)
                image.set('colour', '#FFFFFFFF')
        state.set('interactive', 'true')
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def enemy_summons(game):
    """What the battle script stops on the enemy side. A transformation is the caster itself."""
    rows = [row for data in read_pack(Path(game) / 'data/db.pack', lambda n: n.startswith('db\\unit_special_abilities_tables\\')).values()
            for row in decode('unit_special_abilities_tables', data)[1]]
    summons = [r for r in rows if r['spawned_unit'] and not r['spawn_is_transformation']]
    return dict(passives={r['key']: True for r in summons if r['passive']},
                units={r['spawned_unit']: True for r in summons})


def general_tables(game):
    """A table the build cannot read costs the commander precision, never the Pack."""
    try:
        return general_data(game)
    except Exception:
        return {'flags': GENERAL_FLAGS, 'uses': list(GENERAL_USES), 'units': {}, 'abilities': {}}


def skill_tables(game, warnings=None):
    """Pause automatic skill changes when mutual exclusions cannot be verified."""
    try:
        return skill_data(game)
    except Exception as exc:
        if warnings is not None:
            warnings.append(f'技能互斥表读取失败，自动加点和技能点调整已暂停：{exc}')
        return {'complete': False, 'exclusive': {}, 'useless': {}}


def trait_tables(game):
    """Unreadable trait tables degrade clean_traits gracefully without breaking builds."""
    try:
        return negative_traits(game)
    except Exception:
        return {'negative': {}}


# Modules that stop shots hurting friends: the commander's shooters start out relying on that.
FRIENDLY_FIRE_ADDONS = {'ballistic', 'friendly_fire'}

PANEL_LUA_FILES = (
    'mod_catalog.lua', 'buff_link.lua', 'buffs.lua', 'manual_battle.lua', 'target_actions.lua', 'mortarchs.lua',
    'town_tiers.lua', 'auto_upgrade.lua', 'auto_skills.lua', 'teleport.lua', 'ancillaries.lua',
    'campaign_ops.lua', 'income.lua', 'profile.lua', 'preload.lua', 'group_frame.lua',
    'mod_list.lua', 'group_index.lua', 'character_spawn.lua', 'runtime_elites.lua', 'gear_scan.lua', 'elite_tabs.lua', 'kit.lua',
    'faction_mechanics.lua', 'faction_actions.lua', 'faction_view.lua', 'views.lua', 'panel.lua',
)

BATTLE_LUA_FILES = (
    'mod_catalog.lua', 'quick_charge.lua', 'buff_link.lua', 'battle_buffs.lua', 'general.lua', 'general_tactics.lua', 'battle.lua',
)


def ui_files(catalog, strategic=None, game=GAME, friendly_fire_off=False, siege_supply_rate=None, warnings=None, town_tiers=False, quick=None):
    """Everything in the pack that defines the look of the panel."""
    battle_buffs = [r for r in (strategic or {}).get('buffs', []) if r.get('attr') or r.get('ability')]
    files = {'script\\campaign\\mod\\wh3pt_panel.lua': (
        'local CATALOG = ' + lua(catalog) + '; local STRATEGIC = '
        + lua(dict(strategic or {'resources': [], 'units': [], 'ancillaries': []}, build={'trainer': VERSION, 'game': game_version(game) or ''})) + '\n'
        + ('STRATEGIC.town_tiers = STRATEGIC.town_tiers or {}; STRATEGIC.town_tiers.installed = true\n' if town_tiers else '')
        + 'local UI_FONTS = ' + lua(ui_font_table()) + '\n'
        + 'local SKILL_DATA = ' + lua(skill_tables(game, warnings)) + '\n'
        + 'local TRAIT_DATA = ' + lua(trait_tables(game)) + '\n'
        + '\n'.join((ROOT / 'ingame' / name).read_text(encoding='utf-8') for name in PANEL_LUA_FILES)
    ).encode('utf-8')}
    files['script\\battle\\mod\\wh3pt_battle.lua'] = (
        'local ENEMY_SUMMONS = ' + lua(enemy_summons(game)) + '\n'
        + 'local GENERAL_DATA = ' + lua(dict(general_tables(game), friendly_fire_off=friendly_fire_off,
                                             siege_supply_rate=siege_supply_rate, version=VERSION)) + '\n'
        + 'local BUFF_DATA = ' + lua(battle_buffs) + '\n'
        + 'local QUICK_DATA = ' + lua(quick or {}) + '\n'
        + '\n'.join((ROOT / 'ingame' / name).read_text(encoding='utf-8') for name in BATTLE_LUA_FILES)
    ).encode('utf-8')
    for name, make in UI_IMAGES.items():
        files['ui\\wh3pt\\' + name + '.png'] = make()
    for kind in ['button', 'label', 'card']:
        files['ui\\wh3pt\\' + kind + '.twui.xml'] = ui_template(kind)
    files['ui\\wh3pt\\icon.twui.xml'] = icon_template()
    files['ui\\wh3pt\\list.twui.xml'] = (ROOT / 'ingame/list.twui.xml').read_bytes()
    return files


def chieftain_ui(game, warnings=None):
    """Keep Tamurkhan's HUD and two panel bindings off cached pool-entry pointers."""
    cco = r'ui\cco\dlc25tamurkhan.cco'
    panel = r'ui\campaign ui\dlc25_tamurkhan_chieftains.twui.xml'
    data = Path(game) / 'data'
    try:
        rules = read_pack(data / 'ui.pack', lambda n: n == cco).get(cco, b'')
        layout = read_pack(data / 'ui3.pack', lambda n: n == panel).get(panel, b'')
    except (OSError, ValueError) as exc:
        if warnings is not None:
            warnings.append(f'无法读取塔木尔可酋长界面，已跳过界面适配：{exc}')
        return {}
    # A CCO match selects one branch. GetIfElse may evaluate both arguments,
    # including the stale native list. The trainer is disabled in multiplayer.
    anchor = b'  CanPurchaseMercenaryUnit(CcoCampaignRitual ritual)'
    numeric = (
        b'  Wh3ptAvailableCount(CcoMainUnitRecord unit)\r\n'
        b'  {\r\n'
        b'    unit\r\n'
        b'    | CampaignRoot.IsMultiplayer => Chieftains.MercenaryUnitFromMainUnit(unit).AvailableUnitCount\r\n'
        b'    | RoundFloat(ScriptObjectContext("wh3pt_chief_" + unit.Key).NumericValue)\r\n'
        b'  }\r\n\r\n'
    )
    lookup = b'Chieftains.MercenaryUnitFromMainUnit('
    count = b'merc.AvailableUnitCount'
    if rules.count(anchor) != 1 or any(
        blob.count(lookup) != expected or blob.count(count) != expected
        for blob, expected in ((rules, 1), (layout, 2))
    ):
        if warnings is not None:
            warnings.append('塔木尔可酋长界面结构已变化或缺失，已跳过精英预注册界面适配')
        return {}

    def patch(blob):
        return blob.replace(lookup, b'Chieftains.Wh3ptAvailableCount(').replace(count, b'merc')

    return {cco: patch(rules).replace(anchor, numeric + anchor), panel: patch(layout)}


def building_duplicate_ui(game, warnings=None):
    """Make province duplicate-building icons recognize wh3pt_x_* and wh3pt_m_* chains."""
    cco = r'ui\cco\buildings.cco'
    twuis = (
        (r'ui\campaign ui\building_construction_popup.twui.xml', 2),
        (r'ui\campaign ui\building_browser.twui.xml', 3),
        (r'ui\campaign ui\settlement_building_slot.twui.xml', 1),
    )
    data = Path(game) / 'data'
    try:
        rules = read_pack(data / 'ui.pack', lambda n: n == cco).get(cco, b'')
        layouts = read_pack(data / 'ui3.pack', lambda n, targets={p for p, _ in twuis}: n in targets)
    except (OSError, ValueError) as exc:
        if warnings is not None:
            warnings.append(f'无法读取建筑界面，已跳过行省重复建筑提示适配：{exc}')
        return {}
    anchor = b'\tExCurrentBuiltOrUnderConstructionBuildingLevelRecordContext\r\n'
    if rules.count(anchor) != 1 or not rules.endswith(b'\r\n}') or any(
        layouts.get(path, b'').count(b'IsRedundantDuplicate(') != expected
        for path, expected in twuis
    ):
        if warnings is not None:
            warnings.append('建筑界面结构已变化或缺失，已跳过行省重复建筑提示适配')
        return {}
    slot_helper = (
        b'\r\n\tExWh3ptMatchesBaseChain(String my_chain, String base_chain, String base_level, CcoCampaignSettlement target, CcoCampaignSettlement owner)\r\n'
        b'\t{\r\n'
        b'\t\t(other = ExCurrentBuiltOrUnderConstructionBuildingLevelRecordContext) =>\r\n'
        b'\t\t{\r\n'
        b'\t\t\tIsDismantling == false\r\n'
        b'\t\t\t\t&& IsContextValid(other)\r\n'
        b'\t\t\t\t&& other.BuildingChainRecordContext.Key != my_chain\r\n'
        b'\t\t\t\t&& other.BuildingChainRecordContext.Key.Replace("wh3pt_x_", "").Replace("wh3pt_m_", "") == base_chain\r\n'
        b'\t\t\t\t&& (\r\n'
        b'\t\t\t\t\towner == target\r\n'
        b'\t\t\t\t\t|| DatabaseRecordContext(\r\n'
        b'\t\t\t\t\t\t"CcoBuildingLevelRecord",\r\n'
        b'\t\t\t\t\t\tGetIfElse(\r\n'
        b'\t\t\t\t\t\t\tother.Key.StartsWith("wh3pt_x_"),\r\n'
        b'\t\t\t\t\t\t\t"wh3pt_x_" + base_level,\r\n'
        b'\t\t\t\t\t\t\tGetIfElse(\r\n'
        b'\t\t\t\t\t\t\t\tother.Key.StartsWith("wh3pt_m_"),\r\n'
        b'\t\t\t\t\t\t\t\t"wh3pt_m_" + base_level,\r\n'
        b'\t\t\t\t\t\t\t\tbase_level\r\n'
        b'\t\t\t\t\t\t\t)\r\n'
        b'\t\t\t\t\t\t)\r\n'
        b'\t\t\t\t\t).IsRedundantDuplicate(target)\r\n'
        b'\t\t\t\t)\r\n'
        b'\t\t}\r\n'
        b'\t}\r\n'
    )
    level_block = (
        b'\r\n\r\nCcoBuildingLevelRecord\r\n'
        b'{\r\n'
        b'\tWh3ptIsRedundantDuplicate(CcoCampaignSettlement settlement)\r\n'
        b'\t{\r\n'
        b'\t\t(my_chain = BuildingChainRecordContext.Key,\r\n'
        b'\t\t base_chain = my_chain.Replace("wh3pt_x_", "").Replace("wh3pt_m_", ""),\r\n'
        b'\t\t base_level = Key.Replace("wh3pt_x_", "").Replace("wh3pt_m_", "")) =>\r\n'
        b'\t\t{\r\n'
        b'\t\t\tIsRedundantDuplicate(settlement)\r\n'
        b'\t\t\t\t|| (\r\n'
        b'\t\t\t\t\tCampaignRoot.IsMultiplayer == false\r\n'
        b'\t\t\t\t\t&& IsContextValid(settlement)\r\n'
        b'\t\t\t\t\t&& IsContextValid(settlement.ProvinceContext)\r\n'
        b'\t\t\t\t\t&& settlement.ProvinceContext.SettlementList.Any(\r\n'
        b'\t\t\t\t\t\t(s) => IsContextValid(s.FactionContext)\r\n'
        b'\t\t\t\t\t\t\t&& s.FactionContext == settlement.FactionContext\r\n'
        b'\t\t\t\t\t\t\t&& s.BuildingSlotList.Any(\r\n'
        b'\t\t\t\t\t\t\t\t(slot) => slot.ExWh3ptMatchesBaseChain(my_chain, base_chain, base_level, settlement, s)\r\n'
        b'\t\t\t\t\t\t\t)\r\n'
        b'\t\t\t\t\t)\r\n'
        b'\t\t\t\t)\r\n'
        b'\t\t}\r\n'
        b'\t}\r\n'
        b'}\r\n'
    )
    patched = {cco: rules[:-1] + slot_helper + b'}' + level_block}
    for path, _ in twuis:
        patched[path] = layouts[path].replace(b'IsRedundantDuplicate(', b'Wh3ptIsRedundantDuplicate(')
    return patched


def merge_generated_tables(files):
    """Combine private rows in Pack order, without touching priority overrides or imported mods."""
    private = {'wh3pt_army', 'wh3pt_quick', 'wh3pt_buffs', 'wh3pt_runtime',
               'wh3pt_faction', 'wh3pt_income', 'wh3pt_slots', 'wh3pt_town_tiers'}
    groups, merged = {}, {}
    for name in sorted(files, key=str.lower):
        parts = name.split('\\')
        if len(parts) == 3 and parts[0] == 'db' and parts[2] in private:
            groups.setdefault(parts[1], []).append(name)
    for table, names in groups.items():
        if len(names) < 2:
            continue
        target = f'db\\{table}\\wh3pt_merged'
        if target in files:
            raise ValueError('重复的合并表：' + table)
        header, bodies, sources = None, [], []
        for name in names:
            data = files[name]
            _, count, start = db_header(data)
            if header is None:
                header = data[:start-4]
            if header != data[:start-4]:
                raise ValueError('合并表版本或表头不一致：' + table)
            bodies.append(data[start:])
            sources.append(dict(name=name, rows=count, sha256=sha(data)))
        total = sum(s['rows'] for s in sources)
        blob = header + struct.pack('<I', total) + b''.join(bodies)
        version, rows = decode(table, blob)
        keys = [f['name'] for f in fields_of(table, version) if f.get('is_key')]
        if not keys or len({tuple(row[k] for k in keys) for row in rows}) != total:
            raise ValueError('合并表缺少主键或存在重复键：' + table)
        for name in names:
            del files[name]
        files[target] = blob
        merged[target] = sources
    return merged


def build_ingame(game=GAME, addons=None, local_dir=None, workshop=None):
    local_dir = Path(local_dir) if local_dir else REFERENCE
    files, catalog, warnings, enabled_addons, addon_values = {}, [], [], [], {}
    refs = templates(local_dir, warnings)
    missing = [spec[0] for key, spec in ATTRIBUTES.items()
               if key not in refs and (spec[2] or (addons and addons.get(key)))]
    if missing:
        warnings.append('属性参考包缺失或无法读取，已使用内置数据：' + '、'.join(missing))
    for key, spec in ATTRIBUTES.items():
        label, effect, human, category, maximum, default, unit = spec
        # AI faction-wide changes require separate targeting; never apply them to the player.
        if not human:
            continue
        scope = refs[key][1][0]['effect_scope'] if key in refs else PANEL_SCOPES[key]
        catalog.append(dict(
            id=key, label=label, effect=effect, scope=SCOPE_CORRECTIONS.get(key, scope),
            group='部队' if category == '部队属性' else '战役', max=maximum,
            default=default, step=1 if key == 'recruitment' else 5,
            integer=key == 'recruitment', sign=-1 if key in NEGATIVE else 1, unit=unit,
        ))
        if key == 'health':
            catalog[-1]['hint'] = '仅领主与英雄生效'
        elif key == 'missile_damage':
            catalog[-1]['hint'] = '直击与破甲伤害，不含爆炸'
        elif key == 'movement':
            catalog[-1]['hint'] = '下回合生效，事务官不变'
    catalog.append(dict(
        id='barrier', label='全军护盾', effect='wh3_main_effect_battle_barrier_health_add',
        scope='faction_to_force_own', group='部队', min=1, max=50000,
        default=1000, step=200, integer=True, sign=1, unit='点',
        hint='全军获得可恢复魔屏护盾',
    ))
    # Resolve effect scopes from the inspected source instead of guessing them.
    basic = _unpack(build(game, Options(**{k: True for k in EFFECTS}), workshop=workshop, local_dir=local_dir)[0])
    basic_rows = [
        r for n, b in basic.items() if n.startswith('db\\campaign_difficulty_handicap')
        for r in decode('campaign_difficulty_handicap_effects_tables', b)[1]
    ]
    labels = dict(
        vigour='完美活力', unbreakable='不溃', vanguard='先锋部署', attrition='免疫损耗',
        foreign_replenishment='异地补员', replenishment_cap='解除补员限制',
    )
    for key, effect in EFFECTS.items():
        row = next(r for r in basic_rows if r['effect'] == effect)
        numeric = key == 'foreign_replenishment'
        catalog.append(dict(
            id=key, label=labels[key], effect=effect, scope=row['effect_scope'],
            group='特殊', max=500 if numeric else row['effect_value'],
            default=row['effect_value'], step=5, toggle=not numeric, sign=1,
            unit='%' if numeric else '', hint=HINTS.get(key, ''),
        ))
    chainsword_pack = local_dir / '@玩家部队buff链锯剑.pack'
    if not chainsword_pack.is_file():
        chainsword_pack = REFERENCE / '@玩家部队buff链锯剑.pack'
    cs_row = next(
        r for n, b in read_pack(chainsword_pack).items() if n.startswith('db\\')
        for r in decode(n.split('\\')[1], b)[1]
    )
    catalog.append(dict(
        id='chainsword', label='链锯剑神力', effect=cs_row['effect'],
        scope=cs_row['effect_scope'], group='特殊', max=cs_row['effect_value'],
        default=cs_row['effect_value'], step=1, toggle=True, sign=1, unit='',
        hint=HINTS['chainsword'],
    ))
    for key, name, title, unit in [
        ('growth', '@玩家战役1回合发展.pack', '发展', '点'),
        ('construction', '@玩家战役1回合建筑.pack', '建筑', '%'),
        ('research', '@玩家战役1回合科技.pack', '科技', '%'),
    ]:
        pack_path = (local_dir / name) if (local_dir / name).is_file() else (REFERENCE / name)
        row = next(
            r for n, b in read_pack(pack_path).items() if n.startswith('db\\')
            for r in decode(n.split('\\')[1], b)[1]
        )
        catalog.append(dict(
            id=key, label=title + '加速', effect=row['effect'],
            scope=row['effect_scope'], group='战役', max=abs(row['effect_value']),
            default=abs(row['effect_value']), step=10,
            sign=-1 if row['effect_value'] < 0 else 1, unit=unit,
        ))
    # Recruitment time is queried across province and military-force bonus holders:
    # province local recruitment reads unit-set recruit_time_mod on the province,
    # global recruitment reads global_recruit_time_mod_land on the military force,
    # and camp/horde/ark recruitment reads local recruitment duration on the force.
    catalog.append(dict(
        id='recruit_time', label='招募加速', effect='wh2_main_effect_building_recruitment_duration_reduction_all',
        scope='faction_to_province_own', group='战役', max=10, default=10, step=1, integer=True,
        sign=-1, unit='回合', hint='本地、全局和营地招募都减少（最少 1 回合）', also=[
            dict(effect='wh2_main_effect_faction_trait_unit_recruitment_duration_all', scope='faction_to_force_own'),
            dict(effect='wh_dlc05_effect_global_recruitment_duration_all', scope='faction_to_force_own'),
            dict(effect='wh3_dlc25_effect_local_recruitment_duration', scope='faction_to_force_own'),
        ],
    ))
    catalog.append(dict(
        id='siege_supplies', label='守城防御补给', effect='wh3_main_effect_building_settlement_initial_supply_points',
        scope='faction_to_region_own_regions', group='战役', min=1, max=999999,
        default=500000, step=50000, integer=True, sign=1, unit='点',
        presets=[10000, 50000, 200000, 999999],
        preset_labels=['+1万', '+5万', '+20万', '无限补给'],
        hint='仅我方守城生效；被围城前开启立得初始补给',
        also=[
            dict(effect='wh3_main_effect_building_settlement_supply_points', scope='faction_to_region_own_regions'),
        ],
    ))
    # Independent ability variants: enabling ammo must not implicitly heal or resurrect.
    ability_tables = {}
    occupied_ids = native_ability_ids(game)
    variants = [('healing', [1, 5, 12.5, 25]), ('revive', [1, 5, 12.5, 25]), ('ammo', [5, 20, 50, 100])]
    for feature, rates in variants:
        effects = []
        for i, rate in enumerate(rates, 1):
            ident = f'wh3pt_{feature}_{i}'
            effects.append(ident + '_effect')
            opts = Options(
                regeneration=feature != 'ammo', resurrection=feature == 'revive',
                ammunition=feature == 'ammo', heal_percent=rate, ammo_percent=rate,
            )
            for name, data in _unpack(build(game, opts, workshop=workshop, local_dir=local_dir)[0]).items():
                if not name.startswith('db\\') or 'campaign_difficulty_handicap' in name:
                    continue
                table = name.split('\\')[1]
                version, rows = decode(table, data)
                for row in rows:
                    for field, value in list(row.items()):
                        if value == 'blood':
                            row[field] = ident
                        elif value == 'blood_returning':
                            row[field] = ident + '_effect'
                    if table == 'unit_special_abilities_tables':
                        offset = 0 if feature == 'healing' else 100 if feature == 'revive' else 200
                        row['unique_id'] = allocate_ability_id(occupied_ids, 1910000 + len(effects) + offset)
                    if table == 'unit_abilities_tables':
                        row['requires_effect_enabling'] = True
                    if table == 'unit_abilities_to_additional_ui_effects_juncs_tables' and feature == 'ammo':
                        row['effect'] = 'wh2_dlc11_all_replenish_ammo'
                ability_tables.setdefault((table, version), []).extend(rows)
        catalog.append(dict(
            id=feature,
            label={'healing': '持续回血', 'revive': '回血并复活', 'ammo': '持续补充弹药'}[feature],
            effects=effects, choices=rates, scope='faction_to_force_own', group='特殊',
            max=len(rates), default=3, step=1, integer=True, sign=1, unit='%/秒',
            hint={
                'healing': '每秒恢复自身生命，不复活',
                'revive': '每秒恢复自身生命并复活',
                'ammo': '每秒补充自身弹药，不回血',
            }[feature],
        ))
    for (table, version), rows in ability_tables.items():
        files[f'db\\{table}\\wh3pt_runtime'] = encode(table, version, rows)
    for feature in catalog:
        feature['manual_battle'] = feature['group'] == '部队' or feature['id'] in {'vigour', 'unbreakable', 'vanguard', 'chainsword', 'healing', 'revive', 'ammo'}
    catalog.append(dict(id='income', label='每回合收入增幅', group='战役', min=1, max=10000,
        default=100, step=25, integer=True, unit='%', income=True, manual_battle=False,
        hint='与已有加成相加，非总收入倍率', presets=[100, 200, 500, 1000]))
    catalog.extend([
        dict(id='battle_magic', label='无限魔法之风', group='特殊', min=1, max=1,
             default=1, step=1, toggle=True, unit='', manual_battle=True, battle_setting='magic',
             hint='开战自动启用；持续补充玩家魔法池与储备'),
        dict(id='battle_cooldown', label='技能无冷却无限次数', group='特殊', min=1, max=1,
             default=1, step=1, toggle=True, unit='', manual_battle=True, battle_setting='cooldown',
             hint='开战自动启用；玩家全部主动技能与法术'),
        dict(id='battle_silence', label='禁止敌方技能与召唤', group='特殊', min=1, max=1,
             default=1, step=1, toggle=True, unit='', manual_battle=True, battle_setting='silence',
             hint='开战自动启用；只作用于敌方，玩家与盟军不受影响'),
        dict(id='battle_general', label='AI 将军托管', group='特殊', min=1, max=1,
             default=1, step=1, toggle=True, unit='', manual_battle=True, battle_setting='general',
             hint='开战自动托管全军；战斗面板可改，部队仍可手动指挥'),
    ])
    army_files, army_toggle, quick = army_refresh(game, occupied_ids)
    files.update(army_files)
    catalog.append(army_toggle)
    bundles = [
        dict(
            key='wh3pt_' + f['id'], localised_title=f['label'], localised_description='',
            bundle_target='faction', priority=0, ui_icon='', is_global_effect=False,
            show_in_3d_space=False, owner_only=True,
        )
        for f in catalog if not f.get('income') and not f.get('battle_setting')
    ]
    bundles.append(dict(bundles[0], key='wh3pt_faction', localised_title='阵营专属'))
    bundles.append(dict(bundles[0], key='wh3pt_army_standby', localised_title='军队技能准备'))
    bundles.append(dict(bundles[0], key='wh3pt_special', localised_title='特殊 Buff'))
    bundles.append(dict(key='wh3pt_native_ror', localised_title='精英无限招募',
        localised_description='', bundle_target='faction', priority=0, ui_icon='',
        is_global_effect=False, show_in_3d_space=False, owner_only=True))
    bundles.append(dict(key='wh3pt_mortarchs', localised_title='死亡统帅无条件收服',
        localised_description='', bundle_target='faction', priority=0, ui_icon='',
        is_global_effect=False, show_in_3d_space=False, owner_only=True))
    bundles.append(dict(key='wh3pt_sigils', localised_title='可强化符印数量',
        localised_description='', bundle_target='faction', priority=0, ui_icon='',
        is_global_effect=False, show_in_3d_space=False, owner_only=True))
    files['db\\effect_bundles_tables\\wh3pt_runtime'] = encode('effect_bundles_tables', table_version(game, 'effect_bundles_tables'), bundles)

    if addons:
        local_mods = []
        if addons.get('shop'):
            local_mods.append(SHOP_FILENAME)
            enabled_addons.append('shop')
        if addons.get('ballistic'):
            local_mods.append(BALLISTIC_FILENAME)
            enabled_addons.append('ballistic')
        has_builder_addons = any(addons.get(k) for k in ('building', 'cap')) or bool(local_mods)
        if has_builder_addons:
            for k in ('building', 'cap'):
                if addons.get(k):
                    enabled_addons.append(k)
            addon_opts = Options(
                building=bool(addons.get('building')),
                cap=bool(addons.get('cap')),
                cap_value=float(addons.get('cap_value', Options.cap_value)),
                local_mods=local_mods,
            )
            if addon_opts.cap:
                addon_values['cap_value'] = addon_opts.cap_value
            addon_payload, addon_report = build(game, addon_opts, workshop=workshop, local_dir=local_dir)
            warnings.extend(addon_report['warnings'])
            for name, data in _unpack(addon_payload).items():
                if name in ('wh3_personal_trainer_marker.txt', MANIFEST):
                    continue
                files[name] = data
        if addons.get('agent_ai'):
            val = float(addons.get('agent_ai_value', ATTRIBUTES['agent_ai'][5]))
            validate_value('agent_ai', val)
            addon_values['agent_ai_value'] = val
            if 'agent_ai' in refs:
                edited = [dict(r, effect_value=-val) for r in refs['agent_ai'][1] if not r['human']]
            else:
                edited = panel_agent_ai_rows(val)
            files['db\\campaign_difficulty_handicap_effects_tables\\wh3pt_agent_ai'] = encode(
                'campaign_difficulty_handicap_effects_tables',
                table_version(game, 'campaign_difficulty_handicap_effects_tables'), edited
            )
            enabled_addons.append('agent_ai')
        if addons.get('friendly_fire'):
            files.update(friendly_fire_entries(game, files))
            enabled_addons.append('friendly_fire')
        if addons.get('siege_supply'):
            val = float(addons.get('siege_supply_value', DEFAULT_SIEGE_SUPPLY_RATE))
            files.update(siege_supply_entries(game, files, val))
            addon_values['siege_supply_value'] = val
            enabled_addons.append('siege_supply')

    from strategic_data import SOURCE_TABLES as STRATEGIC_TABLES, strategic_catalog, native_recruitment_files
    import special_buffs
    # Movie packs load before campaign scripts. Never depend on a third-party
    # main/land unit or on the launcher's potentially stale selection here.
    strategic = strategic_catalog(game, core_files=files)
    from character_data import SOURCE_TABLES as CHARACTER_TABLES, character_catalog
    strategic['characters'] = character_catalog(game)
    files.update(faction_files(game, strategic))
    strategic['buffs'], buff_scan = special_buffs.scan(game, ability_tables, occupied_ids, files)
    if not buff_scan['enabled']:
        warnings.append('特殊 Buff 暂停，原有选择已保留。' + buff_scan['reason'])
    elif buff_scan['skipped']:
        warnings.append(f"特殊 Buff 跳过 {buff_scan['skipped']} 项异常记录")
    from town_tiers_addon import SOURCE_TABLES as TOWN_TABLES, town_tier_entries
    town_files, strategic['town_tiers'] = town_tier_entries(game)
    skipped_towns = strategic['town_tiers']['skipped']
    warnings.extend(f'已跳过小城路线 {chain}：{reason}' for chain, reason in sorted(skipped_towns.items()))
    # Keep supported records for old saves even when new construction is disabled.
    startpos = None
    if addons and addons.get('slots'):
        from slot_buildings import building_files
        from slot_expansion import targets, start_positions
        capital, minor = targets(addons.get('capital_slots', 10), addons.get('minor_slots', 6))
        slot_files, locks = building_files(
            game, capital, minor, strategic['town_tiers']['routes'], town_files,
            town_tiers=bool(addons.get('town_tiers') and strategic['town_tiers']['locks']),
        )
        maps, startpos = start_positions(game, capital, minor)
        files.update(maps)
        files.update(slot_files)
        strategic['slot_locks'] = locks
        addon_values.update(capital_slots=capital, minor_slots=minor)
    files.update(town_files)
    if addons and addons.get('town_tiers') and strategic['town_tiers']['locks']:
        enabled_addons.append('town_tiers')
    if startpos:
        enabled_addons.append('slots')
    from ancillary_data import SOURCE_TABLES as ANCILLARY_TABLES, ancillary_catalog, native_ancillary_files
    strategic['ancillaries'] = ancillary_catalog(game)
    from income_data import SOURCE_TABLES as INCOME_TABLES, native_income_files
    files.update(native_income_files(game, strategic))
    files.update(native_recruitment_files(game, strategic))
    files.update(chieftain_ui(game, warnings=warnings))
    files.update(building_duplicate_ui(game, warnings=warnings))
    files.update(native_ancillary_files(game, strategic['ancillaries']))
    files.update(ui_files(
        catalog, strategic, game, quick=quick,
        town_tiers='town_tiers' in enabled_addons,
        friendly_fire_off=bool(FRIENDLY_FIRE_ADDONS & set(enabled_addons)),
        siege_supply_rate=addon_values.get('siege_supply_value'),
        warnings=warnings,
    ))
    files[MARKER_FILE] = MARKER
    files['wh3pt_mode.txt'] = b'ingame-v2'
    check_startup_tables(files)
    merged = merge_generated_tables(files)
    shipped = {n.split('\\')[1] for n in files if n.startswith('db\\')}
    shipped.update(CHARACTER_TABLES)
    if buff_scan["enabled"]:
        shipped.update(special_buffs.SOURCE_TABLES)
    files[MANIFEST] = make_manifest(
        game, shipped | ARMY_TABLES | FACTION_TABLES | STRATEGIC_TABLES | ANCILLARY_TABLES | INCOME_TABLES | SKILL_TABLES | TRAIT_TABLES | GENERAL_TABLES | TOWN_TABLES,
        VERSION, addon_record(enabled_addons, addon_values), skipped_towns=skipped_towns, buff_scan=buff_scan,
        ui_files=ui_file_fingerprints(game),
    )
    if startpos or warnings:
        manifest = json.loads(files[MANIFEST])
        if startpos:
            manifest['startpos'] = startpos
        if warnings:
            manifest['build_warnings'] = list(warnings)
        files[MANIFEST] = json.dumps(manifest).encode()
    seal_manifest(files)
    payload = write_pack(files, compress=True)
    report = dict(
        mode='ingame-v2', features=catalog, addons=enabled_addons, addon_values=addon_values, sha256=sha(payload),
        merged_fragments=merged,
        strategic_counts={k: len(v) for k, v in strategic.items()},
        warnings=warnings, buff_scan=buff_scan, validation='Offline only; native UI and game effects require in-game verification',
    )
    return payload, report


def rebuild_ui_only(pack_path):
    """Swap the UI into an existing pack; keeps its catalog and tables."""
    files = read_pack(pack_path)
    check_startup_tables(files)
    current = files['script\\campaign\\mod\\wh3pt_panel.lua'].decode('utf-8')
    head = 'local CATALOG = '
    if not current.startswith(head):
        raise ValueError('现有 Pack 中找不到功能目录')
    catalog_line = current[:current.index('\n')]
    if '["characters"]' not in catalog_line or '["castes"]' not in catalog_line:
        raise ValueError('旧包缺少角色目录，请重新生成完整主包')
    if '["chieftain_units"]' not in catalog_line:
        raise ValueError('旧包没有酋长库存目录，请完整重建 Pack')
    if '["faction_perks"]' not in catalog_line:
        raise ValueError('旧包没有阵营专属目录，请完整重建 Pack')
    if '["charge_by_faction"]' not in catalog_line:
        raise ValueError('旧包没有军队技能刷新数据，请完整重建 Pack')
    if '["base_unit_ids"]' not in catalog_line or json.loads(files.get(MANIFEST, b'{}')).get('elite_mods'):
        raise ValueError('旧版第三方精英数据需要完整重建，不能仅更新界面')
    if '["elite_categories"]' not in catalog_line:
        raise ValueError('旧包没有游戏原生兵种分类目录，请完整重建 Pack')
    if '["elite_pools"]' not in catalog_line:
        raise ValueError('旧包没有原版招募池来源，请完整重建 Pack')
    files.update(chieftain_ui(GAME, warnings=[]))
    files.update(building_duplicate_ui(GAME, warnings=[]))
    if 'text\\db\\wh3pt_town_tiers.loc' not in files or '["town_tiers"]' not in catalog_line:
        raise ValueError('旧包没有玩家专用小城建筑，请完整重建 Pack')
    battle_path = 'script\\battle\\mod\\wh3pt_battle.lua'
    quick_prefix = b'local QUICK_DATA = '
    quick_line = next((line for line in files.get(battle_path, b'').splitlines() if line.startswith(quick_prefix)), None)
    if (not quick_line or b'["casts"]' not in quick_line or b'["ordinary"]' not in quick_line
            or '["early_passives"]' not in catalog_line or '["standby"]' not in catalog_line):
        raise ValueError('旧包没有特殊充能数据，请完整重建 Pack')
    prefix = b'local BUFF_DATA = '
    buff_line = next((line for line in files.get(battle_path, b'').splitlines() if line.startswith(prefix)), None)
    if not buff_line or (b'["native_phases"]' not in buff_line and buff_line != prefix + b'{}') or '["buffs"]' not in catalog_line:
        raise ValueError('旧包没有特殊 Buff 去重数据，请完整重建 Pack')
    for name in [n for n in files if n.startswith('ui\\wh3pt\\')]:
        del files[name]
    addons = manifest_addons(json.loads(files[MANIFEST])) if MANIFEST in files else None
    enabled = set((addons or {}).get('enabled', []))
    values = (addons or {}).get('values', {})
    files.update(ui_files(
        [],
        town_tiers='town_tiers' in enabled,
        friendly_fire_off=bool(FRIENDLY_FIRE_ADDONS & enabled),
        siege_supply_rate=values.get('siege_supply_value') if 'siege_supply' in enabled else None,
    ))
    files[battle_path] = files[battle_path].replace(prefix + lua([]).encode(), buff_line, 1)
    files[battle_path] = files[battle_path].replace(quick_prefix + b'{}', quick_line, 1)
    fresh = files['script\\campaign\\mod\\wh3pt_panel.lua'].decode('utf-8')
    updated_catalog = re.sub(
        r'(\["build"\]=\{[^}]*\["trainer"\]=")[^"]*(")',
        rf'\g<1>{VERSION}\g<2>',
        catalog_line,
    )
    files['script\\campaign\\mod\\wh3pt_panel.lua'] = (updated_catalog + fresh[fresh.index('\n'):]).encode('utf-8')
    if MANIFEST in files:
        manifest = json.loads(files[MANIFEST])
        if manifest.get('database_sha256') != database_digest(GAME):
            raise ValueError('游戏数据库已更新，请完整重建 Pack')
        files[MARKER_FILE] = MARKER
        if not GENERAL_TABLES.issubset(manifest['tables']):
            manifest['tables'].update(table_fingerprints(GAME, GENERAL_TABLES))
        ui_fp = ui_file_fingerprints(GAME)
        if ui_fp:
            manifest['ui_files'] = ui_fp
        manifest['trainer_version'] = VERSION
        files[MANIFEST] = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')
        seal_manifest(files)
    return write_pack(files, compress=True)


def write_previews(payload):
    """Skipped quietly where the preview-only dependencies are missing."""
    try:
        from ingame_preview import SCREEN_1440, SCREEN_4K, render_sheet
        render_sheet(payload, OUTPUT / 'ingame/面板离线预览.png', SCREEN_4K)
        render_sheet(payload, OUTPUT / 'ingame/面板离线预览-150.png', SCREEN_1440, shrink=0.75)
    except Exception as exc:
        print(f'面板预览未生成：{type(exc).__name__}: {exc}', file=sys.stderr)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--ui-only', action='store_true')
    parser.add_argument('--reference-dir')
    parser.add_argument('--no-workshop', action='store_true')
    parser.add_argument('--no-previews', action='store_true')
    args = parser.parse_args()
    target = OUTPUT / 'ingame' / PACK_NAME
    if args.ui_only:
        payload = rebuild_ui_only(target)
        atomic_write(target, payload)
        report_path = OUTPUT / 'ingame/build-report.json'
        report = json.loads(report_path.read_text(encoding='utf-8'))
        report['sha256'] = sha(payload)
        atomic_write(report_path, json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))
        if not args.no_previews:
            write_previews(payload)
        print('Rebuilt panel UI only:', len(payload), 'bytes')
        raise SystemExit
    payload, report = build_ingame(
        local_dir=args.reference_dir,
        workshop=Path('__disabled_workshop__') if args.no_workshop else None,
    )
    atomic_write(target, payload)
    atomic_write(
        OUTPUT / 'ingame/build-report.json',
        json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'),
    )
    if not args.no_previews:
        write_previews(payload)
    print('Built in-game panel:', len(report['features']), 'features,', len(payload), 'bytes')
