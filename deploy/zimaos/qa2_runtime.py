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

from qa2_operator import (Plan, Release, Refused, landing_proof, operate,
                          require, sync_dir, updater_lock)

PROFILE = Path('/etc/finance-control/qa2-operator/profile.json')
APP = Path('/DATA/AppData/finance-control')
DOCKER = '/usr/bin/docker'
CLI = 'finance-control-qa2-cli'
CTL = '/run/finance-control-email'
JOURNAL = '/var/lib/finance-control-email'
SITE = '/api/v1/auth/qa-access?ngsw-bypass=true'
MIGRATIONS = ('20260801155129_InitialIdentity', '20260803155518_AddUserNotifications',
              '20260803172403_AddUserSessions', '20260804205104_AddUserProfile',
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


def private_write(path, value):
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(value)
            if os.name == 'posix':
                os.fchmod(f.fileno(), 0o644)  # control state, never payloads
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    sync_dir(path.parent)


def invoke(args, *, stdin=None, timeout=30, optional=False):
    try:
        p = subprocess.run([DOCKER, *args], input=stdin, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                           env={'PATH': '/usr/bin:/bin', 'HOME': '/root',
                                'COMPOSE_DISABLE_ENV_FILE': '1', 'LC_ALL': 'C'})
        if optional and p.returncode == 1:
            return None
        require(p.returncode == 0, 'docker-action-failed')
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
        require(re.fullmatch('[a-z0-9][a-z0-9_-]*', profile['project']), 'invalid-project')
        require(isinstance(self.approval_uid, int) and self.approval_uid > 0, 'invalid-runtime-uid')

    def compose(self, *action, timeout=30, config=None):
        return self.run(['compose', '--env-file', '/dev/null', '-p', self.p['project'],
                         '-f', '-', *action], stdin=self.configs[self.current] if config is None else config,
                        timeout=timeout)

    def container(self, service='bff'):
        result = self.compose('ps', '--all', '--quiet', service).decode().split()
        require(len(result) == 1 and re.fullmatch('[0-9a-f]{64}', result[0]), 'service-identity')
        return self.inspect_container(result[0])

    def inspect_container(self, container):
        return json.loads(self.run(['container', 'inspect', container]))[0]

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
               'SELECT count(*) FROM "AspNetUsers" WHERE "Email" IN (' + ','.join(expr) + '); ROLLBACK;')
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
        self.baseline = self.topology()
        self.image_ids = {'prior': prior, 'enabled': candidate, 'disabled': candidate}
        self.prior = plan.prior
        before = self.dispatch_status()
        require(before['state'] == 'Running' and before['fault'] is None and before['unresolved'] == 0,
                'dispatch-not-ready')
        self.original_control = self.control.read_bytes()
        original = json.loads(self.original_control)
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
        self.current = phase
        self.compose('up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                     '--wait', '--wait-timeout', '90', 'bff', timeout=105)
        c = self.container()
        require(c['Image'] == self.image_ids[phase] and self.execution_identity(c) and self.env_matches(c, enabled) and
                self.topology() == self.baseline, 'applied-bff-unproven')
        if not enabled:
            if self.control.read_bytes() != self.original_control:
                status = self.dispatch_status()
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
        require(len(containers) <= 1, 'cli-identity')
        return containers[0] if containers else None

    def settle_cli(self):
        identity = self.cli_id()
        if identity is None:
            return
        c = self.inspect_container(identity)
        labels = c['Config']['Labels']
        require(labels.get('com.docker.compose.project') == self.p['project'] and
                labels.get('com.docker.compose.oneoff', '').lower() == 'true' and
                self.execution_identity(c) and
                c['Image'] == self.image_ids['enabled'] and c['Config']['Cmd'] == ['--provision-qa2'] and
                c['HostConfig']['RestartPolicy']['Name'] in ('', 'no'),
                'cli-identity')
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
        try:
            private_write(self.control, paused)
            self.drained('Paused', generation)
            c = self.container()
            self.compose('stop', '-t', '30', 'bff', timeout=45)
            require(not self.inspect_container(c['Id'])['State']['Running'], 'server-still-running')
            private_write(self.control, control)
            cli_config = json.loads(self.configs['enabled'])
            cli_config['services']['bff']['restart'] = 'no'
            self.compose('run', '-d', '--no-deps', '--pull', 'never', '--name', CLI,
                         'bff', '--provision-qa2', config=json.dumps(cli_config).encode())
            identity = self.cli_id()
            require(identity is not None and self.run(['wait', identity], timeout=60).strip() == b'0',
                    'cli-outcome-uncertain')
        finally:
            # Prevent CLI admission before attempting to regain sole server ownership.
            try:
                private_write(self.control, paused)
            finally:
                self.settle_cli()
                self.compose('start', 'bff')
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
    require(sys.platform == 'linux' and os.geteuid() == 0 and len(sys.argv) == 1, 'operator-identity')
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
    operate(runtime, plan, runtime.directory, updater_lock(APP), lambda: dt.datetime.now(dt.timezone.utc))


def interruption():
    raise Refused('operator-interrupted')


if __name__ == '__main__':
    try:
        main()
    except BaseException:
        print('QA2: FAIL; reconcile locally; do not retry emission', file=sys.stderr)
        sys.exit(1)
    print('QA2: PASS; window closed and selective return verified')
