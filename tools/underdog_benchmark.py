"""Compare controllers with fewer and/or cheaper cards against the same two offline opponents."""
import argparse
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import faction_benchmark as fb

TIERS = ('同队数低预算', '少四分之一', '少约四成')


def trimmed(army, tier, rng):
    """Keep characters and sample by cost only. Never use combat results."""
    size = len(army.units)
    target = round(size * (0.75 if tier == TIERS[1] else 0.60))
    removable = [i for i,c in enumerate(army.units) if c.role not in ('lord','hero')]
    # Approximate the desired percentage without sorting by quality or faction.
    def score(drop):
        cost = sum(army.units[j].price for j in drop)
        return abs(cost * size - army.price * (size-target))
    drop = min((rng.sample(removable,size-target) for _ in range(72)), key=score)
    units = tuple(c for i,c in enumerate(army.units) if i not in drop)
    guests = tuple((src,k) for src,k in army.allied if any(c.key == k for c in units))
    return fb.Army(army.faction,army.style,units,guests)


def adjust(army, pool, desired, rng):
    """Exchange regular cards for comparable roles at the target total price."""
    cards = list(army.units)
    moves = list(range(1,len(cards)-len(army.allied)))
    rng.shuffle(moves)
    while moves:
        gap = desired - sum(c.price for c in cards)
        if abs(gap)<25:
            break
        seen = {c.land for c in cards}
        counts = Counter(c.key for c in cards)
        best = None
        for j in moves:
            a = cards[j]
            if counts[a.key]>1 or a.role=='hero':
                continue
            for c in pool:
                diff = abs(gap+a.price-c.price)
                if c.land in seen or diff>=abs(gap):
                    continue
                score = diff + (0 if a.role==c.role else 225)
                if best is None or score<best[0]:
                    best = score,j,c
        if not best:
            break
        _,j,c = best
        cards[j] = c
        moves.remove(j)
    return fb.Army(army.faction,army.style,tuple(cards),army.allied)


def paired_armies(pools, seed, allied=False, repeated=False):
    """Find a complete equal-cost draw before assigning strengths."""
    # Some roster pairs have no exact price match among the generated
    # candidates. Retry the whole draw before simulating any battle.
    for attempt in range(10):
        try:
            return list(fb.schedule(pools,seed+attempt,allied,repeat_core=repeated))
        except ValueError as exc:
            if not str(exc).startswith('No equal cost pair') or attempt==9:
                raise


def schedule(pools, seed, allied=False, repeated=False):
    """Each matchup supplies two directions. Only the trainer faces a deficit."""
    regular = {k:fb.options(v)['any'] for k,v in pools.items()}
    rng = random.Random(seed+194)
    pairs = paired_armies(pools, seed, allied, repeated)
    for index, (left,right,terrain,opponent,start) in enumerate(pairs,1):
        for side,ours,theirs in [('A',left,right),('B',right,left)]:
            for tier in TIERS:
                a,b = ours,theirs
                if tier==TIERS[0]:
                    a = adjust(ours,regular[ours.faction],round(ours.price*.85),rng)
                    if a.price>theirs.price*.87:
                        b = adjust(theirs,regular[theirs.faction],round(a.price/.85),rng)
                else:
                    a = trimmed(ours,tier,rng)
                if a.price>=b.price:
                    raise ValueError(f'Cannot lower budget for {a.faction} vs {b.faction}')
                yield tier,(index,side,a,b,terrain,opponent,start)


def battle(entry):
    tier,task = entry
    return dict(难度=tier, **fb.duel(task,underdog=True))


def roster(entries):
    labels = fb.chinese_labels(fb.GAME)
    for tier,(index,side,a,b,*_) in entries:
        for line in fb.army_rows([(a,b)],labels):
            line['对阵']=index
            line['编组']='我方' if line['编组']=='A' else '对方'
            yield dict(难度=tier,操控方=side,**line)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seed', type=int, default=3989)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--pack', type=Path)
    p.add_argument('--jobs', type=int, default=10)
    p.add_argument('--allies', action='store_true')
    p.add_argument('--repeat-core', action='store_true')
    p.add_argument('--rosters-only', action='store_true')
    args=p.parse_args()
    data,pools=fb.database(fb.GAME)
    entries=list(schedule(pools,args.seed,args.allies,args.repeat_core))
    args.out.mkdir(parents=True,exist_ok=True)
    fb.write_rows(args.out/'配军.csv',list(roster(entries)))
    if args.rosters_only:
        return
    with ProcessPoolExecutor(max_workers=args.jobs,initializer=fb.prepare,
                             initargs=(data,fb.arena.load_pair(args.pack))) as pool:
        results=list(pool.map(battle,entries,chunksize=6))
    fb.write_rows(args.out/'战果.csv',results)
    for tier in TIERS:
        print(tier,Counter(x['结果'] for x in results if x['难度']==tier))


if __name__=='__main__':
    main()
