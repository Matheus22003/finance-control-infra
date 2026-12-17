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

SIGTERM/SIGINT and bounded command errors use in-process compensation. An
untrappable kill, daemon loss or power failure can leave a one-off or paused
BFF. Do not rerun issuance; reconcile durable markers and reclaim the journal
under the same lock before restoring the pinned disabled/prior configuration.
This abrupt-loss recovery and target-specific manifest binding remain release
gates. A failed proof must remain FAIL even when service restoration succeeds.
