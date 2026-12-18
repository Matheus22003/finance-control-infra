"""Linux QA2 adapter. Only a root-owned profile selects the fixed operation.

No host installation is implied by this module; see QA2-OPERATOR.md.
"""
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from qa2_operator import (BFF_REVISION, ClosureFailure, OperationFailure, Plan, Release, Refused, close, landing_proof, operate,
                          require, sync_dir, updater_lock)

PROFILE = Path('/etc/finance-control/qa2-operator/profile.json')
APP = Path('/DATA/AppData/finance-control')
DOCKER = '/usr/bin/docker'
CLI = 'finance-control-qa2-cli'
CTL = '/run/finance-control-email'
JOURNAL = '/var/lib/finance-control-email'
SITE = '/api/v1/auth/qa-access?ngsw-bypass=true'
MIGRATIONS = ('20260801155129_InitialIdentity', '20260803155518_AddUserNotifications',
              '20260803172403_AddUserSessions', '20260804005104_AddUserProfile',
              '20260810215547_AddNotificationDeduplicationKey', '20260818023224_PersistDataProtectionKeys',
              '20260825231659_AddCompleteNotifications', '20261208012122_AddConfirmationEmailOutbox',
              '20260903023557_AddMobileSessionDeviceBinding', '20261116195853_AddMobilePushDevices')


def protected(path):
    for part in (path, *path.parents):
        info = part.lstat()
        require(info.st_uid == 0 and not stat.S_ISLNK(info.st_mode) and
                not info.st_mode & 0o022, 'unprotected-profile')
    require(stat.S_ISREG(path.stat().st_mode) and not path.stat().st_mode & 0o077,
            'unprotected-file')
    return path.read_bytes()


def private_write(path, value, mode=0o644):
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(value)
            if os.name == 'posix':
                os.fchmod(f.fileno(), mode)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    sync_dir(path.parent)


def invoke(args, *, stdin=None, timeout=30, optional=False):
    action = ({'image': 'image-inspect', 'container': 'container-action', 'network': 'network-inspect',
               'exec': 'database-read', 'ps': 'container-list', 'wait': 'cli-wait',
               'stop': 'cli-stop'}.get(args[0], 'docker-action'))
    if args[0] == 'compose':
        action = 'compose-' + args[7] if len(args) > 7 and args[7] in ('ps', 'config', 'up', 'stop', 'start', 'run') else 'compose-action'
    try:
        p = subprocess.run([DOCKER, *args], input=stdin, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout, check=False,
                           env={'PATH': '/usr/bin:/bin', 'HOME': '/root',
                                'COMPOSE_DISABLE_ENV_FILE': '1', 'LC_ALL': 'C'})
        if optional and p.returncode == 1:
            return None
        if p.returncode != 0:
            output = p.stderr.lower()
            detail = next((k for needle, k in ((b'requires at least', 'usage'),
                           (b'no such image', 'image-missing'), (b'permission denied', 'permission'),
                           (b'no such container', 'container-missing'), (b'authentication failed', 'auth'),
                           (b'does not exist', 'missing'), (b'cannot connect', 'connection'),
                           (b'address already in use', 'address-busy'), (b'unknown flag', 'usage'),
                           (b'pull access denied', 'image-missing'), (b'not found', 'not-found'),
                           (b'invalid endpoint', 'invalid-network'), (b'no available ipv4', 'invalid-network'),
                           (b'unhealthy', 'unhealthy'), (b'exited', 'exited'),
                           (b'invalid mount', 'invalid-mount'), (b'conflict', 'conflict'),
                           (b'dependency failed', 'dependency'))
                           if needle in output), 'failed')
            raise Refused(f'{action}-{detail}')
        return p.stdout
    except (OSError, subprocess.TimeoutExpired):
        raise Refused('docker-action-uncertain') from None


def loopback(pid):
    require(type(pid) is int and pid > 1, 'server-pid-unproven')
    try:
        result = subprocess.run(['/usr/bin/nsenter', '--target', str(pid), '--net', '--',
                                 '/usr/bin/curl', '-qfsS', '--noproxy', '*', '--max-time', '5',
                                 'http://127.0.0.1:8080/internal/operations/email-dispatch'],
                                env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=8, check=False)
        require(result.returncode == 0, 'dispatch-probe-failed')
        return json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused('dispatch-probe-unavailable') from None


