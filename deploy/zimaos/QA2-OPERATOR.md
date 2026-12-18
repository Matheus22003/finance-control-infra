# QA2 operator: Linux integration handoff

This is a review candidate, not installation or deployment authorization. The
adapter targets BFF PR #38 at a7183d326e9fbe3c40a4fd4a3cdbf74fd124089b in
Production. The existing project-wide CI does not test this pair.

## Fixed interface

Run the reviewed entrypoint with no arguments or caller-supplied environment:

    /usr/bin/python3 -E -s /etc/finance-control/qa2-operator/qa2_runtime.py

Both Python files must be root-owned and not group/world-writable.

- Root-only fixtures at that directory: profile.json, prior.json, enabled.json,
  disabled.json. Profile fields: project, uid, authorization, authorization_mount,
  control, journal, prior, candidate, disabled_sha256, operation,
  target, origin, expires, seed_addresses. Each release has revision, image,
  config_sha256. Bind literal rendered manifests by their SHA-256; do not
  place them in CI output. Supply only synthetic values in CI. The Postgres
  service is named postgres, database fc_bff. Match the BFF connection and
  required seed addresses to that database in the fixture before the run.
- Lock: existing /DATA/AppData/finance-control/.auto-update/update.lock. Test
  contention with the same inode. Bind the same real authorization directory,
  control directory and journal across server and CLI. Match the restricted
  image UID. The approval is private and gets that UID. Use image digests
  already present locally; no registry push, release or pull by the adapter.
- Fixed actions: Compose ps/config; up with --no-deps --no-build --pull never
  for bff only; stop bff; run detached one-off bff --provision-qa2 with no
  restart; wait, settle that exact one-off, then start bff. Fixed host nsenter
  and curl perform only the private loopback status GET. No shell.

## Second-stage QA in Docker

Use isolated Linux runner storage and locally built images from the exact BFF
revisions, loaded under the digest/provenance contract; use PostgreSQL fixture,
private loopback control, captured synthetic transport and HTTPS proxy with
trusted test certificate. No external deliveries. Assert matching correlation
and bypass marker before emission; absent marker or 401 is not sufficient.
Inject failures during approval retirement and while waiting for the CLI;
assert the same journal inode, absence of concurrent writers, one spent
attempt, closure on the BFF, disabled candidate after restart, old image and
configuration restored, unchanged dependency containers, healthy BFF and
normal authenticated session. The unit mocks cannot establish these properties.

## Recovery only

    /usr/bin/python3 -E -s /etc/finance-control/qa2-operator/qa2_runtime.py --recover

This is the only alternate action. It reuses the exact protected profile and
config files, ignores the operation expiry, and never issues, rearms or
publishes an approval. Keep those files unchanged until recovery completes.
The operator creates a root-only recovery.json before the first mutation,
using file and directory fsync. The updated auto-update.sh also refuses work
under its existing lock while this file exists; QA must use that updated script.
The journal and approval directories must be persistent across host/daemon
restart. The operation label, image, command, restart policy and mounts must
match before the recovery runner stops/removes its one-off. It checks the
journal inode, dependencies and mounts and never removes foreign approvals.
Pending or incoherent state blocks issuance. Preserve failed recovery records
and spent/ready/revoked markers. A second recovery with no record or residue
is a no-op, not proof of a new restore. An authenticated synthetic session must
be verified by the test harness; the operator's 401 is only an anonymous check.

If the CLI loses its SMTP result, `--recover` can restore the prior BFF and
original control while returning `phase=recover first=dispatch-delivery-uncertain
close_failed=true`. The BFF keeps dispatch in `Pausing` with an unresolved
journal entry. This is containment, not a completed recovery or proof of
delivery. Keep the pending record and journal intact. Do not retry emission.

### Resolve one independently confirmed transport acceptance

First run the protected --recover action to contain the failure and revoke the
invitation. Confirm dispatch-delivery-uncertain; keep the pending record and
the original journal. Do not write the journal or restore an older copy.

An independent transport witness reads the one pending QA2 delivery's
`Id`, `Reference` (operation), `Generation` and `QaTransport` from a protected
read-only snapshot. Query the actual receiving transport, not the BFF's logs:

