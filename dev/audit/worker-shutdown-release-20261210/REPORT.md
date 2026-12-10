# PR73 Core-only release readiness

The reviewed integration base is `ops/pr72-controlled-cutover-20261209` at `9fb721b2392ad797d975d9710c1c1e545d66d608`. The integration PR includes both shutdown commits, `8409b73` and `e61e5e2`, plus the NODE2 compatibility change.

## NODE2 runtime contract

| Role | Inspected command and release treatment |
| --- | --- |
| Core | `dabarna-backend:pr72-core-8a843d57dbf9` currently runs `uvicorn app.main:app --host 0.0.0.0 --port 8000`. The overlay sets the image CMD and the reviewed Compose override to `python -m app.server`. |
| Player | Preserve `dabarna-backend:pr72-player-8a843d57dbf9`, `python -m uvicorn player_entry:app --lifespan off --host 0.0.0.0 --port 8000`, and its runtime config. Preserve the bind source `/root/davarna-v2-release-backups/pr70-ui-96e1d04-20261128/player_entry.py` and its destination/options. |
| Bot | Preserve `dabarna-bot:hotfix-include-counts-20261208` and its runtime config. |

Only Core is built, staged or in rollback scope. The build pins the known Core image ID and applies the shutdown patch with three-way source merges. An overlap, unknown start command, non-SIGTERM stop signal or other effective Compose drift fails review. The only approved Compose changes are image, command and provisional stop grace period. Core retains its routes and inherited assets. It does not run migration or seed commands.

## Pinned, sequential staging

Use the full PR head SHA as `RELEASE_SHA` in an existing checkout and the reviewed **current single-service Core Compose file** as `CORE_COMPOSE`. Both the exact Core base and the local `redis:7.4.7-bookworm` image must be available. The command performs configuration resolution, builds one overlay, and creates disposable resources for validation. It uses no production mounts, credentials, networks, database, or host ports.

```bash
test "$(git rev-parse HEAD)" = "$RELEASE_SHA" &&
git diff-index --quiet HEAD -- &&
docker image inspect redis:7.4.7-bookworm >/dev/null &&
work="$(mktemp -d /tmp/davarna-pr73-core.XXXXXX)" &&
python3 dev/release/build-worker-shutdown-candidates.py --ref "$RELEASE_SHA" \
  --core-compose "$CORE_COMPOSE" --output "$work/core" &&
python3 dev/release/validate-worker-shutdown-staging.py --candidates "$work/core/manifest.json"
```

Staging runs the Core app smoke and enabled-worker drain in separate, sequential disposable stacks. Core is capped at 384 MiB and 0.75 CPU, Redis at 64 MiB and 0.25 CPU. Memory plus swap caps equal the memory caps. The build uses the installed base and a small source overlay, with no full application rebuild. Reserve additional capacity for the Docker engine and build overhead. No images or historical assets are pruned. Keep the candidate manifest and verified override for review.

The enabled-worker probe runs the actual Uvicorn signal handler and all three periodic workers with real Redis locks, disposable SQLite transactions in the auto-draw and autopilot flows, and a gated loopback HTTP response in the crypto flow. It waits until all three are in flight, sends SIGTERM, observes explicit shutdown, stops its Redis, then releases the blocked work. It checks worker termination before Redis pool close, confirms crypto requests no next page, and rejects logs that match the actual installed critical expression. The fixture leaves games inactive and runs no migrations or seeds.

On the local Python 3.13.18 and Redis 7.4.7 images, the enabled-worker scenario drained in approximately **0.85 s** including Docker commands and the disposable Redis stop. The final targeted suite recorded **26 application tests and 10 release and monitor tests passed**, with zero failures or skips. The earlier broad source suite recorded **345 passed, 0 failed, 7 skipped** and the disposable MySQL regression passed. The local measured drain does not cover live MySQL row contention, unusual provider latency or host reboot timing. **120 s remains provisional.** Confirm the stage timings and host/service-manager budgets before a cutover.

## Monitoring

NODE2 evidence supplied for this change identifies the exact disabled-lane rule and the installed critical-log expression. The critical matcher does not match the shutdown INFO messages. The proposed source change converts the exact `DISABLED_LANE` fault into an informational line reporting the level. It leaves the critical matcher, collection and genuine fault alerts unchanged. The Python monitor requires no change because it consumes audit alerts and critical counts.

Prepare a private candidate from the reviewed audit bytes. This tool verifies a supplied SHA-256, requires an exact unique rule and critical expression, checks disabled/enabled and critical-match behavior, runs `bash -n`, and writes an exact backup and a candidate in a new private directory. It only reads the input. The reviewed SHA must come from the inspected source.

```bash
sudo python3 dev/release/prepare-worker-shutdown-monitor-patch.py \
  --audit /usr/local/sbin/davarna-autopilot-health-audit.sh \
  --sha256 "$REVIEWED_AUDIT_SHA256" --output /root/pr73-monitor-review
```

The CLI passed its syntax and exact-backup checks against a representative fixture and refused a wrong SHA without writing output. Inspect the one-line diff on the actual source before separate approval. Validate repeat polls with maintenance enabled and all three levels disabled, and verify genuine Redis, worker and collection failures still alert. The installed files, notification state and deployment configuration were not modified.

## Release decision

**GO for reviewed build and isolated staging. NO-GO for production.** The exact deployed Core image and private Compose inputs are missing from the local test engine. The full installed audit bytes and current rollback manifest were unavailable to this run. The real Core stage, monitor-candidate review and manifest verification remain gates. See [the Core-only rollback plan](ROLLBACK.md).
