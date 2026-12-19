"""Installation-only save migration, always confined to disposable directories."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import slot_resume as resume
from game_compat import Compatibility, addon_record


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch('install_cache.user_data_dir', return_value=self.root / 'profile'))
        self.saves = self.root / 'save_games'
        self.saves.mkdir()
        self.backups = self.root / 'backups'
        self.sessions = {}
        self.start = 1740000000
        for name, value in [('saves_dir', self.saves), ('backups_dir', self.backups), ('running', False)]:
            self.enterContext(patch.object(resume, name, return_value=value))
        self.enterContext(patch.object(resume, '_campaign_key', side_effect=lambda p: self.sessions[p]))
        self.expand = self.enterContext(patch.object(resume, 'expand', side_effect=self.convert))

    def save(self, name, time, session='A'):
        p = self.saves / (name + '.save')
        p.write_bytes(name.encode())
        os.utime(p, (self.start + time,) * 2)
        self.sessions[p] = session
        return p

    @staticmethod
    def convert(data, capital, minor):
        if data.startswith(b'expanded'):
            return data, {}
        return b'expanded' + data, {'city': 2}

    def test_per_session_latest_and_latest_manual_preserve_resume_order(self):
        older = self.save('同派系_自动保存.111', 1)
        first = self.save('同派系_自动保存.211', 3)
        second = self.save('同派系_自动保存.122', 2, 'B')
        manual = self.save('手动档.222', 5, 'B')
        other = self.save('较早手动.123', 4)
        plan = resume.preview()
        self.assertEqual(plan.recent, manual)
        self.assertEqual([x.source for x in plan.selected], [manual, first, second])
        original = {p: p.read_bytes() for p in self.saves.iterdir()}
        summary, notes, failed = resume.adapt_saves(plan, 12, 6)
        self.assertFalse(failed, notes)
        self.assertIn('扩容 3 份', summary)
        self.assertEqual({p.name: p.read_bytes() for p in self.backups.rglob('*.save')},
                         {p.name: original[p] for p in (first, second, manual)})
        for p in (older, other):
            self.assertEqual(p.read_bytes(), original[p])
        after = resume.preview()
        self.assertEqual(after.snapshot, plan.snapshot)
        self.assertEqual(after.recent, manual)
        self.assertFalse(resume.adapt_saves(after, 12, 6)[2])
        self.assertEqual(len(list(self.backups.iterdir())), 1)
        self.assertEqual(resume.preview(), after)

    def test_recent_auto_deduplicated_and_localized(self):
        self.save('氏族_自動儲存.111', 1)
        self.save('Clan_Auto-save.211', 3)
        newest = self.save('氏族_自动保存.311', 4)
        plan = resume.preview()
        self.assertEqual([x.source for x in plan.selected], [newest])
        self.assertFalse(plan.errors)
        self.assertFalse(resume._auto('氏族_自动保存（扩容12-6）'))

    def test_no_saves_and_tied_timestamps(self):
        self.assertFalse(resume.adapt_saves(resume.preview(), 12, 6)[2])
        self.save('A_自动保存.111', 1)
        self.save('A_自动保存.211', 1)
        plan = resume.preview()
        self.assertFalse(plan.selected)
        self.assertTrue(plan.errors)
        self.assertFalse(self.backups.exists())

    def test_new_save_arrives_after_selection(self):
        first = self.save('自动保存', 1)
        plan = resume.preview()
        self.save('new', 2)
        self.assertTrue(resume.adapt_saves(plan, 10, 6)[2])
        self.assertFalse(self.backups.exists())
        self.assertEqual(first.read_bytes(), '自动保存'.encode())

    def test_backup_failure_leaves_source_and_other_files_untouched(self):
        source = self.save('manual', 1)
        with patch.object(resume, '_write_checked', side_effect=OSError('disk full')):
            summary, notes, failed = resume.adapt_saves(resume.preview(), 12, 6)
        self.assertTrue(failed)
        self.assertIn('disk full', notes)
        self.assertFalse(list(self.backups.rglob('*.save')))
        self.assertEqual(source.read_bytes(), b'manual')
        self.assertEqual(list(self.saves.iterdir()), [source])

    def test_game_start_before_publish_keeps_original(self):
        source = self.save('manual', 1)
        with patch.object(resume, 'running', side_effect=[False, True]):
            self.assertTrue(resume.adapt_saves(resume.preview(), 12, 6)[2])
        self.assertEqual(source.read_bytes(), b'manual')
        self.assertEqual(list(self.saves.iterdir()), [source])

    def test_changed_content_with_same_time_never_overwritten(self):
        source = self.save('manual', 1)
        def change(data, *args):
            stamp = source.stat().st_mtime_ns
            source.write_bytes(b'newer progress')
            os.utime(source, ns=(stamp, stamp))
            return self.convert(data, *args)
        self.expand.side_effect = change
        self.assertTrue(resume.adapt_saves(resume.preview(), 12, 6)[2])
        self.assertEqual(source.read_bytes(), b'newer progress')
        self.assertEqual(list(self.saves.iterdir()), [source])

    def test_parallel_transform_single_writer_and_partial_failure(self):
        self.save('one_自动保存', 1)
        second = self.save('manual', 2)
        barrier = threading.Barrier(2, timeout=5)
        transforms = set()
        writes = []
        def convert(data, capital, minor):
            transforms.add(threading.get_ident())
            barrier.wait()
            if data == b'manual':
                raise ValueError('invalid save')
            return self.convert(data, capital, minor)
        publish = resume._publish
        def writer(*args):
            writes.append(threading.get_ident())
            publish(*args)
        self.expand.side_effect = convert
        with patch.object(resume, '_workers', return_value=2), patch.object(resume, '_publish', side_effect=writer):
            _, notes, failed = resume.adapt_saves(resume.preview(), 12, 6, cache_key='a'*64)
        self.assertTrue(failed)
        self.assertIn('invalid save', notes)
        self.assertEqual(second.read_bytes(), b'manual')
        self.assertEqual(len(transforms), 2)
        self.assertEqual(writes, [threading.get_ident()])
        self.expand.reset_mock()
        self.expand.side_effect = self.convert
        self.assertFalse(resume.adapt_saves(resume.preview(), 12, 6, cache_key='a'*64)[2])
        self.expand.assert_called_once_with(b'manual', 12, 6)

    def test_verified_digest_skips_only_unchanged_saves_and_matching_settings(self):
        source = self.save('manual', 1)
        def adapt(capital=12):
            key = resume.install_cache.save_key({}, capital, 6)
            return resume.adapt_saves(resume.preview(), capital, 6, cache_key=key)
        self.assertFalse(adapt()[2])
        self.expand.reset_mock()
        self.assertIn('SHA-256', adapt()[1])
        self.expand.assert_not_called()
        stamp = source.stat().st_mtime_ns
        source.write_bytes(b'changed save!!')
        os.utime(source, ns=(stamp, stamp))
        self.assertFalse(adapt()[2])
        self.expand.assert_called_once_with(b'changed save!!', 12, 6)
        self.assertEqual(len(list(self.backups.rglob('*.save'))), 2)
        self.assertFalse(adapt(13)[2])
        self.assertEqual(self.expand.call_count, 2)
        cache = resume.install_cache.cache_path('saves', self.saves)
        cache.write_bytes(b'invalid')
        self.assertFalse(adapt(13)[2])
        self.assertEqual(self.expand.call_count, 3)

    def test_cached_content_still_rechecks_snapshot_and_process(self):
        source = self.save('manual', 1)
        resume.adapt_saves(resume.preview(), 12, 6, cache_key='a'*64)
        plan = resume.preview()
        self.expand.reset_mock()
        with patch.object(resume, 'running', return_value=True):
            self.assertTrue(resume.adapt_saves(plan, 12, 6, cache_key='a'*64)[2])
        stamp = source.stat().st_mtime_ns
        source.write_bytes(b'concurrent')
        os.utime(source, ns=(stamp, stamp))
        self.assertTrue(resume.adapt_saves(plan, 12, 6, cache_key='a'*64)[2])
        self.expand.assert_not_called()
        self.assertEqual(source.read_bytes(), b'concurrent')

    def test_installed_options_must_match(self):
        game = self.root / 'game'
        (game/'data').mkdir(parents=True)
        (game/'data/db.pack').touch()
        (game/'Warhammer3.exe').touch()
        self.save('manual', 1)
        record = addon_record(['slots'], dict(capital_slots=12, minor_slots=6))
        status = Compatibility('current', {'addons': record})
        with patch.object(resume, 'check_compatibility', return_value=status):
            with self.assertRaisesRegex(ValueError, '设置'):
                resume.resume_after_install(game, resume.preview(), 10, 6)
            self.expand.assert_not_called()
            self.assertFalse(resume.resume_after_install(game, resume.preview(), 12, 6)[2])
            self.expand.assert_called_once_with(b'manual', 12, 6)


class RealMmapAndCleanupTests(unittest.TestCase):
    def test_empty_truncated_and_invalid_esf_never_leak_and_cleanup_empty_backup(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        saves = root / 'saves'
        backups = root / 'backups'
        saves.mkdir()
        empty = saves / 'a_自动保存.save'
        empty.write_bytes(b'')
        os.utime(empty, (1740000001,) * 2)
        short = saves / 'b_自动保存.save'
        short.write_bytes(b'\xcb\xab\0\0' + b'\0' * 10)
        os.utime(short, (1740000002,) * 2)
        bad_esf = saves / 'c_自动保存.save'
        bad_esf.write_bytes(b'\xcb\xab\0\0' + b'\0' * 8 + b'\x14\0\0\0' + b'\0' * 16)
        os.utime(bad_esf, (1740000003,) * 2)
        with patch.object(resume, 'saves_dir', return_value=saves), \
                patch.object(resume, 'backups_dir', return_value=backups), \
                patch.object(resume, 'running', return_value=False):
            plan = resume.preview()
            self.assertEqual(len(plan.errors), 3)
            self.assertFalse(plan.selected)
            with patch.object(resume, 'expand', side_effect=RuntimeError('boom')):
                manual = saves / 'manual.save'
                manual.write_bytes(b'x' * 24)
                os.utime(manual, (1740000004,) * 2)
                plan2 = resume.preview()
                _, _, failed = resume.adapt_saves(plan2, 10, 6)
                self.assertTrue(failed)
                self.assertFalse(list(backups.iterdir()) if backups.exists() else [])
