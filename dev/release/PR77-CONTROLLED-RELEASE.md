# PR77 controlled staging and cutover

**GO for isolated NODE2 build and staging after review. NO-GO for production cutover pending the exact-image staging manifest and separate approval.** This branch does not include a command that starts or replaces production services.

## Exact inputs and isolated staging

The pinned inputs come from the checked-in PR75 retry, PR76 cutover and PR71 Bot release records.

| Role | Deployed image | Docker image ID |
| --- | --- | --- |
| Core | `dabarna-backend:pr75-auth-core-99e817210fa0` | `sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889` |
| Player | `dabarna-backend:pr76-dashboard-3a64a9ca6e84` | `sha256:306bb6c2d364f4074b59444e6576febb7c115741a96301fb40a0f326f9c6f7cb` |
| Bot | `dabarna-bot:hotfix-include-counts-20261208` | `sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a` |

Provide private reviewed **current** single-service Compose files, including former overrides flattened into each one and references to existing networks declared external. The script checks the command, configured user, environment, bind mounts, Player entrypoint fingerprint and running image IDs against the current containers. It rejects writable-layer code changes until they are reviewed. BuildKit exports only changed files. Three-way merging keeps source differences in the live layers and fails on overlaps. Each overlay preserves existing uid/gid and mode, leaves the image configuration intact, and verifies the installed bytes as the actual runtime user. Core includes the new migration. Player keeps its separate entrypoint and disabled lifespan, and gets the bilingual assets. Bot inherits the PR71 layer.

On an approved NODE2 staging session, set `RELEASE_SHA` to the final PR head, `CORE_COMPOSE`, `PLAYER_COMPOSE`, and `BOT_COMPOSE` to the reviewed private files, and preload the exact bases plus the repository QA image, `redis:7.4.7-bookworm` and `mysql:8.0`. Run from the checkout at that exact commit:

```bash
work="$(mktemp -d /root/pr77-stage.XXXXXX)" &&
python3 dev/release/stage-pr77-controlled.py --ref "$RELEASE_SHA" \
  --core-compose "$CORE_COMPOSE" --player-compose "$PLAYER_COMPOSE" \
  --bot-compose "$BOT_COMPOSE" --output "$work/review"
```

This runs Core and Player sequentially with their runtime users, isolated Redis/SQLite, real local HTTP auth and split-route checks, and graceful stop. Core/Player unchanged assets are compared with the relevant base, and changed assets are checked against the merged overlay. The Bot check imports the actual changed routers and exercises the speed keyboard as the live runtime user, without starting Telegram polling. The reused MySQL harness runs the migration/recovery suite in a disposable MySQL container. Staging never mounts production storage or attaches its test services to the production network. The output contains inspection data and must remain private.

## Session and trigger recovery

`20261211_0016` checks the current Alembic revision, parameter precision, trigger metadata, and the migration account's trigger/definer grants before replacing triggers. `DAVARNA_PR77_DDL_JOURNAL` must point to a new file within a private directory on durable storage. The migration fsyncs both the file and parent directory before the first DDL. It records server UUID, database, revision, full trigger inventory, original `SHOW CREATE TRIGGER` output, requested changes, and timestamp precision. It recreates the two targets with their original definer, SQL mode, client charset, connection/database collation, and action order. MySQL assigns a new trigger creation timestamp when recreating an object.

On an ordinary failure, the migration attempts to restore and verify the original definitions and precision. In all failure cases, **keep application writers stopped**. Use the same reviewed DBA connection in a private environment as `DATABASE_URL`. Back up the journal and verify it before any action. If an interruption left the old Alembic revision, use the following recovery commands from the same pinned checkout:

```bash
python3 dev/release/recover-pr77-ddl.py --journal "$DDL_JOURNAL"
# Only if verification reports a known partial state, writers remain stopped,
# and the operator has reviewed the original trigger definitions.
python3 dev/release/recover-pr77-ddl.py --journal "$DDL_JOURNAL" --restore --writers-stopped
python3 dev/release/recover-pr77-ddl.py --journal "$DDL_JOURNAL"
```

