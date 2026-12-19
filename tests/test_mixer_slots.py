"""Profile selection, cache isolation and pre-write checks for player-only slots."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_compat import FakeGame, table
import game_compat as gc
import ingame_installer as inst
import install_cache
import mixer_slots as ms
from pack_io import write_pack
from trainer_core import PACK_NAME, VERSION, install


class MixerSelectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.g = FakeGame(self.root, {'main_units_tables': table(7)})
        self.game = self.g.path
        self.order = self.game / 'used_mods.txt'
        self.ca = self.root / 'ca'
        self.enterContext(patch.dict('os.environ', {'APPDATA':str(self.ca)}))
        self.enterContext(patch('trainer_core.running', return_value=False))
        self.mods = self.g.root/'steamapps/workshop/content/1142710'
        self.mixer = self.mods/ms.WORKSHOP_ID/ms.NAME
        self.mixer.parent.mkdir(parents=True)
        self.mixer.write_bytes(write_pack(dict.fromkeys(ms.MAPS,b'map'),pack_type=3))
        self.options = dict(slots=True, town_tiers=True, capital_slots=12, minor_slots=6)
        for name in ms.slots.CAMPAIGNS:
            path = self.game/'data/campaigns'/name/'startpos.esf'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'base')
        self.ref = self.root/'ref'
        self.ref.mkdir()
        self.enterContext(patch.object(install_cache,'user_data_dir',return_value=self.root/'user'))
        self.enterContext(patch.object(inst,'REFERENCE',self.ref))

    def activate(self,*paths):
        self.order.write_text(''.join(f'mod "{p.name}";\n' for p in paths))

    def candidate(self,source=None):
        mf = json.loads(gc.make_manifest(self.game,[],VERSION,gc.addon_record(self.options,self.options),
                                         buff_scan={'enabled':True,'ids':[],'skipped':0,'filtered':0}))
        mf['startpos'] = {c:ms.sha(b'base') for c in ms.slots.CAMPAIGNS}
        if source:
            mf['mixer_compat'] = source.identity
        files = {gc.MARKER_FILE:gc.MARKER, 'wh3pt_mode.txt':b'ingame-v2',gc.MANIFEST:json.dumps(mf).encode()}
        gc.seal_manifest(files)
        return write_pack(files)

    def test_subscription_and_disabled_launcher_rows_do_not_enable_mixer(self):
        self.assertIsNone(ms.resolve(self.game))
        launcher = self.ca/'The Creative Assembly/Launcher/20190104-moddata.dat'
        launcher.parent.mkdir(parents=True)
        for active in [False, True, False]:
            launcher.write_text(json.dumps([dict(active=active, game='warhammer3', packfile=str(self.mixer))]))
            self.assertEqual(bool(ms.resolve(self.game)),active)

    def test_mixer_and_iee_selection_is_bound_to_content_not_other_mods(self):
        def key():
            return install_cache.pack_key(self.game,self.options,self.ref)
        base = key()
        self.activate(self.mixer)
        mixer = key()
        self.assertNotEqual(base,mixer)
        other = self.game/'data/random.pack'
        other.write_bytes(write_pack({'text\\db\\t.loc':b'l'},pack_type=3))
        self.activate(self.mixer,other)
        self.assertEqual(mixer,key())
        iee = self.mods/ms.EXPANDED_ID/ms.EXPANDED_NAME
        iee.parent.mkdir()
        iee.write_bytes(write_pack({ms.EXPANDED:b'exp',ms.EMPIRES:b'exp'},pack_type=3))
        self.activate(self.mixer,iee)
        combo = key()
        self.assertNotEqual(combo,mixer)
        self.assertEqual(ms.resolve(self.game).label,'MIXER + IEE')
        iee.write_bytes(write_pack({ms.EXPANDED:b'alt',ms.EMPIRES:b'alt'},pack_type=3))
        self.assertNotEqual(key(),combo)
        self.activate(self.mixer)
        self.assertEqual(key(),mixer)
        self.mixer.write_bytes(write_pack(dict.fromkeys(ms.MAPS,b'updated'),pack_type=3))
        self.assertNotEqual(key(),mixer)
        self.activate()
        self.assertEqual(base,key())

    def test_malformed_missing_and_competing_maps_stop_before_write(self):
        self.activate(self.mixer)
        extra = self.game/'data/other.pack'
        extra.write_bytes(write_pack({ms.EMPIRES:b'competing'},pack_type=3))
        self.activate(self.mixer,extra)
        with self.assertRaisesRegex(ValueError,'other.pack'):
            inst.prepare_payload(self.game,self.options)
        self.activate(self.mixer)
        for bad in (write_pack({ms.EMPIRES:b'incomplete'},pack_type=3),b'corrupt'):
            self.mixer.write_bytes(bad)
            with self.assertRaisesRegex(ValueError,'MIXER'):
                inst.prepare_payload(self.game,self.options)
        self.assertFalse((self.game/'data'/PACK_NAME).exists())

    def test_switch_with_cached_pack_and_stale_install_in_both_directions(self):
        vanilla = self.candidate()
        self.activate(self.mixer)
        mixed = self.candidate(ms.resolve(self.game))
        self.activate()
        with patch('build_ingame.build_ingame',return_value=(vanilla,{'buff_scan':{'enabled':True}})), \
                patch.object(inst,'previous_buff_ids',return_value=None), \
                patch.object(ms,'adapt',return_value=mixed) as merge:
            def deploy(expected):
                payload = inst.prepare_payload(self.game,self.options)
                self.assertEqual(payload,expected)
                target = install(self.game,payload,self.root/'history')
                status = inst.detect_installed_mode(self.game)
                self.assertEqual(status.kind,'ok',status.desc)
                self.assertNotIn('同时替换',status.desc)
                return target
            target = deploy(vanilla)
            merge.assert_not_called()
            self.activate(self.mixer)
            self.assertEqual(inst.detect_installed_mode(self.game).kind,'stale')
            with self.assertRaisesRegex(ValueError,'MIXER'):
                install(self.game,vanilla,self.root/'history')
            self.assertEqual(target.read_bytes(),vanilla)
            deploy(mixed)
            deploy(mixed)
            self.assertEqual(merge.call_count,1)
            self.assertEqual(inst.detect_installed_mode(self.game).mixer,'MIXER')
            self.activate()
            self.assertEqual(inst.detect_installed_mode(self.game).kind,'stale')
            with self.assertRaisesRegex(ValueError,'MIXER'):
                install(self.game,mixed,self.root/'history')
            self.assertEqual(target.read_bytes(),mixed)
            deploy(vanilla)
            self.assertEqual(merge.call_count,1)

    def test_expansion_off_never_requires_mixer(self):
        self.activate(self.mixer)
        with patch.object(ms,'resolve',side_effect=AssertionError), \
                patch('build_ingame.build_ingame',return_value=(b'normal',{})), \
                patch.object(inst,'verify_game',return_value=b'normal'):
            self.assertEqual(inst.prepare_payload(self.game,{'town_tiers':True}),b'normal')
