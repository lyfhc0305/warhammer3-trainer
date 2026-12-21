"""In-process widget tests, no game launch, installation, or desktop input."""
import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import ui_kit as ui


class KitTests(unittest.TestCase):
    def test_png_shapes_render_and_cache(self):
        root = tk.Tk(); root.withdraw()
        try:
            ui.setup(root)
            a = ui.rounded_box(root, 40, 20, 6, fill=ui.THEME['gold'], border=ui.THEME['frame'])
            b = ui.rounded_box(root, 40, 20, 6, fill=ui.THEME['gold'], border=ui.THEME['frame'])
            self.assertIs(a, b)
            self.assertEqual((a.width(), a.height()), (40, 20))
            self.assertEqual(ui.switch_image(root, True).width(), ui.px(38))
        finally:
            root.destroy()

    def test_switch_button_and_field(self):
        root = tk.Tk(); root.withdraw()
        try:
            ui.setup(root)
            var, clicks = tk.BooleanVar(root, False), []
            sw = ui.Switch(root, var, command=lambda: clicks.append(1))
            sw.toggle()
            self.assertTrue(var.get()); self.assertEqual(clicks, [1])
            hits = []
            btn = ui.Button(root, '安装', lambda: hits.append(1), variant='primary')
            btn.invoke(); btn.set_enabled(False); btn.invoke()
            self.assertEqual(hits, [1])
            btn.set_text('启动游戏')
            self.assertEqual(btn.cget('text'), '启动游戏')
            value = tk.StringVar(root, '10')
            field = ui.NumberField(root, value, unit='%', step=5, minimum=0, maximum=20)
            field._nudge(1); self.assertEqual(value.get(), '15')
            field._nudge(1); self.assertEqual(value.get(), '20')
            field.set_invalid(True)
            self.assertEqual(field.cget('highlightbackground'), ui.THEME['red'])
        finally:
            root.destroy()


