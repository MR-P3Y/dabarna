# Davarna worker shutdown release readiness

Prepared 2026-12-10 from `8409b73b0370ce28b72de507222120da272881c2` for review against `fix/worker-shutdown-redis-race-20261210`.

**GO for code review and isolated staging. NO-GO for production.** The exact deployed base images and reviewed Compose inputs were unavailable on the isolated Docker engine. The installed host audit and live rollback manifest were also unavailable. A missing image fails the build before any candidate is tagged.

## Runtime and Compose compatibility

| Role | Reviewed base | Treatment |
| --- | --- | --- |
| Core | `dabarna-backend:pr72-core-8a843d57dbf9` | Derived image with a file-level overlay and new CMD |
| Player | `dabarna-backend:pr72-player-8a843d57dbf9` | Separate derived image with its own file-level overlay and new CMD |
| Bot | `dabarna-bot:hotfix-include-counts-20261208` | Retained as deployed |

The build tool pins the two image IDs recorded in the existing PR72 offline contract. It exports only the six pre-existing Python files from each image with BuildKit. For each file it applies the Git changes with a three-way merge against the pre-fix Git base. The other two files must be absent in each base image. A conflicting source edit, unknown entrypoint or unexpected image config drift fails validation. Static assets, routers, OS and dependency layers remain inherited from each role's own base image. A third, source-only test image installs the existing backend requirements and runs only in local disposable validation.

The image CMD and the generated per-service Compose override both specify `["python","-m","app.server"]`. The Compose check resolves the old and new config with the actual CLI, checks the effective entrypoint, and compares all other resolved settings except image and the stop grace period. It verifies the old listener uses port 8000, refuses unexpected launch options and keeps player background workers disabled. The new launch command runs no migrations or seeds. Synthetic Compose with an overriding legacy command passed through the real CLI and selected the new command with environment and networks preserved. The expected deployed contract still needs the two real Compose files.

On an isolated engine with the original images loaded, run:

```bash
python dev/release/build-worker-shutdown-candidates.py \
  --core-compose /private/core/compose-reviewed.json \
  --player-compose /private/player/compose-reviewed.json \
  --output /private/worker-shutdown-candidate
python dev/release/validate-worker-shutdown-staging.py \
  --candidates /private/worker-shutdown-candidate/manifest.json
```

With no Compose inputs the build output records that Compose verification is pending. The staging script uses a new internal network, no host ports, and disposable data. It verifies the actual container executable and arguments, Python and Redis versions, asset hashes against each base image, expected core/player route statuses, Persian RTL and English LTR HTML, and simultaneous SIGTERM with Redis. Candidate launch uses the staged image default CMD. Compose override verification is a separate build-tool check on the supplied reviewed inputs.

## Worker drain and timeout assessment

- The FastAPI lifespan owns the three synchronous background workers. Uvicorn signals their stop before request draining. Each active thread is joined even when the corresponding asyncio task is cancelled, then the Redis pool closes. Auto-draw and autopilot check the stop before another game or level. The crypto worker checks before another provider page, destination, or transfer. An existing HTTP call or DB transaction may finish. An interrupted scan does not advance coverage.
- Bot role sync and notifier use their own HTTP session and are independent of the backend Redis pool. The release neither rebuilds the bot nor changes PR71 `include_counts`.
- Startup retries Redis connection failures, timeouts and loading responses for a 20-second retry window, plus at most the last in-flight probe. Workers start after a successful PING. Authentication and unexpected startup errors surface immediately. The connection and socket defaults are 3 seconds each, with Redis URL overrides still honored. In the pinned redis-py runtime the tested default pool had zero automatic retries.
- Crypto HTTPX defaults to 12 seconds per operation phase, subject to existing environment settings. This is an inactivity timeout and does not guarantee an end-to-end wall-clock deadline, especially for redirects or a trickling response. The page-level stop prevents a full pagination pass from continuing after the current request.
- SQLAlchemy uses pool pre-ping and a 1,800-second pool recycle interval. The app does not set PyMySQL read/write deadlines or the server lock timeout. A blocked query or an outstanding HTTP request can outlast the nominal grace period. Leave in-flight transactions intact and measure realistic staged drain before choosing a final host setting.
- **120 seconds is the provisional Compose stop grace period.** It allows for a typical 50-second MySQL row-lock wait, a 12-second HTTP phase with additional phase/redirect headroom, Redis I/O, and Uvicorn/request drain. The 50-second assumption is a planning input and must be checked against the actual staged MySQL settings. The Docker and host/service-manager budgets both need to cover the longest measured drain with headroom. There is no certified hard upper bound at this point.