class DockerRuntime:
    def __init__(self, profile, configs, run=invoke):
        self.p, self.configs, self.run = profile, configs, run
        self.approval_uid = profile['uid']
        self.directory = Path(profile['authorization'])
        self.control = Path(profile['control']) / 'control.json'
        self.journal = Path(profile['journal']) / 'dispatch-journal.json'
        self.current = 'prior'
        self.record_path = PROFILE.parent / 'recovery.json'
        self.recovery = None
        require(re.fullmatch('[a-z0-9][a-z0-9_-]*', profile['project']), 'invalid-project')
        require(isinstance(self.approval_uid, int) and self.approval_uid > 0, 'invalid-runtime-uid')

    def compose(self, *action, timeout=30, config=None):
        return self.run(['compose', '--env-file', '/dev/null', '-p', self.p['project'],
                         '-f', '-', *action], stdin=self.configs[self.current] if config is None else config,
                        timeout=timeout)

    def container(self, service='bff'):
        result = self.service_ids(service)
        require(len(result) == 1 and re.fullmatch('[0-9a-f]{64}', result[0]), 'service-identity')
        return self.inspect_container(result[0])

    def service_ids(self, service):
        return self.run(['ps', '--all', '--quiet', '--no-trunc', '--filter',
                         'label=com.docker.compose.project=' + self.p['project'], '--filter',
                         'label=com.docker.compose.service=' + service, '--filter',
                         'label=com.docker.compose.oneoff=False']).decode().split()

    def inspect_container(self, container):
        return json.loads(self.run(['container', 'inspect', container]))[0]

    def ensure_idle(self):
        require(not os.path.lexists(self.record_path), 'recovery-required')

    def recovery_binding(self, plan):
        return dict(operation=plan.operation.hex, project=self.p['project'], uid=self.approval_uid,
                    authorization=str(self.directory), authorization_mount=self.p['authorization_mount'],
                    control=str(self.control), journal=str(self.journal),
                    images=[plan.prior.image, plan.candidate.image],
                    revisions=[plan.prior.revision, plan.candidate.revision],
                    configs={k: hashlib.sha256(v).hexdigest() for k, v in self.configs.items()})

    def begin_recovery_record(self, plan):
        self.ensure_idle()
        original = self.control_signal(self.original_control)
        self.recovery = dict(version=1, binding=self.recovery_binding(plan),
                             topology=self.baseline, control=original,
                             image_ids=[self.image_ids['prior'], self.image_ids['enabled']])
        self.phase('prepared')

    @staticmethod
    def control_signal(raw):
        require(len(raw) <= 1024, 'control-invalid')
        doc = json.loads(raw)
        require(set(doc) == {'state', 'generation'} and doc['state'] in ('Running', 'Paused') and
                str(uuid.UUID(doc['generation'])) == doc['generation'], 'control-invalid')
        return doc

    def verify_recovery_paths(self):
        require(self.directory.resolve() == self.directory and self.directory.is_dir() and
                self.directory.stat().st_uid == self.approval_uid and not self.directory.stat().st_mode & 0o007 and
                self.control.parent.resolve() == self.control.parent and not self.control.is_symlink() and
                self.journal.parent.resolve() == self.journal.parent and not self.journal.is_symlink(),
                'recovery-path-mismatch')

    def phase(self, phase, **fields):
        if self.recovery is not None:
            self.recovery.update(phase=phase, **fields)
            private_write(self.record_path, json.dumps(self.recovery).encode(), 0o600)

    def finish_recovery_record(self):
        self.phase('restored')  # retain evidence if interrupted before unlink
        self.record_path.unlink()
        sync_dir(self.record_path.parent)
        self.recovery = None

    def recover(self, plan, lock, *, reconcile=False):
        with lock:
            if not os.path.lexists(self.record_path):
                require(self.cli_id() is None and not os.path.lexists(self.directory / 'approval.json'),
                        'orphan-qa2-state')
                return False
            raw = protected(self.record_path)
            require(len(raw) <= 65536, 'recovery-record-invalid')
            doc = json.loads(raw)
            require(doc['version'] == 1 and doc['binding'] == self.recovery_binding(plan) and
                    plan.candidate.revision == BFF_REVISION and plan.prior.valid() and plan.candidate.valid() and
                    doc['phase'] in ('prepared', 'enable', 'drain', 'stop', 'cli', 'reclaim',
                                     'disable', 'return', 'restored'), 'recovery-binding-mismatch')
            self.verify_recovery_paths()
            original = self.control_signal(json.dumps(doc['control']).encode())
            current_control = self.control_signal(self.control.read_bytes())
            require(original['state'] == 'Running' and (current_control == original or
                    current_control == {'state': 'Paused', 'generation': doc.get('pause_generation')}),
                    'foreign-control-state')
            prior, candidate = self.image(plan.prior), self.image(plan.candidate)
            require(prior != candidate and doc.get('image_ids') == [prior, candidate], 'recovery-image-mismatch')
            self.image_ids = {'prior': prior, 'enabled': candidate, 'disabled': candidate}
            self.prior = plan.prior
            self.original_control = json.dumps(original).encode()
            mounts, nets, peers, inode = doc['topology']
            self.baseline = ([tuple(x) for x in mounts], [tuple(x) for x in nets],
                             [tuple(x) for x in peers], tuple(inode))
            require(set(s for s, _ in peers) == {'edge', 'postgres', 'finance-service', 'debt-service'} and
                    all(self.container(s)['Id'] == cid for s, cid in peers) and
                    (self.journal.stat().st_dev, self.journal.stat().st_ino) == tuple(inode), 'recovery-topology')
            for name, network_id in nets:
                network = json.loads(self.run(['network', 'inspect', network_id]))[0]
                require(network['Id'] == network_id and network['Name'] == name, 'recovery-network-mismatch')
            result = self.service_ids('bff')
            require(not result or (len(result) == 1 and re.fullmatch('[0-9a-f]{64}', result[0])), 'service-identity')
            if result:
                active = self.inspect_container(result[0])
                require(self.execution_identity(active) and active['Image'] in (prior, candidate), 'foreign-bff')
                self.current = 'prior' if active['Image'] == prior else (
                    'enabled' if self.env_matches(active, True) else 'disabled')
                require(self.env_matches(active, self.current == 'enabled') and
                        self.topology() == self.baseline, 'recovery-topology')
            require(all(self.database_proof()), 'recovery-schema-or-seed-pending')
            self.recovery = doc
            self.validate_markers(plan)
            self.settle_cli()
            require(self.cli_id() is None, 'cli-still-owns-journal')
            first = None
            if reconcile:
                try:
                    self.reconcile_delivery(plan)
                except BaseException as error:
                    first = error
            try:
                close(self, plan, self.directory, self.baseline, recovering=True)
            except BaseException:
                if first is not None:
                    raise OperationFailure('reconcile', first, True) from None
                raise
            if first is not None:
                raise OperationFailure('reconcile', first) from None
            self.finish_recovery_record()
            return True

    def reconcile_delivery(self, plan):
        # Recovery must already have closed/revoked this operation. The signed
        # statement is verified by the pinned offline BFF, not by this wrapper.
        prefix = plan.operation.hex
        require(not os.path.lexists(self.directory / 'approval.json') and
                all((self.directory / (prefix + suffix)).is_file() for suffix in ('.spent', '.revoked')),
                'reconciliation-not-revoked')
        proof = self.directory / (prefix + '.acceptance.json')
        rejection = self.journal.parent / ('qa2-' + prefix + '.rejection.json')
        def bounded(path):
            return path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4096
        rejected = bounded(rejection) and not os.path.lexists(proof) and not os.path.lexists(
            self.directory / (prefix + '.ready'))
        require(rejected or (bounded(proof) and not os.path.lexists(rejection)),
                'acceptance-proof-unavailable')
        config = json.loads(self.configs['enabled'])
        bff = config['services']['bff']
        key = bff['environment'].get('QaProvisioning__AcceptancePublicKey')
        require(rejected or (isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9+/]{100,180}={0,2}', key)),
                'acceptance-key-unconfigured')
        for prop in ('networks', 'depends_on', 'ports', 'healthcheck'):
            bff.pop(prop, None)
        bff.update(network_mode='none', restart='no')
        bff['environment'] = {k: v for k, v in bff['environment'].items()
                              if k.startswith('EmailDispatch__') or k in
                              ('ASPNETCORE_ENVIRONMENT', 'QaProvisioning__AcceptancePublicKey',
                               'QaProvisioning__AuthorizationDirectory')}
        generation = str(uuid.uuid4())
        self.phase('stop', pause_generation=generation)
        private_write(self.control, json.dumps(dict(state='Paused', generation=generation)).encode())
        try:
            if self.service_ids('bff'):
                c = self.container()
                self.compose('stop', '-t', '30', 'bff', timeout=45)
                require(not self.inspect_container(c['Id'])['State']['Running'], 'server-still-running')
            self.phase('cli')
            self.compose('run', '-d', '--no-deps', '--pull', 'never', '--label',
                         'finance-control.qa2-operation=' + prefix, '--name', CLI,
                         'bff', '--reconcile-qa2-email', str(plan.operation), config=json.dumps(config).encode())
            identity = self.cli_id()
            require(identity is not None and self.run(['wait', identity], timeout=60).strip() == b'0',
                    'acceptance-proof-refused')
        finally:
            self.settle_cli()

    def validate_markers(self, plan):
        prefix = plan.operation.hex
        present = set()
        for name, size in (('infra-intent', 1), ('infra-attempt', 1), ('spent', 1), ('ready', 32), ('revoked', 1)):
            path = self.directory / (prefix + '.' + name)
            if os.path.lexists(path):
                info = path.lstat()
                require(stat.S_ISREG(info.st_mode) and info.st_size == size and
                        info.st_uid in (0, self.approval_uid), 'recovery-marker-invalid')
                present.add(name)
        require(('ready' not in present or 'spent' in present) and
                ('spent' not in present or 'infra-attempt' in present) and
                ('infra-attempt' not in present or 'infra-intent' in present), 'recovery-marker-order')

    def image(self, release):
        raw = json.loads(self.run(['image', 'inspect', release.image]))[0]
        require(release.image in raw['RepoDigests'] and raw['Config']['Labels'].get(
            'org.opencontainers.image.revision') == release.revision, 'image-provenance')
        return raw['Id']

    @staticmethod
    def mounts(c):
        return sorted((m['Type'], m['Source'], m['Destination'], m['RW']) for m in c['Mounts'])

    def topology(self):
        c = self.container()
        mounts = self.mounts(c)
        required = [('bind', str(self.control.parent), CTL, False),
                    ('bind', str(self.journal.parent), JOURNAL, True)]
        if self.current != 'prior':
            required.append(('bind', str(self.directory), self.p['authorization_mount'], True))
        require(all(m in mounts for m in required), 'required-mount-mismatch')
        invariant = [m for m in mounts if m[2] != self.p['authorization_mount']]
        nets = sorted((name, net['NetworkID']) for name, net in c['NetworkSettings']['Networks'].items())
        peers = [(s, self.container(s)['Id']) for s in ('edge', 'postgres', 'finance-service', 'debt-service')]
        return invariant, nets, peers, (self.journal.stat().st_dev, self.journal.stat().st_ino)

    def env_matches(self, c, enabled):
        env = dict(item.split('=', 1) for item in c['Config']['Env'] if '=' in item)
        return (env.get('ASPNETCORE_ENVIRONMENT') == 'Production' and
                env.get('DOTNET_ENVIRONMENT', 'Production') == 'Production' and
                env.get('QaProvisioning__Enabled', 'false') == str(enabled).lower() and
                env.get('EmailDispatch__ControlPath', CTL+'/control.json') == CTL+'/control.json' and
                env.get('EmailDispatch__JournalPath', JOURNAL) == JOURNAL and
                (not enabled or (env.get('QaProvisioning__TargetEmail'),
                 env.get('QaProvisioning__PublicBaseUrl'), env.get('QaProvisioning__AuthorizationDirectory')) ==
                 (self.p['target'], self.p['origin'], self.p['authorization_mount'])))

    def execution_identity(self, c):
        labels = c['Config']['Labels']
        return (c['Config']['User'].split(':')[0] == str(self.approval_uid) and
                c['Config']['Entrypoint'] == ['dotnet', 'FinanceControl.Bff.dll'] and
                labels.get('com.docker.compose.project') == self.p['project'] and
                labels.get('com.docker.compose.service') == 'bff')

    def database_proof(self):
        # Root-owned fixture specifies the seed addresses; pass them as SQL
        # literals generated from hex, never in argv or receipt. SELECT only.
        seeds = self.p['seed_addresses']
        require(isinstance(seeds, list) and 1 <= len(seeds) <= 2 and
                len(set(seeds)) == len(seeds), 'seed-binding')
        expr = ["convert_from(decode('%s','hex'),'UTF8')" % x.encode().hex() for x in seeds]
        sql = ('BEGIN READ ONLY; SELECT "MigrationId" FROM "__EFMigrationsHistory"; '
               'SELECT count(*) FROM "users" WHERE "Email" IN (' + ','.join(expr) + '); ROLLBACK;')
        pg = self.container('postgres')
        lines = self.run(['exec', '-i', '-u', 'postgres', pg['Id'], 'psql', '-X', '-qAt',
                          '-v', 'ON_ERROR_STOP=1', '-d', 'fc_bff'], stdin=sql.encode()).decode().splitlines()
        return set(lines[:-1]) == set(MIGRATIONS), lines[-1:] == [str(len(seeds))]

    def inspect(self, plan):
        for directory in (self.directory, self.control.parent, self.journal.parent):
            require(directory.is_absolute() and directory.resolve() == directory and directory.is_dir() and
                    directory.stat().st_uid in (0, self.approval_uid) and
                    not directory.stat().st_mode & 0o007, 'unprotected-runtime-directory')
        require(self.directory.stat().st_uid == self.approval_uid and
                self.directory.stat().st_mode & 0o700 == 0o700 and
                not os.path.lexists(self.directory / 'approval.json'), 'authorization-not-closed')
        require(not self.control.is_symlink() and not self.journal.is_symlink(), 'runtime-file-alias')
        self.control_signal(self.control.read_bytes())
        require(self.journal.is_file() and self.journal.stat().st_uid == self.approval_uid,
                'journal-identity')
        require(self.cli_id() is None, 'cli-already-present')
        docs = {key: json.loads(data) for key, data in self.configs.items()}
        for key, release in (('prior', plan.prior), ('enabled', plan.candidate), ('disabled', plan.candidate)):
            doc = docs[key]
            svc = doc['services']['bff']
            require(not doc.get('include') and svc['image'] == release.image and not svc.get('build') and
                    not svc.get('entrypoint') and not svc.get('command') and not svc.get('privileged') and
                    not svc.get('ports') and not svc.get('env_file') and not svc.get('extends') and
                    not svc.get('post_start') and not svc.get('pre_stop') and not svc.get('volumes_from'),
                    'unsafe-bff-config')
            other = {**doc, 'services': {s: v for s, v in doc['services'].items() if s != 'bff'}}
            if key == 'prior':
                baseline_config = other
                prior_svc = svc
            require(other == baseline_config, 'non-bff-config-changed')
            require({k: v for k, v in svc.items() if k not in ('image', 'environment', 'volumes')} ==
                    {k: v for k, v in prior_svc.items() if k not in ('image', 'environment', 'volumes')},
                    'bff-execution-config-changed')
            env = svc['environment']
            require(isinstance(env, dict) and all(isinstance(v, str) for v in env.values()) and
                    {k: v for k, v in env.items() if not k.startswith('QaProvisioning__')} ==
                    {k: v for k, v in prior_svc['environment'].items() if not k.startswith('QaProvisioning__')},
                    'non-qa-environment-changed')
            expected_seeds = [env.get('DemoUser__Email')]
            if env.get('DemoUser__FriendEmail') and env.get('DemoUser__FriendPassword'):
                expected_seeds.append(env['DemoUser__FriendEmail'])
            require(expected_seeds == self.p['seed_addresses'] and all(expected_seeds), 'seed-binding')
            conn = dict(part.split('=', 1) for part in env['ConnectionStrings__BffDatabase'].split(';')
                        if '=' in part)
            conn = {k.strip().lower(): v.strip() for k, v in conn.items()}
            require(conn.get('host') == 'postgres' and conn.get('database') == 'fc_bff' and
                    conn.get('port', '5432') == '5432' and
                    'server' not in conn and 'initial catalog' not in conn, 'database-binding')
            want = prior_svc.get('volumes', [])
            added = {'type': 'bind', 'source': str(self.directory), 'target': self.p['authorization_mount']}
            require(svc.get('volumes', []) == (want if key == 'prior' else [*want, added]),
                    'unexpected-volume-delta')
            rendered = json.loads(self.run(['compose', '--env-file', '/dev/null', '-p', self.p['project'],
                                            '-f', '-', 'config', '--format', 'json'], stdin=self.configs[key]))
            effective = rendered['services']['bff']
            require(effective['image'] == release.image and
                    self.env_matches({'Config': {'Env': [f'{k}={v}' for k, v in effective['environment'].items()]}},
                                     key == 'enabled'), 'rendered-bff-mismatch')
        prior, candidate = self.image(plan.prior), self.image(plan.candidate)
        active = self.container()
        require(prior != candidate and active['Image'] == prior and self.execution_identity(active) and
                self.env_matches(active, False), 'active-bff-mismatch')
        schema, seeds = self.database_proof()
        require(schema, 'schema-mismatch')
        require(seeds, 'seeds-mismatch')
        self.baseline = self.topology()
        self.image_ids = {'prior': prior, 'enabled': candidate, 'disabled': candidate}
        self.prior = plan.prior
        before = self.dispatch_status()
        require(before['state'] == 'Running' and before['fault'] is None and before['unresolved'] == 0,
                'dispatch-not-ready')
        self.original_control = self.control.read_bytes()
        original = self.control_signal(self.original_control)
        require(original['state'] == 'Running' and before['generation'] == original['generation'],
                'dispatch-control-mismatch')
        return dict(environment='Production', active=plan.prior, images=(plan.prior, plan.candidate),
                    dedicated_binding=(self.p['target'], self.p['origin']), candidate_schema_clean=schema,
                    candidate_seeds_present=seeds, closed=True, topology=self.baseline)

    def apply_bff(self, release, enabled):
        if not enabled:
            self.settle_cli()
        require(self.cli_id() is None, 'cli-still-owns-journal')
        phase = 'enabled' if enabled else ('prior' if release == self.prior else 'disabled')
        self.phase({'enabled': 'enable', 'prior': 'return', 'disabled': 'disable'}[phase])
        self.current = phase
        self.compose('up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                     '--wait', '--wait-timeout', '90', 'bff', timeout=105)
        c = self.container()
        require(c['Image'] == self.image_ids[phase] and self.execution_identity(c) and self.env_matches(c, enabled) and
                self.topology() == self.baseline, 'applied-bff-unproven')
        if not enabled:
            status = self.dispatch_status()
            if status['unresolved'] > 0 and self.recovery is not None:
                # Keep the journal and pending record. Crash recovery can return
                # HTTP service, but cannot resolve a provider's delivery.
                signal = self.control_signal(self.control.read_bytes())
                require(status['fault'] is None and status['inFlight'] == 0 and
                        status['state'] == 'Pausing' and status['generation'] == signal['generation'],
                        'dispatch-return-unproven')
                if phase == 'prior' and self.control.read_bytes() != self.original_control:
                    private_write(self.control, self.original_control)
                raise Refused('dispatch-delivery-uncertain')
            if self.control.read_bytes() != self.original_control:
                require(status['fault'] is None and status['unresolved'] == 0 and status['inFlight'] == 0,
                        'dispatch-return-unproven')
                private_write(self.control, self.original_control)
            self.drained('Running', json.loads(self.original_control)['generation'])

    def observe(self, state):
        if state == 'disabled':
            return self.current == 'disabled' and self.env_matches(self.container(), False)
        correlation = str(uuid.uuid4())
        status, headers, _ = request(self.p['origin'], SITE, correlation)
        return headers.get('X-Correlation-ID') == correlation and landing_proof(status, headers, state)

    def dispatch_status(self):
        # True loopback, via the verified server PID, with no container creation.
        c = self.container()
        require(c['State']['Running'], 'server-not-running')
        return loopback(c['State']['Pid'])

    def drained(self, state, generation):
        for _ in range(30):
            s = self.dispatch_status()
            require(s['fault'] is None and s['unresolved'] == 0, 'dispatch-unresolved')
            if s['generation'] == generation and s['state'] == state and s['inFlight'] == 0:
                return
            time.sleep(1)
        raise Refused('dispatch-not-drained')

    def cli_id(self):
        containers = self.run(['ps', '--all', '--quiet', '--no-trunc', '--filter', 'name=^/'+CLI+'$']).decode().split()
        require(len(containers) <= 1 and all(re.fullmatch('[0-9a-f]{64}', c) for c in containers), 'cli-identity')
        return containers[0] if containers else None

    def settle_cli(self):
        identity = self.cli_id()
        if identity is None:
            return
        c = self.inspect_container(identity)
        labels = c['Config']['Labels']
        command = c['Config']['Cmd']
        reconciliation = (self.recovery is not None and
                          command == ['--reconcile-qa2-email', str(uuid.UUID(self.recovery['binding']['operation']))] and
                          c['HostConfig'].get('NetworkMode') == 'none')
        require(labels.get('com.docker.compose.project') == self.p['project'] and
                labels.get('com.docker.compose.oneoff', '').lower() == 'true' and
                self.execution_identity(c) and
                c['Image'] == self.image_ids['enabled'] and (command == ['--provision-qa2'] or reconciliation) and
                c['HostConfig']['RestartPolicy']['Name'] in ('', 'no'),
                'cli-identity')
        if self.recovery is not None:
            require(labels.get('finance-control.qa2-operation') == self.recovery['binding']['operation'] and
                    ('bind', str(self.journal.parent), JOURNAL, True) in self.mounts(c) and
                    ('bind', str(self.control.parent), CTL, False) in self.mounts(c) and
                    ('bind', str(self.directory), self.p['authorization_mount'], True) in self.mounts(c),
                    'cli-operation-mismatch')
        if c['State']['Running']:
            self.run(['stop', '--time', '10', identity], timeout=20)
        require(not self.inspect_container(identity)['State']['Running'], 'cli-still-running')
        self.run(['container', 'rm', identity])

    def emit_once(self):
        control = self.control.read_bytes()
        prior = json.loads(control)
        require(prior['state'] == 'Running', 'dispatch-not-running')
        generation = str(uuid.uuid4())
        paused = json.dumps(dict(state='Paused', generation=generation)).encode()
        self.phase('drain', pause_generation=generation)
        try:
            private_write(self.control, paused)
            self.drained('Paused', generation)
            c = self.container()
            self.phase('stop')
            self.compose('stop', '-t', '30', 'bff', timeout=45)
            require(not self.inspect_container(c['Id'])['State']['Running'], 'server-still-running')
            private_write(self.control, control)
            cli_config = json.loads(self.configs['enabled'])
            cli_config['services']['bff']['restart'] = 'no'
            label = ('finance-control.qa2-operation=' + self.recovery['binding']['operation']
                     if self.recovery is not None else 'finance-control.qa2-operation=unbound')
            self.phase('cli')
            self.compose('run', '-d', '--no-deps', '--pull', 'never', '--label', label, '--name', CLI,
                         'bff', '--provision-qa2', config=json.dumps(cli_config).encode())
            identity = self.cli_id()
            require(identity is not None and self.run(['wait', identity], timeout=60).strip() == b'0',
                    'cli-outcome-uncertain')
        finally:
            # Prevent CLI admission before attempting to regain sole server ownership.
            try:
                self.phase('reclaim')
                private_write(self.control, paused)
            finally:
                self.settle_cli()
                self.compose('up', '-d', '--no-recreate', '--no-deps', '--no-build', '--pull', 'never',
                             '--wait', '--wait-timeout', '40', 'bff', timeout=50)
                self.drained('Paused', generation)
                for _ in range(30):
                    if self.normal_health():
                        break
                    time.sleep(1)
                else:
                    raise Refused('server-restart-unproven')
                require(self.topology() == self.baseline, 'journal-return-unproven')
                private_write(self.control, control)

    def await_outcome(self, deadline):
        while dt.datetime.now(dt.timezone.utc) < deadline:
            if self.observe('closed'):
                return
            time.sleep(2)

    def normal_health(self):
        c = self.container()
        correlation = str(uuid.uuid4())
        status, headers, _ = request(self.p['origin'], '/api/v1/users/me', correlation)
        return (c['State'].get('Health', {}).get('Status') == 'healthy' and status == 401 and
                headers.get('X-Correlation-ID') == correlation)


def request(origin, path, correlation):
    u = urlsplit(origin)
    conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=8)
    try:
        conn.request('GET', path, headers={'X-Correlation-ID': correlation, 'Cache-Control': 'no-cache'})
        rsp = conn.getresponse()
        wanted = ('X-Correlation-ID', 'X-QA-Worker-Bypass', 'Cache-Control', 'Referrer-Policy',
                  'Content-Type', 'Content-Security-Policy')
        return rsp.status, {key: rsp.getheader(key) for key in wanted if rsp.getheader(key) is not None}, None
    finally:
        conn.close()


