"""Paired equal-strength, true mirror and advantage drills. All orders come from the selected Lua pack."""
import argparse
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import faction_benchmark as fb, underdog_benchmark as weak

TIERS = ('同兵牌镜像', '跨阵营等预算', '同队数预算优势', '对手少四分之一', '对手少约四成')


def schedule(pools, seed, allied=False, repeated=False, tiers=TIERS):
    """Test both sides as the stronger faction. Keep the weaker side's original deployment seed."""
    if TIERS[0] in tiers or TIERS[1] in tiers:
        for idx, side, a, b, *battle_info in fb.tasks(weak.paired_armies(pools, seed, allied, repeated)):
            if TIERS[0] in tiers:
                yield TIERS[0], (idx, side, a, a, *battle_info)
            if TIERS[1] in tiers:
                yield TIERS[1], (idx, side, a, b, *battle_info)
    if set(TIERS[2:]).intersection(tiers):
        for small, (idx, side, a, b, *battle_info) in weak.schedule(pools, seed, allied, repeated):
            tier = TIERS[2 + weak.TIERS.index(small)]
            if tier in tiers:
                yield tier, (idx, 'B' if side == 'A' else 'A', b, a, *battle_info)


def battle(entry, *, range_bonus=0, free_fire=None):
    tier, task = entry
    if tier not in TIERS:
        raise ValueError(tier)
    if tier == TIERS[0] and task[2].units != task[3].units:
        raise ValueError('A mirror needs identical cards in the same positions')
    # The battle UI loads the pack's default, then applies a saved manual choice.
    if free_fire is None:
        free_fire = getattr(fb.PAIR, 'free_fire_default', False)
    result = fb.duel(task, advantage=tier in TIERS[2:], range_bonus=range_bonus, free_fire=free_fire)
    if '每方队数' in result:
        n, cost = result.pop('每方队数'), result.pop('各方预算')
        result.update(我方队数=n, 对方队数=n, 我方预算=cost, 对方预算=cost, 预算比例=1.0)
    if range_bonus or free_fire:
        result.update(我方射程加成百分比=range_bonus, 远程无视友军='开' if free_fire else '关')
    return dict(类型=tier, **result)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--seed', type=int, default=3989)
    cli.add_argument('--pack', type=Path)
    cli.add_argument('--out', type=Path, required=True)
    cli.add_argument('--jobs', type=int, default=10)
    cli.add_argument('--allies', action='store_true')
    cli.add_argument('--repeat-core', action='store_true')
    cli.add_argument('--tiers', choices=TIERS, nargs='+', default=TIERS)
    cli.add_argument('--range-bonus', type=float, default=0, help='Player-only effective range bonus in percent')
    cli.add_argument('--free-fire', action=argparse.BooleanOptionalAction, default=None,
                     help='Override the pack default for shooting near allies. Physical LOS stays on.')
    args = cli.parse_args()
    if not 0 <= args.range_bonus <= 1000:
        cli.error('Expected a range bonus between 0 and 1000 percent')
    profiles, pools = fb.database(fb.GAME)
    entries = list(schedule(pools, args.seed, args.allies, args.repeat_core, args.tiers))
    args.out.mkdir(parents=True, exist_ok=True)
    fb.write_rows(args.out / '配军.csv', list(weak.roster(entries)))
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=fb.prepare,
                             initargs=(profiles, fb.arena.load_pair(args.pack))) as pool:
        run = partial(battle, range_bonus=args.range_bonus, free_fire=args.free_fire)
        results = list(pool.map(run, entries, chunksize=6))
    fb.write_rows(args.out / '战果.csv', results)
    for tier in args.tiers:
        print(tier, Counter(r['结果'] for r in results if r['类型'] == tier))


if __name__ == '__main__':
    main()
