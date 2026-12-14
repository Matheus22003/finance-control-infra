#!/usr/bin/env python3
"""Remove only Neon pg_attver ALTER TABLE commands from pg_restore SQL.

COPY data, quoted strings, dollar-quoted bodies and comments are preserved.
Unsupported pg_attver commands and malformed input fail before output is written.
"""
import re
import sys


def statement(source, start):
    tokens = []
    pos = start
    length = len(source)
    while pos < length:
        char = source[pos]
        if char.isspace():
            pos += 1
        elif source.startswith('--', pos):
            newline = source.find('\n', pos)
            pos = length if newline < 0 else newline + 1
        elif source.startswith('/*', pos):
            depth = 1
            pos += 2
            while depth and pos < length:
                if source.startswith('/*', pos):
                    depth += 1
                    pos += 2
                elif source.startswith('*/', pos):
                    depth -= 1
                    pos += 2
                else:
                    pos += 1
            if depth:
                raise ValueError('unterminated SQL comment')
        elif char == '\\' and (pos == 0 or source[pos - 1] == '\n'):
            newline = source.find('\n', pos)
            pos = length if newline < 0 else newline + 1
        elif char in "'\"":
            quote = char
            begin = pos
            escaped = quote == "'" and pos > 0 and source[pos - 1] in 'eE' and (
                pos == 1 or not (source[pos - 2].isalnum() or source[pos - 2] == '_')
            )
            pos += 1
            while pos < length:
                if escaped and source[pos] == '\\':
                    pos += 2
                elif source[pos] == quote:
                    if pos + 1 < length and source[pos + 1] == quote:
                        pos += 2
                    else:
                        pos += 1
                        break
                else:
                    pos += 1
            else:
                raise ValueError('unterminated SQL quote')
            tokens.append(('identifier' if quote == '"' else 'literal', source[begin:pos]))
        elif char == '$' and (match := re.match(r'\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$', source[pos:])):
            delimiter = match.group(0)
            end = source.find(delimiter, pos + len(delimiter))
            if end < 0:
                raise ValueError('unterminated dollar-quoted SQL body')
            pos = end + len(delimiter)
            tokens.append(('literal', delimiter))
        elif match := re.match(r'[A-Za-z_][A-Za-z_0-9$]*|[0-9]+', source[pos:]):
            value = match.group(0)
            tokens.append(('word', value.lower()))
            pos += len(value)
        else:
            tokens.append(('symbol', char))
            pos += 1
            if char == ';':
                return pos, tokens
    if tokens:
        raise ValueError('unterminated SQL statement')
    return pos, tokens


def sanitize(source):
    output = []
    removed = 0
    pos = 0
    while pos < len(source):
        end, tokens = statement(source, pos)
        values = [value for kind, value in tokens]
        sql = source[pos:end]
        if values and values[0] == 'copy' and values[-3:] == ['from', 'stdin', ';']:
            newline = source.find('\n', end)
            if newline < 0 or source[end:newline].strip():
                raise ValueError('COPY header must end on its own line')
            terminator = re.search(r'^\\\.\r?$', source[newline + 1:], re.MULTILINE)
            if terminator is None:
                raise ValueError('unterminated COPY data')
            copy_end = newline + 1 + terminator.end()
            if copy_end < len(source) and source[copy_end] == '\n':
                copy_end += 1
            output.append(source[pos:copy_end])
            pos = copy_end
            continue
        if ('word', 'pg_attver') in tokens:
            if len(tokens) < 10:
                raise ValueError('unsupported pg_attver SQL command')
            valid = values[:2] == ['alter', 'table']
            target = tokens[2:-7]
            if target and target[0] == ('word', 'only'):
                target = target[1:]
            if len(target) in (4, 6) and target[-3:-1] == [('word', 'alter'), ('word', 'column')]:
                if target[-1][0] not in ('word', 'identifier'):
                    raise ValueError('unsupported pg_attver column identifier')
                target = target[:-3]
            valid = valid and len(target) in (1, 3)
            valid = valid and all(
                (kind in ('word', 'identifier') if index % 2 == 0 else (kind, value) == ('symbol', '.'))
                for index, (kind, value) in enumerate(target)
            )
            valid = valid and values[-7:-2] == ['set', '(', 'pg_attver', '=', values[-3]]
            valid = valid and values[-3].isdigit() and values[-2:] == [')', ';']
            if not valid:
                raise ValueError('unsupported pg_attver SQL command')
            output.append('\n-- Neon-only pg_attver table option omitted for portable restore.\n')
            removed += 1
        else:
            output.append(sql)
        pos = end
    return ''.join(output), removed


def main():
    try:
        result, removed = sanitize(sys.stdin.read())
    except ValueError as error:
        print('restore_filter=failed reason=' + str(error), file=sys.stderr)
        return 1
    sys.stdout.write(result)
    print('restore_filter=ok removed_commands=' + str(removed), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
