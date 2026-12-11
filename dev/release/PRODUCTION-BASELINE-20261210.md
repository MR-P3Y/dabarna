# Davarna — consolidated production release baseline (2026-12-10)

Status: **production reference for the operator-confirmed PR71/PR72/PR73 deployments**.
This integration changes no running service. It is not approval for another deployment, a database reset, enabling games, or building a generic replacement image.

## Source lineage

- Canonical release target: `release/davarna-v1-candidate-20261109`, reviewed at `1bb20589f17bcdca57d539c76885ddcf4ec4801d`.
- Integration parent: `eeb8eedbfffe9fe1bc0e54299fe20b5dd1c0fc3e` on `ops/pr72-controlled-cutover-20261209`. GitHub comparison: 13 commits ahead, 0 behind the release target.
- [PR71](https://github.com/MR-P3Y/dabarna/pull/71): bot game-state counts compatibility.
- [PR72](https://github.com/MR-P3Y/dabarna/pull/72): persistent Autopilot control and maintenance.
- [PR73](https://github.com/MR-P3Y/dabarna/pull/73): Core-only graceful worker shutdown and monitoring; source tested at `533855bc9eac48929efa2822c1a3c8fc712b4fc7`, merged at `7e57518e0a4ae07ad8af34d3caa73b2858bcc29d`.
- PR66 remains a separate open security change; not included or approved by this integration.

## Deployed image reference

Image IDs are Docker local image/config IDs, not registry pull digests. The evidence is from the previously reported NODE2 deployment and staging results, not a new inspection.

| Role / container | Tag | Exact image ID |
| --- | --- | --- |
| Core / davarna-backend | dabarna-backend:worker-shutdown-core-533855bc9eac | sha256:e3008f16d3cb6abae843b09e1a608a512780e134eca2d79b5018748d9e079f26 |
| Player / davarna-player-ui-pr70 | dabarna-backend:pr72-player-8a843d57dbf9 | sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2 |
| Bot / davarna-bot | dabarna-bot:hotfix-include-counts-20261208 | sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a |

### Runtime contract

- Core: project `davarna-core-pr73-prod`, service `backend`, listener 127.0.0.1:18080 -> 8000, command `python -m app.server`, provisional container stop timeout 120 seconds. Core owns admin Autopilot runtime; the dedicated player active-games route is absent.
- Player: project `davarna-player-prod`, listener 127.0.0.1:18670 -> 8000, command `python -m uvicorn player_entry:app --lifespan off --host 0.0.0.0 --port 8000`. Preserve its dedicated route, bilingual static assets, disabled lifespan and private read-only player_entry bind mount.
- Bot: project `davarna-bot-prod`, PR71 image unchanged by PR73.
- MySQL and Redis: existing independent production containers and named volumes; no replacement, migration, seed or data reset is included.
- Nginx routing and TLS: preserve the verified local/public split; normal DNS/TLS checks, no certificate verification bypass.
- Maintenance paused, LOW/MEDIUM/HIGH disabled; DB guard passed during PR73 cutover.

## Operational evidence and historical tooling

- Exact-image Core staging: normal SIGTERM 0.427 s; enabled-worker drain with disposable Redis offline 0.773 s. These are isolated measurements, not guaranteed maximum shutdown times.
- Initial PR73 cutover rejected Docker's OomKillDisable serialization difference before candidate start; PR72 rollback passed. The retry normalized only null/false default OOM values and succeeded.
- Successful retry output: PR73_DEPLOYMENT=PASS, MONITOR_PATCH=PASS, OTHER_CONTAINERS_UNCHANGED=YES, NO_EXPLICIT_DB_WRITES=YES.
- Current installed host audit candidate SHA-256: `34dac437dbacad9bed1d977c581022a7318a0854347ddd0f57a6eaf291dafc9f`. DISABLED_LANE is informational; critical worker/collection alerts remain.
- Preserve the stopped PR72 Core fallback `davarna-backend-rollback-pr73-8243cd9f9ee3` (image sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0) plus the three separately reconstructed older cold rollback assets.
- Reference scripts: `dev/release/deploy-pr71-bot-controlled-20261210.py`, `dev/release/deploy-pr72-controlled-20261209.py`, `dev/release/retry-pr73-core-controlled-20261210.py`, and the PR73 candidate build/staging/monitor tools.
- Historical cutover scripts and journals retain original identities. Do not replay old deployment or rollback commands, global Docker prune, or broad Compose recreation against this baseline.

## Repository versus host

This branch consolidates source and operational history. It does **not** make the deployed images fully reproducible from a clean checkout: the images were built as overlays, Core and Player have intentional source/runtime differences, the private player entrypoint and reviewed Compose inputs remain host-side, and the complete installed audit source is not tracked here. Credentials, private Compose files, data, receipts and private journals must not be committed. A future reproducible release requires a reviewed non-secret role-specific build/runtime contract and verification against the actual deployed sources and image IDs. Do not substitute the generic repository Dockerfile or run its migration/seed command against production.

## Acceptance and next steps

- Review the complete branch diff against the pinned release target, keeping PR66 separate.
- Run relevant source regressions in an isolated environment; compare results to PR73 evidence. No claim of new test execution is made in this integration.
- Merge this integration only after review. The canonical release branch then becomes the source reference for future work; no server action is necessary merely to merge.
- Keep the 90-second host Docker stop timeout versus provisional 120-second Core timeout as an open host-level limitation. No reboot is included.
- Authenticated end-user acceptance, actual later monitor polls, PR66 security review and eventual approved clean-launch/data reset remain separate work.
