#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('integrity', Path(__file__).with_name('verify-neon-restore.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RestoreIntegrityTests(unittest.TestCase):
    def test_row_order_does_not_hide_or_invent_changes(self):
        first = 'COPY public.test (id, memo) FROM stdin;\n1\tone\n2\ttwo\n\\.\n'
        reordered = 'COPY public.test (id, memo) FROM stdin;\n2\ttwo\n1\tone\n\\.\n'
        self.assertEqual(module.fingerprint(first), module.fingerprint(reordered))

    def test_missing_duplicate_or_modified_rows_are_detected(self):
        original = 'COPY public.test (memo) FROM stdin;\nSET (pg_attver=7);\nhello\nhello\n\\.\n'
        for changed in (
            original.replace('SET (pg_attver=7);\n', ''),
            original.replace('hello\nhello\n', 'hello\n'),
            original.replace('hello\nhello\n', 'hello\nchanged\n'),
            original.replace('COPY public.test (memo)', 'COPY public.other (memo)'),
            '',
        ):
            with self.subTest(changed=changed):
                self.assertNotEqual(module.fingerprint(original), module.fingerprint(changed))

    def test_empty_tables_are_part_of_the_snapshot(self):
        self.assertNotEqual(module.fingerprint('COPY public.test (id) FROM stdin;\n\\.\n'), module.fingerprint(''))

    def test_sequence_value_and_called_flag_are_verified(self):
        original = "SELECT pg_catalog.setval('public.test_id_seq', 9, true);\n"
        for changed in (original.replace('9', '10'), original.replace('true', 'false'), ''):
            with self.subTest(changed=changed):
                self.assertNotEqual(module.fingerprint(original), module.fingerprint(changed))

    def test_unterminated_or_duplicate_copy_fails(self):
        block = 'COPY public.test (id) FROM stdin;\n1\n\\.\n'
        for source in (block.replace('\\.\n', ''), block + block):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    module.fingerprint(source)


if __name__ == '__main__':
    unittest.main()
