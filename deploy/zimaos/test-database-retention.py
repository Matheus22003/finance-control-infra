"""Regression audit of the installed retention source; fake paths/removals only."""
import ast
import datetime as dt
import hashlib
import json
from pathlib import Path
import types

HERE = Path(__file__).resolve().parent
EXPECTED = '2ee33ecd482e60f7868e584212bdff4736edb662944dafa112853010ec37f510'
data = (HERE / 'database-backup.py').read_bytes()
actual = hashlib.sha256(data).hexdigest()
if actual != EXPECTED:
    raise RuntimeError('Reviewed source hash changed; review it before testing')

tree = ast.parse(data.decode('utf-8-sig'))
main = next(node for node in tree.body if isinstance(node, ast.Try))
start = next(node.lineno for node in main.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == 'sets' for target in node.targets))
retention = [node for node in main.body if node.lineno >= start]
selected = ast.Module(body=[ast.Try(body=retention, handlers=main.handlers,
                                  orelse=[], finalbody=[]), tree.body[-1]], type_ignores=[])
ast.fix_missing_locations(selected)
program = compile(selected, '<reviewed-retention-only>', 'exec')

class Marker:
    def __init__(self, exists=True, file=True):
        self.present = exists
        self.file = file
    def exists(self): return self.present
    def is_file(self): return self.present and self.file

class Directory:
    def __init__(self, name, verified=True, symlink=False, outside=False,
                 change_to_symlink=False, marker_file=True):
        self.name = name
        self.verified = verified
        self.symlink = symlink
        self.outside = outside
        self.change_to_symlink = change_to_symlink
        self.marker_file = marker_file
        self.symlink_reads = 0
    def is_dir(self): return True
    def is_symlink(self):
        self.symlink_reads += 1
        return self.symlink or (self.change_to_symlink and self.symlink_reads > 1)
    def __truediv__(self, name):
        if name != 'VERIFIED': raise AssertionError('Unexpected marker access')
        return Marker(self.verified, self.marker_file)
    def resolve(self):
        return types.SimpleNamespace(parent='outside' if self.outside else 'qa-memory')
    def __lt__(self, other): return self.name < other.name

class Backups:
    def __init__(self, directories): self.directories = directories
    def iterdir(self): return iter(self.directories)
    def resolve(self): return 'qa-memory'

start_time = dt.datetime(2026, 8, 17, tzinfo=dt.timezone.utc)
instants = [start_time + dt.timedelta(hours=6 * i) for i in range(480)]
names = [instant.strftime('%Y%m%dT%H%M%SZ') for instant in instants]

# Independent policy oracle: newest eight plus the most recent snapshot in
# each of the newest seven represented days, four ISO weeks and three months.
oracle = set(names[-8:])
for key_fn, count in [(lambda t: t.date(), 7),
                      (lambda t: t.isocalendar()[:2], 4),
                      (lambda t: (t.year, t.month), 3)]:
    keys = sorted({key_fn(instant) for instant in instants})[-count:]
    for key in keys:
        chosen = max(instant for instant in instants if key_fn(instant) == key)
        oracle.add(chosen.strftime('%Y%m%dT%H%M%SZ'))
expected_removed = sorted(set(names) - oracle)

def directories(options=None):
    options = options or {}
    return [Directory(name, **options.get(name, {})) for name in names]

cases = [
    {'name': 'four current sets retained', 'dirs': [Directory(name) for name in names[-4:]],
     'exit': 0, 'removed': 0, 'sets': 4},
    {'name': '480 snapshots honor all retention tiers', 'dirs': directories(),
     'exit': 0, 'removed': len(expected_removed), 'sets': 480, 'expected_names': expected_removed},
    {'name': 'invalid verified directory fails closed', 'dirs': [Directory('invalid-name')],
     'exit': 1, 'removed': 0},
    {'name': 'permission failure before first removal', 'dirs': directories(),
     'exit': 1, 'removed': 0, 'fail_at': 1},
    {'name': 'failure after one successful removal records partial result', 'dirs': directories(),
     'exit': 1, 'removed': 1, 'fail_at': 2},
    {'name': 'symlink excluded from candidate enumeration',
     'dirs': [Directory(name) for name in names[-2:]] + [Directory('invalid-symlink', symlink=True)],
     'exit': 0, 'removed': 0, 'sets': 2},
    {'name': 'outside-root candidate rejected before removal',
     'dirs': directories({names[0]: {'outside': True}}), 'exit': 1, 'removed': 0},
    {'name': 'unverified directory ignored',
     'dirs': [Directory(name) for name in names[-2:]] + [Directory('invalid-unverified', verified=False)],
     'exit': 0, 'removed': 0, 'sets': 2},
    {'name': 'candidate becoming symlink rejected before removal',
     'dirs': directories({names[0]: {'change_to_symlink': True}}), 'exit': 1, 'removed': 0},
    {'name': 'non-file VERIFIED marker rejected before removal',
     'dirs': directories({names[0]: {'marker_file': False}}), 'exit': 1, 'removed': 0},
]
results = []
for case in cases:
    attempted, removed = [], []
    def simulated_rmtree(candidate):
        if not isinstance(candidate, Directory):
            raise AssertionError('Real filesystem objects are forbidden')
        attempted.append(candidate.name)
        if len(attempted) == case.get('fail_at'):
            raise PermissionError('Synthetic permission failure; no filesystem removal')
        removed.append(candidate.name)

    report = {'verified': True, 'retention_deleted': 0}
    scope = {'BACKUPS': Backups(case['dirs']), 'report': report,
             'datetime': dt, 'shutil': types.SimpleNamespace(rmtree=simulated_rmtree)}
    exit_code = 0
    try:
        exec(program, scope)
    except SystemExit as error:
        exit_code = error.code
    retained = report.get('retention', {})
    checks = {
        'expected_exit': exit_code == case['exit'],
        'expected_removal_count': len(removed) == case['removed'],
        'reported_count_matches_successful_removals': report['retention_deleted'] == len(removed),
        'reported_names_match_successful_removals': retained.get('deleted_sets', []) == removed,
        'failure_flag_matches_error_exit': bool(report.get('failure')) == bool(case['exit']),
    }
    if 'sets' in case:
        checks['expected_verified_candidate_count'] = retained.get('sets_total') == case['sets']
    if 'expected_names' in case:
        checks['exact_retention_policy_selection'] = removed == case['expected_names']
    results.append({'case': case['name'], 'passed': all(checks.values()), 'checks': checks,
                    'exit_code': exit_code, 'attempted_removals': len(attempted),
                    'successful_simulated_removals': len(removed),
                    'reported_removals': report['retention_deleted'],
                    'failure': report.get('failure')})

output = {'observed_at_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
          'python_scope': 'AST-extracted reviewed retention and error handler; fake paths/removals only',
          'source_sha256': actual, 'matches_recorded_installed_hash': actual == EXPECTED,
          'cases': len(results), 'passed': all(result['passed'] for result in results),
          'results': results,
          'limitations': ['No SSH, Docker, PostgreSQL or operational script execution',
                          'No real directory removal or OS-level race/permissions test',
                          'No scheduled timer execution or post-migration backup qualification']}
print(json.dumps(output, indent=2))
raise SystemExit(0 if output['passed'] else 1)
