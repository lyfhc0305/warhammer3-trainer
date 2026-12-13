"""Cache hits are conditional on current inputs and the original pack checks."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_compat import FakeGame, table
from game_compat import MANIFEST, addon_record, make_manifest, seal_manifest, MARKER_FILE, MARKER
from pack_io import write_pack
from trainer_core import VERSION
import ingame_installer as inst
import install_cache as cache


class InstallCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = FakeGame(self.root, {'main_units_tables': table(7, b'a')})
        self.data = self.game.path / 'data'
        self.reference = self.root / 'ref'
        self.reference.mkdir()
        self.enterContext(patch.object(cache, 'user_data_dir', return_value=self.root / 'profile'))
        self.enterContext(patch.object(inst, 'REFERENCE', self.reference))
        self.opts = {'agent_ai': True, 'agent_ai_value': 45}
        self.cache = cache.cache_path('pack', self.game.path)
        self.build = self.enterContext(patch('build_ingame.build_ingame', side_effect=self.generate))

    def generate(self, game, addons, local_dir):
        scan = dict(enabled=True, ids=['current'])
        files = {MARKER_FILE: MARKER, 'wh3pt_mode.txt': b'ingame-v2',
                 MANIFEST: make_manifest(game, [], VERSION, addon_record(addons, addons), buff_scan=scan)}
        seal_manifest(files)
        return write_pack(files), dict(buff_scan=scan)

    def prepare(self):
        return inst.prepare_payload(self.game.path, self.opts)

    def test_identical_inputs_verify_again_without_rebuild(self):
        expected = self.prepare()
        with patch.object(inst, 'verify_game', wraps=inst.verify_game) as verify, \
                patch.object(inst, 'check_compatibility', wraps=inst.check_compatibility) as check:
            self.assertEqual(self.prepare(), expected)
            verify.assert_called_once()
            check.assert_called_once()
        self.assertEqual(self.build.call_count, 1)

    def test_option_database_translation_and_reference_changes(self):
        self.prepare()
        self.opts['agent_ai_value'] = 46
        self.prepare()
        self.game.write({'main_units_tables': table(7, b'b')})
        self.prepare()
        (self.data / 'local_cn.pack').write_bytes(b'local')
        self.prepare()
        (self.reference / 'example.pack').write_bytes(b'ref')
        self.prepare()
        self.assertEqual(self.build.call_count, 5)

    def test_campaign_and_game_build_changes(self):
        from slot_expansion import CAMPAIGNS
        for campaign in CAMPAIGNS:
            path = self.data / 'campaigns' / campaign / 'startpos.esf'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'original')
        def key():
            return cache.pack_key(self.game.path, {'slots': True}, self.reference)
        before = key()
        path.write_bytes(b'modified')
        after = key()
        self.assertNotEqual(before, after)
        with patch('game_compat.steam_build', return_value='different'):
            self.assertNotEqual(after, key())

    def test_truncated_or_mismatched_cache_rebuilds(self):
        payload = self.prepare()
        self.cache.write_bytes(self.cache.read_bytes()[:-1])
        self.assertEqual(self.prepare(), payload)
        key = cache.pack_key(self.game.path, self.opts, self.reference)
        wrong, _ = self.generate(self.game.path, {'cap': True}, self.reference)
        cache.write(self.cache, key, wrong)
        self.assertEqual(self.prepare(), payload)
        cache.write(self.cache, key, payload.replace(b'ingame-v2', b'ingame-XX'))
        self.assertEqual(self.prepare(), payload)
        self.assertEqual(self.build.call_count, 4)

    def test_unwritable_cache_is_optional(self):
        with patch.object(cache, 'atomic_write', side_effect=OSError('disk full')):
            self.assertTrue(self.prepare())
        self.assertFalse(self.cache.exists())
