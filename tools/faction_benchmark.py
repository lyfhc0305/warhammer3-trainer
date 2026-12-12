"""Offline cross-faction duels. Read local db.pack, pair equal-cost forces and swap sides."""
import argparse
import csv
import itertools
import random
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import GAME
from tools import command_benchmark as arena
from general_data import _rows, flag_names, missile_links, unit_profiles
from strategic_data import chinese_labels

# Slot preferences, not unit keys. A faction without archers, horses, etc.
# substitutes another available role. Every army gets one general.
STYLES = {
    '均衡': 'line guard missile mobile heavy line support',
    '远程压制': 'guard missile missile battery line mobile missile',
    '快速侧击': 'mobile line mobile harass guard heavy mobile',
    '重型突击': 'heavy guard line heavy mobile support heavy',
    '反大型': 'guard missile guard heavy guard mobile line',
    '近战推进': 'line line heavy mobile guard line support',
}
SLOTS = {
    'line': ('line', 'guard', 'heavy', 'mobile'),
    'guard': ('guard', 'line', 'heavy', 'mobile'),
    'missile': ('missile', 'hybrid', 'harass', 'battery', 'line'),
    'mobile': ('mobile', 'harass', 'heavy', 'line'),
    'heavy': ('heavy', 'mobile', 'line', 'guard'),
    'battery': ('battery', 'missile', 'heavy', 'harass'),
    'harass': ('harass', 'mobile', 'missile', 'hybrid'),
    'support': ('hybrid', 'missile', 'battery', 'guard', 'heavy'),
}
SIZES = (8, 12, 20)
MAP_NAMES = dict(zip(('plain', 'pass', 'close'), ('开阔地', '中央障碍', '近距离')))
ROLES = dict(line='前排', guard='反大型', missile='远程', mobile='机动', heavy='重型',
             battery='炮兵', harass='游射', hybrid='混合', lord='领主', hero='英雄')


@dataclass
class Card:
    key: str
    land: str
    role: str
    price: int
    stats: dict
    repeat_cap: int = 1


@dataclass
class Army:
    faction: str
    style: str
    units: tuple
    allied: tuple = ()

    @property
    def price(self):
        return sum(card.price for card in self.units)


