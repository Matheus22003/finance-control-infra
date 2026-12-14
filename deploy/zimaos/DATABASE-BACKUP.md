# Database backup and isolated restore verification

`database-backup.py` captures the BFF, Finance and Debt databases through the
running application's private network namespace. It restores each dump in a
disposable PostgreSQL container with no network or published ports, then compares
every COPY row (including duplicates) and sequence value/called flag. The
PostgreSQL image is pinned by digest. Credentials stay in process environment;
full failure diagnostics and dumps remain private under `database-backups/`.

The BFF dump includes identity, sessions, data protection keys and email outbox
tables. The dump reads all tables visible to the configured database role; it
does not export server-wide roles or external application configuration/secrets.
Restore SQL is filtered only for recognized Neon-specific `pg_attver` metadata;
COPY content, quoted bodies and other SQL are preserved. Unknown metadata fails
verification rather than being silently discarded.

## Retention and failure semantics

Only sets marked VERIFIED are candidates. Keep the union of the eight newest
sets and the newest representative of the seven most recent represented days,
four ISO weeks and three months. These are represented buckets, not a guarantee
of complete historical coverage. Symlinks are excluded; each deletion checks
that the candidate remains under the backup root and has a regular VERIFIED
marker. Unverified sets are left for operator inspection.

The report records successful deletions as they happen. A pruning error causes
exit 1 even when the new dump/restore succeeded (`verified: true` with a
`failure` field); consumers must check the exit code and failure field. A
partial deletion reports only the sets already removed. VERIFIED/COMPLETE and
`latest` are written after restore verification, before pruning. They do not
mean that every subsequent operation succeeded.

## Source provenance: 14 December 2026

This delivery versions the exact source previously installed and retested by QA.
Read-only SSH inspection at 21:25:38 UTC confirmed these SHA-256 values:

| File | SHA-256 |
| --- | --- |
| database-backup.py | `2ee33ecd482e60f7868e584212bdff4736edb662944dafa112853010ec37f510` |
| verify-neon-restore.py | `d10fdfd33591ca1976207393fc3338abe43b8b22fa92cb4636c937db0a701198` |
| sanitize-neon-restore.py | `6f3203fb350323c9a4c56e02ffbe6c975ebed59df55c6a81c76f73046275f721` |
| finance-control-database-backup.service | `4c859b29d98cca5619e16620901eaeea701f8f1afa86763fa99e72b54efb828e` |
| finance-control-database-backup.timer | `0fba42c04a120b7ef83c957d9a41507bf2974a18e699be88c2d9f3acb2be2ab7` |

Four backup sets existed, each with all three source databases classified Neon
and restore integrity OK. The last three reports had pruning enabled; no set
needed deletion. The database backup timer was active/waiting, with no recorded
LastTriggerUSec and next trigger 15 December 00:15:26 UTC. This is a dated
observation, not proof that a scheduled execution has occurred.

The units in this directory are the installed database-only units. They are
separate from the older `finance-control-backup.*` files. Committing or merging
these files does not install/reload/enable units or run backups. Installation
must be coordinated with the production operator and preserve the existing
root-only ownership/modes. Source helpers require Python 3 and Docker access.

## Regression checks

Run from the repository root, without Docker, SSH or a database:

```sh
python3 deploy/zimaos/test-sanitize-neon-restore.py
python3 deploy/zimaos/test-verify-neon-restore.py
python3 deploy/zimaos/test-database-retention.py
```

The retention audit uses the exact reviewed production statements with an
independent policy oracle and in-memory filesystem/removal doubles: ten cases
cover tier selection over 480 sets, partial failures, symlinks, unverified
directories and invalid candidates. No real path is deleted. It pins the
reviewed source hash; a future change requires reviewing the source and updating
the expected hash deliberately. The SQL tests cover data preservation and
recognition of malformed input.

## Recovery limits

This program takes independent database snapshots while applications may write.
It does not freeze applications, provide one transaction across three databases,
perform cutover, or restore current local writes back to Neon. The final cutover
requires stopping every writer, including the BFF email worker, and taking fresh
dumps under that freeze. All three databases and external authentication
configuration must be preserved.

The observed verification used a 512 MiB tmpfs PostgreSQL container and sequential
restores. Size/capacity must be qualified for the actual dataset; a successful
historical restore does not prove future capacity. Data/sequence fingerprints
do not prove schema/grants, application startup or authentication behavior.
Qualification with final images and application roles, public authenticated
smoke, post-cutover backup/restore and return of new writes remain separate
gates. Local copies on the same NVMe are not external disaster recovery.
