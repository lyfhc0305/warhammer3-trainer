import unittest
from unittest.mock import patch
from types import SimpleNamespace

from mod_text import ModText, merge_labels
import mod_extras as mx


class ModTextTests(unittest.TestCase):
    def test_full_keys_short_keys_and_precedence(self):
        stock = {'a': '原始', 'ui_text_replacements_localised_text_a': '短名',
                 'ui_text_replacements_localised_text_b': '{{tr:a}}'}
        mods = {}
        merge_labels(mods, {'a': '先\x00到', 'x': '【{{tr: b }}】{{tr:a}}', 'y': '{{tr:z}}'})
        merge_labels(mods, {'a': '后到', 'z': '{{tr:x}}'})
        self.assertEqual(ModText(stock, mods).get('y'), '【先到】先到')
        self.assertEqual(stock['a'], '原始')

    def test_fail_closed_without_poisoning_other_lookups(self):
        rows = {'a': '{{tr:b}}', 'b': '{{tr:a}}', 'self': '{{tr:self}}',
                'missing': '头{{tr:gone}}尾', 'bad': '{{tr:b}', 'big': '{{tr:long}}' * 17,
                'long': '字' * 1000, 'wide': '{{tr:ok}}' * 129, 'ok': '好'}
        rows.update({str(i): '{{tr:' + str(i + 1) + '}}' for i in range(14)})
        rows['14'] = '{{tr:ok}}'
        text = ModText({}, rows)
        for key in ('a', 'self', 'missing', 'bad', 'big', 'wide', '0'):
            self.assertEqual(text.get(key), '', key)
        self.assertEqual(text.get('5'), '好')

    def test_stock_fallback_requires_unique_exact_match(self):
        base = dict(key='base_axe', type='axe', category='weapon', provided_banner=None)
        mod = dict(base, key='abc_base_axe')
        effect = dict(ancillary='base_axe', effect='e', value=10, effect_scope='own')
        stock = {mx.ANC: [base], 'ancillary_to_effects_tables': [effect]}
        sources = {mod['key']: 'test.pack'}
        def recover(row=mod, value=10, loc=None):
            labels = ModText(loc or {}, {})
            mx._recover_names(game, [row], stock, [dict(effect, ancillary=row['key'], value=value)],
                              labels, sources, [])
            return labels.get(mx.NAME + mod['key'])
        game = SimpleNamespace()
        cn = {mx.NAME + base['key']: '斧'}
        self.assertEqual(recover(loc=cn), '斧')
        self.assertEqual(recover(value=11, loc=cn), '')
        self.assertEqual(recover(dict(mod, type='hammer'), loc=cn), '')
        self.assertEqual(recover(loc={**cn, mx.NAME + mod['key']: '原名'}), '原名')
        from pathlib import Path
        game = Path('.')
        with patch.object(Path, 'stat', return_value=SimpleNamespace(st_mtime_ns=1, st_size=2)):
            with patch.object(mx, '_english_names', return_value={mx.NAME + base['key']: 'Axe'}):
                self.assertEqual(recover(), 'Axe')
            with patch.object(mx, '_english_names', side_effect=OSError):
                self.assertEqual(recover(), '')
        stock[mx.ANC].append(dict(base, key='axe'))
        stock['ancillary_to_effects_tables'].append(dict(effect, ancillary='axe'))
        self.assertEqual(recover(loc=cn), '')

    def test_empty_row_requires_same_source_and_matching_granted_skill(self):
        rows = [dict(key=k, type='plate', category='armour', uniqueness_score=200) for k in ('a', 'b')]
        labels = ModText({}, {mx.NAME+'a': '{{tr:unit_abilities_onscreen_name_g}}',
                              mx.NAME+'b': '战甲', 'unit_abilities_onscreen_name_g': '战甲',
                              'ancillaries_colour_text_a': '甲', 'ancillaries_colour_text_b': '甲'})
        def twins(source, skill):
            return mx._empty_twins(rows, [dict(id='b')], {'a': 'test', 'b': source}, labels,
                                   [dict(ancillary='b', value=1, effect='e')],
                                   [dict(bonus_value_id='enable', effect='e', unit_ability=skill)])
        self.assertEqual(twins('test', 'g'), {'a': 'b'})
        self.assertFalse(twins('test', 'other'))
        self.assertFalse(twins('another', 'g'))
