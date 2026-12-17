import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from qa2_operator import Refused
from qa2_runtime import DockerRuntime, CLI, SITE


class AdapterTests(unittest.TestCase):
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
        self.assertEqual([call.args[0] for call in compose], ['stop', 'run', 'start'])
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


if __name__ == '__main__':
    unittest.main()
