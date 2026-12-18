"""Disposable hosted-runner fixture. No mocked Docker calls or operator actions."""
import base64
import datetime as dt
import email
import email.policy
import fcntl
import hashlib
import html
import http.client
import http.server
import io
import json
import os
import re
import secrets
import shutil
import signal
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def smtp():
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            def send(line):
                self.wfile.write(line + b'\r\n')
            send(b'220 fixture SMTP')
            while line := self.rfile.readline(65536):
                command = line.split()[0].upper()
                if command == b'DATA':
                    send(b'354 End with dot')
                    message = bytearray()
                    while line := self.rfile.readline(65536):
                        if line == b'.\r\n':
                            break
                        message += line[1:] if line.startswith(b'..') else line
                        if len(message) > 262144:
                            return
                    if line != b'.\r\n':
                        return
                    out = Path('/mail/accepted')
                    out.mkdir(exist_ok=True)
                    if Path('/mail/reject').exists():
                        ids = email.message_from_bytes(message, policy=email.policy.default).get_all('Message-ID', [])
                        if len(ids) != 1:
                            return
                        with (Path('/mail') / ('rejected-' + uuid.uuid4().hex)).open('x') as handle:
                            handle.write(str(ids[0]))
                        send(b'554 rejected after DATA')
                        continue
                    if Path('/mail/hold').exists():
                        Path('/mail/entered').touch()
                        time.sleep(90)
                        return
                    if Path('/mail/gated-accept').exists():
                        Path('/mail/entered').touch()
                        deadline = time.monotonic() + 25
                        while not Path('/mail/release-accept').exists():
                            if time.monotonic() >= deadline:
                                return
                            time.sleep(0.05)
                    if Path('/mail/lose-response').exists():
                        ids = email.message_from_bytes(message, policy=email.policy.default).get_all('Message-ID', [])
                        if len(ids) != 1 or not re.fullmatch(r'<fcqa2-[0-9a-f]{32}@finance-control\.invalid>', ids[0]):
                            return
                        event = dict(source='fixture-smtp-queue-v1', outcome='accepted',
                                     queue_id=uuid.uuid4().hex, message_id=str(ids[0]))
                        with (out / event['queue_id']).open('xb') as handle:
                            handle.write(json.dumps(event).encode('ascii'))
                            handle.flush()
                            os.fsync(handle.fileno())
                        fd = os.open(out, os.O_DIRECTORY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                        Path('/mail/entered').touch()
                        time.sleep(90)
                        return
                    with (out / uuid.uuid4().hex).open('xb') as handle:
                        handle.write(message)
                    send(b'250 accepted locally')
                elif command == b'QUIT':
                    send(b'221 bye')
                    return
                else:
                    send(b'250 fixture')
    with socketserver.ThreadingTCPServer(('0.0.0.0', 1025), Handler) as server:
        server.serve_forever()


class GateFailure(Exception):
    pass


def annotation(kind, message):
    print(f'::{kind}::{message}', flush=True)


def require(condition, label):
    if not condition:
        raise GateFailure(label)


def witness_statement(evidence_dir, entries, operation):
    """Fixture witness reads the sealed SMTP queue, never CLI output."""
    events = list(evidence_dir.iterdir())
    require(len(events) == len(entries) == 1 and events[0].is_file(), 'witness-not-unique')
    raw = events[0].read_bytes()
    event, entry = json.loads(raw), entries[0]
    admission = uuid.UUID(entry['Id'])
    correlation = 'fcqa2-' + admission.hex
    require(entry['Kind'] == 'delivery' and entry['QaTransport'] == 'smtp' and
            uuid.UUID(entry['Reference']) == operation and
            event == dict(source='fixture-smtp-queue-v1', outcome='accepted', queue_id=events[0].name,
                          message_id=f'<{correlation}@finance-control.invalid>') and
            re.fullmatch('[0-9a-f]{32}', events[0].name), 'witness-correlation-mismatch')
    return dict(Operation=str(operation), Admission=str(admission), Generation=str(uuid.UUID(entry['Generation'])),
                Transport='smtp', Correlation=correlation, Outcome='accepted', EvidenceSha256=hashlib.sha256(raw).hexdigest())


def signed_statement(key, proof):
    statement = '\n'.join(('FC-QA2-ACCEPTANCE-V1', uuid.UUID(proof['Operation']).hex,
        uuid.UUID(proof['Admission']).hex, proof['Generation'], proof['Transport'], proof['Correlation'],
        proof['Outcome'], proof['EvidenceSha256'], '')).encode('ascii')
    der = run('openssl', 'dgst', '-sha256', '-sign', str(key), data=statement, label='witness-signature')
    require(len(der) >= 8 and der[0] == 0x30 and der[1] == len(der) - 2, 'witness-signature-format')
    def scalar(start):
        require(der[start] == 2 and 0 < der[start+1] <= 33, 'witness-signature-scalar')
        end = start + 2 + der[start+1]
        return int.from_bytes(der[start+2:end], 'big').to_bytes(32, 'big'), end
    r, pos = scalar(2)
    s, end = scalar(pos)
    require(end == len(der), 'witness-signature-size')
    return {**proof, 'Signature': base64.b64encode(r+s).decode('ascii')}


def run(*args, data=None, timeout=100, accepted=(0,), label='fixture-command'):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout, check=False)
    if result.returncode not in accepted:
        if label.startswith(('bff-build-', 'fixture-image-pull', 'loopback-registry-', 'prior-compose-start')):
            raw = (result.stdout + result.stderr).lower()
            categories = (b'nu1301', b'nu1004', b'nu1101', b'manifest unknown', b'no space left',
                          b'certificate signed by unknown authority', b'connection refused',
                          b'forbidden', b'too many requests', b'failed to solve', b'no such host',
                          b'permission denied', b'context deadline exceeded', b'pool overlaps',
                          b'invalid endpoint', b'invalid mount', b'is unhealthy', b'exited',
                          b'no such image', b'port is already allocated', b'not a directory',
                          b'is invalid', b'network is unreachable')
            hits = [entry.decode() for entry in categories if entry in raw]
            raise GateFailure(label + (': ' + ', '.join(hits) if hits else ''))
        raise GateFailure(label)
    return result.stdout