class InstallerTests(unittest.TestCase):
    """The installer window against a fake install state; nothing touches the game."""

    def game_folder(self, steam=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        game = Path(temp.name) / ('steamapps/common/CustomWH3' if steam else 'Games/WH3')
        (game / 'data').mkdir(parents=True)
        (game / 'Warhammer3.exe').touch()
        (game / 'data/db.pack').touch()
        if steam:
            (game.parent.parent / 'appmanifest_1142710.acf').write_text(
                '"AppState" { "appid" "1142710" "installdir" "CustomWH3" }', encoding='utf-8')
        return game.resolve()

    def window(self, status, settings=None):
        import ingame_installer as inst
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # A real enabled preload pack must not open a modal review for a fake game.
        self.enterContext(patch.dict(os.environ, APPDATA=temp.name))
        path = Path(temp.name) / 'settings.json'
        if settings is not None:
            path.write_text(json.dumps(settings), encoding='utf-8')
        for patcher in (patch.object(inst, 'SETTINGS', path), patch.object(inst, 'detect_installed_mode', return_value=status)):
            patcher.start()
            self.addCleanup(patcher.stop)
        win = inst.Installer(); win.withdraw()
        self.addCleanup(win.destroy)
        return inst, win, path

    def test_each_addon_toggle_only_updates_selection(self):
        import ingame_installer as inst
        status = inst.InstallStatus('ok', '已安装', '', {'enabled': [], 'values': {}})
        inst, win, _ = self.window(status)
        win.toggle_addons()
        with patch.object(inst, 'messagebox') as dialogs, patch.object(inst, 'prepare_payload') as prepare, \
                patch.object(inst.os, 'startfile', create=True) as launch, patch.object(inst, 'install') as install:
            for key, cell in zip(inst.ADDON_KEYS, win.addon_grid.winfo_children(), strict=True):
                switch = next(w for w in cell.winfo_children() if isinstance(w, ui.Switch))
                switch.toggle()
                self.assertTrue(win.addons[key].get())
                self.assertEqual(win.primary_cta_btn.text_value, '重新安装以应用更改')
                switch.toggle()
                self.assertFalse(win.addons[key].get())
            self.assertEqual(dialogs.mock_calls, [])
            prepare.assert_not_called()
            launch.assert_not_called()
            install.assert_not_called()

    def test_switches_follow_the_installed_pack_and_the_button_tracks_changes(self):
        import ingame_installer as inst
        installed = inst.InstallStatus('ok', '已安装 · 含 1 个附加模块', '', {'enabled': ['cap'], 'values': {'cap_value': 50.0}})
        inst, win, settings = self.window(installed, settings={'game': str(self.game_folder(steam=True)),
                                                               'addons': {'town_tiers': True, 'cap': False}})
        # The pack in the game directory wins over the remembered selection.
        self.assertTrue(win.addons['cap'].get()); self.assertFalse(win.addons['town_tiers'].get())
        self.assertEqual(win.values['cap'].get(), '50')
        self.assertEqual(win.addon_summary.text_value, '已选 1 / 4')
        self.assertEqual(win.primary_cta_btn.text_value, '启动游戏')
        self.assertEqual(win.reinstall_cta_btn.text_value, '重新安装 / 更新')
        self.assertFalse(win._addons_open)
        win.toggle_addons(); self.assertTrue(win._addons_open)
        win.addons['town_tiers'].set(True)
        self.assertEqual(win.primary_cta_btn.text_value, '重新安装以应用更改')
        self.assertEqual(win.reinstall_cta_btn.text_value, '启动游戏')
        self.assertEqual(win.addon_summary.text_value, '已选 2 / 4 · 未应用')
        win.addons['town_tiers'].set(False)
        self.assertEqual(win.primary_cta_btn.text_value, '启动游戏')
        win.values['cap'].set('100')
        self.assertEqual(win.primary_cta_btn.text_value, '重新安装以应用更改')
        win.values['cap'].set('abc')
        self.assertTrue(win.addon_grid.fields['cap'].invalid)
        with patch.object(inst.messagebox, 'showerror') as error, patch.object(inst, 'install') as install:
            win.deploy()
            error.assert_called_once(); install.assert_not_called()
        self.assertIn('0～100000000', error.call_args.args[1])
        win.values['cap'].set('100')
        self.assertFalse(win.addon_grid.fields['cap'].invalid)
        with patch.object(inst, 'prepare_payload', return_value=b'payload') as prepare, \
                patch.object(inst, 'install', return_value=Path(settings.parent) / 'x.pack'):
            win.deploy()
        self.assertEqual(prepare.call_args.args[1], {'cap': True, 'cap_value': 100.0})
        saved = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(set(saved), {'game', 'addons', 'addon_values'})
        self.assertEqual(saved['addons'], {'cap': True, 'agent_ai': False, 'town_tiers': False, 'slots': False})
        self.assertEqual(saved['addon_values'], {'cap_value': '100', 'agent_ai_value': '100', 'capital_slots': '10', 'minor_slots': '6'})
        self.assertEqual(win.logs[-1][:4], '已安装：')
        win._draw_badge(inst.InstallStatus('error', '游戏目录无效', 'x'))
        self.assertEqual(win.primary_cta_btn.text_value, '一键安装')
        self.assertTrue(win._path_open)

    def test_remembered_selection_applies_when_nothing_is_installed(self):
        import ingame_installer as inst
        desktop = {'game': inst.GAME, 'ingame_addons': {'building': True, 'agent_ai': True, 'bogus': True},
                   'options': {'cap_value': 60}, 'attribute_controls': {'agent_ai': {'enabled': True, 'value': '80'}}}
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(inst.load_settings(Path(temp) / 'missing.json'),
                             {'game': None, 'addons': {k: False for k in inst.ADDON_KEYS}, 'addon_values': {}})
            (Path(temp) / 'old.json').write_text(json.dumps(desktop), encoding='utf-8')
            self.assertEqual(inst.load_settings(Path(temp) / 'old.json')['addon_values'], {'cap_value': '60', 'agent_ai_value': '80'})
            (Path(temp) / 'bad.json').write_text('[1', encoding='utf-8')
            self.assertEqual(inst.load_settings(Path(temp) / 'bad.json')['game'], None)
        inst, win, settings = self.window(inst.InstallStatus('info', '尚未安装', ''), settings=desktop)
        self.assertEqual(tuple(win.addons), ('cap', 'agent_ai', 'town_tiers', 'slots'))
        self.assertEqual(set(win.values), {'cap', 'agent_ai', 'capital_slots', 'minor_slots'})
        self.assertTrue(win.addons['agent_ai'].get())
        self.assertFalse(win.addons['cap'].get())
        self.assertEqual((win.values['cap'].get(), win.values['agent_ai'].get()), ('60', '80'))
        self.assertEqual(win.addon_summary.text_value, '已选 1 / 4')
        self.assertEqual(win.primary_cta_btn.text_value, '一键安装')
        self.assertEqual(win.selected_addons(), {'agent_ai': True, 'agent_ai_value': 80.0})
        with patch.object(win, 'destroy') as destroy:
            win.close()
            destroy.assert_called_once()
        self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['addons'],
                         {'cap': False, 'agent_ai': True, 'town_tiers': False, 'slots': False})

    def test_retired_settings_and_parameters_are_discarded(self):
        import ingame_installer as inst
        old = dict.fromkeys(('building', 'shop', 'ballistic', 'friendly_fire', 'siege_supply'), True)
        old.update(cap=True, town_tiers=True)
        values = {'cap_value': '73', 'siege_supply_value': '12'}
        inst, win, path = self.window(inst.InstallStatus('info', '尚未安装', ''),
                                      settings={'addons': old, 'addon_values': values})
        self.assertEqual(win.selected_addons(), {'cap': True, 'cap_value': 73.0, 'town_tiers': True})
        inst.save_settings(win.path.get(), old, values, path)
        saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved['addons'], {'cap': True, 'agent_ai': False, 'town_tiers': True, 'slots': False})
        self.assertEqual(saved['addon_values'], {'cap_value': '73'})

    def test_startup_risk_blocks_launch_and_keeps_update_settings(self):
        import ingame_installer as inst
        status = inst.InstallStatus('stale', '旧包可能导致游戏启动退出', '请先更新或卸载',
                                    {'enabled': ['cap'], 'values': {'cap_value': 75}})
        inst, win, _ = self.window(status, settings={'game': inst.GAME})
        self.assertEqual(win.primary_cta_btn.text_value, '重新适配并安装')
        self.assertEqual(win.selected_addons(), {'cap': True, 'cap_value': 75})
        with patch.object(inst.os, 'startfile', create=True) as launch, patch.object(inst.messagebox, 'showwarning') as warning:
            win.open_game()
            launch.assert_not_called()
            self.assertIn('启动退出', warning.call_args.args[1])

    def test_non_steam_actions_only_open_folder(self):
        import ingame_installer as inst
        game = self.game_folder()
        (game / 'steam_appid.txt').write_text('1142710')
        (game / 'steam_api64.dll').touch()
        installed = inst.InstallStatus('ok', '已安装', '', {'enabled': [], 'values': {}})
        inst, win, _ = self.window(installed, settings={'game': str(game)})
        with patch.object(inst.os, 'startfile', create=True) as start:
            win._finish_deploy(str(game), target=game / 'data' / inst.PACK_NAME)
            start.assert_not_called()
            self.assertEqual(win.primary_cta_btn.text_value, '打开游戏目录')
            win.primary_cta_btn.invoke()
            start.assert_called_once_with(game)
            start.reset_mock()
            win.addons['cap'].set(True)
            self.assertEqual(win.primary_cta_btn.text_value, '重新安装以应用更改')
            self.assertEqual(win.reinstall_cta_btn.text_value, '打开游戏目录')
            win.reinstall_cta_btn.invoke()
            start.assert_called_once_with(game)
            start.reset_mock()
            win._draw_badge(inst.InstallStatus('info', '已安装较新版本', '', newer=True))
            self.assertEqual(win.primary_cta_btn.text_value, '打开游戏目录')
            win.primary_cta_btn.invoke()
            start.assert_called_once_with(game)

    def test_steam_launch_rechecks_manifest_and_selected_directory(self):
        import ingame_installer as inst
        steam, other = self.game_folder(steam=True), self.game_folder()
        manifest = steam.parent.parent / 'appmanifest_1142710.acf'
        installed = inst.InstallStatus('ok', '已安装', '')
        inst, win, _ = self.window(installed, settings={'game': str(steam)})
        with patch.object(inst.os, 'startfile', create=True) as start:
            win.path.set(str(steam / 'data'))
            win.refresh_status()
            self.assertEqual(win.primary_cta_btn.text_value, '启动游戏')
            win.primary_cta_btn.invoke()
            start.assert_called_once_with(steam / 'Warhammer3.exe', cwd=str(steam))
            start.reset_mock()
            win.open_game_dir()
            start.assert_called_once_with(steam)
            start.reset_mock()
            win.path.set(str(other))
            win.primary_cta_btn.invoke()
            start.assert_called_once_with(other)
            self.assertEqual(win.primary_cta_btn.text_value, '打开游戏目录')
            win.path.set(str(steam))
            win.refresh_status()
            start.reset_mock()
            manifest.unlink()
            win.primary_cta_btn.invoke()
            start.assert_called_once_with(steam)
            self.assertEqual(win.primary_cta_btn.text_value, '打开游戏目录')
            for bad in (b'"appid" "111" "installdir" "CustomWH3"',
                        b'"appid" "1142710" "installdir" "Other"', b'\xff'):
                manifest.write_bytes(bad)
                win.refresh_status()
                self.assertEqual(win.primary_cta_btn.text_value, '打开游戏目录')

    def test_manual_recheck_is_separate_from_install_and_blocks_stale_launch(self):
        import ingame_installer as inst
        game = self.game_folder(steam=True)
        status = inst.InstallStatus('ok', '已安装', '', mod_source='used_mods.txt')
        inst, win, _ = self.window(status, settings={'game': str(game)})
        with patch.object(inst.preload_ui, 'open_manager') as show, patch.object(win, 'wait_window') as wait, \
                patch.object(inst, 'install') as install, patch.object(inst, 'prepare_payload') as prepare:
            show.return_value.review = inst.preload_store.Review(None, error='测试清单异常')
            self.assertEqual(win.preload_btn.text_value, 'Mod 预加载')
            win.preload_btn.invoke()
            show.assert_called_once_with(win, str(game))
            wait.assert_called_once_with(show.return_value.win)
            install.assert_not_called()
            prepare.assert_not_called()
            self.assertIn('检查未完成', win.elite_note.cget('text'))
            self.assertIn('测试清单异常', win.logs[-1])
        with patch.object(inst.preload_store, 'check_launch', side_effect=ValueError('扩展包已过期')), \
                patch.object(inst, 'messagebox') as dialog, patch.object(inst.subprocess, 'Popen') as launch, \
                patch.object(inst.os, 'startfile', create=True) as shell, patch.object(inst, 'verify_game') as verify:
            win.open_game()
            dialog.showwarning.assert_called_once_with('请检查 Mod 预加载', '扩展包已过期')
            win.verify_only()
            dialog.showerror.assert_called_once_with('验证失败', '扩展包已过期')
            verify.assert_not_called()
            launch.assert_not_called()
            shell.assert_not_called()

    def test_install_auto_checks_once_off_ui_thread_and_reuses_preview_without_writing(self):
        import ingame_installer as inst
        import threading
        from elite_mods import Selection
        game = self.game_folder()
        inst, win, _ = self.window(inst.InstallStatus('ok', '已安装', ''), settings={'game': str(game)})
        mod = inst.preload_ui.preload
        inputs = mod.Inputs(Selection((), 'used_mods.txt', 'stamp', ()), [{'name': 'fixture.pack'}], 'db', 'sig')
        unit = dict(id='sea', label='白象王', category_label='怪兽', mod='fixture.pack', shanhai=True)
        preview = mod.Preview(game, inputs, [unit], ['跳过的兵种缺少陆战记录'], b'preview', '',
                              modules=mod.Modules(True, True, True, True))
        windows, events = [], []
        open_manager = inst.preload_ui.open_manager

        def inspect(*args, modules):
            self.assertEqual(modules, mod.Modules(True, True, True, True))
            events.append(('检查', threading.get_ident()))
            return preview

        def show(parent, directory, *, review):
            events.append(('显示', threading.get_ident()))
            manager = open_manager(parent, directory, review=review)
            self.assertEqual(manager.modules(), preview.modules)
            windows.append((manager.busy, manager.preview, manager.text.get('1.0', 'end'),
                            manager.save_btn.enabled, manager.close_btn.text_value))
            return manager

        with patch.object(inst, 'prepare_payload', return_value=b'main'), \
                patch.object(inst, 'install', side_effect=lambda *_: events.append(('写入', threading.get_ident())) or 'main.pack'), \
                patch.object(mod, 'generate', side_effect=inspect) as generate, \
                patch.object(inst.preload_ui, 'open_manager', side_effect=show), \
                patch.object(inst.preload_store, 'save') as save, patch.object(inst, 'messagebox') as dialogs, \
                patch.object(win, 'wait_window', side_effect=lambda window: window.destroy()):
            win.deploy(async_mode=True)
            self.assertTrue(win._busy)
            self.assertFalse(win.preload_btn.enabled)
            until = time.monotonic() + 5
            while win._busy and time.monotonic() < until:
                win.update()
                time.sleep(0.01)
            self.assertFalse(win._busy)
            self.assertTrue(win.preload_btn.enabled)
            self.assertEqual([name for name, _ in events], ['写入', '检查', '显示'])
            self.assertNotEqual(events[1][1], threading.get_ident())
            self.assertEqual(events[2][1], threading.get_ident())
            self.assertEqual(len(windows), 1)
            busy, retained, text, enabled, close = windows[0]
            self.assertFalse(busy)
            self.assertIs(retained, preview)
            self.assertTrue(enabled)
            self.assertEqual(close, '暂不生成')
            self.assertLess(text.index('缺少陆战记录'), text.index('白象王'))
            self.assertIn('精英 1、装备 0、Buff 0、军队技能 0，跳过 1 项', win.elite_note.cget('text'))
            self.assertTrue(any('缺少陆战记录' in line for line in win.logs))
            generate.assert_called_once()
            save.assert_not_called()
            self.assertFalse((game / 'data' / mod.NAME).exists())
            self.assertEqual(dialogs.mock_calls, [])

    def test_failed_core_does_not_scan_and_optional_check_failure_preserves_install_success(self):
        import ingame_installer as inst
        game = self.game_folder()
        inst, win, _ = self.window(inst.InstallStatus('ok', '已安装', ''), settings={'game': str(game)})
        with patch.object(inst, 'prepare_payload', return_value=b'pack'), patch.object(inst, 'install') as install, \
                patch.object(inst.preload_store, 'review', return_value=inst.preload_store.Review(
                    None, error='无法读取 test.pack')) as check, patch.object(inst, 'messagebox') as dialogs, \
                patch.object(inst.preload_ui, 'open_manager') as show:
            install.side_effect = OSError('写入失败')
            win.deploy(False)
            check.assert_not_called()
            dialogs.showerror.assert_called_once()
            dialogs.reset_mock()
            install.side_effect = None
            win.deploy(False)
            check.assert_called_once_with(str(game))
            show.assert_not_called()
            self.assertEqual(dialogs.mock_calls, [])
            self.assertEqual(win.status.kind, 'ok')
            self.assertIn('检查未完成', win.elite_note.cget('text'))
            self.assertTrue(any('无法读取 test.pack' in line for line in win.logs))
            win.refresh_status()
            self.assertFalse(win.elite_note.winfo_manager())

    def test_active_stale_pack_has_visible_diff_save_warning_and_close_guard(self):
        import preload_ui as manager
        from elite_mods import Selection
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        mod = manager.preload
        game = self.game_folder()
        selection = Selection((), 'mod_list.txt', 'stamp', (), (mod.NAME,))
        inputs = mod.Inputs(selection, [{'name': 'new.pack'}], 'db', 'new')
        unit = dict(id='sea', label='白象王', category_label='怪兽', mod='new.pack', shanhai=True)
        preview = mod.Preview(game, inputs, [unit], ['旧坦克缺少默认外观'], b'payload', 'previous', 'digest',
                              ('test.pack / main_units(原坦克)  战力值异常 melee_cp = -1',))
        info = dict(signature='old', content='prior', units={'old_tank': 'old.pack'})
        review = manager.store.Review(preview, 'previous', info)
        with patch.object(manager.store, 'review') as rescan, patch.object(manager.store, 'save') as save, \
                patch.object(manager.messagebox, 'askokcancel', return_value=False) as prompt:
            window = manager.open_manager(root, game, review=review)
            self.assertIn('新增 1 个，减少 1 个', window.status.cget('text'))
            self.assertIn('启动前', window.status.cget('text'))
            self.assertIn('old.pack    old_tank', window.text.get('1.0', 'end'))
            self.assertIn('新增  白象王', window.text.get('1.0', 'end'))
            self.assertIn('原 Mod 有启动风险', window.text.get('1.0', 'end'))
            self.assertIn('melee_cp = -1', window.text.get('1.0', 'end'))
            window.save_btn.invoke()
            self.assertIn('旧存档', prompt.call_args.args[1])
            self.assertIn('原 Mod 仍有启动风险', prompt.call_args.args[1])
            window.close_btn.invoke()
            self.assertIn('取消勾选', prompt.call_args.args[1])
            self.assertTrue(window.win.winfo_exists())
            ready = manager.store.Review(preview, 'previous', dict(signature='new', content='digest',
                                                                    units={'sea': 'new.pack'}))
            window.ready(ready)
            window.controls()
            self.assertIn('匹配', window.status.cget('text'))
            self.assertFalse(window.save_btn.enabled)
            window.close_btn.invoke()
            self.assertFalse(window.win.winfo_exists())
            self.assertEqual(prompt.call_count, 2)
            rescan.assert_not_called()
            save.assert_not_called()

    def test_elite_manager_async_search_cancel_and_empty_result(self):
        import preload_ui as manager
        from elite_mods import Selection
        game = self.game_folder()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        mod = manager.preload
        selection = Selection((), 'mod_list.txt', 'stamp', ())
        inputs = mod.Inputs(selection, [{'name': 'fixture.pack'}], 'database', 'signature')
        units = [dict(id='wh3_sea', label='白象王', category_label='怪兽', mod='fixture.pack', shanhai=True),
                 dict(id='wh3_tank', label='坦克', category_label='战争机器', mod='fixture.pack', shanhai=False)]
        preview = mod.Preview(game, inputs, units, ['missing variant'], b'data', '')
        empty = mod.Preview(game, inputs, [], [], b'', '')

        def finish():
            until = time.monotonic() + 5
            while window.busy and time.monotonic() < until:
                root.update()
                time.sleep(0.01)
            self.assertFalse(window.busy)

        with patch.object(mod, 'generate', side_effect=[preview, empty, ValueError('前置包不可用')]), \
                patch.object(manager.messagebox, 'askokcancel', return_value=False) as prompt, \
                patch.object(manager.store, 'save') as save:
            window = manager.open_manager(root, str(game))
            self.assertFalse(window.save_btn.enabled)
            finish()
            self.assertIn('山海池 1 个', window.title.cget('text'))
            self.assertIn('mod_list.txt', window.status.cget('text'))
            self.assertTrue(window.save_btn.enabled)
            self.assertFalse(window.remove_btn.enabled)
            window.query.set('山海池')
            text = window.text.get('1.0', 'end')
            self.assertIn('白象王', text)
            self.assertNotIn('坦克', text)
            self.assertIn('missing variant', text)
            window.save_btn.invoke()
            prompt.assert_called_once()
            save.assert_not_called()
            window.scan_btn.invoke()
            finish()
            self.assertFalse(window.save_btn.enabled)
            window.scan_btn.invoke()
            finish()
            self.assertFalse(window.save_btn.enabled)
            self.assertIn('前置包不可用', window.text.get('1.0', 'end'))
            self.assertFalse((game / 'data' / mod.NAME).exists())
            window.close()

    def test_explicit_mod_list_is_passed_only_to_the_game_process(self):
        import ingame_installer as inst
        steam=self.game_folder(steam=True)
        before=inst.os.environ.get('WH3PT_MOD_LIST')
        for source in ('mod_list.txt','used_mods.txt'):
            with self.subTest(source=source):
                status=inst.InstallStatus('ok','已安装','',mod_source=source)
                inst,win,_=self.window(status,settings={'game':str(steam)})
                with patch.object(inst.subprocess,'Popen') as launch, patch.object(inst.os,'startfile') as shell:
                    win.open_game()
                    shell.assert_not_called()
                    launch.assert_called_once_with([str(steam/'Warhammer3.exe'),source+';'],
                        cwd=str(steam),env={**inst.os.environ,'WH3PT_MOD_LIST':source})
                self.assertEqual(inst.os.environ.get('WH3PT_MOD_LIST'),before)

    def test_skipped_town_warning_is_visible_after_install_and_reopen(self):
        import ingame_installer as inst
        note = '已跳过小城路线 wh3_main_kho_settlement_minor：缺少相邻等级的升级记录'
        status = inst.InstallStatus('ok', '已安装', '已跳过 1 条不兼容的小城路线，详见「查看日志」。',
                                    {'enabled':['town_tiers'], 'values':{}}, town_warnings=(note,))
        inst, win, _ = self.window(status, settings={'game': str(self.game_folder(steam=True))})
        with patch.object(inst.messagebox, 'showinfo') as show, patch.object(inst.messagebox, 'showerror') as fail:
            win.show_log()
            self.assertIn(note,show.call_args.args[1])
            win._finish_deploy(win.path.get(), target='installed.pack')
            self.assertIn('已跳过 1 条',win.status.desc)
            self.assertEqual(win.primary_cta_btn.text_value, '启动游戏')
            win.show_log()
            self.assertEqual(show.call_args.args[1].count(note),1)
            fail.assert_not_called()

    def test_installer_town_switch_and_save_warning(self):
        import ingame_installer as inst
        installed = inst.InstallStatus('ok', '已安装', '')
        inst, win, _ = self.window(installed, settings={'game': inst.GAME, 'addons': {'town_tiers': True}})
        self.assertTrue(win.addons['town_tiers'].get())
        self.assertTrue(win.selected_addons()['town_tiers'])
        with patch.object(inst.messagebox, 'askyesno', return_value=False) as confirm, \
                patch.object(inst, 'uninstall') as remove:
            win.remove()
            self.assertIn('存档可能依赖新增建筑', confirm.call_args.args[1])
            remove.assert_not_called()

    def test_slot_install_previews_then_adapts_after_install_only(self):
        import ingame_installer as inst
        game = self.game_folder()
        inst, win, _ = self.window(inst.InstallStatus('info', '尚未安装', ''), settings={'game': str(game)})
        win.addons['slots'].set(True)
        win.values['capital_slots'].set('12')
        plan = inst.slot_resume.ResumePlan((), Path('最近战役.save'), ('a', 'b'), ())
        calls = []
        with patch.object(inst.slot_resume, 'preview', return_value=plan), \
                patch.object(inst, 'read_manifest', return_value={}) as manifest, \
                patch.object(inst, 'messagebox') as dialogs, patch.object(inst, 'prepare_payload', return_value=b'pack'), \
                patch.object(inst, 'install') as install, patch.object(inst.slot_resume, 'resume_after_install') as adapt:
            self.assertEqual(inst.ADDON_NAMES['slots'], '城镇建筑扩容')
            install.side_effect = OSError('failed')
            win.deploy(False)
            adapt.assert_not_called()
            dialogs.showerror.assert_called_once()
            dialogs.reset_mock()
            install.side_effect = lambda *args: calls.append('install') or 'pack'
            adapt.side_effect = lambda *args: calls.append('adapt') or ('完成', '原档备份', False)
            win.deploy(False)
            self.assertEqual(calls, ['install', 'adapt'])
            adapt.assert_called_once_with(str(game), plan, 12, 6)
            self.assertTrue(any('原档备份' in msg for msg in win.logs))
            manifest.return_value = {'mixer_compat': {'expected_sha256': 'test'}}
            calls.clear()
            win.deploy(False)
            self.assertEqual(calls, ['install'])
            self.assertTrue(any('未修改旧存档' in msg for msg in win.logs))
            self.assertEqual(dialogs.mock_calls, [])

    def test_disabling_slots_reinstalls_without_prompts_or_save_changes(self):
        import ingame_installer as inst
        installed = inst.InstallStatus('ok', '已安装', '', {'enabled': ['slots'], 'values': {}})
        inst, win, _ = self.window(installed, settings={'game': str(self.game_folder())})
        self.assertTrue(win.addons['slots'].get())
        win.addons['slots'].set(False)
        with patch.object(inst, 'messagebox') as dialogs, patch.object(inst, 'prepare_payload', return_value=b'pack'), \
                patch.object(inst, 'install', return_value='pack') as install, \
                patch.object(inst.slot_resume, 'preview') as preview, \
                patch.object(inst.slot_resume, 'resume_after_install') as adapt:
            win.deploy(False)
            install.assert_called_once()
            preview.assert_not_called()
            adapt.assert_not_called()
            self.assertEqual(dialogs.mock_calls, [])

    def test_incomplete_slot_adaptation_is_visible_without_a_dialog(self):
        import ingame_installer as inst
        inst, win, _ = self.window(inst.InstallStatus('ok', '已安装', ''))
        with patch.object(inst, 'messagebox') as dialogs:
            win._finish_deploy(win.path.get(), target='pack', resume=('部分存档未处理，详见日志。', '原档备份校验失败', True))
            self.assertIn('存档适配未全部完成', win.status.title)
            self.assertIn('详见日志', win.status.desc)
            self.assertTrue(any('原档备份校验失败' in msg for msg in win.logs))
            self.assertEqual(dialogs.mock_calls, [])

    def test_slot_switch_tracks_both_counts_and_requires_applied_settings(self):
        import ingame_installer as inst
        inst, win, _ = self.window(inst.InstallStatus('info', '尚未安装', ''))
        for key in ('capital_slots', 'minor_slots'):
            self.assertEqual(win.addon_grid.fields[key].entry.cget('state'), 'disabled')
        win.addons['slots'].set(True)
        self.assertEqual(win.selected_addons(), {'slots': True, 'capital_slots': 10, 'minor_slots': 6})
        win.values['minor_slots'].set('6.5')
        with self.assertRaisesRegex(ValueError, '整数'):
            win.selected_addons()
        win.values['minor_slots'].set('7')
        win.values['capital_slots'].set('13')
        self.assertEqual(win.selected_addons(), {'slots': True, 'capital_slots': 13, 'minor_slots': 7})
        with patch.object(inst, 'messagebox') as dialogs, patch.object(inst, 'filedialog') as files:
            win.copy_campaign()
            dialogs.showinfo.assert_called_once()
            files.askopenfilename.assert_not_called()
        win.addons['slots'].set(False)
        self.assertEqual(win.selected_addons(), {})

    def test_addon_number_fields_follow_their_switches(self):
        import ingame_installer as inst
        inst, win, _ = self.window(inst.InstallStatus('info', '尚未安装', ''))
        field = win.addon_grid.fields['agent_ai']
        self.assertEqual(field.entry.cget('state'), 'disabled')
        win.addons['agent_ai'].set(True)
        self.assertEqual(field.entry.cget('state'), 'normal')
        field._nudge(1)
        self.assertEqual(win.values['agent_ai'].get(), '100')  # capped at the attribute maximum
        field._nudge(-1)
        self.assertEqual(win.values['agent_ai'].get(), '95')
        with self.assertRaisesRegex(ValueError, '0～100'):
            inst.parse_value('agent_ai', '101')
        self.assertEqual(inst.parse_value('cap', ' 12.5 '), 12.5)

    def test_steam_library_discovery_and_async_deploy(self):
        import time
        import ingame_installer as inst
        from trainer_core import discover_game, parse_library_folders

        vdf_v2 = '''
        "libraryfolders"
        {
            "0" { "path" "C:\\\\Program Files (x86)\\\\Steam" }
            "1" { "path" "E:\\\\SteamLibrary" }
        }
        '''
        self.assertEqual(parse_library_folders(vdf_v2), [r'C:\Program Files (x86)\Steam', r'E:\SteamLibrary'])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            steam1 = root / 'SteamMain'
            steam2 = root / 'SecondDrive/SteamLibrary'
            (steam1 / 'steamapps').mkdir(parents=True)
            escaped = str(steam2).replace('\\', '\\\\')
            (steam1 / 'steamapps/libraryfolders.vdf').write_text(f'"libraryfolders"\n{{\n"1" {{ "path" "{escaped}" }}\n}}\n', encoding='utf-8')
            game_dir = steam2 / 'steamapps/common/CustomWH3Dir'
            (game_dir / 'data').mkdir(parents=True)
            (game_dir / 'Warhammer3.exe').write_bytes(b'exe')
            (game_dir / 'data/db.pack').write_bytes(b'db')
            (steam2 / 'steamapps/appmanifest_1142710.acf').write_text('"AppState"\n{\n\t"installdir"\t\t"CustomWH3Dir"\n}\n', encoding='utf-8')
            found = discover_game(default='C:/nonexistent', roots=[steam1])
            self.assertEqual(Path(found), game_dir.resolve())

            inst_mod, win, settings = self.window(inst.InstallStatus('info', '尚未安装', ''), settings={'game': 'C:/bad'})
            with patch.object(inst_mod, 'discover_game', return_value=found):
                win.rediscover()
            self.assertEqual(win.path.get(), found)

            with patch.object(inst_mod, 'prepare_payload', side_effect=lambda *_: (time.sleep(0.08), b'payload')[1]), \
                    patch.object(inst_mod, 'detect_installed_mode', return_value=inst_mod.InstallStatus('ok', '已安装', '')), \
                    patch.object(inst_mod, 'install', return_value=game_dir / 'data/zz_wh3_personal_trainer.pack'):
                win.deploy(async_mode=True)
                self.assertTrue(win._busy)
                self.assertFalse(win.primary_cta_btn.enabled)
                deadline = time.monotonic() + 3.0
                while win._busy and time.monotonic() < deadline:
                    win.update()
                    time.sleep(0.02)
            self.assertFalse(win._busy)
            self.assertTrue(win.primary_cta_btn.enabled)
            self.assertTrue(any('已安装：' in line for line in win.logs))


if __name__ == '__main__':
    unittest.main(verbosity=2)
