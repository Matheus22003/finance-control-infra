"""QA2 host-side state machine for BFF PR #38. Runtime adapter is injected.

All caller actions must use the same exclusive lock as auto-update, held
through the entire window. Run `operate` once per approved operation. The
adapter contract deliberately has no hooks for arbitrary Compose commands.
"""
import datetime as dt
import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

BFF_REVISION = '63a299280fd0716d97b41455cd28e7ac065af071'


class Refused(RuntimeError):
    pass


class OperationFailure(Refused):
    def __init__(self, phase, first, close_failed=False):
        super().__init__(str(first) if isinstance(first, Refused) else 'operation-failed')
        self.phase, self.first, self.close_failed = phase, first, close_failed


class ClosureFailure(Refused):
    def __init__(self, failures):
        super().__init__('close-failed:' + ','.join(step for step, _ in failures))
        self.first = failures[0][1]


def require(condition, reason):
    if not condition:
        raise Refused(reason)


@contextmanager
def updater_lock(app_directory):
    """Use the existing Linux updater lock inode; never create or replace it."""
    import fcntl
    import stat
    path = Path(app_directory) / '.auto-update' / 'update.lock'
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'updater-lock-invalid')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('updater-busy') from None
        yield
    finally:
        os.close(fd)


def landing_proof(status, headers, state):
    """Classify a response from a pinned upstream, with no redirects followed.

    Disabled routing also requires independent proof of process configuration;
    the fallback response alone cannot demonstrate it.
    """
    bypass = headers.get('X-QA-Worker-Bypass')
    private = (headers.get('Cache-Control') == 'no-store' and
               headers.get('Referrer-Policy') == 'no-referrer')
    if state == 'closed':
        return status == 404 and private and bypass is None
    return (state == 'open' and status == 200 and private and bypass == 'true' and
            headers.get('Content-Type', '').startswith('text/html') and
            headers.get('Content-Security-Policy', '').startswith("default-src 'none'; script-src 'sha256-"))


@dataclass(frozen=True)
class Release:
    revision: str
    image: str
    config_sha256: str

    def valid(self):
        return (re.fullmatch(r'[0-9a-f]{40}', self.revision) and
                re.fullmatch(r'ghcr\.io/matheus22003/finance-control-bff@sha256:[0-9a-f]{64}', self.image) and
                re.fullmatch(r'[0-9a-f]{64}', self.config_sha256))


@dataclass(frozen=True)
class Plan:
    prior: Release
    candidate: Release
    operation: uuid.UUID
    target: str
    origin: str
    expires: dt.datetime


def preflight(runtime, plan, now):
    """Read only; adapter must not obtain evidence by running BFF startup."""
    require(plan.prior.valid() and plan.candidate.valid() and
            plan.candidate.revision == BFF_REVISION and
            plan.prior.image != plan.candidate.image, 'release-unbound')
    parsed = urlsplit(plan.origin)
    require(parsed.scheme == 'https' and parsed.hostname and
            not parsed.username and not parsed.password and not parsed.path and
            not parsed.query and not parsed.fragment and
            plan.origin == f'https://{parsed.netloc}', 'origin-invalid')
    require(re.fullmatch(r'[^@\s]+@[^@\s]+', plan.target) and
            plan.target == plan.target.lower() and plan.operation.int != 0 and
            now.utcoffset() == dt.timedelta(0) and plan.expires.utcoffset() == dt.timedelta(0) and
            now < plan.expires <= now + dt.timedelta(minutes=15), 'intent-invalid')
    facts = runtime.inspect(plan)
    require(facts['environment'] == 'Production' and facts['active'] == plan.prior and
            facts['images'] == (plan.prior, plan.candidate) and
            facts['dedicated_binding'] == (plan.target, plan.origin) and
            facts['candidate_schema_clean'] is True and facts['candidate_seeds_present'] is True and
            facts['closed'] is True and bool(facts['topology']), 'runtime-not-qualified')
    return facts['topology']


def sync_dir(path):
    # The target is Linux. Windows only exercises the synthetic adapter.
    if os.name == 'posix':
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def marker(path):
    try:
        with path.open('xb') as handle:
            handle.write(b'\x01')
            handle.flush()
            os.fsync(handle.fileno())
        sync_dir(path.parent)
    except FileExistsError:
        raise Refused('operation-already-used') from None