DOCKER = '/usr/bin/docker'
PROJECT = 'qa2exactpair'
NETWORK = PROJECT + '_sealed'
PROFILE = Path('/etc/finance-control/qa2-operator')
APP = Path('/DATA/AppData/finance-control')
CLI = 'finance-control-qa2-cli'
ORIGIN = 'https://localhost:8443'
SITE = '/api/v1/auth/qa-access?ngsw-bypass=true'
UID = 1654


def docker(*args, **kwargs):
    return run(DOCKER, *args, **kwargs)


def compose(config, *args, **kwargs):
    return docker('compose', '--env-file', '/dev/null', '-p', PROJECT, '-f', '-', *args,
                  data=config, **kwargs)


def cert(name, work):
    key, crt = work / (name + '.key'), work / (name + '.crt')
    run('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
        '-subj', '/CN=' + name, '-addext', 'subjectAltName=DNS:' + name,
        '-keyout', str(key), '-out', str(crt), label='fixture-certificate')
    return key, crt


def images(work, bff, prior):
    for image in ('registry:2', 'postgres:17.10', 'python:3.12-slim'):
        docker('pull', image, timeout=300, label='fixture-image-pull-' + image)
    for context, sha, tag in (('bff-exact', bff, 'candidate'), ('bff-prior', prior, 'prior')):
        docker('build', '--label', 'org.opencontainers.image.revision=' + sha,
               '-t', 'qa2-fixture:' + tag, context, timeout=400, label='bff-build-' + tag)
    key, crt = cert('ghcr.io', work)
    trust = Path('/etc/docker/certs.d/ghcr.io')
    trust.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(crt, trust / 'ca.crt')
    hosts = Path('/etc/hosts')
    require(not re.search(rb'(^|\s)ghcr\.io(\s|$)', hosts.read_bytes()), 'local-registry-host-binding')
    with hosts.open('ab') as file:
        file.write(b'\n127.0.0.1 ghcr.io\n')
    require(run('getent', 'ahostsv4', 'ghcr.io').split()[0] == b'127.0.0.1', 'local-registry-resolution')
    docker('run', '-d', '--name', 'qa2-local-registry', '-p', '127.0.0.1:443:5000',
           '-v', str(work) + ':/tls:ro', '-e', 'REGISTRY_HTTP_TLS_CERTIFICATE=/tls/ghcr.io.crt',
           '-e', 'REGISTRY_HTTP_TLS_KEY=/tls/ghcr.io.key', 'registry:2', label='local-registry-start')
    retry(lambda: run('curl', '--fail', '--silent', '--noproxy', '*', '--cacert', str(crt),
                      '--resolve', 'ghcr.io:443:127.0.0.1', 'https://ghcr.io/v2/', label='local-registry-ready'),
          'local-registry-ready')
    result = {}
    for tag in ('prior', 'candidate'):
        repo = 'ghcr.io/matheus22003/finance-control-bff'
        docker('tag', 'qa2-fixture:' + tag, repo + ':' + tag)
        output = docker('push', repo + ':' + tag, timeout=150, label='loopback-registry-load')
        match = re.search(rb'digest: (sha256:[0-9a-f]{64})', output)
        require(match is not None, 'fixture-digest')
        ref = repo + '@' + match[1].decode()
        docker('pull', ref, timeout=150, label='loopback-registry-readback')
        result[tag] = ref
    return result


