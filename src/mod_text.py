"""Resolve only text requested by the active Mod catalogs, without changing stock LOC."""
import re


_REF = re.compile(r'\{\{tr:([^{}]+)\}\}')
_UI = 'ui_text_replacements_localised_text_'
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def merge_labels(target, rows):
    # References can point to arbitrary keys in a later dependency or language pack.
    for key, value in rows.items():
        if value and key not in target:
            value = _CONTROL.sub('', value)
            if value.strip():
                target[key] = value


class ModText:
    def __init__(self, stock, mods):
        self.stock = stock
        self.mods = mods
        self.fallback = {}

    def raw(self, key):
        return self.fallback.get(key) or self.mods.get(key) or self.stock.get(key, '')

    def get(self, key, default=''):
        text = self.raw(key)
        if '{{' not in text:
            return text or default
        # Charge the entire expansion tree, including repeated references. Never
        # return a partial name, or cache a failure from a nested depth limit.
        remaining = 128
        size = 0
        active = {key}
        parts = []

        def append(part):
            nonlocal size
            size += len(part)
            if size > 16384 or '{{' in part or '}}' in part:
                raise ValueError
            parts.append(part)

        def expand(value):
            nonlocal remaining
            pos = 0
            for match in _REF.finditer(value):
                append(value[pos:match.start()])
                remaining -= 1
                if remaining < 0 or len(active) > 12:
                    raise ValueError
                ref = match[1].strip()
                target = ref if self.raw(ref) else _UI + ref
                child = self.raw(target)
                if not ref or not child or target in active:
                    raise ValueError
                active.add(target)
                expand(child)
                active.remove(target)
                pos = match.end()
            append(value[pos:])

        try:
            expand(text)
        except ValueError:
            return default
        result = ''.join(parts)
        return default if '{{' in result or '}}' in result else result
