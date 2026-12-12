"""Offline mirror-match benchmark. Only loads Lua in Lupa. No game launch or writes to the game."""
import argparse
import csv
import json
import random
import re
import sys
from pathlib import Path
from statistics import mean
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import SRC
from tests.test_general import GeneralTests, UNITS
from pack_io import read_pack

ARMIES = {
    'mixed': 'swords swords spears spears archers archers knights knights',
    'bows': 'spears swords spears archers archers archers archers knights',
    'horse': 'swords spears spears knights knights knights knights archers',
    'line': 'swords swords plate spears spears swords knights knights',
    'guns': 'swords swords spears spears guns guns guns knights',
    'heavy': 'plate plate swords spears giant knights archers archers',
}
FULL_ARMIES = {
    'balanced20': 'plate plate swords swords spears spears swords swords '
                  'knights knights knights knights archers archers guns guns archers archers giant giant',
    'mobile20': 'swords swords spears spears plate plate knights knights knights knights '
                'knights knights knights knights archers archers archers archers spears spears',
    'ranged20': 'plate plate spears spears swords swords knights knights spears spears '
                'archers archers archers archers archers archers guns guns guns guns',
}
MAPS = {'plain': (360, None), 'pass': (310, 34), 'close': (190, None)}
MOCK = [(ROOT / 'tests' / name).read_text(encoding='utf8')
        for name in ['native_proxy.lua', 'command_arena.lua']]


class PackedCommander(dict):
    """Script overrides and the numeric roster actually embedded at build time."""

    def __init__(self, battle):
        start = battle.index('-- Battle commander')
        end = battle.index('-- Separate battle runtime:', start)
        super().__init__({SRC / 'ingame/general.lua': battle[start:end], SRC / 'ingame/general_tactics.lua': ''})
        header = battle.partition('local GENERAL_DATA = ')[2].split('\n', 1)[0]
        self.free_fire_default = '["friendly_fire_off"]=true' in header
        data = header.partition('["units"]={')[2].partition('},["uses"]=')[0]
        rows = re.findall(r'\["([^"]+)"\]=\{([^{}]*)\}', data)
        self.units = {key: json.loads('[' + values + ']') for key, values in rows}
        if not self.units or len(self.units) != data.count('["'):
            raise ValueError('Expected a complete numeric unit table in the commander pack')


def load_pair(pack):
    if not pack:
        return {}
    battle = read_pack(pack)[r'script\battle\mod\wh3pt_battle.lua'].decode('utf8')
    return PackedCommander(battle)


def match(pair, roster, terrain, seed, enemy):
    read = Path.read_text
    def source(file, *args, **kwargs):
        return pair[file] if file in pair else read(file, *args, **kwargs)
    m = GeneralTests()
    with patch.object(Path, 'read_text', source):
        m.setUp()
    for script in MOCK:
        m.lua.execute(script)
    gap, m.g.obstacle = MAPS[terrain]
    rng = random.Random(seed)
    # Identical mirror deployments and stat rows, no trainer buffs or magic.
    full = roster in FULL_ARMIES
    for i, key in enumerate((FULL_ARMIES if full else ARMIES)[roster].split()):
        _, cost, armour, large, inf, shield, atk, defence, charge, hp, dmg, ap, interval, splash, _ = UNITS[key]
        horse, giant, bow = key == 'knights', key == 'giant', key in ('archers', 'guns')
        size = 1 if giant else 60 if horse else 100
        reach = 145 if key == 'guns' else 165 if bow else 0
        if full:
            # Ten files, mirrored within each rank. Alternate the support
            # spacing with the seed. No overlap between the two ranks.
            file = (i % 10) // 2 + .5
            x = (1 if i % 2 else -1) * file * (44 + seed % 13) + rng.uniform(-3,3)
            z = gap/2 + (60 if i >= 10 else 0) + rng.uniform(-5,5)
        else:
            x = [-48, 48, -100, 100, -25, 25, -152, 152][i] + rng.uniform(-10,10)
            z = gap/2 + (46 if bow else 0) + rng.uniform(-8,8)
        for add, side in [(m.player, -1), (m.enemy, 1)]:
            add(key, x, z*side, class_='cav_shk' if horse else 'inf_mis' if bow else 'inf_mel',
                speed=9 if horse else 6 if giant else 5, men=size, initial=size, attack=atk, defence=defence,
                value=cost, hp_each=hp, armour=armour, charge=charge, damage=dmg, ap=ap, splash=splash,
                interval=interval, vs_large=large, vs_inf=inf, large=horse or giant, block=shield,
                cavalry=horse, spear=key=='spears', reach=reach, ammo=24 if bow else 0, start_ammo=24 if bow else 0,
                missile=22 if key=='guns' else 17, direct=key=='guns', cadence=8000, reload=0,
                behaviours={'fire_at_will': True} if bow else {})
    m.g.attacker_side = True
    m.go('auto')
    player, opponent, seconds, orders = m.g.duel(m.general, enemy, 600)
    for log in m.g.env_logs.values():
        if 'tick failed' in log or 'order refused' in log:
            raise RuntimeError(log)
    result = 'win' if player and not opponent else 'loss' if opponent and not player else 'draw'
    return dict(army=roster, map=terrain, seed=seed, opponent=enemy, outcome=result,
                remaining=round(player,4), opposing=round(opponent,4), seconds=seconds, orders=orders)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pack', type=Path, help='Override both commander modules with the Lua in a local pack')
    parser.add_argument('--csv', type=Path)
    parser.add_argument('--full', action='store_true', help='20 units per army, two ranks')
    parser.add_argument('--seeds', type=int, nargs='+', default=[41, 83])
    args = parser.parse_args()
    pair = load_pair(args.pack)
    results = [match(pair, army, terrain, seed, enemy)
               for seed in args.seeds for army in (FULL_ARMIES if args.full else ARMIES) for terrain in MAPS for enemy in ('groups','proxy')]
    for key in ('army', 'opponent', 'map', None):
        for value in sorted({r.get(key,'all') for r in results}):
            subset = [r for r in results if r.get(key,'all') == value]
            print(value, *(sum(r['outcome']==x for r in subset) for x in ['win','draw','loss']),
                  'mean remaining differential %+.2f' % mean(r['remaining']-r['opposing'] for r in subset))
    if args.csv:
        with args.csv.open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=results[0])
            writer.writeheader()
            writer.writerows(results)


if __name__ == '__main__':
    main()
