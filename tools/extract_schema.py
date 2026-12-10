"""Development-only refresh of src/schema.json from the upstream RPFM schema (MIT).

    python tools/extract_schema.py path/to/schema_wh3.ron
    python tools/extract_schema.py --download

Only the tables already listed in schema.json are extracted.
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

TARGET = Path(__file__).resolve().parents[1] / 'src/schema.json'
UPSTREAM = 'https://raw.githubusercontent.com/Frodo45127/rpfm-schemas/master/schema_wh3.ron'


def extract(text, tables):
    result = {}
    for table in sorted(tables):
        match = re.search(r'^([ \t]*)"' + re.escape(table) + r'":\s*\[(.*?)^\1\],', text, re.M | re.S)
        if not match:
            raise ValueError(f'找不到完整的 schema 表：{table}')
        section = match[2]
        result[table] = {}
        for version, block in re.findall(r'version: (\d+),\s+fields: \[(.*?)\n                \],', section, re.S):
            fields = []
            for part in block.split('                    (')[1:]:
                name = re.search(r'name: "([^"]+)"', part)
                kind = re.search(r'field_type: (\w+)', part)
                default = re.search(r'default_value: Some\("([^"]*)"\)', part)
                primary = re.search(r'is_key: (true|false)', part)
                if not name or not kind or not primary:
                    raise ValueError(f'无法识别字段：{table} v{version}')
                field = {'name': name[1], 'type': kind[1], 'default': default[1] if default else None}
                if primary[1] == 'true':
                    field['is_key'] = True
                fields.append(field)
            if (not fields or len(fields) != len(re.findall(r'^\s*field_type:', block, re.M))
                    or len({f['name'] for f in fields}) != len(fields) or version in result[table]):
                raise ValueError(f'字段或版本不完整：{table} v{version}')
            result[table][version] = fields
        if not result[table] or len(result[table]) != len(re.findall(r'^\s*version: \d+,', section, re.M)):
            raise ValueError(f'无法完整读取表版本：{table}')
    return result


def preserve_layouts(existing, updated):
    # These layouts were verified against the game's data__. RPFM uses
    # different field names/types for these same three version numbers.
    local = {('character_skill_node_sets_tables', '0'), ('character_skill_nodes_tables', '6'),
             ('character_skill_utilization_hints_junctions_tables', '0')}
    for table, versions in existing.items():
        for version, fields in versions.items():
            upstream = updated[table].get(version)
            if not upstream:
                raise ValueError(f'更新会丢失已有版本：{table} v{version}')
            layout = lambda items: [(f['name'], f['type']) for f in items]
            if layout(fields) == layout(upstream):
                continue
            if (table, version) not in local:
                raise ValueError(f'同版本字段结构变动，请核实：{table} v{version}')
            keys = {f['name'] for f in upstream if f.get('is_key')}
            if table == 'character_skill_utilization_hints_junctions_tables' and 'key' in keys:
                keys.remove('key')
                keys.add('character_skill')
            updated[table][version] = [dict(f, is_key=True) if f['name'] in keys else dict(f) for f in fields]
    return updated


def main(argv):
    if argv == ['--download']:
        with urlopen(UPSTREAM, timeout=60) as response:
            text = response.read().decode('utf-8')
    elif len(argv) == 1:
        text = Path(argv[0]).read_text(encoding='utf-8')
    else:
        raise SystemExit(__doc__)
    tables = json.loads(TARGET.read_text(encoding='utf-8'))
    result = preserve_layouts(tables, extract(text, tables))
    with tempfile.NamedTemporaryFile(dir=TARGET.parent, delete=False) as staged:
        name = Path(staged.name)
    try:
        name.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8', newline='\n')
        os.replace(name, TARGET)
    finally:
        name.unlink(missing_ok=True)
    for table, versions in result.items():
        print(table, {v: len(f) for v, f in versions.items()})


if __name__ == '__main__':
    main(sys.argv[1:])
