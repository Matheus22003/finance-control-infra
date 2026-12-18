import datetime as dt
import json
import tempfile
import unittest
import uuid
from unittest.mock import patch
from contextlib import contextmanager, nullcontext
from pathlib import Path

from qa2_operator import BFF_REVISION, Plan, Refused, Release, close, landing_proof, operate, preflight, updater_lock


class Disposable:
    def __init__(self, directory, plan, clock):
        self.directory, self.plan, self.clock = directory, plan, clock
        self.active, self.flag, self.emissions = plan.prior, False, 0
        self.clean = self.seeds = True
        self.edges = []
        self.fail = False
        self.expired = False

    def inspect(self, plan):
        return dict(environment='Production', active=self.active,
                    images=(plan.prior, plan.candidate),
                    dedicated_binding=(plan.target, plan.origin),
                    candidate_schema_clean=self.clean, candidate_seeds_present=self.seeds,
                    closed=not self.flag, topology=self.topology())

    def topology(self):
        return ('bff-data', 'internal-network', 'same-peers')

    def apply_bff(self, release, flag):
        self.active, self.flag = release, flag
        self.edges.append((release, flag))

    def marker(self, suffix):
        return self.directory / (self.plan.operation.hex + '.' + suffix)

    def observe(self, state):
        approval = self.directory / 'approval.json'
        allowed = self.flag and approval.exists() and not self.marker('revoked').exists() and not self.expired
        if allowed:
            doc = json.loads(approval.read_text(encoding='utf-8'))
            allowed = (set(doc) == {'OperationId', 'ExpiresAt', 'TargetEmail', 'Origin'} and
                       doc['OperationId'] == str(self.plan.operation) and
                       dt.datetime.fromisoformat(doc['ExpiresAt']) > self.clock and
                       doc['TargetEmail'] == self.plan.target and doc['Origin'] == self.plan.origin)
        return {'open': allowed, 'closed': not allowed, 'disabled': not self.flag}[state]

    def emit_once(self):
        assert self.observe('open')
        with self.marker('spent').open('xb'):
            self.emissions += 1
        if self.fail:
            raise Refused('submission-uncertain')
        self.marker('ready').touch()

    def await_outcome(self, deadline):
        self.clock = deadline
        self.expired = not self.observe('open')
        assert self.expired

    def normal_health(self):
        return not self.flag


class OperatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.clock = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)
        bff = 'ghcr.io/matheus22003/finance-control-bff@sha256:'
        self.plan = Plan(Release('a'*40, bff+'c'*64, 'e'*64),
                         Release(BFF_REVISION, bff+'d'*64, 'f'*64), uuid.uuid4(),
                         'qa@example.invalid', 'https://web.example.invalid',
                         self.clock + dt.timedelta(minutes=5))
        self.runtime = Disposable(self.directory, self.plan, self.clock)

    def run_window(self, lock=None):
        operate(self.runtime, self.plan, self.directory, lock or nullcontext(), lambda: self.clock)

    def test_read_only_and_dirty_schema_or_seed_refused(self):
        preflight(self.runtime, self.plan, self.clock)
        self.assertEqual(list(self.directory.iterdir()), [])
        for field in ('clean', 'seeds'):
            setattr(self.runtime, field, False)
            with self.assertRaisesRegex(Refused, 'runtime-not-qualified'):
                self.run_window()
            setattr(self.runtime, field, True)
        self.assertEqual(self.runtime.edges, [])

    def test_window_expiry_return_and_replay_after_restart(self):
        self.run_window()
        self.assertTrue(self.runtime.expired)
        self.assertEqual(self.runtime.edges, [(self.plan.candidate, True),
                         (self.plan.candidate, False), (self.plan.prior, False)])
        self.assertTrue(self.runtime.marker('revoked').exists())
        self.assertFalse((self.directory / 'approval.json').exists())
        self.runtime = Disposable(self.directory, self.plan, self.clock)
        with self.assertRaisesRegex(Refused, 'operation-already-used'):
            self.run_window()
        self.assertEqual(self.runtime.emissions, 0)

    def test_uncertain_attempt_closes_and_never_reissues(self):
        self.runtime.fail = True
        with self.assertRaisesRegex(Refused, 'submission-uncertain'):
            self.run_window()
        self.assertEqual(self.runtime.emissions, 1)
        self.assertTrue(self.runtime.marker('spent').exists())
        self.assertTrue(self.runtime.marker('revoked').exists())
        self.assertEqual(self.runtime.active, self.plan.prior)
        with self.assertRaisesRegex(Refused, 'operation-already-used'):
            self.run_window()
        self.assertEqual(self.runtime.emissions, 1)

    def test_lock_refusal_leaves_no_state(self):
        @contextmanager
        def busy():
            raise Refused('updater-busy')
            yield
        with self.assertRaisesRegex(Refused, 'updater-busy'):
            self.run_window(busy())
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_upstream_signature_distinguishes_edge_401_and_spa(self):
        private = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
        self.assertTrue(landing_proof(404, private, 'closed'))
        self.assertFalse(landing_proof(401, private, 'closed'))
        self.assertFalse(landing_proof(200, {'Content-Type': 'text/html'}, 'open'))
        self.assertTrue(landing_proof(200, {**private, 'Content-Type': 'text/html; charset=utf-8',
                        'Content-Security-Policy': "default-src 'none'; script-src 'sha256-test'",
                        'X-QA-Worker-Bypass': 'true'}, 'open'))

    def test_revocation_io_failure_and_foreign_approval_still_disable_and_return(self):
        other = self.directory / 'approval.json'
        value = json.dumps({'OperationId': str(uuid.uuid4())})
        other.write_text(value, encoding='utf-8')
        spent = self.runtime.marker('spent')
        spent.write_bytes(b'1')
        with patch('qa2_operator.marker', side_effect=OSError('private')):
            with self.assertRaisesRegex(Refused, 'close-failed:revocation,approval'):
                close(self.runtime, self.plan, self.directory, self.runtime.topology())
        self.assertEqual(other.read_text(encoding='utf-8'), value)
        self.assertEqual(spent.read_bytes(), b'1')
        self.assertEqual(self.runtime.edges, [(self.plan.candidate, False), (self.plan.prior, False)])

    def test_unlink_and_probe_failure_still_disable_and_return(self):
        from qa2_operator import publish_approval
        publish_approval(self.directory, self.plan)
        with patch.object(Path, 'unlink', side_effect=PermissionError('private')):
            with patch.object(self.runtime, 'observe', side_effect=OSError('private')):
                with self.assertRaisesRegex(Refused, 'close-failed:approval,upstream,disabled-proof'):
                    close(self.runtime, self.plan, self.directory, self.runtime.topology())
        self.assertEqual(self.runtime.edges, [(self.plan.candidate, False), (self.plan.prior, False)])

    @unittest.skipUnless(__import__('os').name == 'posix', 'Linux updater lock')
    def test_existing_updater_lock_inode_contends(self):
        app = self.directory / '.auto-update'
        app.mkdir()
        (app / 'update.lock').touch()
        with updater_lock(self.directory):
            with self.assertRaisesRegex(Refused, 'updater-busy'):
                with updater_lock(self.directory):
                    self.fail('double lock')


if __name__ == '__main__':
    unittest.main()
