"""Rebuildable, per-user cache. Cache failures never bypass validation."""
import hashlib
import json
import os
from pathlib import Path
import sys

import game_compat
from trainer_core import FROZEN, ROOT, VERSION, atomic_write, discover, user_data_dir


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def cache_path(kind, directory):
    key = fingerprint(os.path.normcase(str(Path(directory).resolve())))
    return user_data_dir() / 'cache' / f'{kind}-{key}.bin'


def read(path, key):
    # Bind metadata and bytes together in one atomic file. Never deserialize code.
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open('rb') as f:
            if f.read(64) != key.encode('ascii'):
                return None
            expected = f.read(32)
            data = f.read()
        if expected == hashlib.sha256(key.encode('ascii') + data).digest():
            return data
    except OSError:
        pass
    return None


def write(path, key, data):
    try:
        if not path.is_symlink() and not path.parent.is_symlink() and not path.parent.is_junction():
            tag = key.encode('ascii')
            atomic_write(path, tag + hashlib.sha256(tag + data).digest() + data)
    except OSError:
        pass  # A read-only or full cache must not prevent installation.


def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


_UNSET = object()


def pack_key(game, selected, reference, *, mixer=_UNSET):
    from slot_expansion import CAMPAIGNS
    from strategic_data import localisation_path
    data = game / 'data'
    sources = {'db': data / 'db.pack'}
    locale = localisation_path(game)
    if locale:
        sources[locale.name] = locale
    if selected.get('slots'):
        if mixer is _UNSET:
            from mixer_slots import resolve
            mixer = resolve(game)
        selected = dict(selected, map_sources=mixer.identity if mixer else None)
        for campaign in CAMPAIGNS:
            sources[campaign] = data / 'campaigns' / campaign / 'startpos.esf'
    if FROZEN:
        # PyInstaller uses a different extraction directory on every launch.
        sources['installer'] = Path(sys.executable)
    else:
        for path in ROOT.rglob('*'):
            if path.suffix in ('.py', '.lua', '.xml', '.json') and path.is_file():
                sources['code/' + path.relative_to(ROOT).as_posix()] = path
    for path in reference.rglob('*.pack'):
        sources['references/' + path.relative_to(reference).as_posix()] = path
    for mod, path in discover(game, local_dir=reference).items():
        if path:
            sources['mod/' + mod] = path
    return fingerprint([VERSION, game_compat.game_version(game), game_compat.steam_build(game),
                        game_compat.ui_file_fingerprints(game),
                        selected, {name: file_hash(path) for name, path in sources.items()}])


def save_key(manifest, capital, minor):
    return fingerprint([VERSION, capital, minor, manifest.get('game_version'), manifest.get('steam_build'),
                        manifest.get('database_sha256'), manifest.get('startpos'), manifest.get('mixer_compat')])


def verified_saves(path, key):
    try:
        entries = json.loads(read(path, key) or b'[]')
        if isinstance(entries, list) and all(isinstance(v, str) and len(v) == 64 for v in entries):
            return set(entries)
    except (ValueError, RecursionError):
        pass
    return set()
