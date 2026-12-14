#!/usr/bin/env python3
"""Safety regression cases for SQL/COPY preservation; no database is needed."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('restore_filter', Path(__file__).with_name('sanitize-neon-restore.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RestoreFilterTests(unittest.TestCase):
    def test_remove_only_portable_table_metadata(self):
        for name in ('public.test', 'ONLY public.test', '"public"."odd table"', 'test'):
            with self.subTest(name=name):
                result, removed = module.sanitize('ALTER TABLE ' + name + '\n    SET (pg_attver=7);\n')
                self.assertEqual(removed, 1)
                self.assertNotIn('SET (pg_attver=7)', result)
        sql = 'ALTER TABLE ONLY public.auth_email_outbox ALTER COLUMN "Id" SET (pg_attver=82379472);\n'
        result, removed = module.sanitize(sql)
        self.assertEqual(removed, 1)
        self.assertNotIn('ALTER COLUMN', result)

    def test_copy_rows_are_preserved_byte_for_byte(self):
        rows = 'SET (pg_attver=7);\n    SET (pg_attver=7);\nmemo SET (pg_attver=7); preserved\npg_attver\n\\\\.\n\n'
        copy = 'COPY public.test (memo) FROM stdin;\n' + rows + '\\.\n'
        result, removed = module.sanitize(copy + 'ALTER TABLE public.test SET (pg_attver=7);\n' + copy)
        self.assertEqual(removed, 1)
        self.assertEqual(result.count(copy), 2)

    def test_quoted_bodies_and_comments_are_preserved(self):
        for sql in (
            "SELECT 'SET (pg_attver=7);';\n",
            "SELECT E'escaped\\\' SET (pg_attver=7);';\n",
            'SELECT "pg_attver" FROM public.test;\n',
            '-- SET (pg_attver=7);\nSELECT 1;\n',
            '/* outer /* pg_attver */ comment */ SELECT 1;\n',
            'CREATE FUNCTION public.demo() RETURNS text AS $body$\nALTER TABLE public.test SET (pg_attver=7);\nCOPY public.test FROM stdin;\n$body$ LANGUAGE sql;\n',
            '\\restrict harmless\nSET statement_timeout = 0;\n\\unrestrict harmless\n',
        ):
            with self.subTest(sql=sql):
                self.assertEqual(module.sanitize(sql), (sql, 0))

    def test_malformed_or_unrecognized_metadata_fails_closed(self):
        for sql in (
            'ALTER TABLE public.test SET (pg_attver=7, fillfactor=80);',
            'SET (pg_attver=7);',
            'SELECT pg_attver FROM public.test;',
            'COPY public.test FROM stdin;\nSET (pg_attver=7);\n',
            "SELECT 'unterminated;",
            'DO $body$unterminated;',
            '/* unterminated',
            'SELECT 1',
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError):
                    module.sanitize(sql)


if __name__ == '__main__':
    unittest.main()