def main():
    require(sys.platform == 'linux' and os.geteuid() == 0 and sys.argv[1:] in ([], ['--recover'], ['--reconcile']),
            'operator-identity')
    p = json.loads(protected(PROFILE))
    configs = {k: protected(PROFILE.parent / (k+'.json')) for k in ('prior', 'enabled', 'disabled')}
    prior, candidate = (Release(**p[k]) for k in ('prior', 'candidate'))
    require(hashlib.sha256(configs['prior']).hexdigest() == prior.config_sha256 and
            hashlib.sha256(configs['enabled']).hexdigest() == candidate.config_sha256 and
            hashlib.sha256(configs['disabled']).hexdigest() == p['disabled_sha256'], 'config-digest-mismatch')
    plan = Plan(prior, candidate, uuid.UUID(p['operation']), p['target'], p['origin'],
                dt.datetime.fromisoformat(p['expires']))
    runtime = DockerRuntime(p, configs)
    signal.signal(signal.SIGTERM, lambda *_: interruption())
    if sys.argv[1:] in (['--recover'], ['--reconcile']):
        return runtime.recover(plan, updater_lock(APP), reconcile=sys.argv[1:] == ['--reconcile'])
    operate(runtime, plan, runtime.directory, updater_lock(APP), lambda: dt.datetime.now(dt.timezone.utc))
    return True