def publish_approval(directory, plan, owner=None):
    data = dict(OperationId=str(plan.operation), ExpiresAt=plan.expires.isoformat(),
                TargetEmail=plan.target, Origin=plan.origin)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        part = Path(handle.name)
        try:
            handle.write(json.dumps(data).encode('utf-8'))
            if owner is not None:
                os.fchown(handle.fileno(), owner, -1)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            # Publish without replacing any existing approval.
            os.link(part, directory / 'approval.json')
        finally:
            part.unlink(missing_ok=True)
    sync_dir(directory)


def operate(runtime, plan, directory, lock, now):
    """Run one window. Runtime emits only by the fixed BFF CLI action.

    `lock` is a nonblocking context manager spanning the operation. `observe`
    proves open or closed at the upstream, and must not follow redirects or
    accept an edge 401. `await_outcome` waits for consumption, explicit cancel
    or expiry; it never invokes emission and must honor the deadline.
    """
    directory = Path(directory)
    prefix = plan.operation.hex
    approval = directory / 'approval.json'
    with lock:
        if hasattr(runtime, 'ensure_idle'):
            runtime.ensure_idle()
        topology = preflight(runtime, plan, now())
        require(not approval.exists() and not any(directory.glob(prefix + '.*')),
                'operation-already-used')
        if hasattr(runtime, 'begin_recovery_record'):
            runtime.begin_recovery_record(plan)
        marker(directory / (prefix + '.infra-intent'))
        phase = 'enable'
        first = None
        try:
            runtime.apply_bff(plan.candidate, True)
            require(runtime.topology() == topology, 'topology-diverged')
            require(runtime.observe('closed'), 'flag-alone-not-closed')
            phase = 'approval'
            publish_approval(directory, plan, getattr(runtime, 'approval_uid', None))
            phase = 'probe'
            require(runtime.observe('open'), 'upstream-open-unproven')
            require(now() < plan.expires, 'intent-expired')
            phase = 'emit'
            marker(directory / (prefix + '.infra-attempt'))
            runtime.emit_once()  # adapter uses only --provision-qa2
            require((directory / (prefix + '.spent')).is_file() and
                    (directory / (prefix + '.ready')).is_file(), 'submission-unproven')
            phase = 'await'
            runtime.await_outcome(plan.expires)
        except BaseException as error:
            first = error
        try:
            close(runtime, plan, directory, topology)
            if hasattr(runtime, 'finish_recovery_record'):
                runtime.finish_recovery_record()
        except BaseException as error:
            if first is not None:
                raise OperationFailure(phase, first, True) from None
            raise OperationFailure('close', error, True) from None
        if first is not None:
            raise OperationFailure(phase, first) from None


def close(runtime, plan, directory, topology, *, recovering=False):
    """Close one known operation; caller holds shared updater lock."""
    failures = []

    def check(step, action):
        try:
            action()
        except BaseException as error:
            failures.append((step, error))

    revocation = directory / (plan.operation.hex + '.revoked')
    def revoke():
        if not revocation.exists():
            try:
                marker(revocation)
            except Refused:
                require(revocation.is_file(), 'revocation-unproven')
        require(revocation.is_file() and not revocation.is_symlink() and
                revocation.stat().st_size == 1, 'revocation-unproven')

    approval = directory / 'approval.json'
    def withdraw():
        require(not approval.is_symlink(), 'approval-owner-mismatch')
        if approval.exists():
            with approval.open('rb') as handle:
                source = handle.read(4097)
            require(len(source) <= 4096 and json.loads(source)['OperationId'] ==
                    str(plan.operation), 'approval-owner-mismatch')
            approval.unlink()
            sync_dir(directory)

    check('revocation', revoke)
    check('approval', withdraw)
    if not recovering:
        check('upstream', lambda: require(runtime.observe('closed'), 'upstream-close-unproven'))
    check('disable', lambda: runtime.apply_bff(plan.candidate, False))
    check('disabled-proof', lambda: require(runtime.normal_health() and runtime.observe('disabled'),
                                             'disabled-unproven'))
    check('return', lambda: runtime.apply_bff(plan.prior, False))
    check('return-proof', lambda: require(runtime.topology() == topology and runtime.normal_health(),
                                           'return-unproven'))
    if failures:
        raise ClosureFailure(failures) from None