## Verification

| Check | Result |
| --- | --- |
| Source regression on Python 3.13.18 and Redis 7.4.7 | 345 passed, 0 failed, 7 skipped, 124 subtests passed. The skipped cases need opt-in MySQL or host Git/Compose. |
| Source commit baseline on the same runtime | 333 passed, 7 failed, 4 skipped, 124 subtests passed. |
| Targeted application suite | 33 passed, 0 failed, 0 skipped. |
| Host release-tool tests, including actual Compose resolution | 4 passed, 0 failed, 0 skipped. |
| BuildKit overlay on a synthetic base | Passed. A never-started Linux container resolved to executable `python` and arguments `-m app.server`. |
| Local monitor parser with synthetic reports | 3 passed. Zero matches, a positive backend count and a failed collection. |
| Fresh migration and repeat on disposable MySQL 8.0 | 1 passed, 0 failed, 0 skipped. The existing trigger preflight required the test container's `log_bin_trust_function_creators=ON` startup flag. The flag is scoped to the disposable server. |
| Source image direct `python -m app.server` | Healthy SQLite probe and graceful SIGTERM with shutdown completion. |
| Exact PR72 image overlay and candidate route, asset and shutdown checks | Blocked by unavailable original PR72 images and private reviewed Compose inputs. |

The tests use the pinned Uvicorn 0.40.0, redis-py 7.1.0, FastAPI 0.128.0 and remaining repository requirements. Measured local Uvicorn SIGTERM-to-exit was about **0.21 seconds** in both the concurrent Redis shutdown and Redis-first cases. The active crypto test shuts down a disposable Redis while a mocked provider page is in flight, then permits the response to complete. Worker drain after that response was about **0.001 seconds**. These measurements do not include a real provider delay or contended MySQL transaction. Other regressions cover delayed Redis readiness, connection loss before shutdown, acquisition/release failures and thread/pool ordering.

The seven source-commit failures were stale test contracts. Four fixture failures supplied a generic user-shaped mock for the PR72 `AppSetting` read. The fixture now supplies the maintenance setting and tests that maintenance short-circuits the worker before game queries. The light-theme test now resolves semantic aliases using the light palette and checks the same contrast threshold. Two obsolete 2026-11-08 stylesheet token assertions were replaced by a current bilingual version-binding check. The withdrawal modal assertions remain. Neither UI assets nor game, maintenance or financial rules were changed to satisfy these tests.

## Host-monitor evidence still required

The locally available copy of `davarna-autopilot-monitor.py` treats positive per-service `critical_log_matches` as worker errors and separately tracks independent `ALERT` records and collection failures. The source change leaves genuine runtime lock errors visible and emits traceback-free INFO for a plain worker-lock disconnect during explicit shutdown. If Redis goes away first and a worker encounters the outage before SIGTERM, that error remains visible. This avoids hiding actual failures during normal operation.

The installed shell audit and installed monitor were unavailable. Before staging acceptance, run this **read-only collection command** on NODE2. It just identifies relevant source lines. It does not execute either script.

```bash
sudo grep -nE 'critical_log_matches|docker logs|Traceback|ConnectionError|RECENT_WORKER_LOG_ERRORS|maintenance|disabled|RENOTIFY' \
  /usr/local/sbin/davarna-autopilot-health-audit.sh \
  /usr/local/sbin/davarna-autopilot-monitor.py
```

Use the reviewed paths if the cron entry installs the files elsewhere. Share only relevant excerpts. Test the actual rules with a clean expected shutdown, a real Redis outage before shutdown, an unrelated worker traceback, an audit collection failure and intentional maintenance with all three levels disabled. The INFO line should produce no critical match. Genuine faults should still alert. Verify repeated polls during intended maintenance and disabled levels do not send recurring false alerts. The scripts and production settings were left untouched.

## Release gates

Obtain verified copies of the exact PR72 images and the two private resolved Compose inputs for local staging. Build both overlays, inspect every merged source difference, verify the deployed contract and measure drain with representative active work. Confirm the installed monitor behavior and the rollback identities described in `ROLLBACK.md`. A separate approval is required before any NODE2 rollout.