def interruption():
    raise Refused('operator-interrupted')


PHASES = frozenset('preflight enable approval probe emit await close recover reconcile'.split())
REFUSALS = frozenset('''runtime-not-qualified schema-mismatch seeds-mismatch updater-busy
recovery-required operation-already-used authorization-not-closed required-mount-mismatch
image-provenance config-digest-mismatch active-bff-mismatch rendered-bff-mismatch
unsafe-bff-config non-bff-config-changed bff-execution-config-changed
non-qa-environment-changed unexpected-volume-delta seed-binding database-binding
unprotected-runtime-directory unprotected-profile unprotected-file journal-identity
dispatch-not-ready dispatch-control-mismatch dispatch-probe-failed dispatch-probe-unavailable
dispatch-unresolved dispatch-not-drained dispatch-return-unproven dispatch-delivery-uncertain docker-action-failed
docker-action-uncertain service-identity applied-bff-unproven topology-diverged
flag-alone-not-closed upstream-open-unproven intent-expired submission-unproven
cli-already-present cli-identity cli-operation-mismatch cli-outcome-uncertain
cli-still-owns-journal server-still-running server-restart-unproven server-not-running
journal-return-unproven recovery-binding-mismatch recovery-marker-invalid
recovery-marker-order recovery-topology recovery-path-mismatch recovery-image-mismatch
recovery-network-mismatch recovery-schema-or-seed-pending foreign-control-state
operator-interrupted orphan-qa2-state acceptance-proof-unavailable acceptance-proof-refused
acceptance-key-unconfigured reconciliation-not-revoked'''.split())
REFUSALS |= {f'{action}-{detail}'
             for action in ('image-inspect', 'container-action', 'network-inspect', 'database-read',
                            'container-list', 'cli-wait', 'cli-stop', 'docker-action', 'compose-action',
                            'compose-config', 'compose-ps', 'compose-up', 'compose-stop', 'compose-start', 'compose-run')
             for detail in ('usage', 'image-missing', 'permission', 'container-missing', 'auth', 'missing',
                            'connection', 'address-busy', 'not-found', 'invalid-network', 'unhealthy',
                            'exited', 'invalid-mount', 'conflict', 'dependency', 'failed')}


def diagnostic(error, phase):
    close_failed = False
    if isinstance(error, OperationFailure):
        phase, error, close_failed = error.phase, error.first, error.close_failed
    is_closure = isinstance(error, ClosureFailure)
    if is_closure:
        error, close_failed = error.first, True
    reason = error.args[0] if isinstance(error, Refused) and len(error.args) == 1 else None
    if isinstance(reason, str) and reason.startswith('close-failed:'):
        reason, close_failed = 'closure-unproven', True
    elif not isinstance(reason, str) or reason not in REFUSALS:
        reason = 'closure-unproven' if is_closure else 'unclassified'
    phase = phase if phase in PHASES else 'preflight'
    return f'QA2: FAIL phase={phase} first={reason} close_failed={str(close_failed).lower()}'


if __name__ == '__main__':
    try:
        changed = main()
    except BaseException as error:
        print(diagnostic(error, {('--recover',): 'recover', ('--reconcile',): 'reconcile'}.get(
            tuple(sys.argv[1:]), 'preflight')), file=sys.stderr)
        sys.exit(1)
    print('QA2: PASS; selective return verified' if changed else 'QA2: no pending recovery record')