The restore command accepts only the captured database identity and revision and only known old/new/missing target definitions. It rejects unrelated changes and refuses precision reduction if fractional values would be lost. It does not update rows or stamp Alembic. If the revision is already `0016`, the identity differs, an unrelated trigger changed, or restoration still fails, stop for DBA review using the stored original CREATE statements. Do not retry with a fresh journal while the schema is partially changed.

## Future cutover and rollback, after separate approval

1. **Check the staging manifest and keep state.** Acquire the production release lock. Verify no active games or in-flight writes, preserve maintenance and every game level setting, and record a read-only baseline for originals, DB schema state, administrators/roles, application settings, and relevant record counts. Take a normal private backup for incident recovery. This release has no reset and no database restore in the routine rollback. Record existing rollback assets and verify the reconstructed inventory against the manifest.
2. **Create and verify without starting.** For each role, use its reviewed Compose file with the generated `<role>-image.json` and `<role>-never-started.json` overrides in a new PR77 project. Use `docker compose --env-file /dev/null -p "$ROLE_PR77_PROJECT" -f "$REVIEWED_COMPOSE" -f "$IMAGE_OVERRIDE" -f "$PREVIEW_OVERRIDE" create --no-build --pull never "$SERVICE"` for exactly that service and use a unique project name per role. Do not use `up` and do not involve Redis, MySQL, routing or unrelated services. Preserve the running originals. Record the three full new IDs. Run `python3 dev/release/verify-pr77-cutover.py --manifest "$work/review/manifest.json" --core "$NEW_CORE_ID" --player "$NEW_PLAYER_ID" --bot "$NEW_BOT_ID"`. This checks effective runtime Config and HostConfig, security settings, binds, ports, network aliases and that all three candidates have never run. A mismatch stops the cutover. Keep candidates set to restart `no` until acceptance.
3. **Quiesce and migrate.** Stop Bot, Player and Core using their recorded grace periods. Verify no writer remains and no original was killed or OOM-terminated. Set originals to restart `no` and retain them under release-specific rollback names. Keep immutable records of their full IDs and original restart policies. The authorized DBA applies only `alembic upgrade 20261211_0016` from the exact candidate Core image with the private database URL and a durable bind for `DAVARNA_PR77_DDL_JOURNAL`. Use a Python/Alembic entrypoint without the old seed launcher. Run `python3 dev/release/recover-pr77-ddl.py --journal "$DDL_JOURNAL" --verify-upgraded` to verify the final revision, the two expected definitions and timestamp precision, and the original metadata and unrelated triggers. Verify protected records and settings against the baseline. Keep all app services stopped on an uncertain migration result.
4. **Start in dependency order.** Free the original role names and rename only the verified candidates. Start Core first, then Player once Core is healthy, and Bot last. Verify loopback and approved public routing, response ownership, TLS, Persian and English card rendering, valid authentication, access boundaries, all administrator accounts and settings, monitor health, and Bot delivery using an approved test. Restore the original restart policy only after the role passes. Keep faster configuration untouched. No enabling a lane or starting a game is part of cutover.
5. **Application rollback.** For a failed application acceptance check, stop only positively identified PR77 candidates in reverse dependency order. Disable their restart, rename them out of the way, and restore the retained originals' names, endpoints and recorded restart policy. Start the prior Core, Player, then Bot, and verify exact identities and the same smoke checks. Keep every rollback asset and journal. Leave the compatible upgraded schema in place for routine application rollback before expanded settings are adopted. If expanded intervals are already configured or used, do not roll back to an application that cannot interpret them. Escalate for a forward fix or reviewed compatibility plan without changing records or settings. Use DDL recovery only for an interrupted migration under the conditions above.

## Evidence and known limits

The disposable MySQL suite covers an injected target-trigger CREATE failure, a failure after committed ALTER, recovery from a missing target using the persisted journal, restoration of non-default SQL mode/charset/collation and peer trigger order, and preservation of pre-existing users, role assignments, wallets, settings and lanes. It also reruns the PR77 interval/locking and pacing matrix. The offline candidate verifier is tested with accepted and rejected runtime contracts. A synthetic BuildKit overlay exercises non-overlapping deployed source preservation and uid/gid, mode and read access.

The exact deployed images and private host inputs were unavailable on the local test engine. The authoring run did not execute the NODE2 command or reach exact-image staging. No production service, database, account, setting, data record or rollback asset was modified.