def database(game, *, legacy_crew=False):
    def index(name, key='key'):
        return {r[key]: r for r in _rows(game, name + '_tables')}

    main, land = index('main_units', 'unit'), index('land_units')
    entities, mounts = index('battle_entities'), index('mounts')
    missile_for, blasts = missile_links(game), index('projectiles_explosions')
    profiles = unit_profiles(game)
    pools = defaultdict(dict)
    for permission in _rows(game, 'units_custom_battle_permissions_tables'):
        key = permission['unit']
        if permission['campaign_exclusive'] or key not in main:
            continue
        m = main[key]
        if m['is_naval'] or not m['num_men'] or m['multiplayer_cost'] <= 0 or key not in profiles:
            continue
        u = land[m['land_unit']]
        flags, _, armor, large, inf, shield, atk, defense, charge, hp, dmg, ap, interval, splash, _ = profiles[key][:15]
        tags = flag_names(flags)
        engine, weapon, shot = missile_for(u)
        mount = mounts.get(u['mount'], {})
        entity = entities.get(engine.get('battle_entity')) or entities.get(mount.get('entity')) or entities.get(u['man_entity'], {})
        blast = blasts.get(shot.get('explosion_type'), {})
        reach = max(0, shot.get('effective_range') or 0)
        ammo = max(0, u['primary_ammo']) if reach and not weapon.get('precursor') else 0
        if not ammo:
            reach = 0
        shots = max(1, shot.get('projectile_number', 1)) * max(1, shot.get('shots_per_volley', 1))
        missile = (shot.get('damage', 0) + shot.get('ap_damage', 0)
                   + blast.get('detonation_damage', 0) + blast.get('detonation_damage_ap', 0)) * shots
        men = max(1, u['num_engines']) if u['num_engines'] and 'arty' not in tags else m['num_men']
        # The arena scales a volley by living crew. Only the engines actually fire.
        if 'arty' in tags:
            missile *= max(1, u['num_engines']) / men
        speed = max(.5, entity.get('run_speed') or 3)
        cavalry = m['caste'] in ('melee_cavalry', 'missile_cavalry', 'monstrous_cavalry', 'chariot')
        guard = 'anti_large' in tags or (large >= 10 and 'brace' in tags and 'large' not in tags)
        if permission['general_unit']:
            role = 'lord'
        elif m['caste'] in ('hero', 'lord'):
            role = 'hero'
        elif 'arty' in tags:
            role = 'battery'
        elif ammo and ('hybrid' in tags or 'melee' not in tags):
            role = 'harass' if cavalry or 'fly' in tags else 'hybrid' if 'hybrid' in tags else 'missile'
        elif cavalry or 'flanker' in tags and men > 1:
            role = 'mobile'
        elif men == 1 or m['caste'] in ('monster', 'monstrous_infantry'):
            role = 'heavy'
        else:
            role = 'guard' if guard else 'line'
        # Roster selection stays stable for paired comparisons. Only the arena
        # projection changes: one howdah is one mount, not a herd of its riders.
        hp_each = max(1, hp + (entity.get('hit_points') or 0))
        if not legacy_crew:
            if not u['num_engines'] and u['mount'] and u['num_mounts'] == 1 and men > 1:
                men = 1
            elif 'arty' in tags and u['num_engines'] and engine:
                # Pool crew and engine health once each. Keep the crew count
                # for the melee model and the engine count for volleys above.
                crew_hp = hp + (entities.get(u['man_entity'], {}).get('hit_points') or 0)
                machine_hp = entities.get(engine.get('battle_entity'), {}).get('hit_points') or 0
                hp_each = max(1, crew_hp + machine_hp * u['num_engines'] / men)
        stats = dict(class_=u['class'], speed=speed, walk=min(speed, entity.get('walk_speed') or 1.5),
                     men=men, initial=men, attack=atk, defence=defense, value=m['multiplayer_cost'],
                     hp_each=hp_each, armour=armor, charge=charge,
                     damage=dmg, ap=ap, splash=max(1, splash), interval=interval if interval > 0 else 4.5,
                     vs_large=large, vs_inf=inf, large='large' in tags, block=shield, cavalry=cavalry,
                     spear=guard, reach=reach, ammo=ammo, start_ammo=ammo, missile=missile,
                     direct='direct' in tags, cadence=max(1000, round(1000 * (shot.get('base_reload_time') or 8))),
                     reload=0, behaviours={'fire_at_will': True, 'defend': False} if ammo else {},
                     flies='fly' in tags, lord=role=='lord', magic='mage' in tags)
        limits = [x for x in (m['multiplayer_cap'], m['multiplayer_qb_cap']) if x > 0]
        cap = 1 if m['is_renown'] or role in ('lord', 'hero') else min(limits, default=1)
        pools[permission['faction']][key] = Card(key, m['land_unit'], role, m['multiplayer_cost'], stats, cap)
    return profiles, {k: tuple(v.values()) for k, v in sorted(pools.items())}


def playable(pools):
    # A permission entry for a handful of DLC units is not a complete army.
    return [key for key, pool in sorted(pools.items()) if any(c.role == 'lord' for c in pool)
            and len({c.land for c in pool if c.role not in ('lord', 'hero')}) >= max(SIZES)-1]


def options(pool):
    by_role = defaultdict(list)
    for c in pool:
        by_role[c.role].append(c)
    by_role['any'] = [c for c in pool if c.role not in ('lord', 'hero')]
    return by_role


