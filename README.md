# Finance Control · Infrastructure

[English](README.md) | [Português (Brasil)](README.pt-BR.md)

[![Integration CI](https://github.com/Matheus22003/finance-control-infra/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Matheus22003/finance-control-infra/actions/workflows/ci.yml)

**Run Finance Control locally and understand how its services are connected, deployed and operated.**

Finance Control combines personal finance and shared expenses across web and mobile clients. This repository supplies Docker Compose environments, network boundaries and operational helpers. Business rules live in the application repositories, not in infrastructure scripts.

## Architecture: clients use the BFF

The Backend for Frontend (BFF) is the only API used by clients. It authenticates requests and calls the two internal domain services. Each service owns a separate PostgreSQL database.

```mermaid
flowchart LR
    Web[Angular web] --> BFF[.NET BFF /api/v1]
    Mobile[Expo mobile] --> BFF
    BFF --> Finance[Java / Spring Finance]
    BFF --> Debt[.NET Debt]
    BFF --> BffDb[(BFF PostgreSQL)]
    Finance --> FinanceDb[(Finance PostgreSQL)]
    Debt --> DebtDb[(Debt PostgreSQL)]
    BFF --> Mail[SMTP / email provider]
    BFF --> AI[Mock or configured AI provider]
```

Locally, the frontend reaches the BFF through `edge-network`; BFF and domain services share `services-network`. Each database has its own internal data network. Network isolation is not encryption or a substitute for protecting the Docker host. Production currently keeps the three databases on the local ZimaOS host on PostgreSQL 17.12; Neon is preserved intact as a reserve only.

## Environments and capabilities

| Environment | Source | Purpose and limits |
|---|---|---|
| Local development | [docker-compose.yml](docker-compose.yml) | Builds sibling repositories; runs three PostgreSQL 17.10 instances and Mailpit v1.27.4. |
| ZimaOS application (checked-in Compose) | [compose.zimaos.yml](compose.zimaos.yml) | Configured application images, parameterized external database connection variables and optional `public` profile for zrok; it does not declare PostgreSQL containers. |
| ZimaOS production (live state on 2026-12-18) | Local ZimaOS host; PostgreSQL containers are outside the checked-in `compose.zimaos.yml` | Runs at zero external hosting cost with three local PostgreSQL 17.12 databases (`fc_bff`, `fc_finance`, `fc_debt`), Neon intact only as a reserve, and the web client on Vercel. |
| Monitoring | [compose.observability.yml](compose.observability.yml) | Beszel 0.18.8, Docker socket proxy 3.4.3-r0-ls90 (optional `agent` profile) and Uptime Kuma 2.3.2-slim-rootless; separate from the public application tunnel. |
| Historical OCI alternative | [compose.oci.yml](compose.oci.yml), [Terraform](terraform/oci) | Retained deployment artifacts, not the current public hosting path. |

The documented public path is **Vercel → zrok → Caddy → BFF**. The ZimaOS application Compose publishes no host ports. Monitoring has separate bind-address settings: their defaults do not guarantee LAN-only access. Review firewall and bind addresses before starting monitoring.

### Current production state (2026-12-18)

| Area | Verified state |
|---|---|
| Databases | Three local PostgreSQL 17.12 databases on ZimaOS: `fc_bff`, `fc_finance` and `fc_debt`. Port `5432` is not published on the host; database maintenance is performed as read-only SQL through `docker exec` inside the containers. |
| Neon | Preserved intact as a reserve only; it is not the active production database. |
| Web | Angular web application hosted on Vercel, using the public path Vercel → zrok → Caddy on ZimaOS → BFF. |
| Mobile | Internal Android APK 1.0.1 (versionCode 6) validated on a physical device on 2026-12-18. iOS/APNs validation and store distribution remain pending or deferred. |
| Cost | Zero external hosting cost for the current production path. |

What the checked-in Compose does today: [compose.zimaos.yml](compose.zimaos.yml) keeps parameterized database connection variables (`BFF_DATABASE_CONNECTION_STRING`, `FINANCE_DATABASE_JDBC_URL`, `DEBT_DATABASE_CONNECTION_STRING`) and does not declare the three PostgreSQL containers. The live local databases run as separate containers on ZimaOS with those variables pointing to them. The earlier statement that production migration was still pending is historical; the migration is complete in the live environment.

### Declared stack versions

| Component | Version in this repository or verified runtime |
|---|---|
| Edge reverse proxy | Caddy `2.10.2-alpine` (`compose.zimaos.yml`, `compose.oci.yml`) |
| Public tunnel | OpenZiti `zrok2` `2.0.4`, `unless-stopped` on `zrok-agent` (optional `public` profile) |
| Local development databases | PostgreSQL `17.10-alpine3.23` (`docker-compose.yml`) |
| ZimaOS production databases | PostgreSQL `17.12` (live containers, not declared in `compose.zimaos.yml`) |
| Local mail catcher | Mailpit `v1.27.4` (`docker-compose.yml`) |
| Monitoring | Beszel `0.18.8`, socket proxy `3.4.3-r0-ls90`, Uptime Kuma `2.3.2-slim-rootless` (`compose.observability.yml`) |
| CI runtime | Node.js `26.4.0` (`.github/workflows/ci.yml`) |

## Quick start: local development

Requirements: Git, Docker Engine or Docker Desktop, Docker Compose v2 with `--wait` support, and the five repositories checked out side by side. Builds use their current checkouts; record commits when reproducing a result.

```text
workspace/
├── finance-control-frontend/
├── finance-control-bff/
├── finance-control-finance-service/
├── finance-control-debt-service/
└── finance-control-infra/
```

From `finance-control-infra`, create `.env` only if it does not already exist:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose config --quiet
docker compose up --build --detach --wait
```

The example configuration is for local development only. Never reuse its credentials publicly or commit real `.env` files. Local AI defaults to `Mock`, without a provider key. Use the configured local seed accounts; they are not public-demo credentials.

| Local endpoint | URL |
|---|---|
| Web application | http://localhost:4200 |
| Frontend health | http://localhost:4200/health |
| BFF health | http://localhost:8080/health |
| Mailpit inbox | http://localhost:8025 |

Ports can be overridden in the local environment file. Finance, Debt and the databases have no published host ports. A health response proves availability, not authentication or correct financial results.

```powershell
docker compose ps
docker compose logs --tail 100 bff finance-service debt-service
```

Stop the local environment without deleting data:

```powershell
docker compose down
```

Do not add `--volumes` during normal maintenance: it deletes persisted project data, including database and local-mail volumes. Review logs before sharing them; never publish tokens, connection strings or financial payloads.

## Tests and continuous integration

The [CI workflow](.github/workflows/ci.yml) checks shell syntax and Compose configuration, builds and starts the integrated application, checks frontend/BFF health, and runs the frontend Playwright suite. On failure it uploads browser diagnostics and prints Compose logs. Cleanup deletes the CI environment's disposable volumes.

By default CI fetches sibling repositories' `develop` branches; manual runs can select their references. A green run validates those selected commits, not every branch combination or the public deployment.

To run the isolated browser suite locally, from the frontend repository:

```powershell
npm ci --ignore-scripts
npm exec playwright install chromium
npm run test:e2e:isolated
```

The frontend runner manages a separate Compose project and temporary data. Inspect its configuration before changing ports or targeting another environment. Never point destructive test fixtures at production.

## Deployment, data and recovery

- **Images:** application repositories publish to GHCR. Prefer an immutable image digest for a reviewed release; a branch tag can move. Publication is not deployment or qualification of the complete release.
- **Updates:** [auto-update.sh](deploy/zimaos/auto-update.sh) locks concurrent runs, compares three running/candidate images, checks health, attempts image rollback on failure and quarantines a failed combination. Keep unapproved candidates outside active environment files: automation can apply configuration changes.
- **Migrations:** Finance uses Flyway; BFF and Debt use Entity Framework Core migrations. Startup can change a schema. Returning to an older image does not reverse database changes or prove migration compatibility.
- **Backups:** [backup.sh](deploy/zimaos/backup.sh) provides database dumps, volume archives, checksums, retention and a disposable restore procedure. Test the checked-in implementation against the actual source database and Docker networks. A restore flag alone does not prove every row matches; review the verifier and evidence.
- **Durability:** backups on the same host/disk do not cover physical host loss. Independent copies and recovery-time/data-loss objectives require their own design and rehearsal. No high-availability, point-in-time recovery or zero-downtime guarantee is claimed.
- **Administration:** [the Windows helper](tools/Invoke-ZimaOsFinanceControl.ps1) exposes predefined SSH operations. Access setup stores local credentials outside Git. Read each action before use: deployment, synchronization and backup actions can change the host or pause monitoring.

### Confirmed behavior of the zrok tunnel (2026-12-18)

In a controlled rehearsal on the live ZimaOS host, with all seven local production containers remaining up:

- `restart: unless-stopped` automatically restarted the `zrok-agent` container after an abrupt internal process death (`kill -9` on PID 1 of the container): the container was running again in `0.272 s` with a new PID and `RestartCount=1`, and became healthy in `6.08 s`, without `docker start` or `docker restart`.
- `docker kill --signal=SIGKILL` on the container is treated by Docker as a manual stop (`hasBeenManuallyStopped=true`); on this host it did not trigger automatic restart under `unless-stopped`, so recovery in that case required a manual `docker start`.
- An abrupt `SIGKILL` leaves an orphaned public-share reservation in the zrok environment. The restarted container becomes healthy, but sharing fails with `409 shareConflict` until the old share is removed with `zrok2 delete share <share_id>` inside the container; the agent then recreates the share on its next automatic retry. In the rehearsal, the public HTTPS route returned `401` (expected without credentials) about `43.8 s` after the kill once the orphaned share was removed at `+4.6 s`.
- A full physical host reboot or a `dockerd` restart was not exercised. With `LiveRestoreEnabled=false`, restarting the Docker daemon would briefly stop all containers; `systemd` plus `unless-stopped` is expected to recover them, but field verification remains pending a maintenance window.

The previous README's detailed procedures are preserved in the [Portuguese operations reference](OPERATIONS.pt-BR.md). That guide is historical context, not confirmation that every procedure matches the current host. Cross-check scripts and the current release plan before execution.

## Engineering decisions and trade-offs

| Decision | Benefit | Cost or limit |
|---|---|---|
| BFF-first API | Central authentication and client-facing contracts. | Clients depend on BFF availability. |
| Database per service | Explicit ownership and smaller data-access boundaries. | Separate migrations, backups and cross-service consistency work. |
| Docker Compose | Inspectable local and single-host deployment. | A single host is not high availability. |
| Outbound public tunnel | No application router port forwarding required. | Public access also depends on the tunnel and upstream proxy. |
| Health-based image rollback | Automated response to failed starts. | Does not undo schema changes or replace functional smoke tests. |

## Project map

| Repository | Responsibility |
|---|---|
| [Frontend](https://github.com/Matheus22003/finance-control-frontend) | Angular web client. |
| [Mobile](https://github.com/Matheus22003/finance-control-mobile) | React Native / Expo client. |
| [BFF](https://github.com/Matheus22003/finance-control-bff) | Public API, authentication and aggregation. |
| [Finance](https://github.com/Matheus22003/finance-control-finance-service) | Personal finance domain. |
| [Debt](https://github.com/Matheus22003/finance-control-debt-service) | Shared expenses, people and settlements. |
| [Infrastructure](https://github.com/Matheus22003/finance-control-infra) | Environments, networking and operational helpers. |
| [Documentation](https://github.com/Matheus22003/finance-control-docs) | Architecture, contracts, runbooks and release records. |

See the [web application](https://finance-control-frontend-gamma.vercel.app) for a product walkthrough. Availability and access policies can change; no public account or uptime guarantee is provided. For operations, start with the [handbook](https://github.com/Matheus22003/finance-control-docs/blob/main/operations/operations-handbook.md).

## Documentation contract

Keep this file and `README.pt-BR.md` synchronized in the same PR. Verify commands and links against source, distinguish plans from shipped behavior, and never add private deployment details. The project's designated reviewer must approve documentation before merge; CI success alone is not editorial approval.
