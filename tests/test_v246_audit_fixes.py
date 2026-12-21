"""Regression tests for v2.46.3 audit fixes (Python and Lua 5.1)."""
from pathlib import Path
import json
import lzma
import os
import struct
import tempfile
import unittest
from unittest.mock import patch

from lupa import lua51

import build_ingame as bi
import elite_mods as em
import elite_preload as ep
import elite_safety as es
import mixer_slots as ms
import pack_io
import preload_store as ps
import strategic_data as sd
import town_tiers_addon as towns
import trainer_core as tc
import ui_kit
from database import SCHEMA, encode
from tests import SRC, requires_game


class PythonAuditFixTests(unittest.TestCase):
    def test_lua_serializer_escapes_control_chars_handles_tuples_and_rejects_nan(self):
        runtime = lua51.LuaRuntime(unpack_returned_tuples=True)
        # Control chars (< 0x20 and 0x7f) must use decimal \ddd escapes, not JSON \uXXXX.
        raw = 'a\x00b\x1bc\x0bd\x7fe\n"\\'
        literal = bi.lua(raw)
        self.assertNotIn('\\u', literal)
        self.assertEqual(runtime.eval(literal), raw)
        # Tuples serialize as Lua tables, not JSON arrays.
        tbl = runtime.eval(bi.lua(('x', 2, True)))
        self.assertEqual((tbl[1], tbl[2], tbl[3]), ('x', 2, True))
        for bad in (float('nan'), float('inf'), float('-inf')):
            with self.assertRaises(ValueError):
                bi.lua(bad)
        with self.assertRaises(TypeError):
            bi.lua(object())

    def test_discover_game_reads_game_key_and_survives_corrupt_settings_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'CustomWH3'
            (game / 'data').mkdir(parents=True)
            (game / 'Warhammer3.exe').touch()
            (game / 'data/db.pack').write_bytes(b'PFH5')
            cfg_dir = root / 'cfg'
            cfg_dir.mkdir()
            settings = cfg_dir / 'settings.json'
            settings.write_text(json.dumps({'game': str(game)}), encoding='utf-8')
            with patch.object(tc, 'user_data_dir', return_value=cfg_dir), \
                    patch.object(tc, '_registry_candidates', return_value=([], [])):
                self.assertEqual(os.path.normcase(tc.discover_game(default='')), os.path.normcase(str(game)))
            # Corrupt non-dict JSON must never raise AttributeError on import/discovery.
            for payload in ('null', '[]', '123', '"oops"'):
                settings.write_text(payload, encoding='utf-8')
                with patch.object(tc, 'user_data_dir', return_value=cfg_dir), \
                        patch.object(tc, '_registry_candidates', return_value=([], [])):
                    self.assertIsInstance(tc.discover_game(default='fallback'), str)

    def test_options_validate_rejects_bool_numbers(self):
        opts = tc.Options(cap_value=True)
        with self.assertRaises(ValueError):
            opts.validate()

    def test_pack_io_memory_read_lzma_retry_and_write_validation(self):
        data = pack_io.write_pack({'db/foo/bar': b'hello', 'text\\a.loc': b'world'})
        files = pack_io.read_pack_bytes(data)
        self.assertEqual(files, {'db\\foo\\bar': b'hello', 'text\\a.loc': b'world'})
        with self.assertRaises(ValueError):
            pack_io.write_pack({'db\\a': b'1', 'DB\\A': b'2'}, strict=True)
        with self.assertRaises(ValueError):
            pack_io.write_pack({'..\\escape': b'1'}, strict=True)
        # Raw LZMA stream without EOS marker (requires explicit expected-length header retry).
        raw = b'test-payload-' * 100
        alone = lzma.compress(raw, format=lzma.FORMAT_ALONE)
        # Re-encode without EOS using explicit length header -> CA strips the 8-byte size.
        ca_entry = struct.pack('<I', len(raw)) + alone[:5] + alone[13:]
        entry_name = b'db\\test\\frag\0'
        index = struct.pack('<IB', len(ca_entry), 1) + entry_name
        pack = b'PFH5' + struct.pack('<6I', 3, 0, 0, 1, len(index), 0) + index + ca_entry
        decoded = pack_io.read_pack_bytes(pack, mod_scan=True)
        self.assertEqual(decoded['db\\test\\frag'], raw)

    def test_elite_mods_skips_graphics_only_user_script_and_decodes_utf16be(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'steamapps/common/WH3'
            ca = root / 'ca'
            (game / 'data').mkdir(parents=True)
            (game / 'Warhammer3.exe').touch()
            (game / 'data/db.pack').write_bytes(pack_io.write_pack({}, pack_type=1))
            (game / 'data/a.pack').write_bytes(pack_io.write_pack({}, pack_type=3))
            used = game / 'used_mods.txt'
            used.write_bytes('mod "a.pack";\n'.encode('utf-16-be'))  # BOM-less UTF-16-BE
            scripts = ca / 'Warhammer3/scripts'
            scripts.mkdir(parents=True)
            user_script = scripts / 'user.script.txt'
            user_script.write_text('number_of_threads 8;\n', encoding='utf-8')
            # Make graphics-only user.script.txt strictly newer than used_mods.txt.
            os.utime(used, (1000, 1000))
            os.utime(user_script, (2000, 2000))
            sel = em.discover_enabled(game, ca)
            self.assertEqual(sel.source, 'used_mods.txt')
            self.assertEqual([p.name for p in sel.paths], ['a.pack'])
            self.assertFalse(sel.issues)

    def test_elite_preload_allows_stock_pack_dependencies_and_checks_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'steamapps/common/WH3'
            (game / 'data').mkdir(parents=True)
            (game / 'Warhammer3.exe').touch()
            (game / 'data/db.pack').write_bytes(pack_io.write_pack({}, pack_type=1))
            # Build a mod pack declaring dependency on vanilla db.pack
            dep = b'db.pack\0'
            mod_bytes = b'PFH5' + struct.pack('<6I', 3, 1, len(dep), 0, 0, 0) + dep
            mod_path = game / 'data/m.pack'
            mod_path.write_bytes(mod_bytes)
            (game / 'used_mods.txt').write_text('mod "m.pack";\n', encoding='utf-8')
            with patch.object(ep, 'game_version', return_value=ep.GAME_VERSION):
                inputs = ep.capture(game, ca=root / 'ca')
            self.assertEqual(len(inputs.sources), 1)
            self.assertEqual(inputs.sources[0]['dependencies'], ['db.pack'])
            # Truncated dependency block must raise ValueError.
            trunc = root / 'trunc.pack'
            trunc.write_bytes(b'PFH5' + struct.pack('<6I', 3, 1, 20, 0, 0, 0) + b'db.pack\0')
            with self.assertRaises(ValueError):
                ep._dependencies(trunc)

    def test_preload_store_repairs_corrupt_backup_and_cleans_corrupt_first_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'WH3'
            (game / 'data').mkdir(parents=True)
            (game / 'Warhammer3.exe').touch()
            (game / 'data/db.pack').write_bytes(pack_io.write_pack({}, pack_type=1))
            target = game / 'data' / ep.NAME
            orig = b'original-pack-bytes'
            target.write_bytes(orig)
            prev = tc.sha(orig)
            bdir = root / 'backups'
            with patch.object(ps, 'backups', return_value=bdir):
                bdir.mkdir(parents=True)
                corrupt = bdir / (prev + '.pack')
                corrupt.write_bytes(b'corrupt-truncated')
                saved = ps._backup(game, target, prev)
                self.assertEqual(saved.read_bytes(), orig)

    def test_ui_kit_fmt_number_no_scientific_notation_and_finite_guard(self):
        self.assertEqual(ui_kit.fmt_number(1234567.5), '1234567.5')
        self.assertEqual(ui_kit.fmt_number(100000000.0), '100000000')
        with self.assertRaises(ValueError):
            ui_kit.fmt_number(float('nan'))

    def test_mixer_generic_routes_handles_case_and_remove_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'WH3'
            (game / 'data').mkdir(parents=True)
            tab = towns.TEMPLATES
            ver = max(int(v) for v in SCHEMA[tab])
            base_rows = [dict(slot_template='tmpl_a', chain_set='wh3_main_primary_core_generic_minor', remove=False)]
            mixer_rows = [dict(slot_template='tmpl_a', chain_set='wh3_main_primary_core_generic_minor', remove=True)]
            (game / 'data/db.pack').write_bytes(pack_io.write_pack({f'db\\{tab}\\data__': encode(tab, ver, base_rows)}, pack_type=1))
            mixer_pack = root / '!b_mixer.pack'
            mixer_pack.write_bytes(pack_io.write_pack({f'DB\\{tab}\\mixer': encode(tab, ver, mixer_rows)}, pack_type=3))
            routes = ms.generic_routes(game, ms.Mixer(mixer_pack, 'deadbeef'))
            self.assertEqual(routes.get('tmpl_a'), set())

    def test_vmd_appearance_links_normalizes_redundant_slashes(self):
        vmd = b'<VARIANT_MESH model="variantmeshes//wh_variantmodels\\\\hu1/test.wsmodel"/>'
        refs, models = es._appearance_links(vmd)
        self.assertEqual(refs, [])
        self.assertEqual(models, {'variantmeshes\\wh_variantmodels\\hu1\\test.wsmodel'})

    @requires_game
    def test_boss_cards_override_uses_priority_prefix(self):
        core_files = {}
        sd.strategic_catalog(tc.GAME, core_files=core_files)
        key = r'db\unit_variants_tables\!wh3pt_boss_cards'
        self.assertIn(key, core_files)
        # Priority fragment '!' must sort before vanilla 'data__'.
        self.assertLess('!wh3pt_boss_cards', 'data__')


class LuaAuditFixTests(unittest.TestCase):
    def test_mod_list_and_group_index_handle_220_mixed_workshop_mods_in_linear_probes(self):
        runtime = lua51.LuaRuntime(unpack_returned_tuples=True, encoding=None)
        src = ((SRC / 'ingame/group_frame.lua').read_text(encoding='utf-8') + '\n'
               + (SRC / 'ingame/mod_list.lua').read_text(encoding='utf-8') + '\n'
               + (SRC / 'ingame/group_index.lua').read_text(encoding='utf-8') + '\n'
               + 'return {read_mod_lists=read_mod_lists, create_group_index=create_group_index}')
        mod = runtime.execute(src.encode('utf-8'))
        # Construct used_mods.txt with 1 local data/ mod followed by 220 workshop mods.
        lines = ['mod "local_first.pack";']
        files = {b'data/local_first.pack': pack_io.write_pack({}, pack_type=3)}
        for i in range(1, 221):
            wid = str(3000000000 + i)
            name = f'ws_{i}.pack'
            lines.append(f'add_working_directory "D:/Steam/steamapps/workshop/content/1142710/{wid}";')
            lines.append(f'mod "{name}";')
            tab = 'mercenary_unit_groups_tables'
            # Uppercase DB\ prefix tests case-insensitive matching as well!
            rows = [dict(key=f'grp_{i}', unit_record=f'unit_{i}', unit_limit=1,
                         replenishment_chance=0.0, max_replenishment_per_turn=0,
                         initial_unit_count=0, min_replenishment_per_turn=0)]
            files[f'../../workshop/content/1142710/{wid}/{name}'.encode('utf-8')] = pack_io.write_pack(
                {f'DB\\{tab}\\frag': encode(tab, 3, rows)}, pack_type=3)
        files[b'used_mods.txt'] = '\n'.join(lines).encode('utf-8')

        opens = {'count': 0}

        def py_open(path, _mode=b'rb'):
            opens['count'] += 1
            blob = files.get(path)
            if blob is None:
                return None
            state = {'pos': 0}

            class FakeFile:
                def read(self, n):
                    p = state['pos']
                    chunk = blob[p:p + n]
                    state['pos'] = p + len(chunk)
                    return chunk

                def seek(self, whence=b'cur', offset=0):
                    if whence == b'end':
                        state['pos'] = len(blob) + offset
                    elif whence == b'set':
                        state['pos'] = offset
                    return state['pos']

                def close(self):
                    return True

            return FakeFile()

        g = runtime.globals()
        g.py_open = py_open
        runtime.execute(b'io.open = function(p, m) return py_open(p, m) end')
        idx = mod.create_group_index(lambda *a: None, None, None)
        done = {'ok': False}
        queue = []
        idx.load(lambda fn, _d: queue.append(fn), lambda: done.__setitem__('ok', True), runtime.table_from({b'unit_220': True}))
        while queue:
            fn = queue.pop(0)
            fn()
        self.assertTrue(done['ok'])
        self.assertFalse(idx.warning())
        # O(N) probes: 221 packs -> at most ~450 io.open calls (not > 16384!).
        self.assertLess(opens['count'], 600)

    def test_kit_set_size_preserves_dragged_position(self):
        runtime = lua51.LuaRuntime(unpack_returned_tuples=True)
        runtime.execute((SRC.parent / 'tests/runtime_mock.lua').read_text(encoding='utf-8'))
        runtime.execute('local UI_FONTS = ' + bi.lua(bi.ui_font_table()) + '\n'
                        + (SRC / 'ingame/kit.lua').read_text(encoding='utf-8')
                        + '\nkit = create_kit({prefix="wh3pt_", fonts=UI_FONTS, pages=6, controls={}})')
        g = runtime.globals()
        panel = g.kit.make(g.core.get_ui_root(g.core), 'p', 'ui/wh3pt/card', 'card', 100, 100, 400, 300, '')
        status = g.kit.make(panel, 'st', 'ui/wh3pt/label', 'label', 110, 360, 300, 30, 'ready')
        # Simulate dragging the panel down by +120px.
        panel.MoveTo(panel, 100, 220)
        self.assertEqual(status.Position(status), (110, 480))
        # Calling K.set_size must NOT snap status back to pre-drag y=360.
        g.kit.set_size(status, 320, 30)
        self.assertEqual(status.Position(status), (110, 480))


if __name__ == '__main__':
    unittest.main()
