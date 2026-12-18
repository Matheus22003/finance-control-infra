import datetime as dt
import hashlib
import subprocess
import sys
import unittest
import uuid
from unittest.mock import patch

from qa2_brevo_witness import Refused, attest


class WitnessTests(unittest.TestCase):
    def setUp(self):
        self.entry = dict(Kind='delivery', QaTransport='brevo', Id=str(uuid.uuid4()),
                          Reference=str(uuid.uuid4()), Generation=str(uuid.uuid4()))
        self.tag = 'fcqa2-' + uuid.UUID(self.entry['Id']).hex
        self.start = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)
        self.end = self.start + dt.timedelta(hours=3)
        self.rows = [dict(tag=self.tag, messageId='<synthetic@example.invalid>', event=e,
                          date=f'2026-12-17T0{i}:01:00Z', email='fixture@example.invalid')
                     for i, e in enumerate(('requests', 'delivered'))]

    def fetch(self, query):
        self.assertEqual((query['startDate'], query['endDate'], query['tags']),
                         ('2026-12-17', '2026-12-17', self.tag))
        rows = self.rows if query['sort'] == 'asc' else self.rows[::-1]
        return {'events': rows[query['offset']:query['offset']+1]}

    def check(self, fetch=None, key=b''):
        return attest(fetch or self.fetch, key, self.entry, self.start, self.end, self.end)

    def test_refuses_without_signing(self):
        original = self.rows
        with patch('qa2_brevo_witness.sign') as sign:
            for rows in ([], original[:1], [{**original[1], 'tag': None}],
                         [{**original[1], 'tag': 'foreign'}], original + [{**original[1], 'messageId': '<other>'}],
                         [{**original[1], 'date': '2026-12-17T04:00:00Z'}], original + original,
                         original + [{**original[1], 'event': 'blocked'}]):
                with self.subTest(size=len(rows)):
                    self.rows = rows
                    with self.assertRaises(Refused):
                        self.check()
            self.rows = original
            with self.assertRaises(Refused):
                self.check(lambda q: self.fetch(q) if q['sort'] == 'asc' else {'events': []})
            def interrupted(q):
                if q['offset']:
                    raise OSError()
                return self.fetch(q)
            with self.assertRaises(OSError):
                self.check(interrupted)
            sign.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux signer')
    def test_real_signature(self):
        key = subprocess.check_output(['/usr/bin/openssl', 'genpkey', '-algorithm', 'EC',
                                       '-pkeyopt', 'ec_paramgen_curve:P-256'])
        evidence, proof = self.check(key=key)
        self.assertEqual(hashlib.sha256(evidence).hexdigest(), proof['EvidenceSha256'])
        self.assertNotIn(b'fixture@example.invalid', evidence)
        self.assertEqual(len(proof['Signature']), 88)
        self.assertEqual(proof['Correlation'], self.tag)
