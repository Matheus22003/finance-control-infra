#!/usr/bin/env python3
"""Compare every COPY row and sequence state before/after a restore."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

spec = importlib.util.spec_from_file_location('restore_filter', Path(__file__).with_name('sanitize-neon-restore.py'))
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)


def fingerprint(source):
    tables = {}
    sequences = []
    pos = 0
    while pos < len(source):
        end, tokens = parser.statement(source, pos)
        values = [value for kind, value in tokens]
        if values and values[0] == 'copy' and values[-3:] == ['from', 'stdin', ';']:
            newline = source.find('\n', end)
            if newline < 0 or source[end:newline].strip():
                raise ValueError('malformed COPY header')
            terminator = re.search(r'^\\\.\r?$', source[newline + 1:], re.MULTILINE)
            if terminator is None:
                raise ValueError('unterminated COPY data')
            data = source[newline + 1:newline + 1 + terminator.start()]
            rows = data.splitlines(keepends=True)
            key = json.dumps(tokens, separators=(',', ':'))
            if key in tables:
                raise ValueError('duplicate COPY table')
            tables[key] = {'rows': len(rows), 'sha256': hashlib.sha256(''.join(sorted(rows)).encode()).hexdigest()}
            pos = newline + 1 + terminator.end()
            continue
        if values[:4] == ['select', 'pg_catalog', '.', 'setval']:
            sequences.append(tokens)
        pos = end
    return {'tables': tables, 'sequences': sorted(sequences)}


def main():
    expected = fingerprint(Path(sys.argv[1]).read_text())
    actual = fingerprint(Path(sys.argv[2]).read_text())
    if expected != actual:
        print('restore_integrity=failed reason=copy_or_sequence_mismatch', file=sys.stderr)
        return 1
    print(json.dumps({'restore_integrity': 'ok', 'tables': len(expected['tables']), 'rows': sum(t['rows'] for t in expected['tables'].values()), 'sequences': len(expected['sequences'])}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
