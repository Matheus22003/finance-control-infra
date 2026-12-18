import datetime as dt
import json
import os
import tempfile
import unittest
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from qa2_operator import BFF_REVISION, OperationFailure, Plan, Refused, Release
from qa2_runtime import DockerRuntime, CLI, SITE, MIGRATIONS, diagnostic


class AdapterTests(unittest.TestCase):
    def test_schema_contract_and_strict_equality(self):
        self.c.p['seed_addresses'] = ['qa@example.invalid']
        self.c.container = Mock(return_value={'Id': 'fixture'})
        known = '20260804005104_AddUserProfile'
        self.assertIn(known, MIGRATIONS)
        for rows, expected in ((MIGRATIONS, True),
                               (tuple(x.replace(known, '20260804205104_AddUserProfile') for x in MIGRATIONS), False),
                               (MIGRATIONS + ('extra',), False)):
            self.c.run = Mock(return_value=('\n'.join((*rows, '1')) + '\n').encode())
            self.assertEqual(self.c.database_proof(), (expected, True))

    def test_diagnostic_first_failure_and_redaction(self):
        self.assertEqual(diagnostic(OperationFailure('probe', Refused('upstream-open-unproven'), True), 'preflight'),
                         'QA2: FAIL phase=probe first=upstream-open-unproven close_failed=true')
        self.assertEqual(diagnostic(Refused('not-for-output'), 'preflight'),
                         'QA2: FAIL phase=preflight first=unclassified close_failed=false')
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        profile = dict(uid=1654, authorization=temp.name, control=temp.name,
                       journal=temp.name, project='qa2-fixture', origin='https://web.example.invalid')
        self.c = DockerRuntime(profile, {'enabled': b'{"services":{"bff":{"restart":"always"}}}'})
        self.c.control.write_text(json.dumps(dict(state='Running', generation='prior')), encoding='utf-8')
        self.c.baseline = ('same',)

    def transfer(self, wait_error=None):
        c = self.c
        ordered = Mock()
        for name in ('compose', 'drained', 'container', 'inspect_container', 'cli_id',
                     'run', 'settle_cli', 'normal_health', 'topology'):
            setattr(c, name, getattr(ordered, name))
        c.container.return_value = {'Id': 'server'}
        c.inspect_container.return_value = {'State': {'Running': False}}
        c.cli_id.return_value = 'cli'
        c.run.return_value = b'0'
        c.run.side_effect = wait_error
        c.normal_health.return_value = True
        c.topology.return_value = c.baseline
        if wait_error:
            with self.assertRaises(Refused):
                c.emit_once()
        else:
            c.emit_once()
        calls = ordered.mock_calls
        names = [call[0] for call in calls]
        compose = [call for call in calls if call[0] == 'compose']
        self.assertEqual([call.args[0] for call in compose], ['stop', 'run', 'up'])
        self.assertEqual(compose[2].args, ('up', '-d', '--no-recreate', '--no-deps', '--no-build',
                                           '--pull', 'never', '--wait', '--wait-timeout', '40', 'bff'))
        self.assertEqual(compose[0].args[-1], 'bff')
        self.assertEqual(compose[1].args[-4:], ('--name', CLI, 'bff', '--provision-qa2'))
        self.assertEqual(json.loads(compose[1].kwargs['config'])['services']['bff']['restart'], 'no')
        self.assertLess(names.index('settle_cli'), len(names) - 1 - names[::-1].index('compose'))
        self.assertEqual(json.loads(c.control.read_bytes())['generation'], 'prior')

    def test_handoff_stops_only_bff_and_restores_after_cli(self):
        self.transfer()

    def test_wait_interruption_never_reissues_and_restores_server(self):
        self.transfer(Refused('interrupted'))

    def test_wrong_correlation_refuses_even_with_bypass_header(self):
        with patch('qa2_runtime.request', return_value=(200, {'X-QA-Worker-Bypass': 'true'}, None)) as call:
            self.assertFalse(self.c.observe('open'))
        self.assertEqual(call.call_args.args[1], SITE)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.profile = dict(uid=self.directory.stat().st_uid or 1654, authorization=str(self.directory),
                            control=str(self.directory), journal=str(self.directory),
                            authorization_mount='/run/qa2', project='qa2-fixture')
        self.image = 'ghcr.io/matheus22003/finance-control-bff@sha256:'
        self.plan = Plan(Release('a'*40, self.image+'c'*64, 'e'*64),
                         Release(BFF_REVISION, self.image+'d'*64, 'f'*64), uuid.uuid4(),
                         'qa@example.invalid', 'https://web.example.invalid',
                         dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc))
        self.original = dict(state='Running', generation=str(uuid.uuid4()))
        self.pause = str(uuid.uuid4())
        self.driver = Mock()
        self.peers = [(s, s+'-id') for s in ('edge', 'postgres', 'finance-service', 'debt-service')]
        self.active = 'candidate-id'
        self.residual = False
        self.open_approval = self.directory / 'approval.json'
        self.template = self.restart()
        self.template.control.write_bytes(json.dumps(self.original).encode())
        self.template.journal.write_bytes(b'journal')
        self.template.original_control = self.template.control.read_bytes()
        self.template.image_ids = dict(prior='prior-id', enabled='candidate-id')
        self.template.baseline = self.topology()
        self.template.begin_recovery_record(self.plan)
        self.patch = patch('qa2_runtime.protected', side_effect=Path.read_bytes)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def topology(self):
        info = self.directory.joinpath('dispatch-journal.json').stat()
        return [], [], self.peers, (info.st_dev, info.st_ino)

    def restart(self):
        r = DockerRuntime(self.profile, {'prior': b'prior', 'enabled': b'enabled', 'disabled': b'disabled'})
        if os.name != 'posix' or self.directory.stat().st_uid == 0:
            r.verify_recovery_paths = Mock()
        r.record_path = self.directory / 'recovery.json'
        r.container = Mock(side_effect=lambda s='bff': {'Id': dict(self.peers)[s]} if s != 'bff' else {})
        r.service_ids = Mock(return_value=['a'*64])
        r.inspect_container = Mock(side_effect=lambda _: {'Image': self.active})
        r.execution_identity = Mock(return_value=True)
        r.env_matches = Mock(side_effect=lambda c, enabled: enabled == (self.active == 'candidate-id'))
        r.image = Mock(side_effect=lambda release: 'prior-id' if release == self.plan.prior else 'candidate-id')
        r.topology = self.topology
        r.database_proof = Mock(return_value=(True, True))
        r.cli_id = Mock(side_effect=lambda: 'owned-cli' if self.residual else None)
        def settle():
            self.driver('settle')
            self.residual = False
        r.settle_cli = settle
        def apply(release, enabled):
            self.assertFalse(self.residual)
            self.assertFalse(enabled)
            self.driver('prior' if release == self.plan.prior else 'disabled')
            if release == self.plan.prior:
                self.active = 'prior-id'
                r.control.write_bytes(r.original_control)
        r.apply_bff = apply
        r.normal_health = Mock(return_value=True)
        r.observe = Mock(return_value=True)
        r.emit_once = Mock(side_effect=AssertionError('recover must not emit'))
        return r

    def cut(self, phase):
        self.template.phase(phase, pause_generation=self.pause)
        self.template.control.write_text(json.dumps(dict(state='Paused', generation=self.pause)))

    def test_cuts_at_stop_cli_and_return_and_second_recovery(self):
        for phase in ('stop', 'cli', 'return'):
            with self.subTest(phase=phase):
                self.cut(phase)
                self.active = 'prior-id' if phase == 'return' else 'candidate-id'
                self.residual = phase == 'cli'
                r = self.restart()
                self.assertTrue(r.recover(self.plan, nullcontext()))
                self.assertFalse(r.recover(self.plan, nullcontext()))
                r.emit_once.assert_not_called()
                self.assertEqual([c.args[0] for c in self.driver.call_args_list[-3:]],
                                 ['settle', 'disabled', 'prior'])
                self.assertEqual(json.loads(r.control.read_bytes()), self.original)

    def test_lock_and_daemon_failure_leave_record_without_mutations(self):
        @contextmanager
        def busy():
            raise Refused('updater-busy')
            yield
        r = self.restart()
        with self.assertRaisesRegex(Refused, 'updater-busy'):
            r.recover(self.plan, busy())
        with self.assertRaisesRegex(Refused, 'recovery-required'):
            r.ensure_idle()
        r.image.side_effect = Refused('daemon-down')
        with self.assertRaisesRegex(Refused, 'daemon-down'):
            r.recover(self.plan, nullcontext())
        self.driver.assert_not_called()
        self.assertTrue(self.restart().recover(self.plan, nullcontext()))

    def test_foreign_approval_is_preserved_and_blocks_success(self):
        value = json.dumps(dict(OperationId=str(uuid.uuid4())))
        self.open_approval.write_text(value)
        r = self.restart()
        with self.assertRaisesRegex(Refused, 'close-failed:approval'):
            r.recover(self.plan, nullcontext())
        self.assertEqual(self.open_approval.read_text(), value)
        self.assertEqual(self.active, 'prior-id')
        self.assertTrue(r.record_path.exists())

    def test_unknown_cli_prevents_bff_start(self):
        r = self.restart()
        r.settle_cli = Mock(side_effect=Refused('cli-operation-mismatch'))
        with self.assertRaisesRegex(Refused, 'cli-operation-mismatch'):
            r.recover(self.plan, nullcontext())
        self.driver.assert_not_called()
        self.assertTrue(r.record_path.exists())


if __name__ == '__main__':
    unittest.main()
