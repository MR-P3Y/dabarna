# Davarna worker shutdown test report

Date 2026-12-10. Base `9fb721b` on `origin/ops/pr72-controlled-cutover-20261209`. The base includes the PR72 merge and the PR71 bot cutover and rollback-asset history.

## Implementation and audit

- The backend image now execs the Uvicorn entry point, which signals the auto-draw, autopilot, and crypto workers as soon as Uvicorn handles SIGTERM. FastAPI lifespan also signals the workers when shutdown is initiated through ASGI. Workers check the signal again in their executor threads before trying to acquire a lock. Auto-draw and autopilot check it again between games and levels. An active crypto cycle drains to completion.
- Lifespan waits for synchronous worker cycles to exit, including when a worker task or lifespan is cancelled. It closes the shared Redis pool after that wait. Startup verifies Redis with a PING before it schedules work or reports startup complete.
- A plain redis-py connection error during worker lock acquisition or release produces a traceback-free INFO event after explicit shutdown. Busy locks are handled as contention. Runtime lock failures and unexpected errors during shutdown retain exception logging. Crypto retains its database-idempotency fallback for runtime Redis connection and timeout failures.
- Reviewed the local copy of `davarna-autopilot-monitor.py`. Its report parser raises `RECENT_WORKER_LOG_ERRORS` for positive audit counts for either backend or bot. It independently handles `ALERT` records and failed/incomplete collection. The fix changes log emission at the worker. The monitor rules are untouched.
- The companion `davarna-autopilot-health-audit.sh` was absent from the repository and available local copies. Its actual match expression and behavior with the new INFO line remain unverified. No host files were read or modified for this check.

## Test results

| Check | Result |
| --- | --- |
| New shutdown tests | 10 passed. Includes real Redis termination during lock acquisition with and without shutdown, classification of release failures, Redis-dependent startup, an actual SIGTERM to Uvicorn, cancellation and close ordering, and queued-cycle checks for the other workers. |
| Targeted run with existing auto-draw, crypto, and disabled-worker tests | 19 passed. |
| Broad backend run on this branch | 333 passed, 7 failed, 3 skipped, 124 subtests passed. |
| Same backend run on the archived base | 323 passed, the same 7 failed, 3 skipped, 124 subtests passed. |
| Synthetic reports through the local monitor parser | 3 passed. Zero matches, positive backend and bot counts plus an independent alert, and incomplete collection. |

The four pre-existing autopilot lifecycle failures use a setting-row mock without `v_json`. The other three failures cover light-theme expectations and an older withdrawal stylesheet cache token. The disposable-MySQL dashboard module was explicitly excluded from both runs. Three opt-in MySQL modules skipped. No production settings or credentials were used for the tests.

The tests ran under WSL Ubuntu with Python 3.14, the pinned redis-py 7.1.0, Uvicorn 0.40.0, in-memory SQLite, and local disposable Redis 8.0.5 processes using private Unix sockets. To run the regression file from the repository root on Linux with `redis-server` available, install `backend/requirements.txt` and pytest into an isolated environment, then run:

```bash
PYTHONPATH=backend DATABASE_URL=sqlite+pysqlite:///:memory: \
  REDIS_URL=redis://127.0.0.1:1/0 python -m pytest -q backend/tests/test_worker_shutdown.py
```

The integration fixture launches its own Redis server. `DAVARNA_TEST_REDIS_SERVER` can point at a local executable. The broad comparison used a separate disposable Redis instance for each run.

## Deployment readiness

Ready for isolated staging validation. A production rollout remains unverified. The PR72 split-image tooling preserves the previous image command, so a future release must explicitly package the updated backend modules and activate the new entry point while preserving each split image's route and static asset contracts. Exercise a staged stop or reboot using the production Redis major version, installed health-audit script, and container stop grace period. Confirm that the grace period covers request and worker drain, the expected shutdown produces zero critical log matches, and a live Redis outage still alerts.

This change requires no migration, game-state update, or maintenance configuration change. No deployment, production restart, database operation, game closure, financial operation, or rollback-asset operation was performed.
