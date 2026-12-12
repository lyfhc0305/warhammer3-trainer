"""Deep-dive the fair HEF vs CST A/B fights in wh3pt_general.log."""
from pathlib import Path
import sys
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from trainer_core import GAME


def parse_kv(parts):
    d = {}
    for p in parts:
        if '=' in p:
            k, v = p.split('=', 1)
            d[k] = v
    return d


def battle_slice(when_prefix):
    path = Path(GAME) / 'wh3pt_general.log'
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    in_b, rows = False, []
    for ln in lines:
        bits = ln.split('\t')
        if len(bits) < 2:
            continue
        try:
            t = int(bits[0])
        except ValueError:
            continue
        ev, kv = bits[1], parse_kv(bits[2:])
        if ev == 'battle':
            in_b = (kv.get('when') or '').startswith(when_prefix)
            if in_b:
                rows = [(t, ev, kv)]
            continue
        if in_b:
            rows.append((t, ev, kv))
    return rows


def summarize(when, label):
    rows = battle_slice(when)
    if not rows:
        print(label, 'NOT FOUND')
        return
    t0 = rows[0][0]
    print(f'\n=== {label} when={when} ===')
    phases, fields, raids_by_unit = [], [], defaultdict(int)
    ammo_first, melee_first, dead = {}, {}, {}
    last_us = {}
    for t, ev, kv in rows:
        rel = (t - t0) / 1000
        if ev == 'note' and (kv.get('text') or '').startswith('phase:'):
            phases.append((rel, kv['text']))
        if ev == 'field':
            fields.append((rel, kv))
        if ev == 'raid':
            raids_by_unit[kv.get('unit') or kv.get('key') or '?'] += 1
        if ev == 'unit' and kv.get('side') == 'us':
            key, uid = kv.get('key'), kv.get('id')
            last_us[uid] = (rel, kv)
            ammo = kv.get('ammo')
            if ammo is not None and uid not in ammo_first and ammo != kv.get('start'):
                # first drop from full is hard; track first time ammo present and later drops
                pass
            if ammo is not None:
                ammo_first.setdefault(uid, []).append((rel, int(ammo), key))
            if kv.get('melee') == 'true':
                melee_first.setdefault(uid, rel)
            if float(kv.get('hp') or 1) <= 0.02 or kv.get('rout') == 'true':
                dead.setdefault(uid, (rel, key, kv.get('hp'), kv.get('rout')))
    print('phases:', phases[:8], '...' if len(phases) > 8 else '')
    print('raid counts by unit id:', dict(sorted(raids_by_unit.items(), key=lambda x: -x[1])[:8]))
    print('first melees:')
    for uid, rel in sorted(melee_first.items(), key=lambda x: x[1])[:12]:
        kv = last_us.get(uid, (None, {}))[1]
        print(f'  {rel:6.1f}s {kv.get("key")} id={uid}')
    print('deaths/routs:')
    for uid, (rel, key, hp, rout) in sorted(dead.items(), key=lambda x: x[1][0]):
        print(f'  {rel:6.1f}s {key} hp={hp} rout={rout}')
    # ammo depletion timeline for shooters
    print('ammo timeline (first/last):')
    for uid, series in ammo_first.items():
        if len(series) < 2:
            continue
        first, last = series[0], series[-1]
        if first[1] == last[1]:
            continue
        print(f'  {first[2]}: {first[0]:.0f}s ammo={first[1]} -> {last[0]:.0f}s ammo={last[1]}')
    # field every ~30s
    print('field snapshots:')
    step = 0
    for rel, kv in fields:
        if rel >= step:
            print(f'  {rel:6.1f}s phase={kv.get("phase")} gap={kv.get("gap")} fights={kv.get("fights")} '
                  f'power={kv.get("power")} enemy={kv.get("enemy_power")} under_fire={kv.get("under_fire")}')
            step += 30


def main():
    summarize('2026-12-11 20:52', 'NATIVE baseline')
    summarize('2026-12-11 21:27', 'AUTO 2.22.13')
    summarize('2026-12-11 21:09', 'AUTO 2.22.8 earlier')


if __name__ == '__main__':
    main()
