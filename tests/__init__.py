"""Puts src/ on the import path for `python -m unittest discover -s tests -t .`."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
REFERENCE = ROOT / 'reference'
sys.path.insert(0, str(SRC))

from trainer_core import GAME

requires_game = unittest.skipUnless(GAME and (Path(GAME) / 'data/db.pack').is_file(),
                                    '需要本机游戏数据。可用 WH3_GAME_DIR 指定安装目录')