- SMTP: use the receiving relay's authenticated queue/audit records. Require
  one durably accepted queue ID for the exact Message-ID
  `<fcqa2-<admission:N>@finance-control.invalid>` after complete DATA.
- Brevo: use the authenticated transactional event report (GET
  `/v3/smtp/statistics/events`), filtered by the exact `fcqa2-<admission:N>`
  tag and operation time window. Require a positive provider-side event with
  the exact tag and one unambiguous provider message ID. Do not infer acceptance
  from the request, missing events, elapsed time or a free-form declaration.

Preserve the source receipt separately under restricted access, hash its exact
bytes with SHA-256 and use only that hash in the attestation. Do not export
address, body, invite, credentials, or raw provider results. Acceptance by a
transport does not prove delivery to the inbox. Missing or ambiguous evidence
means leave the operation pending. The actual production transport's ability
to supply this evidence and custody of the witness key are target-only gates.

For Brevo, run the fixed qa2_brevo_witness.py entry on a separate Linux witness
host and account, never on the updater or BFF host. Its fixed profile is
/etc/finance-control/qa2-witness/profile.json; the private profile keys are
snapshot, api_key_file, signing_key_file, start_utc, end_utc and output.
Use owner-only files, an owner-only output directory and a closed UTC window
covering the admission. The snapshot must be an unmodified copy of the single
pending journal entry. The witness fetches the official HTTPS report directly
with no redirects, exhausts offsets in both sort orders, requires the exact tag
in each event, one message ID and a delivered event, and refuses conflicts.
Requests alone do not qualify. The signed output and its minimized evidence are
separate files; stage only the signed output in the BFF approval directory.
The historical Brevo read did not establish exact linkage, current transport,
read authorization or independent key custody. The smallest future read-only
check is to confirm the configured transport and witness permissions and inspect
an existing independently tagged sample in its authenticated event feed; do not
create an invitation just to qualify the feed.

The independently held signing key must match the P-256 SPKI public key pinned
in the protected enabled configuration as `QaProvisioning__AcceptancePublicKey`.
Never place the private key or provider read credentials in the operator,
Compose, proof, or BFF. The witness signs the ASCII lines below with ECDSA
P-256/SHA-256, including the final LF:

    FC-QA2-ACCEPTANCE-V1
    <operation as lowercase N>
    <admission as lowercase N>
    <admission generation as lowercase D>
    <smtp or brevo>
    fcqa2-<admission as lowercase N>
    accepted
    <64 lowercase hex SHA-256>

Stage `<operation:N>.acceptance.json` atomically in the protected authorization
directory (max 4096 bytes, no symlink, readable by the BFF UID). Use fields
`Operation`, `Admission`, `Generation` (GUIDs in D format), `Transport`,
`Correlation`, `Outcome`, `EvidenceSha256` and `Signature` (Base64 of fixed
64-byte IEEE P1363 `r || s`, not DER). Do not replace an existing authentic
attestation with newly signed bytes after a partial attempt; retain it and
the BFF's receipt for retry with the same proof.

    /usr/bin/python3 -E -s /etc/finance-control/qa2-operator/qa2_runtime.py --reconcile

This action reuses the updater lock and exact protected recovery profile, with
no user-supplied operation ID, proof path or command. It requires a revoked
and spent operation with no live approval, stops only the BFF, and runs the
pinned reconciliation command offline on the original paused journal. The BFF
verifies the signature and admission and fsyncs an audit receipt beside the
journal before resolving the single entry in the same file. The operator
restores the prior BFF and original dispatch control, requiring Running with
zero pending work before clearing recovery. Repeating after success is a
no-op. No invocation sends mail or rearms approval.

For a proven definitive rejection, the pinned BFF records a rejection receipt
before resolving the entry. Do not fabricate a positive attestation. An
interrupted close can use the same offline reconciliation action with the
original rejection receipt, spent and revoked markers, and no ready marker or
acceptance proof. A rejected invitation is never reported as a successful issue.

In the dedicated Linux job, interrupt after stopping BFF, with the one-off
present and after the prior BFF starts but before final persistence. Restore
daemon access, run the fixed recovery command twice, and assert no second
submission, preserved journal and unrelated containers, original control,
closed gate, and an authenticated synthetic session. Also exercise the same
lock and rejected mismatched state. Docker and target proofs remain release
gates; mock tests do not establish them.
