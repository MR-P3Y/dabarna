# PR75 authentication release validation

PR75 continues on `fix/auth-boundaries-current-baseline-20261211`, based on the consolidated PR74 release commit `707fe30`. PR66 remains open pending replacement acceptance.

## Review and test results

- The PR66 port validates the bearer alphabet and signature length before comparison, verifies signed JSON is an object containing integer identity/expiry fields, and treats the expiration timestamp itself as expired. For Telegram, it validates lowercase SHA-256 hex format before comparing against the computed signature.
- HTTP validation identified a signed Telegram `user` shape that could reach a handler as a JSON list or scalar. The shared parser now rejects non-object user JSON through its existing validation error. Valid Telegram data and the pre-release compact, unpadded HMAC bearer format are compatible.
- Python 3.13.18, Redis 7.4.7 and the pinned application dependencies ran in isolated Docker. All **13 original boundary cases** passed. The related authentication, RBAC, owner security, player access, and session HTTP run recorded **51 passed, 0 failed, 0 skipped**, with 48 subtests passed. The full backend run recorded **358 passed, 0 failed, 4 skipped**, with 124 subtests passed. The four skips are opt-in disposable MySQL suites. Core startup and shutdown and PR73 worker tests ran in that source suite.
- The HTTP regression checks valid Telegram verification and exchange, bearer refresh using both newly issued and pre-release sessions, and 401 responses for malformed tokens, expired sessions, malformed or incorrect Telegram signatures, expired Telegram data and a signed non-object Telegram user. It exercises only disposable SQLite and Redis.
- The overlay tool passed a two-role smoke on locally constructed fixture images with separate route contracts and a read-only Player entry file. Both BuildKit overlays, real Compose resolutions, static manifests, HTTP auth checks and container stops passed. These fixture runs do not establish compatibility of the private NODE2 images.

## Pinned build and staging

Use the full PR head SHA as `RELEASE_SHA` in a clean checkout. Set `CORE_COMPOSE` and `PLAYER_COMPOSE` to the private, reviewed single-service Compose inputs for the existing runtime. The exact deployed base images and `redis:7.4.7-bookworm` must be preloaded. The only host application bind read by staging is the reviewed Player entrypoint file. It is copied into the private scratch directory and staged read-only at the reviewed destination. No production config values, network, ports, database, or runtime mounts are applied to the disposable containers.

```bash
work="$(mktemp -d /tmp/davarna-pr75.XXXXXX)" &&
python3 dev/release/validate-pr75-auth-release.py --ref "$RELEASE_SHA" \
  --core-compose "$CORE_COMPOSE" --player-compose "$PLAYER_COMPOSE" \
  --output "$work/review"
```

Append `--build-only` to build and resolve the two Compose overrides without starting containers. That mode performs no application startup, migration or seed execution. The default stages the two roles sequentially, with one backend capped at 384 MiB and one disposable Redis capped at 64 MiB currently running. It creates only the tables needed by the probe in a throwaway SQLite database. Candidates are local tags and there is no image push, Compose apply, or deployment step.

| Role | Exact version and contract |
| --- | --- |
| Core | Base tag `dabarna-backend:worker-shutdown-core-533855bc9eac` and image ID pinned from PR74. Preserve `python -m app.server`, admin Autopilot route ownership, Player route absence, static files and PR73 lifespan. |
| Player | Base tag `dabarna-backend:pr72-player-8a843d57dbf9` and image ID pinned from PR74. Preserve `python -m uvicorn player_entry:app --lifespan off --host 0.0.0.0 --port 8000`, its read-only bind contract, Player route ownership and Persian/English assets. |
| Bot | Preserved independently. |

Both overlays contain only `app/core/mini_security.py` and `app/utils/tg_webapp.py`. The build extracts and compares each pre-patch module against the PR74 blob, allowing only CRLF/LF differences. It fails on divergent source or runtime config. Each Compose override changes only the image. Validation checks the exact effective commands and rejects a bind that would cover an auth module. Staging compares the candidate static file manifest against the corresponding base image and runs live HTTP auth/route checks on each role. Core also requires its application shutdown completion marker.

## Rollback for a later approved cutover

- Before any action, capture the running PR73 Core and PR72 Player container IDs, image IDs, immutable snapshots of the reviewed Compose inputs, exact commands, and the Player bind path, options and content hash in a private release journal. Record current Bot, Redis and MySQL identities, maintenance state and the three disabled levels. Verify the current reconstructed rollback manifest and preserve all existing fallback assets.
- Retain the two running originals as the stopped PR75 rollback pair if a later cutover is approved. Record identities again after naming the retained containers. If a candidate fails readiness, valid or invalid auth behavior, route separation, UI asset hashes or Core shutdown, stop only the affected PR75 candidate services and restore their corresponding retained originals and endpoint identities. Keep the two roles compatible and verify cross-role session reuse. If a retained identity is unavailable, use only a separately reviewed recreation from the exact base image and the captured existing command, environment and mount contract.
- Recheck Core health, route split, valid Telegram exchange and bearer reuse, Player bilingual assets, Bot identity and maintenance state. Application rollback carries forward the existing database and Redis state. It never restores a database, runs migrations or seeds, resets data, or modifies game, financial or Bot state.

**GO for review and isolated staging. NO-GO for production.** The exact deployed Core and Player images and private reviewed Compose inputs/Player entrypoint were not available in the local test environment. The exact-image auth blob comparison, real split-runtime staging, and refreshed release-specific rollback identity checks remain required. Legitimate Telegram signing was validated offline with test credentials. Real-account acceptance remains a later approved check.
