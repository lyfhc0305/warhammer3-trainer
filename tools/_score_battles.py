"""Score wh3pt_general.log battles for auto vs native comparison."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from trainer_core import GAME


def parse_kv(parts):
    d = {}
    for p in parts:
        if '=' in p:
            k, v = p.split('=', 1)
            d[k] = v
    return d


def load_battles(path):
    battles, cur = [], None
    for ln in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
        bits = ln.split('\t')
        if len(bits) < 2:
            continue
        try:
            t = int(bits[0])
        except ValueError:
            continue
        ev, kv = bits[1], parse_kv(bits[2:])
        if ev == 'battle':
            if cur:
                battles.append(cur)
            cur = {
                't0': t, 't': t, 'meta': kv, 'fields': [], 'ends': [], 'notes': [],
                'units_last': {}, 'phases': [], 'orders': 0, 'raids': 0,
            }
        if not cur:
            continue
        cur['t'] = t
        if ev == 'field':
            cur['fields'].append((t, kv))
        elif ev == 'end':
            cur['ends'].append((t, kv))
        elif ev == 'note':
            cur['notes'].append((t, kv))
            text = kv.get('text') or ''
            if text.startswith('phase:'):
                cur['phases'].append((t, text.split(':', 1)[-1].strip()))
        elif ev == 'unit' and kv.get('side') == 'us':
            cur['units_last'][kv.get('id')] = kv
        elif ev == 'order':
            cur['orders'] += 1
        elif ev == 'raid':
            cur['raids'] += 1
    if cur:
        battles.append(cur)
    return battles


def score(b):
    m = b['meta']
    dur = (b['t'] - b['t0']) / 1000
    power = b['fields'][-1][1].get('power') if b['fields'] else None
    us = list(b['units_last'].values())
    hps = [float(u['hp']) for u in us if 'hp' in u]
    mean_hp = sum(hps) / len(hps) if hps else None
    alive = sum(1 for u in us if float(u.get('hp') or 0) > 0.02 and u.get('rout') != 'true')
    crashed = any('停止' in (n.get('text') or '') for _, n in b['notes'])
    battle_at = next((t for t, p in b['phases'] if p == 'battle'), None)
    return {
        'when': m.get('when'), 'version': m.get('version'), 'doctrine': m.get('doctrine'),
        'type': m.get('type'), 'friends': m.get('friends'), 'enemies': m.get('enemies'),
        'dur': dur, 'power': int(power) if power and power.isdigit() else power,
        'mean_hp': round(mean_hp, 3) if mean_hp is not None else None,
        'alive': alive, 'units': len(us), 'crashed': crashed,
        'raids': b['raids'], 'orders': b['orders'],
        'to_battle': None if battle_at is None else (battle_at - b['t0']) / 1000,
        'keys': sorted({u.get('key') for u in us if u.get('key')}),
    }


def main():
    path = Path(GAME) / 'wh3pt_general.log'
    battles = [score(b) for b in load_battles(path)]
    print('battles', len(battles))
    # Focus on recent land/custom fights with both doctrines.
    interesting = [b for b in battles if b['type'] in (
        'land_normal', 'land_ambush', 'land', 'pitched_battle', None, 'unspecified'
    ) or (b['type'] or '').startswith('land') or b['type'] in ('settlement_standard',)]
    # Print last 25 non-tiny
    shown = [b for b in battles if (b['friends'] or '0') not in ('0', '1')][-25:]
    for b in shown:
        print(
            f"{b['when']} v={b['version']} doc={b['doctrine']} type={b['type']} "
            f"n={b['friends']}/{b['enemies']} dur={b['dur']:.0f}s power={b['power']} "
            f"hp={b['mean_hp']} alive={b['alive']}/{b['units']} to_battle={b['to_battle']} "
            f"raids={b['raids']} crash={b['crashed']}"
        )
    # Pair fair HEF-like recent autos vs natives by roster overlap
    print('--- candidates with star dragon or silver helms ---')
    for b in battles:
        keys = ' '.join(b['keys'])
        if 'star_dragon' in keys or 'silver_helms' in keys or 'hef_cav' in keys:
            if b['dur'] > 60:
                print(
                    f"{b['when']} v={b['version']} doc={b['doctrine']} dur={b['dur']:.0f} "
                    f"power={b['power']} hp={b['mean_hp']} to_battle={b['to_battle']} "
                    f"raids={b['raids']} n={b['friends']}"
                )


if __name__ == '__main__':
    main()