def draw(rng, by_role, faction, style, size, use, allies=None, repeat_core=False, flexible=False):
    selected, seen, guests = [], set(), []
    slots = STYLES[style].split()
    if repeat_core:
        # Concentrate one regular unit type. Use explicit positive limits only.
        roles = {'远程压制':'missile', '快速侧击':'mobile', '重型突击':'heavy',
                 '反大型':'guard', '近战推进':'line', '均衡':'line'}
        priorities = () if flexible else SLOTS[roles[style]]
        for role in (*priorities, 'any'):
            options = [c for c in by_role.get(role, ()) if c.repeat_cap >= 3]
            if options:
                break
        if not options:
            raise ValueError(f'No eligible regular unit for {faction}')
        core = min(rng.choices(options,k=4), key=lambda c: use[c.key])
        copies = min(core.repeat_cap, {8:3, 12:4, 20:6}[size])
        if flexible:
            copies = rng.randint(3, copies)
        start = 2 if size >= 12 and by_role.get('hero') else 1
        seen.add(core.land)
    for i in range(size):
        if repeat_core and start <= i < start + copies:
            selected.append(core)
            continue
        guest = allies and i >= size - max(1, size // 5)
        source = allies[1] if guest else by_role
        if i == 0:
            prefs = ('lord',)
        elif i == 1 and size >= 12 and source.get('hero'):
            prefs = ('hero',)
        else:
            prefs = SLOTS[slots[(i-1) % len(slots)]] + ('any',)
        for role in prefs:
            pool = [c for c in source.get(role, ()) if c.land not in seen]
            if pool:
                break
        if not pool:
            raise ValueError(f'No distinct unit for {faction} / {style} / {i}')
        # Revisit rare cards while keeping a random component to the line-up.
        c = min(rng.choices(pool, k=4), key=lambda card: use[card.key])
        selected.append(c)
        seen.add(c.land)
        if guest:
            guests.append((allies[0], c.key))
    return Army(faction, style, tuple(selected), tuple(guests))


def fit(army, cards, target, rng):
    """Match the price using legal substitutions. Preserve leaders and guests."""
    units = list(army.units)
    gap = target - army.price
    counts = Counter(c.key for c in units)
    indices = [j for j in range(1,len(units)-len(army.allied))
               if units[j].role != 'hero' and counts[units[j].key] == 1]
    rng.shuffle(indices)
    for _ in range(max(1, len(units)//3)):
        used = {c.land for c in units}
        available = [c for c in cards if c.land not in used]
        best = None
        for j in indices:
            for c in available:
                delta = gap + units[j].price - c.price
                if abs(delta) >= abs(gap):
                    continue
                rank = (abs(delta) + 150 * (delta != 0 and c.role != units[j].role), abs(delta))
                if best is None or rank < best[0]:
                    best = rank, j, c, delta
        if not best:
            return
        _, j, units[j], gap = best
        if not gap:
            return Army(army.faction, army.style, tuple(units), army.allied)
        indices.remove(j)


def equal_pair(rng, first, second, use, repeat_core=False):
    # Both sides obey exactly the same budget. Never rescale prices or stats.
    for attempt in range(60):
        candidates = []
        for spec in (first, second):
            candidates.append([draw(rng, *spec[:4], use if attempt < 4 else Counter(), spec[4],
                                    repeat_core, flexible=attempt >= 4)
                               for _ in range(6)])
        a, b = min(itertools.product(*candidates), key=lambda p: abs(p[0].price-p[1].price))
        if a.price == b.price:
            return a, b
        for side in rng.sample([0,1], 2):
            replacement = fit((a,b)[side], (first,second)[side][0]['any'], (b,a)[side].price, rng)
            if replacement:
                return (a,replacement) if side else (replacement,b)
    raise ValueError(f'No equal cost pair for {first[1]}, {second[1]}')


def schedule(pools, seed, allied=False, names=None, repeat_core=False):
    names = list(names or playable(pools))
    rng = random.Random(seed)
    rng.shuffle(names)
    roles = {key: options(pools[key]) for key in names}
    styles = list(STYLES)
    use = Counter()
    # Every unordered faction pair once, then run it from both perspectives.
    # A cyclic schedule balances size and doctrine exposure across factions.
    for i in range(len(names)):
        for step in range(1, len(names)//2+1):
            j = (i+step) % len(names)
            if len(names)%2 == 0 and step == len(names)//2 and i > j:
                continue
            size = SIZES[(step-1) % len(SIZES)]
            def spec(a, b, offset):
                guest = None
                if allied:
                    if len(names)<3:
                        raise ValueError('Allied battles need at least three factions')
                    key = rng.choice([k for k in names if k not in (names[a], names[b])])
                    guest = (key, roles[key])
                style = styles[(step-1+offset+a) % len(styles)]
                return roles[names[a]], names[a], style, size, guest
            army, foe = equal_pair(rng, spec(i,j,0), spec(j,i,3), use, repeat_core)
            use.update(c.key for c in army.units + foe.units)
            terrain = list(arena.MAPS)[(i+step//3) % 3]
            opponent = ('proxy', 'groups')[(i+step) % 2]
            yield army, foe, terrain, opponent, rng.randrange(2**31)


def finish_characters(pools, used, seed):
    """Schedule remaining character variants separately from the round robin."""
    rng = random.Random(seed)
    names = playable(pools)
    by_faction = {name:options(pools[name]) for name in names}
    used = set(used)
    index = 0
    while True:
        missing = {}
        for name in names:
            roles = by_faction[name]
            todo = {k:[c for c in roles.get(k, ()) if c.key not in used] for k in ('lord','hero')}
            if todo['lord'] or todo['hero']:
                missing[name] = todo
        if not missing:
            break
        choices = sorted(missing, key=lambda k: -sum(map(len,missing[k].values())))
        if len(choices)==1:
            choices.append(rng.choice([k for k in names if k!=choices[0]]))
        specs = []
        for name in choices[:2]:
            roles = by_faction[name].copy()
            for role, cards in missing.get(name,{}).items():
                if cards:
                    roles[role] = cards
            specs.append((roles,name,rng.choice(list(STYLES)),(12,20)[index%2],None))
        a,b = equal_pair(rng,*specs,Counter())
        prior = len(used)
        used.update(c.key for c in a.units + b.units)
        if len(used) <= prior:
            raise ValueError('Cannot add a new character')
        yield a,b,list(arena.MAPS)[index%3],('groups','proxy')[index%2],rng.randrange(2**31)
        index += 1


# Display labels only. All inclusion and tactical choices come from unit data.
NAMES = dict(tmb='古墓王', cst='吸血鬼海岸', def_='黑暗精灵', hef='高等精灵', lzd='蜥蜴人',
             skv='斯卡文鼠人', chd='混沌矮人', nag='纳迦什军团', cth='震旦', dae='混沌恶魔',
             kho='恐虐', ksl='基斯里夫', nur='纳垢', ogr='食人魔王国', sla='色孽', tze='奸奇',
             bst='野兽人', wef='木精灵', nor='诺斯卡', brt='巴托尼亚', chs='混沌勇士', dwf='矮人',
             emp='帝国', grn='绿皮', vmp='吸血鬼伯爵')
NAMES['def'] = NAMES.pop('def_')


def label(faction):
    return NAMES.get(faction.split('_')[2], faction)


def formation(army, gap, seed):
    rng = random.Random(seed)
    size = len(army.units)
    width = 10 if size == 20 else (size+1)//2
    # Front centre first, mobile wings, then characters and ranged support.
    priority = ('guard', 'line', 'heavy', 'mobile', 'lord', 'hero', 'hybrid', 'harass', 'missile', 'battery')
    troops = sorted(army.units, key=lambda c: priority.index(c.role))
    for i, c in enumerate(troops):
        rank, col = divmod(i, width)
        x = (col//2+.5) * (1 if col%2 else -1) * 45
        yield c, x+rng.uniform(-3,3), gap/2 + rank*55 + rng.uniform(-4,4)


def prepare(profiles, pair):
    global DATA, PAIR
    DATA, PAIR = profiles, pair


def duel(task, *, underdog=False, advantage=False, range_bonus=0, free_fire=False):
    if not 0 <= range_bonus <= 1000:
        raise ValueError('range_bonus must be between 0 and 1000 percent')
    index, side, a, b, terrain, opponent, seed = task
    assert not (underdog and advantage)
    if advantage:
        assert 0 < b.price < a.price and len(a.units) >= len(b.units)
    elif underdog:
        assert 0 < a.price < b.price and len(a.units) <= len(b.units)
    else:
        assert a.price == b.price and len(a.units) == len(b.units)
    m = arena.GeneralTests()
    read = Path.read_text
    def source(path, *args, **kwargs):
        return PAIR[path] if path in PAIR else read(path, *args, **kwargs)
    with patch.object(Path, 'read_text', source):
        m.setUp()
    # Replace the tiny test fixture before any unit is read by the commander.
    profiles = getattr(PAIR, 'units', DATA)
    m.g.DATA.units = m.table({c.key: profiles[c.key] for c in a.units+b.units})
    # Only the commander's targeting policy changes here. Physical obstacles
    # and line of sight are identical in both modes. The arena does not
    # simulate actual projectile collisions with friendly troops.
    m.g.free_fire = free_fire
    for script in arena.MOCK:
        m.lua.execute(script)
    gap, m.g.obstacle = arena.MAPS[terrain]
    for army, add, direction in ((a,m.player,-1),(b,m.enemy,1)):
        for c, x, z in formation(army, gap, seed):
            stats = c.stats
            # Optional trainer setting. Never mutate the shared card, its
            # opponent in a mirror, the database, or the baseline scenario.
            if range_bonus and direction < 0 and stats['reach'] > 0:
                stats = dict(stats, reach=stats['reach'] * (1 + range_bonus / 100))
            add(c.key, x, z*direction, **stats)
    m.g.attacker_side = True
    m.go('auto')
    own, other, elapsed, orders = m.g.duel(m.general, opponent, 600, underdog, advantage)
    for log in m.g.env_logs.values():
        if 'tick failed' in log or 'order refused' in log:
            raise RuntimeError(log)
    outcome = '胜' if own and not other else '负' if other and not own else '平'
    sizes = (dict(我方队数=len(a.units), 对方队数=len(b.units), 我方预算=a.price, 对方预算=b.price,
                  预算比例=round(a.price / b.price, 4)) if underdog or advantage
             else dict(每方队数=len(a.units), 各方预算=a.price))
    return dict(对阵=index, 操控方=side, 我方=label(a.faction), 对方=label(b.faction),
                我方搭配=a.style, 对方搭配=b.style, **sizes,
                场地=MAP_NAMES[terrain], 代理=opponent, 部署种子=seed, 结果=outcome,
                我方剩余=round(own,5), 对方剩余=round(other,5), 秒数=elapsed, 命令数=orders)


def write_rows(path, records):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def tasks(schedule_rows):
    for index,(a,b,*conditions) in enumerate(schedule_rows, 1):
        yield index, 'A', a, b, *conditions
        yield index, 'B', b, a, *conditions


def army_rows(schedule_rows, labels):
    for index, (a,b,*_) in enumerate(schedule_rows,1):
        for side, army in [('A',a),('B',b)]:
            allies = {key:faction for faction,key in army.allied}
            for c in army.units:
                source = allies.get(c.key, army.faction)
                yield dict(对阵=index, 编组=side, 主阵营=label(army.faction), 搭配=army.style,
                           兵牌来源=label(source), 援军='是' if c.key in allies else '否',
                           兵牌=labels.get('land_units_onscreen_name_'+c.land) or c.key,
                           职责=ROLES[c.role], 价格=c.price, 队伍人数=c.stats['men'],
                           速度=round(c.stats['speed'],2), 射程=c.stats['reach'], 弹药=c.stats['ammo'],
                           来源键=source, 兵牌键=c.key, 陆战键=c.land)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--seed', type=int, default=83)
    cli.add_argument('--legacy-crew', action='store_true', help='Reproduce the 2.24.1 legacy offline crew counts')
    cli.add_argument('--allies', action='store_true', help='Experimental combined rosters, not recruitment rules')
    cli.add_argument('--repeat-core', action='store_true',
                     help='Field 3–6 copies of a regular unit within known per-card limits')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--complete-characters', type=Path, nargs='+', metavar='CSV',
                      help='Include unused lords and heroes from previous roster CSVs')
    mode.add_argument('--factions', nargs='+', help='Restrict matchups by faction key or Chinese name')
    cli.add_argument('--pack', type=Path)
    cli.add_argument('--out', required=True, type=Path)
    cli.add_argument('--jobs', type=int, default=6)
    cli.add_argument('--limit', type=int)
    cli.add_argument('--rosters-only', action='store_true')
    args = cli.parse_args()
    profiles, pools = database(GAME, legacy_crew=args.legacy_crew)
    if args.complete_characters:
        if args.allies or args.repeat_core:
            cli.error('Character coverage requires distinct native rosters')
        used = set()
        for file in args.complete_characters:
            with file.open(encoding='utf-8-sig', newline='') as stream:
                used.update(r['兵牌键'] for r in csv.DictReader(stream))
        schedule_rows = list(finish_characters(pools,used,args.seed))[:args.limit]
    else:
        names = playable(pools)
        if args.factions:
            lookup = {label(k):k for k in names}
            names = list(dict.fromkeys(lookup.get(k,k) for k in args.factions))
            if not set(names) <= set(playable(pools)) or len(names) < (3 if args.allies else 2):
                cli.error('Select distinct available factions from ' + ', '.join(lookup))
        schedule_rows = list(schedule(pools, args.seed, args.allies, names, args.repeat_core))[:args.limit]
    if not schedule_rows:
        cli.error('no pairs selected')
    args.out.mkdir(exist_ok=True, parents=True)
    rosters = list(army_rows(schedule_rows, chinese_labels(GAME)))
    write_rows(args.out/'配军.csv',rosters)
    print('pairs',len(schedule_rows),'cards',len({r['兵牌键'] for r in rosters}),flush=True)
    if args.rosters_only:
        return
    init = (profiles, arena.load_pair(args.pack))
    if args.jobs <= 1:
        prepare(*init)
        results = list(map(duel,tasks(schedule_rows)))
    else:
        with ProcessPoolExecutor(max_workers=args.jobs, initializer=prepare, initargs=init) as pool:
            results = list(pool.map(duel,tasks(schedule_rows),chunksize=3))
    write_rows(args.out/'战果.csv',results)
    print(Counter(r['结果'] for r in results), 'draws at timeout',
          sum(r['结果']=='平' and r['秒数']==600 for r in results))


if __name__ == '__main__':
    main()
