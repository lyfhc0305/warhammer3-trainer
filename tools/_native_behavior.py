"""Extract observable native AI rules from the fair 20:52 A/B log."""
from pathlib import Path
import sys
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from trainer_core import GAME

WHEN = '2026-12-11 20:52'


def parse_kv(parts):
    d = {}
    for p in parts:
        if '=' in p:
            k, v = p.split('=', 1)
            d[k] = v
    return d


def main():
    rows = []
    in_b = False
    for ln in (Path(GAME) / 'wh3pt_general.log').read_text(encoding='utf-8', errors='replace').splitlines():
        bits = ln.split('\t')
        if len(bits) < 2:
            continue
        try:
            t = int(bits[0])
        except ValueError:
            continue
        ev, kv = bits[1], parse_kv(bits[2:])
        if ev == 'battle':
            in_b = (kv.get('when') or '').startswith(WHEN)
            if in_b:
                rows = [(t, ev, kv)]
            continue
        if in_b:
            rows.append((t, ev, kv))

    t0 = rows[0][0]
    # Track each us unit over time: position, ammo, melee, hp
    series = defaultdict(list)
    first = {}
    for t, ev, kv in rows:
        if ev != 'unit' or kv.get('side') != 'us':
            continue
        uid = kv['id']
        rel = (t - t0) / 1000
        rec = {
            't': rel, 'x': float(kv['x']), 'z': float(kv['z']), 'hp': float(kv['hp']),
            'men': int(kv['men']), 'ammo': int(kv['ammo']) if kv.get('ammo') is not None else None,
            'melee': kv.get('melee') == 'true', 'rout': kv.get('rout') == 'true',
            'key': kv.get('key'), 'pace': float(kv['pace']) if kv.get('pace') else 0,
            'order': kv.get('order'), 'shot_at': kv.get('shot_at') == 'true',
        }
        if uid not in first:
            first[uid] = rec
        series[uid].append(rec)

    print('=== start positions / roles ===')
    for uid, rec in sorted(first.items(), key=lambda i: i[1]['x']):
        print(f"{uid} {rec['key']}: ({rec['x']:.0f},{rec['z']:.0f}) men={rec['men']} ammo={rec['ammo']}")

    print('\n=== movement: z progress (toward enemy +z) ===')
    for uid, pts in series.items():
        key = pts[0]['key']
        samples = []
        for want in (0, 30, 60, 80, 90, 120, 150, 180):
            hit = min(pts, key=lambda p: abs(p['t'] - want))
            if abs(hit['t'] - want) < 8:
                samples.append(f"{want}s z={hit['z']:.0f} pace={hit['pace']:.1f} melee={hit['melee']}")
        print(key, '|', ' ; '.join(samples))

    print('\n=== first melee / first ammo spend ===')
    for uid, pts in series.items():
        key = pts[0]['key']
        melee_t = next((p['t'] for p in pts if p['melee']), None)
        ammo0 = pts[0]['ammo']
        ammo_t = None
        if ammo0 is not None:
            ammo_t = next((p['t'] for p in pts if p['ammo'] is not None and p['ammo'] < ammo0), None)
        print(f"{key}: melee@{melee_t} ammo_drop@{ammo_t} start_ammo={ammo0}")

    print('\n=== cavalry vs infantry engagement order ===')
    events = []
    for uid, pts in series.items():
        for p in pts:
            if p['melee']:
                events.append((p['t'], pts[0]['key'], 'melee'))
                break
        ammo0 = pts[0]['ammo']
        if ammo0 is not None:
            for p in pts:
                if p['ammo'] is not None and p['ammo'] < ammo0:
                    events.append((p['t'], pts[0]['key'], f"shot->{p['ammo']}"))
                    break
    for t, key, kind in sorted(events):
        print(f"  {t:6.1f}s {kind:12} {key}")


if __name__ == '__main__':
    main()