def retry(action, label, seconds=45, *, process=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise GateFailure(operator_refusal(process.stderr))
        try:
            value = action()
            if value:
                return value
        except (OSError, GateFailure, http.client.HTTPException):
            pass
        time.sleep(0.25)
    raise GateFailure(label)


def request(method, path, *, payload=None, headers=None):
    conn = http.client.HTTPSConnection('localhost', 8443, timeout=12)
    try:
        conn.request(method, path, None if payload is None else json.dumps(payload),
                     dict({'Content-Type': 'application/json', 'Origin': ORIGIN}, **(headers or {})))
        rsp = conn.getresponse()
        return rsp.status, rsp.getheaders(), rsp.read(262145)
    finally:
        conn.close()


def operator_refusal(stream):
    from qa2_runtime import PHASES, REFUSALS
    match = re.fullmatch(rb'QA2: FAIL phase=([a-z-]+) first=([a-z-]+) close_failed=(true|false)\r?\n', stream.read(1024))
    if match:
        phase, reason, closed = (v.decode('ascii') for v in match.groups())
        if phase in PHASES and reason in REFUSALS | {'unclassified', 'closure-unproven'}:
            return f'operator phase={phase} first={reason} close_failed={closed}'
    return 'operator-exited-without-safe-diagnostic'


def wait_operator(proc, path, label, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise GateFailure(operator_refusal(proc.stderr))
        if path.exists():
            return
        time.sleep(0.25)
    raise GateFailure(label)


def proxy(certkey, crt):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def relay(self):
            conn = http.client.HTTPConnection('172.29.240.10', 8080, timeout=10)
            try:
                incoming = {k: v for k, v in self.headers.items() if k.lower() != 'connection'}
                incoming.update({'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '192.0.2.20'})
                body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                conn.request(self.command, self.path, body, incoming)
                reply = conn.getresponse()
                body = reply.read(262145)
                self.send_response(reply.status)
                for key, value in reply.getheaders():
                    if key.lower() not in ('connection', 'transfer-encoding', 'content-length'):
                        self.send_header(key, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError, http.client.HTTPException):
                self.send_error(502)
            finally:
                conn.close()
        do_GET = do_POST = relay
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 8443), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, certkey)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def session(password):
    base = '/api/v1'
    status, headers, body = request('POST', base + '/auth/login',
                                    payload={'email': 'baseline@fixture.test', 'password': password})
    require(status == 200, 'baseline-login')
    cookie = next((v.split(';')[0] for k, v in headers if k.lower() == 'set-cookie'), None)
    token = json.loads(body).get('accessToken')
    require(cookie and token and request('GET', base + '/users/me',
            headers={'Authorization': 'Bearer ' + token})[0] == 200, 'baseline-authenticated-profile')
    status, headers, body = request('POST', base + '/auth/refresh', headers={'Cookie': cookie})
    require(status == 200 and json.loads(body).get('accessToken'), 'baseline-refresh')
    rotated = next((v.split(';')[0] for k, v in headers if k.lower() == 'set-cookie'), None)
    require(rotated and rotated != cookie, 'baseline-refresh-rotation')
    token = json.loads(body)['accessToken']
    require(request('POST', base + '/auth/logout', headers={
        'Cookie': rotated, 'Authorization': 'Bearer ' + token})[0] == 204, 'baseline-logout')
    require(request('POST', base + '/auth/refresh', headers={'Cookie': rotated})[0] == 401,
            'baseline-logout-revocation')


def operator(*args, expected=None):
    result = subprocess.run(['/usr/bin/python3', '-E', '-s', str(PROFILE / 'qa2_runtime.py'), *args],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=140, check=False)
    category = operator_refusal(io.BytesIO(result.stderr))
    if expected is None:
        require(result.returncode == 0, category)
    else:
        require(result.returncode == 1 and category == expected, category)


def integrated(bff, prior, scenario):
    require(sys.platform == 'linux' and os.geteuid() == 0 and not PROFILE.exists() and not APP.exists(),
            'disposable-runner-only')
    work = Path(tempfile.mkdtemp(prefix='qa2-docker-'))
    witness_key = work / 'fixture-witness.pem'
    run('openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256',
        '-out', str(witness_key), label='fixture-witness-key')
    witness_key.chmod(0o600)
    public_key = base64.b64encode(run('openssl', 'pkey', '-in', str(witness_key), '-pubout',
                                     '-outform', 'DER', label='fixture-witness-public-key')).decode('ascii')
    print('START local images and provenance', flush=True)
    refs = images(work, bff, prior)
    key, crt = cert('localhost', work)
    shutil.copyfile(crt, '/usr/local/share/ca-certificates/qa2-fixture.crt')
    run('update-ca-certificates', label='fixture-tls-trust')
    server = proxy(key, crt)
    for path in (PROFILE, APP / '.auto-update'):
        path.mkdir(parents=True, mode=0o700)
    lock = APP / '.auto-update/update.lock'
    lock.touch(mode=0o600)
    for path in ('approval', 'control', 'journal', 'mail'):
        (work / path).mkdir(mode=0o700)
    for path in ('approval', 'journal'):
        os.chown(work / path, UID, UID)
    (work / 'control').chmod(0o750)
    os.chown(work / 'control', 0, UID)
    control = work / 'control/control.json'
    control.write_text(json.dumps({'state': 'Running', 'generation': str(uuid.uuid4())}))
    baseline_control = control.read_bytes()
    pg_password, account_password = secrets.token_hex(16), 'Qz1!' + secrets.token_hex(16)
    pg = {'image': 'postgres:17.10', 'environment': {'POSTGRES_DB': 'fc_bff', 'POSTGRES_PASSWORD': pg_password},
          'healthcheck': {'test': ['CMD', 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres', '-d', 'fc_bff'],
                          'interval': '1s', 'retries': 20}}
    stub = {'image': 'python:3.12-slim', 'command': ['python', '-c', 'import time; time.sleep(3600)']}
    mail = {'image': 'python:3.12-slim', 'command': ['python', '/fixture.py', 'smtp'],
            'volumes': [f'{Path(__file__).resolve()}:/fixture.py:ro', f'{work / "mail"}:/mail']}
    env = {'ASPNETCORE_ENVIRONMENT': 'Production', 'Jwt__Key': secrets.token_hex(32),
           'Cors__AllowedOrigin': ORIGIN, 'Email__FrontendBaseUrl': ORIGIN,
           'ConnectionStrings__BffDatabase': 'Host=postgres;Database=fc_bff;Username=postgres;Password=' + pg_password,
           'DemoUser__Email': 'baseline@fixture.test', 'DemoUser__Password': account_password,
           'Email__Provider': 'Smtp', 'Email__Host': 'mail', 'Email__Port': '1025', 'Email__Security': 'None',
           'EmailDispatch__ControlPath': '/run/finance-control-email/control.json',
           'EmailDispatch__JournalPath': '/var/lib/finance-control-email',
           'FinanceService__BaseUrl': 'http://finance-service:8080', 'DebtService__BaseUrl': 'http://debt-service:8080',
           'ReverseProxy__KnownProxies__0': '172.29.240.1'}
    def bind(src, dest, ro=False):
        return dict(type='bind', source=str(work / src), target=dest, **({'read_only': True} if ro else {}))
    configs = {}
    target, operation = 'qa2@example.com', uuid.uuid4()
    for mode in ('prior', 'enabled', 'disabled'):
        bff_service = {'image': refs['prior' if mode == 'prior' else 'candidate'], 'user': str(UID),
                       'networks': {'sealed': {'ipv4_address': '172.29.240.10'}},
                       'healthcheck': {'test': ['CMD', '/bin/bash', '-c', 'exec 3<>/dev/tcp/127.0.0.1/8080'], 'interval': '1s'},
                       'volumes': [bind('control', '/run/finance-control-email', True), bind('journal', '/var/lib/finance-control-email')],
                       'environment': {**env, 'QaProvisioning__Enabled': str(mode == 'enabled').lower()}}
        if mode == 'prior' and scenario == 'candidate-session':
            bff_service['image'] = refs['candidate']
        if mode != 'prior':
            bff_service['volumes'].append(bind('approval', '/var/lib/finance-control-qa2'))
        if mode == 'enabled':
            bff_service['environment'].update(QaProvisioning__TargetEmail=target,
                QaProvisioning__PublicBaseUrl=ORIGIN, QaProvisioning__AuthorizationDirectory='/var/lib/finance-control-qa2',
                QaProvisioning__AcceptancePublicKey=public_key)
        config = {'services': {'bff': bff_service, **{n: {**svc, 'networks': ['sealed']} for n, svc in (
                    ('postgres', pg), ('edge', stub), ('finance-service', stub), ('debt-service', stub), ('mail', mail))}},
                  'networks': {'sealed': {'internal': True, 'ipam': {'config': [{'subnet': '172.29.240.0/24'}]}}}}
        configs[mode] = json.dumps(config).encode()
        (PROFILE / (mode + '.json')).write_bytes(configs[mode])
    def ids(*services):
        return compose(configs['prior'], 'ps', '--all', '--quiet', *services).split()
    def digest(mode):
        return hashlib.sha256(configs[mode]).hexdigest()
    def sql(query):
        return docker('exec', '-i', '-u', 'postgres', ids('postgres')[0].decode(), 'psql', '-XqAt',
                      '-v', 'ON_ERROR_STOP=1', '-d', 'fc_bff', data=query.encode(), label='postgres-fixture-query').strip()
    def call(*args):
        return subprocess.Popen(['/usr/bin/python3', '-E', '-s', str(PROFILE / 'qa2_runtime.py'), *args],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    def finish(proc, label):
        if proc.wait(timeout=140) != 0:
            raise GateFailure(operator_refusal(proc.stderr))
    proc = None
    try:
        print('START PostgreSQL and prior BFF', flush=True)
        compose(configs['prior'], 'up', '-d', '--wait', '--wait-timeout', '60', 'postgres',
                timeout=75, label='postgres-tcp-readiness')
        try:
            compose(configs['prior'], 'up', '-d', '--wait', '--wait-timeout', '100', timeout=120, label='prior-compose-start')
        except GateFailure:
            for name in ('postgres', 'bff', 'mail'):
                found = ids(name)
                if len(found) == 1:
                    status = docker('inspect', '--format', '{{.State.Status}} {{.State.ExitCode}}', found[0].decode())
                    if re.fullmatch(rb'[a-z]+ [0-9]+', status.strip()):
                        annotation('notice', 'fixture ' + name + ': ' + status.decode().strip())
                    if name == 'bff':
                        raw = subprocess.run([DOCKER, 'logs', found[0].decode()], stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, timeout=10, check=False).stdout.lower()
                        for category in (b'optionsvalidationexception', b'invalidoperationexception',
                                         b'unhandled exception', b'failed to create coreclr',
                                         b'migration', b'password', b'permission denied', b'connection refused',
                                         b'could not load file or assembly', b'icu', b'hostpolicy', b'segmentation fault'):
                            if category in raw:
                                annotation('notice', 'BFF startup category: ' + category.decode())
            raise
        retry(lambda: request('GET', '/health')[0] == 200, 'prior-bff-health')
        retry(lambda: (work / 'journal/dispatch-journal.json').exists() or bool(docker('exec', ids('bff')[0].decode(),
            '/bin/bash', '-c', 'exec 3<>/dev/tcp/127.0.0.1/8080; printf "GET /internal/operations/email-dispatch HTTP/1.0\\r\\n\\r\\n" >&3; cat <&3',
            label='prior-dispatch-initialize')), 'prior-dispatch-initialize')
        journal = work / 'journal/dispatch-journal.json'
        require(journal.is_file(), 'prior-journal-present')
        initial_inode = journal.stat().st_ino
        deps = ids('edge', 'postgres', 'finance-service', 'debt-service', 'mail')
        sql('CREATE TABLE qa2_fixture_sentinel (id integer PRIMARY KEY); INSERT INTO qa2_fixture_sentinel VALUES (42);')
        session(account_password)
        print('PASS prior login, refresh, logout', flush=True)
        if scenario == 'candidate-session':
            compose(configs['prior'], 'restart', 'bff', label='candidate-session-restart')
            retry(lambda: request('GET', '/health')[0] == 200, 'candidate-restart-health')
            session(account_password)
            annotation('notice', 'PASS candidate standalone Production session after restart; no operator exercised')
            return
        state = dict(project=PROJECT, uid=UID, authorization=str(work / 'approval'),
                     authorization_mount='/var/lib/finance-control-qa2', control=str(work / 'control'), journal=str(work / 'journal'),
                     prior=dict(revision=prior, image=refs['prior'], config_sha256=digest('prior')),
                     candidate=dict(revision=bff, image=refs['candidate'], config_sha256=digest('enabled')),
                     disabled_sha256=digest('disabled'), operation=str(operation), target=target, origin=ORIGIN,
                     expires=(dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=8)).isoformat(),
                     seed_addresses=['baseline@fixture.test'])
        (PROFILE / 'profile.json').write_text(json.dumps(state))
        for name in ('profile', 'prior', 'enabled', 'disabled'):
            (PROFILE / (name + '.json')).chmod(0o600)
        for name in ('qa2_runtime.py', 'qa2_operator.py'):
            shutil.copyfile(Path(__file__).with_name(name), PROFILE / name)
            (PROFILE / name).chmod(0o644)
        with lock.open('rb') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            operator(expected='operator phase=preflight first=updater-busy close_failed=false')
            require(not (PROFILE / 'recovery.json').exists(), 'lock-rejection-has-side-effects')
        print('PASS concurrent lock refuses without side effects', flush=True)
        if scenario == 'abrupt':
            (work / 'mail/hold').touch()
        elif scenario == 'abrupt-accepted':
            (work / 'mail/gated-accept').touch()
        elif scenario == 'acceptance-lost':
            (work / 'mail/lose-response').touch()
        elif scenario == 'definitive-rejection':
            (work / 'mail/reject').touch()
        (work / 'mail/accepted').mkdir(mode=0o700)
        print('START real operator preflight and correlated GET', flush=True)
        proc = call()
        approval = work / 'approval'
        marker = lambda ext: approval / (operation.hex + '.' + ext)
        wait_operator(proc, marker('infra-attempt'), 'operator-open-timeout', 100)
        print('PASS operator correlated GET authorized emission', flush=True)
        if scenario == 'normal':
            wait_operator(proc, marker('ready'), 'single-submission-timeout', 90)
            files = list((work / 'mail/accepted').iterdir())
            require(len(files) == 1, 'single-local-submission')
            msg = email.message_from_bytes(files[0].read_bytes(), policy=email.policy.default)
            invite = re.search(r'href="([^"]+)"', msg.get_body(preferencelist=('html',)).get_content())
            require(invite is not None, 'original-invite-missing')
            url = urlsplit(html.unescape(invite[1]))
            require((url.scheme, url.netloc, url.path + '?' + url.query) == ('https', 'localhost:8443', SITE), 'original-invite-shape')
            frag = parse_qs(url.fragment)
            correlation = str(uuid.uuid4())
            landing_evidence = set()
            def landing():
                status, headers, _ = request('GET', SITE, headers={'X-Correlation-ID': correlation})
                h = {k.lower(): v for k, v in headers}
                evidence = (status, h.get('x-correlation-id') == correlation, h.get('x-qa-worker-bypass') == 'true')
                if evidence not in landing_evidence:
                    landing_evidence.add(evidence)
                    annotation('notice', f'post-transfer GET: status={status} correlated={evidence[1]} bypass={evidence[2]}')
                return status == 200 and h.get('x-correlation-id') == correlation and h.get('x-qa-worker-bypass') == 'true'
            retry(landing, 'post-transfer-landing', process=proc)
            require(marker('spent').is_file() and journal.stat().st_ino == initial_inode, 'journal-identity-with-submission')
            session(account_password)
            require(request('POST', '/api/v1/auth/qa-access/claim', payload={k: frag[k][0] for k in ('userId', 'token')})[0] == 200,
                    'single-original-claim')
            finish(proc, 'normal-operator-close')
            require(len(list((work / 'mail/accepted').iterdir())) == 1 and marker('ready').is_file(), 'normal-submission-preserved')
            require(sql('SELECT count(*) FROM "users" WHERE "EmailConfirmed" AND "Email"=\'qa2@example.com\';') == b'1', 'normal-consumed-in-postgresql')
            print('PASS exclusive journal handoff, single submission, claim and closure', flush=True)
        elif scenario == 'definitive-rejection':
            require(proc.wait(timeout=140) == 1 and operator_refusal(proc.stderr) ==
                    'operator phase=emit first=cli-outcome-uncertain close_failed=false', 'rejection-false-success')
            receipt_path = journal.parent / ('qa2-' + operation.hex + '.rejection.json')
            receipt = json.loads(receipt_path.read_bytes())
            rejected = list((work / 'mail').glob('rejected-*'))
            require(len(rejected) == 1 and not list((work / 'mail/accepted').iterdir()) and
                    receipt['Outcome'] == 'rejected' and receipt['Transport'] == 'smtp' and
                    receipt['Status'] == 554 and receipt['Phase'] == 'MessageNotAccepted' and
                    uuid.UUID(receipt['Operation']) == operation and
                    receipt['Correlation'] == 'fcqa2-' + uuid.UUID(receipt['Admission']).hex and
                    rejected[0].read_text() == f"<{receipt['Correlation']}@finance-control.invalid>" and
                    marker('revoked').is_file() and not marker('ready').exists(), 'rejection-receipt-or-replay')
            saved = receipt_path.read_bytes(), ids('bff')
            operator('--reconcile')
            require(saved == (receipt_path.read_bytes(), ids('bff')), 'rejection-repeat-changed-state')
            annotation('notice', 'PASS one definitive SMTP rejection after DATA, revoked, receipt preserved, no false success')
        else:
            wait_operator(proc, work / 'mail/entered', 'cli-pending-timeout', 90)
            line = docker('ps', '--filter', 'name=^/' + CLI + '$', '--format', '{{.ID}}')
            require(line.strip() and marker('spent').is_file(), 'residual-cli-not-observed')
            server_ids = compose(configs['enabled'], 'ps', '--all', '--quiet', '--no-trunc', 'bff').split()
            server_ids = [cid for cid in server_ids if docker('inspect', '--format',
                '{{index .Config.Labels "com.docker.compose.oneoff"}}', cid.decode()).strip().lower() == b'false']
            require(len(server_ids) == 1 and docker('inspect', '--format', '{{.State.Running}}', server_ids[0].decode()).strip() == b'false' and
                    journal.stat().st_ino == initial_inode, 'cli-exclusive-journal-not-observed')
            uncertain_journal = journal.read_bytes()
            require(bool(json.loads(uncertain_journal)['Entries']), 'durable-admission-missing')
            if scenario == 'abrupt-accepted':
                # Stop only the orchestrator, not the CLI. Let the real sender
                # finish and persist acceptance before killing the orchestrator.
                proc.send_signal(signal.SIGSTOP)
                retry(lambda: re.search(r'^State:\s+T\b', Path(f'/proc/{proc.pid}/status').read_text(),
                                        re.MULTILINE), 'operator-stop-unproven', seconds=5)
                (work / 'mail/release-accept').touch()
                wait_operator(proc, marker('ready'), 'known-smtp-acceptance', 25)
                cli = docker('ps', '-a', '--filter', 'name=^/' + CLI + '$', '--format', '{{.ID}}').strip()
                require(cli, 'known-outcome-cli-residue-missing')
                retry(lambda: docker('inspect', '--format', '{{.State.Status}} {{.State.ExitCode}}',
                                     cli.decode()).strip() == b'exited 0', 'known-outcome-cli-not-settled', seconds=20)
                require(len(list((work / 'mail/accepted').iterdir())) == 1 and
                        not json.loads(journal.read_bytes())['Entries'], 'known-outcome-not-durable')
                known_journal = journal.read_bytes()
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=10)
            require(proc.returncode == -signal.SIGKILL and (PROFILE / 'recovery.json').is_file(), 'abrupt-loss-not-observed')
            if scenario in ('abrupt', 'acceptance-lost'):
                uncertain = 'operator phase=recover first=dispatch-delivery-uncertain close_failed=true'
                operator('--recover', expected=uncertain)
                operator('--recover', expected=uncertain)
                operator(expected='operator phase=preflight first=recovery-required close_failed=false')
            else:
                operator('--recover')
                operator('--recover')
            require(not docker('ps', '-a', '--filter', 'name=^/' + CLI + '$', '--format', '{{.ID}}').strip(), 'residual-cli-remains')
            if scenario == 'abrupt':
                require(not list((work / 'mail/accepted').iterdir()) and not marker('ready').exists() and
                        journal.read_bytes() == uncertain_journal, 'uncertain-delivery-evidence-changed')
            elif scenario == 'acceptance-lost':
                require(marker('revoked').is_file() and not marker('ready').exists() and
                        journal.read_bytes() == uncertain_journal, 'lost-reply-not-contained')
                session(account_password)
                operator('--reconcile', expected='operator phase=reconcile first=acceptance-proof-unavailable close_failed=true')
                statement = witness_statement(work / 'mail/accepted', json.loads(uncertain_journal)['Entries'], operation)
                proof_path = marker('acceptance.json')
                receipt = journal.parent / ('qa2-' + operation.hex + '.receipt.json')
                def stage(statement):
                    temp = proof_path.with_suffix('.tmp')
                    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
                    with os.fdopen(fd, 'w') as handle:
                        os.fchown(handle.fileno(), 0, UID)
                        json.dump(signed_statement(witness_key, statement), handle)
                        handle.flush()
                        os.fsync(handle.fileno())
                    temp.rename(proof_path)
                other = uuid.uuid4()
                stage({**statement, 'Admission': str(other), 'Correlation': 'fcqa2-' + other.hex})
                operator('--reconcile', expected='operator phase=reconcile first=acceptance-proof-refused close_failed=true')
                require(not receipt.exists() and journal.read_bytes() == uncertain_journal, 'rejected-proof-mutated-journal')
                stage(statement)
                operator('--reconcile')
                before_repeat = (receipt.read_bytes(), journal.read_bytes(), ids('bff'))
                require(json.loads(before_repeat[0]) == json.loads(proof_path.read_bytes()), 'reconciliation-receipt-binding')
                operator('--reconcile')
                require(before_repeat[0] == receipt.read_bytes(), 'reconciliation-receipt-changed')
                require(before_repeat[2] == ids('bff'), 'reconciliation-repeat-restarted-bff')
                require(not json.loads(before_repeat[1])['Entries'] and not json.loads(journal.read_bytes())['Entries'],
                        'reconciliation-pending-entry-remains')
                require(len(list((work / 'mail/accepted').iterdir())) == 1 and not marker('ready').exists(),
                        'reconciliation-reissued')
                annotation('notice', 'PASS one independent SMTP acceptance, lost reply, absent and foreign proof refused, signed reconciliation and no replay')
            else:
                require(len(list((work / 'mail/accepted').iterdir())) == 1 and marker('ready').is_file() and
                        journal.read_bytes() == known_journal, 'known-outcome-replayed-or-changed')
            require(sql('SELECT count(*) FROM "users" WHERE NOT "EmailConfirmed" AND "Email"=\'qa2@example.com\';') == b'1', 'abrupt-data-preserved')
            if scenario == 'abrupt':
                print('PASS SIGKILL with residual CLI, two containment attempts, no acceptance observed or reissue', flush=True)
        require(journal.stat().st_ino == initial_inode and control.read_bytes() == baseline_control and
                ids('edge', 'postgres', 'finance-service', 'debt-service', 'mail') == deps and
                marker('spent').is_file() and marker('revoked').is_file() and not (approval / 'approval.json').exists() and
                (PROFILE / 'recovery.json').exists() == (scenario == 'abrupt') and
                sql('SELECT id FROM qa2_fixture_sentinel;') == b'42', 'selective-return-invariants')
        live = docker('inspect', '--format', '{{.Config.Image}}', ids('bff')[0].decode()).decode().strip()
        require(live == refs['prior'] and request('GET', SITE)[0] in (401, 404) and request('GET', '/health')[0] == 200,
                'prior-image-and-closed-gate')
        session(account_password)
        print('PASS selective return, preserved state, login, refresh and logout', flush=True)
        if scenario == 'abrupt':
            from qa2_runtime import loopback
            status = loopback(int(docker('inspect', '--format', '{{.State.Pid}}', ids('bff')[0].decode())))
            require(status['state'] == 'Pausing' and status['fault'] is None and
                    status['inFlight'] == 0 and status['unresolved'] > 0, 'dispatch-not-fail-closed')
            annotation('notice', 'PASS containment; delivery remains uncertain and dispatch blocked')
        elif scenario in ('abrupt-accepted', 'acceptance-lost', 'definitive-rejection'):
            from qa2_runtime import loopback
            status = loopback(int(docker('inspect', '--format', '{{.State.Pid}}', ids('bff')[0].decode())))
            require(status['state'] == 'Running' and status['fault'] is None and
                    status['inFlight'] == status['unresolved'] == 0, 'known-dispatch-not-normalized')
            annotation('notice', 'PASS dispatch Running without pending work, selective return and authenticated session')
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        server.shutdown()
        # The hosted VM is ephemeral. Do not mask an operator failure by repairing its state.


if __name__ == '__main__':
    if sys.argv[1:] == ['smtp']:
        smtp()
    else:
        try:
            integrated(*sys.argv[1:])
        except GateFailure as error:
            annotation('error', 'FAIL ' + str(error))
            sys.exit(1)
        except Exception as error:
            annotation('error', 'FAIL fixture exception: ' + type(error).__name__)
            sys.exit(1)
