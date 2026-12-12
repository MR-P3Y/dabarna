# PR77 controlled staging and cutover

**Exact-image staging completed on NODE2 according to the operator. Production cutover requires separate approval.** The cutover script is pinned to staged ref `c8e4f525dc3472e0eb3ae89a87eec132caa15b9c` and consumes `/root/pr77-stage.SzlqXc/review-final/manifest.json`. It reuses the recorded images and skips the staging harness.

## Exact inputs and isolated staging

The pinned inputs come from the checked-in PR75 retry, PR76 cutover and PR71 Bot release records.

| Role | Deployed image | Docker image ID |
| --- | --- | --- |
| Core | `dabarna-backend:pr75-auth-core-99e817210fa0` | `sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889` |
| Player | `dabarna-backend:pr76-dashboard-3a64a9ca6e84` | `sha256:306bb6c2d364f4074b59444e6576febb7c115741a96301fb40a0f326f9c6f7cb` |
| Bot | `dabarna-bot:hotfix-include-counts-20261208` | `sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a` |

Provide private reviewed **current** single-service Compose files, including former overrides flattened into each one and references to existing networks declared external. The script checks the command, configured user, environment, bind mounts, Player entrypoint fingerprint and running image IDs against the current containers. It rejects writable-layer code changes until they are reviewed. BuildKit exports only changed files. Three-way merging keeps source differences in the live layers and fails on overlaps. Each overlay preserves existing uid/gid and mode, leaves the image configuration intact, and verifies the installed bytes as the actual runtime user. Core includes the new migration. Player keeps its separate entrypoint and disabled lifespan, and gets the bilingual assets. Bot inherits the PR71 layer.

For the historical staging workflow, set `RELEASE_SHA` to the final PR head, `CORE_COMPOSE`, `PLAYER_COMPOSE`, and `BOT_COMPOSE` to the reviewed private files, and preload the exact bases plus the repository QA image, `redis:7.4.7-bookworm` and `mysql:8.0`. Run from the checkout at that exact commit:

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

## Approved cutover procedure

Use the single pinned command in PR77 only after production approval and from a clean checkout at the stated cutover commit. Have the current private staging manifest and its associated Compose files on NODE2. The operator must confirm the release window, quiesce any out-of-band database writers, verify a current incident backup and prepare a root-owned mode-0600 file holding only the reviewed MySQL SQLAlchemy DBA URL. The example uses `/root/pr77-dba.url`. The DBA account must have the privileges needed to alter the AUTO draw timestamp columns and recreate the existing trigger definers. The URL is mounted read-only and the migration helper verifies the database name and server UUID against the local production MySQL container before DDL.

The script takes the existing NODE2 release lock, verifies the manifest checksums and image IDs and checks the private Player entrypoint fingerprint. It creates one never-started candidate per role with a dedicated Compose project and checks its effective runtime configuration against the running original. It verifies paused maintenance, all three disabled lanes and rollback-compatible existing speeds. Active games and unresolved payment work stop the cutover. A deposit awaiting user receipt submission may remain open. The deposit table is included in the before/after DDL checksum. It stops Bot, Player and Core, records protected table checksums and applies only revision `20261211_0016` from the exact candidate Core image. It checks the completed DDL journal and verifies matching checksums for accounts, roles, balances, wallet transactions, settings and Autopilot config before starting writers. The writable journals live under `/root/pr77-cutover-c8e4f525dc34`.

The script retains the prior containers by full ID with restart disabled. It starts Core, then Player after Core health succeeds, then Bot after verifying split routes and Player asset hashes. It verifies the current lane speeds and keeps maintenance enabled. The Bot Docker healthcheck is an automated gate. An operator should separately verify real Telegram delivery using an approved account.

On a candidate failure, the script stops identified candidates, verifies the schema and settings and restores the original names and restart policies in Core → Player → Bot order. It retains a verified upgraded schema for routine application rollback. For an interrupted migration at the old revision with a known partial state, it restores the captured DDL and verifies the original contract before restarting writers. It never restores the production database or changes speed settings. After successful deployment the same pinned command with `--rollback-app` requests application rollback, subject to unchanged maintenance and speeds, idle-state checks and exact schema verification.

If the phase is `MIGRATION_PROCESS_UNCERTAIN` or `MANUAL_RECOVERY_REQUIRED`, keep writers stopped and inspect `/root/pr77-cutover-c8e4f525dc34/cutover.json` and `ddl/ddl.json`. For an uncertain process, the DBA must first establish that the named migration helper and its MySQL session are no longer running. Compare DB identity and revision to the journal. Use the recovery commands above for an approved known partial state or use `--verify-upgraded` for the committed revision. Preserve both journals and all retained containers. A host interruption or manual recovery phase requires incident review before starting writers again.

## Evidence and known limits

The disposable MySQL suite covers an injected target-trigger CREATE failure, a failure after committed ALTER, recovery from a missing target using the persisted journal, restoration of non-default SQL mode/charset/collation and peer trigger order, and preservation of pre-existing users, role assignments, wallets, settings and lanes. It also reruns the PR77 interval/locking and pacing matrix. The offline candidate verifier is tested with accepted and rejected runtime contracts. A synthetic BuildKit overlay exercises non-overlapping deployed source preservation and uid/gid, mode and read access.

The operator reported successful exact-image staging on NODE2 at the staged ref above. The production cutover follow-up tested the orchestration with mocked Docker and SQL for success, a Player startup failure, compensating database recovery, failed recovery and uncertain migration. It did not repeat staging or execute on NODE2.
