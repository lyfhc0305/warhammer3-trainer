"""Check the packaged rows against the hashes of the individual generator outputs."""
from hashlib import sha256

from database import decode, encode


def source_files(files, report):
    result = dict(files)
    for target, sources in report['merged_fragments'].items():
        table = target.split('\\')[1]
        version, rows = decode(table, result.pop(target))
        offset = 0
        for source in sources:
            name = source['name']
            end = offset + source['rows']
            blob = encode(table, version, rows[offset:end])
            if name in result or sha256(blob).hexdigest() != source['sha256']:
                raise AssertionError('Pack fragment mismatch: ' + name)
            result[name] = blob
            offset = end
        if offset != len(rows):
            raise AssertionError('Unexpected rows in ' + target)
    return result
