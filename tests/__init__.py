"""Puts src/ on the import path for `python -m unittest discover -s tests -t .`."""
import atexit
import copy
from functools import lru_cache
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
REFERENCE = ROOT / 'reference'
sys.path.insert(0, str(SRC))

from trainer_core import GAME

requires_game = unittest.skipUnless(GAME and (Path(GAME) / 'data/db.pack').is_file(),
                                    '需要本机游戏数据。可用 WH3_GAME_DIR 指定安装目录')

_DB_CACHE_DIR = None
_DB_CACHE_FILES = {}


def link_stock_db(dest, source=None):
    """Hardlink a process-local copy of stock db.pack onto the temp drive."""
    global _DB_CACHE_DIR
    src = Path(source) if source is not None else Path(GAME) / 'data/db.pack'
    key = str(src.resolve()).casefold()
    master = _DB_CACHE_FILES.get(key)
    if master is None or not master.is_file():
        if _DB_CACHE_DIR is None:
            _DB_CACHE_DIR = tempfile.TemporaryDirectory(prefix='wh3pt_db_cache_')
            atexit.register(_DB_CACHE_DIR.cleanup)
        master = Path(_DB_CACHE_DIR.name) / f'{len(_DB_CACHE_FILES)}_{src.name}'
        shutil.copy2(src, master)
        _DB_CACHE_FILES[key] = master
    try:
        os.link(master, dest)
    except OSError:
        shutil.copy2(master, dest)


@lru_cache(maxsize=1)
def _default_ingame_raw():
    from build_ingame import build_ingame
    return build_ingame()


def default_ingame():
    """Return cached default build_ingame() payload and a fresh copy of report."""
    payload, report = _default_ingame_raw()
    return payload, copy.deepcopy(report)


@lru_cache(maxsize=1)
def _default_ingame_files_raw():
    from pack_io import read_pack_bytes
    return read_pack_bytes(_default_ingame_raw()[0])


def default_ingame_files():
    """Return a shallow dict copy of the unpacked default build_ingame() pack."""
    return dict(_default_ingame_files_raw())
