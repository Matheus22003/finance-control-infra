"""Independent witness. Do not install on the operator/BFF host."""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

PROFILE = Path('/etc/finance-control/qa2-witness/profile.json')
URL = 'https://api.brevo.com/v3/smtp/statistics/events'
LIMIT = 100
EVENTS = frozenset('bounces hardBounces softBounces delivered spam requests opened clicks invalid deferred blocked unsubscribed error loadedByProxy'.split())


class Refused(ValueError):
    pass


def need(value):
    if not value:
        raise Refused('evidence-not-proven')


def utc(value):
    result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    need(result.utcoffset() == dt.timedelta(0))
    return result


def scan(fetch, correlation, start, end, order):
    offset, seen = 0, set()
    for _ in range(50):
        query = dict(tags=correlation, startDate=start.date().isoformat(), endDate=end.date().isoformat(),
                     limit=LIMIT, offset=offset, sort=order)
        page = fetch(query)['events']
        need(isinstance(page, list) and len(page) <= LIMIT)
        if not page:
            return seen
        for row in page:
            timestamp = utc(row['date'])
            mid, event = row['messageId'], row['event']
            need(row.get('tag') == correlation and start <= timestamp <= end and event in EVENTS and
                 re.fullmatch(r'[!-~]{1,256}', mid))
            item = (timestamp.isoformat(), mid, event, correlation)
            need(item not in seen)
            seen.add(item)
        offset += len(page)
    raise Refused('pagination-not-exhausted')


def verify(fetch, admission, start, end, now):
    need(now - dt.timedelta(days=89) <= start < end <= now and end - start <= dt.timedelta(days=1))
    tag = 'fcqa2-' + admission.hex
    first = scan(fetch, tag, start, end, 'asc')
    need(first and first == scan(fetch, tag, start, end, 'desc'))
    need(len({row[1] for row in first}) == 1 and any(row[2] == 'delivered' for row in first))
    # Deliberately do not attest from requests alone, or conflicting statuses.
    need(not any(row[2] in {'invalid', 'blocked', 'error', 'bounces', 'hardBounces'} for row in first))
    return dict(source='brevo-events-v3', window=[start.isoformat(), end.isoformat()], events=sorted(first))


def private_read(path, cap):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and not s.st_mode & 0o077 and 0 < s.st_size <= cap)
        return f.read(cap + 1)


def sign(key, statement):
    # The key bytes travel through an inherited private descriptor, not argv.
    fd = os.memfd_create('qa2-witness-key')
    with os.fdopen(fd, 'w+b') as file:
        file.write(key)
        file.flush()
        file.seek(0)
        der = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-sign', f'/proc/self/fd/{fd}'],
                             input=statement, pass_fds=(fd,), stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, check=True, timeout=10).stdout
    need(len(der) >= 8 and der[0] == 48 and der[1] == len(der)-2)
    def scalar(pos):
        need(der[pos] == 2 and 0 < der[pos+1] <= 33)
        end = pos + 2 + der[pos+1]
        return int.from_bytes(der[pos+2:end], 'big').to_bytes(32, 'big'), end
    r, pos = scalar(2)
    s, pos = scalar(pos)
    need(pos == len(der))
    return base64.b64encode(r+s).decode('ascii')


def attest(fetch, key, entry, start, end, now):
    need(entry['Kind'] == 'delivery' and entry['QaTransport'] == 'brevo')
    admission, operation, generation = (uuid.UUID(entry[k]) for k in ('Id', 'Reference', 'Generation'))
    need(all(x.int for x in (admission, operation, generation)))
    evidence = json.dumps(verify(fetch, admission, start, end, now), separators=(',', ':'), sort_keys=True).encode('ascii')
    digest = hashlib.sha256(evidence).hexdigest()
    tag = 'fcqa2-' + admission.hex
    statement = '\n'.join(('FC-QA2-ACCEPTANCE-V1', operation.hex, admission.hex, str(generation),
                           'brevo', tag, 'accepted', digest, '')).encode('ascii')
    return evidence, dict(Operation=str(operation), Admission=str(admission), Generation=str(generation),
                          Transport='brevo', Correlation=tag, Outcome='accepted', EvidenceSha256=digest,
                          Signature=sign(key, statement))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def brevo_fetcher(token):
    need(re.fullmatch(r'[!-~]+', token))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    def fetch(query):
        # Brevo takes one query value containing a JSON array. Only urlencode
        # escapes it; the response still carries a singular, exact tag.
        params = {**query, 'tags': json.dumps([query['tags']], separators=(',', ':'))}
        request = urllib.request.Request(URL + '?' + urllib.parse.urlencode(params),
                                         headers={'api-key': token}, method='GET')
        with opener.open(request, timeout=12) as response:
            need(response.status == 200)
            raw = response.read(262145)
            need(len(raw) <= 262144)
            return json.loads(raw)
    return fetch


def main():
    need(sys.platform == 'linux' and os.geteuid() != 0 and not sys.argv[1:])
    profile = json.loads(private_read(PROFILE, 4096))
    snapshot = json.loads(private_read(profile['snapshot'], 65536))
    need(snapshot['Version'] == 1 and len(snapshot['Entries']) == 1)
    token = private_read(profile['api_key_file'], 4096).decode('ascii').strip()
    key = private_read(profile['signing_key_file'], 4096)
    evidence, proof = attest(brevo_fetcher(token), key, snapshot['Entries'][0], utc(profile['start_utc']), utc(profile['end_utc']),
                             dt.datetime.now(dt.timezone.utc))
    # Witness-local output directory, not a mount in the BFF. Publish proof only after evidence fsync.
    out = Path(profile['output'])
    s = out.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid() and not s.st_mode & 0o077)
    prefix = uuid.UUID(proof['Operation']).hex
    evidence_path = out / (prefix + '.evidence.json')
    try:
        with os.fdopen(os.open(evidence_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
            f.write(evidence)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        need(private_read(evidence_path, 4194304) == evidence)
    with tempfile.NamedTemporaryFile(dir=out) as f:
        f.write(json.dumps(proof).encode('ascii'))
        f.flush()
        os.fsync(f.fileno())
        os.link(f.name, out / (prefix + '.acceptance.json'))
    fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('qa2-brevo-witness: refused', file=sys.stderr)
        sys.exit(1)
    print('qa2-brevo-witness: attestation staged')
